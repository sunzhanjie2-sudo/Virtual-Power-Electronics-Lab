"""Virtual instrument checks against independent edges, raw arrays and the C plant."""

import csv
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import numpy as np

from sampling import native_controller, project, prototype
from sampling.bench_logic import Trial, modified
from sampling.instruments import Probe, Trigger, Rack, bounds, stats, lowpass, DIVS, LOGIC


class TriggerTests(unittest.TestCase):
    def test_first_edge_and_rearm(self):
        data = np.array([np.nan, 1, 1, 0, 1, 0, 1, 0])
        self.assertEqual(Trigger().find(data), 4)
        self.assertEqual(Trigger().find(data, start=5), 6)
        self.assertEqual(Trigger(edge="下降沿").find(data), 3)
        self.assertEqual(Trigger(edge="任一边沿").find(data), 3)
        self.assertIsNone(Trigger().find(data, stride=2))
        self.assertIsNone(Trigger().find([0, np.nan, 1]))
        self.assertEqual(Trigger().find([0, 0.49, 0.5, 0.5]), 2)

    def test_windows_and_pulse_duration(self):
        y = [0, 1, 0, 0, 1, 1, 1, 1, 0]
        self.assertEqual(Trigger(edge="进入窗口", level=1, upper=2).find(y), 1)
        self.assertEqual(Trigger(edge="离开窗口", level=1, upper=2).find(y), 2)
        self.assertEqual(Trigger(edge="高脉宽 ≥", width_ms=0.3).find(y), 7)
        self.assertIsNone(Trigger(edge="高脉宽 ≥", width_ms=0.3).find([0, 1, 1, np.nan, 1, 1]))
        self.assertEqual(Trigger(edge="低脉宽 ≥", width_ms=0.2).find(y), 4)
        self.assertEqual(Trigger(edge="高脉宽 ≥", width_ms=0.25).find([0, 1, 1, 1, 1, 1, 1], stride=2), 6)
        with self.assertRaises(ValueError):
            Trigger(edge="进入窗口", level=3, upper=2)
        with self.assertRaises(ValueError):
            Trigger(pre=101)
        with self.assertRaises(ValueError):
            Trigger(level=math.inf)

    def test_timebase_edges(self):
        idx = DIVS.index(50)
        self.assertEqual(bounds(40000, 10810, idx, 30), (10660, 11160))
        self.assertEqual(bounds(40000, 18003, idx, 70), (17653, 18153))
        self.assertEqual(bounds(40000, 44, idx, 70), (0, 500))
        self.assertEqual(bounds(40000, 39990, idx), (39500, 40000))
        self.assertEqual(bounds(40000, 30000, 0), (0, 40000))

    def test_rc_response_and_metrics(self):
        y = lowpass(np.r_[0.0, np.ones(20)], 100)
        self.assertAlmostEqual(y[10], 1 - math.exp(-2 * math.pi * 0.1), places=12)
        x = np.arange(1000)
        a = 3 * np.cos(2 * math.pi * x / 200)
        m = stats(a, x)
        self.assertAlmostEqual(m["rms"], 3 / math.sqrt(2), places=12)
        self.assertEqual(m["pp"], 6)
        self.assertAlmostEqual(m["hz"], 50, delta=0.15)
        self.assertNotIn("hz", stats(np.ones(12), x[:12]))
        self.assertEqual(stats(np.array([np.nan]), [0]), {})


