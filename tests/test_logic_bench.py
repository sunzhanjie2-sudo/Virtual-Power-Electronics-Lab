"""Check results at C task and plant boundaries independently of the GUI."""

import csv
import io
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import numpy as np

from sampling import native_controller as native, project, prototype as vp
from sampling.bench_logic import Trial, modified, reset_checks, supported, GROUPS, PAIRS, SIGNALS


class Programs(unittest.TestCase):
    def test_action_lists_cover_model(self):
        self.assertEqual(set().union(*GROUPS.values()), set(vp.ACTIONS))

    def test_edit_one_stimulus_retains_rest_of_program(self):
        cfg = vp.normalize({"scenario": "recovery"})
        earlier = modified(cfg, "reset", 20400, 3)
        self.assertEqual(
            vp.timeline(earlier),
            [(200, "on"), (18000, "grid_loss"), (20000, "grid_back"), (20400, "reset"), (22300, "start")],
        )
        self.assertEqual(vp.timeline(cfg)[3], (21800, "reset"))
        self.assertEqual(vp.timeline(modified(earlier, replace_index=3))[-1], (22300, "start"))
        self.assertEqual(earlier["scenario"], "manual")
        with self.assertRaises(ValueError):
            modified(cfg, "reset", 0.5)
        with self.assertRaises(ValueError):
            modified(cfg, "reset", 40001)

    def test_unsupported_topologies_are_not_substituted(self):
        for top in project.TOPS:
            self.assertEqual(supported(project.fresh(top)), top == "dc_single")
        d = project.fresh()
        for i in (1, 2):
            d["power"]["dc_single"]["battery_topology"] = i
            self.assertFalse(supported(d))


