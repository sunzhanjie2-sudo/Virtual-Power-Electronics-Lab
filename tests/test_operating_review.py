"""Independent static ADC examples and topology-specific workpoint-to-sensor regressions."""
from copy import deepcopy
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from openpyxl import load_workbook

from sampling import operating_review as review, project, report
from sampling.model import operating_window
from sampling.power_study import calculate_switching_study


class OperatingWindowTests(unittest.TestCase):
    def setUp(self):
        self.values = dict(input_min=-15, input_max=15, offset=2, gain_mv_a=125, supply_v=4,
                           adc_bits=10, adc_ref_v=4, adc_ref_tol_pct=0, adc_offset_lsb=0,
                           sensor_gain_error_pct=0, sensor_offset_uv=0, threshold_low=-8, threshold_high=8)

    def test_known_adc_counts_and_inclusive_trip(self):
        # At 3.90625 mV/LSB, 125 mV/A gives exactly 32 codes/A. Zero reads 512.
        def check(lo, hi):
            return operating_window("current", "hall", self.values, lo, hi)

        r = check(-4, 6)
        self.assertEqual((r["range_margin"], r["analog_margin_mv"]), (9, 1250))
        self.assertEqual(r["code_range"], (384, 704))
        self.assertEqual(r["trip_codes"], (256, 768))
        self.assertEqual(r["trip_margin_codes"], 64)
        self.assertEqual(check(-8, 6)["trip_margin_codes"], 0)
        self.assertEqual(check(-4, 9)["trip_margin_codes"], -32)

    def test_decreasing_sensor_and_unclipped_headroom(self):
        config = dict(self.values, gain_mv_c=-125, sensor_error_c=0)
        window = operating_window("temperature", "linear", config, -4, 6)
        self.assertEqual(window["code_range"], (320, 640))
        self.assertEqual(window["trip_codes"], (768, 256))
        self.assertEqual(window["trip_margin_codes"], 64)
        r = operating_window("current", "hall", dict(self.values, adc_ref_v=2), -4, 6)
        self.assertEqual(r["analog_margin_mv"], -750)
        self.assertNotIn("trip_margin_codes", r)
        self.assertEqual(operating_window("current", "hall", self.values, -20, 6), {"range_margin": -5})

    def test_half_lsb_transition_keeps_both_possible_codes(self):
        # 512.5 codes is exactly between bins. A high trip at 513 can already fire.
        v = dict(self.values, threshold_high=1/32)
        r = operating_window("current", "hall", v, 1/64, 1/64)
        self.assertEqual(r["code_range"], (512, 513))
        self.assertEqual(r["trip_margin_codes"], 0)

    def test_reference_and_offset_corners_have_correct_sign(self):
        v = dict(self.values, adc_ref_tol_pct=10, adc_offset_lsb=2, sensor_offset_uv=10000)
        r = operating_window("current", "hall", v, -4, 6)
        self.assertEqual(r["code_range"], (round(1.49/(4.4/1024)-2), round(2.76/(3.6/1024)+2)))
        self.assertAlmostEqual(r["analog_margin_mv"], 840)


class ProjectReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = project.fresh()
        cls.evidence = review.power_spans("dc_single", cls.data["power"]["dc_single"])

    def results(self, data=None):
        return {r.route: r for r in review.assess(data or self.data, self.evidence)}

    def test_ac_voltage_reference_and_full_resolution_signal(self):
        for topology, rms, current in (("dc_single", 230, "bridge_a"), ("dc_three", 400, "grid_a")):
            data = project.fresh(topology)
            settings = data["power"][topology]
            settings["grid_v"] = rms
            study = calculate_switching_study(topology, settings)
            sources, issues = review.power_spans(topology, settings, study=study)
            self.assertFalse(issues)
            self.assertAlmostEqual(sources["grid_voltage"].high, rms * math.sqrt(2))
            self.assertAlmostEqual(sources["inverter_current"].high, study["waveforms"]["input_extrema"][current][1])
            self.assertEqual(sources["bus_voltage"].low, study["waveforms"]["summary"]["voltage_min_v"])
            if topology == "dc_three":
                upper, lower = study["waveforms"]["caps"]
                self.assertEqual(sources["upper_bus_voltage"].high, upper["v_max"])
                self.assertEqual(sources["lower_bus_voltage"].low, lower["v_min"])
            else:
                drawn = study["waveforms"]["windows"]["line"]["series"][current]["values"]
                self.assertGreater(sources["inverter_current"].high, max(drawn))

    def test_interleaved_battery_total_and_isolated_charge_polarity(self):
        data = project.fresh("ac_single")
        settings = dict(data["power"]["ac_single"], bus_v=400, low_v=200, phases=2, bdc_interleave=0)
        waves = calculate_switching_study("ac_single", settings)["waveforms"]
        # At 50% duty with 180 degree interleave, equal triangular ripples cancel at the battery shunt.
        lo, hi = waves["input_extrema"]["battery_terminal_a"]
        self.assertAlmostEqual(hi, lo, places=7)
        self.assertGreater(lo, 0.)
        for isolated in (1, 2):
            charge = dict(self.data["power"]["dc_single"], battery_topology=isolated, power_w=-4000)
            result = calculate_switching_study("dc_single", charge)
            metrics = {m["label"]: m["value"] for m in result["operating_point"]["metrics"]}
            wave = result["waveforms"]
            self.assertLess(metrics["电池端平均电流"], 0)
            low, high = wave["input_extrema"]["battery_terminal_a"]
            self.assertLess(low, metrics["电池端平均电流"])
            self.assertGreater(high, metrics["电池端平均电流"])
            self.assertNotEqual((low, high), wave["input_extrema"]["bridge_a"])

    def test_extra_conditions_union_missing_data_and_adc_conflict(self):
        original = deepcopy(self.data)
        d = deepcopy(original)
        d["operating_bounds"] = {"dc_single": {
            "inverter_current": project.operating_bound(-2, 51, "过载规格算例"),
            "bus_cap_temp": project.operating_bound(25, 90, "热设计输入算例")}}
        d["mcu"]["devices"]["main"]["adc_bits"] = 14
        rows = self.results(d)
        current = rows["inverter_current"]
        self.assertLess(current.span[0], -35)
        self.assertEqual(current.budget, {"range_margin": -1})
        self.assertEqual(current.status, "fail")
        self.assertTrue(current.syncable)
        self.assertEqual(rows["bus_cap_temp"].status, "warn")  # 90 °C is the high trip.
        self.assertLessEqual(rows["bus_cap_temp"].budget["trip_margin_codes"], 0)
        self.assertEqual(rows["inverter_ambient_temp"].status, "missing")
        self.assertIsNone(rows["eps_current"].span)
        self.assertFalse(rows["insulation"].limits)
        self.assertEqual(self.data, original)
        d["mcu"]["bindings"]["inverter_current"] = None
        self.assertFalse(self.results(d)["inverter_current"].syncable)

    def test_power_failure_and_ac_pv_are_never_filled_with_zero(self):
        top = "ac_three"
        d = project.fresh(top)
        d["power"][top]["power_w"] = 1000
        d["power"][top]["pv_power_w"] = 3000
        spans, missing = review.power_spans(top, d["power"][top], error="测试工况不可解")
        rows = {r.route: r for r in review.assess(d, (spans, missing))}
        self.assertNotIn("boost_current_1", rows)
        self.assertEqual(rows["bus_voltage"].status, "warn")
        self.assertIsNone(rows["bus_voltage"].span)
        self.assertIn("测试工况不可解", " ".join(rows["bus_voltage"].reasons))
        self.assertIsNotNone(rows["grid_voltage"].span)

    def test_persistence_scope_legacy_and_validation(self):
        d = deepcopy(self.data)
        for bad in ((2, 1, "test"), (0, math.nan, "test"), (False, 1, "test"), (0, 1, "   ")):
            with self.assertRaises(ValueError):
                project.operating_bound(*bad)
        d["operating_bounds"] = {"dc_single": {"eps_current": project.operating_bound(-12, 12, "台架 A")}}
        project.select_topology(d, "ac_three")
        with TemporaryDirectory() as directory:
            f = Path(directory, "工况.json")
            project.write(f, d)
            after = project.read(f)
            self.assertEqual(after, d)
            project.select_topology(after, "dc_single")
            self.assertEqual(self.results(after)["eps_current"].span, (-12, 12))
        d["version"] = 2
        del d["operating_bounds"]
        d["channels"]["bus_voltage"]["values"]["adc_bits"] = "12"
        self.assertEqual(project.checked(d)["operating_bounds"], {})
        self.assertEqual(project.checked(d)["channels"]["bus_voltage"]["values"]["adc_bits"], 12)

    def test_focused_reports_keep_units_sources_and_numeric_cells(self):
        with TemporaryDirectory() as directory:
            d = deepcopy(self.data)
            d["operating_bounds"] = {"dc_single": {"eps_current": project.operating_bound(-12, 12, "EPS 负载算例")}}
            word, excel = [Path(directory, "联检" + suffix) for suffix in (".docx", ".xlsx")]
            report.write(d, word, (review.ROUTE,))
            report.write(d, excel, (review.ROUTE,))
            with ZipFile(word) as doc:
                xml = doc.read("word/document.xml").decode("utf-8")
                self.assertIn("EPS 负载算例", xml)
                self.assertIn("门限码距", xml)
            book = load_workbook(excel, read_only=True, data_only=True)
            try:
                rows = {r[0]: r for r in book[review.TITLE].values}
                self.assertAlmostEqual(rows["VG"][6], 230 * math.sqrt(2))
                self.assertEqual(rows["IEPS"][5:7], (-12, 12))
                self.assertIsNone(rows["TAIR"][5])
                self.assertIsInstance(rows["IINV"][11], int)
                self.assertNotIn("主功率参数", book.sheetnames)
            finally:
                book.close()
