"""Regression checks for the editable LTspice export and settings handoff."""
import re
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sampling.ltspice_schematic import Sheet, _PINS, _ROTATE
from sampling.ltspice_plots import is_generated_plot
from sampling.power_model import POWER_FIELDS
from sampling.power_spice import pv_shape, schematic, write


def wired_pins(content):
    """Follow exported WIREs only. Equal FLAG names must never rescue a missing wire."""
    parents, parts = {}, {}

    def root(point):
        while point in parents:
            point = parents[point]
        return point

    for line in content.splitlines():
        fields = line.split()
        if fields[0] == "WIRE":
            x, y, xx, yy = map(int, fields[1:])
            a, b = root((x, y)), root((xx, yy))
            if a != b:
                parents[b] = a
        if fields[0] == "SYMBOL":
            symbol, x, y, rot = fields[1:]
            pins = [_ROTATE[rot](*p) for p in _PINS[symbol]]
            placed = [(int(x)+dx, int(y)+dy) for dx, dy in pins]
        if fields[:2] == ["SYMATTR", "InstName"]:
            parts[fields[2]] = placed
    return {name: tuple(root(pin) for pin in pins) for name, pins in parts.items()}


class SpiceExportTests(unittest.TestCase):
    def test_current_peak_measures_match_each_measurement_location(self):
        for mode, ref in (("dc_single", "L1_L"), ("ac_single", "L1_L"), ("dc_three", "L2_A"),
                          ("ac_three", "L2_A"), ("heric", "L2_L")):
            content = schematic(mode, {})
            for name, op in (("IINV_PK_NEG", "MIN"), ("IINV_PK_POS", "MAX")):
                measure = f".meas tran {name} {op} I({ref}) FROM"
                self.assertEqual(content.count(measure), 1)
        self.assertNotIn("IINV_PK_", schematic("pv", {}))

    def test_native_schematics_cover_all_power_topologies(self):
        for mode in POWER_FIELDS:
            with self.subTest(mode=mode):
                content = schematic(mode, {})
                self.assertTrue(content.startswith("Version 4\nSHEET 1 "))
                self.assertIn("\nWIRE ", content)
                self.assertIn("\nFLAG ", content)
                self.assertIn("\nSYMBOL nmos ", content)
                self.assertIn("!.tran 0 ", content)
                self.assertNotIn(".include ", content.lower())
                self.assertEqual(content.encode("ascii").decode("ascii"), content)
                parts = re.findall(r"^SYMATTR InstName (\S+)", content, re.M)
                self.assertEqual(len(parts), len({item.lower() for item in parts}))

    def test_three_phase_split_link_and_active_balance(self):
        content = schematic("dc_three", {"balance_enabled": 1, "bus_cap_uf": 1600,
                                         "balance_offset_v": 12, "bus_esr_mohm": 28})
        self.assertIn(".param VMID0=412", content)
        self.assertEqual(content.count("SYMATTR Value 0.0032\n"), 2)
        self.assertEqual(content.count("SYMATTR SpiceLine Rser=0.014 IC="), 2)
        for part in ("Q_A4", "Q_B4", "Q_C4", "L_BAL", "C_DC_P", "C_DC_N", "Q_BALH"):
            self.assertIn(f"SYMATTR InstName {part}\n", content)
        self.assertIn("P_PCS_TOTAL PARAM P_PCS_A+P_PCS_B+P_PCS_C", content)

    def test_selected_phase_angles_and_igbt_model_are_written(self):
        content = schematic("dc_single", {"switch_device": 1, "igbt_vce_v": 1.8,
                                          "phases": 3, "bdc_interleave": 2,
                                          "bdc_phase_step_deg": 60, "power_w": 5400})
        for label in (".param P_PCC=5400", ".param PH_BDC2=0.1666666667", ".param PH_BDC3=0.3333333333",
                      "SYMBOL nigbt", "Vfwd=1.8", "D_FWD HI S D_IGBT", "SYMATTR InstName L_BDC3"):
            self.assertIn(label, content)

    def test_ac_coupled_pcc_and_isolated_variants_have_real_devices(self):
        ac = schematic("ac_single", {"power_w": 1000, "pv_power_w": 3000})
        self.assertIn(".param P_PCS={P_PCC-P_PV}", ac)
        self.assertIn("SYMBOL bi ", ac)
        self.assertNotIn("SYMATTR InstName L_PV1", ac)
        for model in (1, 2):
            with self.subTest(model=model):
                content = schematic("dc_single", {"battery_topology": model, "phases": 1})
                self.assertIn("K_TR1 L_TR1_H L_TR1_L", content)
                self.assertIn("SYMATTR InstName R_BATREF", content)
                self.assertIn("SYMATTR InstName L_LEAK1" if model == 1 else "SYMATTR InstName C_R1L", content)
                self.assertNotIn("SYMATTR InstName L_BDC1", content)

    def test_saving_validates_before_replacing_and_accepts_unicode_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "并网试验.asc"
            self.assertEqual(write("heric", {"power_w": -1800}, target), target)
            content = target.read_bytes()
            self.assertIn(b".param P_PCC=-1800", content)
            with self.assertRaises(ValueError):
                write("heric", {"grid_v": -1.}, target)
            self.assertEqual(target.read_bytes(), content)

    def test_clean_drawing_reuses_its_relative_model_and_preserves_modified_user_files(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "功率 6 kW.asc"
            def included():
                content = target.read_text("ascii")
                model = re.search(r'!\.include "([^"]+)"', content).group(1)
                self.assertNotIn(".subckt", content)
                return target.with_name(model)
            write("dc_single", {}, target, external=True)
            first = included()
            self.assertIn(".meas tran I_STR1_PP", first.read_text("ascii"))
            write("dc_single", {}, target, external=True)
            self.assertEqual(included(), first)
            first.write_text("* user model\n", encoding="ascii")
            write("dc_single", {}, target, external=True)
            self.assertNotEqual(included(), first)
            self.assertEqual(first.read_text("ascii"), "* user model\n")
            clean = included()
            write("dc_single", {"pv_input_cap_uf": 22}, target, external=True)
            self.assertNotEqual(included(), clean)
            self.assertIn(".param PV_CIN=2.2e-05", included().read_text("ascii"))
            self.assertTrue(clean.exists())

    def test_left_index_contains_the_active_single_copy_of_each_device_model(self):
        cases = (("dc_single", {}, {"SW_PV", "DBOOST", "SW_BDC", "SW_AC", "SW_AUX"}),
                 ("ac_three", {"battery_topology": 1, "balance_enabled": 1, "switch_device": 1},
                  {"SW_ISO", "SW_AC", "SW_MID", "SW_BAL", "D_IGBT"}),
                 ("pv", {}, {"SW_PV", "DBOOST"}), ("single", {}, {"SW_AC"}))
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "图纸.asc"
            for topology, values, expected in cases:
                with self.subTest(topology=topology):
                    write(topology, values, target, external=True)
                    drawing = target.read_text("ascii")
                    include = target.with_name(re.search(r'!\.include "([^"]+)"', drawing)[1]).read_text("ascii")
                    parts = [int(x) for x in re.findall(r"^SYMBOL \S+ (-?\d+)", drawing, re.M)]
                    models = re.findall(r"^TEXT (\d+) \d+ Left \d+ !\.model (\w+) ", drawing, re.M)
                    self.assertEqual({name for _, name in models}, expected)
                    self.assertEqual(len(models), len(expected))
                    self.assertTrue(all(int(x) < min(parts) for x, _ in models))
                    for _, name in models:
                        self.assertNotIn(f".model {name} ", include)
                        self.assertTrue(name in include or f"SYMATTR Value {name}\n" in drawing)
                    if "SW_ISO" in expected:
                        self.assertIn("K_TR1 / L_LEAK1", drawing)
                        self.assertIn("B_PV_A", drawing)

    def test_native_trace_panes_follow_topology_and_active_paths(self):
        cases = (("dc_single", {}, "-I(V_PV1)", "-I(V_PV2)", "I(L_BAL)"),
                 ("dc_single", {"pv1_share_pct": 0}, "-I(V_PV2)", "I(L2_L)", "-I(V_PV1)"),
                 ("dc_single", {"power_w": -6000, "pv_power_w": 0}, "I(L2_L)", "-I(V_BAT)", "-I(V_PV1)"),
                 ("ac_three", {"balance_enabled": 1}, "I(L2_A)", "I(L_BAL)", "I(L_PV1)"),
                 ("dc_three", {}, "-I(V_PV1)", "I(L2_C)", "I(V_GRID_L)"),
                 ("ac_single", {"battery_topology": 1}, "I(L2_L)", "I(L_LEAK1)", "I(L_BDC1)"),
                 ("ac_single", {"battery_topology": 2}, "I(L2_L)", "I(L_R1H)", "I(L_BDC1)"),
                 ("battery", {}, "-I(V_BAT)", "I(L_BDC1)", "I(L_LEAK1)"),
                 ("pv", {}, "-I(V_PV1)", "I(C_IN1)", "I(L2_L)"))
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "scope.asc"
            for top, values, first, present, absent in cases:
                with self.subTest(top=top, values=values):
                    write(top, values, target)
                    plot = target.with_suffix(".plt").read_bytes()
                    self.assertTrue(is_generated_plot(plot))
                    rows = re.findall(r"^\s*traces: [^\n]+", plot.decode("ascii"), re.M)
                    self.assertIn(f'"{first}"', rows[-1])  # PLT lists the upper pane last.
                    self.assertIn(f'"{present}"', plot.decode("ascii"))
                    self.assertNotIn(f'"{absent}"', plot.decode("ascii"))
                    self.assertLessEqual(len(rows), 4)
                    circuit = target.read_text("ascii")
                    parts = set(re.findall(r"^SYMATTR InstName (\S+)", circuit, re.M))
                    nets = set(re.findall(r"^FLAG -?\d+ -?\d+ (\S+)", circuit, re.M))
                    for trace in re.findall(r'"([^"]+)"', "\n".join(rows)):
                        self.assertIn(trace, circuit)
                        expression, names = trace.lstrip("-").split("(")
                        self.assertTrue(set(names[:-1].split(",")) <= (parts if expression == "I" else nets))

    def test_plot_ownership_and_rollback_on_failed_drawing_replace(self):
        import os
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "demo.asc"
            preset = target.with_suffix(".plt")
            write("pv", {}, target)
            old = target.read_bytes(), preset.read_bytes()
            replace = os.replace
            def reject_drawing(src, dest):
                if dest == target:
                    raise PermissionError("drawing open")
                return replace(src, dest)
            with patch("sampling.power_spice.os.replace", side_effect=reject_drawing):
                with self.assertRaises(PermissionError):
                    write("heric", {}, target)
            self.assertEqual((target.read_bytes(), preset.read_bytes()), old)
            self.assertEqual(list(target.parent.glob("*.tmp")), [])
            changed = old[1].replace(b'I(L_PV1)', b'I(V_BAT)')
            self.assertFalse(is_generated_plot(changed))
            for custom in (changed, "[Transient Analysis]\r\n{ }".encode("utf-16")):
                preset.write_bytes(custom)
                write("heric", {}, target, external=True)
                self.assertEqual(preset.read_bytes(), custom)

    def test_brief_windows_sharing_violation_retries_the_same_drawing(self):
        import os
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "bench.asc"
            write("pv", {}, target)
            replace = os.replace
            attempts = []
            def busy_once(source, destination):
                if destination == target:
                    attempts.append(source)
                    if len(attempts) == 1:
                        error = PermissionError("sharing violation")
                        error.winerror = 32
                        raise error
                return replace(source, destination)
            with patch("sampling.power_spice.os.replace", side_effect=busy_once):
                write("heric", {}, target)
            self.assertEqual(len(attempts), 2)
            self.assertEqual(attempts[0], attempts[1])
            self.assertIn("Single-phase HERIC", target.read_text("ascii"))
            self.assertIn('"I(L2_L)"', target.with_suffix(".plt").read_text("ascii"))

    def test_t_junction_splits_the_wire_without_joining_a_crossing(self):
        sheet = Sheet()
        sheet.wire((0, 32), (96, 32))
        sheet.wire((32, 0), (32, 64))
        sheet.wire((64, 32), (64, 64))
        result = sheet.render()
        self.assertIn("WIRE 0 32 16 16\n", result)
        self.assertIn("WIRE 16 16 48 16\n", result)
        self.assertIn("WIRE 48 16 64 32\n", result)
        self.assertIn("WIRE 64 32 96 32\n", result)
        self.assertIn("WIRE 32 0 32 64\n", result)

    def test_array_fit_meets_voc_mpp_current_and_zero_power_slope(self):
        for ratio in (1.03, 1.2, 1.6):
            k = pv_shape(ratio)
            def normalized_current(v):
                return 1 - math.expm1(k*(v-1))/k
            self.assertAlmostEqual(normalized_current(ratio), 0, places=10)
            self.assertEqual(normalized_current(1), 1)
            eps = 1e-6
            slope = ((1+eps)*normalized_current(1+eps) - (1-eps)*normalized_current(1-eps))/(2*eps)
            self.assertAlmostEqual(slope, 0, places=6)
        content = schematic("dc_single", {"pv_input_cap_uf": 68, "pv_input_esr_mohm": 35})
        for string in (1, 2):
            self.assertIn(f"I_STR{string}_AVG AVG -I(V_PV{string})", content)
            self.assertIn(f"I_CIN{string}_RMS RMS I(C_IN{string})", content)
        self.assertIn(".param PV_CIN=6.8e-05", content)
        self.assertIn(".param PV_ESR=0.035", content)
        self.assertEqual(content.count("tripdv=.15"), 2)

    def test_pv_battery_bridge_and_filter_are_wired_without_using_the_net_labels(self):
        p = wired_pins(schematic("dc_single", {"phases": 4}))
        hi, lo = p["C_DC"]
        self.assertNotEqual(hi, lo)
        for i in (1, 2):
            port, switch = p[f"L_PV{i}"]
            meter, string = p[f"V_PV{i}"]
            self.assertEqual(meter, port)
            self.assertNotEqual(string, port)
            self.assertEqual(p[f"B_STR{i}"], (lo, string))
            self.assertEqual(p[f"C_IN{i}"], (port, lo))
            self.assertEqual(p[f"D_PV{i}"], (switch, hi))
            self.assertEqual(p[f"Q_PV{i}"][::2], (switch, lo))
        for i in range(1, 5):
            battery, leg = p[f"L_BDC{i}"]
            self.assertEqual(p["V_BAT"], (battery, lo))
            self.assertEqual(p[f"Q_BDC{i}H"][::2], (hi, leg))
            self.assertEqual(p[f"Q_BDC{i}L"][::2], (leg, lo))
        hot, neutral = p["Q_H1"][2], p["Q_H3"][2]
        self.assertEqual(len({hi, lo, hot, neutral, p["Q_H5"][2]}), 5)
        self.assertEqual((p["Q_H5"][0], p["Q_H6"][0]), (hot, neutral))
        self.assertEqual(p["Q_H5"][2], p["Q_H6"][2])
        self.assertEqual(p["L1_L"][0], hot)
        self.assertEqual(p["L1_L"][1], p["L2_L"][0])
        self.assertEqual(p["V_GRID_L"], (p["L2_L"][1], neutral))
        self.assertEqual(p["C_F_L"][0], p["L1_L"][1])
        self.assertEqual(p["R_D_L"], (p["C_F_L"][1], neutral))

    def test_three_phase_neutral_split_rails_and_battery_isolation_survive_routing(self):
        for battery in (1, 2):
            p = wired_pins(schematic("dc_three", {"balance_enabled": 1, "battery_topology": battery}))
            hi, mid = p["C_DC_P"]
            lo = p["C_DC_N"][1]
            bat, floating = p["V_BAT"]
            star = p["V_GRID_A"][1]
            self.assertEqual(len({hi, mid, lo, bat, floating, star}), 6)
            self.assertEqual(p["R_BATREF"], (floating, lo))
            self.assertEqual(p["C_DC_N"][0], mid)
            self.assertEqual(p["L_BAL"][1], mid)
            for phase in "ABC":
                self.assertEqual(p[f"Q_{phase}1"][::2], (hi, p[f"L1_{phase}"][0]))
                self.assertEqual(p[f"Q_{phase}2"][2], lo)
                self.assertEqual(p[f"Q_{phase}4"][0], mid)
                self.assertEqual(p[f"V_GRID_{phase}"][1], star)
                self.assertEqual(p[f"C_F_{phase}"][0], p[f"L1_{phase}"][1])
                self.assertEqual(p[f"R_D_{phase}"], (p[f"C_F_{phase}"][1], star))
            for i in (1, 2):
                self.assertEqual(p[f"Q_LB{i}_1"][0], bat)
                self.assertEqual(p[f"Q_LB{i}_2"][2], floating)
                self.assertEqual(p[f"Q_HB{i}_1"][0], hi)
                self.assertEqual(p[f"Q_HB{i}_2"][2], lo)
                self.assertEqual(p[f"L_TR{i}_L"][1], p[f"Q_LB{i}_3"][2])
                self.assertEqual(p[f"L_TR{i}_H"][1], p[f"Q_HB{i}_3"][2])
