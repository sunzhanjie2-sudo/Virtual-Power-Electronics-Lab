"""Independent SPS and CLLC sizing checks at the battery/PCS boundary."""

import math
import unittest

import numpy as np

from sampling.isolated_battery import battery_switching_waveform, calculate_isolated_battery


BASE = {"bus_v": 420, "low_v": 200, "dc_fs_khz": 40, "phases": 1,
        "dc_mos_v": 650, "overshoot_v": 70, "peak_allow_pct": 80}


def measurement(result, label):
    return next(row["value"] for row in result["metrics"] if row["label"] == label)


class IsolatedBatteryExamples(unittest.TestCase):
    def test_port_backflow_and_ripple_match_triangular_area_both_directions(self):
        v = dict(BASE, bus_v=400, dc_turns_ratio=2, dc_fs_khz=50, dab_leakage_uh=50)
        # |phi| = 45 degrees. Ipk = 20 A, reverse triangular area at each of two edges.
        # The mean-square current includes two 1/8-cycle ramps, each of mean square Ipk²/3.
        ripple_hv = math.sqrt(20**2 * (.75 + .25/3) - (6000/400)**2)
        for power in (-6000, 6000):
            state = calculate_isolated_battery("dab", v, power)["state"]
            self.assertAlmostEqual(state["phase_shift_deg"], math.copysign(45, power))
            for key, turns in (("hv", 1), ("lv", 2)):
                port = state["dab_ports"][key]
                self.assertAlmostEqual(port["reverse_w_per_module"], 2 * .0625 * 400 * 20 / 2)
                self.assertAlmostEqual(port["ripple_rms_a"], turns * ripple_hv)
                self.assertAlmostEqual(port["aiding_a"], turns * 20)

    def test_interleaved_port_rms_and_reverse_flow_against_midpoint_quadrature(self):
        v = dict(BASE, phases=3, bdc_interleave=2, bdc_phase_step_deg=77., bdc_phase_deg=351.,
                 dc_turns_ratio=1.8)
        time = (np.arange(65536) + .5) / (65536 * 40000)
        for power in (5500., -4700.):
            state = calculate_isolated_battery("dab", v, power)["state"]
            waves = [battery_switching_waveform(state, time, phase_deg=351+i*77) for i in range(3)]
            for port, trace, voltage in (("hv", "bus_current_a", 420.), ("lv", "battery_current_a", 200.)):
                summed = sum(w[trace] for w in waves)
                result = state["dab_ports"][port]
                self.assertAlmostEqual(result["ripple_rms_a"], np.std(summed), delta=.002)
                backward = np.maximum(0, -math.copysign(1, power)*voltage*waves[0][trace])
                self.assertAlmostEqual(result["reverse_w_per_module"], np.mean(backward), delta=.15)

    def test_rectified_double_frequency_makes_180_degrees_coincident(self):
        v = dict(BASE, bus_v=400, dc_turns_ratio=2, dc_fs_khz=50, dab_leakage_uh=50,
                 phases=2, bdc_interleave=2)
        def ripple(angle):
            return calculate_isolated_battery("dab", dict(v, bdc_phase_step_deg=angle), 6000)["state"]["dab_ports"]["hv"]["ripple_rms_a"]
        self.assertAlmostEqual(ripple(0), ripple(180))
        self.assertAlmostEqual(ripple(90), 4.0642883894, places=8)
        self.assertLess(ripple(90), .68*ripple(180))

    def test_device_charge_direction_and_bounds(self):
        v = dict(BASE, bus_v=400, dc_turns_ratio=2, dc_fs_khz=50, dab_leakage_uh=50,
                 dab_hv_leg_nc=250, dab_hv_dead_ns=50, dab_lv_leg_nc=2100, dab_lv_dead_ns=50)
        def results(settings, power=6000):
            result = calculate_isolated_battery("dab", settings, power)
            return result["state"], {check["label"]:check["state"] for check in result["checks"]}
        state, checks = results(v)
        high, low = "DAB 高压桥死区电荷初筛", "DAB 电池桥死区电荷初筛"
        self.assertEqual((checks[high], checks[low]), ("pass", "fail"))
        self.assertEqual(state["dab_ports"]["hv"]["charge_margin_nc"], 750.)
        self.assertEqual(results(dict(v, dab_hv_leg_nc=0))[1][high], "info")
        self.assertEqual(results(dict(v, dab_hv_dead_ns=3000))[1][high], "warn")
        mismatch, checks = results(dict(v, dc_turns_ratio=1.5), power=500)
        self.assertLess(mismatch["dab_ports"]["lv"]["aiding_a"], 0)
        self.assertEqual(checks[low], "fail")
        self.assertNotIn(high, results(dict(v, switch_device=1))[1])
        idle, checks = results(v, 0)
        self.assertEqual(idle["dab_ports"]["hv"]["ripple_rms_a"], 0.)
        self.assertIsNone(idle["dab_ports"]["hv"]["aiding_a"])
        self.assertNotIn(high, checks)
        self.assertNotIn("dab_ports", results(v, 12000)[0])

    def test_sps_matched_bridge_piecewise_peak_and_mean_square(self):
        state = calculate_isolated_battery("dab", BASE, 4000)["state"]
        d = state["phase_shift_deg"] / 360
        peak = 420*d/(40_000*65e-6)
        flat_fraction = 1-2*d
        # Ideal equal-voltage DAB consists of two current ramps and two constant-current portions.
        self.assertAlmostEqual(state["high_switch_peak_a"], peak)
        self.assertAlmostEqual(state["high_bridge_rms_a"]**2, peak**2*(flat_fraction + 2*d/3))
        self.assertAlmostEqual(state["max_transfer_w"], 420**2/(8*40_000*65e-6))

    def test_sps_dual_bridge_power_integrals_reverse_sign(self):
        settings = {**BASE, "dc_turns_ratio": 1.96, "phases": 2}
        duration = 1/40_000
        time = (np.arange(65_536)+.5)*duration/65_536
        for power in (5500, -5500):
            with self.subTest(power=power):
                state = calculate_isolated_battery("dab", settings, power)["state"]
                wave = battery_switching_waveform(state, time)
                self.assertAlmostEqual(np.mean(wave["bus_current_a"])*420, power/2, delta=.7)
                self.assertAlmostEqual(np.mean(wave["battery_current_a"])*200, power/2, delta=.7)
                self.assertGreater(state["phase_shift_deg"]*power, 0)

    def test_sps_power_limit_is_reported_before_synthesis(self):
        result = calculate_isolated_battery("dab", BASE, 10_000)
        self.assertAlmostEqual(result["state"]["phase_shift_deg"], 90)
        self.assertFalse(result["state"]["feasible"])
        with self.assertRaisesRegex(ValueError, "DAB"):
            battery_switching_waveform(result["state"], [0.])

    def test_cllc_at_series_resonance_and_matched_referred_ports(self):
        resonant_hz = 40_000
        inductance = 20e-6
        capacitance = 1 / (math.tau*resonant_hz)**2 / inductance
        settings = {**BASE, "cllc_hv_c_nf": capacitance*1e9, "cllc_lm_uh": 200}
        cycle = (np.arange(8192)+.5)/8192/resonant_hz
        ac_rms_v = math.sqrt(8)*420/math.pi
        for power, terminal_power in ((4000, 4200), (-4200, -4000)):
            with self.subTest(power=power):
                result = calculate_isolated_battery("cllc", settings, power, terminal_power)
                state = result["state"]
                self.assertAlmostEqual(measurement(result, "CLLC 高压侧串联谐振频率"), 40.)
                self.assertAlmostEqual(measurement(result, "CLLC 当前频率的预测增益"), 1.)
                self.assertAlmostEqual(measurement(result, "CLLC 输出功率预测"), 4000)
                self.assertAlmostEqual(measurement(result, "CLLC 励磁电流有效值／模块"),
                                       ac_rms_v/(math.tau*resonant_hz*200e-6))
                wave = battery_switching_waveform(state, cycle)
                self.assertAlmostEqual(np.mean(wave["bus_current_a"])*420, math.copysign(4000,power), delta=.1)
                self.assertAlmostEqual(np.mean(wave["battery_current_a"])*200, math.copysign(4000,power), delta=.1)

    def test_cllc_transformer_mismatch_does_not_create_a_false_waveform(self):
        result = calculate_isolated_battery("cllc", {**BASE, "dc_turns_ratio": 1.4}, 4000)
        self.assertAlmostEqual(measurement(result, "CLLC 标称点所需增益"), 1.5)
        self.assertFalse(result["state"]["feasible"])
        with self.assertRaisesRegex(ValueError, "CLLC"):
            battery_switching_waveform(result["state"], [0.])

    def test_isolated_battery_can_be_above_the_dc_link(self):
        result = calculate_isolated_battery("dab", {**BASE, "low_v": 630}, 4000, bus_high_v=430)
        self.assertTrue(result["state"]["feasible"])
        self.assertAlmostEqual(measurement(result, "隔离变压器匝比"), 2/3)
        self.assertAlmostEqual(measurement(result, "高压桥单管阻断电压包络"), 500.)
        self.assertAlmostEqual(measurement(result, "电池桥单管阻断电压包络"), 700.)
        self.assertEqual(next(row["state"] for row in result["checks"] if "电池桥" in row["label"]), "fail")


if __name__ == "__main__":
    unittest.main()
