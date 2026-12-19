"""Independent volt-second, timing, limit and cross-simulator checks of native PWM substeps."""

import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from sampling import project, native_controller, switch_record as sw
from sampling.bench_logic import Trial


def mean(x):
    return (x[1:] + x[:-1]) / 2


def ripple(record, key, start, end):
    x = record["time_us"]
    y = record[key]
    return np.ptp(np.r_[np.interp([start, end], x, y), y[(x >= start) & (x < end)]])


@unittest.skipUnless(native_controller.plant_host(), "build C host first")
class Substeps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trial = Trial.solve(project.fresh(), dict(scenario="dsp_run", duration=2100))
        cls.r = sw.read_window(cls.trial, 20033, 6)

    def test_lcl_volt_seconds_and_charge_at_all_edges(self):
        y = self.r
        self.assertEqual(set(y["state"]), {0.0, 1.0})
        h = np.diff(y["time_us"]) * 1e-6
        self.assertTrue(np.all((h > 0) & (h <= 2.000001e-6)))
        # Uab is piecewise constant at each substep, current and cap voltage
        # continuous. The independent loop and junction equations must hold.
        np.testing.assert_equal(y["bridge_v"], y["state"] * y["bus_v"])
        vx = mean(y["cap_v"]) + 2.2 * (mean(y["bridge_a"]) - mean(y["grid_a"]))
        np.testing.assert_allclose(
            600e-6 * np.diff(y["bridge_a"]),
            h * (y["bridge_v"][:-1] - vx - 0.0225 * mean(y["bridge_a"])),
            atol=1e-13,
        )
        np.testing.assert_allclose(
            250e-6 * np.diff(y["grid_a"]),
            h * (vx - mean(y["grid_v"]) - 0.0225 * mean(y["grid_a"])),
            atol=1e-10,
        )
        np.testing.assert_allclose(4.7e-6 * np.diff(y["cap_v"]), h * mean(y["cf_a"]), atol=1e-13)

    def test_reference_lcl_pwm_period_and_frequency_sweep(self):
        # LTspice, 20 ns max step. Independent LCL deck from the same terminal
        # excitation and ICs. One timer cycle 2003.275 .. 2003.316666667 ms.
        a = 2003275.0
        for key, ref in [("bridge_a", 5.0793721), ("grid_a", 0.2888021), ("cf_a", 5.1722162)]:
            self.assertAlmostEqual(ripple(self.r, key, a, a + 1000 / 24), ref, delta=0.004)
        alt = project.fresh()
        alt["power"]["dc_single"]["ac_fs_khz"] = 48
        t = Trial.solve(alt, self.trial.cfg)
        self.assertTrue(t.r["accepted"])
        r = sw.read_window(t, 20033, 5)
        p = ripple(r, "bridge_a", a + 1000 / 48, a + 1000 / 24)
        self.assertAlmostEqual(p, 2.518, delta=0.008)

    def test_adc_uses_filtered_input_at_aperture_not_display_tick(self):
        y = self.r
        at = np.flatnonzero(y["capture"])
        self.assertEqual(len(at), 12)
        np.testing.assert_allclose(y["time_us"][at] % 100.0, 7.25, atol=1e-8)
        np.testing.assert_allclose(y["hold_iinv"][at], y["pin_iinv"][at], atol=1e-13)
        np.testing.assert_array_equal(y["hold_iinv"][at + 1], y["pin_iinv"][at])
        j = np.searchsorted(y["time_us"], y["time_us"][at] + 45.0 - 7.25)
        np.testing.assert_array_equal(
            y["adc_iinv"][j], np.rint(y["pin_iinv"][at] / self.trial.r["inputs"]["lsb"])
        )
        self.assertGreater(np.ptp(y["bridge_a"]), 5.0)
        # Do not fold the changing 50 Hz component over 1.2 ms into a single-cycle p-p.
        self.assertAlmostEqual(
            ripple(y, "pin_iinv", 2003275.0, 2003275.0 + 1000 / 24), 0.013307, delta=0.0001
        )

    def test_overview_covers_each_recorded_extremum(self):
        y = self.r
        x = y["time_us"]
        for n, k in enumerate(sw.PEAKS):
            name = {"pv1_a": "ib1", "pv2_a": "ib2", "pv1_input_v": "vpv1", "pv2_input_v": "vpv2"}.get(
                k, k
            )
            for i in range(20027, 20038):
                sl = (x >= 100 * i) & (x < 100 * (i + 1))
                a, b = self.trial.peaks[i, :, n]
                self.assertTrue(np.all((y[name][sl] >= a - 1e-9) & (y[name][sl] <= b + 1e-9)), name)
        self.assertGreater(self.trial.peaks[20033, 1, 0] - self.trial.peaks[20033, 0, 0], 5.0)

    def test_separate_interleaved_legs_and_boost_diode(self):
        y = self.r
        p = self.trial.r["inputs"]
        h = np.diff(y["time_us"]) * 1e-6
        np.testing.assert_allclose(y["leg1"] + y["leg2"], y["branch_a"], atol=1e-12)
        for i in (1, 2):
            leg = y[f"leg{i}"]
            pole = y[f"high{i}"]
            self.assertEqual(set(pole), {0.0, 1.0})
            np.testing.assert_allclose(
                2 * p["inductance"] * np.diff(leg),
                h * (200.0 - pole[:-1] * y["bus_v"][:-1] - 2 * p["resistance"] * mean(leg)),
                atol=1e-13,
            )
            ib = y[f"ib{i}"]
            high = y[f"gate{i}"]
            self.assertEqual(set(high), {0.0, 1.0})
            np.testing.assert_allclose(
                p["pv_l"] * np.diff(ib),
                h * (y[f"vpv{i}"][:-1] - (1 - high[:-1]) * y["bus_v"][:-1] - p["pv_r"] * mean(ib)),
                atol=1e-13,
            )
        self.assertLess(np.ptp(y["branch_a"]), np.ptp(y["leg1"]) * 0.4)
        self.assertTrue(np.any(y["gate1"] != y["gate2"]))

    def test_real_blank_intervals_and_trip_decay(self):
        t = Trial.solve(
            project.fresh(),
            dict(scenario="trip", dsp={"inv_dead_ns": 250, "gate_ns": 160}, duration=1900),
        )
        y = sw.read_window(t, 18003, 5)
        x = y["time_us"]
        blank = y["state"] == 3.0
        enter = np.flatnonzero(np.diff(blank.astype(int)) == 1) + 1
        leave = np.flatnonzero(np.diff(blank.astype(int)) == -1) + 1
        self.assertGreater(len(enter), 5)
        for k in enter[:-1]:
            self.assertAlmostEqual(x[leave[leave > k][0]] - x[k], 0.25, places=6)
        after = x >= 1800300
        self.assertTrue((y["state"][after] == 2).all())
        self.assertTrue((y["high1"][after] == 0).all())
        for key in ("bridge_a", "branch_a", "ib1"):
            z = y[key][after]
            self.assertGreater(z[0], 1.0)
            self.assertEqual(z[-1], 0.0)
            self.assertTrue((np.diff(z) <= 1e-8).all())

    def test_replay_guards_and_lossless_export(self):
        with patch.object(native_controller, "plant_digest", return_value="changed"):
            with self.assertRaisesRegex(ValueError, "固件"):
                sw.read_window(self.trial, 20033)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "events.csv"
            sw.export(path, self.r)
            data = np.loadtxt(path, skiprows=1, delimiter=",", encoding="utf-8-sig")
            np.testing.assert_allclose(data[:, 0], self.r["time_us"], rtol=0, atol=1e-7)
            self.assertEqual(data.shape[1], len(self.r))
