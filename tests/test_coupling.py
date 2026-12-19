"""Reference calculations and project compatibility for the PCS coupling modes."""

from copy import deepcopy
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sampling import project
from sampling.power_model import POWER_FIELDS, calculate_power, default_power


CONFIGURATIONS = {
    "dc_single": ("直流耦合", "HERIC"),
    "dc_three": ("直流耦合", "T 型"),
    "ac_single": ("交流耦合", "HERIC"),
    "ac_three": ("交流耦合", "T 型"),
}


def metric(result, label):
    return next(item["value"] for item in result["metrics"] if item["label"] == label)


class CouplingExamples(unittest.TestCase):
    def test_four_topologies_expose_complete_default_results(self):
        self.assertEqual(set(project.SYSTEM_TOPS), set(CONFIGURATIONS))
        for key, titles in CONFIGURATIONS.items():
            with self.subTest(topology=key):
                settings = default_power(key)
                self.assertEqual(set(settings), {item["key"] for item in POWER_FIELDS[key]})
                self.assertIn(titles[0], project.TOPS[key][0])
                self.assertIn(titles[1], project.TOPS[key][0])
                result = calculate_power(key, settings)
                json.dumps(result, allow_nan=False)
                for section in ("components", "checks", "derivation", "frequency", "transfer"):
                    self.assertTrue(result[section], section)
                self.assertEqual(metric(result, "PCC 有功功率"), 6000)

    def test_three_phase_line_current_and_instantaneous_power(self):
        power, line_voltage, pf = 6000, 400, .8
        phase_voltage = line_voltage / math.sqrt(3)
        phase_angle = math.acos(pf)
        result = calculate_power("dc_three", {"power_w": power, "grid_v": line_voltage,
                                               "pf": pf, "pv_power_w": 0})
        current = power / (3 * phase_voltage * pf)
        self.assertAlmostEqual(metric(result, "PCC 电流有效值"), current)
        self.assertAlmostEqual(metric(result, "PCS 并网电流有效值"), current)

        # Balanced sinusoidal phase powers sum to a constant, even with phase shift.
        for sample in range(24):
            t = math.tau * sample / 24
            offsets = (0, math.tau / 3, 2 * math.tau / 3)
            instantaneous = sum(2 * phase_voltage * current * math.sin(t - offset)
                                * math.sin(t - offset - phase_angle) for offset in offsets)
            self.assertAlmostEqual(instantaneous, power)
        self.assertAlmostEqual(metric(result, "母线 2f 纹波"), 0)

    def test_single_phase_bus_ripple_uses_pcs_branch_power_in_ac_coupling(self):
        voltage, cap, grid_hz = 420, 2000e-6, 50
        result = calculate_power("ac_single", {"power_w": 6000, "pv_power_w": 2500,
                                               "bus_v": voltage, "bus_cap_uf": cap * 1e6,
                                               "grid_hz": grid_hz, "grid_v": 230, "pf": 1})
        self.assertAlmostEqual(metric(result, "PCS 并网有功功率"), 3500)
        amplitude = 3500 / (2 * math.tau * grid_hz)
        mean_energy = .5 * cap * voltage ** 2
        expected_ripple = (math.sqrt(2 * (mean_energy + amplitude) / cap)
                           - math.sqrt(2 * (mean_energy - amplitude) / cap))
        self.assertAlmostEqual(metric(result, "母线 2f 纹波"), expected_ripple)
        self.assertAlmostEqual(metric(result, "PCC 电流有效值"), 6000 / 230)
        self.assertAlmostEqual(metric(result, "PCS 并网电流有效值"), 3500 / 230)

    def test_grid_vectors_sum_with_unity_power_factor_ac_pv(self):
        result = calculate_power("ac_three", {"power_w": 6000, "pv_power_w": 2000,
                                              "grid_v": 400, "pf": .8})
        # External AC PV injects 2 kW and no vars. The 4 kW branch at .8 PF supplies 3 kvar.
        self.assertAlmostEqual(metric(result, "PCS 并网电流有效值"), 5000 / (math.sqrt(3) * 400))
        self.assertAlmostEqual(metric(result, "PCC 电流有效值"),
                               math.hypot(6000, 3000) / (math.sqrt(3) * 400))
        branch_loss = metric(result, "交流支路估算损耗")
        self.assertAlmostEqual(metric(result, "逆变级母线侧有功功率"), 4000 + branch_loss)
        self.assertAlmostEqual(metric(result, "电池母线侧有功功率"), 4000 + branch_loss)
        self.assertNotIn("PV Boost 母线输出功率", {item["label"] for item in result["metrics"]})

    def test_ac_coupling_standby_and_separate_branch_current_limits(self):
        for topology, grid_v, voltage_factor, midpoint_limit in (
                ("ac_single", 230, 230, 20),
                ("ac_three", 400, math.sqrt(3) * 400, 7)):
            with self.subTest(topology=topology):
                base = {"power_w": 6000, "grid_v": grid_v, "pf": 1}
                standby = calculate_power(topology, {**base, "pv_power_w": 6000})
                self.assertAlmostEqual(metric(standby, "PCC 电流有效值"), 6000 / voltage_factor)
                self.assertEqual(metric(standby, "PCS 并网电流有效值"), 0)
                self.assertEqual(metric(standby, "电池端平均电流"), 0)
                self.assertEqual(metric(standby, "电池运行方向"), "待机")
                self.assertEqual(metric(standby, "纳入模型的损耗合计"), 0)

                independent = calculate_power(topology, {**base, "pv_power_w": 0})
                self.assertAlmostEqual(metric(independent, "PCS 并网电流有效值"), 6000 / voltage_factor)

                result = calculate_power(topology, {**base, "pv_power_w": 2000,
                                                    "grid_pcc_limit_a": midpoint_limit,
                                                    "grid_limit_a": midpoint_limit})
                checks = {item["label"]: item["state"] for item in result["checks"]}
                self.assertEqual(checks["PCC 电流"], "fail")
                self.assertEqual(checks["PCS 并网支路电流"], "pass")

    def test_dc_bus_balance_pv_contribution_and_battery_efficiencies(self):
        common = {"power_w": 2000, "pv_eta": 95, "low_v": 200,
                  "dc_eta": 96, "dc_charge_eta": 90}
        for pv_input in (0, 1000, 4000):
            with self.subTest(PV_array_input=pv_input):
                result = calculate_power("dc_single", {**common, "pv_power_w": pv_input})
                pv_to_bus = .95 * pv_input
                losses = metric(result, "交流支路估算损耗")
                battery_to_bus = 2000 + losses - pv_to_bus
                self.assertAlmostEqual(metric(result, "PCS 并网有功功率"), 2000)
                self.assertAlmostEqual(metric(result, "PV Boost 母线输出功率"), pv_to_bus)
                self.assertAlmostEqual(metric(result, "电池母线侧有功功率"), battery_to_bus)
                self.assertEqual(battery_to_bus < 0, pv_input == 4000)
                battery_terminal = battery_to_bus / .96 if pv_input < 4000 else battery_to_bus * .90
                self.assertAlmostEqual(metric(result, "电池端有功功率"), battery_terminal)
                self.assertAlmostEqual(metric(result, "电池端平均电流"), battery_terminal / 200)

    def test_dc_pv_boost_uses_its_own_voltage_and_inductor(self):
        result = calculate_power("dc_three", {"bus_v": 750, "pv_low_v": 300, "low_v": 230,
                                              "pv_fs_khz": 50, "pv_l_uh": 450, "pv_power_w": 4000})
        rise_volts, fall_volts = 300, 750 - 300
        duty = fall_volts / (rise_volts + fall_volts)
        peak_to_peak = rise_volts * duty / (450e-6 * 50000)
        self.assertAlmostEqual(metric(result, "PV Boost 升压占空比"), 100 * duty)
        self.assertAlmostEqual(metric(result, "PV Boost 电感峰峰纹波"), peak_to_peak)

    def test_ac_pv_surplus_reverses_storage_branch_and_battery(self):
        result = calculate_power("ac_single", {"power_w": 1000, "pv_power_w": 3000,
                                               "dc_charge_eta": 92})
        losses = metric(result, "交流支路估算损耗")
        self.assertAlmostEqual(metric(result, "PCC 有功功率"), 1000)
        self.assertAlmostEqual(metric(result, "PCS 并网有功功率"), -2000)
        self.assertAlmostEqual(metric(result, "逆变级母线侧有功功率"), -2000 + losses)
        self.assertAlmostEqual(metric(result, "电池端有功功率"), .92 * (-2000 + losses))
        self.assertLess(metric(result, "电池端平均电流"), 0)

    def test_t_type_switch_stress_tracks_rail_and_neutral_point_shift(self):
        base = {"bus_v": 760, "overshoot_v": 65, "ttype_np_imbalance_v": 0}
        neutral = calculate_power("dc_three", base)
        displaced = calculate_power("dc_three", {**base, "ttype_np_imbalance_v": 25})
        self.assertAlmostEqual(metric(neutral, "T 型外管耐压应力"), 825)
        self.assertAlmostEqual(metric(displaced, "T 型外管耐压应力"), 825)
        self.assertAlmostEqual(metric(neutral, "T 型中点管耐压应力"), 445)
        self.assertAlmostEqual(metric(displaced, "T 型中点管耐压应力"), 470)

    def test_t_type_modulation_accounts_for_lcl_branch_current_and_smaller_half_rail(self):
        rms_phase = 400 / math.sqrt(3)
        grid_current = complex(6000, -4500) / (3 * rms_phase)
        omega = math.tau * 50
        l1, l2, cf, rd = 900e-6, 450e-6, 6.8e-6, 3.3
        v_tap = rms_phase + 1j * omega * l2 * grid_current
        branch_impedance = rd + 1 / (1j * omega * cf)
        v_bridge = v_tap + 1j * omega * l1 * (grid_current + v_tap / branch_impedance)
        vdc, half_rail_shift = 760, 22
        result = calculate_power("dc_three", {"power_w": 6000, "pv_power_w": 0,
                                              "bus_v": vdc, "grid_v": 400, "grid_hz": 50, "pf": .8,
                                              "ac_l1_uh": l1 * 1e6, "ac_l2_uh": l2 * 1e6,
                                              "ac_cf_uf": cf * 1e6, "ac_rd_ohm": rd, "ac_copper_mohm": 0,
                                              "ttype_np_imbalance_v": half_rail_shift})
        self.assertAlmostEqual(metric(result, "调制度"),
                               math.sqrt(2) * abs(v_bridge) / (vdc / 2 - half_rail_shift))


