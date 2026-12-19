"""Independent cases for the fixed-design balancing-bridge corner sweep."""
import math
import unittest

from sampling.balance_corners import calculate_balance_corners


def bridge_state(values, *, neutral_mean_a):
    bus = values["bus_v"]
    offset = values["balance_offset_v"]
    if abs(offset) >= bus / 2:
        raise ValueError("半母线电压为零或反向")
    limit = values["balance_limit_a"]
    current = min(limit, max(-limit, neutral_mean_a - values["balance_kp_a_v"] * offset))
    lower_rail = bus / 2 + offset
    upper_rail = bus / 2 - offset
    duty = lower_rail / bus
    ripple = upper_rail * duty / (values["balance_l_uh"] * 1e-6 * 40_000)
    rms_square = current ** 2 + ripple ** 2 / 12
    return {"state": {
        "active": True,
        "current_avg_a": current,
        "inductor_peak_a": abs(current) + ripple / 2,
        "switch_voltage_v": bus + 60,
        "loss_w": rms_square * values["balance_r_mohm"] * 1e-3,
        "midpoint_drift_v_s": (current - neutral_mean_a) / .002,
    }}


def result_row(result, group, label):
    return next(row for row in result[group] if row["label"] == label)


class BalanceCornerTests(unittest.TestCase):
    def setUp(self):
        self.values = {
            "balance_enabled": 1, "bus_v": 800., "balance_l_uh": 200.,
            "balance_r_mohm": 100., "balance_l_tol_pct": 25., "balance_r_rise_pct": 50.,
            "balance_limit_a": 8., "balance_peak_limit_a": 22., "balance_v_rating": 1200.,
            "peak_allow_pct": 75., "balance_offset_v": 0., "balance_kp_a_v": .5,
        }

    def test_fixed_design_worst_case_uses_three_independent_boundaries(self):
        calls = []

        def record(values, *, neutral_mean_a):
            calls.append((values, neutral_mean_a))
            return bridge_state(values, neutral_mean_a=neutral_mean_a)

        original = self.values.copy()
        result = calculate_balance_corners(self.values, record, neutral_mean_a=2., bus_bounds_v=(780., 840.))
        self.assertEqual(self.values, original)
        self.assertEqual(len(calls), 27)
        self.assertEqual({neutral for _, neutral in calls}, {2., 8., -8.})
        self.assertTrue(all(values["balance_limit_a"] == 8. for values, _ in calls))
        self.assertEqual(result_row(result, "metrics", "平衡桥容差覆盖")["value"], "27/27")

        peak = result_row(result, "metrics", "角点平衡电感峰值电流")
        ripple = 840 / (4 * 150e-6 * 40_000)
        self.assertAlmostEqual(peak["value"], 8 + ripple / 2)
        self.assertIn("840 V，L=150 µH", peak["note"])
        self.assertEqual(result_row(result, "checks", peak["label"])["state"], "fail")
        voltage = result_row(result, "metrics", "角点平衡桥功率管阻断应力")
        self.assertEqual(voltage["value"], 900.)
        self.assertEqual(result_row(result, "checks", voltage["label"])["state"], "pass")

        for mode in ("正向限流", "反向限流"):
            loss = result_row(result, "metrics", f"{mode}角点最高平衡桥损耗")
            self.assertAlmostEqual(loss["value"], .15 * (64 + ripple ** 2 / 12))
            self.assertIn("DCR=150 mΩ", loss["note"])
            self.assertEqual(result_row(result, "checks", f"{mode}角点电流能力")["state"], "pass")

    def test_unrealizable_half_bus_is_identified_with_its_case(self):
        self.values["balance_offset_v"] = 395.
        result = calculate_balance_corners(self.values, bridge_state, bus_bounds_v=(780., 840.))
        self.assertEqual(result_row(result, "metrics", "平衡桥容差覆盖")["value"], "15/27")
        coverage = result_row(result, "checks", "平衡桥容差工况覆盖")
        self.assertEqual(coverage["state"], "warn")
        diagnostic = next(row["text"] for row in result["derivation"] if row["title"] == "平衡桥角点诊断")
        self.assertIn("运行指令，Vdc=780 V，L=150 µH，DCR=100 mΩ", diagnostic)
        self.assertIn("半母线电压为零或反向", diagnostic)
        self.assertEqual(result_row(result, "checks", "角点平衡桥功率管阻断应力")["state"], "warn")

    def test_inactive_bridge_does_not_attempt_corner_solves(self):
        result = calculate_balance_corners({"balance_enabled": 0}, None)
        self.assertEqual(result, {"metrics": [], "checks": [], "derivation": []})

    def test_current_authority_does_not_pass_an_unachievable_command(self):
        def clipped(values, *, neutral_mean_a):
            result = bridge_state(values, neutral_mean_a=neutral_mean_a)
            if values["bus_v"] == 780 and neutral_mean_a > 0:
                result["state"]["current_avg_a"] = 2.
            return result

        result = calculate_balance_corners(self.values, clipped, bus_bounds_v=(780., 840.))
        forward = result_row(result, "checks", "正向限流角点电流能力")
        self.assertEqual(forward["state"], "warn")
        self.assertIn("最小可用幅值 2 A，要求 8 A", forward["detail"])
        self.assertEqual(result_row(result, "checks", "反向限流角点电流能力")["state"], "pass")

    def test_nonfinite_model_output_stays_in_the_diagnostics(self):
        def invalid(values, *, neutral_mean_a):
            result = bridge_state(values, neutral_mean_a=neutral_mean_a)
            result["state"]["loss_w"] = math.inf
            return result

        self.values.update(balance_l_tol_pct=0., balance_r_rise_pct=0.)
        result = calculate_balance_corners(self.values, invalid)
        self.assertEqual(result_row(result, "metrics", "平衡桥容差覆盖")["value"], "0/3")
        self.assertIsNone(result_row(result, "metrics", "角点平衡电感峰值电流")["value"])
        self.assertIn("loss_w", result["derivation"][-1]["text"])


if __name__ == "__main__":
    unittest.main()
