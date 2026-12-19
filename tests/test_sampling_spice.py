"""Joint-export regressions for real power ports, acquisition hardware and project settings."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sampling import project
from sampling.ltspice_sampling import power_ports, prepare, usual_routes
from sampling.power_spice import schematic, write_project
from test_power_spice import wired_pins


class JointSpiceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name) / "PCS.asc"

    def export(self, data, routes, *, external=False):
        write_project(data, self.out, routes=routes, external=external)
        asc = self.out.read_text("ascii")
        if not external:
            return asc, asc
        name = asc.split('!.include "', 1)[1].split('"', 1)[0]
        return asc, self.out.with_name(name).read_text("ascii")

    def test_pure_default_uses_original_power_drawing_and_has_own_traces(self):
        d = project.fresh()
        expected = schematic(d["topology"], d["power"][d["topology"]])
        self.assertEqual(self.export(d, None)[0], expected)
        self.export(d, ["inverter_current"])
        self.assertIn('"V(CODE_IINV)"', self.out.with_suffix(".plt").read_text("ascii"))
        asc, _ = self.export(d, None)
        self.assertEqual(asc, expected)
        self.assertNotIn("CODE_IINV", self.out.with_suffix(".plt").read_text("ascii"))

    def test_every_topology_has_only_present_power_ports(self):
        for top in project.TOPS:
            with self.subTest(top=top):
                d = project.fresh(top)
                ports = power_ports(top, d["power"][top])
                asc, _ = self.export(d, ports)
                self.assertTrue(usual_routes(ports))
                self.assertTrue(set(ports) <= set(project.sampling_points(top)))
                for ch in prepare(d, ports):
                    self.assertIn(f"SYMATTR InstName CSH_{ch.tag}\n", asc)
                    self.assertIn(f"SRC_{ch.tag}_AVG AVG {ch.port.trace} FROM", asc)
                if top.startswith("ac_"):
                    self.assertNotIn("boost_current_1", ports)
                if top.endswith("_three"):
                    self.assertEqual(ports["grid_voltage"].trace, "V(GRID_A,GRID_B)")
                    self.assertEqual(ports["inverter_current"].trace, "I(L2_A)")
                if top in ("ac_single", "dc_single"):
                    self.assertEqual(ports["inverter_current"].trace, "I(L1_L)")

    def test_shunt_is_in_series_and_feedback_cap_is_in_parallel(self):
        d = project.fresh()
        d["channels"]["inverter_current"]["values"].update(r_shunt_ohm=.002, feedback_cap_nf=2.2)
        asc, lib = self.export(d, ["inverter_current", "boost_current_2"], external=True)
        p = wired_pins(asc)
        self.assertEqual(p["RSH_IINV"][1], p["L1_L"][0])
        self.assertEqual(p["L1_L"][1], p["L2_L"][0])
        self.assertEqual(p["RSH_IB2"][1], p["L_PV2"][0])
        self.assertEqual(p["CFB_IINV"], p["RF_IINV"])
        self.assertEqual(p["CF_IINV"][0], p["S_ADC_IINV"][0])
        self.assertEqual(p["CSH_IINV"][0], p["S_ADC_IINV"][1])
        self.assertIn("InstName RSH_IINV\nSYMATTR Value 0.002", asc)
        self.assertIn("InstName CFB_IINV\nSYMATTR Value 2.2e-09", asc)
        self.assertIn("V(SW_L,K_L1_L_0)", lib)
        self.assertNotIn("CSH_IB1", asc)

    def test_distinct_or_shared_kelvin_taps_for_two_channels_on_same_branch(self):
        d = project.fresh()
        routes = ["inverter_current", "inverter_dc_current"]
        asc, _ = self.export(d, routes)
        self.assertEqual(asc.count("InstName RSH_"), 1)
        self.assertEqual(asc.count("0.5*V(SW_L,K_L1_L_0)"), 4)
        d["channels"][routes[1]]["values"]["r_shunt_ohm"] = .002
        asc, _ = self.export(d, routes)
        p = wired_pins(asc)
        self.assertEqual(p["RSH_IL1DC"][1], p["RSH_IINV"][0])
        self.assertEqual(p["RSH_IINV"][1], p["L1_L"][0])
        self.assertEqual(p["L1_L"][1], p["C_F_L"][0])
        self.assertEqual(p["C_F_L"][1], p["R_D_L"][0])
        self.assertNotEqual(p["RSH_IL1DC"][0], p["R_D_L"][0])
        self.assertIn(".meas tran DC_IL1DC AVG V(READ_IL1DC)", asc)

    def test_receivers_use_floating_returns_and_battery_discharge_sign(self):
        for kind in (1, 2):
            d = project.fresh("dc_three")
            d["power"]["dc_three"]["battery_topology"] = kind
            for route, method in (("battery_voltage", "divider"), ("upper_bus_voltage", "isolated")):
                d["channels"][route] = dict(method=method, values=project.point_defaults("dc_three", route, method))
            asc, lib = self.export(d, ["battery_voltage", "upper_bus_voltage", "bdc_current"], external=True)
            self.assertIn("V(PIN_VBAT,BAT_N)", lib)
            self.assertIn("A_LATCH_VBAT HOLD_VBAT BAT_N ", lib)
            self.assertIn("V(DIV_VBUS_P,MID)", asc)
            self.assertIn("SRC_IBAT_AVG AVG -I(V_BAT)", lib)
            self.assertIn("V(K_V_BAT_0,BAT_P)", lib)

    def test_valid_mcu_mapping_sets_adc_and_invalid_mapping_uses_channel(self):
        d = project.fresh()
        role = d["mcu"]["bindings"]["bus_voltage"]["role"]
        d["mcu"]["devices"][role].update(adc_bits=14, adc_ref_v=2.5)
        before = deepcopy(d)
        asc, lib = self.export(d, ["bus_voltage"], external=True)
        self.assertIn("14 bit / 2.5 V", asc)
        self.assertIn("0,16383)", lib)
        self.assertEqual(d, before)
        d["mcu"]["bindings"]["bus_voltage"] = None
        asc, lib = self.export(d, ["bus_voltage"], external=True)
        self.assertIn("channel ADC    12 bit / 3.3 V", asc)
        self.assertIn("0,4095)", lib)

    def test_hall_and_noninverting_choices_use_their_physical_front_ends(self):
        d = project.fresh()
        d["channels"]["inverter_current"] = dict(method="hall", values=dict(
            project.point_defaults("dc_single", "inverter_current", "hall"), gain_mv_a=40))
        d["channels"]["bdc_current"] = dict(method="shunt", values=dict(
            project.point_defaults("dc_single", "bdc_current", "shunt"), feedback_cap_nf=0))
        asc, _ = self.export(d, ["inverter_current", "bdc_current"])
        for token in ("InstName B_HALL_IINV", "0.04*(I(L1_L))", "InstName RSH_IBAT", "InstName RG_IBAT"):
            self.assertIn(token, asc)
        for token in ("InstName RSH_IINV", "InstName CFB_IBAT"):
            self.assertNotIn(token, asc)

    def test_grid_common_mode_paths_use_continuous_bridge_commutation(self):
        d = project.fresh()
        for routes, width in ((None, ".05"), (["bus_voltage"], ".05"), (["grid_voltage"], "-.08")):
            asc, _ = self.export(d, routes)
            ac_switch = next(line for line in asc.splitlines() if "!.model SW_AC " in line)
            self.assertIn("Vh="+width, ac_switch)

    def test_invalid_exports_preserve_preexisting_pair(self):
        d = project.fresh()
        self.export(d, None)
        saved = (self.out.read_bytes(), self.out.with_suffix(".plt").read_bytes())
        for routes in ([], ["pe_detection"], ["eps_current"], ["unknown"]):
            with self.assertRaises(ValueError):
                self.export(d, routes)
        d["channels"]["bus_voltage"]["values"]["adc_acq_us"] = 100
        with self.assertRaisesRegex(ValueError, "采集窗口"):
            self.export(d, ["bus_voltage"])
        self.assertEqual((self.out.read_bytes(), self.out.with_suffix(".plt").read_bytes()), saved)
