import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest

import numpy as np

from sampling import (
    digital_control as dc,
    frequency_response as fra,
    magnetic_fit as mag,
    project,
    study_batch,
)
from sampling.power_quality import one_cycle

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "示例/数字闭环控制/HERIC_6kW_同步电流环.json"


def dataset(rows):
    return dict(name="independent", sha256="0" * 64, format="解析参考", points=rows)


class FrequencyResponseTests(unittest.TestCase):
    def test_known_first_order_crossover_and_band_limited_margin(self):
        fc = 1000 * math.sqrt(3)
        hz = np.array([5.0, 200.0, fc, 3000.0, 10000.0])
        h = 2 / (1 + 1j * hz / 1000)
        m = dataset(np.column_stack([hz, 20 * np.log10(abs(h)), np.angle(h, deg=True)]).tolist())
        r = fra.analyze(dict(measurement=m))["candidate"]
        self.assertAlmostEqual(r["gain_crossings"][0]["hz"], fc, places=8)
        self.assertAlmostEqual(r["worst_pm_deg"], 120.0, places=8)
        self.assertIsNone(r["worst_gm_db"])

    def test_all_crossings_and_polarity(self):
        m = dataset(
            [[10.0, 10.0, -135.0], [100.0, -10.0, -225.0], [1000.0, 10.0, -135.0], [10000.0, -10.0, -225.0]]
        )
        r = fra.analyze(dict(measurement=m))["candidate"]
        np.testing.assert_allclose(
            [p["hz"] for p in r["gain_crossings"]], np.sqrt([1000, 100000, 10000000])
        )
        self.assertEqual(len(r["phase_crossings"]), 3)
        self.assertAlmostEqual(r["worst_pm_deg"], 0.0)
        m = dataset([[100.0, 10.0, 80.0], [200.0, 0.0, 60.0], [400.0, -10.0, 20.0]])
        for polarity, expected in (("as_read", -120.0), ("negate", 60.0)):
            c = fra.analyze(dict(measurement=m, config={"polarity": polarity}))["candidate"]
            self.assertEqual(c["worst_pm_deg"], expected)

    def test_deembed_replace_and_add_delay_exact_frequency_points(self):
        f = np.geomspace(30, 5000, 40)
        g = 3 / (1 + 1j * f / 300)
        old = 2 * (1 + 50 / (1j * f))
        new = 4 * (1 + 150 / (1j * f))
        m = dataset(np.column_stack([f, 20 * np.log10(abs(old * g)), np.angle(old * g, deg=True)]).tolist())
        c = dict(
            old_kind="pi", old_kp=2, old_zero_hz=50, new_kind="pi", new_kp=4, new_zero_hz=150, delay_us=15
        )
        r = fra.analyze(dict(measurement=m, config=c))
        np.testing.assert_allclose(r["candidate"]["magnitude_db"], 20 * np.log10(abs(new * g)), atol=1e-12)
        np.testing.assert_allclose(
            r["candidate"]["phase_deg"], np.angle(new * g, deg=True) - 360 * f * 15e-6, atol=1e-11
        )
        self.assertEqual(r["baseline"]["magnitude_db"], [v[1] for v in m["points"]])
        with self.assertRaisesRegex(ValueError, "旧"):
            fra.analyze(dict(measurement=m, config=dict(new_kind="pi")))

    def test_target_interpolation_with_no_extrapolation(self):
        m = dataset([[100, 20, -100], [10000, -20, -125]])
        rec = dict(measurement=m, config={"target_hz": 100.0})
        gain = fra.tune_gain(fra.analyze(rec))
        self.assertAlmostEqual(gain, -20)
        rec["config"]["gain_db"] = gain
        self.assertAlmostEqual(fra.analyze(rec)["candidate"]["gain_crossings"][0]["hz"], 100)
        rec["config"]["target_hz"] = 1e5
        with self.assertRaisesRegex(ValueError, "之外"):
            fra.tune_gain(fra.analyze(rec))

    def test_actual_f9_coefficients_lcl_and_nyquist(self):
        d = project.read(DEMO)
        run = dc.simulate(d, {"algorithm": "multi_pr"})
        rec = dict(measurement=fra.lcl_reference(d, run), config=dict(meaning="plant", new_kind="f9"))
        r = fra.project_result(d, rec, run)
        self.assertEqual(len(r["f9_controller"]["sections"]), 2)
        # Continuous LCL, point at low frequency has series winding resistance and nearly shorted inductors.
        self.assertGreater(r["baseline"]["magnitude_db"][0], 20)
        rec["measurement"]["points"].extend([[12000, -50, -160], [24000, -60, -180]])
        self.assertLess(max(fra.project_result(d, rec, run)["candidate"]["frequency_hz"]), 12000)
        rec["config"]["plane"] = "bus"
        with self.assertRaisesRegex(ValueError, "IINV"):
            fra.project_result(d, rec, run)

    def test_instrument_columns_decimal_comma_units_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "fixture.csv"
            p.write_text(
                "Frequency (kHz);Trace 1: Gain: Real;Trace 1: Gain: Magnitude (dB);Trace 2: Gain: Phase (°)\n1,5;2;12,4;-30\n2;3;9;-44",
                encoding="utf-8-sig",
            )
            m = fra.read_sweep(p)
            self.assertEqual((m["format"], m["points"][0]), ("Bode 100 CSV", [1500.0, 12.4, -30.0]))
            self.assertEqual(m["sha256"], hashlib.sha256(p.read_bytes()).hexdigest())
            p.write_text("frequency_kHz\tmag_linear\tphase_rad\n3\t10\t0\n1\t1\t-1.5707963267948966")
            self.assertEqual(fra.read_sweep(p)["points"], [[1000, 0, -90], [3000, 20, 0]])
            for body in (
                "100,0,-90\n100,1,-90",
                "100,0,-90\n200,nan,-90",
                "frequency,Gain,Phase\n10,1,0\n20,1,0",
            ):
                p.write_text(body)
                with self.assertRaises(ValueError):
                    fra.read_sweep(p)