@unittest.skipUnless(native_controller.plant_host(), "build C host first")
class LabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tr = Trial.solve(project.fresh(), {"scenario": "dsp_run"})

    def test_channel_numbers_and_independent_csv(self):
        r = Rack()
        r.attach(self.tr)
        r.connect(1, Probe("grid_v", gain=2, offset=-1))
        r.connect(6, Probe("grid_relay", invert=True))
        self.assertEqual(len(r.slots), 8)
        tr = self.tr
        np.testing.assert_array_equal(r.source("CH2"), tr.signals["grid_v"][2] * 2 - 1)
        np.testing.assert_array_equal(r.source("CH7"), 1 - tr.signals["grid_relay"][2])
        r.save_ref()
        r.connect(1, None)
        self.assertEqual(len(r.reference), 2)
        self.assertEqual(r.active()[0][0], 6)
        self.assertEqual(Trigger(edge="下降沿").find(r.source("CH7")), 10930)
        with self.assertRaises(ValueError):
            r.source("CH2")
        with TemporaryDirectory() as temp:
            dst = Path(temp) / "window.csv"
            r.stride = 5
            r.export(dst, (10922, 10932))
            with dst.open(encoding="utf-8-sig") as f:
                hdr, *rows = list(csv.reader(f))
            self.assertTrue(hdr[1].startswith("CH7"))
            self.assertEqual(rows, [["1092.5", "1"], ["1093", "0"]])

    def test_differential_domains_and_filter(self):
        t = self.tr
        y = Probe("bus_v", "pv1_input_v", invert=True).measure(t)
        np.testing.assert_array_equal(y, t.signals["pv1_input_v"][2] - t.signals["bus_v"][2])
        for p in (
            Probe("bus_v", "grid_v"),
            Probe("pin_ileak", "pin_vg"),
            Probe("bus_v", "bus_v"),
            Probe("ac_enabled", ac=True),
            Probe("grid_v", bandwidth=5000),
            Probe("pre_a", gain=math.nan),
        ):
            with self.assertRaises(ValueError):
                p.measure(t)
        np.testing.assert_allclose(Probe("grid_rms", ac=True).measure(t), 0)
        self.assertEqual(self.tr.reading("grid_relay", 10810), "分")
        self.assertEqual(self.tr.reading("grid_relay", 10930), "合")
        self.assertEqual(self.tr.tick, 14440)

    def test_restore_keeps_sparse_leads_and_rejects_partial_changes(self):
        r = Rack()
        r.attach(self.tr)
        r.connect(5, Probe("bus_v", "pv1_input_v", invert=True, scale=30))
        r.stride = 5
        opts = r.setup(Trigger(source="CH6"), 3, LOGIC, True)
        r.connect(5, None)
        trig, base, di, overlay = r.restore(opts)
        self.assertEqual((trig.source, base, r.stride, di, overlay), ("CH6", 3, 5, list(LOGIC), True))
        self.assertTrue(r.slots[5].invert)
        for bad in (
            {"slots": [None] * 8},
            {"timebase": 99},
            {"digital": [1] * 16},
            {"stride": 3},
            {"trigger": {"pre": 101}},
        ):
            with self.assertRaises(ValueError):
                r.restore({**opts, **bad})
            self.assertEqual(r.slots[5].minus, "pv1_input_v")

    def test_manual_sequence_and_sources(self):
        cfg = prototype.normalize({"scenario": "manual", "dsp": {}})
        for k, a in [
            (0, "pv_off"),
            (0, "grid_loss"),
            (0, "supply_only"),
            (1000, "grid_back"),
            (1100, "pv_on"),
            (1500, "start"),
            (21500, "pv_off"),
            (28000, "pv_on"),
        ]:
            cfg = modified(cfg, a, k)
        t = Trial.solve(project.fresh(), cfg)
        self.assertEqual(t.r["metrics"]["terminal"], "正常运行")
        self.assertEqual(t.signals["grid_rms"][2][999], 0)
        self.assertEqual(t.signals["grid_rms"][2][1000], 230)
        self.assertEqual(t.signals["ac_enabled"][2][1000], 0)
        y = t.signals["pv_w"][2]
        self.assertGreater(y[20000], 1400)
        self.assertLess(abs(y[26000]), 5)
        self.assertGreater(y[37000], 1400)
        self.assertGreater(t.signals["ibat_total"][2][26000], t.signals["ibat_total"][2][20000])
        for k in ("grid_relay_cmd", "grid_relay"):
            self.assertIn(k, t.signals)

    def test_real_trip_and_half_clock(self):
        t = Trial.solve(project.fresh(), {"scenario": "trip", "dsp": {}})
        tr = Trigger(source="trip")
        self.assertEqual(tr.find(t.signals["trip"][2]), 18003)
        self.assertEqual(tr.find(t.signals["trip"][2], stride=2), 18004)
        self.assertEqual(t.signals["ac_enabled"][2][18003], 0)
        self.assertEqual(t.signals["ac_request"][2][18003], 1)
