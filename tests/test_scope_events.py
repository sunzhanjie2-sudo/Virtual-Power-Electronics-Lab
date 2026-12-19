"""MSO time base, trigger, replay and export against independent reference channels."""

import copy
import csv
from pathlib import Path
import tempfile
import unittest

import numpy as np

from sampling import project, native_controller, switch_record, scope_data
from sampling.bench_logic import Trial
from sampling.instruments import DIVS, STEPS, Probe, Trigger, bounds, stats


class TimeAxis(unittest.TestCase):
    def test_original_settings_and_fractional_axis(self):
        self.assertEqual(DIVS[:11], (0, 1000, 500, 200, 100, 50, 20, 10, 5, 2, 1))
        self.assertEqual(STEPS[-1], "1 µs/div")
        a, b = bounds(40000, 20033.0725, len(DIVS) - 1, 70)
        self.assertAlmostEqual(b - a, 0.1)
        self.assertAlmostEqual(a + 0.07, 20033.0725)
        self.assertEqual(bounds(40000, 0, 8), (0, 50))
        self.assertEqual(bounds(40000, 40000, 8), (39950, 40000))

    def test_weighted_linear_and_digital_statistics(self):
        t = np.array([0, 0.001, 0.01, 0.04])
        # Linearly rising ramp from 0 to 4 in 4 µs, with clustered early samples.
        r = stats(t * 100, t, native=True)
        self.assertAlmostEqual(r["mean"], 2)
        self.assertAlmostEqual(r["rms"], 4 / np.sqrt(3))
        d = stats([0.0, 0.0, 1.0, 0.0], t, native=True, stepped=True)
        self.assertAlmostEqual(d["mean"], 0.75)
        self.assertAlmostEqual(d["rms"], np.sqrt(0.75))

    def test_native_trigger_uses_elapsed_time(self):
        t = np.array([0.0, 0.01, 0.012, 0.015, 0.03, 0.11, 0.18])
        gate = np.array([0, 1, 1, 1, 0, 1, 0])
        self.assertEqual(Trigger().find(gate, ticks=t), 0.01)
        self.assertEqual(Trigger().find(gate, start=0.011, ticks=t), 0.11)
        trig = Trigger(edge="高脉宽 ≥", width_ms=0.003)
        self.assertAlmostEqual(trig.find(gate, ticks=t), 0.14)
        self.assertIsNone(Trigger(edge="高脉宽 ≥", width_ms=0.009).find(gate, ticks=t))


@unittest.skipUnless(native_controller.plant_host(), "build C host first")
class ScopeEvents(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trial = Trial.solve(project.fresh(), dict(scenario="dsp_run", duration=2100))
        cls.e = scope_data.Events.load(cls.trial, 20033)

    def test_native_mapping_and_restart_match_full_replay(self):
        self.assertTrue(self.trial.checkpoints)
        slow = copy.copy(self.trial)
        slow.checkpoints = None
        raw = switch_record.read_window(slow, 20033, 80)
        keys = {
            "inv_active": "active",
            "inv_bypass": "bypass",
            "i_sample": "hold_iinv",
            "bridge_v": "bridge_v",
            "bridge_a": "bridge_a",
            "cf_a": "cf_a",
            "grid_a": "grid_a",
            "pin_iinv": "pin_iinv",
            "adc_iinv": "adc_iinv",
            "grid_v": "grid_v",
            "time_us": "time_us",
            "capture": "capture",
        }
        for i in (1, 2):
            keys.update(
                {
                    f"pv{i}_gate": f"gate{i}",
                    f"bdc{i}_gate": f"high{i}",
                    f"bdc{i}_a": f"leg{i}",
                    f"pv{i}_a": f"ib{i}",
                }
            )
        for name, ref in keys.items():
            np.testing.assert_allclose(self.e.signals[name], raw[ref], atol=1e-12, rtol=0, err_msg=name)
        np.testing.assert_array_equal(self.e.signals["inv_blank"], raw["state"] == 3)
        self.assertNotIn("bdc3_gate", self.trial.signals)
        self.assertNotIn("bdc3_a", self.e.signals)

    def test_full_cycle_peak_to_peak_and_capture(self):
        a, b = self.e.period(20033, [(0, Probe("bridge_a"))])
        self.assertAlmostEqual(a, 20032.75)
        self.assertAlmostEqual((b - a) * 100, 1000 / 24)
        # Same positive-crest carrier as the independent LCL deck.
        for name, ref in (("bridge_a", 5.0793721), ("grid_a", 0.2888021), ("cf_a", 5.1722162)):
            self.assertAlmostEqual(self.e.peak_to_peak(Probe(name), a, b), ref, delta=0.004)
        self.assertTrue(np.isclose(self.e.marks, 20033.0725, rtol=0, atol=1e-9).any())
        s = self.e.signals
        jumps = np.flatnonzero(np.diff(s["i_sample"])) + 1
        self.assertTrue(np.all(s["capture"][jumps]))
        self.assertGreater(len(jumps), 140)
        np.testing.assert_allclose(s["i_sample"][jumps], s["pin_iinv"][jumps])
        published = np.searchsorted(s["time_us"], s["time_us"][jumps] + 37.75)
        np.testing.assert_allclose(s["hold_iinv"][published], s["i_sample"][jumps])

    def test_current_window_probe_and_export(self):
        e = self.e
        p = Probe("bridge_v", minus="lcl_v", invert=True, gain=2, offset=3)
        p.check(self.trial)
        np.testing.assert_allclose(e.trace(p), 3 - 2 * e.signals["l1_v"])
        cond = Probe("bridge_a", bandwidth=20000)
        self.assertLess(np.ptp(e.trace(cond)), np.ptp(e.signals["bridge_a"]))
        probes = [(2, Probe("bridge_a")), (4, Probe("inv_active")), (7, Probe("grid_relay"))]
        ticks, rows = e.window(probes, 20032.001, 20033.999)
        self.assertAlmostEqual(ticks[0], 20032.001)
        self.assertAlmostEqual(ticks[-1], 20033.999)
        self.assertTrue((np.diff(ticks) > 0).all())
        self.assertTrue(np.all(rows[2][2] == 1))
        hit = e.find(Trigger("inv_active"), Probe("inv_active"), 20033)
        self.assertGreater(hit, 20033)
        self.assertLess(hit, 20033.42)
        self.assertEqual(scope_data.sample(e.ticks, e.signals["inv_active"], hit, True), 1.0)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "window.csv")
            scope_data.export(path, self.trial, ticks, rows, False, e.marks)
            with path.open(encoding="utf-8-sig") as file:
                header, *data = csv.reader(file)
            self.assertIn("CH3", header[1])
            self.assertIn("CH8", header[3])
            y = np.array(data, float)
            np.testing.assert_allclose(y[:, 0], ticks / 10, rtol=0, atol=1e-10)
            np.testing.assert_allclose(y[:, 1], rows[0][2])
            np.testing.assert_allclose(
                y[y[:, -1] == 1, 0], [2003.20725, 2003.30725], rtol=0, atol=1e-10
            )

    def test_cache_boundaries_and_na(self):
        for tick in (0, self.trial.stop):
            e = scope_data.Events.load(self.trial, tick)
            lo, hi = bounds(self.trial.stop, tick, 8)
            self.assertTrue(e.covers(self.trial, lo, hi))
            ticks, rows = e.window([(0, Probe("i_sample")), (1, Probe("hold_vbus"))], lo, hi)
            self.assertEqual(ticks[-1], hi)
            if tick == 0:
                for _, _, values in rows:
                    self.assertTrue(np.isnan(values).all())
