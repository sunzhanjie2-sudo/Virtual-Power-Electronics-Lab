"""Independent closed-form examples, engineering units, navigation and offline bundles."""

from cmath import phase
from math import exp, log, pi, sqrt
from pathlib import Path
import re
import tempfile
import unittest
from zipfile import ZipFile

from sampling import __version__, adc_scan, model, project, report, sar
from sampling.engineering import quantity
from sampling.operating_review_view import _review
from sampling.workspace import BOOKS, EXAMPLES, ProjectHistory, example_path, matches


def readings(kind, method, **values):
    result = model.calculate(kind, method, values)
    return {m["label"]: m["value"] for m in result["metrics"]}


class SignalChainChecks(unittest.TestCase):
    def test_equal_poles_without_feedback_capacitor(self):
        # Integral from 0 to 1 of 1/(1+x²)² dx = 1/4 + pi/8.
        args = dict(
            sensor_bandwidth_hz=1000, filter_r_ohm=1000, cap_nf=1e9 / (2 * pi * 1e6), bandwidth_hz=1000
        )
        values = readings("current", "hall", **args)
        self.assertAlmostEqual(values["采样链 -3 dB 截止频率"], 1000 * sqrt(sqrt(2) - 1), places=7)
        self.assertAlmostEqual(values["目标频率的相位"], -90, places=7)
        self.assertAlmostEqual(values["目标频率的群延迟"], 1e6 / (2 * pi * 1000), places=6)
        self.assertAlmostEqual(values["等效白噪声积分带宽"], 1000 * (0.25 + pi / 8), delta=0.0002)
        # Local Johnson noise on the output resistance sees only one pole.
        self.assertAlmostEqual(
            values["电阻 Johnson 噪声"],
            sqrt(4 * 1.380649e-23 * 328.15 * 1000 * 1000 * pi / 4) * 1e6,
            places=8,
        )

    def test_opamp_noise_without_feedback_capacitor(self):
        # Non-inverting gain 2, 2 kHz GBW, ADC RC corner 1 kHz.
        values = readings(
            "current",
            "shunt",
            r_gain=1000,
            r_feedback=1000,
            op_gbw_mhz=0.002,
            feedback_cap_nf=0,
            filter_r_ohm=1000,
            cap_nf=1e9 / (2 * pi * 1e6),
            op_noise_nv_sqrt_hz=18,
        )
        self.assertAlmostEqual(values["运放白噪声"], 0.018 * 2 * sqrt(1000 * (0.25 + pi / 8)), delta=1e-6)

    def test_no_filter(self):
        metrics = readings("voltage", "divider", cap_nf=0)
        self.assertNotIn("采样链 -3 dB 截止频率", metrics)
        self.assertEqual(metrics["等效白噪声积分带宽"], 1000)
        self.assertEqual(metrics["目标频率的相位"], 0)
        self.assertEqual(metrics["目标频率的群延迟"], 0)

    def test_feedback_inverse_verified_by_complex_impedances(self):
        for kind, method in (
            ("voltage", "differential"),
            ("current", "shunt"),
            ("current", "differential"),
            ("voltage", "dc_component"),
            ("current", "dc_component"),
        ):
            v = model.default_values(kind, method)
            rf = v.get("r_low", v.get("r_feedback"))
            rg = v.get("r_gain", v.get("r_high", 1) * v.get("series_count", 1))
            f = 2000
            cap = model.feedback_for_cutoff(kind, method, v, f)

            def gain(freq):
                s = 2j * pi * freq
                z = rf / (1 + s * rf * cap * 1e-9)
                closed = 1 + z / rg
                numerator = closed if method == "shunt" else z / rg
                return (
                    numerator
                    / (1 + closed * 1j * freq / (v["op_gbw_mhz"] * 1e6))
                    / (1 + s * v["filter_r_ohm"] * v["cap_nf"] * 1e-9)
                )

            self.assertAlmostEqual(abs(gain(f) / gain(0)), 1 / sqrt(2), places=9)
            metrics = readings(kind, method, **dict(v, feedback_cap_nf=cap, bandwidth_hz=f))
            self.assertAlmostEqual(metrics["采样链 -3 dB 截止频率"], f, places=7)
            self.assertAlmostEqual(metrics["目标频率的相位"], phase(gain(f)) * 180 / pi, places=7)
            delay = -phase(gain(f + 0.01) / gain(f - 0.01)) / (2 * pi * 0.02) * 1e6
            self.assertAlmostEqual(metrics["目标频率的群延迟"], delay, places=5)

    def test_impossible_capacitance(self):
        for kind, method, values, target in [
            ("voltage", "divider", {}, 2000),
            ("voltage", "differential", {}, 0),
            ("voltage", "differential", {}, 1e7),
            ("current", "shunt", dict(r_gain=10000, r_feedback=500), 5),
        ]:
            with self.assertRaises(ValueError):
                model.feedback_for_cutoff(kind, method, values, target)

    def test_ideal_switch_charge_conservation(self):
        # Immediately after contact, the two capacitors share charge. Then both
        # settle together with the sum capacitance and source resistance.
        rs, pin, hold, window = 3600, 2.2e-9, 15e-12, 1.5e-6
        residual, required = sar.first_sample(rs, 0, pin, hold, window, 12)
        initial = 4096 * hold / (pin + hold)
        tau = rs * (pin + hold)
        self.assertAlmostEqual(residual, initial * exp(-window / tau), places=11)
        self.assertAlmostEqual(required * 1e6, tau * log(2 * initial) * 1e6, places=9)
        self.assertEqual(sar.first_sample(0, 0, pin, hold, window, 12), (0, 0))

    def test_isolation_barrier_does_not_share_primary_capacitor(self):
        for cf in (0, 1, 1000):
            metrics = readings(
                "voltage",
                "isolated",
                filter_r_ohm=210,
                cap_nf=cf,
                adc_switch_ohm=490,
                adc_cap_pf=20,
                adc_cap_tol_pct=0,
                tolerance_pct=0,
                temp_delta=0,
            )
            self.assertAlmostEqual(metrics["SAR 半码所需窗口"], 700 * 20e-6 * 13 * log(2), places=10)

    def test_resting_pin_full_scale_vs_direct_ode_integration(self):
        # Integrate KCL directly by RK4. No state transition or sampled-period formula.
        step = 1e-10
        p, h = 0.0, 1.0

        def slopes(x, y):
            return ((y - x) / 500 - x / 100) / 1e-8, (x - y) / (500 * 12e-12)

        for _ in range(20000):
            a, b = slopes(p, h)
            c, d = slopes(p + step * a / 2, h + step * b / 2)
            e, f = slopes(p + step * c / 2, h + step * d / 2)
            g, i = slopes(p + step * e, h + step * f)
            p += step * (a + 2 * c + 2 * e + g) / 6
            h += step * (b + 2 * d + 2 * f + i) / 6
        m = readings("voltage", "differential", cap_nf=10)
        self.assertAlmostEqual(m["SAR 首次采集残差"], h * 4096, places=9)
        self.assertAlmostEqual(m["SAR 首次采集残差筛查"], 0.943444092, places=7)
        self.assertAlmostEqual(m["SAR 半码所需窗口"], 2.76436028, places=7)
        self.assertLess(
            readings("voltage", "differential", cap_nf=10, adc_acq_us=2.8)["SAR 首次采集残差筛查"], 0.5
        )

    def test_timing_failure_is_not_hidden(self):
        data = project.fresh()
        data["channels"]["bus_voltage"]["values"]["adc_acq_us"] = 101
        row = next(r for r in _review(data) if r.code == "VBUS")
        self.assertEqual(row.status, "fail")


