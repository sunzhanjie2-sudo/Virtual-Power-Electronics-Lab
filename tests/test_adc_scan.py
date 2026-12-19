import math
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

import numpy as np

from sampling import adc_scan as scan, adc_scan_spice, project, report
from sampling.model import adc_scan_port


class ChargeMemoryTests(unittest.TestCase):
    def test_one_pole_known_half_lsb_and_dummy(self):
        for dummy, retain, equivalent_time in ((False, True, 1), (True, True, 2), (True, False, 1)):
            with self.subTest(dummy=dummy, retain=retain):
                fraction = scan.charge_fraction(9500, 500, 0, 20e-12, 1e-6, .625e-6, 100e-6, dummy, retain)
                self.assertAlmostEqual(fraction, math.exp(-equivalent_time/.2), places=14)

    def test_reservoir_recovery_against_direct_period_iteration(self):
        # Advance both capacitor voltages directly with an implicit trapezoidal
        # integrator; open the switch between visits. Compare after 180 frames.
        rs, ron, cs, ch = 4700, 320, 1e-9, 60e-12
        aperture, conv, period = .13e-6, .2e-6, 2e-6
        generator = np.array([[(-1/rs-1/ron)/cs, 1/(ron*cs)], [1/(ron*ch), -1/(ron*ch)]])
        half_step = generator * aperture / (2 * 2000)
        update = np.linalg.matrix_power(np.linalg.solve(np.eye(2)-half_step, np.eye(2)+half_step), 2000)
        for dummy, retain in ((False, True), (True, True), (True, False)):
            pin = 1.
            for _ in range(180):
                vp, vh = np.ones(2) + update @ np.array([pin-1, -1])
                if dummy:
                    vp = 1+(vp-1)*math.exp(-conv/(rs*cs))
                    vp, vh = np.ones(2) + update @ np.array([vp-1, vh-1 if retain else -1])
                idle = period-aperture-(aperture+conv if dummy else 0)
                pin = 1+(vp-1)*math.exp(-idle/(rs*cs))
            expected = scan.charge_fraction(rs, ron, cs, ch, aperture, conv, period, dummy, retain)
            self.assertAlmostEqual(1-vh, expected, places=8)

    def test_ideal_sources_and_charge_conservation(self):
        a, b, c, d = scan.acquisition_matrix(1000, 0, 1e-9, 10e-12, 1e-7)
        self.assertAlmostEqual(a+b, math.exp(-1e-7/(1000*1.01e-9)))
        self.assertEqual((a, b), (c, d))
        self.assertAlmostEqual(b/a, .01)
        self.assertEqual(scan.acquisition_matrix(0, 0, 1e-9, 10e-12, 1e-7), (0, 0, 0, 0))
        self.assertAlmostEqual(scan.acquisition_matrix(0, 500, 1e-9, 12e-12, 1e-8)[3],
                               math.exp(-1e-8 / 6e-9))
        self.assertIsNone(scan.charge_fraction(10, 10, 3e-9, 12e-12, 2e-6, 1e-6, 4e-6, True, True))


