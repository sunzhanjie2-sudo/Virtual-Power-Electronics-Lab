"""Engineering regressions for linked views and proposed-versus-applied design values."""

from copy import deepcopy
from types import SimpleNamespace
import tkinter as tk
import unittest

from sampling import comparison, frequency_response as fra, power_corners, project
from sampling.devices import with_device
from sampling.model import calculate
from sampling.power_model import default_power
from sampling.power_study import calculate_switching_study
from sampling.time_cursors import EventCursors, nearest_index


class ComparisonTests(unittest.TestCase):
    def test_same_chain_except_amplifier_and_units_of_small_changes(self):
        channel = project.fresh()["channels"]["bus_voltage"]
        params = {**channel["values"], "feedback_cap_nf": 20}
        original = deepcopy(params)
        results = [
            calculate("voltage", channel["method"], with_device(params, name))
            for name in ("OPA320", "OPA333")
        ]
        rows = {
            name: (unit, a, b, delta) for name, unit, a, b, delta in comparison.comparison_rows(*results)
        }
        self.assertEqual(original, params)
        unit, a, b, change = rows["未校准输入折算误差上界"]
        self.assertEqual((unit, comparison.display_scale(unit, abs(change))), ("V", (1000, "mV")))
        self.assertAlmostEqual(b - a, change)
        self.assertTrue(-0.06 < change < -0.05)
        unit, a, b, change = rows["中点输入折算 RMS"]
        self.assertEqual(comparison.display_scale(unit, abs(change)), (1e6, "µV"))
        self.assertTrue(2e-6 < change < 3e-6)

    def test_a_paired_conversion_missing_load_and_cross_cycle_label(self):
        host = tk.Tcl()
        cursors = EventCursors.__new__(EventCursors)
        cursors.active, cursors.readout = tk.StringVar(host), tk.StringVar(host)
        first = SimpleNamespace(capture=3_000_000, load=23_000_000, status="生效")
        lost = SimpleNamespace(capture=9_000_000, load=None, status="覆盖")
        cursors.bind_result({"events": [first, lost]})
        self.assertIn("同拍延迟 +20.000 µs", cursors.readout.get())
        cursors.pair(lost)
        self.assertIsNone(cursors.b)
        self.assertIn("覆盖", cursors.readout.get())
        cursors.b = first.load
        cursors._describe()
        self.assertIn("跨拍 Δt +14.000 µs", cursors.readout.get())
        self.assertEqual([nearest_index([3, 9], i) for i in (0, 6, 8, 12)], [0, 0, 1, 1])
        self.assertIsNone(nearest_index([], 5))

    def test_transfer_quantity_provenance_and_stability_margins(self):
        measurement = dict(
            name="fixture", sha256="0" * 64, format="CSV", points=[[100, 10, -100], [10000, -10, -170]]
        )
        config = {"meaning": "plant"}

        def run():
            return fra.analyze({"measurement": measurement, "config": config})

        result = run()
        self.assertIn("导入数据对象", fra.curve_labels(result)[0])
        self.assertIn("A/V", fra.curve_labels(result)[0])
        self.assertEqual(list(fra.crossing_rows(result)), [])
        with self.assertRaisesRegex(ValueError, "控制器"):
            fra.tune_gain(result)
        config.update(provenance="simulation", new_kind="pi", new_kp=1, new_zero_hz=0)
        result = run()
        self.assertIn("仿真导入", fra.curve_labels(result)[0])
        self.assertAlmostEqual(result["candidate"]["worst_pm_deg"], 45)
        self.assertAlmostEqual(result["candidate"]["gain_crossings"][0]["hz"], 1000)
        measurement["format"] = "连续小信号模型 · LCL"
        self.assertEqual(fra.provenance(run()), "工程模型")
        measurement["format"] = "Bode 100 CSV"
        config["provenance"] = "auto"
        self.assertEqual(fra.provenance(run()), "仪器记录")


class BatteryCornerTests(unittest.TestCase):
    def test_axes_reject_ambiguous_requests(self):
        self.assertEqual(power_corners.axis_values("240， 160;200", voltage=True), [160, 200, 240])
        for value in ("", "1,1", "nan", "inf", "1 2 3 4 5 6 7 8", "0", "-5"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                power_corners.axis_values(value, voltage=True)
        with self.assertRaises(ValueError):
            power_corners.solve("dc_single", {}, 200, float("nan"))

    def test_inverse_reproduces_independent_forward_grid_commands_and_split_banks(self):
        for top, pcc in (
            ("dc_single", 6000),
            ("ac_single", -3500),
            ("dc_three", -2500),
            ("ac_three", 5000),
        ):
            with self.subTest(top=top):
                base = default_power(top)
                base.update(power_w=pcc, pv_power_w=1200)
                original = deepcopy(base)
                ref = calculate_switching_study(top, base)
                target = next(
                    row["value"]
                    for row in ref["operating_point"]["metrics"]
                    if row["label"] == "电池端有功功率"
                )
                probe = power_corners.solve(top, base, base["low_v"], target)
                self.assertEqual(base, original)
                self.assertAlmostEqual(probe["pcc_w"], pcc, delta=0.12)
                self.assertAlmostEqual(probe["actual_w"], target, delta=0.1)
                bank = max(ref["waveforms"]["caps"], key=lambda r: r["rms_a"])
                self.assertEqual(probe["capacitor"], bank["ref"])
                self.assertAlmostEqual(probe["ripple"], bank["rms_a"], delta=0.015)
                highest = max(r["device_w"] for r in ref["losses"]["rows"] if r["device_w"] is not None)
                self.assertAlmostEqual(probe["device"], highest, delta=0.005)
                vals = probe["traces"][0][1]
                self.assertEqual(abs(vals[probe["peak"]]), max(abs(v) for v in vals))
                self.assertEqual(probe["charge_status"], "不适用")

    def test_dab_worst_bridge_and_zero_power(self):
        top = "dc_single"
        base = {
            **default_power(top),
            "battery_topology": 1,
            "pv_power_w": 0,
            "bus_v": 400,
            "low_v": 200,
            "dc_fs_khz": 50,
            "dc_turns_ratio": 2,
            "dab_leakage_uh": 50,
            "dab_hv_leg_nc": 80,
            "dab_lv_leg_nc": 80,
            "dab_hv_dead_ns": 100,
            "dab_lv_dead_ns": 100,
        }
        result = power_corners.solve(top, base, 240, -6000)
        self.assertEqual(result["charge_status"], "已计算")
        self.assertTrue(-23 < result["charge"] < -21)
        self.assertTrue(result["violations"])
        empty = power_corners.solve(top, {**base, "dab_hv_leg_nc": 0}, 200, 6000)
        self.assertIsNone(empty["charge"])
        self.assertEqual(empty["charge_status"], "待补参数")
        idle = power_corners.solve(top, base, 200, 0)
        self.assertAlmostEqual(idle["actual_w"], 0, delta=0.1)
        self.assertIsNone(idle["charge"])
        self.assertEqual(idle["charge_status"], "无换流")
