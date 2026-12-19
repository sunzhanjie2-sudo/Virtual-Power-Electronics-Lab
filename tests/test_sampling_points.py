"""Sampling point identities and versioned project behavior."""

from pathlib import Path
import tempfile
import unittest

from sampling import project
from sampling.model import calculate


class SamplingPoints(unittest.TestCase):
    def test_topologies_have_only_physically_available_points(self):
        counts = {"dc_single": 23, "ac_single": 19, "dc_three": 21, "ac_three": 17}
        for topology, count in counts.items():
            with self.subTest(topology=topology):
                points = project.sampling_points(topology)
                self.assertEqual(len(points), count)
                self.assertEqual(len({point.code for point in points.values()}), count)
                self.assertEqual("pv_voltage_2" in points, topology.startswith("dc_"))
                self.assertEqual("eps_voltage" in points, topology.endswith("_single"))
                self.assertEqual("upper_bus_voltage" in points, topology.endswith("_three"))
                self.assertEqual("lower_bus_voltage" in points, topology.endswith("_three"))
                if topology.endswith("_three"):
                    self.assertIn("Grid_A − Grid_B", points["grid_voltage"].nodes)
                    self.assertIn("INV_A − Grid_A", points["relay_diag_1"].nodes)
                    self.assertIn("DC+ − M", points["upper_bus_voltage"].nodes)
                    self.assertIn("M − DC−", points["lower_bus_voltage"].nodes)

    def test_old_project_adds_two_independent_half_link_channels(self):
        data = project.fresh("dc_three")
        data["channels"].pop("upper_bus_voltage")
        data["channels"].pop("lower_bus_voltage")
        data["channels"]["bus_voltage"]["values"]["cap_nf"] = 17
        upgraded = project.checked(data)
        channels = upgraded["channels"]
        channels["upper_bus_voltage"]["values"]["threshold_high"] = 440
        self.assertEqual(channels["lower_bus_voltage"]["values"]["threshold_high"], 450)
        self.assertEqual(channels["bus_voltage"]["values"]["cap_nf"], 17)
        project.select_topology(upgraded, "ac_single")
        project.select_topology(upgraded, "ac_three")
        self.assertEqual(upgraded["channels"]["upper_bus_voltage"]["values"]["threshold_high"], 440)

    def test_explicit_method_presets_are_calculable(self):
        for topology in project.SYSTEM_TOPS:
            for route, point in project.sampling_points(topology).items():
                for method in point.methods:
                    with self.subTest(topology=topology, route=route, method=method):
                        defaults = project.point_defaults(topology, route, method)
                        result = calculate(point.kind, method, defaults)
                        self.assertTrue(result["metrics"])

    def test_dedicated_diagnostics_do_not_admit_plain_adc_method(self):
        points = project.sampling_points("dc_single")
        self.assertEqual(points["insulation"].methods, ("insulation",))
        self.assertEqual(points["pe_detection"].methods, ("pe",))
        self.assertEqual(points["leakage_current"].methods, ("residual",))
        self.assertEqual(points["inverter_dc_voltage"].methods, ("dc_component",))
        self.assertEqual(points["inverter_dc_current"].methods, ("dc_component",))
        with self.assertRaisesRegex(ValueError, "不支持"):
            project.point_defaults("dc_single", "insulation", "divider")

    def test_inactive_pv_value_is_preserved_independently_by_string(self):
        data = project.fresh("dc_single")
        data["channels"]["pv_voltage_2"]["values"]["cap_nf"] = 14
        project.select_topology(data, "ac_three")
        self.assertNotIn("pv_voltage_2", project.sampling_points(data["topology"]))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pcs.json"
            project.write(path, data)
            stored = project.read(path)
        project.select_topology(stored, "dc_three")
        self.assertEqual(stored["channels"]["pv_voltage_2"]["values"]["cap_nf"], 14)
        self.assertEqual(stored["channels"]["pv_voltage_1"]["values"]["input_max"], 850)
        self.assertNotEqual(stored["channels"]["pv_voltage_1"], stored["channels"]["pv_voltage_2"])

    def test_coupled_v1_channels_migrate_to_their_original_point(self):
        old = project.fresh("dc_single")
        old["version"] = 1
        old["channels"] = project.default_channels("pcs")
        old["channels"]["voltage"]["values"]["cap_nf"] = 29
        old["channels"]["current"]["values"]["r_shunt_ohm"] = .0007
        old["channels"]["temperature"]["values"]["beta_k"] = 3900
        current = project.checked(old)
        self.assertEqual(current["version"], project.PROJECT_VERSION)
        self.assertNotIn("voltage", current["channels"])
        self.assertEqual(current["channels"]["bus_voltage"]["values"]["cap_nf"], 29)
        self.assertEqual(current["channels"]["inverter_current"]["values"]["r_shunt_ohm"], .0007)
        self.assertEqual(current["channels"]["inverter_switch_temp"]["values"]["beta_k"], 3900)
        self.assertEqual(len(current["channels"]), 23)


if __name__ == "__main__":
    unittest.main()