class ProjectScanTests(unittest.TestCase):
    def setUp(self):
        self.data = project.fresh()
        self.top = self.data["topology"]
        self.points = project.sampling_points(self.top)
        self.plan = scan.normalize({}, self.top, self.points)

    def case(self, role="main"):
        return scan.analyze(self.data, self.points, self.plan)[role]

    def row(self, route):
        return next(r for role in ("main","aux") for r in self.case(role)["rows"] if r.route == route)

    def test_one_core_and_parallel_timing(self):
        case = self.case()
        self.assertEqual(case["last_us"], 16 * (2 + 12.5/20))
        self.assertEqual(case["margin_us"], 55)
        self.plan["devices"]["main"]["trigger"] = "grid"
        self.assertAlmostEqual(self.case()["margin_us"], 1000/24 - 45)
        for r in case["rows"][8:]:
            self.plan["slots"][r.route] = {"lane":"B"}
        new = self.case()
        self.assertEqual(new["last_us"], 8 * (2 + 12.5/20))
        self.assertAlmostEqual(new["margin_us"], 1000/24 - 24)
        for group in new["groups"].values():
            self.assertEqual(group[0].previous, group[-1].code)
            self.assertEqual(group[0].start_us, 0)

    def test_slow_bank_and_firmware_data_rate(self):
        cfg = self.plan["devices"]["aux"]
        cfg["b_divider"] = 100
        route = "inverter_switch_temp"
        self.plan["slots"][route] = {"lane":"B"}
        r = self.row(route)
        self.assertEqual(r.rate_hz, 100)
        self.assertAlmostEqual(r.adjacent_lsb, 0.)  # same channel, static input
        self.assertLess(r.full_lsb, .5)
        cfg["b_divider"] = 101
        self.assertTrue(any("低于通道要求" in s for s in self.row(route).notes))
        self.plan["devices"]["main"]["timer_hz"] = 12000
        self.assertTrue(any("抽取" in s for s in self.row("inverter_dc_current").notes))

    def test_clock_rounding_wrap_and_off(self):
        r = "bus_voltage"
        self.data["channels"][r]["values"]["adc_acq_us"] = 2.011
        self.plan["slots"][r] = {"dummy": True}
        row = self.row(r)
        self.assertEqual(row.cycles, 41)
        self.assertAlmostEqual(row.ready_us-row.start_us, 2*(41+12.5)/20)
        self.assertAlmostEqual(row.ready_us-row.capture_us, 12.5/20)
        self.plan["slots"][r] = {"lane": "off"}
        self.assertIsNone(self.row(r).full_lsb)
        self.assertEqual(self.case()["scheduled"], 15)
        self.assertEqual(self.row("insulation").state, "skip")

    def test_invalid_bindings_and_empty_core(self):
        bindings = self.data["mcu"]["bindings"]
        bindings["bus_voltage"] = bindings["inverter_current"].copy()
        self.assertEqual(self.row("bus_voltage").state, "unbound")
        self.assertEqual(self.row("inverter_current").state, "unbound")
        bindings["bus_voltage"] = None
        self.assertEqual(self.row("bus_voltage").pin, "")
        self.data["mcu"]["devices"]["main"]["adc_ref_v"] = 0
        result = self.case()
        self.assertIsNone(result["margin_us"])
        self.assertEqual(result["scheduled"], 0)

    def test_mcu_reference_and_hold_configuration(self):
        r = "inverter_current"
        initial = self.row(r)
        self.data["mcu"]["devices"]["main"]["adc_bits"] = 14
        self.assertAlmostEqual(self.row(r).full_lsb, 4*initial.full_lsb)
        self.plan["devices"]["main"]["memory"] = "zero"
        row = self.row(r)
        self.assertAlmostEqual(row.step_v, row.span[1])
        self.plan["devices"]["main"]["memory"] = "unknown"
        self.assertAlmostEqual(self.row(r).step_v, max(row.span[1],3.3-row.span[0]))

    def test_pin_declares_one_physical_adc(self):
        route = "inverter_current"
        identity = self.data["mcu"]["bindings"][route]["pin"]
        pin = next(p for p in self.data["mcu"]["devices"]["main"]["pins"] if p["id"]==identity)
        pin["functions"] = ["ADCAIN2", "GPIO_IN"]
        self.plan["slots"][route] = {"lane":"B"}
        self.assertEqual(self.row(route).rank, 0)
        self.assertIn("只列出 ADC A", self.row(route).notes[0])
        pin["functions"].append("ADC_B")
        self.assertEqual(self.row(route).rank, 1)

    def test_impossible_trigger_suppresses_periodic_results(self):
        self.plan["devices"]["main"]["timer_hz"] = 1e6
        result = self.case()
        self.assertLess(result["margin_us"], 0)
        self.assertTrue(all(r.full_lsb is None and r.state=="fail" for r in result["groups"]["A"]))

    def test_isolation_and_passive_temperatures(self):
        v = project.point_defaults(self.top, "bus_voltage", "isolated")
        v.update(cap_nf=400, filter_r_ohm=33)
        self.assertEqual(adc_scan_port("voltage", "isolated", v)[1:], (33, 0))
        self.assertGreater(self.row("bus_cap_temp").source, 8000)

    def test_confirmed_scan_propagates_into_operating_review(self):
        from sampling.operating_review import assess
        self.plan["devices"]["main"]["firmware_us"] = 70
        self.data[scan.ROUTE] = {self.top:self.plan}
        row = next(r for r in assess(self.data, ({}, {})) if r.route=="inverter_current")
        self.assertEqual(row.status, "fail")
        self.assertTrue(any("超过帧截止 12" in note for note in row.reasons))

    def test_shipped_example_routes_and_deadlines(self):
        filename = Path(__file__).resolve().parents[1]/"示例"/"ADC多通道扫描"/"HERIC_双核扫描.json"
        example = project.read(filename)
        actual = scan.analyze(example, project.sampling_points(example["topology"]))
        self.assertEqual(actual["main"]["scheduled"], 16)
        self.assertAlmostEqual(actual["main"]["margin_us"], 1000/24-32)
        self.assertEqual(actual["aux"]["scheduled"], 5)
        temps = actual["aux"]["groups"]["B"]
        self.assertTrue(all(r.rate_hz == 100 and r.full_lsb < .5 for r in temps))
        self.assertEqual([len(group) for group in actual["main"]["groups"].values()], [8, 8])

    def test_active_topology_triggers(self):
        for top in project.TOPS:
            data = project.fresh(top)
            pts = project.sampling_points(top)
            plan = scan.normalize({}, top, pts)
            for trigger, freq_key in scan.triggers_for(top).items():
                plan["devices"]["main"]["trigger"] = trigger
                case = scan.analyze(data, pts, plan)["main"]
                self.assertEqual(case["trigger_hz"], data["power"][top][freq_key]*1000 if freq_key else 10000)

    def test_validation_and_migration(self):
        for raw in ({"order":["bus_voltage","bus_voltage"]}, {"order":[None]}, {"slots":{"x":{}}},
                    {"devices":{"main":{"clock_mhz":float("nan")}}}, {"devices":{"main":{"divider":1.5}}},
                    {"slots":{"bus_voltage":{"dummy":"yes"}}}):
            with self.assertRaises(ValueError):
                scan.normalize(raw, self.top, self.points)
        self.data.pop(scan.ROUTE)
        self.data["version"] = 3
        data = project.checked(self.data)
        self.assertEqual(data[scan.ROUTE], {})
        self.plan["slots"]["bus_voltage"] = {"lane":"B", "dummy":True, "extra_ohm":2.}
        data[scan.ROUTE][self.top] = self.plan
        with tempfile.TemporaryDirectory() as td:
            filename = Path(td)/"old.json"
            project.write(filename, data)
            self.assertEqual(project.read(filename), data)

    def test_bench_and_reports_use_same_project(self):
        from openpyxl import load_workbook
        case = self.case()
        row = self.row("inverter_current")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)
            adc_scan_spice.write(path/"bench.cir", case, row, self.data["channels"][row.route]["values"])
            deck = (path/"bench.cir").read_text("ascii")
            self.assertIn("CPIN_ADJ PIN_ADJ 0 10n", deck)
            self.assertIn("ERR_FULL_LAST", deck)
            for ext in (".docx",".xlsx"):
                report.write(self.data,path/("scan"+ext),(scan.ROUTE,))
            with ZipFile(path/"scan.docx") as z:
                self.assertIn("固件处理预算",z.read("word/document.xml").decode("utf8"))
            wb = load_workbook(path/"scan.xlsx",read_only=True)
            try:
                vals = next(v for v in wb["主 MCU 换路建立"].values if v[0]=="IINV")
                self.assertAlmostEqual(vals[4],row.full_lsb)
                self.assertEqual(vals[1],row.previous)
            finally:
                wb.close()
