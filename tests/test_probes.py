"""Reference directions, solved nodes, sampled topology states and F5 edge timing."""

from types import SimpleNamespace
import unittest
import numpy as np
from sampling.probes import ProbeLayer, derived, domain
from sampling.prototype_probes import channels, envelope, relay_edges
from sampling.prototype import S
from sampling.power_study import calculate_switching_study
from sampling.power_model import default_power
from sampling import project


def sample(values, unit="V"):
    return dict(values=values, unit=unit, label="test", group="bus")


class ProbeTests(unittest.TestCase):
    def test_ordered_difference_and_isolation(self):
        series = {
            "bus_v": sample([420.0, 419.0]),
            "bdc1_switch_v": sample([0, 420]),
            "grid_v": sample([0, 200]),
            "battery_input_v": sample([200, 200]),
        }

        def calc(k, t=0):
            return derived(k, series, "dc_single", {"battery_topology": t})

        self.assertEqual(calc("diff:bus_v:bdc1_switch_v")["values"], [420.0, -1.0])
        self.assertEqual(calc("diff:bdc1_switch_v:bus_v")["values"], [-420.0, 1.0])
        self.assertEqual(calc("diff:battery_input_v:bdc1_switch_v")["values"], [200, -220])
        for t in (1, 2):
            self.assertIsNone(calc("diff:battery_input_v:bus_v", t))
        self.assertIsNone(calc("diff:bus_v:grid_v"))
        self.assertIsNone(calc("diff:bus_v:bus_v"))
        self.assertIsNone(calc("diff:bus_v:pv1_switch_v"))
        self.assertNotEqual(domain("grid_v_b", "dc_three"), domain("bridge_v_b", "dc_three"))

    def test_filter_current_direction(self):
        series = {"bridge_a_b": sample([1.0, -2.0, 3.0], "A"), "grid_a_b": sample([0.5, 1.0, 3.0], "A")}
        self.assertEqual(derived("cf_a_b", series, "dc_three", {})["values"], [0.5, -3.0, 0.0])
        self.assertIsNone(derived("cf_a", series, "dc_three", {}))

    def test_zero_state_block_and_isolated_bridge(self):
        s = {
            "bridge_state": sample([-1, 0, 1, 2]),
            "bdc1_bus_bridge_v": sample(np.array([-420.0, 0.0, 420.0, 0.0])),
            "pv1_state": sample([-1, 0, 1, -1]),
        }
        for ref, expected in (
            ("QH2", [1, 0, 0, 0]),
            ("QH5", [0, 1, 0, 0]),
            ("QBH1", [0, 0, 1, 0]),
            ("QPV1", [0, 0, 1, 0]),
        ):
            self.assertEqual(derived("gate:" + ref, s, "dc_single", {})["values"], expected)
        self.assertIsNone(derived("gate:Q5", s, "single", {}))

    def test_all_topologies_sample_count_and_order(self):
        for top in project.TOPS:
            with self.subTest(top=top):
                v = default_power(top)
                data = calculate_switching_study(top, v)["waveforms"]["windows"]["switching"]
                s = {**data["series"], **data["animation"]}
                keys = ["bus_v", "cap_a"]
                if top.startswith("dc_") or top == "pv":
                    keys += ["pv1_input_v", "pv1_switch_v", "pv1_inductor_a"]
                if top not in ("pv", "battery"):
                    keys += ["cf_a", "bridge_v", "grid_a"]
                if top.endswith("_three"):
                    keys += ["diff:bridge_v_b:bridge_v_c", "diff:grid_v:grid_v_b", "gate:QC4", "cf_a_c"]
                for k in keys:
                    tr = derived(k, s, top, v)
                    self.assertIsNotNone(tr, k)
                    self.assertEqual(len(tr["values"]), len(data["time_s"]))
                    self.assertTrue(np.isfinite(tr["values"]).all())

    def test_pan_zoom_and_f5_channel_filter(self):
        canvas = SimpleNamespace(_scale=0.5, _offset_x=100, _offset_y=40)
        layer = ProbeLayer(canvas)
        layer.callback = lambda *args: None
        layer.enabled = True
        layer.span("bus_v", "bus", 0, 0, 40, 0)
        layer.add("grid_relay", "relay", 20, 0, "状态")
        self.assertEqual(layer.hit(101, 40).key, "bus_v")
        layer.available = {"grid_relay"}
        self.assertEqual(layer.hit(110, 40).key, "grid_relay")
        canvas._scale = 2
        self.assertIsNone(layer.hit(110, 40))
        self.assertEqual(layer.hit(140, 40).key, "grid_relay")
        layer.enabled = False
        self.assertIsNone(layer.hit(140, 40))

    def test_trial_invalid_adc_and_independent_contacts(self):
        a = np.zeros((5, len(S)))
        a[:, S["command"]] = [0, 4, 4, 4, 0]
        a[:, S["contacts"]] = [0, 0, 0, 4, 4]
        a[:, S["io"]] = [1, 5, 69, 197, 1]
        a[:, S["code"]] = [-1, 0, 1, 2, 3]
        d = channels(a)
        self.assertTrue(np.isnan(d["vbus_feedback"][2][0]))
        self.assertEqual(d["vbus_feedback"][2][1], 0.0)
        np.testing.assert_array_equal(d["dc_enabled"][2], [0, 0, 1, 1, 0])
        np.testing.assert_array_equal(d["ac_enabled"][2], [0, 0, 0, 1, 0])
        self.assertEqual(list(relay_edges(d["grid_relay_cmd"][2], d["grid_relay"][2])), [(1, 3)])

    def test_relay_reversal_does_not_claim_a_response(self):
        cmd = np.array([0, 1, 0, 0, 1, 1, 0, 0])
        fb = np.array([0, 0, 0, 0, 0, 1, 1, 0])
        self.assertEqual(list(relay_edges(cmd, fb)), [(4, 5), (6, 7)])

    def test_envelope_keeps_peaks_tail_and_time_order(self):
        y = np.zeros(10007)
        y[[501, 502, 9999, 10003]] = [11, -3, -2, 20]
        idx = envelope(y, 100)
        self.assertTrue({0, 501, 502, 9999, 10003, 10006} <= set(idx))
        self.assertTrue((np.diff(idx) > 0).all())
