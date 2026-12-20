"""Interactive power-stage network experiments, isolated from the project and DSP trial."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import math
from pathlib import Path
from time import strftime
import tkinter as tk
from tkinter import filedialog, ttk, messagebox
from types import SimpleNamespace

import numpy as np

from . import circuit, power_spice, project, network, network_examples as demos
from .circuit_view import (
    NetworkCanvas,
    label,
    button,
    FONT,
    BLUE,
    TEAL,
    SUB,
    INK,
    WASH,
    PAPER,
    EDGE,
)
from .network_report import COLORS, reduce_trace

NIGHT = "#0c1929"
NAVY = "#142c46"
MUTED = "#a1bdd7"
MINT = "#5ae4ce"
SOURCES = {"current": "当前工程 · 主功率快照", **demos.EXAMPLES}
KIND_NAMES = dict(
    zip(
        network.KINDS,
        (
            "电阻",
            "电感",
            "电容",
            "电压源",
            "电流源",
            "二极管",
            "MOSFET",
            "IGBT",
            "光伏源",
        ),
    )
)


def drawing(model):
    parts = {}
    for ref, p in model.parts.items():
        kind = p["kind"]
        parts[ref] = circuit.Part(
            ref,
            "bi" if kind in ("pv", "current") else kind,
            "",
            KIND_NAMES[kind],
            tuple(p["nodes"]),
            p["value"] or p.get("amp", 0),
            network.UNITS[kind],
            p.get("series_ohm"),
        )
    spec = model.document.get("layout")
    if not isinstance(spec, dict):
        spec = {}
    # Untrusted placement hints must never determine electrical connectivity.
    top = spec.get("topology")
    if (
        isinstance(top, str)
        and top in project.TOPS
        and isinstance(spec.get("power"), dict)
    ):
        try:
            n = circuit.compile_power(top, spec["power"])
            if n.parts.keys() == parts.keys() and all(
                (p.kind, p.nodes) == (n.parts[r].kind, n.parts[r].nodes)
                for r, p in parts.items()
            ):
                return (
                    SimpleNamespace(parts=parts),
                    power_spice.compiled_network(n),
                    "原理图",
                )
        except (KeyError, ArithmeticError, TypeError, ValueError, IndexError):
            pass
    symbols = {}
    flags = {}
    wires = {}

    def pins(ref, *pts):
        symbols[ref] = SimpleNamespace(pins=pts)

    def wire(net, *pts):
        for a, b in zip(pts, pts[1:]):
            wires[a, b] = net

    def flag(net, a, b):
        wire(net, a, b)
        flags[b] = net

    def finish(title):
        return (
            SimpleNamespace(parts=parts),
            SimpleNamespace(
                wire_nets=wires, sheet=SimpleNamespace(symbols=symbols, flags=flags)
            ),
            title,
        )

    template = spec.get("template")
    if template in ("buck", "boost"):
        base = demos.converter(template)["parts"]
        if len(parts) == len(base) and all(
            p["ref"] in parts
            and parts[p["ref"]].nodes == tuple(p["nodes"])
            and parts[p["ref"]].kind == p["kind"]
            for p in base
        ):
            pins("V1", (60, 188), (60, 308))
            pins("R1", (850, 188), (850, 308))
            pins("C1", (645, 188), (645, 308))
            wire("IN", (60, 188), (60, 80), (157, 80))
            wire("OUT", (562, 80), (645, 80), (850, 80), (850, 188))
            wire("OUT", (645, 80), (645, 188))
            wire(
                "0",
                (60, 308),
                (60, 410),
                (355, 410),
                (645, 410),
                (850, 410),
                (850, 308),
            )
            wire("0", (645, 308), (645, 410))
            wire("0", (355, 410), (355, 308))
            wire("SW", (277, 80), (355, 80), (442, 80))
            wire("SW", (355, 80), (355, 188))
            if template == "buck":
                pins("Q1", (157, 80), (217, 145), (277, 80))
                flag("G_Q", (217, 145), (217, 174))
                pins("D1", (355, 308), (355, 188))
                pins("L1", (442, 80), (562, 80))
            else:
                pins("L1", (157, 80), (277, 80))
                pins("Q1", (355, 188), (290, 248), (355, 308))
                flag("G_Q", (290, 248), (252, 248))
                pins("D1", (442, 80), (562, 80))
            flags.update(
                {(60, 80): "IN", (355, 80): "SW", (850, 80): "OUT", (645, 410): "0"}
            )
            return finish("原理图")
    # An arbitrary edited network is laid out by pin, preserving each named connection.
    columns = max(1, math.ceil(math.sqrt(len(parts) * 0.93)))
    for i, (ref, p) in enumerate(parts.items()):
        x, y = (i % columns) * 390, (i // columns) * 310
        a, b = (x, y - 59), (x, y + 59)
        if len(p.nodes) == 3:
            g = x - 72, y
            pins(ref, a, g, b)
            flag(p.nodes[1], g, (x - 130, y))
        else:
            pins(ref, a, b)
        flag(p.nodes[0], a, (x, y - 106))
        flag(p.nodes[-1], b, (x, y + 106))
    return finish("端子图 · 同名相连")


class Scope(tk.Canvas):
    def __init__(self, parent, view):
        super().__init__(
            parent,
            bg=NIGHT,
            width=440,
            height=310,
            highlightthickness=0,
            cursor="crosshair",
        )
        self.view = view
        self.record = None
        self.previous = None
        self.page = 0
        self.drag = None
        self.bind("<Configure>", lambda e: self.paint())
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<B1-Motion>", self.move)
        self.bind("<ButtonRelease-1>", self.release)
        self.bind("<MouseWheel>", self.zoom)
        self.bind("<Motion>", lambda e: self.read_at(e.x))
        self.bind("<Double-Button-1>", lambda e: self.fit())
        self.bind("<Button-3>", lambda e: self.remove(e.y))

    def show(self, record, previous):
        self.previous = previous
        self.record = record
        self.fit()

    def fit(self, tail=False):
        if self.record:
            self.end = self.record.model.stop
            drives = self.record.model.drivers
            self.begin = (
                max(0, self.end - 1e6 / drives[0]["hz"]) if tail and drives else 0
            )
            self.time = self.end
        self.paint()

    def tx(self, x):
        return self.begin + np.clip((x - self.left) / self.span, 0, 1) * (
            self.end - self.begin
        )

    def remove(self, y):
        if self.record and self.top <= y < self.bottom:
            index = min(len(self.visible) - 1, int((y - self.top) / self.pitch))
            self.view.toggle(self.visible[index], True)

    def page_next(self):
        if not self.record:
            return
        self.page = (self.page + 1) % self.pages
        self.paint()

    def press(self, e):
        self.drag = None
        if not self.record:
            return
        if e.x < self.left:
            self.remove(e.y)
        else:
            self.drag = e.x

    def move(self, e):
        if self.drag is not None:
            self.delete("range")
            self.create_rectangle(
                self.drag,
                self.top,
                e.x,
                self.bottom,
                outline=MINT,
                dash=(4, 2),
                tags="range",
            )

    def release(self, e):
        self.delete("range")
        x = self.drag
        self.drag = None
        if self.record and x is not None and abs(x - e.x) > 7:
            a, b = sorted((self.tx(x), self.tx(e.x)))
            if b - a > 1e-6:
                self.begin, self.end = a, b
                self.paint()

    def zoom(self, e):
        if not self.record:
            return
        full = self.record.model.stop
        dt = self.end - self.begin
        nxt = min(full, max(full / 1e6, dt * (0.65 if e.delta > 0 else 1 / 0.65)))
        t = self.tx(e.x)
        self.begin = min(max(0, t - (t - self.begin) * nxt / dt), full - nxt)
        self.end = min(self.begin + nxt, full)
        self.paint()

    def paint(self):
        self.delete("all")
        if not self.record:
            self.view.pages_btn.configure(state="disabled")
            self.create_text(
                self.winfo_width() / 2,
                self.winfo_height() / 2,
                text="等待网络求解",
                fill=MUTED,
                font=(FONT, -16),
            )
            return
        w, h = self.winfo_width(), self.winfo_height()
        self.left, self.top, self.bottom = (
            min(182, max(126, int(w * 0.244))),
            30,
            max(40, h - 29),
        )
        self.span = max(5, w - self.left - 24)
        self.capacity = max(1, min(8, int((self.bottom - self.top) / 65)))
        self.pages = math.ceil(len(self.view.keys) / self.capacity)
        self.page = min(self.page, self.pages - 1)
        self.visible = self.view.keys[
            self.page * self.capacity : (self.page + 1) * self.capacity
        ]
        self.view.pages_btn.configure(
            text=f"{self.page + 1}/{self.pages} ›" if self.pages > 1 else "1/1",
            state="normal" if self.pages > 1 else "disabled",
        )
        self.pitch = (self.bottom - self.top) / len(self.visible)
        self.create_rectangle(
            0, self.top, self.left, self.bottom, fill="#102237", outline=""
        )
        for j in range(11):
            x = self.left + self.span * j / 10
            self.create_line(
                x, self.top, x, self.bottom, fill="#2d435c" if j % 5 == 0 else "#1b3046"
            )
            if self.span > 615 or j % 2 == 0:
                self.txt(x, self.bottom + 14, f"{self.tx(x):.6g}", MUTED, 11, "center")
        prev = self.previous if self.view.overlay.get() else None
        self.txt(
            w - 12,
            14,
            ("灰色为上次  ·  " if prev else "")
            + f"{(self.end - self.begin) / 10:.5g} µs/div",
            MUTED,
            12,
            "e",
        )
        self.readings = []
        for i, k in enumerate(self.visible):
            col = COLORS[(i + self.page * self.capacity) % 8]
            top = self.top + i * self.pitch
            mid = top + self.pitch / 2
            self.create_line(0, top, w, top, fill="#29405a")
            self.create_line(self.left, mid, w - 24, mid, fill="#23384d", dash=(3, 5))
            self.create_line(2, top + 1, 2, top + self.pitch, fill=col, width=3)
            self.txt(
                12,
                mid - min(29, self.pitch * 0.26),
                k,
                col,
                13 if len(k) < 18 else 11,
                bold=True,
                width=self.left - 13,
            )
            curves = []
            unit = network.unit(k)
            for r in (prev, self.record):
                if r is None:
                    continue
                try:
                    values = r.signal(k)
                except ValueError:
                    continue
                lo = max(0, np.searchsorted(r.t, self.begin) - 1)
                hi = np.searchsorted(r.t, self.end, "right") + 1
                if r.t[-1] < self.begin:
                    continue
                last = min(self.end, r.t[-1])
                ts = r.t[lo:hi]
                ys = values[lo:hi]
                if ts[0] < self.begin or ts[-1] > last:
                    ys = ys.copy()
                    if ts[0] < self.begin:
                        ys[0] = np.interp(self.begin, ts, values[lo:hi])
                    if ts[-1] > last:
                        ys[-1] = np.interp(last, ts, values[lo:hi])
                    ts = np.clip(ts, self.begin, last)
                curves.append((ts, ys, "#8795ad" if r is prev else col))
            low = min(y.min() for _, y, _ in curves)
            high = max(y.max() for _, y, _ in curves)
            scale = self.pitch * 0.69 / max(high - low, 1e-9 * max(1, abs(high)))
            for ts, ys, color in curves:
                if len(ts) < 2:
                    continue
                idx = reduce_trace(ys, self.span)
                xs = self.left + (ts[idx] - self.begin) * (
                    self.span / (self.end - self.begin)
                )
                py = mid - (ys[idx] - (high + low) * 0.5) * scale
                self.create_line(
                    *np.column_stack((xs, py)).ravel().tolist(), fill=color, width=1.25
                )
            if self.pitch >= 72:
                pp = np.ptp(curves[-1][1])
                self.txt(12, mid + 23, f"Δpp   {pp:.5g} {unit}", MUTED, 12)
            ident = self.txt(
                12, mid + (0 if self.pitch >= 72 else 9), "", PAPER, 14, bold=True
            )
            self.readings.append((ident, values, unit))
        self.create_line(0, self.bottom, w, self.bottom, fill="#324961")
        self.time = min(self.end, max(self.begin, self.time))
        self.read_at(
            self.left + self.span * (self.time - self.begin) / (self.end - self.begin)
        )

    def txt(self, x, y, s, col, size, anchor="w", bold=False, **kwargs):
        return self.create_text(
            x,
            y,
            text=s,
            fill=col,
            anchor=anchor,
            font=(FONT, -size, "bold" if bold else "normal"),
            **kwargs,
        )

    def read_at(self, x):
        if not self.record or x < self.left:
            return
        self.delete("cursor")
        self.time = self.tx(x)
        self.txt(12, 14, f"A    {self.time:.7g} µs", MINT, 13, bold=True, tags="cursor")
        self.create_line(
            min(x, self.left + self.span),
            self.top,
            min(x, self.left + self.span),
            self.bottom,
            fill="#cbdbe9",
            dash=(4, 4),
            tags="cursor",
        )
        t = self.record.t
        i = max(0, np.searchsorted(t, self.time, "right") - 1)
        for item, values, unit in self.readings:
            v = values[i]
            if i + 1 < len(t):
                v += (values[i + 1] - v) * (self.time - t[i]) / (t[i + 1] - t[i])
            self.itemconfigure(item, text=f"{v:.6g} {unit}")


def strip(parent, bg=PAPER, side="top"):
    f = tk.Frame(parent, bg=bg)
    f.pack(side=side, fill="x")
    return f


def action(parent, name, call, bg=WASH, fg=BLUE, side="left", size=14):
    b = button(parent, name, call, bg=bg, fg=fg, size=size)
    b.pack(side=side, padx=2, pady=4)
    return b


def combo(parent, values, width, state="readonly"):
    c = ttk.Combobox(
        parent, values=tuple(values), state=state, font=(FONT, -14), width=width
    )
    c.pack(side="left", padx=5)
    return c


def entry(parent, text, width=9):
    field = tk.Entry(
        parent,
        width=width,
        relief="flat",
        highlightthickness=1,
        highlightbackground="#bed1e2",
        bg=PAPER,
        fg=INK,
        font=("Consolas", -16),
    )
    field.insert(0, text)
    field.pack(side="left", padx=5, ipady=4)
    return field


def size_window(win, w, h):
    sx, sy = win.winfo_screenwidth(), win.winfo_screenheight()
    w, h = min(w, sx - 25), min(h, sy - 95)
    win.geometry(f"{w}x{h}+{(sx - w) // 2}+{max(0, (sy - h - 50) // 2)}")


class NetworkLab(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root, bg=EDGE)
        self.app = app
        self.title("通用开关网络  ·  虚拟电力电子实验室")
        size_window(self, 1640, 945)
        self.minsize(1080, 620)
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.pending = None
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<F5>", lambda e: self.run())
        self.bind("<Escape>", lambda e: None if self.future else self.inspect())
        self.regions = {}
        self.status = tk.StringVar()
        self.overlay = tk.BooleanVar(value=True)
        self.record = None
        self.doc = None
        self.fields = {}
        self.current = None
        self.ref = self.node = None
        head = strip(self, NAVY)
        label(head, "通用开关网络", 19, PAPER, True).pack(side="left", padx=14, pady=11)
        self.source = combo(head, SOURCES.values(), 26)
        self.source.bind(
            "<<ComboboxSelected>>",
            lambda e: self.load(list(SOURCES)[self.source.current()]),
        )
        for name, call in (
            ("打开", self.open_doc),
            ("保存网络", self.save),
            ("器件与接线", self.edit),
            ("PWM 与反馈", lambda: self.edit(True)),
            ("整机闭环", self.closed_loop),
        ):
            action(head, name, call, "#233f5c", PAPER)
        action(head, "导出试验", self.export, TEAL, PAPER, "right").pack_configure(
            padx=10
        )
        tools = strip(self)
        action(tools, "▶   运行   F5", self.run, BLUE, PAPER).pack_configure(
            padx=10, pady=7
        )
        label(tools, "时长 / µs", 14, SUB).pack(side="left")
        self.stop = entry(tools, "")
        label(tools, "最大步长 / ns", 14, SUB).pack(side="left")
        self.step = entry(tools, "")
        action(tools, "半步复核", self.refine)
        self.summary = label(tools, "", 13, TEAL, True)
        self.summary.pack(side="right", padx=12)
        for w in (self.stop, self.step):
            w.bind("<Return>", lambda e: self.run())
            w.bind("<KeyRelease>", self.changed)
        foot = strip(self, WASH, "bottom")
        self.message = label(foot, "", 14, INK, textvariable=self.status)
        self.message.pack(side="left", padx=12, pady=7, fill="x", expand=True)
        split = tk.PanedWindow(
            self,
            orient="horizontal",
            bg=EDGE,
            sashwidth=6,
            borderwidth=0,
            relief="flat",
        )
        split.pack(expand=True, fill="both", padx=4, pady=4)
        left = tk.Frame(split, bg=PAPER)
        right = tk.Frame(split, bg=NIGHT)
        split.add(left, minsize=505, width=505, stretch="always")
        split.add(right, minsize=490, width=559, stretch="always")
        bar = strip(left, WASH)
        self.caption = label(bar, "", 15, INK, True)
        for name, fn in (
            ("全图", lambda: self.canvas.fit("全图")),
            ("＋", lambda: self.canvas.zoom(1.28)),
            ("－", lambda: self.canvas.zoom(1 / 1.28)),
        ):
            action(bar, name, fn, side="right")
        self.factor = label(bar, "", 12, SUB)
        self.factor.pack(side="right")
        self.caption.pack(side="left", padx=10)
        tips = strip(left, "#ecf6fc", "bottom")
        label(
            tips,
            "独立功率试验   /   工程使用预置工作点，未接入整机启停与双 DSP。",
            13,
            SUB,
        ).pack(side="left", padx=9, pady=6)
        self.params = strip(left, WASH, "bottom")
        pick = strip(left, WASH, "bottom")
        self.selector = combo(pick, [], 15)
        self.selector.bind(
            "<<ComboboxSelected>>", lambda e: self.choose(self.selector.get(), False)
        )
        action(pick, "测电流", lambda: self.toggle(f"I({self.ref})"))
        action(
            pick,
            "测端压",
            lambda: self.toggle(network.terminal(self.model.parts[self.ref])),
        )
        self.gate_btn = action(
            pick,
            "测门极",
            lambda: self.toggle(f"G({self.model.parts[self.ref]['nodes'][1]})"),
        )
        action(pick, "改参数并运行", self.run, TEAL, PAPER, "right").pack_configure(
            padx=6
        )
        self.details = label(left, "", 14, TEAL, True)
        self.details.pack(side="bottom", fill="x", padx=10, pady=6)
        self.canvas = NetworkCanvas(left, self)
        self.canvas.pack(expand=True, fill="both")
        bar = strip(right, NAVY)
        label(bar, "示波器", 16, MINT, True).pack(side="left", padx=10)
        action(bar, "全程", self.fit, "#213f5f", PAPER, "right")
        action(bar, "末周期", lambda: self.fit(True), "#213f5f", PAPER, "right")
        self.compare = tk.Checkbutton(
            bar,
            text="叠加上次",
            variable=self.overlay,
            bg=NAVY,
            selectcolor=NIGHT,
            fg=MUTED,
            activebackground=NAVY,
            activeforeground=PAPER,
            font=(FONT, -14),
            command=lambda: self.scope.paint(),
        )
        self.compare.pack(side="right", padx=7)
        self.count = label(bar, "", 13, MUTED)
        self.count.pack(side="left")
        hint = strip(right, NAVY, "bottom")
        label(
            hint, "点线测电压，点器件测电流  ·  框选或滚轮缩放，点通道名移除", 13, MUTED
        ).pack(side="left", padx=10, pady=7)
        tools = strip(right, NAVY, "bottom")
        self.probe = combo(tools, [], 23, "normal")
        self.probe.bind("<Return>", lambda e: self.toggle(self.probe.get().strip()))
        action(
            tools,
            "＋ 测点",
            lambda: self.toggle(self.probe.get().strip()),
            "#214a66",
            MINT,
        )
        action(tools, "默认", self.defaults, "#213f5f", PAPER)
        self.pages_btn = action(
            tools, "1/1", lambda: self.scope.page_next(), "#213f5f", PAPER, "right", 13
        )
        self.scope = Scope(right, self)
        self.scope.pack(expand=True, fill="both")
        self.load("bdc")

    def changed(self, e):
        if e.keysym != "Return" and not self.future:
            self.say("输入有变动时请按 F5 更新，当前曲线仍对应上次运行。", SUB)

    def say(self, text, color=INK):
        self.status.set(text)
        self.message.configure(fg=color)

    def closed_loop(self):
        from .bench_logic import supported
        if not supported(self.app.data):
            self.say("整机闭环要求工程采用直流耦合单相 HERIC 和同步电池桥。",SUB)
            return
        bench=self.app.open_bench()
        if bench:
            self.iconify()
            bench.open_closed()

    def close(self):
        if self.pending:
            self.after_cancel(self.pending)
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.destroy()

    def fit(self, tail=False):
        self.scope.fit(tail)

    def busy(self):
        if self.future:
            self.say("正在计算或写入，请稍候。", SUB)
            return True
        return False

    def load(self, key):
        self.source.set(SOURCES.get(self.current, "自定义网络"))
        if self.busy():
            return
        try:
            doc = (
                demos.from_project(self.app.data)
                if key == "current"
                else demos.example(key)
            )
            self.set_doc(doc, key)
        except (ValueError, KeyError, TypeError, ArithmeticError) as e:
            self.say(str(e), "#bb421e")

    def set_doc(self, doc, key=None, compare=False):
        model = network.Model(doc)
        net, bench, caption = drawing(model)
        old = self.record if compare else None
        self.current = key
        if not compare:
            self.initial_probes = list(model.probes)
        elif not all(
            item in model.names or item in model.probes for item in self.initial_probes
        ):
            self.initial_probes = list(model.probes)
        self.source.set(SOURCES.get(key, "自定义 · " + model.title))
        self.doc = model.document
        self.model = model
        self.net, self.bench, self.sheet = net, bench, bench.sheet
        self.caption.configure(
            text=f"{caption}   ·   {len(net.parts)} 器件   /   {len(model.nodes) - 1} 节点"
        )
        self.keys = list(model.probes)
        self.probe.configure(values=model.names)
        self.probe.set(
            next((x for x in model.names if x not in self.keys), model.names[0])
        )
        self.selector.configure(values=model.refs)
        self.ref = (
            self.ref
            if compare and self.ref in net.parts
            else next(
                (x for x, p in model.parts.items() if p["kind"] == "ind"), model.refs[0]
            )
        )
        self.node = None
        self.inspect()
        self.record = None
        if not compare:
            self.scope.page = 0
        self.scope.show(None, None)
        if not compare:
            self.canvas.fit("全图")
        else:
            self.canvas.paint()
        for field, v in ((self.stop, model.stop), (self.step, model.step)):
            field.delete(0, "end")
            field.insert(0, f"{v:.13g}")
        self.count.configure(text="")
        self.summary.configure(text="求解中…")

        def done(r):
            self.record = r
            self.scope.show(r, old)
            self.stats()
            self.say(
                f"{model.title}   ·   {len(r.t):,} 个记录点   ·   {r.meta['changes']:,} 次驱动变化   ·   仅使用本窗口的副本。",
                TEAL,
            )

        self.submit(lambda: network.run(model.document), done, "求解开关网络…")

    def toggle_inputs(self, enable):
        for field in (self.stop, self.step, *(w for w, _, _ in self.fields.values())):
            field.configure(state="normal" if enable else "disabled")
        for combo_widget in (self.source, self.selector):
            combo_widget.configure(state="readonly" if enable else "disabled")

    def submit(self, work, done, text):
        self.say(text, BLUE)
        self.toggle_inputs(False)
        self.future = self.executor.submit(work)

        def poll():
            self.pending = None
            if not self.future.done():
                self.pending = self.after(38, poll)
                return
            future, self.future = self.future, None
            self.toggle_inputs(True)
            try:
                result = future.result()
            except Exception as e:
                self.say(str(e), "#bc352a")
                if not self.record:
                    self.summary.configure(text="求解失败")
                return
            done(result)

        self.pending = self.after(25, poll)

    def stats(self):
        m = self.record.meta
        err = m["energy"]["relative_pct"]
        self.compare.configure(state="normal" if self.scope.previous else "disabled")
        self.count.configure(text=f"  {len(self.keys)} 路   /   µs")
        self.summary.configure(
            text=f"KCL 残差  {m['kcl_peak_a']:.2g} A     能量残差  {err:.4g} %",
            fg=TEAL if abs(err) < 1 and m["kcl_peak_a"] < 1e-5 else "#bd531d",
        )

    def inspect(self):
        self.selector.set(self.ref)
        p = self.model.parts[self.ref]
        k = p["kind"]
        self.gate_btn.configure(state="normal" if k in network.DEVICES else "disabled")
        names = p["nodes"]
        gate = f"     门极 {names[1]}" if k in network.DEVICES else ""
        self.details.configure(
            text=f"{KIND_NAMES[k]}   {self.ref}     |     电流正向   {names[0]} → {names[-1]}{gate}"
        )
        for widget in self.params.winfo_children():
            widget.destroy()
        self.fields = {}
        self.driver = None

        def field(name, title, factor=1, source=p):
            label(self.params, title, 13, SUB).pack(side="left", padx=(5, 0))
            text = f"{source.get(name, 0) * factor:.13g}"
            w = entry(self.params, text, 8)
            w.pack_configure(pady=8)
            w.bind("<Return>", lambda e: self.run())
            w.bind("<KeyRelease>", self.changed)
            self.fields[name] = w, factor, text

        if k in ("ind", "cap"):
            field("value", "电感 / µH" if k == "ind" else "电容 / µF", 1e6)
            field("series_ohm", "串阻 / mΩ", 1000)
            field("ic", "初值 / A" if k == "ind" else "初值 / V")
        elif k in network.DEVICES:
            field("value", "Ron / mΩ", 1000)
            for j, d in enumerate(self.model.drivers):
                if names[1] in (d.get("high"), d.get("low"), d.get("zero")):
                    self.driver = j
                    field("hz", "载波 / kHz", 0.001, d)
                    field("dead_ns", "死区 / ns", 1, d)
                    break
        elif k == "pv":
            field("value", "Vmp / V")
            field("imp", "Imp / A")
            field("voc", "Voc / V")
        else:
            field(
                "value",
                "正向压降 / V"
                if k == "diode"
                else ("直流" if "amp" in p else KIND_NAMES[k])
                + " / "
                + network.UNITS[k],
            )
            if "amp" in p:
                field("amp", "幅值 / " + network.UNITS[k])
                field("hz", "频率 / Hz")
            if "rd" in p:
                field("rd", "斜率电阻 / mΩ", 1000)

    def choose(self, key, measure=True):
        if self.busy():
            return
        if key in self.model.parts:
            if self.ref != key:
                if self.dirty():
                    self.selector.set(self.ref)
                    self.say("先按 F5 运行参数修改，或按 Esc 恢复当前器件的值。", BLUE)
                    return
                self.ref = key
                self.inspect()
            self.node = None
            if measure:
                self.toggle(f"I({key})")
        else:
            self.node = key
            if key == "0":
                self.say("0 为参考点。输入 V(正端,负端) 可测两点间电压。")
            elif measure:
                self.toggle(("G" if key in self.model.gates else "V") + f"({key})")
        self.canvas.paint()

    def dirty(self):
        return any(w.get() != s for w, _, s in self.fields.values())

    def inputs(self):
        doc = deepcopy(self.doc)
        doc.update(
            duration_us=float(self.stop.get()),
            max_step_ns=float(self.step.get()),
            probes=list(self.keys),
        )
        p = next(p for p in doc["parts"] if p["ref"] == self.ref)
        for name, (w, factor, text) in self.fields.items():
            if w.get() != text:
                target = (
                    doc["drivers"][self.driver]
                    if self.driver is not None and name in ("hz", "dead_ns")
                    else p
                )
                target[name] = float(w.get()) / factor
        return doc

    def run(self):
        if self.busy():
            return
        try:
            changed = self.dirty()
            doc = self.inputs()
            if changed and self.current:
                doc["title"] = self.doc["title"].split(" · ")[0] + " · 参数试验"
            self.set_doc(doc, None if changed else self.current, True)
        except ValueError as e:
            self.say(f"请核对输入    {e}", "#bc352a")

    def defaults(self):
        if not self.busy() and self.record:
            self.keys = list(self.initial_probes)
            self.update_scope()

    def update_scope(self):
        if self.record.checked and set(self.record.checked["delta"]) != set(self.keys):
            self.record.checked = None
        self.scope.paint()
        self.stats()

    def toggle(self, key, remove=False):
        if self.busy() or not self.record:
            return
        try:
            self.model.probe(key)
        except ValueError as e:
            self.say(str(e), "#bc352a")
            return
        if remove:
            if len(self.keys) <= 1:
                return
            self.keys.remove(key)
        elif key not in self.keys:
            if len(self.keys) >= 32:
                self.say("已有 32 路，请先移除一个测点。")
                return
            self.keys.append(key)
        self.probe.set(key)
        if not remove:
            self.scope.page = self.keys.index(key) // self.scope.capacity
        self.update_scope()
        if remove:
            self.say(f"已移除 {key}。")
        else:
            v = self.record.measure(key, self.scope.begin, self.scope.end)
            self.say(
                f"{key}     当前窗口   /   平均 {v['mean']:.6g}    有效值 {v['rms']:.6g}    峰峰值 {v['pp']:.6g}    {network.unit(key)}",
                TEAL,
            )

    def ready(self):
        if self.busy() or not self.record:
            return False
        try:
            if (
                self.dirty()
                or self.model.stop != float(self.stop.get())
                or self.model.step != float(self.step.get())
            ):
                raise ValueError()
        except ValueError:
            self.say("输入已变化，先按 F5 更新波形。", BLUE)
            return False
        return True

    def refine(self):
        if not self.ready():
            return

        def done(check):
            deltas = check["delta"]
            name = next((k for k in self.keys if k.startswith("I(")), self.keys[0])
            self.say(
                f"复核完成    {check['step_ns']:g} ns     |     {name} 全程峰峰值变化  {deltas[name]['pp']:+.5g} {network.unit(name)}    ·    导出试验查看全部通道。",
                TEAL,
            )

        self.submit(lambda: self.record.refine(self.keys), done, "最大步长减半重算中…")

    def open_doc(self):
        if self.busy():
            return
        path = filedialog.askopenfilename(
            parent=self,
            title="打开网络或项目副本",
            filetypes=[("网络 / PCS 工程", "*.json")],
        )
        if path:
            try:
                self.set_doc(network.load_network(path))
            except (ValueError, OSError, KeyError, TypeError, ArithmeticError) as e:
                messagebox.showerror("打开网络", str(e), parent=self)

    def save(self):
        if self.busy():
            return
        try:
            doc = network.Model(self.inputs()).document
            path = filedialog.asksaveasfilename(
                parent=self,
                title="保存开关网络副本",
                defaultextension=".json",
                initialfile="network.json",
                filetypes=[("网络", "*.json")],
            )
            if path:
                project.write_json(path, doc)
                self.say(f"已保存网络    {path}", TEAL)
        except (ValueError, OSError) as e:
            messagebox.showerror("保存网络", str(e), parent=self)

    def export(self):
        if not self.ready():
            return
        path = filedialog.askdirectory(
            parent=self, title="选择存放试验的父目录，将新建带时间的文件夹"
        )
        if path:
            out = Path(path) / strftime("网络试验-%Y%m%d-%H%M%S")
            self.submit(
                lambda: self.record.export(out, self.keys),
                lambda _: self.say(
                    f"已保存整段波形与报告    {out / 'report.html'}", TEAL
                ),
                "正在写入波形…",
            )

    def edit(self, pwm=False):
        from .lab_batch import loads

        if self.busy():
            return
        try:
            doc = self.inputs()
        except ValueError as e:
            self.say(str(e), "#bc352a")
            return
        win = tk.Toplevel(self, bg=WASH)
        win.title("PWM 与反馈" if pwm else "网络编辑器")
        size_window(win, 850, 755)
        win.transient(self)
        tip = (
            "每组载波填写频率 hz、占空比 duty，可加 dead_ns 和 carrier_deg。\nfeedback 的 probe 选电压或电流。每周期更新一次调制指令。"
            if pwm
            else "同名端子相连。首端流向末端为正，开关中间为门极。参数用 V、A、Ω、F、H。\n增删器件时同步修改 probes 和 drivers。自定义接线使用端子图，layout 只影响排版。"
        )
        label(win, tip, 15, INK).pack(fill="x", padx=12, pady=10)
        foot = strip(win, WASH, "bottom")
        edit = tk.Text(
            win,
            bg=NIGHT,
            fg="#dfedff",
            insertbackground=MINT,
            font=("Consolas", -16),
            undo=True,
            padx=14,
            pady=10,
            wrap="none",
        )
        y = ttk.Scrollbar(win, command=edit.yview)
        y.pack(side="right", fill="y")
        edit.configure(yscrollcommand=y.set)
        edit.pack(fill="both", expand=True)
        edit.insert(
            "1.0",
            json.dumps(
                doc.get("drivers", []) if pwm else doc, ensure_ascii=False, indent=2
            ),
        )
        if not pwm:
            pos = edit.search(f'"ref": "{self.ref}"', "1.0")
            if pos:
                edit.mark_set("insert", pos)
                edit.see(pos)

        def apply():
            try:
                value = loads(edit.get("1.0", "end"))
                self.set_doc({**doc, "drivers": value} if pwm else value, None, True)
            except (ValueError, ArithmeticError, TypeError, KeyError) as e:
                messagebox.showerror("网络校验", str(e), parent=win)
                return
            win.destroy()

        action(foot, "校验并运行", apply, BLUE, PAPER, "right")
        action(foot, "取消", win.destroy, side="right")
        win.grab_set()
        edit.focus_set()