class DesktopTools(unittest.TestCase):
    def test_quantities_are_dimension_checked(self):
        for raw, unit, expected in [
            ("6 kW", "W", 6000),
            ("4.7kΩ", "Ω", 4700),
            ("1MOhm", "Ω", 1e6),
            ("1mΩ", "Ω", 0.001),
            ("470pF", "nF", 0.47),
            ("10000μs", "ms", 10),
            ("1e-6 F", "nF", 1000),
            ("12", "kHz", 12),
            ("−1.2 V", "mV", -1200),
            ("0.6mH", "µH", 600),
            ("25℃", "°C", 25),
            ("0.1 us", "ns", 100),
        ]:
            self.assertEqual(quantity(raw, unit), expected)
        for wrong in ("1 mA", "1M", "--25", "5.1.2", "NaN", "inf", "1e99999", "1nF", "1e-99999", ""):
            with self.assertRaises(ValueError):
                quantity(wrong, "V")
        self.assertTrue(matches("VBUS 全母线电压采样 主 MCU P10", "p10 母线"))

    def test_history_bound_snapshots_and_branch(self):
        data = project.fresh()
        hist = ProjectHistory(data)
        self.assertFalse(hist.record(data))
        for n in range(25):
            data["title"] = str(n)
            hist.record(data)
        self.assertEqual(len(hist.past), 20)
        _, previous = hist.step()
        previous["channels"]["bus_voltage"]["values"]["input_max"] = 10000
        self.assertNotEqual(hist.current, previous)
        label, again = hist.step(redo=True)
        self.assertEqual(label, "工程名称")
        self.assertEqual(again, data)
        _, previous = hist.step()
        previous["title"] = "新的分支"
        hist.record(previous)
        self.assertIsNone(hist.step(redo=True))

    def test_bundled_projects_and_worked_examples(self):
        samples = [project.read(example_path(i)) for i in range(len(EXAMPLES))]
        self.assertEqual(len(samples), 19)
        self.assertEqual(samples[-2]["power"]["dc_single"]["phases"], 4)
        self.assertEqual(samples[-2]["prototype"]["dsp"]["bdc_dead_ns"], 220)
        self.assertTrue(all("dsp" in d["prototype"] for d in samples[9:]))
        self.assertEqual(samples[10]["power"]["dc_single"]["power_w"],-5000)
        self.assertEqual(samples[-1]["prototype"]["dsp"]["aux_cycles"],1380)
        self.assertEqual(samples[2]["power"]["dc_single"]["power_w"], -6000)
        for index, margin in ((0, 177), (1, -99)):
            rows = {r.code: r for r in _review(samples[index])}
            self.assertEqual(rows["IINV"].budget["trip_margin_codes"], margin)
            self.assertTrue(rows["VBUS"].first_risk)
            self.assertEqual(rows["TAIR"].status, "missing")
        cases = adc_scan.analyze(samples[3], project.sampling_points("dc_single"))
        self.assertAlmostEqual(cases["main"]["margin_us"], 9 + 2 / 3)
        self.assertEqual(cases["aux"]["margin_us"], 74.5)

    def test_books_have_unique_local_targets(self):
        for key in ("tutorial", "architecture"):
            source = (BOOKS / (key + ".html")).read_text(encoding="utf-8")
            ids = re.findall(' id="([^"]+)"', source)
            self.assertEqual(len(ids), len(set(ids)))
            self.assertEqual(len(ids), 10)
            self.assertEqual(set(ids) - {"top"}, set(re.findall('href="#([^"]+)"', source)))
            self.assertNotIn("https://", source)

    def test_review_export_links_results_to_release(self):
        from openpyxl import load_workbook
        from sampling.operating_review import ROUTE, TITLE

        data = project.read(example_path(0))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "review.xlsx"
            report.write(data, path, (ROUTE,))
            workbook = load_workbook(path, read_only=True)
            try:
                self.assertEqual(dict(workbook["工程"].values)["软件版本"], "v" + __version__)
                row = next(row for row in workbook[TITLE].values if row[0] == "VBUS")
                self.assertAlmostEqual(row[-2], 0.94344409)
                self.assertAlmostEqual(row[-1], 2.76436028)
            finally:
                workbook.close()
            doc = path.with_suffix(".docx")
            report.write(data, doc, (ROUTE,))
            with ZipFile(doc) as zf:
                text = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("软件 v" + __version__, text)
            self.assertIn("满幅首样筛查超过半码", text)
