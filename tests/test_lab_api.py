"""Engineering and orchestration checks of the desktop/headless contract."""

import csv
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from sampling import (
    lab_batch as batch,
    lab_presets as presets,
    native_controller,
    project,
)
from sampling.lab import Lab

ROOT = Path(__file__).resolve().parents[1]


class Plans(unittest.TestCase):
    def test_valid_examples_and_scan_isolation(self):
        for file in (ROOT / "示例" / "AI试验").glob("*.json"):
            data, plan = batch.read_plan(file)
            self.assertEqual(data["topology"], "dc_single")
            self.assertTrue(batch.expand(plan))
        plan = presets.example("tune")
        rows = batch.expand(plan)
        self.assertEqual(len(rows), 6)
        self.assertEqual(
            [row["set"]["dsp.kp"] for _, row in rows], [1.6, 1.6, 2.2, 2.2, 2.8, 2.8]
        )
        self.assertTrue(all(c["scenario"] == "dsp_leak" for _, c in rows[1::2]))
        self.assertEqual(plan, presets.example("tune"))

    def test_bad_input(self):
        for text in ('{"key":1,"key":2}', '{"key":NaN}'):
            with self.assertRaises(ValueError):
                batch.loads(text)
        for case in (
            {"set": []},
            {"sweep": {"x": [1, 1]}},
            {"sweep": {"x": [True]}},
            {"minimize": "x"},
            {"source": "do-not-run.c"},
        ):
            with self.assertRaises(ValueError):
                batch.expand(dict(format=batch.FORMAT, cases=[dict(name="x", **case)]))
        with self.assertRaises(ValueError):
            batch.limits({"limits": {"x": [5, 3]}})
        with self.assertRaises(ValueError):
            batch.windows({"windows": {"../key": {}}})
        with self.assertRaises(ValueError):
            batch.expand(
                dict(
                    format=batch.FORMAT,
                    cases=[
                        dict(
                            name="a",
                            sweep={"dsp.kp": list(range(25))},
                            minimize="dsp.peak_bridge_a",
                            verify=presets.leak(),
                        )
                    ],
                )
            )
        with self.assertRaises(ValueError):
            Lab(project.fresh("ac_three"))

    def test_refuse_overwrite_and_unsupported_values(self):
        base = project.fresh()
        lab = Lab(base)
        for k, v in (
            ("power.phases", 0),
            ("power.bus_cap_uf", float("nan")),
            ("dsp.cycles", False),
            ("trial.duration", 12),
            ("power.mos_v", 100),
        ):
            with self.assertRaises(ValueError):
                lab.set(k, v)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.assertEqual(batch.cli("missing", None, out), 3)
            self.assertEqual(list(out.iterdir()), [])
            result = batch.execute(
                base, presets.example("tune"), out / "cancel", stop=lambda: True
            )
            self.assertEqual(result["verdict"], "cancelled")
            self.assertFalse(result["best"])

    def test_case_errors_do_not_bypass_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = dict(
                format=batch.FORMAT, cases=[dict(name="<img src=x>", set={"src": 1})]
            )
            result = batch.execute(project.fresh(), plan, tmp + "/error")
            self.assertEqual(result["verdict"], "error")
            self.assertNotIn(
                "<img src=x>", Path(tmp, "error/report.html").read_text("utf8")
            )


