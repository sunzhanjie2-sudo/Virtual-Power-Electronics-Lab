"""LCL probes in the dual-DSP lab. The charging reference is a closed-form RLC solution."""

import cmath
import math
import unittest

import numpy as np

from sampling import native_controller, project, prototype, loop_routes, signal_catalog
from sampling.bench_logic import Trial
from sampling.instruments import Probe, kind


def open_bridge(seconds):
    # Grid -> L2 -> Rd -> Cf at first contact. Vc(0)=0 and dVc/dt(0)=0.
    # L C Vc'' + R C Vc' + Vc = 230 sqrt(2) sin(w t + phi).
    inductance, cap, resistance = 250e-6, 4.7e-6, 2.2 + 0.0225
    decay = resistance / (2 * inductance)
    beta = math.sqrt(1 / (inductance * cap) - decay**2)
    w = 2 * math.pi * 50
    src = 230 * math.sqrt(2) * cmath.exp(1j * (w * 1.093 + math.pi / 6))
    forced = src / (1 - inductance * cap * w * w + 1j * w * resistance * cap)
    a = -forced.imag
    b = (-w * forced.real + decay * a) / beta
    s = complex(-decay, beta)
    v = forced * cmath.exp(1j * w * seconds)
    transient = complex(a, -b) * cmath.exp(s * seconds)
    # Meter is positive on export, opposite to capacitor charging current.
    return v.imag + transient.real, -cap * (w * v.real + (s * transient).real)


class LclSettings(unittest.TestCase):
    def test_individual_filter_values_required(self):
        for key, value in [("ac_l1_uh", 0), ("ac_l2_uh", 0), ("ac_cf_uf", 0), ("ac_rd_ohm", -1)]:
            p = project.fresh()
            p["power"]["dc_single"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                prototype.prepare(p, prototype.normalize({"scenario": "dsp_run"}))


@unittest.skipUnless(native_controller.plant_host(), "build C host first")
class LclMeter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run6 = Trial.solve(project.fresh(), {"scenario": "dsp_run", "duration": 2100})

    def y(self, k):
        return self.run6.signals[k][2]

    def test_grid_only_charging_agrees_with_exact_driven_rlc(self):
        y = self.y
        self.assertEqual(np.flatnonzero(y("grid_relay"))[0], 10930)
        self.assertEqual(np.flatnonzero(y("ac_enabled"))[0], 10940)
        window = slice(10931, 10940)
        vc, i2 = np.array([open_bridge(k * 1e-4) for k in range(1, 10)]).T
        np.testing.assert_allclose(y("cf_v")[window], vc, rtol=0, atol=0.13)
        np.testing.assert_allclose(y("grid_a")[window], i2, rtol=0, atol=0.032)
        np.testing.assert_array_equal(y("bridge_a")[window], 0.0)
        np.testing.assert_allclose(y("pin_iinv")[window], 1.65, atol=1e-12)
        np.testing.assert_allclose(y("cf_a")[window], -y("grid_a")[window])
        self.assertLess(y("grid_w")[10939], -1.0)
        self.assertEqual(y("l1_rms")[10939], 0.0)
        self.assertGreater(y("l2_rms")[10939], 0.0)

    def test_branch_currents_and_differential_measurements(self):
        y = self.y
        for k in signal_catalog.LCL_CURRENTS:
            self.assertEqual(kind(self.run6, k), "电流钳")
        for k in signal_catalog.LCL_VOLTAGES:
            self.assertEqual(kind(self.run6, k), "电压")
        self.assertEqual(loop_routes.trail("lcl"), ["home", "power", "grid", "lcl"])
        self.assertEqual(loop_routes.route("grid_a"), "lcl")
        self.assertEqual(loop_routes.route("bridge_a"), "IINV")
        self.assertEqual(set(loop_routes.tracked("lcl")), set(signal_catalog.LCL_PROBES))
        np.testing.assert_allclose(y("bridge_a"), y("cf_a") + y("grid_a"), atol=2e-13)
        np.testing.assert_allclose(y("rd_v"), 2.2 * y("cf_a"), atol=2e-12)
        np.testing.assert_allclose(y("grid_inst_w"), y("grid_v") * y("grid_a"), atol=2e-12)
        for dest, plus, minus in [
            ("cf_v", "lcl_v", "rd_v"),
            ("l1_v", "bridge_v", "lcl_v"),
            ("l2_v", "lcl_v", "inv_out_v"),
        ]:
            p = Probe(plus, minus).check(self.run6)
            np.testing.assert_allclose(p.measure(self.run6), y(dest), atol=2e-12)
        with self.assertRaises(ValueError):
            Probe("lcl_v", "grid_v").check(self.run6)
        # Values rounded to 4 decimals for the screenshot's exact time.
        np.testing.assert_allclose(
            [y(k)[12798] for k in signal_catalog.LCL_CURRENTS], [12.0050, 2.8021, 9.2029], atol=0.00005
        )

    def test_cf_changes_physical_state_and_adc(self):
        p = project.fresh()
        p["power"]["dc_single"]["ac_cf_uf"] = 9.4
        alt = Trial.solve(p, self.run6.cfg)
        # Doubling Cf doubles the 50 Hz component, not the PWM ripple. Project
        # ten line periods onto the fundamental, separately from true RMS.
        def fundamental(t):
            return abs(np.fft.rfft(t.signals["cf_a"][2][-2000:])[10])/1000
        self.assertGreater(fundamental(alt), 1.6 * fundamental(self.run6))
        self.assertGreater(alt.r["dsp"]["cf_rms_a"], self.run6.r["dsp"]["cf_rms_a"])
        self.assertGreater(
            np.count_nonzero(self.y("adc_iinv")[-500:] != alt.signals["adc_iinv"][2][-500:]), 10
        )
        self.assertGreater(alt.r["dsp"]["peak_line_a"], alt.r["dsp"]["peak_bridge_a"] + 5)
        self.assertTrue(alt.r["accepted"])

    def test_trip_removes_bridge_current_before_actual_grid_contact_opens(self):
        t = Trial.solve(project.fresh(), {"scenario": "trip", "dsp": {}, "duration": 1900})
        y = lambda k: t.signals[k][2]
        start = 18003
        end = start + 120
        self.assertEqual((y("grid_relay")[start], y("grid_relay")[end]), (1, 0))
        self.assertGreater(y("bridge_a")[start], 20.)
        self.assertAlmostEqual(y("bridge_v")[start], -y("bus_v")[start])
        np.testing.assert_array_equal(y("bridge_a")[start+1:], 0.0)
        self.assertGreater(np.max(abs(y("grid_a")[start:end])), 0.1)
        np.testing.assert_allclose(y("cf_a")[start+1:end], -y("grid_a")[start+1:end])
        np.testing.assert_array_equal(y("grid_a")[end:], 0.0)
        np.testing.assert_allclose(y("cf_v")[end:], y("cf_v")[end])
        np.testing.assert_allclose(y("l2_rms")[end + 410 :], 0.0, atol=1e-9)
        self.assertTrue(t.r["accepted"])
