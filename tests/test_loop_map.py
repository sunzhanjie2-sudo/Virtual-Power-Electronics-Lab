"""Validate the route tree, the exact input image, and the delayed PWM host."""

import unittest
import numpy as np
from sampling import prototype, native_controller, project, signal_catalog as catalog, loop_routes as rt
from sampling.bench_logic import Trial


class RouteTests(unittest.TestCase):
    def test_nested_pages_cover_each_physical_channel_once(self):
        codes = [code for _, group in rt.BANKS.values() for code in group]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertEqual(set(codes), set(rt.POINTS))
        self.assertEqual(len(codes), 23)
        self.assertEqual(rt.trail("IBAT"), ["home", "sense", "dc", "IBAT"])
        self.assertEqual(rt.trail("bdc"), ["home", "driver", "bdc"])
        for page in rt.TITLES:
            path = rt.trail(page)
            self.assertEqual(path[0], "home")
            self.assertEqual(len(path), len(set(path)))

    def test_drive_limits_in_clock_units_and_backward_compatibility(self):
        data = project.fresh()
        for key in ("gate_ns", "bdc_dead_ns", "inv_dead_ns"):
            cfg = prototype.normalize({"scenario": "dsp_run"})
            self.assertEqual(cfg["dsp"][key], 0)
            for bad in (-0.1, float("nan"), True):
                with self.assertRaises(ValueError):
                    prototype.normalize({"scenario": "dsp_run", "dsp": {key: bad}})
        data["power"]["dc_single"]["dc_fs_khz"] = 125
        with self.assertRaisesRegex(ValueError, "死区"):
            prototype.prepare(
                data, prototype.normalize({"scenario": "dsp_run", "dsp": {"bdc_dead_ns": 4000}})
            )

    def test_port_matches_the_configured_adc_slot(self):
        data = project.fresh()
        pins = {}
        cfg = prototype.normalize({"scenario": "dsp_run"})
        prototype.prepare(data, cfg, pins=pins)
        self.assertEqual(set(catalog.PATHS), set(pins))
        for k, (route, p) in rt.POINTS.items():
            self.assertEqual(k, p.code)
            if k in pins:
                self.assertEqual(pins[k]["pin"], data["mcu"]["bindings"][route]["pin"])


@unittest.skipUnless(native_controller.plant_host(), "build C host first")
class ControllerTests(unittest.TestCase):
    def test_each_closed_loop_reaches_the_recorded_ports(self):
        t = Trial.solve(project.fresh(), {"scenario": "dsp_run"})
        for code in catalog.PATHS:
            keys = rt.tracked(code)
            self.assertEqual(keys[:5], catalog.PATHS[code][1:])
            self.assertEqual(len(set(keys)), 8)
            self.assertTrue(set(keys).issubset(t.signals))
            pin = t.r["mcu"]["pins"][code]["pin"]
            self.assertIn(pin, rt.caption(t, code))
        self.assertTrue(set(rt.tracked("relay")).issubset(t.signals))
        for leg in rt.DRIVES:
            self.assertTrue(set(rt.driver_keys(leg)).issubset(t.signals))
        self.assertEqual(rt.route("pin_ibat"), "IBAT")
        self.assertEqual(rt.route("inv_eff_duty"), "IINV")

    def test_dead_time_bias_from_independent_time_ratio(self):
        a = Trial.solve(
            project.fresh(), {"scenario": "dsp_run", "dsp": {"bdc_dead_ns": 40, "inv_dead_ns": 250}}
        )
        self.assertEqual(a.r["metrics"]["terminal"], "正常运行")
        y = lambda k: a.signals[k][2]
        # 40 ns / 25 us gives +0.16 percentage points for positive current.
        # 250 ns / (1/24 kHz) gives -0.60 percentage points for positive AC current.
        for leg, current, expected in [("bdc", "branch_a", 0.16), ("inv", "bridge_a", -0.6)]:
            duty = y(leg + "_duty")
            ok = (duty > 1) & (duty < 99) & (np.abs(y(current)) > 0.2)
            self.assertGreater(ok.sum(), 200)
            if leg == "inv":
                self.assertTrue((y(current)[ok] < 0).any())
            delta = y(leg + "_eff_duty")[ok] - duty[ok]
            np.testing.assert_allclose(delta, np.sign(y(current)[ok]) * expected, atol=1e-9)

    def test_large_bdc_bias_times_out_during_bus_rise(self):
        trial = Trial.solve(project.fresh(), {"scenario": "dsp_run", "dsp": {"bdc_dead_ns": 2000}})
        result = trial.r["metrics"]
        self.assertEqual(result["reason"], "母线建立超时")
        self.assertEqual(result["first_fault_ms"], 1387.0)
        self.assertLess(result["peak_bus_v"], 410)

    def test_delay_changes_plant_and_trip_clears_all_drives(self):
        p = project.fresh()
        a = Trial.solve(p, {"scenario": "trip", "dsp": {}})
        b = Trial.solve(p, {"scenario": "trip", "dsp": {"gate_ns": 160}})
        self.assertAlmostEqual(b.r["inputs"]["gate_delay_us"], 0.16)
        self.assertNotAlmostEqual(
            a.signals["branch_a"][2][14440], b.signals["branch_a"][2][14440], places=4
        )
        for leg in rt.DRIVES:
            x = b.signals[leg + "_eff_duty"][2]
            self.assertTrue(np.isfinite(x[18002]))
            self.assertFalse(np.isfinite(x[18003:]).any())
        self.assertEqual(b.signals["trip"][2][18003], 1)
        self.assertEqual(b.signals["ac_request"][2][18003], 1)

    def test_physical_capacitor_changes_the_cutoff(self):
        p = project.fresh()
        cfg = prototype.normalize({"scenario": "dsp_run"})
        first = prototype.prepare(p, cfg)
        p["channels"]["bdc_current"]["values"]["feedback_cap_nf"] = 2
        other = prototype.prepare(p, cfg)
        self.assertAlmostEqual(other["i_gain"], first["i_gain"])
        self.assertTrue(0.49 < other["i_cutoff"] / first["i_cutoff"] < 0.51)
