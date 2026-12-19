"""Independent reference cases for the main power-stage calculator."""

import json
from math import isfinite, pi, sin, sqrt
import unittest

from sampling.power_model import POWER_FIELDS, calculate_power, default_power


def metric(result, label):
    return next(row["value"] for row in result["metrics"] if row["label"] == label)


def condition(result, label):
    return next(row for row in result["checks"] if row["label"] == label)


class PowerExamples(unittest.TestCase):
    def test_dual_pv_string_currents_follow_independent_mpp_voltage(self):
        values = {"bus_v": 420, "pv_power_w": 3000, "pv1_share_pct": 60, "pv_low_v": 300,
                  "pv2_low_v": 240, "pv_eta": 97}
        both = calculate_power("dc_single", values)
        self.assertAlmostEqual(metric(both, "PV1 输入平均电流"), 1800/300)
        self.assertAlmostEqual(metric(both, "PV2 输入平均电流"), 1200/240)
        self.assertAlmostEqual(metric(both, "PV Boost 母线输出功率"), 2910)
        one = calculate_power("dc_single", {**values, "pv1_share_pct": 100, "pv2_low_v": 480})
        self.assertEqual(metric(one, "PV2 输入平均电流"), 0)
        self.assertEqual(metric(one, "PV2 电感峰峰纹波"), 0)

    def test_pcs_bus_and_battery_supply_the_inverter_losses(self):
        values = {"grid_v": 207, "power_w": 6000, "low_v": 200, "dc_eta": 96}
        grid = calculate_power("single", values)
        result = calculate_power("pcs", values)
        bus_power = 6000 + metric(grid, "交流支路估算损耗")
        self.assertAlmostEqual(metric(result, "逆变级要求的母线功率"), bus_power)
        self.assertAlmostEqual(metric(result, "低压端升压输入电流"), (bus_power/.96)/200)
        self.assertAlmostEqual(metric(result, "电池充电电流"), 30)

    def test_pcc_rms_and_current_limit_at_207_volts(self):
        ready = {"grid_v": 207, "power_w": 6000, "grid_limit_a": 30}
        unity = calculate_power("single", ready)
        reactive = calculate_power("single", {**ready, "pf": .8})
        self.assertAlmostEqual(metric(unity, "交流电流有效值"), 28.985507246376812)
        self.assertEqual(condition(unity, "PCC 电流")["state"], "pass")
        self.assertAlmostEqual(metric(reactive, "交流视在功率"), 7500)
        self.assertAlmostEqual(metric(reactive, "交流电流有效值"), 7500/207)
        self.assertEqual(condition(reactive, "PCC 电流")["state"], "fail")

    def test_lcl_frequency_uses_parallel_inductance(self):
        result = calculate_power("single", {"ac_l1_uh": 600, "ac_l2_uh": 250, "ac_cf_uf": 4.7})
        capacitor = 4.7e-6
        parallel_inductance = 1 / (1/(600e-6) + 1/(250e-6))
        self.assertAlmostEqual(metric(result, "LCL 无阻尼谐振频率"),
                               1/(2*pi*sqrt(parallel_inductance*capacitor)))
        self.assertEqual(len(result["frequency"]), 121)
        self.assertTrue(all(f1<f2 for (f1,_),(f2,_) in zip(result["frequency"],result["frequency"][1:])))

    def test_bus_double_line_frequency_energy_envelope(self):
        result = calculate_power("single", {"bus_v": 420, "bus_cap_uf": 2720,
                                             "power_w": 6000, "pf": .8, "grid_hz": 50})
        cap = 2720e-6
        nominal_energy = .5*cap*420**2
        omega_ripple = 2*pi*100
        energy_half_span = 7500/omega_ripple
        high = sqrt(2*(nominal_energy+energy_half_span)/cap)
        low = sqrt(2*(nominal_energy-energy_half_span)/cap)
        self.assertAlmostEqual(metric(result, "母线最高电压"), high)
        self.assertAlmostEqual(metric(result, "母线 2f 纹波"), high-low)
        self.assertAlmostEqual(metric(result, "母线电容 2f 电流"), (7500/420)/sqrt(2))
        self.assertEqual(condition(result, "母线平方电压包络")["state"], "pass")

    def test_bus_capacitance_that_cannot_hold_energy_fails(self):
        result = calculate_power("single", {"bus_cap_uf": 50})
        self.assertEqual(condition(result, "母线平方电压包络")["state"], "fail")
        self.assertGreater(metric(result, "母线最高电压"), 420)

    def test_pv_duty_and_ripple_follow_inductor_volt_seconds(self):
        result = calculate_power("pv", {"low_v": 200, "bus_v": 420, "power_w": 3000,
                                        "dc_eta": 96, "dc_fs_khz": 40, "dc_l_uh": 330})
        # Balance 200 V on the rise and 220 V on the fall. Then integrate V/L over t_on.
        fall_over_rise_time = 200/220
        on_fraction = 1/(1+fall_over_rise_time)
        cycle = 25e-6
        pp = 200/330e-6*cycle*on_fraction
        self.assertAlmostEqual(metric(result, "升压占空比"), on_fraction*100)
        self.assertAlmostEqual(metric(result, "升压每相电感峰峰纹波"), pp)
        self.assertAlmostEqual(metric(result, "低压端升压输入电流"), 15.625)
        self.assertAlmostEqual(metric(result, "升压每相电感峰值"), 15.625+pp/2)

    def test_bdc_two_phase_rms_and_energy_use_each_phase_current(self):
        result = calculate_power("battery", {"phases": 2, "low_v": 200, "bus_v": 420,
                                             "power_w": 6000, "dc_eta": 96,
                                             "dc_fs_khz": 40, "dc_l_uh": 330})
        avg = 31.25/2
        delta = 200*(25e-6*11/21)/330e-6
        a, b = avg-delta/2, avg+delta/2
        # Mean square of a linear ramp from a to b.
        expected_rms = sqrt((a*a+a*b+b*b)/3)
        self.assertAlmostEqual(metric(result, "降压占空比"), 200/420*100)
        self.assertAlmostEqual(metric(result, "电池充电电流"), 30)
        self.assertAlmostEqual(metric(result, "低压端升压输入电流"), 31.25)
        self.assertAlmostEqual(metric(result, "升压每相电感有效值"), expected_rms)
        self.assertAlmostEqual(metric(result, "峰值储能"), .5*330e-6*b**2)
        self.assertEqual(condition(result, "连续导通假设")["state"], "pass")
        lightly_loaded = calculate_power("battery", {"power_w": 10, "phases": 2})
        self.assertEqual(condition(lightly_loaded, "连续导通假设")["state"], "fail")

    def test_charge_direction_uses_battery_terminal_power(self):
        result = calculate_power("battery", {"phases": 3, "low_v": 200, "bus_v": 420,
                                             "power_w": 6000, "dc_i_limit": 28,
                                             "dc_fs_khz": 40, "dc_l_uh": 330, "dc_dcr_mohm": 20})
        on_time = (200/420) / 40000
        half_ripple = ((420-200) / 330e-6) * on_time / 2
        self.assertAlmostEqual(metric(result, "降压每相电感峰值"), 10+half_ripple)
        self.assertAlmostEqual(metric(result, "降压电感铜耗"), 3*.02*(10**2+half_ripple**2/3))
        self.assertEqual(condition(result, "电池充电电流")["state"], "fail")

    def test_heric_bypass_current_matches_zero_vector_integration_at_pf_one(self):
        result = calculate_power("heric", {"grid_v": 230, "power_w": 6000, "pf": 1,
                                          "aux_vf": 1.25})
        i_peak = sqrt(2)*6000/230
        modulation = min(metric(result, "调制度"), 1)
        sample_count = 5000
        half_cycle_sines = [sin(pi*(j+.5)/sample_count) for j in range(sample_count)]
        current = sum(i_peak*x*(1-modulation*x) for x in half_cycle_sines)/sample_count
        self.assertAlmostEqual(metric(result, "HERIC 旁路平均整流电流"), current, places=5)
        self.assertAlmostEqual(metric(result, "HERIC 旁路二极管功耗分配"), 1.25*current, places=5)

    def test_switch_stress_and_derated_margin(self):
        result = calculate_power("pv", {"bus_v": 420, "overshoot_v": 110,
                                        "mos_v": 650, "peak_allow_pct": 80})
        self.assertEqual(metric(result, "开关耐压应力包络"), 530)
        self.assertEqual(metric(result, "降额后电压裕量"), -10)
        self.assertEqual(condition(result, "功率管降额电压")["state"], "fail")

    def test_all_topologies_produce_serializable_results_with_isolated_defaults(self):
        for topology in POWER_FIELDS:
            with self.subTest(topology=topology):
                values = default_power(topology)
                values["power_w"] = 42
                self.assertNotEqual(default_power(topology)["power_w"], 42)
                result = calculate_power(topology, default_power(topology))
                json.dumps(result, allow_nan=False)
                self.assertTrue(result["components"])
                self.assertTrue(result["derivation"])
                self.assertTrue(all(isfinite(x) and isfinite(y) for x,y in result["transfer"]))

    def test_rejects_bad_phase_count_impossible_boost_and_non_finite_inputs(self):
        scenarios = (("battery", {"phases": 1.5}, "整数"),
                     ("pv", {"low_v": 420, "bus_v": 420}, "低压直流端"),
                     ("single", {"grid_v": "nan"}, "范围|应在"),
                     ("pv", [], "参数"),
                     ("other", {}, "无法识别"))
        for topology, values, message in scenarios:
            with self.subTest(topology=topology, values=values), self.assertRaisesRegex(ValueError, message):
                calculate_power(topology, values)


if __name__ == "__main__":
    unittest.main()
