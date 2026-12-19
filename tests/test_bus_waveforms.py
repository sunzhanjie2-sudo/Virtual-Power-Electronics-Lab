"""Independent switched-charge checks for the DC-link waveform study."""
import math
import unittest

import numpy as np

from sampling.power_model import default_power
from sampling.waveforms import _boost, calculate_waveforms


def series(result, name, window="switching"):
    return np.asarray(result["windows"][window]["series"][name]["values"])


def animation(result, name, window="switching"):
    return np.asarray(result["windows"][window]["animation"][name]["values"])


class BusWaveforms(unittest.TestCase):
    def test_pv_discontinuous_current_closes_triangle_area(self):
        frequency, mean = 50_000, .1
        duration = 1 / frequency
        time = (np.arange(20_000) + .5) * duration / 20_000
        current, gate, diode, mode = _boost(time, 200, 400, 800e-6, frequency, mean, 20, 0.)
        # I_avg = peak × duty and the selected voltage, L and f give peak = 5 A × duty.
        duty = math.sqrt(mean / 5)
        self.assertEqual(mode, "DCM")
        self.assertAlmostEqual(float(np.mean(gate)), duty, places=4)
        self.assertAlmostEqual(float(np.mean(current)), mean, places=5)
        self.assertAlmostEqual(float(np.mean(diode)), 20 / 400, places=10)
        self.assertGreater(float(np.mean(current == 0)), .7)
        self.assertTrue(np.all(current >= 0))
        self.assertTrue(np.all(diode[gate] == 0))

    def test_positive_pv_and_negative_bdc_sum_at_same_sampling_instant(self):
        values = {**default_power("dc_single"), "pv_power_w": 8000, "bus_esr_mohm": 20}
        pv_delivery = .97 * 8000
        op = {"grid_power_w": 6000, "inverter_dc_power_w": 6100, "pv_bus_power_w": pv_delivery,
              "battery_bus_power_w": 6100 + 14 - pv_delivery, "capacitor_loss_w": 14}
        result = calculate_waveforms("dc_single", values, op)
        self.assertAlmostEqual(result["summary"]["mean_current_residual_a"], 0, places=10)
        self.assertLess(float(np.mean(series(result, "bdc_a"))), 0)
        np.testing.assert_allclose(series(result, "pv1_a") + series(result, "pv2_a"), series(result, "pv_a"))
        np.testing.assert_allclose(
            series(result, "pv_a") + series(result, "bdc_a")
            - series(result, "inverter_a") - series(result, "link_loss_a"),
            series(result, "cap_a"), atol=1e-12)
        cap = result["caps"][0]
        self.assertAlmostEqual(cap["loss_w"], .02 * cap["rms_a"]**2, places=10)

    def test_phase_shift_changes_combined_link_rms_at_same_power(self):
        values = {**default_power("dc_single"), "ac_fs_khz": 45, "dc_fs_khz": 45,
                  "pv_fs_khz": 45, "pv1_share_pct": 50}
        solar = values["pv_power_w"] * values["pv_eta"] / 100
        operating = {"grid_power_w": solar, "inverter_dc_power_w": solar, "battery_bus_power_w": 0}
        aligned = calculate_waveforms("dc_single", {**values, "pv2_phase_deg": 0}, operating)
        interleaved = calculate_waveforms("dc_single", {**values, "pv2_phase_deg": 180}, operating)
        pv_rms = lambda result: float(np.sqrt(np.mean(series(result, "pv_a")**2)))
        self.assertLess(pv_rms(interleaved), pv_rms(aligned))
        self.assertGreater(abs(aligned["summary"]["cap_rms_a"] - interleaved["summary"]["cap_rms_a"]), .05)
        self.assertAlmostEqual(interleaved["summary"]["mean_current_residual_a"], 0, places=10)

    def test_pv2_carrier_angle_is_relative_to_the_pv1_angle(self):
        values = {**default_power("dc_single"), "ac_fs_khz": 45, "dc_fs_khz": 45,
                  "pv_fs_khz": 45, "pv_phase_deg": 45, "pv2_phase_deg": 180}
        solar = values["pv_power_w"] * values["pv_eta"] / 100
        operating = {"grid_power_w": solar, "inverter_dc_power_w": solar, "battery_bus_power_w": 0}
        result = calculate_waveforms("dc_single", values, operating)
        timing = result["windows"]["switching"]["time_s"]
        half_cycle = round(1 / 90_000 / (timing[1] - timing[0]))
        np.testing.assert_array_equal(np.roll(series(result, "pv1_gate"), -half_cycle), series(result, "pv2_gate"))

    def test_balanced_three_phase_has_split_rail_and_neutral_charge(self):
        values = {**default_power("dc_three"), "pv_power_w": 0, "pf": .8,
                  "bus_esr_mohm": 32, "ttype_np_imbalance_v": 17}
        op = {"grid_power_w": 6000, "inverter_dc_power_w": 6050, "battery_bus_power_w": 6050}
        result = calculate_waveforms("dc_three", values, op)
        np.testing.assert_allclose(series(result, "grid_power_w", "line"), 6000, atol=1e-8)
        np.testing.assert_allclose(series(result, "upper_bus_v") + series(result, "lower_bus_v"),
                                   series(result, "bus_v"), atol=1e-10)
        np.testing.assert_allclose(series(result, "upper_cap_a") - series(result, "lower_cap_a"),
                                   series(result, "neutral_a") - result["summary"]["neutral_bias_a"], atol=1e-10)
        np.testing.assert_allclose(series(result, "bridge_a") + series(result, "bridge_a_b") + series(result, "bridge_a_c"),
                                   0, atol=1e-10)
        self.assertGreater(result["summary"]["neutral_rms_a"], .1)
        self.assertAlmostEqual(result["summary"]["mean_current_residual_a"], 0, places=10)
        upper, lower = result["caps"]
        self.assertEqual((upper["ref"], lower["ref"]), ("Cdc+", "Cdc−"))
        self.assertAlmostEqual(result["summary"]["capacitor_loss_w"],
                               .016 * (upper["rms_a"]**2 + lower["rms_a"]**2), places=10)

    def test_legacy_ideal_feed_preserves_single_phase_twice_line_pulsation(self):
        values = {**default_power("heric"), "ac_fs_khz": 48, "bus_esr_mohm": 0}
        op = {"grid_power_w": 4500, "inverter_dc_power_w": 4500}
        result = calculate_waveforms("heric", values, op)
        expected = 4500 / (2 * math.pi * values["grid_hz"] * values["bus_v"] * values["bus_cap_uf"] * 1e-6)
        self.assertGreater(result["summary"]["voltage_pp_v"], .97 * expected)
        self.assertLess(result["summary"]["voltage_pp_v"], 1.09 * expected)
        self.assertAlmostEqual(result["summary"]["mean_current_residual_a"], 0, places=10)

    def test_ac_coupled_pv_only_affects_supplied_operating_point(self):
        values = default_power("ac_single")
        op = {"grid_power_w": 3200, "inverter_dc_power_w": 3300, "battery_bus_power_w": 3300}
        result = calculate_waveforms("ac_single", {**values, "pv_power_w": 2400}, op)
        other = calculate_waveforms("ac_single", {**values, "pv_power_w": 3300}, op)
        self.assertEqual(result["summary"], other["summary"])
        self.assertNotIn("pv_a", result["windows"]["line"]["series"])

    def test_unclosed_mean_is_reported_before_periodic_ripple_integration(self):
        values = {**default_power("ac_single"), "bus_esr_mohm": 0}
        op = {"grid_power_w": 3000, "inverter_dc_power_w": 3100, "battery_bus_power_w": 3000}
        result = calculate_waveforms("ac_single", values, op)
        expected = -100 / values["bus_v"]
        self.assertAlmostEqual(result["summary"]["mean_current_residual_a"], expected)
        self.assertAlmostEqual(result["summary"]["charge_residual_c"], expected / values["grid_hz"])
        self.assertTrue(any("平均功率尚有差额" in note for note in result["notes"]))

    def test_timebase_limit_reports_actionable_error(self):
        values = {**default_power("heric"), "ac_fs_khz": 100_000, "grid_hz": 20}
        with self.assertRaisesRegex(ValueError, "时间网格"):
            calculate_waveforms("heric", values, {"grid_power_w": 1, "inverter_dc_power_w": 1})

    def test_bridge_animation_matches_displayed_switching_node_levels(self):
        for topology in ("dc_three", "dc_single", "pcs"):
            with self.subTest(topology=topology):
                values = default_power(topology)
                operating_point = {"grid_power_w": 4000, "inverter_dc_power_w": 4100,
                                   "battery_bus_power_w": 3100}
                result = calculate_waveforms(topology, values, operating_point)
                suffixes = ("", "_b", "_c") if topology == "dc_three" else ("",)
                for suffix in suffixes:
                    for window in ("line", "switching"):
                        state = animation(result, f"bridge_state{suffix}", window)
                        voltage = series(result, f"bridge_v{suffix}", window)
                        np.testing.assert_array_equal(state, np.sign(voltage))
                        self.assertEqual(len(state), len(result["windows"][window]["time_s"]))
                    states = animation(result, f"bridge_state{suffix}", "line")
                    self.assertEqual(set(states), {-1, 0, 1})

    def test_pv_dcm_animation_distinguishes_energy_storage_release_and_zero_current(self):
        values = {**default_power("dc_single"), "pv_power_w": 30}
        result = calculate_waveforms("dc_single", values, {
            "grid_power_w": 1000, "inverter_dc_power_w": 1030, "battery_bus_power_w": 1001,
            "pv_bus_power_w": 29,
        })
        for index in (1, 2):
            states = animation(result, f"pv{index}_state")
            self.assertEqual(set(states), {-1, 0, 1})
            np.testing.assert_array_equal(states == 1, series(result, f"pv{index}_gate"))
            np.testing.assert_array_equal(states == -1, series(result, f"pv{index}_a") > 0)
            np.testing.assert_array_equal(states == 0, series(result, f"pv{index}_inductor_a") == 0)

    def test_stopped_bridge_state_is_distinct_from_pwm_zero(self):
        values = default_power("ac_single")
        idle = calculate_waveforms("ac_single", values, {
            "grid_power_w": 0, "inverter_dc_power_w": 0, "battery_bus_power_w": 0,
        })
        self.assertEqual(set(animation(idle, "bridge_state")), {2})
        self.assertEqual(set(animation(idle, "bdc1_state")), {0})
        self.assertEqual(set(series(idle, "bridge_v")), {0})
        self.assertEqual(set(series(idle, "bdc1_switch_v")), {0})

    def test_bdc_animation_rail_selection_stays_independent_of_current_direction(self):
        values = default_power("ac_single")
        charge = calculate_waveforms("ac_single", values, {
            "grid_power_w": -3500, "inverter_dc_power_w": -3400, "battery_bus_power_w": -3400,
        })
        positive_rail = series(charge, "bdc1_switch_v") > 0
        states = animation(charge, "bdc1_state")
        self.assertEqual(set(states), {-1, 1})
        np.testing.assert_array_equal(states == 1, positive_rail)
        self.assertLess(float(np.mean(series(charge, "bdc1_inductor_a"))), 0)
