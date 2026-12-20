"""Independent checks of the electrical / firmware boundary in the PCS bench."""

import math
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

import numpy as np

from sampling import lab_batch, native_controller, project, prototype, switch_record
from sampling import lab, lab_debug, signal_catalog
from sampling.bench_logic import Trial
from sampling.network_bridge import MEASURED

HERE = Path(__file__).resolve().parents[1] / "示例" / "网络闭环"


class Configuration(unittest.TestCase):
    def test_closed_debug_uses_internal_voltage_and_retains_user_limits(self):
        d = project.read(HERE / "6kW单相并网.json")
        spec = prototype.prepare(d, d["prototype"])
        cfg = d["prototype"]["dsp"]
        with tempfile.TemporaryDirectory() as tmp:
            src = lab_debug.firmware(cfg, Path(tmp))
            self.assertIn(b"#define RON_COMP(io) 1.0", src)
        original = {"limits": {"network.kcl_peak_a": [0, 1e-6]}}
        cases = lab_debug.regression(spec, original)["cases"]
        self.assertEqual(cases[-1]["limits"]["network.kcl_peak_a"], [0, 1e-6])
        self.assertTrue(all("network.kcl_peak_a" in c["limits"] for c in cases))
        self.assertNotIn("ron_comp", lab_debug.knobs({"network_ns": 0}))

    def test_device_parameters_require_circuit_mode(self):
        api = lab.Lab.open(HERE / "6kW单相并网.json")
        api.set("power.switch_device", 1).set("power.igbt_vce_v", 1.3).set(
            "dsp.network_ns", 0
        )
        with self.assertRaisesRegex(ValueError, "网络闭环"):
            api.run()
        api.set("dsp.network_ns", 2000)
        graph = prototype.prepare(api.data, api.cfg)["closed_graph"]
        q = next(p for p in graph["parts"] if p["ref"] == "Q_H1")
        self.assertEqual(q["kind"], "nigbt")
        self.assertEqual(q["vce"], 1.3)

    def test_step_range_and_compatibility(self):
        for step in (-1, 1, 249, 2000.1):
            with self.subTest(step=step), self.assertRaises(ValueError):
                prototype.normalize(dict(scenario="dsp_run", dsp={"network_ns": step}))
        d = project.read(HERE / "6kW单相并网.json")
        fast = prototype.normalize(dict(scenario="dsp_run"))
        self.assertNotIn("closed_graph", prototype.prepare(d, fast))
        self.assertEqual(
            prototype.prepare(d, d["prototype"])["closed_graph"]["max_step_ns"], 2000
        )
        data, plan = lab_batch.read_plan(HERE / "复测清单.json")
        self.assertEqual(len(lab_batch.expand(plan)), 6)
        self.assertEqual(data, d)


@unittest.skipUnless(native_controller.plant_host(), "build C host first")
class ClosedNetwork(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = project.read(HERE / "6kW单相并网.json")
        cls.d["prototype"].update(scenario="dsp_leak", duration=1920)
        cls.tr = Trial.solve(cls.d, cls.d["prototype"])

    def test_precharge(self):
        t = self.tr
        self.assertTrue(t.r["accepted"])
        self.assertEqual(len(t.a), len(t.ports))
        self.assertEqual(set(signal_catalog.entries(t)), set(t.signals))
        b = lab_debug.power_balance(t.a, t.r["inputs"], 16110, t.ports)
        self.assertAlmostEqual(b["end_v"], t.ports[16110, 1])
        self.assertAlmostEqual(b["start_v"], t.ports[15910, 1])
        self.assertLess(abs(t.ports[0, 1]), 1e-9)
        p = t.r["inputs"]
        # Fit no parameters. Advance the measured starting voltage using the
        # Thevenin source and resistance seen by the ideal part of C_DC.
        rth = 1 / (1 / p["rpre"] + 1 / p["bleed"])
        vth = p["battery"] * rth / p["rpre"]
        tau = (rth + 0.020) * p["capacitance"]
        y = t.ports[:, 1]
        self.assertGreater(t.ports[2000, 4], 1)
        self.assertAlmostEqual(
            y[3000], vth + (y[2000] - vth) * math.exp(-0.1 / tau), delta=0.004
        )

    def test_native_charge_and_sampling(self):
        tr = self.tr
        stats = tr.r["network"]
        self.assertLess(stats["kcl_peak_a"], 1e-5)
        self.assertGreater(stats["steps"], 900000)
        self.assertEqual(stats["max_step_ns"], 2000)
        y = switch_record.read_window(tr, 16110, 6, scope=True)
        p = tr.r["inputs"]
        self.assertGreater(np.ptp(y["cap_a"]), 10)
        np.testing.assert_allclose(
            y["bus_v"] - y["storage_v"], 0.020 * y["cap_a"], atol=1e-8
        )
        kcl = (
            y["net_bdc_a"]
            + y["pv1_diode_a"]
            + y["pv2_diode_a"]
            + y["pre_a"]
            - y["net_inv_a"]
            - y["cap_a"]
            - y["bus_v"] / p["bleed"]
        )
        np.testing.assert_allclose(kcl, y["net_kcl_a"], atol=1e-9)
        self.assertLess(abs(kcl).max(), 1e-6)
        self.assertGreater(np.ptp(y["adc_iinv"]), 20)
        np.testing.assert_array_equal(y["adc_iinv"], np.rint(y["hold_iinv"] / p["lsb"]))
        self.assertGreater(np.max(abs(y["pin_iinv"] - y["hold_iinv"])), 0.001)

    def test_interrupt_blocks_all_gates_before_current_dies(self):
        tr = self.tr
        block = tr.r["dsp"]["first_block_us"]
        self.assertEqual(block, 1800528.125)
        y = switch_record.read_window(tr, 18005, 9, scope=True)
        after = y["time_us"] >= block
        gates = [v for k, v in y.items() if k.endswith("_gate")]
        self.assertEqual(len(gates), 12)
        self.assertTrue(any(v[~after].any() for v in gates))
        self.assertFalse(any(v[after].any() for v in gates))
        self.assertGreater(abs(y["bridge_a"][after]).max(), 1)
        self.assertEqual(lab_batch.timings(tr)["leak_to_block_us"], 528.125)

    def test_export_has_actual_network_currents(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "trace.zip"
            self.tr.export(path, self.d)
            with ZipFile(path) as archive:
                self.assertIn("source/network_bridge.h", archive.namelist())
                self.assertIn("source/network_mna.c", archive.namelist())
                with archive.open("network_ports.csv") as rows:
                    self.assertEqual(
                        rows.readline().decode().strip(), ",".join(("ms", *MEASURED))
                    )
                    np.testing.assert_allclose(
                        np.loadtxt(rows, delimiter=",")[:, 1:],
                        self.tr.ports,
                        atol=1e-10,
                    )

    def test_feedforward_changes_controller_and_preserves_plant(self):
        t = self.tr
        cfg = prototype.normalize(
            dict(
                scenario="dsp_run", duration=1650, dsp=dict(network_ns=2000, ron_comp=0)
            )
        )
        base = Trial.solve(self.d, cfg)
        self.assertEqual(
            base.r["inputs"]["closed_graph"], t.r["inputs"]["closed_graph"]
        )
        self.assertFalse(base.r["accepted"])
        target = 6000
        same_time = t.signals["grid_w"][2][base.stop]
        self.assertGreater(target - base.r["dsp"]["measured_w"], 180)
        self.assertLess(abs(target - same_time), 45)
