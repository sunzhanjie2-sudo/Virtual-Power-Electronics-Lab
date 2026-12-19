"""Independent invariants for the dual-DSP C host and saved run artifacts."""

import json
import tempfile
from pathlib import Path
import unittest
from zipfile import ZipFile
import numpy as np
from sampling import dsp, project, prototype as vp, virtual_mcu as vm, native_controller as native
from sampling.bench_logic import Trial


class Wiring(unittest.TestCase):
    def test_dsp_settings_must_be_numeric_and_scheduled(self):
        d = project.fresh()
        self.assertNotIn("dsp", vp.normalize())
        for bad in (
            None,
            {"source": "foo"},
            {"cpu_mhz": True},
            {"cycles": 1.1},
            {"aux_cycles": 10000},
            {"cycles": 6960},
            {"wd_us": 100},
            {"timeout_ms": 2},
            {"latency_us": 2100},
            {"kp": float("nan")},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                vp.prepare(d, vp.normalize({"scenario": "dsp_run", "dsp": bad}))
        cfg = vp.normalize({"scenario": "dsp_link"})
        self.assertEqual(dsp.quick(cfg), vp.normalize({"scenario": "run"}))
        with self.assertRaises(ValueError):
            dsp.quick(vp.normalize({"scenario": "dsp_run", "events": [{"ms": 1900, "action": "leak_on"}]}))
        with self.assertRaises(ValueError):
            vp.normalize({"events": [{"ms": 1800, "action": "shade"}]})

    def test_routes_and_offsets_are_taken_from_the_physical_scan(self):
        d = project.fresh()
        cfg = vp.normalize({"scenario": "dsp_run"})
        d["adc_scan"] = {
            "dc_single": {
                "devices": {
                    "main": {"offset_us": 1.75, "firmware_us": 80},
                    "aux": {"offset_us": 2.5, "timer_hz": 12500},
                }
            }
        }
        pins = {}
        p = vp.prepare(d, cfg, pins=pins)
        self.assertEqual(set(pins), {"IBAT", "VBUS", "VG", "IINV", "IB1", "IB2", "VPV1", "VPV2", "ILEAK"})
        self.assertEqual(
            (p["end_scan"], p["isr_us"], p["aux_period"], p["ILEAK_capture"]), (43.75, 3, 80, 4.5)
        )
        for route, signal in [
            ("leakage_current", "ILEAK"),
            ("inverter_current", "IINV"),
            ("boost_current_2", "IB2"),
        ]:
            d["adc_scan"]["dc_single"]["slots"] = {route: {"lane": "off"}}
            with self.assertRaisesRegex(ValueError, signal):
                vp.prepare(d, cfg)


@unittest.skipUnless(native.plant_host(), "build C host first")
class Simulation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = project.fresh()
        cls.run6 = Trial.solve(cls.data, {"scenario": "dsp_run", "duration": 2550})

    def case(self, key, *, config=None, duration=1970, events=None, source=None, data=None):
        return Trial.solve(
            data or self.data,
            dict(scenario=key, dsp=config or {}, duration=duration, events=events or []),
            source=source,
        )

    def test_meter_and_bus_energy_balance(self):
        t = self.run6
        self.assertTrue(t.r["accepted"])
        for keys in dsp.PAIRS.values():
            self.assertTrue(set(keys) <= t.signals.keys())
        self.assertEqual(set(dsp.CHANNELS), {k for kk in dsp.GROUPS.values() for k in kk})
        y = lambda k: t.signals[k][2]
        # Independent 200-sample wattmeter. Signed AC power is positive on export.
        i = y("grid_a")[-200:]
        v = y("grid_v")[-200:]
        self.assertAlmostEqual(np.dot(v, i) / 200, 6000, delta=30)
        self.assertAlmostEqual(np.linalg.norm(i) / np.sqrt(200), 6000 / 230, delta=0.15)
        self.assertAlmostEqual(np.dot(v,i)/200,t.r["dsp"]["scope_w"],places=7)
        self.assertAlmostEqual(np.linalg.norm(i)/np.sqrt(200), t.r["dsp"]["scope_line_rms_a"], places=9)
        self.assertAlmostEqual(np.dot(v,i)/200,t.r["dsp"]["measured_w"],delta=2)
        self.assertAlmostEqual(np.linalg.norm(i)/np.sqrt(200), t.r["dsp"]["line_rms_a"], delta=.02)
        self.assertEqual(y("grid_w")[-1],t.r["dsp"]["measured_w"])
        self.assertGreater(abs(np.dot(v,y("bridge_a")[-200:])/200 - t.r["dsp"]["scope_w"]),0.1)
        bus = y("bus_v")[17000:]
        self.assertAlmostEqual(bus.mean(), 420, delta=0.4)
        # C d(V²)/2dt + average V²/R = BDC + PV - INV at each 100 us interval.
        net = (y("bdc_w") + y("solar_dc_w") - y("inv_dc_w"))[17001:]
        demand = 0.5 * 0.00272 * np.diff(bus**2) / 0.0001 + (bus[:-1] ** 2 + bus[1:] ** 2) / 4000
        np.testing.assert_allclose(demand, net, atol=0.02)
        self.assertGreater(np.ptp(bus), 15)

    def test_all_timers_and_coincident_write(self):
        t = self.run6
        for t, delay, load in [(t, 45, 50), (self.case("dsp_run", config={"cycles": 960}), 50, 75)]:
            g = t.frames
            self.assertEqual(g.shape[1], len(vm.COLUMNS) + len(dsp.FRAME))
            x = dict(zip(vm.columns(t.r["inputs"]), g.T))
            active = x["inv_shadow"] >= 0
            self.assertGreater(np.sum(active), 2000)
            np.testing.assert_allclose((x["write_us"] - x["trigger_us"])[active], delay, atol=1e-7)
            np.testing.assert_allclose((x["applied_us"] - x["trigger_us"])[active], load, atol=1e-7)
            for ch, top in (("inv", 5000), ("pv1", 2667), ("pv2", 2667)):
                actual = x[ch + "_applied_us"][active]
                self.assertTrue(np.all(actual > x["write_us"][active]))
                np.testing.assert_allclose(
                    (actual - g[0, 0]) * 120 / top, np.rint((actual - g[0, 0]) * 120 / top), atol=1e-6
                )
                np.testing.assert_array_equal(x[ch + "_shadow"][active][:-1], x[ch + "_before"][active][1:])
        self.assertEqual(t.r["dsp"]["isr_write_us"], 50.0)

    def test_leak_filter_debounce_and_subframe_cancellation(self):
        t = self.case("dsp_leak")
        self.assertTrue(t.r["accepted"])
        a = dict(zip(dsp.AUX_FRAME, t.aux.T))
        i = np.flatnonzero(a["feedback_ma"] >= 300)[0]
        np.testing.assert_array_equal(a["watch1"][i : i + 3], [1, 2, 3])
        self.assertEqual(a["finish_us"][i + 2], t.r["dsp"]["first_block_us"])
        self.assertEqual(t.r["dsp"]["first_block_us"], 1800528.125)
        self.assertEqual(t.r["metrics"]["first_fault_ms"], 1801.0)
        # Delay the aux write to 48.125 us. BDC is written at 45 and would load at 50.
        b = self.case("dsp_leak", config={"aux_cycles": 1380})
        row = b.frames[np.flatnonzero(b.frames[:, 0] == 1800500)[0]]
        self.assertEqual((row[10], row[12], row[13]), (1800550, 3, -1))
        self.assertTrue((row[-3:] == -1).all())
        self.assertEqual(b.r["dsp"]["first_block_us"], 1800548.125)
        self.assertTrue(b.r["accepted"])

    def test_watchdog_heartbeat_and_recovery(self):
        t = self.case("dsp_watch")
        f = t.frames
        self.assertAlmostEqual(t.r["dsp"]["first_block_us"], f[f[:, 12] != 5, 14][-1] + 350)
        self.assertTrue(np.all(f[f[:, 12] == 5, -3:] == -1))
        for key in ("can_loss", "aux_halt"):
            t = self.case("run", events=[{"ms": 1800, "action": key}])
            sent = t.aux[:, 10]
            last = sent[(sent > 0) & (sent < 1800000)][-1]
            self.assertAlmostEqual(t.r["dsp"]["first_block_us"], last + 8000)
            self.assertEqual(int(t.a[-1, 2]), 17)
        plans = [(1800, "can_loss"), (1900, "reset"), (2000, "can_ok"), (2200, "reset"), (2240, "start")]
        t = self.case(
            "manual", events=[dict(ms=ms, action=k) for ms, k in [(20, "on"), *plans]], duration=3500
        )
        self.assertEqual(t.a[19000, 1], 13)
        self.assertEqual(t.a[22000, 1], 12)
        self.assertEqual(t.a[-1, 1], 10)

    def test_reverse_power_and_shading(self):
        d = project.fresh()
        d["power"]["dc_single"].update(power_w=-5000, pv_power_w=0)
        t = self.case("dsp_run", data=d)
        self.assertTrue(t.r["accepted"])
        self.assertLess(t.r["dsp"]["pf"], -0.99)
        self.assertAlmostEqual(t.r["dsp"]["measured_w"], -5000, delta=35)
        self.assertLess(t.r["dsp"]["bat_a"], -20)
        self.assertTrue((t.frames[:, -2:] == -1).all())
        shade = self.case("dsp_shade", duration=3200)
        a = shade.a
        v1, v2, v3 = (np.mean(a[i - 200 : i], axis=0) for i in (17000, 23500, 31600))
        self.assertLess(v2[11], 0.55 * v1[11])
        self.assertGreater(v3[11], 1.85 * v2[11])
        self.assertAlmostEqual(v2[9] - v1[9], (v1[11] - v2[11]) / (0.96 * 200), delta=0.15)
        self.assertAlmostEqual(v2[4], 420, delta=0.2)

    def test_firmware_changes_command_and_archive_is_reproducible(self):
        try:
            native._compiler(None)
        except ValueError as exc:
            self.skipTest(str(exc))
        source = (
            (native.ASSETS / "pcs_sequence.h")
            .read_bytes()
            .replace(b"#define POWER_SCALE 1.0", b"#define POWER_SCALE 0.5")
        )
        t = self.case("dsp_run", source=source)
        self.assertFalse(t.r["accepted"])
        self.assertAlmostEqual(t.r["dsp"]["measured_w"] / self.run6.r["dsp"]["measured_w"], 0.5, delta=0.005)
        self.assertAlmostEqual(t.r["dsp"]["bus_pp_v"], 9, delta=0.3)
        d = project.checked({**self.data, vp.ROUTE: t.cfg})
        with self.assertRaisesRegex(ValueError, "可信源码"):
            Trial.solve(d, d[vp.ROUTE])
        with self.assertRaisesRegex(ValueError, "可信源码"):
            Trial.solve(d, d[vp.ROUTE], source=source + b"\n")
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "trial.zip"
            t.export(out, d)
            with ZipFile(out) as z:
                self.assertEqual(z.read("source/pcs_sequence.h"), source)
                self.assertEqual(json.loads(z.read("summary.json"))["firmware"], native.plant_digest(source))
                for file, rows in (("waveforms", t.a), ("mcu_frames", t.frames), ("aux_frames", t.aux)):
                    with z.open(file + ".csv") as f:
                        columns = f.readline().strip().split(b",")
                        self.assertEqual(len(set(columns)), rows.shape[1])
                        self.assertEqual(sum(1 for _ in f), len(rows))
                self.assertIn("grid_inst_v", json.loads(z.read("dsp_channels.json")))
