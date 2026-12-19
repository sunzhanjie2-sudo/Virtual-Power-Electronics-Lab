"""Independent engineering examples for every calculator route."""

import json
from math import atan, log, pi, sqrt
import unittest

from sampling.model import METHODS, calculate, default_values, ntc_resistance, platinum_resistance


def metric(result, label):
    return next(item["value"] for item in result["metrics"] if item["label"] == label)


def check(result, label):
    return next(item for item in result["checks"] if item["label"] == label)


def bounds(text):
    return [float(token) for token in text.split(" ~ ")]


class SamplingExamples(unittest.TestCase):
    def test_all_methods_are_valid_finite_and_have_independent_defaults(self):
        for kind, methods in METHODS.items():
            for method in methods:
                with self.subTest(kind=kind, method=method):
                    edited = default_values(kind, method)
                    edited["adc_bits"] = 9
                    self.assertEqual(default_values(kind, method)["adc_bits"], 12)
                    result = calculate(kind, method)
                    json.dumps(result, allow_nan=False)
                    self.assertEqual(len(result["transfer"]), 121)
                    self.assertEqual(len(result["frequency"]), 150)
                    self.assertTrue(result["components"])
                    self.assertEqual({c["state"] for c in result["checks"]} - {"warn", "pass", "info"}, set())

    def test_divider_gain_stress_thermal_noise_and_adc_acquisition(self):
        design = {"series_count": 3, "r_high": 30000, "r_low": 10000, "input_max": 30,
                  "threshold_high": 25, "threshold_low": 1, "hysteresis": 2,
                  "cap_nf": 10, "adc_switch_ohm": 200, "adc_cap_pf": 12,
                  "tolerance_pct": 0, "temp_delta": 0, "adc_cap_tol_pct": 0,
                  "adc_ref_tol_pct": 0, "adc_offset_lsb": 0}
        result = calculate("voltage", "divider", design)
        self.assertAlmostEqual(result["transfer"][-1][1], 3)
        self.assertAlmostEqual(metric(result, "单只高侧电阻最大端电压"), 9)
        self.assertAlmostEqual(metric(result, "单只高侧电阻最大耗散上界"), .0027)
        self.assertAlmostEqual(metric(result, "名义外部 RC 截止频率"), 1/(2*pi*9000*10e-9))
        self.assertAlmostEqual(metric(result, "满量程跳变到 ½ LSB 的 RC 建立时间"),
                               13*log(2)*9200*12e-12*1e6)
        self.assertAlmostEqual(metric(result, "量化 RMS"), 3.3/4096/sqrt(12)*1e6)
        fc = 1/(2*pi*9000*10e-9)
        equivalent_bw = fc * atan(1000/fc)
        self.assertAlmostEqual(metric(result, "电阻 Johnson 噪声"),
                               sqrt(4*1.380649e-23*328.15*9000*equivalent_bw)*1e6)
        self.assertEqual(check(result,"ADC 量程与输出摆幅")["state"], "pass")

    def test_divider_bias_is_loaded_by_both_resistors(self):
        result = calculate("voltage", "divider", {
            "input_min": -10, "input_max": 10, "offset": 1.5, "series_count": 1,
            "r_high": 9000, "r_low": 1000})
        # A 1:9 bias/current sum gives k V_in + (1-k) V_bias.
        self.assertAlmostEqual(result["transfer"][0][1], .35)
        self.assertAlmostEqual(result["transfer"][60][1], 1.35)
        self.assertAlmostEqual(result["transfer"][-1][1], 2.35)

    def test_ratio_error_converts_common_mode_to_output_error(self):
        design = {"input_min": -4, "input_max": 4, "series_count": 2, "r_high": 20000,
                  "r_low": 10000, "offset": 1.65, "common_mode_v": 24,
                  "tolerance_pct": 1, "temp_delta": 0, "op_offset_uv": 0, "op_ib_na": 0}
        result = calculate("voltage", "differential", design)
        k_hi, k_lo = 10100/39600, 9900/40400
        # At zero differential signal, V+ is the high/low divider of a 24 V input and 1.65 V bias.
        upper = (1+k_lo)*(24*k_hi+1.65)/(1+k_hi) - k_lo*24
        lower = (1+k_hi)*(24*k_lo+1.65)/(1+k_lo) - k_hi*24
        self.assertAlmostEqual(result["transfer"][-1][1], 2.65)
        self.assertAlmostEqual(result["envelope"][60][1], lower)
        self.assertAlmostEqual(result["envelope"][60][2], upper)
        self.assertEqual(check(result, "运放输入共模")["state"], "fail")

    def test_isolated_gain_and_primary_range_are_separate_checks(self):
        design = {"input_min": -10, "input_max": 10, "series_count": 1,
                  "r_high": 9000, "r_low": 1000, "offset": 1.65, "sensor_gain": 2,
                  "gain": .5, "tolerance_pct": 0, "temp_delta": 0, "sensor_max_v": .95}
        result = calculate("voltage", "isolated", design)
        self.assertAlmostEqual(result["transfer"][0][1], .65)
        self.assertAlmostEqual(result["transfer"][-1][1], 2.65)
        self.assertEqual(check(result, "隔离器输入范围")["state"], "fail")
        self.assertEqual(check(result, "ADC 量程与输出摆幅")["state"], "pass")

    def test_current_single_ended_shunt_uses_rms_for_power_not_peak(self):
        result = calculate("current", "shunt",
                           {"r_shunt_ohm": .002, "tolerance_pct": 0, "temp_delta": 0,
                            "current_rms_a": 10, "input_max": 50, "offset": .025,
                            "r_feedback": 47000, "r_gain": 1000})
        self.assertAlmostEqual(result["transfer"][-1][1], 4.825)
        self.assertAlmostEqual(metric(result, "分流器最大压差幅值"), .1)
        self.assertAlmostEqual(metric(result, "分流器最坏连续耗散"), .2)
        self.assertEqual(check(result, "ADC 量程与输出摆幅")["state"], "fail")

    def test_current_differential_signed_transfer(self):
        result = calculate("current", "differential",
                           {"input_min": -20, "input_max": 20, "r_high": 2000, "r_low": 82000,
                            "r_shunt_ohm": .001, "offset": 1.65})
        actual = [result["transfer"][i][1] for i in (0, 60, 120)]
        for got, expected in zip(actual, (.83, 1.65, 2.47)):
            self.assertAlmostEqual(got, expected)

    def test_hall_range_and_bipolar_scale(self):
        result = calculate("current", "hall",
                           {"input_min": -40, "input_max": 40, "gain_mv_a": 25,
                            "offset": 1.65, "sensor_range_a": 30})
        self.assertAlmostEqual(result["transfer"][0][1], .65)
        self.assertAlmostEqual(result["transfer"][120][1], 2.65)
        self.assertEqual(check(result, "霍尔磁路线性量程")["state"], "fail")

    def test_ntc_center_and_power_extremum(self):
        result = calculate("temperature", "ntc",
                           {"input_min": -25, "input_max": 75, "r_ntc_25": 10000,
                            "beta_k": 3950, "r_pullup": 10000, "supply_v": 3.3,
                            "dissipation_mw_k": 2, "threshold_high": 50})
        self.assertAlmostEqual(ntc_resistance(25, 10000, 3950), 10000)
        self.assertAlmostEqual(result["transfer"][60][1], 1.65)
        self.assertAlmostEqual(metric(result, "传感器范围内最大名义耗散"), .27225)
        self.assertAlmostEqual(metric(result, "名义自热上升筛查"), .136125)
        self.assertGreater(result["transfer"][0][1], result["transfer"][-1][1])

    def test_pt100_reference_points_and_four_wire_kelvin_voltage(self):
        self.assertAlmostEqual(platinum_resistance(0), 100)
        self.assertAlmostEqual(platinum_resistance(100), 138.5055)
        self.assertAlmostEqual(platinum_resistance(-100), 60.25584)
        design = {"input_min": 0, "input_max": 100, "excitation_ma": 1, "gain": 10,
                  "wire_count": 4, "lead_ohm": .2, "offset": 0}
        kelvin = calculate("temperature", "pt100", design)
        two_wire = calculate("temperature", "pt100", {**design, "wire_count": 2})
        self.assertAlmostEqual(kelvin["transfer"][-1][1], 1.385055)
        self.assertAlmostEqual(two_wire["transfer"][-1][1], 1.389055)

    def test_negative_linear_temperature_sensitivity_reverses_comparator(self):
        result = calculate("temperature", "linear",
                           {"input_min": -30, "input_max": 120, "offset": 1.65,
                            "gain_mv_c": -10, "threshold_high": 80, "threshold_low": -20})
        self.assertAlmostEqual(result["transfer"][-1][1], .45)
        self.assertAlmostEqual(result["transfer"][0][1], 1.95)
        trip = next(x for x in result["metrics"] if x["label"] == "上限动作 / 恢复 ADC 码")
        self.assertIn("≤", trip["note"])

    def test_protection_range_includes_half_lsb_and_hysteresis_codes(self):
        result = calculate("voltage", "divider",
                           {"series_count": 1, "r_high": 9000, "r_low": 1000, "input_max": 30,
                            "adc_ref_v": 4, "supply_v": 4, "adc_bits": 10, "threshold_high": 20,
                            "threshold_low": 4, "hysteresis": 2, "adc_ref_tol_pct": 0,
                            "adc_offset_lsb": 0, "tolerance_pct": 0, "temp_delta": 0})
        self.assertEqual(metric(result, "上限动作 / 恢复 ADC 码"), "512 / 461")
        lo, hi = bounds(metric(result, "上限最坏动作输入范围"))
        self.assertAlmostEqual(lo, 20 - .5 * 4 / 1024 / .1, places=4)
        self.assertAlmostEqual(hi, 20 + .5 * 4 / 1024 / .1, places=4)

    def test_filter_and_acquisition_corners_are_wider_than_nominal(self):
        result = calculate("voltage", "divider",
                           {"cap_tol_pct": 25, "adc_cap_tol_pct": 25, "tolerance_pct": 1,
                            "temp_delta": 0})
        flo, fhi = bounds(metric(result, "RC 截止频率容差窗口"))
        fc = metric(result, "名义外部 RC 截止频率")
        self.assertAlmostEqual(flo / fc, 1 / (1.01 * 1.25), places=5)
        self.assertAlmostEqual(fhi / fc, 1 / (.99 * .75), places=5)
        self.assertGreater(metric(result, "RC 建立时间角点"),
                           metric(result, "满量程跳变到 ½ LSB 的 RC 建立时间"))

    def test_invalid_edits_report_actionable_failures(self):
        cases = [
            ("voltage", "divider", {"input_min": 500}, "输入量程"),
            ("voltage", "divider", {"r_high": "Infinity"}, "高侧电阻"),
            ("voltage", "divider", {"series_count": 2.2}, "需要整数"),
            ("voltage", "divider", {"adc_bits": True}, "需要有效数值"),
            ("voltage", "differential", {"op_output_high_v": .01}, "运放"),
            ("temperature", "linear", {"gain_mv_c": 0}, "不可为零"),
            ("temperature", "pt100", {"input_min": -200}, "叠加器件误差"),
        ]
        for kind, method, settings, msg in cases:
            with self.subTest(case=settings), self.assertRaisesRegex(ValueError, msg):
                calculate(kind, method, settings)


if __name__ == "__main__":
    unittest.main()