class CouplingProjects(unittest.TestCase):
    def test_legacy_v1_file_keeps_topology_and_customized_values(self):
        document = project.fresh("pcs")
        document["version"] = 1
        document["title"] = "原有 H4 工程"
        document["power"] = {key: values for key, values in document["power"].items()
                             if key not in CONFIGURATIONS}
        document["power"]["pcs"]["power_w"] = 4875
        document["channels"]["voltage"]["values"]["cap_nf"] = 22
        with TemporaryDirectory() as folder:
            path = Path(folder) / "legacy.json"
            path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
            restored = project.read(path)
            self.assertEqual(restored["topology"], "pcs")
            self.assertEqual(restored["title"], document["title"])
            self.assertEqual(restored["channels"], document["channels"])
            for key, values in document["power"].items():
                self.assertEqual(restored["power"][key], values)
            for key in CONFIGURATIONS:
                self.assertEqual(restored["power"][key], default_power(key))
            project.write(path, restored)
            self.assertEqual(project.read(path), restored)

    def test_new_project_switches_defaults_and_preserves_custom_channel(self):
        data = project.fresh()
        self.assertEqual(data["topology"], "dc_single")
        data["channels"]["inverter_current"]["values"]["input_max"] = 53
        custom = deepcopy(data["channels"]["inverter_current"])
        project.select_topology(data, "ac_three")
        self.assertEqual(data["channels"]["inverter_current"], custom)
        self.assertGreaterEqual(data["channels"]["bus_voltage"]["values"]["input_max"],
                                data["power"]["ac_three"]["bus_v"])
        self.assertEqual(project.default_channels("ac_three")["inverter_current"]["values"]["current_rms_a"], 10)

    def test_four_new_formats_round_trip_to_disk(self):
        with TemporaryDirectory() as folder:
            for key in CONFIGURATIONS:
                with self.subTest(topology=key):
                    data = project.fresh(key)
                    data["power"][key]["pv_power_w"] = 2350
                    path = Path(folder) / f"{key}.json"
                    project.write(path, data)
                    self.assertEqual(project.read(path), data)


if __name__ == "__main__":
    unittest.main()
