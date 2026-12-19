"""Power-up, energy balance and interlock regression for the C supervisory model."""

import json
import math
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import numpy as np

from sampling import project, prototype as vp, prototype_report, study_batch, native_controller


class PrototypeConfigTests(unittest.TestCase):
    def test_configuration_and_compatibility(self):
        d = project.fresh()
        self.assertNotIn("prototype", project.checked(d))
        cfg = vp.normalize(dict(scenario="manual", events=[{"ms": 0.1, "action": "on"}]))
        self.assertEqual(project.checked({**d, "prototype": cfg})["prototype"], cfg)
        for bad in [
            dict(duration=100.02),
            dict(pre_ms=5.1),
            dict(scenario="missing"),
            dict(bleed=float("nan")),
            dict(events=[dict(action="reset", ms=1.01)]),
            dict(events=[dict(action="bogus", ms=2)]),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                vp.normalize(bad)
        d["power"]["dc_single"]["battery_topology"] = 1
        with self.assertRaisesRegex(ValueError, "HERIC"):
            vp.prepare(d, cfg)

    def test_input_coupling(self):
        d = project.fresh()
        d["power"]["dc_single"]["bus_cap_uf"] = 3300
        d["channels"]["bus_voltage"]["values"]["threshold_high"] = 460
        spec = vp.prepare(d, vp.normalize())
        self.assertAlmostEqual(spec["capacitance"], 0.0033)
        self.assertEqual(spec["overvolt"], 460)
        self.assertGreater(spec["ready_us"], spec["capture_us"])


@unittest.skipUnless(native_controller.plant_host(), "build C hosts before running integration tests")
class PrototypePlantTests(unittest.TestCase):
    def test_scenarios(self):
        for name, (_, _, reason, terminal) in vp.SCENARIOS.items():
            with self.subTest(name=name):
                a, r = vp.simulate(project.fresh(), dict(scenario=name))
                if name == "manual":
                    self.assertIsNone(r["accepted"])
                    self.assertTrue(np.all(a[:, 1] == 0))
                else:
                    self.assertTrue(r["accepted"], r["checks"])
                    self.assertEqual(int(a[-1, 1]), terminal)
                    self.assertEqual(r["metrics"]["reason"], vp.FAULTS[reason])
        self.assertFalse(vp.simulate(project.fresh(), {"duration": 100})[1]["accepted"])

    def test_rc_solution_and_joule_loss(self):
        a, r = vp.simulate(project.fresh())
        self.assertEqual(a[0, 4], 0.0)
        self.assertEqual(a[1070, 12:14].tolist(), [1, 0])
        self.assertEqual(a[1190, 12:14].tolist(), [1, 1])
        self.assertAlmostEqual(a[1190, 7], 200 / 47)
        g = 1 / 47 + 1 / 2000
        expected = (200 / 47) / g * (1 - math.exp(-0.231 * g / 0.00272))
        self.assertAlmostEqual(a[3500, 4], expected, places=8)
        watts = a[1190:3501, 7] ** 2 * 47
        joules = (watts.sum() - (watts[0] + watts[-1]) / 2) * 0.0001
        self.assertAlmostEqual(a[3500, 8], joules, delta=2e-5)
        off = round(r["metrics"]["gate_off_ms"] * 10)
        self.assertAlmostEqual(
            a[-1, 4], a[off, 4] * math.exp(-(4000 - off / 10) * 0.001 / (2000 * 0.00272)), places=7
        )

    def test_short_trip_is_latched_ahead_of_slow_task(self):
        a, r = vp.simulate(
            project.fresh(), dict(scenario="trip", events=[dict(ms=1800.4, action="trip_clear")])
        )
        m = r["metrics"]
        self.assertEqual(
            (m["gate_off_ms"], m["first_fault_ms"], m["relay_open_ms"]), (1800.3, 1801.0, 1812.3)
        )
        self.assertEqual(int(a[18003, 14]) & 192, 0)
        self.assertTrue(int(a[18003, 13]) & 4)
        self.assertEqual(a[-1, 1], 13)

    def test_reset_requires_clear_stable_and_separate_restart(self):
        seq = [
            (20, "on"),
            (1800.3, "trip"),
            (1810, "reset"),
            (1900, "trip_clear"),
            (1910, "reset"),
            (1930, "start"),
            (2020, "reset"),
            (2050, "start"),
        ]
        a, r = vp.simulate(
            project.fresh(), dict(scenario="manual", events=[dict(ms=t, action=act) for t, act in seq])
        )
        self.assertEqual(a[20199, 1], 13)
        self.assertEqual(a[20499, 1], 12)
        self.assertEqual(a[-1, 1], 10)
        self.assertGreater(a[20200, 4], 300)
        self.assertEqual(sum(e["kind"] == "联锁" for e in r["events"]), 2)

    def test_power_deficit_trips_using_adc(self):
        a, r = vp.simulate(project.fresh(), dict(scenario="undervoltage"))
        self.assertEqual(r["metrics"]["first_fault_ms"], 1831.0)
        self.assertGreater(a[18300, 5], 0.82 * 420)
        self.assertLess(a[18310, 5], 0.82 * 420)
        self.assertAlmostEqual(a[18000, 9], 8.75)
        # Independent interval energy balance, including the discharge resistor.
        loss = 0.5 * 0.00272 * (a[18000, 4] ** 2 - a[18310, 4] ** 2)
        deficit = 0.031 * (6000 / 0.98 - 200 * 8.75 * 0.96 - 2000 * 0.97)
        bleed = 0.0001 * (a[18000:18310, 4] ** 2 / 2000).sum()
        self.assertAlmostEqual(loss, deficit + bleed, delta=0.002)

    def test_reverse_power(self):
        d = project.fresh()
        d["power"]["dc_single"].update(power_w=-6000, pv_power_w=0)
        a, r = vp.simulate(d, dict(scenario="run"))
        self.assertTrue(r["accepted"])
        self.assertAlmostEqual(a[-1, 10], -6000, delta=1)
        self.assertLess(a[-1, 9], 0)

    def test_export_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = project.fresh()
            a, r = vp.simulate(d, dict(scenario="recovery"))
            folder = Path(tmp)
            prototype_report.write(folder / "run.zip", d, a, r)
            with ZipFile(folder / "run.zip") as z:
                self.assertIsNone(z.testzip())
                self.assertEqual(len(z.read("waveforms.csv").splitlines()), 40002)
                self.assertIn("source/pcs_sequence.h", z.namelist())
                z.extractall(folder)
            self.assertNotIn("prototype", d)
            self.assertEqual(study_batch.execute(folder / "plan.json", folder / "out.json"), 0)
            out = json.loads((folder / "out.json").read_text("utf-8-sig"))
            self.assertEqual(out["cases"][0]["result"], r)
