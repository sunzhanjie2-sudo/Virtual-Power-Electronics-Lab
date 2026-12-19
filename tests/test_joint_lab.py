"""Independent discrete, timing, signal and actual C regression checks for F6."""

from copy import deepcopy
import io
import json
import math
from pathlib import Path
import tempfile
from threading import Event
import unittest
from zipfile import ZipFile

import numpy as np

from sampling import (
    joint_export,
    joint_sim as lab,
    lab_scope as scope,
    project,
    study_batch,
    virtual_fra as vf,
    frequency_response as fra,
)
from sampling.native_controller import _prebuilt


class Injection(unittest.TestCase):
    def test_bode_clears_previous_empty_message(self):
        from matplotlib.figure import Figure
        from sampling.scope_view import bode

        fig = Figure()
        frame = fig, fig.canvas
        for _ in range(3):
            bode(frame, [])
            self.assertEqual(len(fig.texts), 1)
        curve = dict(
            frequency_hz=[10, 100],
            magnitude_db=[9, -11],
            phase_deg=[-85, -130],
            gain_crossings=[],
            phase_crossings=[],
        )
        bode(frame, [("test", curve)])
        self.assertFalse(fig.texts)
        self.assertEqual(len(fig.axes), 2)

    def test_single_rate_closed_loop_is_first_order_z_transform(self):
        # y[n+1] = .8 y[n] + .4 (r[n]-y[n])
        w = np.array([0.01, 0.31, 1.0, 2.0])
        h, radius = vf.inject([(np.array([[0.4]]), np.array([0.4]))], np.array([1.0]), w)
        np.testing.assert_allclose(h, 0.4 / (np.exp(1j * w) - 0.8), rtol=1e-12)
        self.assertAlmostEqual(radius, 0.4)

    def test_two_rates_against_time_stepping_and_synchronous_demodulation(self):
        w = 2 * math.pi * 37 / 1024
        steps = [(np.array([[a]]), np.array([b])) for a, b in ((0.70, 0.12), (0.58, 0.15))]
        h, rho = vf.inject(steps, np.ones(1), np.array([w]))
        drive = np.exp(1j * w * np.arange(2048))
        y = [0.0]
        for k, u in enumerate(drive):
            y.append(0.7 * y[-1] + 0.12 * u if k % 2 == 0 else 0.58 * y[-1] + 0.15 * u)
        response = np.vdot(drive[1024:], y[1024:-1]) / 1024
        self.assertAlmostEqual(abs(h[0] - response / (1 - response)), 0, places=11)
        self.assertAlmostEqual(rho, math.sqrt(0.7 * 0.58))

    def test_project_validation_and_no_commands_from_project(self):
        data = project.fresh()
        self.assertEqual(lab.fingerprint(data), lab.fingerprint(project.checked(data)))
        data[lab.ROUTE]["dc_single"] = lab.normalize({"fault": "stall", "stall_us": 179})
        self.assertEqual(data, project.checked(data))
        for key, value in (
            ("executable", "abc"),
            ("gm_db", -2),
            ("fault", "unknown"),
            ("shift_us", float("nan")),
        ):
            with self.assertRaises(ValueError):
                lab.normalize({key: value})
        with self.assertRaises(ValueError):
            lab.execute(project.fresh("dc_three"))
        cancel = Event()
        cancel.set()
        with self.assertRaises(ValueError):
            lab.execute(data, cancel=cancel)


