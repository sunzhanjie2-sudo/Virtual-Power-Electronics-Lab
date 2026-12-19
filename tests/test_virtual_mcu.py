"""Independent register and event checks on the virtual battery converter."""

import json
import tempfile
from pathlib import Path
from zipfile import ZipFile
import unittest
import numpy as np
from sampling import project, prototype as vp, prototype_report, study_batch, native_controller as native


class Settings(unittest.TestCase):
    def test_old_data_and_f7_constraints(self):
        d = project.fresh()
        self.assertNotIn("mcu", vp.normalize())
        for bad in (
            None,
            dict(irq_delay=-1),
            dict(timer_mhz=True),
            dict(tau_i=float("nan")),
            dict(source="x"),
        ):
            with self.assertRaises(ValueError):
                vp.normalize(dict(mcu=bad))
        with self.assertRaisesRegex(ValueError, "中断写回"):
            vp.prepare(d, vp.normalize(dict(mcu={"irq_delay": 55})))
        d["adc_scan"] = {"dc_single": {"slots": {"bdc_current": {"lane": "off"}}}}
        with self.assertRaisesRegex(ValueError, "IBAT"):
            vp.prepare(d, vp.normalize(dict(mcu={})))

    def test_no_implicit_code(self):
        with self.assertRaisesRegex(ValueError, "可信源码"):
            vp.simulate(project.fresh(), {"mcu": {}, "firmware_sha256": "a" * 64})


@unittest.skipUnless(native.plant_host(), "build C host first")
class PeripheralTiming(unittest.TestCase):
    def get(self, data=None, timing=None, **settings):
        trace = {}
        a, r = vp.simulate(
            data or project.fresh(),
            dict(scenario="run", duration=1600, mcu=timing or {}) | settings,
            trace=trace,
        )
        return a, r, trace["frames"]

    def test_default_schedule_and_quantized_current_control(self):
        a, r, frames = self.get()
        s = r["mcu"]
        p = r["inputs"]
        self.assertTrue(r["accepted"])
        self.assertEqual(
            (p["i_capture"], p["i_ready"], p["capture_us"], p["ready_us"]), (4.625, 5.25, 25.625, 26.25)
        )
        self.assertEqual((p["end_scan"], s["write_us"], s["period_us"]), (42.0, 45.0, 25.0))
        self.assertEqual(s["pins"]["IBAT"]["pin"], "P02")
        active = frames[frames[:, 12] == 1]
        np.testing.assert_allclose(active[:, 13] - active[:, 0], 50.0, atol=1e-6)
        np.testing.assert_allclose(active[:, 14] - active[:, 0], 45.0, atol=1e-6)
        np.testing.assert_equal(active[:, 3], np.rint((active[:, 2] * 0.025 + 1.65) * 4096 / 3.3))
        np.testing.assert_equal(active[:, 6], np.rint((active[:, 5] * 0.0025 + 1.65) * 4096 / 3.3))
        f = active[-1]
        amps = (f[3] * 3.3 / 4096 - 1.65) / 0.025
        volts = (f[6] * 3.3 / 4096 - 1.65) / 0.0025
        duty = (200 - 0.006 * amps - 0.000165 * (f[8] - amps) / 0.00045) / volts
        self.assertEqual(round(3000 * duty), int(f[9]))
        self.assertAlmostEqual(a[-1, 4], 420, delta=0.3)
        self.assertAlmostEqual(a[-1, 9], (6000 / 0.98 - 1940 + 420**2 / 2000) / 0.96 / 200, delta=0.2)

    def test_late_write_and_exact_boundary(self):
        a, r, frames = self.get()
        for delay, expected in [(4.99, 50.0), (5, 75.0), (6, 75.0)]:
            b, s, x = self.get(timing=dict(irq_delay=delay))
            self.assertAlmostEqual(s["mcu"]["min_apply_us"], expected, places=5)
            self.assertEqual(s["mcu"]["write_us"], 45 + delay)
            if expected == 75:
                self.assertGreater(np.max(np.abs(b[:, 9] - a[:, 9])), 0.2)

    def test_non_integer_phase_and_f7_order(self):
        d = project.fresh()
        d["adc_scan"] = {
            "dc_single": {"order": ["bus_voltage", "bdc_current"], "devices": {"main": {"timer_hz": 9600}}}
        }
        a, r, frames = self.get(d)
        self.assertEqual(r["inputs"]["capture_us"], 2)
        loaded = frames[frames[:, 12] == 1]
        expected = frames[0, 0] + 25 * (np.floor((loaded[:, 14] - frames[0, 0] + 1e-7) / 25) + 1)
        np.testing.assert_allclose(loaded[:, 13], expected, atol=1e-6, rtol=0)
        self.assertGreater(np.ptp(loaded[:, 13] - loaded[:, 0]), 10)

    def test_early_precharge_trip(self):
        a, r, x = self.get(pre_pct=90)
        self.assertFalse(r["accepted"])
        self.assertEqual(r["metrics"]["reason"], "电池电流比较器 Trip")
        self.assertGreaterEqual(r["mcu"]["peak_current_a"], 54)
        t = r["mcu"]["comparator_us"]
        self.assertLess(t / 1000, r["metrics"]["first_fault_ms"])
        self.assertFalse(np.any(x[x[:, 0] > t, 12] == 1))
        self.assertFalse(np.any((a[a[:, 0] >= 451, 14].astype(int) & 192) != 0))

    def test_vbus_freeze_and_external_trip(self):
        for key, reason in [("adc", "VBUS 数据超时"), ("trip", "外部 Trip")]:
            a, r, frames = self.get(scenario=key, duration=2000)
            self.assertEqual(r["metrics"]["reason"], reason)
            self.assertTrue(r["accepted"])
            self.assertEqual(r["mcu"]["missing_frames"] > 0, key == "adc")
            self.assertTrue(np.all(frames[frames[:, 0] > 1800300, 12] != 1))

    def test_reverse_direction(self):
        d = project.fresh()
        d["power"]["dc_single"].update(power_w=-6000, pv_power_w=0)
        a, r, frames = self.get(d)
        self.assertTrue(r["accepted"])
        self.assertLess(a[-1, 9], -25)
        self.assertAlmostEqual(a[-1, 4], 420, delta=0.3)

    def test_exported_frames_and_replay(self):
        a, r, frames = self.get()
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            prototype_report.write(d / "m.zip", project.fresh(), a, r, frames=frames)
            with ZipFile(d / "m.zip") as z:
                self.assertEqual(len(z.read("mcu_frames.csv").splitlines()), len(frames) + 1)
                self.assertIn("source/virtual_mcu.h", z.namelist())
                z.extractall(d)
            self.assertEqual(study_batch.execute(d / "plan.json", d / "result.json"), 0)
            self.assertEqual(json.loads((d / "result.json").read_bytes())["cases"][0]["result"], r)

    def test_firmware_really_changes_the_plant(self):
        try:
            native._compiler(None)
        except ValueError:
            self.skipTest("no C compiler")
        src = (native.ASSETS / "pcs_sequence.h").read_bytes().replace(b"s->stable>=60", b"s->stable>=100")
        self.assertNotEqual(native.plant_digest(src), native.plant_digest())
        _, initial, _ = self.get()
        d = project.fresh()
        _, custom = vp.simulate(d, dict(scenario="run", mcu={}, duration=1600), source=src)
        self.assertEqual(custom["metrics"]["run_ms"], initial["metrics"]["run_ms"] + 40.0)
        with self.assertRaisesRegex(ValueError, "可信源码"):
            vp.simulate(d, custom["settings"])
