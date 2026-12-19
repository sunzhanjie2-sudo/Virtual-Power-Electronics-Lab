"""Point measurements of one F5 trial, with the same time cursor as the event table."""

import tkinter as tk
from tkinter import ttk

import numpy as np
from .prototype import S
from .diagrams import ArchitectureCanvas
from .power_options import INTERLEAVING_MODES

ANALOG = {
    "bus_v": ("全母线电压", "bus_v", "V"),
    "vbus_feedback": ("母线 ADC 回读", "adc_v", "V"),
    "ibat_total": ("电池总电流（含预充）", "bat_a", "A"),
    "pre_a": ("预充电流", "pre_a", "A"),
    "grid_w": ("并网有功", "grid_w", "W"),
    "pv_w": ("PV 注入母线功率", "pv_w", "W"),
    "bdc_w": ("BDC 注入母线功率", "bdc_w", "W"),
    "grid_rms": ("电网电压有效值", "grid_v", "V"),
    "aux_v": ("辅助电源", "rail_v", "V"),
    "setpoint": ("并网功率给定", "setpoint_w", "W"),
    "bus_ref": ("母线目标电压", "bus_ref_v", "V"),
}
DIGITAL = {
    "battery_input": ("电池接入", 1),
    "bms": ("BMS 应答", 4),
    "dc_enabled": ("BDC 使能", 64),
    "ac_enabled": ("并网桥使能", 128),
}
RELAYS = {"kpre": ("Kpre 预充", 1), "bat_relay": ("Kbat 电池", 2), "grid_relay": ("Kgrid 并网", 4)}
NAMES = {key: item[0] for key, item in {**ANALOG, **DIGITAL, **RELAYS}.items()}
TILES = ("battery_input", "aux_v", "bms", "kpre", "bat_relay", "dc_enabled", "grid_relay", "ac_enabled")


def channels(a):
    """Resolve commands separately from feedback. Do not draw a zero for an invalid conversion."""
    out = {k: (n, u, a[:, S[col]]) for k, (n, col, u) in ANALOG.items()}
    label, unit, adc = out["vbus_feedback"]
    out["vbus_feedback"] = (label, unit, np.where(a[:, S["code"]] >= 0, adc, np.nan))

    def flag(col, mask):
        return ((a[:, S[col]].astype(int) & mask) != 0).astype(float)

    for k, (n, b) in DIGITAL.items():
        out[k] = (n, "", flag("io", b))
    for k, (n, b) in RELAYS.items():
        out[k] = (n + " 触点", "", flag("contacts", b))
        out[k + "_cmd"] = (n + " 命令", "", flag("command", b))
    return out


