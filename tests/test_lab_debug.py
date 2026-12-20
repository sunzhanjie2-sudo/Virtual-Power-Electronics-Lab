"""Behavior, evidence and release gates for autonomous debugging."""

import json
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from sampling import (
    dsp,
    lab_batch,
    lab_debug as debug,
    native_controller,
    project,
    prototype,
)


class Guards(unittest.TestCase):
    def test_legacy_default_and_bounds(self):
        self.assertEqual([dsp.normalize({})[k] for k in debug.KNOBS], [0.0, 0.0])
        for k, v in (
            ("bdc_comp", -1),
            ("inv_comp", 4.001),
            ("bdc_comp", True),
            ("inv_comp", float("nan")),
        ):
            with self.assertRaises(ValueError):
                dsp.normalize({k: v})

    def test_scope_and_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            for kw in (
                {"scenario": "dsp_leak"},
                {"events": [dict(ms=800, action="trip")]},
                {"duration": 2000},
                {"firmware_sha256": "0" * 64},
            ):
                d = debug.demo()
                d["prototype"].update(kw)
                with self.assertRaises(ValueError):
                    debug.execute(d, Path(tmp) / "no")
            s = debug.Session(debug.demo(), Path(tmp) / "a", stop=lambda: True)
            r = s.run()
            self.assertEqual(r["verdict"], "cancelled")
            self.assertFalse(r["steps"])
            self.assertIsNone(r["recommendation"])
            with self.assertRaises(FileExistsError):
                s.run()

    def test_does_not_accept_protection_edits(self):
        s = debug.Session(debug.demo(), "unused")
        for key in ("inv_dead_ns", "leak_ma", "gate_ns", "mod_limit", "power_w"):
            with self.assertRaises(ValueError):
                s.experiment("candidate", "x", "x", **{key: 0})

    def test_c_copy_changes_exactly_two_definitions(self):
        with tempfile.TemporaryDirectory() as t:
            src = debug.firmware(dict(bdc_comp=0.75, inv_comp=3), Path(t))
            original = (native_controller.ASSETS / "pcs_sequence.h").read_bytes()
            self.assertEqual(
                src.replace(
                    b"BDC_COMP(io) 0.75", b"BDC_COMP(io) ((io)->bdc_comp)"
                ).replace(b"INV_COMP(io) 3.0", b"INV_COMP(io) ((io)->inv_comp)"),
                original,
            )

    def test_one_cycle_integral_uses_interval_end_and_voltage_squared(self):
        spec = dict(grid_hz=50, capacitance=0.002)
        a = np.zeros((201, len(prototype.S) + len(dsp.CHANNELS)))
        a[:, prototype.S["bus_v"]] = 400
        a[-1, prototype.S["bus_v"]] = 390
        a[0, prototype.S["bdc_w"]] = 200000
        a[1:, prototype.S["bdc_w"]] = 500
        a[:, len(prototype.S) + list(dsp.CHANNELS).index("inv_dc_w")] = 895
        b = debug.power_balance(a, spec, 200)
        self.assertAlmostEqual(b["delta_j"], -7.9)
        self.assertAlmostEqual(b["cap_w"], -395)
        self.assertAlmostEqual(b["ports_w"], -395)
        self.assertIsNone(debug.power_balance(a, spec, 199))


@unittest.skipUnless(native_controller.plant_host(), "build C host first")
class InSimulation(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.out = Path(t.name) / "debug"

    def test_repairs_stress_and_preserves_original(self):
        d = debug.demo()
        before = deepcopy(d)
        r = debug.execute(d, self.out)
        self.assertEqual(d, before)
        self.assertEqual(r["outcome"], "repaired", r["notes"])
        self.assertEqual(len(r["checks"]), 5)
        base = r["steps"][0]
        self.assertEqual(base["fault_ms"], 1525.0)
        self.assertLess(base["balance"]["delta_j"], 0)
        self.assertEqual(base["end_w"], 0)
        self.assertNotEqual(base["measured_w"], base["end_w"])
        chosen = r["steps"][r["selected"] - 1]
        self.assertEqual(chosen["stage"], "candidate")
        self.assertLess(chosen["error_w"], 12)
        self.assertIsNone(chosen["fault_ms"])
        for name in ("inv_dead_ns", "bdc_dead_ns"):
            self.assertEqual(chosen["params"][name], base["params"][name])
        self.assertEqual(r["checks"][1]["timing"]["leak_to_block_us"], 528.125)
        if r["rebuild"]["state"] != "未检测到编译器":
            self.assertEqual(r["rebuild"]["state"], "逐帧一致")
        actual = project.read(self.out / "recommended.json")
        for k in debug.KNOBS:
            actual["prototype"]["dsp"][k] = 0
        self.assertEqual(actual, project.read(self.out / "base.json"))
        self.assertIn("trial-01.csv", (self.out / "report.html").read_text("utf-8"))
        self.assertEqual(json.loads((self.out / "result.json").read_text("utf-8")), r)
        self.assertEqual(
            lab_batch.digest(self.out / "recommended.json"),
            r["files"]["recommended.json"],
        )

    def test_healthy_and_user_gate_veto(self):
        d = debug.demo()
        d["prototype"]["dsp"].update(bdc_dead_ns=0, inv_dead_ns=0)
        r = debug.execute(d, self.out)
        self.assertEqual(r["outcome"], "healthy", r["notes"])
        self.assertEqual(len(r["steps"]), 1)
        self.assertIsNone(r["recommendation"])
        case = dict(
            name="stricter",
            scenario="dsp_run",
            duration_ms=2100,
            limits={"dsp.measured_w": [6200, 6201]},
        )
        folder = self.out / "failed"
        lab_batch.execute(
            debug.demo(), dict(format=lab_batch.FORMAT, cases=[case]), folder
        )
        data, criteria = debug.from_case(folder / "result.json", 1)
        r = debug.execute(data, self.out / "strict", original=criteria)
        self.assertEqual(r["verdict"], "fail")
        self.assertIsNone(r["recommendation"])
        self.assertEqual(r["checks"][-1]["verdict"], "fail")
        self.assertFalse((self.out / "strict" / "recommended.json").exists())
        (folder / "case-01" / "project.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            debug.from_case(folder / "result.json", 1)

    def test_inv_only_and_portable_runtime(self):
        d = debug.demo()
        d["prototype"]["dsp"]["bdc_dead_ns"] = 0.0
        with patch.object(
            native_controller, "_compiler", side_effect=ValueError("absent")
        ):
            r = debug.execute(d, self.out)
        self.assertEqual(r["outcome"], "repaired", r["notes"])
        self.assertEqual(set(r["recommendation"]), {"dsp.inv_comp"})
        self.assertEqual(r["rebuild"]["state"], "未检测到编译器")
        self.assertFalse((self.out / "recompiled.json").exists())
