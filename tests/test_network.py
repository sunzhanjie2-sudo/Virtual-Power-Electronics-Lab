"""Electrical regressions and run protocol for the topology-independent kernel."""

from copy import deepcopy
import hashlib
import math
from pathlib import Path
import tempfile
import unittest

import numpy as np

from sampling import network as net, native_controller, project
from sampling.network_examples import EXAMPLES, example, from_project
from sampling.network_report import reduce_trace

FIXTURES = Path(__file__).resolve().parents[1] / "示例/通用开关网络"


def passive(parts, probe, duration=100, step=100):
    return dict(
        format=net.FORMAT,
        duration_us=duration,
        max_step_ns=step,
        parts=[
            dict(ref=ref, kind=kind, nodes=[a, b], value=value)
            for ref, kind, a, b, value in parts
        ],
        probes=[probe],
    )


def compiler():
    try:
        return native_controller._compiler(None)
    except ValueError:
        return None


class NetworkFormat(unittest.TestCase):
    def test_reject_nonphysical_and_ambiguous(self):
        for i in range(11):
            d = example("buck")
            with self.subTest(index=i), self.assertRaises(ValueError):
                if i == 0:
                    d["parts"][1]["ref"] = "V1"
                if i == 1:
                    d["parts"][0]["nodes"] = ["IN", "IN"]
                if i == 2:
                    d["parts"][0]["value"] = float("nan")
                if i == 3:
                    d["parts"][0]["nodes"] = ["ISLAND", "F"]
                if i == 4:
                    d["drivers"] = []
                if i == 5:
                    d["drivers"][0]["dead_ns"] = 5010
                if i == 6:
                    d["drivers"][0]["feedback"] = dict(probe="G(G_Q)", target=12)
                if i == 7:
                    d["parts"][3]["value"] = -1e-6
                if i == 8:
                    d["drivers"][0]["command"] = "path"
                if i == 9:
                    d["probes"] = ["V(OUT,OUT)"]
                if i == 10:
                    d["parts"].append(
                        dict(kind="cap", ref="Cf", nodes=["IN", "0"], value=1e-6, ic=20)
                    )
                net.Model(d)

    def test_graph_and_layout(self):
        from sampling.network_view import drawing

        for k in EXAMPLES:
            with self.subTest(k=k):
                doc = example(k)
                m = net.Model(doc)
                self.assertEqual(
                    m.digest, net.Model(net.read(FIXTURES / (k + ".json"))).digest
                )
                parts, canvas, title = drawing(m)
                self.assertEqual(title, "原理图")
                self.assertEqual(canvas.sheet.symbols.keys(), parts.parts.keys())
                self.assertTrue(
                    set(canvas.wire_nets.values()) <= set(m.nodes) | set(m.gates)
                )
        d = example("buck")
        d["parts"][-1]["nodes"] = ["IN", "0"]
        self.assertIn("端子图", drawing(net.Model(d))[-1])

    def test_reduce_retains_extrema_and_time_order(self):
        x = np.zeros(100000)
        x[39999], x[40000] = 10, -10
        idx = reduce_trace(x, 538)
        self.assertEqual(np.ptp(x[idx]), 20)
        self.assertTrue(np.all(np.diff(idx) > 0))

    def test_event_weighted_integration(self):
        s = net.metrics(np.array([0, 2, 2, 3]), np.array([1, 1, 0, 0]))
        self.assertAlmostEqual(s["mean"], 2 / 3)
        self.assertAlmostEqual(s["rms"], math.sqrt(2 / 3))


