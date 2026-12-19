"""End-to-end scope checks against the native recorder, without Tk."""
import csv
from pathlib import Path
import tempfile
import unittest

import numpy as np

from sampling import native_controller, project, signal_catalog as catalog
from sampling.bench_logic import Trial


@unittest.skipUnless(native_controller.plant_host(), "build C host first")
class ScopeSignals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tr = Trial.solve(project.fresh(), {"scenario": "dsp_run"})

    def y(self, key):
        return self.tr.signals[key][2]

    def test_each_signal_has_one_home_and_quick_mode_only_offers_real_data(self):
        keys = [k for group in catalog.CATEGORY.values() for row in group.values() for k in row]
        self.assertEqual(len(keys), len(set(keys)))
        absent = {"bdc3_a", "bdc4_a", "bdc3_gate", "bdc4_gate", "bdc3_low_gate", "bdc4_low_gate"}
        self.assertEqual(set(keys) - absent, set(self.tr.signals))
        self.assertEqual(len(catalog.CATEGORY), 10)
        self.assertEqual(len(catalog.entries(self.tr)), 154)
        for stage in ("bdc","inv","pv1","pv2"):
            np.testing.assert_allclose(self.y(stage+"_eff_duty"),self.y(stage+"_duty"),equal_nan=True)
        for combo in catalog.QUICK.values():
            self.assertLessEqual(len(combo), catalog.MAX_LANES)
            self.assertFalse(set(combo) - set(keys))
        for cfg in ({}, {"mcu": {}}):
            fast = Trial.solve(project.fresh(), cfg)
            self.assertEqual(set(catalog.entries(fast)), set(fast.signals))
            self.assertNotIn("grid_v", fast.signals)
            self.assertNotIn("adc_iinv", fast.signals)
            self.assertEqual(catalog.path_keys("VBUS", fast.signals),
                             ("bus_v", "pin_v", "code", "vbus_feedback"))

    def test_search_and_units_follow_physical_paths(self):
        records = catalog.entries(self.tr)
        for word in ("逆变电流", "逆变电感电流", "i_inv", "IINV", "RSH_INV"):
            self.assertEqual([k for k,s in records.items() if s.matches(word)],
                             ["bridge_a", "pin_iinv", "hold_iinv", "adc_iinv", "i_read"])
        for word in ("电网电流","并网电流","Igrid","网侧电流","iL2"):
            self.assertEqual([k for k,s in records.items() if s.matches(word)], ["grid_a"])
        self.assertFalse(records["grid_a"].channel)
        self.assertFalse(records["cf_a"].channel)
        pin = self.tr.r["mcu"]["pins"]["IINV"]["pin"]
        self.assertTrue(records["adc_iinv"].matches(pin + " 原码"))
        self.assertIn("辅", records["pin_ileak"].source)
        for code in catalog.PATHS:
            path = catalog.path_keys(code, self.tr.signals)
            self.assertEqual(len(path), 5)
            self.assertTrue(all(records[k].channel == code for k in path))
            unit = "V" if code.startswith("V") else "mA" if code == "ILEAK" else "A"
            self.assertEqual([records[k].unit for k in path], [unit, "V", "V", "码", unit])

    def test_nine_adc_paths_and_independent_engineering_conversion(self):
        p = self.tr.r["inputs"]
        for ch, (_, _, _, hold, raw, read) in catalog.PATHS.items():
            with self.subTest(channel=ch):
                u, n, y = map(self.y, (hold, raw, read))
                valid = np.isfinite(n)
                self.assertTrue(valid.any() and not valid[0])
                np.testing.assert_array_equal(np.isfinite(u), valid)
                np.testing.assert_array_equal(np.isfinite(y), valid)
                lsb = p["aux_lsb"] if ch == "ILEAK" else p["lsb"]
                high = p["aux_max"] if ch == "ILEAK" else p["maxcode"]
                expected = np.clip(np.rint(u[valid] / lsb), 0, high)
                np.testing.assert_array_equal(n[valid], expected)
                gain, zero = {"VBUS": ("gain", "offset"), "IBAT": ("i_gain", "i_zero")}.get(
                    ch, (ch + "_gain", ch + "_offset"))
                amps_or_volts = (n[valid] * lsb - p[zero]) / p[gain]
                np.testing.assert_allclose(y[valid], amps_or_volts * (1000 if ch == "ILEAK" else 1),
                                           rtol=1e-10, atol=1e-10)
        # The held sample cannot be reconstructed by copying the live pin or the quantized code.
        self.assertGreater(np.nanmax(np.abs(self.y("pin_iinv") - self.y("hold_iinv"))), 1e-3)
        self.assertGreater(np.nanmax(np.abs(self.y("hold_iinv") - self.y("adc_iinv")*p["lsb"])), 1e-5)
        np.testing.assert_allclose(self.y("branch_a") + self.y("pre_a"), self.y("ibat_total"))

    def test_digital_command_feedback_and_pwm_are_distinct(self):
        records = catalog.entries(self.tr)
        for key in ("kpre", "bat_relay", "grid_relay"):
            self.assertEqual(records[key].group, "数字 IO 输入")
            self.assertEqual(records[key + "_cmd"].group, "数字 IO 输出")
            self.assertTrue(np.any(self.y(key) != self.y(key + "_cmd")))
        for channel, cmp, top in [("bdc","active_cmp","top"), ("inv","inv_cmp","inv_top"),
                                  ("pv1","pv1_cmp","pv_top"), ("pv2","pv2_cmp","pv_top")]:
            duty = self.y(channel + "_duty")
            self.assertTrue(np.isnan(duty[0]) and np.isfinite(duty).any())
            np.testing.assert_allclose(duty, self.y(cmp) * 100 / self.tr.r["inputs"][top])
            self.assertTrue(0 <= np.nanmin(duty) <= np.nanmax(duty) <= 100)

    def test_selected_csv_uses_full_resolution_blank_for_invalid_conversions(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "scope.csv"
            keys = catalog.path_keys("IINV", self.tr.signals)
            catalog.export_csv(path, self.tr, keys)
            with path.open(encoding="utf-8-sig", newline="") as f:
                reader = csv.reader(f)
                self.assertEqual([s.split("[")[-1][:-1] for s in next(reader)[1:]], list(keys))
                first = next(reader)
                self.assertEqual(first[3:], ["", "", ""])
                for i,row in enumerate(reader, 1):
                    if i == 14440:
                        self.assertEqual(float(row[0]), 1444)
                        np.testing.assert_allclose(list(map(float, row[1:])), [self.y(k)[i] for k in keys])
                self.assertEqual(i, self.tr.stop)
            with self.assertRaises(ValueError):
                catalog.export_csv(path, self.tr, [])