class QualityAndMagneticsTests(unittest.TestCase):
    def test_partial_branch_sweep_preserves_other_tuning_and_replay_coefficients(self):
        data = project.read(DEMO)
        top = data["topology"]
        cfg = dc.normalize(
            {
                "algorithm": "multi_pr",
                "pr_branches": {"1": {"ratio": 9, "width_hz": 7}, "5": {"ratio": 5, "width_hz": 6}},
            }
        )
        data[dc.ROUTE][top] = cfg
        result = study_batch._case(
            data, {"kind": "controller", "control": {"pr_branches": {"5": {"ratio": 3}}}}, DEMO.parent
        )
        bands = result["config"]["pr_branches"]
        self.assertEqual(bands["1"], {"ratio": 9, "width_hz": 7})
        self.assertEqual(bands["5"], {"ratio": 3, "width_hz": 6})
        self.assertEqual(cfg["pr_branches"]["5"]["ratio"], 5)
        run = dc.simulate(data, capture_vectors=True)
        first = run["info"]["pr_sections"][0]
        self.assertEqual(first["order"], 1)
        for field in ("b0", "a1", "a2"):
            self.assertEqual(first[field], run["replay"]["coefficients"]["pr_" + field])

    def test_pf_displacement_and_thd_are_distinct_in_both_directions(self):
        angle = 2 * np.pi * (np.arange(4096) + 0.5) / 4096
        v = math.sqrt(2) * 230 * np.sin(angle)
        for sign in (1, -1):
            current = (
                sign
                * math.sqrt(2)
                * (10 * np.sin(angle - math.pi / 6) + 2 * np.sin(3 * angle) + np.sin(5 * angle))
            )
            q = one_cycle(v, current)
            self.assertAlmostEqual(q["dpf"], sign * math.cos(math.pi / 6))
            self.assertAlmostEqual(q["pf"], q["dpf"] * 10 / math.sqrt(105))
            self.assertAlmostEqual(q["i_thd_pct"], math.sqrt(5) * 10)
            self.assertAlmostEqual(q["harmonics"][4]["i_rms"], 1.0)
        self.assertIsNone(one_cycle(v, np.zeros_like(v))["i_thd_pct"])

    def test_fifth_harmonic_regulation_and_disabled_branches(self):
        d = project.read(DEMO)
        base = dict(algorithm="pr", grid_h5_pct=4)
        a = dc.simulate(d, base)
        b = dc.simulate(d, dict(base, algorithm="multi_pr"), capture_vectors=True)
        self.assertAlmostEqual(a["quality"]["v_thd_pct"], 4, places=6)
        self.assertLess(b["quality"]["harmonics"][4]["i_rms"], a["quality"]["harmonics"][4]["i_rms"] * 0.2)
        self.assertEqual([s["order"] for s in b["info"]["pr_sections"]], [1, 5])
        empty = {str(h): {"ratio": 0} for h in dc.PR_DEFAULTS}
        proportional = dc.simulate(d, dict(base, algorithm="p"))
        muted = dc.simulate(d, dict(base, algorithm="multi_pr", pr_branches=empty))
        self.assertEqual(proportional["wave"], muted["wave"])
        with self.assertRaises(ValueError):
            dc.normalize({"pr_branches": {"6": {"ratio": 1}}})

    def test_narrow_branch_reports_binary32_poles(self):
        d = project.read(DEMO)
        r = dc.simulate(d, {"algorithm": "multi_pr", "pr_branches": {"5": {"ratio": 1, "width_hz": 1e-6}}})
        self.assertIn(5, r["info"]["unstable_float32_orders"])

    def test_impedance_parallel_model_with_held_out_errors(self):
        f = np.geomspace(50.0, 2e6, 151)
        omega = 2 * np.pi * f
        z = 1 / (1 / (0.09 + 1j * omega * 0.0004) + 1j * omega * 1e-9)
        factor = np.ones(len(f))
        factor[2::5] = 1.03
        noisy = z * factor
        rec = dict(model="rlc", measurement=dataset(np.column_stack([f, noisy.real, noisy.imag]).tolist()))
        fit = mag.fit(rec)
        self.assertAlmostEqual(fit["r_ohm"], 0.09, places=7)
        self.assertAlmostEqual(fit["l_uh"], 400.0, places=5)
        self.assertAlmostEqual(fit["cp_pf"], 1000.0, places=4)
        self.assertAlmostEqual(fit["validation_rms_pct"], 100 * (1 - 1 / 1.03), places=6)
        self.assertLess(fit["fit_rms_pct"], 1e-6)
        with self.assertRaisesRegex(ValueError, "自谐振"):
            mag.fit(dict(rec, max_hz=1000))
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "model.lib"
            mag.write_spice(p, fit)
            self.assertIn("Rser=0", p.read_text())

    def test_rl_polar_input_and_mapping_preserves_copper_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "scan.tsv"
            f = np.geomspace(100, 2000, 20)
            z = 0.12 + 1j * 2 * np.pi * f * 550e-6
            p.write_text(
                "Frequency_Hz\tMagnitude_Ohm\tPhase_deg\n"
                + "".join(f"{x}\t{abs(y)}\t{np.angle(y, deg=True)}\n" for x, y in zip(f, z))
            )
            fit = mag.fit(dict(measurement=mag.read_impedance(p)))
            self.assertAlmostEqual(fit["l_uh"], 550.0)
            d = project.read(DEMO)
            top = d["topology"]
            updated = mag.replacement(d, "ac_l1_uh", fit["l_uh"])
            self.assertEqual(updated["ac_copper_mohm"], d["power"][top]["ac_copper_mohm"])
            self.assertAlmostEqual(updated["ac_l1_uh"], 550.0)
            with self.assertRaises(ValueError):
                mag.replacement(d, "dab_leakage_uh", 550)

    def test_project_portable_sweeps_and_batch_error_isolation(self):
        d = project.read(DEMO)
        top = d["topology"]
        rec = dict(
            measurement=dataset([[100, 20, -120], [1000, 0, -135], [3000, -20, -195]]),
            config={"plane": "iinv"},
        )
        d[fra.ROUTE] = {top: {"iinv": rec}}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            base = folder / "input.json"
            plan = folder / "sweep.json"
            out = folder / "result.json"
            project.write(base, d)
            cases = [
                {"name": "first", "kind": "fra"},
                {"name": "invalid", "kind": "controller", "control": {"not_a_knob": 1}},
                {"name": "last", "kind": "fra", "tune": True, "config": {"target_hz": 100}},
            ]
            project.write_json(
                plan, dict(format="pcs-engineering-study-v1", project=base.name, cases=cases)
            )
            self.assertEqual(study_batch.execute(plan, out), 2)
            payload = json.loads(out.read_bytes())
            self.assertEqual([r["status"] for r in payload["cases"]], ["ok", "error", "ok"])
            self.assertAlmostEqual(
                payload["cases"][2]["result"]["candidate"]["gain_crossings"][0]["hz"], 100
            )
            original = base.read_bytes()
            with self.assertRaisesRegex(ValueError, "不同路径"):
                study_batch.execute(plan, base)
            self.assertEqual(base.read_bytes(), original)
