"""Independent checks for the split-link balancing leg."""

import math
import unittest

import numpy as np

from sampling.balance_model import balance_switching_waveform, calculate_balance


BASE = {"balance_enabled": 1, "bus_v": 800., "bus_cap_uf": 1200., "overshoot_v": 70.}


class BalanceModelExamples(unittest.TestCase):
    def test_ideal_half_duty_current_has_known_ripple_and_rms(self):
        state = calculate_balance({**BASE, "balance_r_mohm": 0.}, 3.)["state"]
        expected_pp = 400. / (2. * 330e-6 * 40_000.)
        self.assertAlmostEqual(state["duty"], .5)
        self.assertAlmostEqual(state["inductor_pp_a"], expected_pp)
        self.assertAlmostEqual(state["inductor_peak_a"], 3. + expected_pp / 2.)
        self.assertAlmostEqual(state["inductor_rms_a"], math.sqrt(3.**2 + expected_pp**2 / 12.))
        self.assertAlmostEqual(state["conduction_loss_w"], .047 * state["inductor_rms_a"]**2)
        self.assertAlmostEqual(state["upper_switch_rms_a"]**2 + state["lower_switch_rms_a"]**2,
                               state["inductor_rms_a"]**2)

    def test_signed_rail_kcl_and_dc_power_with_finite_r(self):
        inputs = {**BASE, "balance_offset_v": 11., "balance_r_mohm": 270., "balance_phase_deg": 37.}
        phases = (np.arange(20_000) + .5) / 20_000
        for burden in (-1., 12.):
            with self.subTest(burden=burden):
                state = calculate_balance(inputs, burden)["state"]
                duty = state["duty"]
                cycle = np.r_[duty * phases, duty + (1 - duty) * phases] - state["phase_deg"] / 360
                waveform = balance_switching_waveform(state, cycle / state["frequency_hz"])
                upper, lower = waveform["upper_rail_draw_a"], waveform["lower_rail_return_a"]
                np.testing.assert_allclose(upper - lower, waveform["midpoint_injection_a"])
                np.testing.assert_allclose(waveform["upper_gate"] + waveform["lower_gate"], 1.)
                weights = np.repeat([duty, 1 - duty], phases.size) / phases.size
                self.assertAlmostEqual(float(weights @ (upper - lower)), burden - 5.5, places=6)
                instant_power = 389. * upper + 411. * lower
                self.assertAlmostEqual(float(weights @ instant_power), state["copper_loss_w"], places=6)
                self.assertAlmostEqual(state["duty"], (411. + .270 * (burden - 5.5))/800.)

    def test_initial_correction_and_insufficient_authority_have_correct_sign(self):
        state = calculate_balance({**BASE, "balance_offset_v": 10.}, 2.)["state"]
        self.assertEqual(state["requested_a"], -3.)
        self.assertEqual(state["residual_a"], 5.)
        self.assertAlmostEqual(state["midpoint_drift_v_s"], -5. / (4. * 1200e-6))
        self.assertAlmostEqual(state["midpoint_tau_s"], (4. * 1200e-6) / .5)
        self.assertEqual(state["settled_offset_v"], 0.)
        result = calculate_balance({**BASE, "balance_limit_a": 2.}, 3.)
        self.assertEqual(result["state"]["current_avg_a"], 2.)
        self.assertEqual(result["state"]["residual_a"], 1.)
        self.assertIsNone(result["state"]["settled_offset_v"])
        self.assertEqual(result["checks"][0]["state"], "warn")

    def test_peak_and_full_bus_device_voltage_are_checked(self):
        result = calculate_balance({**BASE, "balance_peak_limit_a": 6., "balance_v_rating": 1000.},
                                   bus_high_v=816.)
        state = result["state"]
        flags = {check["label"]: check["state"] for check in result["checks"]}
        self.assertEqual(state["switch_voltage_v"], 886.)
        self.assertEqual(flags["平衡桥功率管阻断电压"], "fail")
        self.assertEqual(flags["平衡电感峰值电流"], "fail")
        self.assertAlmostEqual(state["loss_w"], state["inductor_loss_w"] +
                               state["conduction_loss_w"] + state["switching_loss_w"])

    def test_dcr_and_weak_half_bus_limit_average_before_current_setpoint(self):
        inputs = {**BASE, "bus_v": 100., "balance_offset_v": 49., "balance_kp_a_v": 0.,
                  "balance_r_mohm": 500., "balance_core_w": 2.}
        state = calculate_balance(inputs, 7.)["state"]
        self.assertEqual(state["authority_max_a"], 2.)
        self.assertEqual(state["current_avg_a"], 2.)
        self.assertEqual(state["duty"], 1.)
        self.assertEqual(state["inductor_pp_a"], 0.)
        self.assertEqual(state["copper_loss_w"], 2.)
        self.assertEqual(state["core_loss_w"], 0.)
        self.assertEqual(state["switching_loss_w"], 0.)
        self.assertEqual(state["residual_a"], 5.)

    def test_disabled_legacy_values_have_no_balancer_currents_or_losses(self):
        values = {key: value for key, value in BASE.items() if key != "balance_enabled"}
        result = calculate_balance(values, 1.5)
        state = result["state"]
        self.assertTrue(all(not result[key] for key in ("metrics", "checks", "components", "derivation")))
        self.assertFalse(state["active"])
        self.assertEqual(state["loss_w"], 0.)
        self.assertEqual(state["residual_a"], 1.5)
        for values in balance_switching_waveform(state, [0., 1e-6]).values():
            np.testing.assert_array_equal(values, [0., 0.])

    def test_igbt_and_antiparallel_diode_use_correct_direction(self):
        inputs = {**BASE, "bus_v": 100., "balance_limit_a": 15., "balance_r_mohm": 0.,
                  "switch_device": 1, "igbt_vce_v": 1.5, "igbt_r_mohm": 0.,
                  "igbt_diode_v": .8, "igbt_diode_mohm": 0.}
        for average in (-10., 10.):
            with self.subTest(average=average):
                state = calculate_balance(inputs, average)["state"]
                forward = "upper" if average > 0. else "lower"
                reverse = "lower" if average > 0. else "upper"
                self.assertAlmostEqual(state[f"{forward}_conduction_loss_w"], 7.5)
                self.assertAlmostEqual(state[f"{reverse}_conduction_loss_w"], 4.)
                self.assertGreater(state[f"{forward}_switching_loss_w"], 0.)
                self.assertEqual(state[f"{reverse}_switching_loss_w"], 0.)

    def test_impossible_midpoint_rejected(self):
        with self.assertRaisesRegex(ValueError, "中点初始偏移"):
            calculate_balance({**BASE, "balance_offset_v": 400.})


if __name__ == "__main__":
    unittest.main()
