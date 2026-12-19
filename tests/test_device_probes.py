"""Independent topology, timing and capacitor-charge checks of the virtual probes."""

import unittest
import numpy as np

from sampling import project, native_controller, scope_data, signal_catalog as catalog
from sampling import switch_record as sw
from sampling.bench_logic import Trial
from sampling.instruments import LOGIC, Probe, Rack, Trigger, DIVS, stats


def solve(n, **dsp):
    data = project.fresh()
    data["power"]["dc_single"]["phases"] = n
    return Trial.solve(data, dict(scenario="dsp_run", duration=2100, dsp=dsp))


@unittest.skipUnless(native_controller.plant_host(), "build C host first")
class PowerTaps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = solve(2)
        cls.e = scope_data.Events.load(cls.t, 20033)

    def test_each_phase_and_gate_has_its_own_signal(self):
        for n in range(1, 5):
            t = self.t if n == 2 else solve(n)
            self.assertTrue(t.r["accepted"])
            items = catalog.entries(t)
            gates = [key for key in catalog.DRIVE_PINS.values() if key in items]
            self.assertEqual(len(gates), 8 + 2 * n)
            pod = catalog.drive_pod(t.signals)
            self.assertEqual(pod[: len(gates)], gates)
            self.assertEqual(len(set(pod)), len(LOGIC))
            rack = Rack()
            rack.attach(t)
            setup = rack.setup(Trigger(), DIVS.index(0.2), pod)
            self.assertEqual(rack.restore(setup)[2], pod)
            ev = scope_data.Events.load(t, 20033)
            raw = sw.read_window(t, 20033, 80)
            for j in range(1, n + 1):
                self.assertTrue(items[f"bdc{j}_a"].matches(f"Ldc{j}"))
                np.testing.assert_equal(ev.signals[f"bdc{j}_a"], raw[f"leg{j}"])
                np.testing.assert_equal(ev.signals[f"bdc{j}_gate"], raw[f"pole{j}"] == 1)
                np.testing.assert_equal(ev.signals[f"bdc{j}_low_gate"], raw[f"pole{j}"] == 0)
            for j in range(n + 1, 5):
                for suffix in ("a", "gate", "low_gate"):
                    self.assertNotIn(f"bdc{j}_{suffix}", items)
            np.testing.assert_allclose(
                sum(ev.signals[f"bdc{j}_a"] for j in range(1, n + 1)), raw["branch_a"], atol=1e-11
            )
            for key in gates:
                self.assertEqual(set(ev.signals[key]), {0.0, 1.0})
                self.assertTrue(np.isin(t.signals[key][2], [0.0, 1.0]).all())
                self.assertTrue(np.all(t.signals[key][2][:100] == 0.0))
            self.assertAlmostEqual(
                t.signals["cap_rms"][2][20033], [19.618, 16.659, 16.580, 16.381][n - 1], delta=0.002
            )

    def test_bridge_both_half_cycles_and_boost_diode(self):
        ev = self.e
        raw = sw.read_window(self.t, 20033, 80)
        state = raw["state"]
        self.assertTrue({-1, 0, 1}.issubset(state))
        for j, target in enumerate((1, -1, -1, 1, 0, 0), 1):
            np.testing.assert_equal(ev.signals[f"qh{j}_gate"], state == target)
        for j in (1, 2):
            diode = ev.signals[f"pv{j}_diode_a"]
            np.testing.assert_equal(diode, np.where(raw[f"boost{j}"] == 1, 0, raw[f"ib{j}"]))
            self.assertGreater(np.max(raw[f"ib{j}"] - diode), 1.0)

    def test_capacitor_charge_voltage_and_rms(self):
        t, e = self.t, self.e
        lo, hi = 19953, 20113
        x = e.signals
        amps = x["cap_a"]
        dt = np.diff(e.ticks, append=hi) * 1.0e-4
        # Default dc link is 2720 µF. Compare every charge integral with
        # the overview voltage and the independently accumulated C moments.
        v = t.signals["bus_v"][2]
        first = np.flatnonzero(np.diff(np.floor(e.ticks), prepend=-1))
        q = np.add.reduceat(amps * dt, first)
        np.testing.assert_allclose(q, 0.00272 * np.diff(v[lo : hi + 1]), atol=1.0e-12)
        np.testing.assert_allclose(q * 1.0e4, t.signals["cap_a"][2][lo:hi], atol=1.0e-8)
        check = sw.capacitor_stats(t, lo, hi)
        self.assertAlmostEqual(check["rms"], np.sqrt(np.sum(amps**2 * dt) / dt.sum()), places=7)
        self.assertAlmostEqual(check["low"], min(amps), places=6)
        self.assertAlmostEqual(check["high"], max(amps), places=6)
        self.assertAlmostEqual(check["mean"], q.sum() / dt.sum(), places=7)
        self.assertGreater(check["rms"], np.std(t.signals["cap_a"][2][lo:hi]))
        dc = (0.5 * (v[19833] + v[20033]) + v[19834:20033].sum()) / 200
        self.assertAlmostEqual(t.signals["bus_ripple_v"][2][20033], v[20033] - dc, places=8)
        self.assertAlmostEqual(
            sw.capacitor_stats(t, 19833, 20033)["rms"], t.signals["cap_rms"][2][20033], places=7
        )
        for k in ("cap_a", "bus_ripple_v"):
            p = Probe(k)
            ticks, channels = e.window([(0, p)], 19954, 20111)
            self.assertTrue(np.isfinite(channels[0][2]).all())
            self.assertEqual(e.stepped(p), k == "cap_a")
            self.assertGreater(
                stats(channels[0][2], ticks, native=True, stepped=e.stepped(p))["pp"], 10.0
            )

    def test_deadtime_and_trip_are_all_off_not_complements(self):
        d = project.fresh()
        cfg = dict(
            scenario="trip", duration=1900, dsp=dict(inv_dead_ns=250, gate_ns=160, bdc_dead_ns=100)
        )
        t = Trial.solve(d, cfg)
        y = sw.read_window(t, 18003, 5, scope=True)
        r = sw.read_window(t, 18003, 5)
        before = r["time_us"] < 1800300
        for j in (1, 2):
            a, b = y[f"bdc{j}_gate"], y[f"bdc{j}_low_gate"]
            self.assertTrue(np.all(a + b <= 1))
            blank = (r[f"pole{j}"] == 3) & before
            self.assertTrue(blank.any())
            self.assertTrue(((a + b)[blank] == 0).all())
        ac = np.array([y[f"qh{j}_gate"] for j in range(1, 7)])
        blank = (r["state"] == 3) & before
        self.assertTrue(blank.any())
        self.assertFalse(ac[:, blank].any())
        for k in catalog.DRIVE_PINS.values():
            if k in y:
                self.assertFalse(y[k][~before].any(), k)
        self.assertGreater(np.max(np.abs(y["bridge_a"][~before])), 0.0)