class BranchMapping(unittest.TestCase):
    def test_voltage_balance_and_engineering_boundaries(self):
        from sampling import pv_sim

        data = project.fresh()
        values = data["power"]["dc_single"]
        values.update(pv2_low_v=260.0, pv1_share_pct=45.0)
        for branch in (1, 2):
            model, p = pv_sim.netlist(data, branch)
            duty, i = p["duty"], p["current_a"]
            self.assertEqual(p["input_w"], 900 if branch == 1 else 1100)
            part = {e["name"]: e for e in model["elements"]}
            self.assertAlmostEqual(
                p["input_v"] - i * (part["LPV"]["r_ser"] + part["PV"]["r_ser"]),
                duty * i / part["QPV"]["g_on"] + (1 - duty) * (420 + 1.3 + i / part["DPV"]["g_on"]),
            )
            self.assertAlmostEqual(420 / part["Req"]["r"], i * (1 - duty))
        values["pv1_share_pct"] = 100.0
        with self.assertRaises(ValueError):
            pv_sim.netlist(data, 2)
        with self.assertRaises(ValueError):
            pv_sim.netlist(project.fresh("ac_single"), 1)

    def test_constant_front_end_against_ideal_adc(self):
        from sampling import pv_sim

        data = project.fresh()
        _, p = pv_sim.netlist(data, 1)
        current = p["current_a"]
        axis = np.linspace(0.0, 192 / 45000, 384)
        signal = scope.Trace("LPV", "A", axis, np.full(len(axis), current))
        with tempfile.TemporaryDirectory() as root:
            result = pv_sim.capture(data, p, {"il_a": signal}, Path(root))
            np.testing.assert_allclose(result["pin_v"].y, 1.65 + 0.041 * current, atol=1e-9)
            self.assertEqual(result["code"].y[0], round((1.65 + 0.041 * current) * 4096 / 3.3))
            self.assertAlmostEqual(result["code"].t[0], 9.875e-6)
            self.assertEqual(len(result["adc_a"].y), 43)


class Waveform(unittest.TestCase):
    def test_nonuniform_segment_and_step_measurement(self):
        signal = scope.Trace("s", "A", np.array([0.0, 0.2, 1.0]), np.array([0.0, 0.2, 1.0]))
        m = scope.measure(signal, 0.1, 0.7)
        self.assertAlmostEqual(m["mean"], 0.4)
        self.assertAlmostEqual(m["rms"], math.sqrt((0.7**3 - 0.1**3) / 1.8))
        signal.step = True
        self.assertAlmostEqual(scope.measure(signal, 0.0, 1.0)["mean"], 0.16)
        self.assertAlmostEqual(signal.at(0.2), 0.2)

    def test_record_fft_and_alignment(self):
        t = np.linspace(0.0, 0.02, 2001)
        a = scope.Trace("a", "A", t, 2 * np.sin(math.tau * 500 * t))
        f, v = scope.spectrum(a, 0.0, 0.02)
        self.assertEqual(f[np.argmax(v)], 500)
        self.assertAlmostEqual(max(v), 2, places=4)
        b = scope.Trace("b", "A", t + 50e-6, a.y + 0.25)
        r = scope.compare(a, b, -50, 0.0, 0.02)
        self.assertAlmostEqual(r["bias"], -0.25)
        self.assertAlmostEqual(r["rms"], 0.25)
        with self.assertRaises(ValueError):
            scope.compare(a, b, 50000, 0.0, 0.02)
        b.unit = "V"
        with self.assertRaises(ValueError):
            scope.compare(a, b, 0, 0.0, 0.02)

    def test_csv_and_numeric_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "波形.csv"
            path.write_text("时间 / ms,桥侧_mA\n0,30\n2,2000\n", encoding="utf-8-sig")
            obj = scope.read_csv(path)
            target = io.BytesIO()
            scope.write_wfs(target, obj, "sample")
            out = scope.read_wfs(target)["ch1"]
            self.assertEqual(out.unit, "A")
            np.testing.assert_allclose(out.t, [0, 0.002])
            np.testing.assert_allclose(out.y, [0.03, 2])
            path.write_text("time_s,v\n1,2\n1,3\n")
            with self.assertRaises(ValueError):
                scope.read_csv(path)
            with self.assertRaises(ValueError):
                scope.read_wfs(path)

    def test_reject_object_archive(self):
        body = io.BytesIO()
        np.save(body, np.array(["x"], dtype=object))
        f = io.BytesIO()
        with ZipFile(f, "w") as z:
            z.writestr(
                "manifest.json",
                json.dumps(
                    dict(
                        format="waveform-scope",
                        version=1,
                        signals=[dict(id="a", axis="a", array="b", label="a", group="a", unit="A")],
                    )
                ),
            )
            z.writestr("a", body.getvalue())
        with self.assertRaises(ValueError):
            scope.read_wfs(f)


