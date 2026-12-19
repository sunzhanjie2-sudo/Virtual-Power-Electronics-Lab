"""Topology-aware links and diagram integrity independent of the display scale."""

from collections import Counter
from itertools import chain, pairwise
from pathlib import Path
import re
import unittest
from xml.etree import ElementTree

from sampling import architecture_map as chart, project
from sampling.current_chain import SUPPORTED


class ArchitectureMaps(unittest.TestCase):
    def test_tree_is_rooted_and_every_node_has_a_destination(self):
        boxes, edges = chart.layout("tree")
        self.assertEqual(Counter(e.dst for e in edges), Counter(b.key for b in boxes if b.key != "home"))
        reachable = {"home"}
        for edge in edges:
            self.assertIn(edge.src, reachable)
            self.assertNotIn(edge.dst, reachable)
            reachable.add(edge.dst)
        self.assertEqual(reachable, {b.key for b in boxes})
        self.assertEqual(sum(b.kind == "leaf" for b in boxes), 26)
        self.assertIn("joint", {b.key for b in boxes})
        self.assertEqual(reachable.union(b.key for b in chart.layout("flow")[0]), set(chart.TOPICS))

    def test_flow_returns_to_review_and_can_finish_without_single_phase(self):
        boxes, edges = chart.layout("flow")
        transitions = {(e.src, e.dst) for e in edges}
        self.assertTrue({("review", "gate"), ("gate", "revise"), ("revise", "review")} <= transitions)
        for top in project.SYSTEM_TOPS:
            reachable = {"project"}
            for _ in range(len(boxes)):
                reachable.update(
                    e.dst for e in edges if e.src in reachable and not chart.unavailable(top, e.dst)
                )
            self.assertTrue({"sampling", "mcu", "scan", "review", "gate", "check", "output"} <= reachable)
            self.assertEqual("sil" in reachable, top in SUPPORTED)

    def test_connectors_end_on_their_boxes_and_do_not_cross_unrelated_nodes(self):
        for view in chart.VIEWS:
            boxes, edges = chart.layout(view)
            nodes = {b.key: b for b in boxes}
            self.assertEqual(len(nodes), len(boxes))
            for edge in edges:
                self.assertTrue(nodes[edge.src].contains(*edge.points[0]), edge)
                self.assertTrue(nodes[edge.dst].contains(*edge.points[-1]), edge)
                for (x0, y0), (x1, y1) in pairwise(edge.points):
                    self.assertTrue(x0 == x1 or y0 == y1)
                    for b in boxes:
                        if b.key in (edge.src, edge.dst):
                            continue
                        x = max(min(x0, x1), min(max(x0, x1), b.x))
                        y = max(min(y0, y1), min(max(y0, y1), b.y))
                        self.assertFalse(b.contains(x, y), (view, edge, b.key))

    def test_measurements_partition_all_topologies_without_duplicates(self):
        for top in project.TOPS:
            with self.subTest(top=top):
                expected = set(project.sampling_points(top))
                self.assertEqual(set(chart.channels(top, "sampling")), expected)
                routes = chain.from_iterable(chart.channels(top, k) for k in chart.CHANNELS - {"sampling"})
                self.assertEqual(Counter(routes), Counter(expected))
                for key in chart.CHANNELS:
                    self.assertEqual(bool(chart.unavailable(top, key)), not bool(chart.channels(top, key)))
                for key in ("digital", "sil", "trip"):
                    self.assertEqual(bool(chart.unavailable(top, key)), top not in SUPPORTED)
        self.assertFalse(chart.unavailable("dc_three", "pv"))
        self.assertTrue(chart.unavailable("ac_single", "pv"))
        self.assertIn("upper_bus_voltage", chart.channels("ac_three", "voltage"))
        self.assertNotIn("upper_bus_voltage", chart.channels("dc_single", "voltage"))
        self.assertEqual(next(iter(chart.channels("dc_single", "sampling"))), "bus_voltage")
        self.assertEqual(next(iter(chart.channels("dc_single", "current"))), "inverter_current")

    def test_offline_illustrations_are_current_and_every_node_links_to_a_chapter(self):
        doc = (Path(chart.__file__).parent / "assets/help/architecture.html").read_text(encoding="utf-8")
        chapters = set(re.findall(r'<h2 id="([a-z]+)">', doc))
        for view in chart.VIEWS:
            src = chart.svg(view)
            root = ElementTree.fromstring(src)
            self.assertFalse(root.findall(".//{*}a"))
            self.assertNotIn("script", src.lower())
            self.assertIn(f'viewBox="0 0 {chart.WIDTH} {chart.HEIGHT}"', src)
            inline = chart.svg(view, inline=True)
            self.assertIn(inline, doc, "Regenerate with scripts/sync_architecture.py")
            links = ElementTree.fromstring(inline).findall(".//{*}a")
            self.assertEqual(len(links), len(chart.layout(view)[0]))
            self.assertTrue(all(node.get("href")[1:] in chapters for node in links))
