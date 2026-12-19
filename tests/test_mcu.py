"""Independent validation of physical-pin identity and topology-aware MCU bindings."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from sampling import mcu, project
from sampling.points import pcs_points


class MCUConfigExamples(TestCase):
    def test_default_pin_map_covers_every_implemented_system_topology(self):
        for topology in ("dc_single", "ac_single", "dc_three", "ac_three"):
            with self.subTest(topology=topology):
                config = mcu.normalize_config(mcu.default_config())
                points = pcs_points(topology)
                result = mcu.inspect_bindings(config, points)
                self.assertEqual(result.keys(), points.keys())
                self.assertEqual({row["status"] for row in result.values()}, {"ok"})
                self.assertEqual({row["role"] for row in result.values()}, {"main", "aux"})
                self.assertEqual(result["insulation"]["signal"], "ADC")
                self.assertEqual(result["leakage_current"]["signal"], "ADC")
                self.assertEqual(result["pe_detection"]["signal"], "ADC")
                self.assertEqual(result["grid_voltage"]["role"], "main")

    def test_pin_identifiers_and_vendor_function_aliases(self):
        device = mcu.normalize_device({
            "name": "BGA 定义",
            "package": "BGA123",
            "pins": [
                {"id": " A17 ", "label": " 输入 A ", "functions": "ADC12_INP3,GPIOD_6,ADC12_INP3"},
                {"id": "B-10", "label": "输入 B", "functions": ["ADCINA0", "TIM4_CH3", "自定义 SPI 复用"]},
                {"id": "3", "functions": ["ADC_VREF", "GPIO_IN"]},
            ],
        })
        self.assertEqual(device["pins"][0]["id"], "A17")
        self.assertEqual(device["pins"][0]["functions"], ["ADC12_INP3", "GPIOD_6"])
        self.assertEqual(device["pins"][1]["functions"][-1], "自定义 SPI 复用")
        self.assertTrue(mcu.pin_supports(device["pins"][0], "ADC"))
        self.assertTrue(mcu.pin_supports(device["pins"][1], "ADC"))
        self.assertFalse(mcu.pin_supports(device["pins"][2], "ADC"))
        self.assertTrue(mcu.pin_supports(device["pins"][2], "GPIO_IN"))

    def test_draft_retains_missing_non_adc_and_duplicate_assignments(self):
        config = mcu.default_config()
        config["devices"]["main"]["pins"] = [
            {"id": "B3", "label": "AIN7", "functions": ["AIN7"]},
            {"id": "A1", "label": "PF4", "functions": ["GPIO"]},
        ]
        config["bindings"].update({
            "grid_voltage": {"role": "main", "pin": "B3"},
            "bus_voltage": {"role": "main", "pin": "B3"},
            "battery_voltage": {"role": "main", "pin": "A1"},
            "bdc_current": {"role": "main", "pin": "NC41"},
            "inverter_current": None,
        })
        checked = mcu.normalize_config(config)
        findings = mcu.inspect_bindings(checked, pcs_points("dc_single"))
        self.assertEqual(findings["grid_voltage"]["status"], "conflict")
        self.assertEqual(findings["bus_voltage"]["status"], "conflict")
        self.assertEqual(findings["battery_voltage"]["status"], "incompatible")
        self.assertEqual(findings["bdc_current"]["status"], "missing_pin")
        self.assertEqual(findings["inverter_current"]["status"], "unassigned")
        self.assertIsNone(checked["bindings"]["inverter_current"])
        self.assertEqual(checked["bindings"]["bdc_current"]["pin"], "NC41")

    def test_inactive_route_does_not_reserve_a_pin_or_modify_project(self):
        draft = mcu.default_config()
        draft["bindings"]["upper_bus_voltage"] = deepcopy(draft["bindings"]["bus_voltage"])
        original = deepcopy(draft)
        single = mcu.inspect_bindings(draft, pcs_points("dc_single"))
        three = mcu.inspect_bindings(draft, pcs_points("dc_three"))
        self.assertNotIn("upper_bus_voltage", single)
        self.assertEqual(single["bus_voltage"]["status"], "ok")
        self.assertEqual(three["bus_voltage"]["status"], "conflict")
        self.assertEqual(three["upper_bus_voltage"]["status"], "conflict")
        self.assertEqual(draft, original)

    def test_same_package_pin_number_can_be_used_on_different_devices(self):
        config = mcu.default_config()
        config["bindings"] = {"grid_voltage": {"role": "main", "pin": "P01"},
                              "leakage_current": {"role": "aux", "pin": "P01"}}
        findings = mcu.inspect_bindings(config, pcs_points("dc_three"))
        self.assertEqual(findings["grid_voltage"]["status"], "ok")
        self.assertEqual(findings["leakage_current"]["status"], "ok")

    def test_duplicate_physical_pin_in_one_device_is_rejected(self):
        raw = mcu.default_config()["devices"]["main"]
        raw["pins"].append({"id": " P01 ", "label": "Other mux name", "functions": ["ADC"]})
        with self.assertRaisesRegex(ValueError, "P01 重复"):
            mcu.normalize_device(raw)

    def test_missing_adc_metadata_flags_existing_analog_pin_assignment(self):
        config = mcu.default_config()
        for key in ("adc_bits", "adc_ref_v"):
            with self.subTest(key=key):
                draft = deepcopy(config)
                draft["devices"]["main"][key] = 0
                checked = mcu.normalize_config(draft)
                findings = mcu.inspect_bindings(checked, pcs_points("dc_single"))
                self.assertEqual(findings["bus_voltage"]["status"], "incompatible")
                self.assertEqual(findings["leakage_current"]["status"], "ok")
                self.assertIn("参考电压", findings["bus_voltage"]["detail"])

    def test_project_load_populates_mcu_for_older_projects(self):
        old = project.fresh("dc_three")
        del old["mcu"]
        old["channels"]["upper_bus_voltage"]["values"]["cap_nf"] = 17
        migrated = project.checked(old)
        self.assertEqual(migrated["mcu"], mcu.default_config())
        self.assertEqual(migrated["channels"]["upper_bus_voltage"]["values"]["cap_nf"], 17)
        self.assertEqual(mcu.inspect_bindings(migrated["mcu"], pcs_points("dc_three"))["upper_bus_voltage"]["status"],
                         "ok")

    def test_project_round_trip_keeps_custom_chip_and_dormant_route_drafts(self):
        saved = project.fresh("dc_three")
        config = saved["mcu"]
        config["devices"]["main"] = mcu.normalize_device({
            "name": "样品 MCU", "package": "BGA-64", "adc_bits": 14, "adc_ref_v": 2.5,
            "pins": [{"id": "E7", "label": "ADC0_IN3", "functions": ["ADC0_IN3"]}],
        })
        config["bindings"]["upper_bus_voltage"] = {"role": "main", "pin": "E7"}
        config["bindings"]["lower_bus_voltage"] = None
        project.select_topology(saved, "ac_single")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "mcu.json"
            project.write(path, saved)
            loaded = project.read(path)
        self.assertEqual(loaded["mcu"], config)
        self.assertEqual(mcu.inspect_bindings(loaded["mcu"], pcs_points("ac_single"))["bus_voltage"]["status"],
                         "missing_pin")
        project.select_topology(loaded, "ac_three")
        restored = mcu.inspect_bindings(loaded["mcu"], pcs_points("ac_three"))
        self.assertEqual(restored["upper_bus_voltage"]["status"], "ok")
        self.assertEqual(restored["lower_bus_voltage"]["status"], "unassigned")
