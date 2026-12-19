"""Check that the offline handbook still matches the desktop data model."""
import base64
import json
from pathlib import Path
import re
import unittest

from sampling import adc_scan, project


class HandbookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "sampling/assets/help/handbook.html"
        cls.html = path.read_text(encoding="utf-8")
        cls.data = json.loads(cls.html.split('id="model" type="application/json">')[1].split("</script>")[0])

    def test_navigation_and_embedded_projects(self):
        ids = re.findall(r' id="([^"]+)"', self.html)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertFalse(set(re.findall(r'href="#([^"]+)"', self.html)) - set(ids))
        # The scroll observer expects a navigation link for each tracked heading.
        targets = set(re.findall(r'<(?:section|div) (?:class="unit" id="([^"]+)"|id="([^"]+)" class="chapter")', self.html))
        outline = self.html.split('id="outline"', 1)[1].split("</nav>", 1)[0]
        links = set(re.findall(r'href="#([^"]+)"', outline))
        self.assertFalse({a or b for a, b in targets} - links)
        self.assertIn("virtual-mcu", links)
        self.assertNotRegex(self.html, r'(?:src|href)="(?:https?:|file:|//)')
        projects = set(re.findall(r'href="data:application/json;base64,([^"]+)"', self.html))
        self.assertEqual(len(projects), 8)
        for raw in projects:
            model = project.checked(json.loads(base64.b64decode(raw, validate=True)))
            self.assertIn(model["topology"], project.SYSTEM_TOPS)

    def test_measurement_catalog_and_acquisition_lesson(self):
        for topology in project.SYSTEM_TOPS:
            expected = project.sampling_points(topology).values()
            self.assertEqual([r[:3] for r in self.data["modes"][topology]],
                             [[p.code, p.name, p.nodes] for p in expected])
        study = project.fresh()
        points = project.sampling_points(study["topology"])
        for aperture, adjacent, full, margin in self.data["scan"]:
            study["channels"]["inverter_current"]["values"]["adc_acq_us"] = aperture
            case = adc_scan.analyze(study, points)["main"]
            row = next(r for r in case["rows"] if r.code == "IINV")
            self.assertAlmostEqual(row.adjacent_lsb, adjacent)
            self.assertAlmostEqual(row.full_lsb, full)
            self.assertAlmostEqual(case["margin_us"], margin)

    def test_replay_data(self):
        events = self.data["events"]
        self.assertEqual(len(events), 1200)
        self.assertEqual(sum(row[6] for row in events), 240)
        self.assertTrue(all(t <= ready <= isr <= load for t, ready, isr, load, *_ in events))
        self.assertEqual(len(self.data["trials"]), 16)
        self.assertTrue(all(row[1] for row in self.data["trials"][-5:]))
        self.assertEqual([v[0] for v in self.data["loop"][0]], [v[0] for v in self.data["loop"][1]])