@unittest.skipUnless(
    native_controller.network_host() or compiler(), "No network solver or C99 compiler"
)
class NetworkSolver(unittest.TestCase):
    def test_rc_step_and_switchless(self):
        d = passive(
            [
                ("Vs", "voltage", "IN", "0", 10),
                ("R", "res", "IN", "X", 100),
                ("C", "cap", "X", "0", 1e-6),
            ],
            "V(X)",
        )
        r = net.run(d)
        self.assertAlmostEqual(r.signal("V(X)")[-1], 10 * (1 - math.exp(-1)), places=5)
        self.assertAlmostEqual(r.signal("V(IN,X)")[-1], 10 * math.exp(-1), places=5)
        self.assertLess(r.meta["energy"]["relative_pct"], 0.001)
        self.assertLess(r.meta["kcl_peak_a"], 1e-8)

    def test_l_ramp_and_mutual(self):
        d = passive(
            [
                ("V", "voltage", "P", "0", 10),
                ("Lp", "ind", "P", "0", 0.001),
                ("Ls", "ind", "S", "0", 0.004),
            ],
            "V(S)",
        )
        d["coupling"] = [["Lp", "Ls", -0.9]]
        r = net.run(d)
        self.assertAlmostEqual(r.signal("I(Lp)")[-1], 1.0, places=7)
        self.assertAlmostEqual(r.signal("V(S)")[-1], -18.0, places=6)
        self.assertLess(np.abs(r.signal("I(Ls)")).max(), 1e-10)

    def test_diode_forward_and_blocking(self):
        for voltage in (12, -12):
            d = passive(
                [
                    ("V", "voltage", "P", "0", voltage),
                    ("R", "res", "P", "X", 2),
                    ("D", "diode", "X", "0", 0.65),
                ],
                "I(D)",
            )
            d["parts"][-1].update(rd=0.05)
            r = net.run(d)
            self.assertAlmostEqual(
                r.signal("I(D)")[-1], max(0, (voltage - 0.65) / 2.05), places=5
            )

    def test_independent_source_and_reference_sign(self):
        d = passive(
            [("Isrc", "current", "0", "A", 0.01), ("R", "res", "A", "0", 300)],
            "V(A)",
            1,
            1000,
        )
        r = net.run(d)
        self.assertAlmostEqual(r.signal("V(0,A)")[-1], -3)
        self.assertAlmostEqual(r.signal("I(R)")[-1], 0.01)

    def test_rewire_not_preset(self):
        d = example("buck")
        a = net.run(d)
        d.pop("layout")
        d["parts"].reverse()
        d["parts"][2]["ref"] = "CHOKE"
        d["probes"] = ["V(OUT)", "I(CHOKE)"]
        b = net.run(d)
        np.testing.assert_allclose(a.signal("I(L1)"), b.signal("I(CHOKE)"), atol=1e-8)
        d["parts"].append(dict(ref="added", kind="res", nodes=["OUT", "0"], value=3))
        self.assertLess(
            net.run(d).measure("V(OUT)")["mean"], a.measure("V(OUT)")["mean"] - 1
        )

    def test_dead_time_and_ripple(self):
        d = example("bdc")
        r = net.run(d)
        a, b = (r.measure(f"I(L_BDC{i})", 475)["pp"] for i in (1, 2))
        self.assertTrue(1.08 < a / b < 1.12)
        d["drivers"][0]["dead_ns"] = 175
        r = net.run(d)
        h, low = r.signal("G(G_BDC1H)"), r.signal("G(G_BDC1L)")
        self.assertFalse(np.any(h * low))
        both_off = 1 - h - low
        self.assertAlmostEqual(
            net.metrics(r.t, both_off)["mean"], 2 * 0.175 / 25, places=8
        )
        np.testing.assert_equal(np.diff(r.t)[np.diff(h) != 0], 0)
        self.assertLess(r.meta["energy"]["relative_pct"], 0.1)

    def test_feedback(self):
        r = net.run(example("feedback"))
        self.assertAlmostEqual(r.measure("V(OUT)", 5500)["mean"], 14, delta=0.06)
        self.assertGreater(r.signal("M(G_Q)")[-1], 0.56)
        d = example("feedback")
        d["drivers"][0].pop("feedback")
        self.assertLess(net.run(d).measure("V(OUT)", 5500)["mean"], 12.2)

    @unittest.skipUnless(compiler(), "Trusted custom source requires a compiler")
    def test_local_c_override(self):
        c = b'static double controller_update(Driver *p,const Readings *io,double command){return voltage(io,"IN")/96.;}'
        r = net.run(example("buck"), source=c)
        self.assertAlmostEqual(r.measure("G(G_Q)")["mean"], 0.25)
        self.assertTrue(r.meta["custom_controller"])
        self.assertNotEqual(r.meta["kernel_id"], native_controller.network_digest())

    def test_ltspice_15_measurements(self):
        data = net.read(FIXTURES / "LTspice参考.json")
        for deck, digest in data["sha256"].items():
            self.assertEqual(
                hashlib.sha256(
                    (FIXTURES / deck).read_bytes().replace(b"\r\n", b"\n")
                ).hexdigest(),
                digest,
            )
        results = {}
        self.assertEqual(len(data["measurements"]), 15)
        for name, row in data["measurements"].items():
            with self.subTest(name=name):
                k = row["example"]
                if k not in results:
                    results[k] = net.run(example(k))
                v = results[k].measure(row["probe"], row["begin_us"], row["end_us"])[
                    row["stat"]
                ]
                self.assertLess(abs(v / row["reference"] - 1), 0.001)

    def test_project_matrix(self):
        for top in project.SYSTEM_TOPS:
            for battery in range(3):
                with self.subTest(top=top, battery=battery):
                    data = project.fresh(top)
                    data["power"][top]["battery_topology"] = battery
                    original = deepcopy(data)
                    r = net.run(from_project(data))
                    self.assertEqual(data, original)
                    self.assertLess(r.meta["energy"]["relative_pct"], 1.0)
                    self.assertLess(r.meta["kcl_peak_a"], 1e-5)
                    self.assertGreater(r.meta["changes"], 10)

    def test_export_and_refine(self):
        r = net.run(example("heric"))
        report = r.refine()
        self.assertLess(abs(report["delta"]["I(L1_L)"]["rms"]), 0.05)
        with tempfile.TemporaryDirectory() as f:
            dest = Path(f) / "试验"
            r.export(dest)
            self.assertIn("refined", net.read(dest / "result.json"))
            self.assertAlmostEqual(
                net.read(dest / "result.json")["last_cycle"]["begin_us"],
                500 - 1000 / 24,
            )
            self.assertEqual(
                net.Model(net.load_network(dest / "network.json")).digest,
                r.model.digest,
            )
            self.assertTrue(
                (dest / "trace.csv").is_file() and (dest / "report.html").is_file()
            )
            with self.assertRaises(FileExistsError):
                r.export(dest)
