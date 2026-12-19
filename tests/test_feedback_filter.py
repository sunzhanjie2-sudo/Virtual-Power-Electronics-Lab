"""Cross-check the feedback filter against independent circuit equations."""

from math import atan, log10, pi, sqrt
import unittest

from sampling.model import calculate, default_values


def metric(result, label):
    return next(row["value"] for row in result["metrics"] if row["label"] == label)


class FeedbackFilterExamples(unittest.TestCase):
    def test_differential_feedback_and_adc_poles_cascade(self):
        # Equal 100 µs time constants give |H| = 1/(1 + (f/fp)^2).
        pole = 1 / (2 * pi * 100e-6)
        solved = calculate("voltage", "differential", {
            "series_count": 1, "r_high": 50000, "r_low": 10000,
            "feedback_cap_nf": 10, "filter_r_ohm": 1000, "cap_nf": 100,
            "op_gbw_mhz": 10000, "bandwidth_hz": pole,
        })
        self.assertAlmostEqual(metric(solved, "反馈 RC 极点"), pole)
        self.assertAlmostEqual(metric(solved, "名义外部 RC 截止频率"), pole)
        self.assertAlmostEqual(metric(solved, "目标频率的幅度衰减"), 20 * log10(.5), places=4)
        half_power = pole * sqrt(sqrt(2) - 1)
        self.assertAlmostEqual(metric(solved, "采样链 -3 dB 截止频率"), half_power, delta=.003 * half_power)
        # Integral of (1 + u²)^−2 from u=0 to u=1, scaled by fp.
        noise_bandwidth = pole * (atan(1) + .5) / 2
        self.assertAlmostEqual(metric(solved, "等效白噪声积分带宽"), noise_bandwidth, delta=.02)
        components = {part["ref"]: part["value"] for part in solved["components"]}
        self.assertEqual(components["CFB"], components["CR"])
        self.assertNotEqual(components["CFB"], components["CF"])

    def test_feedback_pole_corners_use_feedback_capacitor_tolerance(self):
        solved = calculate("current", "differential", {
            "r_low": 82000, "feedback_cap_nf": 2.2, "feedback_cap_tol_pct": 10,
            "tolerance_pct": 1, "temp_delta": 50, "tempco_ppm": 200,
            "cap_tol_pct": 35,
        })
        expected = [
            1 / (2 * pi * 82000 * 1.02 * 2.2e-9 * 1.10),
            1 / (2 * pi * 82000 * .98 * 2.2e-9 * .90),
        ]
        actual = metric(solved, "反馈 RC 极点容差窗口").split(" ~ ")
        for reading, corner in zip(actual, expected, strict=True):
            self.assertAlmostEqual(float(reading), corner, delta=corner * 1e-5)

    def test_noninverting_finite_gbw_matches_nodal_solution(self):
        rf, rg, cf, gbw = 10000, 10000, 10e-9, 10000
        result = calculate("current", "shunt", {
            "r_feedback": rf, "r_gain": rg, "feedback_cap_nf": cf * 1e9,
            "filter_r_ohm": 0, "cap_nf": 0, "op_gbw_mhz": gbw / 1e6,
            "bandwidth_hz": 2000,
        })
        refs = {part["ref"] for part in result["components"]}
        self.assertIn("CFB", refs)
        self.assertNotIn("CR", refs)
        self.assertAlmostEqual(metric(result, "反馈 RC 极点"), 1 / (2 * pi * rf * cf))

        def expected_db(frequency):
            # A(0) is ideal and the DC gain is 1 + RF/RG. For AC, solve
            # Vo = A(Vi - V-), where V- is a divider from Vo to AC ground.
            feedback_impedance = 1 / (1 / rf + 2j * pi * frequency * cf)
            open_loop_gain = gbw / (1j * frequency)
            beta = rg / (rg + feedback_impedance)
            closed_loop_gain = open_loop_gain / (1 + open_loop_gain * beta)
            return 20 * log10(abs(closed_loop_gain) / (1 + rf / rg))

        self.assertAlmostEqual(metric(result, "目标频率的幅度衰减"), expected_db(2000), places=7)
        for frequency, gain in result["frequency"][::17]:
            self.assertAlmostEqual(gain, expected_db(frequency), places=7)
        cutoff = metric(result, "采样链 -3 dB 截止频率")
        self.assertAlmostEqual(expected_db(cutoff), -10 * log10(2), delta=.011)

    def test_optional_feedback_capacitor_preserves_static_transfer_and_adds_delay(self):
        for kind, method in (("voltage", "differential"), ("current", "differential"), ("current", "shunt")):
            with self.subTest(kind=kind, method=method):
                without = calculate(kind, method, {"feedback_cap_nf": 0})
                with_cap = calculate(kind, method, {"feedback_cap_nf": 100})
                self.assertEqual(without["transfer"], with_cap["transfer"])
                self.assertEqual(without["envelope"], with_cap["envelope"])
                self.assertNotIn("CFB", {part["ref"] for part in without["components"]})
                self.assertLess(metric(with_cap, "目标频率的幅度衰减"),
                                metric(without, "目标频率的幅度衰减"))
                self.assertGreater(metric(with_cap, "滤波阶跃到 90% 的保守时间"),
                                   metric(without, "滤波阶跃到 90% 的保守时间"))

    def test_dc_extraction_uses_same_analog_filter_and_keeps_digital_response(self):
        for kind in ("voltage", "current"):
            with self.subTest(kind=kind):
                design = {**default_values(kind, "dc_component"), "feedback_cap_nf": 22}
                direct = calculate(kind, "differential", design)
                combined = calculate(kind, "dc_component", design)
                self.assertEqual(metric(combined, "反馈 RC 极点"), metric(direct, "反馈 RC 极点"))
                self.assertAlmostEqual(combined["frequency"][-1][0], design["sample_rate_hz"] / 2)
                self.assertIn("N 点滑动均值", combined["frequency_notes"])


if __name__ == "__main__":
    unittest.main()
