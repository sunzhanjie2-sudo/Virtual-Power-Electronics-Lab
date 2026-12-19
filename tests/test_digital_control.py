import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from zipfile import ZipFile

import numpy as np

from sampling import adc_scan, digital_control as dc, project, report

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "示例" / "数字闭环控制" / "HERIC_6kW_同步电流环.json"


class EventClockTests(unittest.TestCase):
    def test_strict_shadow_deadline_and_same_tick_order(self):
        # 20 kHz carrier with ZERO at 50 µs. EOC at 8 µs.
        def first(execution):
            return dc._schedule(10000, 20000, 0, 0, 7, 8, execution, .0003)[0][0]
        early, tie, late = [first(t) for t in (41.999, 42., 42.001)]
        self.assertEqual([e.load / dc.PS_PER_US for e in (early, tie, late)], [50, 100, 100])
        self.assertEqual([e.late for e in (early, tie, late)], [False, True, True])

    def test_busy_irq_drops_and_boundary_release(self):
        def statuses(execution):
            events, _ = dc._schedule(10000, 20000, 0, 0, 7, 8, execution, .0008)
            return [e.status == "忙丢样" for e in events]
        self.assertEqual(statuses(100), [False]*8)
        self.assertEqual(statuses(101), [False, True]*4)

    def test_multiple_writes_and_unobserved_last_load(self):
        samples, active = dc._schedule(40000, 10000, 0, 0, 2, 3, 2, .00016)
        self.assertEqual([e.status for e in samples[:4]], ["被覆盖"]*3 + ["已装载"])
        self.assertIs(active[100*dc.PS_PER_US], samples[3])
        self.assertIsNone(samples[-1].load)


