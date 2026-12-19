import tempfile
import unittest
from pathlib import Path

from sampling import display


class DisplayPreferences(unittest.TestCase):
    def test_save_and_reload_each_size(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "new" / "display.json"
            self.assertEqual(display.read_size(path), 16)
            for size in display.SIZES:
                display.save_size(path, size)
                self.assertEqual(display.read_size(path), size)

    def test_bad_preference_uses_default(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "display.json"
            for text in ('{"font_px": 400}', '{"font_px": "20"}', '[]', '{"font_px":'):
                path.write_text(text, encoding="utf-8")
                self.assertEqual(display.read_size(path), display.DEFAULT)
            self.assertEqual(display.read_size(None), display.DEFAULT)

    def test_small_window_limits_toolbar_only(self):
        fonts = display.Fonts(None, 16)
        fonts.resize(22, 1000)
        self.assertEqual(fonts.pixels(13, False), 22)
        self.assertLess(fonts.pixels(13, True), 22)
        fonts.resize(22, 1560)
        self.assertEqual(fonts.pixels(13, True), 22)
