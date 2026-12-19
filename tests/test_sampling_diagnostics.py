"""Independent circuit and estimator checks for the additional diagnostic channels."""

import cmath
import math
import unittest

from sampling.model import calculate


def metric(report, name):
    return next(item["value"] for item in report["metrics"] if item["label"] == name)


def check(report, name):
    return next(item["state"] for item in report["checks"] if item["label"] == name)


class DiagnosticExamples(unittest.TestCase):
    def test_unequal_insulation_and_test_resistors_from_two_independent_readings(self):
        bus, positive, negative, test_plus, test_minus = 640, 2400, 1300, 800, 1200
        parallel = lambda a, b: a * b / (a + b)
        r_eff_pos = parallel(positive, test_plus)
        r_eff_neg = parallel(negative, test_minus)
        state_p = bus * r_eff_pos / (r_eff_pos + negative)
        state_n = bus * positive / (positive + r_eff_neg)
        report = calculate("voltage", "insulation", {
            "iso_bus_v": bus, "iso_use_readback": 1, "iso_read_plus_v": state_p,
            "iso_read_minus_v": state_n, "iso_test_plus_kohm": test_plus, "iso_test_minus_kohm": test_minus,
        })
        self.assertAlmostEqual(metric(report, "正极绝缘阻值估算"), positive)
        self.assertAlmostEqual(metric(report, "负极绝缘阻值估算"), negative)
        self.assertAlmostEqual(metric(report, "等效绝缘阻值估算"), parallel(positive, negative))
        self.assertEqual(check(report, "绝缘阈值的最坏角点"), "pass")

    def test_ambiguous_and_under_threshold_insulation_states(self):
        equal = calculate("voltage", "insulation", {
            "iso_use_readback": 1, "iso_read_plus_v": 240, "iso_read_minus_v": 240,
        })
        low = calculate("voltage", "insulation", {"iso_positive_kohm": 200, "iso_negative_kohm": 200})
        self.assertEqual(metric(equal, "等效绝缘阻值估算"), "不可判定")
        self.assertEqual(check(equal, "两状态导纳可辨识"), "fail")
        self.assertAlmostEqual(metric(low, "等效绝缘阻值估算"), 100)
        self.assertEqual(check(low, "绝缘阈值的最坏角点"), "fail")

    def test_insulation_settling_is_bounded_by_test_leg_and_total_capacitance(self):
        report = calculate("voltage", "insulation", {
            "iso_test_plus_kohm": 800, "iso_test_minus_kohm": 1000, "iso_test_tol_pct": 0,
            "iso_cap_nf": 100, "iso_wait_ms": 230.25850929940457,
        })
        self.assertAlmostEqual(metric(report, "共模稳定时间常数上界"), 100)
        self.assertAlmostEqual(metric(report, "配置等待后的残余上界"), 42)

    def test_pe_open_and_closed_discriminate_at_configured_resistance(self):
        closed = calculate("voltage", "pe", {"pe_path_ohm": 10, "pe_test_ohm": 1000, "pe_source_v": 3})
        open_path = calculate("voltage", "pe", {"pe_path_ohm": 1e8})
        self.assertAlmostEqual(metric(closed, "受检 PE 回路电压"), (3 / 1010) * 10)
        self.assertAlmostEqual(metric(closed, "受检 PE 回路注入电流"), 1e3 * 3 / 1010)
        self.assertAlmostEqual(metric(closed, "PE 回路预警电压"), (3 / 1050) * 50)
        self.assertAlmostEqual(metric(open_path, "受检 PE 回路电压"), 3, places=4)
        self.assertEqual(check(closed, "PE 回路预警状态"), "pass")
        self.assertEqual(check(open_path, "PE 回路预警状态"), "fail")

    def test_residual_ac_filter_and_dc_output_use_separate_quantities(self):
        report = calculate("current", "residual", {
            "residual_ac_rms_a": .04, "residual_dc_a": -.02, "gain_mv_a": 1500,
            "filter_r_ohm": 0, "sensor_bandwidth_hz": 50, "residual_line_hz": 50,
        })
        self.assertAlmostEqual(metric(report, "ADC 端交流分量 RMS"), 1.5 * .04 / math.sqrt(2))
        self.assertAlmostEqual(metric(report, "ADC 端相对零点的直流分量"), -.03)
        self.assertEqual(check(report, "交流 RMS 告警"), "pass")

    def test_invalid_ac_only_or_overrange_selection_is_visible(self):
        report = calculate("current", "residual", {
            "residual_dc_enabled": 0, "residual_dc_a": .2, "residual_ac_rms_a": .32,
        })
        self.assertEqual(check(report, "所选传感器的直流测量能力"), "fail")
        self.assertEqual(check(report, "正负峰值与剩余电流量程"), "fail")
        self.assertEqual(check(report, "交流 RMS 告警"), "fail")

    def test_finite_window_at_50_hz_cancels_integer_cycles_and_bounds_frequency_drift(self):
        for kind, fundamental_rms in (("voltage", 230), ("current", 26.1)):
            with self.subTest(kind=kind):
                sample_rate, samples = 10000, 1000
                report = calculate(kind, "dc_component", {"dc_fundamental_rms": fundamental_rms})
                self.assertEqual(metric(report, "平均窗口样本数"), samples)
                self.assertAlmostEqual(metric(report, "完整窗口刷新时间"), 100)
                self.assertAlmostEqual(metric(report, "基波标称残留"), 0, places=10)
                worst = metric(report, "频差导致的基波残留上界")
                for frequency in (49.5, 49.9, 50.1, 50.5):
                    result = sum(cmath.exp(1j * 2 * math.pi * frequency * n / sample_rate)
                                 for n in range(samples)) / samples
                    self.assertLessEqual(math.sqrt(2) * fundamental_rms * abs(result), worst)
                self.assertAlmostEqual(report["frequency"][-1][0], sample_rate / 2)


if __name__ == "__main__":
    unittest.main()
