"""Check the signal chain from grid current feedback to PWM, switches and the common DC link."""
import unittest
from unittest.mock import patch

import numpy as np

from sampling.grid_control import simulate_grid_current
from sampling.power_model import default_power
from sampling.waveforms import add_control_step_window, calculate_waveforms


def branch_point(power):
    # Fixed 80 W of AC-stage loss in either direction; an ideal BDC supplies the balance.
    return {"grid_power_w": power, "inverter_dc_power_w": power + 80, "battery_bus_power_w": power + 80}


class GridControlWaveforms(unittest.TestCase):
    def test_current_controller_drives_animation_and_dc_bridge_pulses(self):
        values = {**default_power("ac_single"), "grid_inverter_control": 1, "grid_rectifier_control": 2,
                  "ac_phase_deg": 67}
        for power, algorithm in ((3600., 1), (-3600., 2)):
            with self.subTest(power=power):
                result = calculate_waveforms("ac_single", values, branch_point(power))
                control = result["control"]
                self.assertEqual(control["algorithm"], algorithm)
                self.assertEqual(control["power_ref_w"], power)
                self.assertAlmostEqual(control["power_measured_w"], power, delta=abs(power) * .04)
                window = result["windows"]["switching"]
                time = np.asarray(window["time_s"])
                get = lambda key: np.asarray(window["series"][key]["values"])
                voltage, signed_duty = get("bridge_cmd_v"), get("grid_modulation")
                np.testing.assert_allclose(signed_duty, voltage / values["bus_v"])
                carrier = 2 * np.abs((time * values["ac_fs_khz"] * 1000 + 67 / 360) % 1 - .5)
                states = np.sign(signed_duty) * (carrier < abs(signed_duty))
                np.testing.assert_array_equal(window["animation"]["bridge_state"]["values"], states)
                np.testing.assert_array_equal(get("bridge_v"), states * values["bus_v"])
                bias = result["summary"]["inverter_upper_bias_a"]
                np.testing.assert_allclose(get("inverter_a") - bias, states * get("bridge_a"), atol=1e-12)
                np.testing.assert_allclose(get("grid_error_a"), get("grid_ref_a") - get("grid_a"))
                np.testing.assert_allclose(get("grid_power_w"), get("grid_v") * get("grid_a"))

    def test_three_phase_signed_feedback_and_asymmetric_rails(self):
        values = {**default_power("ac_three"), "grid_rectifier_control": 1, "ttype_np_imbalance_v": 13}
        result = calculate_waveforms("ac_three", values, branch_point(-4000.))
        win = result["windows"]["line"]
        get = lambda key: np.asarray(win["series"][key]["values"])
        total_power = 0.
        sum_current = 0.
        for phase in ("", "_b", "_c"):
            signed_duty = get("grid_modulation" + phase)
            rail = np.where(signed_duty >= 0, values["bus_v"]/2 + 13, values["bus_v"]/2 - 13)
            np.testing.assert_allclose(signed_duty * rail, get("bridge_cmd_v" + phase))
            np.testing.assert_array_equal(win["animation"]["bridge_state" + phase]["values"],
                                          np.sign(get("bridge_v" + phase)))
            total_power += get("grid_v" + phase) * get("grid_a" + phase)
            sum_current += get("bridge_a" + phase)
        np.testing.assert_allclose(total_power, get("grid_power_w"), atol=1e-10)
        np.testing.assert_allclose(sum_current, 0., atol=1e-8)
        self.assertLess(result["control"]["power_measured_w"], 0.)

    def test_saturation_leaves_real_ac_power_error_in_the_link(self):
        values = {**default_power("heric"), "grid_inverter_control": 2, "bus_v": 270.,
                  "ac_copper_mohm": 100.}
        power = 1600.
        result = calculate_waveforms("heric", values, branch_point(power))
        feedback = result["control"]
        self.assertTrue(feedback["clipped"])
        difference = power - feedback["power_measured_w"]
        self.assertGreater(abs(difference), 50.)
        self.assertAlmostEqual(result["summary"]["mean_current_residual_a"] * values["bus_v"], difference, places=7)
        self.assertGreater(feedback["tracking_rms_a"], 1.)

    def test_cache_reuses_ac_response_but_recomputes_dc_operating_point(self):
        values = {**default_power("heric"), "grid_inverter_control": 2}
        cache = {}
        with patch("sampling.waveforms.simulate_grid_current", wraps=simulate_grid_current) as simulate:
            first = calculate_waveforms("heric", values, branch_point(2750.), control_cache=cache)
            point = {**branch_point(2750.), "inverter_dc_power_w": 2890.}
            second = calculate_waveforms("heric", values, point, control_cache=cache)
            self.assertEqual(simulate.call_count, 1)
        self.assertEqual(first["control"], second["control"])
        bias_change = second["summary"]["inverter_upper_bias_a"] - first["summary"]["inverter_upper_bias_a"]
        self.assertAlmostEqual(bias_change * values["bus_v"], 60.)

    def test_legacy_and_idle_have_no_closed_loop_traces(self):
        values = {**default_power("heric"), "grid_rectifier_control": 2}
        for power in (0., 3000.):
            result = calculate_waveforms("heric", values, branch_point(power))
            self.assertIsNone(result["control"])
            self.assertNotIn("grid_ref_a", result["windows"]["line"]["series"])
            add_control_step_window("heric", values, result)
            self.assertNotIn("control_step", result["windows"])

    def test_teaching_step_doubles_the_reference_without_changing_dc_link_results(self):
        values = {**default_power("ac_single"), "grid_rectifier_control": 2, "pf": 1.}
        power = -2300.
        result = calculate_waveforms("ac_single", values, branch_point(power))
        original_summary = result["summary"].copy()
        add_control_step_window("ac_single", values, result)
        demo = result["windows"]["control_step"]
        time = np.asarray(demo["time_s"])
        self.assertEqual(demo["step_time_s"], .5 / values["grid_hz"])
        after = time >= demo["step_time_s"]
        get = lambda key: np.asarray(demo["series"][key]["values"])
        full = np.sqrt(2) * power / values["grid_v"] * np.cos(2 * np.pi * values["grid_hz"] * time)
        np.testing.assert_allclose(get("grid_ref_a"), np.where(after, full, full / 2), atol=1e-9)
        # A step in reference cannot cause a step in inductor current.
        crossing = np.flatnonzero(after)[0]
        self.assertGreater(get("grid_error_a")[crossing], .4 * abs(full[crossing]))
        self.assertLess(abs(get("grid_a")[crossing] - get("grid_a")[crossing - 1]), .1)
        np.testing.assert_array_equal(demo["animation"]["bridge_state"]["values"], np.sign(get("bridge_v")))
        self.assertNotIn("bus_v", demo["series"])
        self.assertNotIn("bdc1_state", demo["animation"])
        self.assertEqual(original_summary, result["summary"])