@unittest.skipUnless(_prebuilt(32), "requires packaged C controller")
class LiveController(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = project.fresh()
        cls.tuned = lab.execute(cls.data, "tune")

    def test_tuning_locks_hardware_and_rejects_first_nominal_pass(self):
        self.assertEqual(self.data, project.fresh())
        result = self.tuned
        rows = result["trials"]
        self.assertEqual(len(rows[0]["curve"]["delays_us"]), 5)
        self.assertTrue(rows[1]["accepted"])
        self.assertFalse(all(t["accepted"] for t in rows[2:6]))
        idx = result["selected"]
        self.assertGreaterEqual(idx, 6)
        verified = rows[idx : idx + 5]
        self.assertEqual(len(verified), 5)
        self.assertTrue(all(t["accepted"] for t in verified))
        self.assertEqual(len({t["run"]["native"]["controller"]["settings_sha256"] for t in verified}), 1)
        self.assertEqual(verified[1]["run"]["native"]["dc_link"]["bus_v"], 399.0)
        self.assertNotEqual(verified[1]["curve"]["worst_pm_deg"], verified[0]["curve"]["worst_pm_deg"])
        self.assertTrue(lab.summary(result)["accepted"])

    def test_ideal_sampling_reproduces_plain_f12_and_shift_is_not_replay(self):
        d = deepcopy(self.data)
        from sampling import controller_sil

        original = controller_sil.run(d)
        ideal = lab.execute(d, settings={"memory": "ideal"})["trials"][0]["run"]
        self.assertEqual(ideal["events"], original["events"])
        shifted = lab.execute(d, settings={"shift_us": 2})["trials"][0]["run"]
        self.assertEqual(shifted["events"][0].capture - ideal["events"][0].capture, 2000000)
        self.assertNotEqual(ideal["wave"]["grid_a"], shifted["wave"]["grid_a"])
        self.assertEqual(d, self.data)

    def test_fault_injection_drives_plant_and_scheduler(self):
        for kind in lab.FAULTS:
            with self.subTest(kind=kind):
                cfg = {"fault": kind, "length_us": 310, "stall_us": 250}
                run = lab.execute(self.data, "fault", cfg)
                base, altered = [t["run"] for t in run["trials"]]
                p = altered["probe"]
                self.assertTrue(p["hits_us"])
                self.assertTrue(all(45000 <= t < 45310 for t in p["hits_us"]))
                self.assertNotEqual(base["wave"]["bridge_a"], altered["wave"]["bridge_a"])
                self.assertEqual(base["wave"]["bridge_a"][:800], altered["wave"]["bridge_a"][:800])
                if kind == "stall":
                    self.assertGreater(altered["metrics"]["dropped"], 0)
                if kind == "freeze":
                    ids = [n for n, e in enumerate(altered["events"]) if e.capture / 1e6 in p["hits_us"]]
                    self.assertTrue(
                        all(altered["events"][n].code == altered["events"][ids[0] - 1].code for n in ids)
                    )
                if kind == "missing":
                    self.assertTrue(any(c and not v for t, c, v in p["carriers"]))
                if kind == "bias":
                    first = next(
                        n for n, e in enumerate(altered["events"]) if e.capture / 1e6 in p["hits_us"]
                    )
                    self.assertEqual(altered["events"][first].code - base["events"][first].code, 100)

    def test_export_review_and_f10_measurement(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "review.zip"
            joint_export.write(path, self.data, self.tuned)
            with ZipFile(path) as z:
                self.assertIsNone(z.testzip())
                self.assertIn("1/controller/pcs_current.c", z.namelist())
                self.assertEqual(json.loads(z.read("summary.json"))["selected"], self.tuned["selected"])
                self.assertIn("pwm_drive", scope.read_wfs(io.BytesIO(z.read("1/capture.wfs"))))
            trial = self.tuned["trials"][0]
            processed = fra.analyze(joint_export.measurement(trial))
            self.assertAlmostEqual(processed["baseline"]["worst_pm_deg"], trial["curve"]["worst_pm_deg"])
            with self.assertRaises(ValueError):
                joint_export.write(path, dict(self.data, title="other"), self.tuned)

    def test_study_automation_detects_failed_gate_and_keeps_project(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            plan, src, dest = path / "plan.json", path / "p.json", path / "out.json"
            project.write(src, self.data)
            before = src.read_bytes()
            project.write_json(
                plan,
                dict(
                    format="pcs-engineering-study-v1",
                    project="p.json",
                    cases=[dict(name="guard", kind="joint", mode="run", settings={"peak_a": 0.1})],
                ),
            )
            self.assertEqual(study_batch.execute(plan, dest), 0)
            report = json.loads(dest.read_bytes())["cases"][0]["result"]
            self.assertFalse(report["accepted"])
            self.assertEqual(src.read_bytes(), before)
