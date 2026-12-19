"""Numerical checks for the detailed switching-study loss breakdown."""

import math
import unittest

from sampling.power_losses import calculate_losses
from sampling.power_model import calculate_power, finite_values


def _study(topology, settings, bus=None):
    values = finite_values(topology, settings)
    return calculate_losses(topology, values, calculate_power(topology, values), bus)


def _row(study, reference):
    return next(row for row in study["rows"] if row["ref"] == reference)


class StageLossExamples(unittest.TestCase):
    def test_boost_switch_diode_and_inductor_agree_with_independent_ccm_calculation(self):
        study = _study("dc_single", {
            "bus_v": 600, "pv_low_v": 300, "pv_power_w": 3000, "pv1_share_pct": 100,
            "pv_fs_khz": 50, "pv_l_uh": 600, "pv_mos_r_mohm": 40, "pv_rectifier_v": 1.2,
            "pv_e_uj": 70, "pv_e_ref_v": 500, "pv_e_ref_a": 20, "pv_dcr_mohm": 20, "pv_core_w": 2,
        })
        current = 3000/300
        duty = 1 - 300/600
        ripple = 300*duty/(600e-6*50e3)
        mean_square = current**2 + ripple**2/12
        self.assertAlmostEqual(_row(study, "QPV1")["conduction_w"], .040*duty*mean_square)
        self.assertAlmostEqual(_row(study, "QPV1")["switching_w"], 70e-6*50e3*(600/500)*(10/20))
        self.assertAlmostEqual(_row(study, "DPV1")["conduction_w"], 1.2*(1-duty)*current)
        self.assertAlmostEqual(_row(study, "LPV1")["total_w"], .020*mean_square+2)
        self.assertEqual(_row(study, "LPV2")["total_w"], 0)
        self.assertEqual(_row(study, "QPV2")["total_w"], 0)

    def test_boost_in_dcm_has_idle_interval_and_correct_ramp_energy(self):
        study = _study("dc_single", {
            "bus_v": 600, "pv_low_v": 300, "pv_power_w": 150, "pv1_share_pct": 100,
            "pv_fs_khz": 50, "pv_l_uh": 600, "pv_mos_r_mohm": 40, "pv_rectifier_v": 1.2,
        })
        # With Vdc=2Vin the ramps have equal duration. The triangle mean is Ipk*D_on.
        duty = math.sqrt(.5/10)
        peak = 10*duty
        self.assertLess(2*duty, 1)
        self.assertAlmostEqual(_row(study, "QPV1")["conduction_w"], .040*duty*peak**2/3)
        self.assertAlmostEqual(_row(study, "DPV1")["conduction_w"], 1.2*peak*duty/2)
        self.assertIn("DCM", _row(study, "QPV1")["note"])

    def test_bdc_changes_switching_allocation_on_charging_and_preserves_phase_copper(self):
        discharge = _study("ac_single", {"power_w": 4000, "pv_power_w": 0, "phases": 2})
        charge = _study("ac_single", {"power_w": -4000, "pv_power_w": 0, "phases": 2})
        self.assertGreater(_row(discharge, "Q2")["switching_w"], 0)
        self.assertEqual(_row(discharge, "Q1")["switching_w"], 0)
        self.assertGreater(_row(charge, "Q1")["switching_w"], 0)
        self.assertEqual(_row(charge, "Q2")["switching_w"], 0)
        self.assertAlmostEqual(_row(charge, "Ldc1")["copper_w"], _row(charge, "Ldc2")["copper_w"])
        repeat = next(row for row in charge["frequency_rows"] if row["ref"] == "BDC 母线合成")
        self.assertEqual(repeat["effective_khz"], 80)

    def test_t_type_per_device_thermal_and_cap_esr_keep_the_port_budget_separate(self):
        both = _study("dc_three", {"amb_c": 43, "rtheta": 1.2}, {
            "allocated_loss_w": 1.8,
            "caps": [
                {"ref": "Cdc+", "rms_a": 8, "esr_mohm": 20, "loss_w": 1.28},
                {"ref": "Cdc−", "rms_a": 6, "esr_mohm": 20, "loss_w": .72},
            ],
        })
        outer = _row(both, "QA1/QB1/QC1")
        middle = _row(both, "QA3/QB3/QC3")
        self.assertAlmostEqual(outer["device_w"], outer["total_w"]/3)
        self.assertAlmostEqual(outer["temperature_c"], 43+1.2*outer["device_w"])
        self.assertGreater(middle["conduction_w"], 0)
        self.assertAlmostEqual(both["totals"]["esr_w"], 2)
        cap = next(row for row in both["budget_rows"] if row["stage"] == "bus")
        self.assertAlmostEqual(cap["difference_w"], -.2)
        self.assertAlmostEqual(both["totals"]["total_w"], sum(row["total_w"] for row in both["rows"]))

    def test_ac_coupled_pv_only_case_prevents_fictitious_pcs_pwm_and_magnetic_losses(self):
        study = _study("ac_single", {"power_w": 6000, "pv_power_w": 6000})
        self.assertFalse(any(row["stage"] == "pv" for row in study["rows"]))
        self.assertEqual(study["totals"]["total_w"], 0)
        self.assertTrue(all(row["effective_khz"] == 0 for row in study["frequency_rows"]))

    def test_h4_differential_frequency_differs_from_heric_diagonal_switch_rate(self):
        h4 = _study("single", {"ac_fs_khz": 30})
        heric = _study("dc_single", {"ac_fs_khz": 30})
        differential = next(row for row in h4["frequency_rows"] if row["ref"] == "H4 桥差模输出")
        self.assertEqual(differential["carrier_khz"], 30)
        self.assertEqual(differential["effective_khz"], 60)
        diagonal = next(row for row in heric["frequency_rows"] if row["ref"] == "QH1/QH4")
        self.assertEqual(diagonal["carrier_khz"], 30)
        self.assertAlmostEqual(diagonal["effective_khz"], 15)


if __name__ == "__main__":
    unittest.main()
