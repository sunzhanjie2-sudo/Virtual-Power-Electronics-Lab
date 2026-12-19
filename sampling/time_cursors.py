"""Time cursors snapped to sorted waveform samples or actual ADC/PWM event timestamps."""

from bisect import bisect_left
import tkinter as tk
from tkinter import ttk

from . import theme


def nearest_index(times, value):
    if not len(times):
        return None
    right = bisect_left(times, value)
    if right == len(times) or (right and value - times[right - 1] <= times[right] - value):
        return right - 1
    return right


COLORS = {"A": "#1464aa", "B": "#a24720"}


class EventCursors:
    def __init__(self, parent, view):
        self.view = view
        self.a = self.b = self.event = self.geometry = None
        self.capture = []
        self.loads = []
        self.active = tk.StringVar(parent, "A")
        bar = ttk.Frame(parent, style="SystemCard.TFrame")
        bar.pack(fill="x", pady=(4, 1))
        for label, key in (("A 采样", "A"), ("B 装载", "B")):
            ttk.Radiobutton(bar, text=label, variable=self.active, value=key).pack(side="left")
        ttk.Button(bar, text="放大到中断", command=self.zoom, style="SystemMini.TButton").pack(side="right")
        self.readout = tk.StringVar(parent, "")
        ttk.Label(
            parent, textvariable=self.readout, foreground=theme.MUTED, style="SamplingCard.TLabel"
        ).pack(anchor="w")

    def bind_result(self, result):
        self.events = result["events"] if result else []
        self.capture = [e.capture for e in self.events]
        self.loads = sorted(e.load for e in self.events if e.load is not None)
        self.geometry = None
        if self.events:
            self.pair(next((e for e in self.events if e.load is not None), self.events[0]))
        else:
            self.a = self.b = self.event = None
            self.readout.set("无有效事件")

    def pair(self, event):
        self.a, self.b, self.event = event.capture, event.load, event
        self.active.set("A")
        self._describe()

    def zoom(self):
        if self.a is not None:
            self.view.window.set("游标所在中断")
            self.view.tabs.select(0)
            self.view.draw()

    def _describe(self):
        start = f"A {self.a / 1e6:.3f} µs"
        if self.b is None:
            self.readout.set(f"{start}    B 无生效沿 · {self.event.status}")
            return
        same = self.event is not None and self.b == self.event.load
        self.readout.set(
            f"{start}    B {self.b / 1e6:.3f} µs    {'同拍延迟' if same else '跨拍 Δt'} {(self.b - self.a) / 1e6:+.3f} µs"
        )

    def paint(self, start, end, left, right, height):
        self.geometry = (start * 1e9, end * 1e9, left, right, height)
        self._overlay()

    def _overlay(self):
        c = self.view.canvas
        c.delete("ab")
        if self.geometry is None:
            return
        start, end, left, right, h = self.geometry
        for key, value in (("A", self.a), ("B", self.b)):
            if value is None or not start <= value <= end:
                continue
            x = left + (value - start) * (right - left) / (end - start)
            c.create_line(x, 27, x, h - 25, fill=COLORS[key], dash=(5, 3), tags="ab")
            c.create_text(
                x + (3 if key == "B" else -3),
                h - 35,
                text=key,
                fill=COLORS[key],
                anchor="w" if key == "B" else "e",
                font=theme.font(12, True),
                tags="ab",
            )

    def click(self, event):
        if self.geometry is None:
            return
        s, e, l, r, _ = self.geometry
        nearby = [
            (abs(l + (v - s) * (r - l) / (e - s) - event.x), key)
            for key, v in (("A", self.a), ("B", self.b))
            if v is not None
        ]
        if nearby and min(nearby)[0] <= 6:
            distances = sorted(nearby)
            if len(distances) == 1 or distances[1][0] - distances[0][0] > 2:
                self.active.set(distances[0][1])
        self.drag(event)

    def drag(self, event):
        if self.geometry is None or not self.capture:
            return
        start, end, left, right, _ = self.geometry
        tick = round(start + (end - start) * max(0, min(1, (event.x - left) / (right - left))))
        if self.active.get() == "A":
            self.pair(self.events[nearest_index(self.capture, tick)])
        elif self.loads:
            self.b = self.loads[nearest_index(self.loads, tick)]
            self._describe()
        self._overlay()