@unittest.skipUnless(native_controller.plant_host(), "build C host first")
class LiveLab(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.input = project.read(ROOT / "示例/双DSP/01-6kW并网.json")
        cls.lab = Lab(cls.input).run("dsp_run", duration_ms=2100)

    def test_native_charge_and_overview(self):
        cap = self.lab.probe("Cdc.current", "VBUS", "Ldc1", "LPV2", "Q2.gate").capture(
            1983.3, 2003.3
        )
        dt = np.diff(cap.ticks) * 1e-4
        i = cap.traces[0][2][:-1]
        v = cap.traces[1][2]
        np.testing.assert_allclose(i * dt, 0.00272 * np.diff(v), atol=1e-12)
        rms = np.sqrt(np.dot(dt, i**2) / dt.sum())
        self.assertAlmostEqual(rms, 16.65915447, places=6)
        self.assertAlmostEqual(cap.measure("cap_a", "rms"), rms, places=7)
        self.assertAlmostEqual(
            self.lab.measure("cap_a", "rms", 1983.3, 2003.3, "overview"), rms, places=7
        )
        self.assertAlmostEqual(
            self.lab.measure("bus_ripple_v", "pp", 1983.3, 2003.3), 18.14856, places=4
        )
        self.assertIn("Q2", self.lab.catalog()["signals"]["bdc1_low_gate"]["aliases"])
        self.assertNotIn("bdc3_a", self.lab.catalog()["signals"])

    def test_invalid_windows_and_stale_run(self):
        for k, x, y in (
            ("Q7", 0, 5),
            ("grid_v", -1, 5),
            ("VBUS", 4, 100),
            ("VBUS", 2100, 2101),
        ):
            with self.assertRaises(ValueError):
                self.lab.probe(k).capture(x, y)
        with self.assertRaises(ValueError):
            self.lab.probe("QH1", "qh1_gate").capture(0, 1)
        with self.assertRaises(ValueError):
            self.lab.probe("Q1").capture(0, 1.01, "overview")
        lab = Lab(self.input).run("manual", duration_ms=100, events=[])
        lab.set("dsp.kp", 2.8)
        with self.assertRaises(ValueError):
            lab.measure("bus_v", "mean", 0, 1)

    def test_leak_and_fault_and_replay(self):
        data = deepcopy(self.input)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "lab"
            summary = batch.execute(data, presets.example("stress"), folder)
            self.assertEqual(summary["verdict"], "fail")
            self.assertEqual(data, self.input)
            steady, leak, fault = summary["cases"]
            self.assertEqual(
                [steady["verdict"], leak["verdict"], fault["status"], fault["verdict"]],
                ["pass", "pass", "ok", "fail"],
            )
            self.assertEqual(len(steady["windows"]["drive"]["signals"]), 16)
            self.assertEqual(steady["windows"]["drive"]["derived"]["overlap_us"], 0)
            self.assertEqual(
                leak["timing"],
                dict(
                    leak_to_block_us=528.125,
                    leak_to_disable_us=600.0,
                    leak_to_lock_us=1000.0,
                    leak_to_relay_us=12600.0,
                ),
            )
            self.assertEqual(leak["windows"]["off"]["derived"]["any_drive_us"], 0.0)
            self.assertEqual(fault["metrics"]["first_fault_ms"], 1525)
            self.assertEqual(fault["metrics"]["reason"], "母线欠压")
            for row in summary["cases"]:
                d = folder / row["folder"]
                for name, h in row["files"].items():
                    self.assertEqual(batch.digest(d / name), h)
                with (d / "trace-01.csv").open(encoding="utf-8-sig") as f:
                    self.assertEqual(
                        sum(1 for _ in csv.reader(f)) - 1,
                        next(iter(row["windows"].values()))["rows"],
                    )
            base, replay = batch.read_plan(folder / "plan.json")
            replay["cases"] = replay["cases"][1:2]
            again = batch.execute(base, replay, Path(tmp) / "repeat")
            self.assertEqual(again["cases"][0]["files"], leak["files"])

    def test_sweep_ranks_only_passing_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "results"
            plan = presets.example("sweep")
            plan["cases"][0]["minimize"] = "bus.bus_v.pp"
            plan["cases"][0]["limits"]["bus.bus_ripple_v.pp"] = [17, 20]
            r = batch.execute(self.input, plan, out)
            self.assertEqual(r["best"][0]["folder"], "case-02")
            self.assertEqual(r["verdict"], "fail")
            self.assertEqual(
                json.loads((out / "result.json").read_text("utf8"))["best"], r["best"]
            )

    def test_manual_no_false_pass_and_limit_with_missing_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = dict(scenario="manual", duration_ms=100, events=[])
            plan = dict(
                format=batch.FORMAT,
                cases=[
                    dict(c, name="自由"),
                    dict(
                        c, name="缺少时序", limits={"timing.leak_to_block_us": [0, 1]}
                    ),
                    dict(c, name="拼写", limits={"dsp.xyz": [0, 1]}),
                ],
            )
            result = batch.execute(self.input, plan, Path(tmp) / "test")
            self.assertEqual(
                [r["verdict"] for r in result["cases"]], ["unrated", "fail", "error"]
            )
