"""Display preferences are per user and never part of a simulation project."""

import json
import os
from pathlib import Path
from tkinter import font as tkfont

from . import project, theme

SIZES = (12, 14, 16, 18, 20, 22)
DEFAULT = 16


def preference_path():
    base = os.getenv("LOCALAPPDATA") or Path.home() / ".config"
    return Path(base) / "PCSWorkbench" / "display.json"


def read_size(path):
    if path is not None:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            size = record.get("font_px") if isinstance(record, dict) else None
            if type(size) is int and size in SIZES:
                return size
        except (OSError, ValueError):
            pass
    return DEFAULT


def save_size(path, size):
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    project.write_json(path, {"font_px": size})


def screen_font(widget, base=13, bold=False, *, compact=False):
    """Reuse named Tk fonts so displayed values and editing state survive resizing."""
    fonts = getattr(widget._root(), "pcs_fonts", None)
    return fonts.get(base, bold, compact) if fonts else theme.font(base, bold)


class Fonts:
    def __init__(self, root, size):
        self.root = root
        self.size = size
        self.limit = SIZES[-1]
        self.items = {}

    def pixels(self, base, compact):
        size = min(self.size, self.limit) if compact else self.size
        return max(11, base + size - 13)

    def get(self, base, bold=False, compact=False):
        key = base, bold, compact
        if key not in self.items:
            self.items[key] = tkfont.Font(
                root=self.root,
                family=theme.FONT,
                size=-self.pixels(base, compact),
                weight="bold" if bold else "normal",
            )
        return self.items[key]

    def resize(self, size, width):
        # Fit the transport controls without taking space away from the waveform.
        limit = min(22, max(15, (width - 140) // 55))
        if (self.size, self.limit) == (size, limit):
            return
        self.size, self.limit = size, limit
        for (base, _, compact), font in self.items.items():
            px = self.pixels(base, compact)
            if font.cget("size") != -px:
                font.configure(size=-px)