class DigitalPlantTests(unittest.TestCase):
    def test_lossless_lcl_matches_analytic_step(self):
        # Equal inductors: i1+i2 = U*t/L, vC = U*(1-cos(w0*t))/2.
        l, c, u = .001, 10e-6, 40.
        plant = dc._Plant(dict(ac_l1_uh=l*1e6, ac_l2_uh=l*1e6, ac_copper_mohm=0, ac_cf_uf=c*1e6,
                               ac_rd_ohm=0, grid_hz=50, grid_v=0),
                          SimpleNamespace(slow_tau=0, fast_tau=0, rc_tau=0, zero_tau=0))
        plant.state[3] = u
        w = math.sqrt(2/(l*c))
        for t in (7e-6, 55e-6, 222e-6):
            plant.advance(round(t*dc.PS))
            i1, vc, i2 = plant.state[:3]
            self.assertAlmostEqual(i1+i2, u*t/l, places=9)
            self.assertAlmostEqual(vc, u*(1-math.cos(w*t))/2, places=9)
            self.assertAlmostEqual(i1-i2, c*u*w*math.sin(w*t)/2, places=9)

    def test_synchronised_6kw_and_independent_reference(self):
        run = dc.simulate(project.read(DEMO))
        m, i = run["metrics"], run["info"]
        self.assertEqual((i["rank"], i["bits"], i["sample_hz"]), (1, 12, 24000))
        self.assertEqual(dc.event_row(run["events"][0])[:3], (3, 3.625, 6.625))
        self.assertAlmostEqual(m["delay_max_us"], 1e6/24000 - 3, places=5)
        self.assertEqual((m["late"], m["dropped"], m["samples"]), (0, 0, 2880))
        grid_i = np.array(run["wave"]["grid_a"][-385:-1])
        self.assertAlmostEqual(math.sqrt(np.mean(grid_i**2)), 6000/230, delta=.15)
        self.assertLess(abs(m["grid_w"] - 6000), 12)
        self.assertLess(m["tracking_rms_a"], .6)
        self.assertIsNone(run["wave"]["feedback_a"][0])

    def test_computation_delay_changes_real_transient_and_duty(self):
        data = project.read(DEMO)
        fast = dc.simulate(data)
        slow = dc.simulate(data, {"extra_us": 38.})
        f, s = fast["metrics"], slow["metrics"]
        self.assertAlmostEqual(s["delay_max_us"] - f["delay_max_us"], 1e6/24000, places=5)
        self.assertEqual((s["late"], s["dropped"]), (2880, 0))
        self.assertGreater(s["step_rms_a"], f["step_rms_a"] + 1.)
        self.assertNotEqual(fast["wave"]["duty_pct"], slow["wave"]["duty_pct"])
        self.assertEqual(sum(e.load is not None for e in slow["events"]), s["applied"])

    def test_mcu_resolution_quantizes_feedback_and_compare(self):
        data = project.read(DEMO)
        data["mcu"]["devices"]["main"]["adc_bits"] = 8
        run = dc.simulate(data, {"pwm_counts": 11, "limit_pct": 80.})
        codes = [e.code for e in run["events"]]
        self.assertTrue(0 <= min(codes) < max(codes) <= 255)
        self.assertAlmostEqual(run["info"]["lsb_a"], 3.3/256/.03)
        self.assertTrue(any(abs(e.compare) == 8 for e in run["events"] if e.compare is not None))
        self.assertTrue(all(abs(d*11/100 - round(d*11/100)) < 1e-10 for d in run["wave"]["duty_pct"]))

    def test_rectifying_ac_coupled_branch_and_control_law(self):
        data = project.fresh("ac_single")
        v = data["power"]["ac_single"]
        v.update(power_w=1200, pv_power_w=3200, grid_rectifier_control=1)
        r = dc.simulate(data, {"profile": "steady"})
        self.assertEqual(r["metrics"]["target_w"], -2000)
        self.assertAlmostEqual(r["metrics"]["grid_w"], -2000, delta=15)
        self.assertIsNone(r["metrics"]["step_rms_a"])
        v["grid_rectifier_control"] = 2
        self.assertEqual(dc.simulate(data)["info"]["algorithm"], "deadbeat")

    def test_f7_lane_rate_phase_and_unassigned_input(self):
        d = project.read(DEMO)
        top = d["topology"]
        plan = d[adc_scan.ROUTE][top]
        plan["devices"]["main"]["divider"] = 2
        d["power"][top]["ac_phase_deg"] = 90
        r = dc.simulate(d, {"load_edge": "period"})
        self.assertEqual(r["info"]["sample_hz"], 12000)
        self.assertAlmostEqual(r["events"][0].capture / dc.PS_PER_US, 3 + .75e6/24000, places=5)
        self.assertAlmostEqual(r["metrics"]["delay_min_us"], .5e6/24000 - 3, places=5)
        plan["slots"]["inverter_current"] = {"lane": "off"}
        with self.assertRaisesRegex(ValueError, "序位"):
            dc.simulate(d)

    def test_validates_and_reads_old_projects(self):
        for params in ({"algorithm": []}, {"pwm_counts": 10.5}, {"limit_pct": 0}, {"extra_us": float("nan")}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                dc.normalize(params)
        data = project.fresh()
        data.pop(dc.ROUTE)
        data["version"] = 4
        self.assertEqual(project.checked(data)[dc.ROUTE], {})
        data = project.read(DEMO)
        data[dc.ROUTE]["dc_single"]["extra_us"] = 38
        self.assertEqual(project.checked(data)[dc.ROUTE], data[dc.ROUTE])
        with self.assertRaisesRegex(ValueError, "单相"):
            dc.simulate(project.fresh("dc_three"))

    def test_controller_report_and_headless_json(self):
        from openpyxl import load_workbook
        d = project.read(DEMO)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            for ext in ("docx", "xlsx"):
                report.write(d, output/f"controller.{ext}", (dc.ROUTE,))
            with ZipFile(output/"controller.docx") as z:
                body = z.read("word/document.xml").decode()
                self.assertIn("数字电流闭环仿真报告", body)
                self.assertIn("<m:sSub>", body)
                self.assertTrue(any(n.startswith("word/media/") for n in z.namelist()))
            wb = load_workbook(output/"controller.xlsx", read_only=True)
            try:
                self.assertEqual(wb["中断与装载记录"].max_row, 2881)
                self.assertEqual(wb["数字闭环波形"].max_row, 2306)
            finally:
                wb.close()
            args = [sys.executable, str(ROOT/"sampling_app.py"), "--simulate-controller", str(DEMO),
                    "--controller-output", str(output/"result.json")]
            subprocess.run(args, check=True)
            result = json.loads((output/"result.json").read_text(encoding="utf-8"))
            self.assertEqual((result["status"], result["metrics"]["applied"]), ("ok", 2880))
            self.assertEqual(result["events"][0][:3], [3., 3.625, 6.625])
            args[3] = str(output/"missing.json")
            self.assertEqual(subprocess.run(args).returncode, 2)
            self.assertEqual(json.loads((output/"result.json").read_text(encoding="utf-8"))["status"], "error")
