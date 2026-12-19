"""Independent timing, circuit and persistence checks for the HERIC current chain."""
import math
import unittest

import numpy as np

from sampling import project
from sampling.current_chain import (POINT, ROUTE, _adc_capture, _front_end, _gate_time, _request, _tau_filter,
                                    _transition, normalize_settings, solve)
from sampling.power_model import default_power


class IndependentExamples(unittest.TestCase):
    def test_closed_form_feedback_step_and_sar_settling(self):
        values = project.point_defaults("dc_single", POINT)
        voltage = values["offset"]
        front = _front_end("differential", {**values, "op_gbw_mhz": 1e5, "filter_r_ohm": 0}, 60.)
        ideal_tau = values["r_low"] * values["feedback_cap_nf"] * 1e-9
        self.assertAlmostEqual(front.feedback_hz, 1 / (2 * math.pi * ideal_tau))
        path = front.path(ideal_tau / 100, 0.)
        for _ in range(100):
            output = path.advance(30.)
        gain = values["r_shunt_ohm"] * values["r_low"] / values["r_high"]
        self.assertAlmostEqual(output, voltage + 30 * gain * (1 - math.exp(-1)), places=5)
        tau = 600 * 12e-12
        held, code = _adc_capture(front, .6, 2.6, _tau_filter(tau, tau))
        self.assertAlmostEqual(held, 2.6 - 2 * math.exp(-1))
        self.assertEqual(code, round(held * 4096 / 3.3))

    def test_kirchhoff_equilibrium_in_lcl_transition(self):
        v = default_power("dc_single")
        current, grid = 20., 300.
        half_r = .5e-3 * v["ac_copper_mohm"]
        capacitor = grid + current * half_r
        bridge = capacitor + current * half_r
        for dt in (1e-7, 1e-5, .005):
            matrix = np.array(_transition(v, dt))
            np.testing.assert_allclose(matrix @ [current, capacitor, current, bridge, grid],
                                       [current, capacitor, current], rtol=1e-10, atol=1e-10)

    def test_confirmation_and_command_are_causal_and_respect_polarity(self):
        confirmations = [0, 300, 295, 210, 105, 99, 92, 90, 94]
        ready = [24e-6 * index for index in range(len(confirmations))]
        accepted, command = _request(ready, confirmations, (100, 290), 3, 5e-6, 0.)
        self.assertAlmostEqual(accepted, 7 * 24e-6)
        self.assertAlmostEqual(command, accepted + 5e-6)
        config = normalize_settings({"software_dispatch": "carrier", "driver_delay_us": .8})
        self.assertAlmostEqual(_gate_time(command, config, 0., 40e-6, software=True), 200.8e-6)


class CurrentChainIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = solve(project.fresh())

    def test_parallel_paths_and_latched_gate_at_default_operating_point(self):
        study = self.baseline["baseline"]
        timing = study["timing"]
        self.assertEqual(timing["winner"], "hardware")
        self.assertAlmostEqual(timing["gate_off_s"] - timing["comparator_s"], 1.55e-6)
        self.assertLess(timing["gate_off_s"], timing["software_gate_s"])
        self.assertEqual(timing["bounds"]["software"]["observed"], 64)
        self.assertGreater(timing["bounds"]["software"]["latest_us"], 150)
        self.assertFalse(timing["corner_normal_trip"])
        window = study["fault"]
        off = window["time_s"] >= timing["gate_off_s"]
        self.assertTrue(window["gate_enabled"][~off].all())
        self.assertTrue((window["bridge_state"][off] == 2).all())
        self.assertGreater(study["metrics"]["measured_w"], 5500)

    def test_feedback_capacitor_changes_noise_filtering_and_detection(self):
        present, proposed = [self.baseline[name]["metrics"] for name in ("baseline", "candidate")]
        self.assertAlmostEqual(present["feedback_pole_hz"] / proposed["feedback_pole_hz"], 2.2)
        self.assertLess(proposed["adc_ripple_mvpp"], .65 * present["adc_ripple_mvpp"])
        self.assertLess(proposed["phase_loop_deg"], present["phase_loop_deg"] - 10)
        self.assertGreater(proposed["software_latest_us"], present["software_latest_us"] + 40)
        self.assertAlmostEqual(proposed["hardware_latest_us"], present["hardware_latest_us"], delta=2)

    def test_shared_comparator_sees_filter_and_unreachable_fault_is_reported(self):
        shared = solve(project.fresh(), {"pickoff": "shared", "path": "software"})
        baseline, candidate = shared["baseline"], shared["candidate"]
        self.assertEqual(baseline["timing"]["winner"], "software")
        self.assertEqual(baseline["timing"]["gate_off_s"], baseline["timing"]["software_gate_s"])
        self.assertGreater(candidate["metrics"]["hardware_latest_us"], baseline["metrics"]["hardware_latest_us"] + 100)
        too_small = solve(project.fresh(), {"fault_target_a": 42, "candidate_cap_nf": 1.})["baseline"]
        self.assertIsNone(too_small["timing"]["gate_off_s"])
        self.assertIsNone(too_small["timing"]["selected_latest_us"])
        self.assertEqual(too_small["timing"]["bounds"]["software"]["observed"], 0)

    def test_ac_coupled_reverse_and_real_mcu_source_are_used(self):
        data = project.fresh("ac_single")
        data["power"]["ac_single"].update(power_w=1000., pv_power_w=3000.)
        data["mcu"]["devices"]["main"]["adc_bits"] = 10
        result = solve(data, {"candidate_cap_nf": 1.})
        self.assertEqual(result["power_w"], -2000.)
        self.assertEqual(result["channel"]["adc_bits"], 10)
        self.assertEqual(result["baseline"]["timing"]["polarity"], -1)
        self.assertLess(result["baseline"]["metrics"]["measured_w"], 0)
        self.assertEqual(result["baseline"]["timing"]["winner"], "hardware")

    def test_old_project_and_independent_chain_settings_survive_roundtrip(self):
        data = project.fresh()
        data.pop(ROUTE)
        self.assertEqual(project.checked(data)[ROUTE], {})
        data[ROUTE] = {"dc_single": {"trigger_pct": 18., "path": "hardware"},
                       "ac_single": {"trigger_pct": 37., "path": "software"}}
        restored = project.checked(data)
        self.assertEqual(restored[ROUTE]["dc_single"]["path"], "hardware")
        self.assertEqual(restored[ROUTE]["ac_single"]["trigger_pct"], 37.)

    def test_hall_path_uses_its_bandwidth_and_has_no_feedback_capacitor(self):
        data = project.fresh()
        values = project.point_defaults("dc_single", POINT, "hall")
        data["channels"][POINT] = {"method": "hall", "values": values}
        result = solve(data)
        self.assertIsNone(result["candidate"])
        self.assertIsNone(result["baseline"]["metrics"]["feedback_pole_hz"])
        self.assertAlmostEqual(result["adc_gain_v_a"], .02)
        self.assertEqual(result["baseline"]["timing"]["winner"], "hardware")
