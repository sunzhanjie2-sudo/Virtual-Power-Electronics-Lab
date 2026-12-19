"""Independent pin, unit and negative checks for the PCS power network."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sampling import circuit, project, power_spice, wiring, prototype, ltspice_sampling
from sampling.circuit_view import locate
from sampling.power_model import POWER_FIELDS


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.data = project.fresh("dc_single")
        self.v = self.data["power"]["dc_single"]
        self.n = circuit.from_project(self.data)

    def test_all_layouts_and_measurement_remaps(self):
        for top in project.TOPS:
            d = project.fresh(top)
            params = d["power"][top]
            fields = {p["key"] for p in POWER_FIELDS[top]}
            for mode in range(3) if top in project.SYSTEM_TOPS else range(1):
                with self.subTest(top=top, battery=mode):
                    if mode:
                        params.update(battery_topology=mode, phases=3, switch_device=1)
                        if top.endswith("_three"):
                            params["balance_enabled"] = 1
                    net = circuit.from_project(d)
                    bench = power_spice.compiled_network(net)
                    self.assertEqual(bench.sheet.symbols.keys(), net.parts.keys())
                    self.assertEqual(net.modules, params.get("phases", 0))
                    self.assertEqual(len(net.coupling), net.modules if mode else 0)
                    self.assertEqual(set(net.channel_bindings(d)), set(net.ports))
                    self.assertEqual("L_BAL" in net.parts, bool(params.get("balance_enabled")))
                    cards = {
                        x.split()[0]: x.split()[1:]
                        for x in power_spice.netlist(bench).splitlines()
                        if x.strip()
                    }
                    for part in net.parts.values():
                        self.assertTrue(set(part.fields) <= fields, part.ref)
                        key = ("X" if part.kind in ("nmos", "nigbt") else "") + part.ref
                        self.assertEqual(cards[key][: len(part.nodes)], list(part.nodes))
                    if top in project.SYSTEM_TOPS:
                        self.assertEqual(
                            net.ports["inverter_current"].trace,
                            "I(L2_A)" if top.endswith("_three") else "I(L1_L)",
                        )
                        self.assertEqual(net.ports["bdc_current"].trace, "-I(V_BAT)")
                    channels = ltspice_sampling.prepare(d, list(net.ports))
                    joint = power_spice._PowerCircuit(top, params, channels, network=net)
                    joint.build()
                    self.assertTrue(joint.wire_nets)

    def test_measured_lcl_polarity_and_states(self):
        n = self.n
        self.assertCountEqual(n.nets["X_L"], (("L1_L", "2"), ("L2_L", "1"), ("C_F_L", "1")))
        self.assertCountEqual(n.nets["RC_L"], (("C_F_L", "2"), ("R_D_L", "1")))
        self.assertEqual(n.parts["L1_L"].signal, "bridge_a")
        self.assertEqual(n.parts["L2_L"].signal, "grid_a")
        self.assertEqual(n.parts["C_F_L"].signal, "cf_a")
        self.assertEqual(locate(n, "iinv"), "L1_L")
        self.assertEqual(locate(n, "ldc2"), "L_BDC2")
        self.assertEqual(locate(n, "x_l"), "X_L")
        self.assertEqual(locate(n, "lcl_v"), "X_L")
        self.assertEqual(n.voltage_probes["RC_L"], ("INV_N", "rd_v"))
        self.assertEqual(n.snapshot()["node_probes"]["X_L"]["trace"], "V(X_L,GRID_N)")
        # 10 A from the bridge, 9.5 A to the grid. 0.5 A flows down Cf then Rd.
        states = (10.0, 320.0, 9.5, 325.0, 322.0)
        slopes = [sum(x * y for x, y in zip(row, states)) for row in n.filter().state_matrix()]
        vx = 320.0 + 0.5 * 2.2
        expected = ((325.0 - vx - 0.0225 * 10) / 600e-6, 0.5 / 4.7e-6, (vx - 322.0 - 0.0225 * 9.5) / 250e-6)
        for value, target in zip(slopes, expected):
            self.assertAlmostEqual(value, target, places=7)
        text = power_spice.netlist(power_spice.compiled_network(n))
        for card in (
            "L1_L SW_L X_L ",
            "C_F_L X_L RC_L ",
            "R_D_L RC_L GRID_N ",
            "L2_L X_L GRID_L ",
            "XQ_H1 DC_P G_LP SW_L ",
        ):
            self.assertIn(card, text)

    def test_si_projection_and_host_inputs(self):
        for legs in range(1, 5):
            self.v.update(phases=legs, dc_l_uh=330, dc_dcr_mohm=12, ac_cf_uf=9.4)
            n = circuit.from_project(self.data)
            self.assertEqual(len(n.bdc), legs)
            cfg = prototype.normalize({"scenario": "dsp_run"})
            inputs = prototype.prepare(self.data, cfg, network=n, pins={})
            self.assertAlmostEqual(inputs["inductance"], 330e-6 / legs, places=14)
            self.assertAlmostEqual(inputs["resistance"], 0.012 / legs, places=14)
            self.assertAlmostEqual(inputs["lcl_cf"], 9.4e-6, places=14)
            self.assertAlmostEqual(inputs["capacitance"], 2720e-6, places=14)
            self.assertNotEqual(n.net_id, self.n.net_id)
            netlist = power_spice.netlist(power_spice.compiled_network(n))
            self.assertIn(".param CF=9.4e-06", netlist)
            self.assertEqual(netlist.count(" BAT_P BDC"), legs)
        with self.assertRaisesRegex(ValueError, "不一致"):
            prototype.prepare(self.data, cfg, network=self.n)
        self.v.update(battery_topology=1)
        with self.assertRaisesRegex(ValueError, "Buck/Boost"):
            circuit.from_project(self.data).plant()

    def test_an_unrecognised_gate_or_invalid_component_is_rejected(self):
        def override(ref, **changes):
            parts = dict(self.n.parts)
            parts[ref] = replace(parts[ref], **changes)
            return circuit.Circuit("dc_single", self.v, parts.values())

        for nodes in (("0", "0"), ("X_L", "NO_PIN"), ("RC_L", "X_L")):
            with self.assertRaises(ValueError):
                override("C_F_L", nodes=nodes)
        with self.assertRaisesRegex(ValueError, "有限"):
            override("L1_L", value=float("nan"))
        with self.assertRaisesRegex(ValueError, "重复"):
            circuit.Circuit("dc_single", self.v, [*self.n.parts.values(), self.n.parts["C_DC"]])
        crossed = override("Q_H1", nodes=("DC_P", "G_LN", "SW_L"))
        with self.assertRaisesRegex(ValueError, "Q_H1"):
            crossed.plant()
        with self.assertRaisesRegex(ValueError, "短接|断线"):
            power_spice.compiled_network(crossed)

    def test_drawing_short_open_reversal_and_mislabelling(self):
        for fault in ("short", "open", "reverse", "flag", "missing"):
            with self.subTest(fault=fault):
                b = power_spice.compiled_network(self.n)
                sheet = b.sheet
                part = sheet.symbols["L1_L"]
                if fault == "short":
                    sheet.wire(*part.pins)
                elif fault == "open":
                    sheet.wires = {s for s in sheet.wires if part.pins[0] not in s}
                elif fault == "reverse":
                    sheet.symbols["L1_L"] = replace(part, pins=part.pins[::-1])
                elif fault == "flag":
                    sheet.flags[part.pins[0]] = "GRID_L"
                else:
                    del sheet.symbols["R_D_L"]
                with self.assertRaises(ValueError):
                    wiring.verify(sheet, self.n)

    def test_export_contains_same_id_and_mcu_mapping(self):
        n = self.n
        self.data["title"] = "改名"
        self.assertEqual(n.net_id, circuit.from_project(self.data).net_id)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "连接表.json"
            b = power_spice.compiled_network(n)
            power_spice.export_network(b, path, data=self.data)
            record = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(record["verified_drawing"])
            self.assertEqual(record["sha256"], n.net_id)
            self.assertEqual(record["sampling"]["inverter_current"]["binding"]["pin"], "P03")
            self.assertEqual(record["sampling"]["inverter_current"]["trace"], "I(L1_L)")
            self.assertEqual(record["nets"]["RC_L"], ["C_F_L.2", "R_D_L.1"])
            cir = power_spice.export_network(b, path.with_suffix(".cir")).read_text("ascii")
            self.assertIn(n.net_id, cir.splitlines()[0])
            self.assertEqual(cir.rstrip().splitlines()[-1], ".end")
            self.assertNotIn(".include", cir.lower())
            before = path.read_bytes()
            b.sheet.wire(*b.sheet.symbols["L1_L"].pins)
            with self.assertRaises(ValueError):
                power_spice.export_network(b, path)
            self.assertEqual(before, path.read_bytes())