def envelope(y, width):
    """Keep both extrema of each horizontal bin, including the last partial bin."""
    stride = max(1, len(y) // max(1, width))
    if stride < 3:
        return np.arange(len(y))
    n = len(y) // stride
    groups = y[: n * stride].reshape(-1, stride)
    base = np.arange(n) * stride
    return np.unique(
        np.r_[0, base + groups.argmin(1), base + groups.argmax(1), np.arange(n * stride, len(y)), len(y) - 1]
    )


def relay_edges(cmd, feedback):
    """Pair a changed command with its first matching contact edge, never across a reversal."""
    edges = np.flatnonzero(np.diff(cmd)) + 1
    for start, end in zip(edges, np.r_[edges[1:], len(cmd)]):
        if feedback[start - 1] == cmd[start]:
            continue
        matches = np.flatnonzero(feedback[start:end] == cmd[start])
        if matches.size:
            yield start, start + matches[0]


class TrialProbes:
    def __init__(self, w, page):
        self.w = w
        self.page = page
        self.keys = ["bus_v", "ibat_total"]
        self.data = {}
        self.bounds = None
        bar = ttk.Frame(page, padding=4)
        bar.pack(fill="x")
        self.picker = ttk.Combobox(
            bar, state="readonly", values=tuple(NAMES.values()), width=21, font=("Microsoft YaHei UI", -13)
        )
        self.picker.current(0)
        self.picker.bind("<<ComboboxSelected>>", lambda _: self.pick(list(NAMES)[self.picker.current()]))
        self.picker.pack(side="left")
        self.zoom = ttk.Combobox(
            bar,
            state="readonly",
            width=13,
            font=("Microsoft YaHei UI", -13),
            values=("全程", "前后 250 ms", "前后 25 ms", "前后 2 ms"),
        )
        self.zoom.current(0)
        self.zoom.pack(side="left", padx=6)
        self.zoom.bind("<<ComboboxSelected>>", self.draw)
        pane = ttk.Panedwindow(page, orient="vertical")
        pane.pack(fill="both", expand=True)
        self.c = ArchitectureCanvas(pane, topology="dc_single", flows=False, height=280, width=550)
        p = w.data["power"]["dc_single"]
        self.c.set_phase_count(int(p["phases"]))
        self.c.set_switch_device(("mosfet", "igbt")[int(p.get("switch_device", 0))])
        self.c.set_interleaving(INTERLEAVING_MODES[int(p.get("bdc_interleave", 0))])
        self.c.probes.setup(self.pick, available=set(NAMES), read=self.read)
        self.graph = tk.Canvas(pane, bg="white", height=225, width=550, highlightthickness=0)
        pane.add(self.c, weight=3)
        pane.add(self.graph, weight=2)
        for text, fn in (("全图", self.c.fit), ("＋", self.c.zoom_in), ("－", self.c.zoom_out)):
            ttk.Button(bar, text=text, width=5, command=fn).pack(side="right", padx=2)
        ttk.Label(
            bar, text="点测 / Shift 对比　·　紫色为状态，橙色为功率　·　整机总览间隔 0.1 ms"
        ).pack(side="left", padx=5)
        self.graph.bind("<Configure>", self.draw)
        self.graph.bind("<Button-1>", self.scrub)
        self.graph.bind("<B1-Motion>", self.scrub)

    def load(self, a):
        self.data = channels(a)
        self.bounds = None
        self.c.probes.hide_tip()
        self.c.probes.selected = set(self.keys)
        self.c.probes.paint()

    def read(self, key):
        if key not in self.data:
            return ""
        _, u, values = self.data[key]
        value = values[self.w.tick]
        if not np.isfinite(value):
            return "未就绪"
        if key in RELAYS:
            return f"命令 {int(self.data[key + '_cmd'][2][self.w.tick])} / 触点 {int(value)}"
        return f"{value:.5g} {u}"

    def pick(self, key, add=False, ctrl=False):
        if key not in self.data:
            return
        self.w.pause()
        if key in RELAYS:
            self.keys = [key + "_cmd", key]
        elif add and key in self.keys and len(self.keys) > 1:
            self.keys.remove(key)
        elif add and key not in self.keys:
            self.keys = [self.keys[-1], key]
        else:
            self.keys = [key]
        self.picker.set(NAMES[self.keys[-1].removesuffix("_cmd")])
        self.c.probes.selected = set(self.keys)
        self.c.probes.paint()
        self.draw()

    def tile(self, event):
        i = int((event.x - 7) * 8 / max(1, self.w.canvas.winfo_width() - 14))
        if 0 <= i < len(TILES):
            self.w.book.select(self.page)
            self.pick(TILES[i])

    def scrub(self, e):
        if self.bounds:
            self.w.pause()
            lo, hi = self.bounds
            f = max(0, min(1, (e.x - 72) / max(1, self.graph.winfo_width() - 92)))
            self.w.seek(round(lo + (hi - lo) * f))

    def draw(self, _=None):
        c = self.graph
        width, h = c.winfo_width(), c.winfo_height()
        if not self.data or width < 200 or h < 90:
            return
        w = self.w
        span = (w.stop_tick, 2500, 250, 20)[self.zoom.current()]
        lo, hi = self.bounds = max(0, w.tick - span), min(w.stop_tick, w.tick + span)
        c.delete("all")
        dx = (width - 92) / max(1, hi - lo)
        self.lane = (h - 24) / len(self.keys)
        for n in range(6):
            x = 72 + n * (width - 92) / 5
            c.create_line(x, 10, x, h - 24, fill="#e5edf6")
            c.create_text(
                x,
                h - 11,
                anchor="e" if n == 5 else "center",
                text=f"{(lo + n * (hi - lo) / 5) / 10:g}",
                fill="#4d6581",
                font=("Microsoft YaHei UI", -12),
            )
        c.create_text(24, h - 11, text="ms", fill="#4d6581", font=("Microsoft YaHei UI", -12))
        for ev in w.r["events"]:
            if ev["kind"] in ("状态", "故障") and lo <= ev["tick"] <= hi:
                x = 72 + dx * (ev["tick"] - lo)
                c.create_line(
                    x, 6, x, h - 24, fill="#cc4343" if ev["kind"] == "故障" else "#afc4da", dash=(2, 4)
                )
        for i, key in enumerate(self.keys):
            _, unit, values = self.data[key]
            y = values[lo : hi + 1]
            top, bottom = 23 + i * self.lane, (i + 1) * self.lane - 8
            valid = np.isfinite(y)
            if not valid.any():
                continue
            low, high = min(0, np.nanmin(y)), max(0, np.nanmax(y))
            if high - low < 1e-8:
                high = low + 1
            for v, pos in ((low, bottom), (high, top)):
                c.create_line(72, pos, width - 20, pos, fill="#e0e9f3")
                c.create_text(
                    63, pos, text=f"{v:.5g}", anchor="e", fill="#536b86", font=("Microsoft YaHei UI", -12)
                )
            edges = np.flatnonzero(np.diff(np.r_[False, valid, False]))
            for start, end in zip(edges[::2], edges[1::2]):
                if unit:
                    idx = start + envelope(y[start:end], width - 92)
                    xx = idx
                else:
                    transitions = np.flatnonzero(np.diff(y[start:end])) + 1 + start
                    xx = np.r_[start, np.repeat(transitions, 2), end - 1]
                    idx = xx.copy()
                    idx[1:-1:2] -= 1
                if len(idx) < 2:
                    continue
                coords = np.column_stack(
                    (72 + dx * xx, bottom - (y[idx] - low) * (bottom - top) / (high - low))
                )
                c.create_line(*coords.ravel().tolist(), width=2, fill=("#156aca", "#008578")[i])
        self.pairs = []
        if self.keys[-1] in RELAYS and self.keys[0] == self.keys[-1] + "_cmd":
            cmd, fb = (self.data[k][2] for k in self.keys)
            self.pairs = [(a, b) for a, b in relay_edges(cmd, fb) if a >= lo and b <= hi]
        self.refresh()

    def refresh(self):
        if not self.data:
            return
        if not self.bounds or not self.bounds[0] <= self.w.tick <= self.bounds[1]:
            self.draw()
            return
        c = self.graph
        lo, hi = self.bounds
        c.delete("point")
        if self.pairs:
            a, b = min(self.pairs, key=lambda pair: abs(pair[0] - self.w.tick))
            title = "吸合" if self.data[self.keys[0]][2][a] else "释放"
            c.create_text(
                c.winfo_width() - 18,
                3,
                anchor="ne",
                text=f"{title}   {a / 10:g} → {b / 10:g} ms      Δt = {(b - a) / 10:g} ms",
                fill="#a06009",
                font=("Microsoft YaHei UI", -13, "bold"),
                tags="point",
            )
        x = 72 + (c.winfo_width() - 92) * (self.w.tick - lo) / max(1, hi - lo)
        c.create_line(x, 2, x, c.winfo_height() - 23, fill="#e78b10", width=2, tags="point")
        for i, key in enumerate(self.keys):
            label, unit, values = self.data[key]
            val = values[self.w.tick]
            text = f"{val:.6g} {unit}" if np.isfinite(val) else "未就绪"
            c.create_text(
                75,
                2 + i * self.lane,
                anchor="nw",
                fill=("#156aca", "#008578")[i],
                text=label + "    " + text,
                font=("Microsoft YaHei UI", -14, "bold"),
                tags="point",
            )
