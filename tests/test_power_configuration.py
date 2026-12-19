"""End-to-end checks of power topology, device and interleaving selections."""

import unittest

from sampling import project
from sampling.power_options import phase_angles
from sampling.power_study import calculate_switching_study


class PowerConfigurationTests(unittest.TestCase):
    def test_interleave_changes_real_dc_link_current(self):
        cases = ({"bdc_interleave": 0}, {"bdc_interleave": 1},
                 {"bdc_interleave": 2, "bdc_phase_step_deg": 100})
        expected = ([0., 120., 240.], [0., 0., 0.], [0., 100., 200.])
        wave_currents = []
        for choice, angles in zip(cases, expected):
            self.assertEqual(phase_angles(choice, 3), angles)
            study = calculate_switching_study("ac_single", {**choice, "phases": 3})
            wave_currents.append(study["waveforms"]["summary"]["cap_rms_a"])
        self.assertEqual(len(set(round(value, 4) for value in wave_currents)), 3)

    def test_igbt_boost_switch_uses_first_current_moment(self):
        settings = {"pv_power_w": 2400, "pv1_share_pct": 50, "pv_low_v": 300,
                    "switch_device": 1, "igbt_vce_v": 1.3, "igbt_r_mohm": 0.}
        study = calculate_switching_study("dc_single", settings)
        qpv = next(row for row in study["losses"]["rows"] if row["ref"] == "QPV1")
        self.assertAlmostEqual(qpv["conduction_w"], 1.3 * (1200/300) * (1 - 300/420))
        self.assertEqual(next(row["value"] for row in study["operating_point"]["metrics"]
                              if row["label"] == "功率开关器件类型"), "IGBT")

    def test_isolated_bridges_supply_bus_and_contribute_loss(self):
        for family, topology in ((1, "dab"), (2, "cllc")):
            with self.subTest(topology=topology):
                study = calculate_switching_study("dc_single", {"battery_topology": family, "phases": 1})
                point = study["operating_point"]["isolated_battery"]
                self.assertEqual(point["kind"], topology)
                self.assertTrue(point["feasible"])
                self.assertAlmostEqual(study["waveforms"]["summary"]["mean_current_residual_a"], 0., places=8)
                wave = study["waveforms"]["windows"]["switching"]["series"]
                self.assertIn("bdc1_tank_current_a", wave)
                rows = {row["ref"]: row for row in study["losses"]["rows"]}
                self.assertGreater(rows["QBH1–QBH4"]["conduction_w"], 0.)
                self.assertGreater(rows["QBL1–QBL4"]["conduction_w"], 0.)
                self.assertEqual("CrH" in rows, topology == "cllc")

    def test_project_keeps_each_configuration(self):
        data = project.fresh()
        data["power"]["dc_single"].update(battery_topology=1, switch_device=1, bdc_interleave=2,
                                         bdc_phase_step_deg=80.)
        project.select_topology(data, "ac_three")
        data["power"]["ac_three"]["battery_topology"] = 2
        reopened = project.checked(data)
        self.assertEqual(reopened["power"]["dc_single"]["battery_topology"], 1)
        self.assertEqual(reopened["power"]["dc_single"]["switch_device"], 1)
        self.assertEqual(reopened["power"]["dc_single"]["bdc_phase_step_deg"], 80.)
        self.assertEqual(reopened["power"]["ac_three"]["battery_topology"], 2)

    def test_direction_specific_control_roundtrip_and_migration(self):
        data = project.fresh()
        for values in data["power"].values():
            for key in ("grid_inverter_control", "grid_rectifier_control", "grid_control_bw_hz"):
                values.pop(key, None)
        legacy = project.checked(data)
        self.assertEqual(legacy["power"]["dc_three"]["grid_rectifier_control"], 0)
        self.assertNotIn("grid_inverter_control", legacy["power"]["battery"])
        legacy["power"]["ac_three"].update(grid_inverter_control=1, grid_rectifier_control=2, grid_control_bw_hz=550)
        settings = project.checked(legacy)["power"]["ac_three"]
        self.assertEqual((settings["grid_inverter_control"], settings["grid_rectifier_control"],
                          settings["grid_control_bw_hz"]), (1, 2, 550))
        for bad in (.5, 3, True):
            legacy["power"]["ac_three"]["grid_rectifier_control"] = bad
            with self.assertRaises(ValueError):
                project.checked(legacy)

    def test_legacy_ac_bridges_support_standby_and_rectification(self):
        for topology in ("pcs", "single", "heric"):
            with self.subTest(topology=topology):
                for power in (0, -6000):
                    study = calculate_switching_study(topology, {"power_w": power, "grid_rectifier_control": 2})
                    metrics = {x["label"]: x["value"] for x in study["operating_point"]["metrics"]}
                    self.assertEqual(metrics["PCS 交流端运行方向"], "整流" if power else "待机")
                    self.assertTrue(all(row["total_w"] >= 0 for row in study["losses"]["rows"]))
                    if not power:
                        self.assertIsNone(study["waveforms"]["control"])
                        self.assertEqual(metrics["纳入模型的损耗合计"], 0.)
                    else:
                        self.assertLess(study["waveforms"]["control"]["power_measured_w"], -5990)
                        self.assertGreater(metrics["功率级效率筛查"], 0)
                        self.assertLess(metrics["功率级效率筛查"], 100)
                        if topology == "pcs":
                            dc = power + metrics["交流支路估算损耗"]
                            self.assertAlmostEqual(metrics["电池端平均电流"], dc * .96 / 200)
