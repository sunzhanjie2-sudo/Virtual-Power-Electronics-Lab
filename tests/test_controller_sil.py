"""Independent electrical, timing and native-code feedback checks for the C SIL bench."""

import math
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from sampling import controller_sil as sil, digital_control as dc, project
from sampling.current_chain import _front_end
from sampling.native_controller import _prebuilt
from sampling.sil_plant import SwitchingPlant, pulse_segments

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "示例/数字闭环控制/HERIC_6kW_同步电流环.json"
CC = os.environ.get("CC") or shutil.which("gcc") or shutil.which("clang")


class ModelBench(unittest.TestCase):
    def test_signed_carrier_volt_seconds_both_edges_and_deadtime(self):
        start, end = 735000, 20735000  # 20 us, 50 kHz
        for load in ("period", "zero"):
            for command in (-500, 0, 500):
                for current in (-1, 0, 1):
                    steps = pulse_segments(start, end, command, 1000, load, current, 250)
                    average = sum(v * (b - a) for (a, v), (b, _) in zip(steps, steps[1:] + [(end, 0)])) / (
                        end - start
                    )
                    want = command / 1000 - (current * 250e-9 / 20e-6 if command else 0)
                    self.assertAlmostEqual(average, want, places=12)
                    self.assertEqual(steps[0][0], start)
                    if command:
                        self.assertEqual(steps[0][1] == 0, load == "period")
        self.assertEqual(pulse_segments(0, 8, 10, 10, "zero", 1, 0), [(0, 1)])
        self.assertEqual(pulse_segments(0, 1000000, 1, 100, "zero", 1, 150), [(0, 0)])

    def make_plant(self):
        p = project.read(CASE)
        v = p["power"][p["topology"]]
        r = p["channels"]["inverter_current"]
        front = _front_end(r["method"], r["values"], 40, require_trip=False)
        env = sil.normalize()
        plant = SwitchingPlant(v, front, 4, env)
        plant.observations(24000, 0, 0.12, 50)
        return plant, v, env

    def test_independent_kcl_and_total_stored_energy_all_states_in_both_directions(self):
        plant, v, e = self.make_plant()
        rs = e["source_mohm"] * 0.001
        esr = v["bus_esr_mohm"] * 0.001
        r1 = v["ac_copper_mohm"] * 0.0005
        for mode in (-1, 0, 1):
            for i1 in (-10.0, 10.0):
                plant.mode = mode
                i2 = i1 - 2.0
                plant.state[:4] = (i1, 110.0, i2, 417.0)
                plant.state[4], plant.state[6] = 0.5, 0.2
                ui = plant.terminal()
                d = plant.matrices[mode] @ plant.state
                icap = (ui - 417.0) / esr
                isrc = (v["bus_v"] - ui) / rs
                self.assertAlmostEqual(isrc, icap + mode * i1, places=10)
                self.assertAlmostEqual(d[3] * v["bus_cap_uf"] * 1e-6, icap, places=9)
                stored = (
                    v["ac_l1_uh"] * 1e-6 * i1 * d[0]
                    + (v["ac_l2_uh"] * 1e-6 + plant.lg) * i2 * d[2]
                    + v["ac_cf_uf"] * 1e-6 * 110 * d[1]
                    + v["bus_cap_uf"] * 1e-6 * 417 * d[3]
                )
                grid_emf = math.sqrt(2) * v["grid_v"] * (0.5 + 0.04 * 0.2)
                diss = (
                    rs * isrc**2
                    + esr * icap**2
                    + (r1 + plant.rpath) * i1**2
                    + (r1 + plant.rg) * i2**2
                    + v["ac_rd_ohm"] * (i1 - i2) ** 2
                )
                self.assertAlmostEqual(v["bus_v"] * isrc - grid_emf * i2 - diss, stored, places=7)
                self.assertAlmostEqual(
                    plant.grid_voltage(), grid_emf + plant.rg * i2 + plant.lg * d[2], places=9
                )

    def test_dc_link_charges_through_esr_with_known_time_constant(self):
        plant, v, e = self.make_plant()
        initial = v["bus_v"] - 15
        plant.state[3] = initial
        tau = (e["source_mohm"] + v["bus_esr_mohm"]) * 0.001 * v["bus_cap_uf"] * 1e-6
        # Freewheel decouples AC from DC. After one RC time constant the error is 1/e.
        plant.advance(round(tau * dc.PS))
        self.assertAlmostEqual(plant.state[3], v["bus_v"] - 15 / math.e, places=7)

    def test_jitter_at_equal_load_edge_targets_next_shadow_transfer(self):
        fast, _ = dc._schedule(25000, 50000, 0, 0, 3, 4, 15.5, 100e-6)
        late, _ = dc._schedule(25000, 50000, 0, 0, 3, 4, 15.5, 100e-6, jitter=lambda: 0.5)
        self.assertEqual((fast[0].load, late[0].finish, late[0].load), (20_000_000, 20_000_000, 40_000_000))

    def test_lcl_and_dc_link_against_independent_ltspice_transient(self):
        plant, _, _ = self.make_plant()
        edges = {0: 1, 20: 0, 45: -1, 85: 0, 102: 1}
        # I(L1), I(L2), V(bus) from the supplied HERIC_母线与LCL交叉核验.cir, LTspice 24.1.9.
        expected = {
            15: (10.0868090316, 0.652091796439, 419.789159066),
            35: (11.5442393721, 3.92577720707, 419.958653945),
            75: (-12.4251799763, 8.15714802485, 419.715218921),
            96: (-16.2845923038, 2.17209300828, 419.899128568),
            120: (1.51166389302, -7.58831770905, 419.911136233),
        }
        for microseconds in sorted(edges.keys() | expected.keys()):
            plant.advance(microseconds * dc.PS_PER_US)
            if microseconds in edges:
                plant._set_mode(edges[microseconds])
            else:
                observed = (plant.state[0], plant.state[2], plant.terminal())
                for value, reference in zip(observed, expected[microseconds]):
                    self.assertAlmostEqual(value, reference, delta=1e-4)

    def test_environment_roundtrip_and_rejection(self):
        data = project.fresh()
        self.assertEqual(data[sil.ROUTE], {})
        data[sil.ROUTE]["dc_single"] = sil.normalize({"seed": 51, "grid_l_uh": 55})
        self.assertEqual(project.checked(data)[sil.ROUTE], data[sil.ROUTE])
        for invalid in ({"gain_pct": float("nan")}, {"seed": 1.5}, {"precision": 16}, {"wrong": 1}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                sil.normalize(invalid)
        with self.assertRaises(ValueError):
            sil.run(project.fresh("dc_three"))


@unittest.skipUnless(CC or _prebuilt(64), "C99 compiler or built-in worker needed")
class CurrentFirmware(unittest.TestCase):
    def test_double_mean_bridge_matches_python_at_every_adc_and_compare(self):
        data = project.read(CASE)
        raw = {"model": "average", "precision": 64, "noise_lsb": 0, "jitter_us": 0}
        for top, power, alg in (("dc_single", 6000, "pr"), ("ac_single", -3000, "deadbeat")):
            project.select_topology(data, top)
            data["power"][top].update(power_w=power, pv_power_w=0)
            data[dc.ROUTE][top] = dc.normalize({"algorithm": alg})
            expected = dc.simulate(data)
            actual = sil.run(data, raw)
            self.assertEqual(expected["events"], actual["events"])
            self.assertEqual(expected["metrics"]["grid_w"], actual["metrics"]["grid_w"])
            self.assertEqual(
                actual["native"]["isr_calls"], sum(e.compare is not None for e in actual["events"])
            )
            self.assertEqual(actual["native"]["controller"]["precision_bits"], 64)

    def test_repeatable_switching_environment_with_missed_interrupts(self):
        data = project.read(CASE)
        data[dc.ROUTE]["dc_single"] = dc.normalize({"extra_us": 44})
        env = {"seed": 71, "noise_lsb": 1.5, "jitter_us": 3}
        a = sil.run(data, env)
        b = sil.run(data, env)
        self.assertEqual(a["events"], b["events"])
        self.assertEqual(a["native"]["switch_wave"], b["native"]["switch_wave"])
        self.assertGreater(a["metrics"]["dropped"], 0)
        self.assertGreater(a["native"]["bus_pp_v"], 1)
        self.assertEqual(a["native"]["dc_link"]["bus_cap_uf"], data["power"]["dc_single"]["bus_cap_uf"])
        low, high = a["native"]["isr_elapsed_us"]
        self.assertLessEqual(a["info"]["wcet_us"], low)
        self.assertLessEqual(high, a["info"]["wcet_us"] + env["jitter_us"])
        self.assertGreater(len(set(a["native"]["switch_wave"]["state"])), 1)
        self.assertAlmostEqual(a["quality"]["active_w"], a["metrics"]["grid_w"], places=8)
        self.assertLess(a["native"]["isr_calls"], a["metrics"]["samples"])

    @unittest.skipUnless(CC, "compiling the user's source needs a C99 compiler")
    def test_editing_one_c_line_changes_future_adc_conversions(self):
        data = project.read(ROOT / "示例/C代码闭环/6kW_HERIC_C在环.json")
        original = (ROOT / "示例/C代码闭环/基波与五次电流环.c").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "current.c"
            src.write_text(original, encoding="utf-8")
            a = sil.run(data, source=src)
            src.write_text(
                original.replace("#define ENABLE_FIFTH 0", "#define ENABLE_FIFTH 1"), encoding="utf-8"
            )
            b = sil.run(data, source=src)
            pair = list(zip(a["events"], b["events"]))
            different = next(i for i, (ea, eb) in enumerate(pair) if ea.compare != eb.compare)
            changed_adc = next(i for i, (ea, eb) in enumerate(pair) if ea.code != eb.code)
            self.assertLess(different, changed_adc)
            self.assertGreaterEqual(pair[changed_adc][0].capture, pair[different][0].load)
            self.assertLess(
                b["quality"]["harmonics"][4]["i_rms"], a["quality"]["harmonics"][4]["i_rms"] * 0.5
            )
            self.assertNotEqual(
                a["native"]["controller"]["source_sha256"], b["native"]["controller"]["source_sha256"]
            )
            src.write_text("#error bad_controller", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "bad_controller"):
                sil.run(data, source=src)
