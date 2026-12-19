"""Independent checks for the sampled AC current controllers."""
import math
import unittest

import numpy as np

from sampling.grid_control import simulate_grid_current
from sampling.power_model import default_power


class GridCurrentControl(unittest.TestCase):
    def test_deadbeat_voltage_from_one_interval_volt_seconds(self):
        values = dict(default_power("heric"), ac_copper_mohm=0., ac_fs_khz=20.)
        ts = 1 / 20000
        angle = 2 * math.pi * 50 * ts
        grid_peak = math.sqrt(2) * 230
        current_peak = -math.sqrt(2) * 6000 / 230
        inductance = (600 + 250) * 1e-6
        # ∫vbridge dt = L (i1-i0) + ∫Vpk cos(wt) dt for R=0.
        v_hold = (inductance * current_peak * (math.cos(angle) - 1) / ts
                  + grid_peak * math.sin(angle) / angle)
        output = simulate_grid_current("heric", values, -6000, 2, [0., ts / 2, ts])
        for v in output["voltage_cmd_v"][0, :2]:
            self.assertAlmostEqual(v, v_hold, places=9)
        i_mid = (current_peak + ts / (2 * inductance)
                 * (v_hold - grid_peak * math.sin(angle / 2) / (angle / 2)))
        self.assertAlmostEqual(output["current_a"][0, 1], i_mid, places=9)
        self.assertAlmostEqual(output["current_a"][0, 2], current_peak * math.cos(angle), places=9)

    def test_rectifier_and_inverter_preserve_active_and_reactive_signs(self):
        for topology in ("dc_single", "ac_three"):
            values = dict(default_power(topology), pf=.8)
            n = 3 if topology == "ac_three" else 1
            grid_peak = math.sqrt(2 / n) * values["grid_v"]
            time = np.arange(2000) / 100000
            theta = 2 * math.pi * 50 * time - np.arange(n)[:, None] * 2 * math.pi / n
            for algorithm in (1, 2):
                for power in (-6000., 6000.):
                    with self.subTest(topology=topology, algorithm=algorithm, power=power):
                        result = simulate_grid_current(topology, values, power, algorithm, time)
                        current = result["current_a"]
                        p = np.mean(np.sum(grid_peak * np.cos(theta) * current, axis=0))
                        q = np.mean(np.sum(grid_peak * np.sin(theta) * current, axis=0))
                        self.assertAlmostEqual(p, power, delta=30)
                        self.assertAlmostEqual(q, 4500, delta=30)
                        self.assertFalse(result["clipped"])

    def test_pr_frequency_response_and_tunable_bandwidth(self):
        # Independently use the continuous resonator evaluated at the Tustin
        # warped frequency to predict the discrete controller's complex gain.
        values = default_power("heric")
        frequency = values["ac_fs_khz"] * 1000
        theta = 2 * math.pi * values["grid_hz"] / frequency
        time = np.arange(round(frequency / values["grid_hz"])) / frequency
        responses = []
        for bandwidth in (100, 900):
            result = simulate_grid_current("heric", dict(values, grid_control_bw_hz=bandwidth), 6000, 1, time)
            self.assertEqual(result["bandwidth_hz"], bandwidth)
            f0 = 2 * math.pi * values["grid_hz"]
            s = 2j * frequency * math.tan(theta / 2)
            kp = 2 * math.pi * bandwidth * .000850
            expected = kp + 2 * 12 * kp * (.1 * f0) * s / (s*s + 2 * .1 * f0 * s + f0*f0)
            rotor = np.exp(-1j * f0 * time)
            error = (result["reference_a"] - result["current_a"])[0]
            correction = result["voltage_cmd_v"][0] - math.sqrt(2) * 230 * np.cos(f0 * time)
            gain = np.sum(correction * rotor) / np.sum(error * rotor)
            self.assertAlmostEqual(abs(gain - expected), 0., delta=1e-7)
            responses.append(result["tracking_rms_a"])
        self.assertGreater(responses[0], 5 * responses[1])

    def test_three_phase_saturation_uses_actual_split_rails_and_floating_neutral(self):
        values = dict(default_power("dc_three"), bus_v=500, ttype_np_imbalance_v=25)
        time = np.arange(1500) / 75000
        for algorithm in (1, 2):
            result = simulate_grid_current("dc_three", values, 6000, algorithm, time)
            self.assertTrue(result["clipped"])
            self.assertEqual(np.min(result["voltage_cmd_v"]), -225)
            self.assertEqual(np.max(result["voltage_cmd_v"]), 275)
            np.testing.assert_allclose(result["current_a"].sum(axis=0), 0., atol=1e-11)
            self.assertGreater(result["tracking_rms_a"], 1.)

    def test_advanced_carrier_phase_shifts_sample_and_hold_boundaries(self):
        values = dict(default_power("heric"), ac_phase_deg=90.)
        ts = 1 / (values["ac_fs_khz"] * 1000)
        time = np.array([0., .74, .76, 1.74, 1.76]) * ts
        result = simulate_grid_current("heric", values, 6000, 1, time)
        voltage = result["voltage_cmd_v"][0]
        self.assertEqual(voltage[0], voltage[1])
        self.assertNotEqual(voltage[1], voltage[2])
        self.assertEqual(voltage[2], voltage[3])
        self.assertNotEqual(voltage[3], voltage[4])

    def test_step_is_causal_and_deadbeat_reaches_target_at_next_sample_if_feasible(self):
        values = dict(default_power("dc_three"), bus_v=1500, ttype_np_imbalance_v=0)
        fs = 40000
        time = np.arange(800) / fs
        index = 400
        for power in (-6000, 6000):
            half = simulate_grid_current("dc_three", values, power / 2, 2, time)
            demo = simulate_grid_current("dc_three", values, power, 2, time, step_demo=True)
            self.assertFalse(demo["clipped"])
            self.assertEqual(demo["step_time_s"], time[index])
            np.testing.assert_allclose(demo["current_a"][:, :index+1], half["current_a"][:, :index+1])
            np.testing.assert_allclose(demo["voltage_cmd_v"][:, :index], half["voltage_cmd_v"][:, :index])
            np.testing.assert_allclose(demo["reference_a"][:, index], 2 * half["reference_a"][:, index])
            np.testing.assert_allclose(demo["current_a"][:, index+1], demo["reference_a"][:, index+1])
            tail = simulate_grid_current("dc_three", values, power, 2, time[index+1:], step_demo=True)
            np.testing.assert_allclose(tail["current_a"], demo["current_a"][:, index+1:], atol=1e-10)

    def test_dq_pi_step_matches_local_proportional_action_and_integral_recovery(self):
        values = dict(default_power("dc_three"), bus_v=1500, grid_control_bw_hz=500)
        time = np.arange(800) / 40000
        index = 400
        half = simulate_grid_current("dc_three", values, 3000, 1, time)
        demo = simulate_grid_current("dc_three", values, 6000, 1, time, step_demo=True)
        # At the step the sensed current, integral and decoupling/feedforward
        # still equal their prior values; only Kp times Δi* is added to u.
        difference = demo["voltage_cmd_v"][:, index] - half["voltage_cmd_v"][:, index]
        delta_ref = demo["reference_a"][:, index] - half["reference_a"][:, index]
        np.testing.assert_allclose(difference, 2 * math.pi * 500 * .00085 * delta_ref)
        residual = np.abs(demo["current_a"] - demo["reference_a"])
        self.assertTrue(np.all(residual[:, index+1] > .5))
        self.assertLess(np.max(residual[:, -20:]), .02)

    def test_bandwidth_sample_rate_and_scope_guardrails(self):
        values = default_power("dc_three")
        for inputs in ({"grid_control_bw_hz": 9000}, {"ac_fs_khz": .7}):
            with self.assertRaises(ValueError):
                simulate_grid_current("dc_three", {**values, **inputs}, 6000, 1, [0., .01])
        with self.assertRaises(ValueError):
            simulate_grid_current("dc_three", values, 6000, 2, [0, 1000])
        for algorithm in (1, 2):
            stopped = simulate_grid_current("dc_three", values, 0, algorithm, [0., .002])
            self.assertEqual(stopped["tracking_rms_a"], 0.)
            self.assertTrue(np.all(stopped["voltage_cmd_v"] == 0))