@unittest.skipUnless(native.plant_host(), "Build C runtime before integration tests")
class LogicTests(unittest.TestCase):
    def setUp(self):
        self.d = project.fresh()

    def test_boot_without_start(self):
        tr = Trial.solve(self.d, {"scenario": "standby_power", "duration": 400})
        self.assertTrue(tr.r["accepted"])
        self.assertFalse(np.any(tr.a[:, 12:14]))
        tr.seek(1200)
        self.assertIn("等待启动", tr.explain())
        cfg = modified(tr.cfg, "start", 1200)
        start = Trial.solve(self.d, cfg)
        self.assertEqual(start.a[1200, 1], 4)
        self.assertEqual(start.a[1200, 12], 1)
        np.testing.assert_array_equal(start.a[:1200], tr.a[:1200])

    def test_command_feedback_and_supervisor_image(self):
        tr = Trial.solve(self.d, {})
        self.assertEqual(tr.pairs["grid_relay"][0], (10800, 10920))
        tr.seek(10920)
        self.assertEqual(tr.reading("grid_relay"), "合")
        self.assertFalse(int(tr.a[10920, vp.S["sampled_contacts"]]) & 4)
        self.assertEqual(tr.reading("ac_enabled"), "0")
        tr.seek(10930)
        self.assertEqual(tr.reading("ac_enabled"), "1")

    def test_early_reset_rejected_and_no_automatic_restart(self):
        cfg = modified(vp.normalize({"scenario": "recovery"}), "reset", 20400, 3)
        t = Trial.solve(self.d, cfg)
        t.seek(20400)
        self.assertIn("复位被拒", t.explain())
        self.assertIn("41 / 80", t.explain())
        self.assertEqual(t.r["metrics"]["terminal"], "故障锁定")
        # First valid scan at 2000 ms counts as 1. A second start is required after reset.
        t = Trial.solve(self.d, modified(cfg, "reset", 20790))
        self.assertEqual(t.a[20790, 1], 12)
        self.assertEqual(t.a[22300, 1], 3)
        self.assertEqual(t.a[27110, 1], 10)

    def test_precharge_timeout_is_relative_to_entry(self):
        for cfg, start in (
            (vp.normalize({"scenario": "cycle"}), 107),
            (modified(vp.normalize({"scenario": "standby_power"}), "start", 5000), 500),
        ):
            with self.subTest(start=start):
                t = Trial.solve(self.d, {**cfg, "rpre": 200})
                self.assertEqual(np.flatnonzero(t.a[:, vp.S["state"]] == 4)[0], start * 10)
                self.assertEqual(t.r["metrics"]["first_fault_ms"], start + 950)
                self.assertIn(f"{start + 950} ms（限时 950 ms）", t.explain())
                self.assertIn(t.reading("vbus_feedback"), t.explain())
                self.assertIn("194.0 V", t.explain())

    def test_short_trip_is_visible_before_task(self):
        t = Trial.solve(self.d, {"scenario": "trip"})
        t.seek(18003)
        self.assertEqual(t.reading("trip"), "1")
        self.assertEqual(t.reading("ac_request"), "1")
        self.assertEqual(t.reading("ac_enabled"), "0")
        self.assertEqual(t.reading("state"), "正常运行")
        self.assertEqual(t.adjacent(1), 18010)
        t.seek(18010)
        self.assertEqual(t.reading("ac_request"), "0")
        self.assertEqual(t.reading("reason"), "外部 Trip")
        self.assertIn("Trip 未撤除", reset_checks(t.a[t.tick], t.r["inputs"]))
        self.assertEqual(t.adjacent(-1), 18003)

    def test_pin_and_old_conversion_do_not_merge(self):
        cfg = {
            "scenario": "manual",
            "duration": 600,
            "events": [dict(ms=20, action="on"), dict(ms=300, action="adc_loss")],
        }
        t = Trial.solve(self.d, cfg)
        self.assertTrue(np.isnan(t.signals["age"][2][0]))
        self.assertTrue(np.isnan(t.signals["code"][2][0]))
        self.assertEqual(t.a[3001, 6], t.a[3040, 6])
        self.assertGreater(t.a[3040, vp.S["pin_v"]], t.a[3001, vp.S["pin_v"]])
        self.assertAlmostEqual(t.a[3040, vp.S["sample_age_us"]] - t.a[3001, vp.S["sample_age_us"]], 3900.0)
        t.seek(3040)
        self.assertIn("过期", t.reading("code"))
        self.assertEqual(t.reading("fresh"), "0")

    def test_resistance_change_explains_timeout(self):
        ok = Trial.solve(self.d, {"scenario": "cycle", "rpre": 47})
        bad = Trial.solve(self.d, {"scenario": "cycle", "rpre": 200})
        self.assertTrue(ok.r["accepted"])
        self.assertFalse(bad.r["accepted"])
        self.assertEqual(bad.tick, 10570)
        self.assertAlmostEqual(bad.a[10570, 5], 154.6875)
        self.assertIn("194.0 V", bad.explain())
        self.assertAlmostEqual(bad.signals["branch_a"][2][2000], 0.0)

    def test_real_mcu_and_export(self):
        cfg = vp.normalize({"scenario": "run", "duration": 1600, "mcu": {}})
        self.d[vp.ROUTE] = cfg
        tr = Trial.solve(self.d, cfg)
        self.assertTrue(tr.matches(self.d))
        self.assertTrue(all(k in tr.signals for group in (*PAIRS.values(), *SIGNALS.values()) for k in group))
        frame = tr.frames[tr.frames[:, 12] == 1][0]
        self.assertTrue(np.isnan(tr.signals["active_cmp"][2][0]))
        k = round(frame[13] / 100) + 2
        prior = tr.frames[(tr.frames[:, 12] == 1) & (tr.frames[:, 13] < 100 * k)]
        self.assertEqual(tr.signals["active_cmp"][2][k], prior[-1, 9])
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "trial.zip"
            tr.export(output, self.d)
            with ZipFile(output) as z:
                header = next(csv.reader(io.StringIO(z.read("waveforms.csv").decode())))
                self.assertEqual(tuple(header), vp.COLUMNS)
                self.assertIn("mcu_frames.csv", z.namelist())
            self.d["power"]["dc_single"]["bus_cap_uf"] += 500
            self.assertFalse(tr.matches(self.d))
            with self.assertRaises(ValueError):
                tr.export(output, self.d)
