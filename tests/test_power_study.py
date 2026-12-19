"""Cross-model checks for DC-link ESR feedback and power accounting."""

import unittest

from sampling.power_study import calculate_switching_study


def metric(study, label):
    return next(row["value"] for row in study["operating_point"]["metrics"] if row["label"] == label)


class SwitchingStudyTests(unittest.TestCase):
    def test_dissipated_capacitor_power_increases_required_battery_power(self):
        ideal = calculate_switching_study("dc_single", {"bus_esr_mohm": 0})
        real = calculate_switching_study("dc_single", {"bus_esr_mohm": 24})
        capacitor = real["waveforms"]["caps"][0]
        self.assertGreater(capacitor["rms_a"], 0)
        self.assertAlmostEqual(capacitor["loss_w"], .024 * capacitor["rms_a"] ** 2)
        difference = metric(real, "电池母线侧有功功率") - metric(ideal, "电池母线侧有功功率")
        self.assertAlmostEqual(difference, capacitor["loss_w"], delta=.003)
        self.assertAlmostEqual(metric(real, "端口能量守恒余量"), 0., places=8)
        self.assertEqual(next(row["value"] for row in real["coupling"]
                              if row["label"] == "功率迭代收敛"), "满足")

    def test_three_phase_dissipation_uses_both_capacitor_currents(self):
        result = calculate_switching_study("dc_three", {"bus_esr_mohm": 16})
        caps = result["waveforms"]["caps"]
        self.assertEqual(len(caps), 2)
        self.assertAlmostEqual(sum(bank["esr_mohm"] for bank in caps), 16.)
        expected = sum(bank["rms_a"] ** 2 * .008 for bank in caps)
        self.assertAlmostEqual(sum(bank["loss_w"] for bank in caps), expected)
        self.assertAlmostEqual(metric(result, "母线电容损耗回代"), expected, delta=.003)

    def test_active_balancer_closes_mean_midpoint_kcl_and_full_link_energy(self):
        values = {"balance_enabled": 1, "balance_kp_a_v": 0, "balance_offset_v": -15}
        for topology in ("dc_three", "ac_three"):
            with self.subTest(topology=topology):
                study = calculate_switching_study(topology, values)
                baseline = calculate_switching_study(topology, {})
                waves = study["waveforms"]
                measured = waves["summary"]
                state = waves["balance"]["state"]
                self.assertAlmostEqual(measured["neutral_bias_a"], baseline["waveforms"]["summary"]["neutral_bias_a"])
                self.assertGreater(abs(measured["neutral_bias_a"]), .001)
                self.assertLess(abs(measured["midpoint_residual_a"]), .01)
                self.assertAlmostEqual(state["current_avg_a"], measured["neutral_bias_a"] - state["residual_a"])
                self.assertAlmostEqual(measured["mean_current_residual_a"], 0., places=9)
                self.assertAlmostEqual(metric(study, "端口能量守恒余量"), 0., places=8)
                rows = [r for r in study["losses"]["rows"] if r["stage"] == "balance"]
                self.assertEqual({r["ref"] for r in rows}, {"QBAL_H", "QBAL_L", "Lbal"})
                self.assertAlmostEqual(sum(r["total_w"] for r in rows), state["loss_w"])
                self.assertAlmostEqual(metric(study, "平衡桥损耗回代"), state["loss_w"], delta=.003)
                self.assertEqual(len(waves["caps"]), 2)
                self.assertAlmostEqual(metric(study, "电池母线侧有功功率") -
                                       metric(baseline, "电池母线侧有功功率"),
                                       state["loss_w"] + measured["capacitor_loss_w"] -
                                       baseline["waveforms"]["summary"]["capacitor_loss_w"], delta=.003)

    def test_external_pv_covering_the_pcc_leaves_the_storage_link_idle(self):
        result = calculate_switching_study("ac_single", {"power_w": 6000, "pv_power_w": 6000})
        self.assertAlmostEqual(metric(result, "PCS 并网有功功率"), 0.)
        self.assertAlmostEqual(metric(result, "电池端平均电流"), 0.)
        for bank in result["waveforms"]["caps"]:
            self.assertAlmostEqual(bank["rms_a"], 0.)
            self.assertAlmostEqual(bank["loss_w"], 0.)
