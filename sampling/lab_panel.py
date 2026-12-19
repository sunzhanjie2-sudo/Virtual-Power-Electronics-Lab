"""Dockable mixed signal instrument and front panels for the PCS experiment."""

import tkinter as tk
from pathlib import Path
import json
from tkinter import ttk, filedialog, messagebox
import numpy as np

from . import prototype as vp, signal_catalog as catalog, theme
from .bench_scope import Scope, BG, FAINT, WHITE
from .display import screen_font as F
from .instruments import COLORS, LOGIC, Probe, STEPS, TRIGGERS, TYPES, Trigger, kind, reference, stats

PANEL = "#13253a"
KEY = "#203750"
TEAL = "#41e1bb"
INK = "#192e46"
BLUE = "#1762b2"
RED = "#b43a30"


def key(parent, label, command, *, side="left", bg=KEY, fg=WHITE, padx=7):
    button = tk.Button(
        parent,
        text=label,
        command=command,
        bg=bg,
        fg=fg,
        font=F(parent, 12, True, compact=True),
        relief="flat",
        bd=0,
        padx=padx,
        pady=4,
        cursor="hand2",
        activebackground="#325373",
        activeforeground="white",
        highlightthickness=0,
    )
    button.pack(side=side, padx=2)
    return button


def heading(parent, name, fg=WHITE, size=13):
    return tk.Label(
        parent, bg=parent.cget("bg"), text=name, fg=fg, anchor="w", font=F(parent, size, True, compact=True)
    )


class Sources:
    def __init__(self, b, parent):
        self.b = b
        self.widgets = {}
        self.cache = {}
        self.toggles = {}
        self.light_events = []
        bar = tk.Frame(parent, bg="#dfe8f2", height=80)
        bar.pack(fill="x", pady=(0, 5))
        for i, (name, title, param) in enumerate(
            [("bat", "电池", "battery_input"), ("pv", "光伏", "pv_w"), ("grid", "电网", "grid_rms")]
        ):
            bar.columnconfigure(i, weight=1, uniform="source")
            card = tk.Frame(bar, bg="white", padx=7, pady=4)
            card.grid(row=0, column=i, sticky="nsew", padx=(0, 4 if i < 2 else 0))
            line = tk.Frame(card, bg="white")
            line.pack(fill="x")
            self.toggles[name] = key(
                line, "○ 关", lambda k=name: self.toggle(k), side="right", fg=INK, bg="#eff4fa", padx=5
            )
            key(line, title + "  ⋯", lambda k=param: b.configure_item(k), fg=BLUE, bg="white", padx=1)
            reading = heading(card, "—", INK)
            reading.pack(fill="x", padx=3, pady=(3, 1))
            reading.bind("<Button-1>", lambda _, k=param: b.configure_item(k))
            reading.configure(cursor="hand2", width=1)
            self.widgets[name] = reading
        self.controls = tk.Frame(parent, bg="#edf3f9", pady=3, padx=3)
        self.controls.pack(side="bottom", fill="x")
        self.actions = {}
        for title, act, col in (
            ("启动", "start", "#006858"),
            ("停机", "stop", INK),
            ("复位", "reset", BLUE),
            ("Trip", "trip", RED),
            ("清除 Trip", "trip_clear", RED),
        ):
            self.actions[act] = key(
                self.controls, title, lambda a=act: self.act(a), bg="white", fg=col, padx=6
            )
        self.cold = key(self.controls, "手动上电试验", self.empty, side="right", bg="#d5e6f9", fg=BLUE)

    def changed(self):
        self.cache.clear()
        self.light_events = [
            (i, a) for i, a in vp.timeline(self.b.cfg) if a in ("pv_on", "pv_off", "shade", "sun")
        ]

    def level(self):
        return next(
            (
                {"pv_off": 0.0, "shade": 0.5}.get(a, 1.0)
                for i, a in reversed(self.light_events)
                if i <= self.b.trial.tick
            ),
            1.0,
        )

    def sync(self):
        b = self.b
        tr = b.trial
        if not tr:
            return
        p = tr.r["inputs"]
        sun = self.level()
        on = lambda k: bool(tr.signals[k][2][tr.tick])
        for name, active, read in [
            ("bat", on("battery_input"), f"{p['battery']:g} V   {b.read('ibat_total')}"),
            ("pv", sun > 0, f"{sun * 100:.0f}%   {b.read('pv_w')}"),
            ("grid", on("grid_good"), f"{b.read('grid_rms')}   {p['grid_hz']:g} Hz"),
        ]:
            if self.cache.get(name) != (active, read):
                self.toggles[name].configure(
                    text="● 开" if active else "○ 关",
                    fg="#006b59" if active else "#627288",
                    bg="#d7f4ed" if active else "#eff4fa",
                )
                self.widgets[name].configure(text=read, fg=INK if active else "#637591")
                self.cache[name] = (active, read)

    def empty(self):
        b = self.b
        if b.calculating:
            return
        cfg = {
            **b.cfg,
            "scenario": "manual",
            "events": [{"action": "grid_loss", "ms": 0}, {"action": "pv_off", "ms": 0}],
        }

        def ready():
            b.scope.follow()
            b.select(["aux_v", "bus_v", "pre_a", "grid_relay_cmd", "grid_relay"])
            b.set_zoom(0)
            b.app.status.set("三路电源已关。接入电池和电网后点启动，设备将继续回放。Ctrl+Z 可还原上一步。")

        b.simulate(cfg, tick=0, done=ready)

    def act(self, action):
        b = self.b
        if not b.trial or b.calculating:
            b.app.status.set("正在求解，请等待当前开关动作生效。")
            return
        if b.trial.tick == b.trial.stop:
            b.app.status.set("已到试验末尾。请将游标移到操作时刻，或延长试验时长。")
            return
        b.inject(action, resume=bool(b.timer) or action == "start")

    def toggle(self, k):
        if not self.b.trial:
            return
        on = self.cache.get(k, (False, ""))[0]
        self.act(
            {"bat": ("supply_only", "off"), "pv": ("pv_on", "pv_off"), "grid": ("grid_back", "grid_loss")}[
                k
            ][on]
        )


class TestJacks(tk.Frame):
    """Show ADC pins and firmware test points without confusing them with power nets."""

    def __init__(self, parent, bench):
        super().__init__(parent, bg="#dce6f0", padx=1, pady=1)
        self.b = bench
        self.pack(side="bottom", fill="x", padx=6, pady=(1, 4))
        self.group = ttk.Combobox(self, state="readonly", font=theme.font(13, True), width=7)
        self.group.grid(row=0, column=0, padx=5)
        self.group.bind("<<ComboboxSelected>>", self.selected)
        self.jacks = {}
        self.last = {}

    def selected(self, _=None):
        self.rebuild()
        code = self.group.get()
        self.b.diagram.focus({"Kgrid": "relay", "LCL": "lcl"}.get(code, code))

    def attach(self):
        tr = self.b.trial
        dual = "dsp" in tr.cfg
        self.sources = {}
        for code in ("IINV", "VG", "VBUS", "IBAT", "VPV1", "IB1", "VPV2", "IB2", "ILEAK"):
            if dual or code == "VBUS":
                stage = catalog.PATHS[code]
                self.sources[code] = [
                    (k, label)
                    for k, label in zip(stage[1:], ("一次量", "调理输出", "已发布锁存值", "原码", "回读"))
                    if k in tr.signals
                ]
        if dual:
            self.sources["LCL"] = [
                ("bridge_a", "L1 逆变电流"),
                ("cf_a", "Cf 支路电流"),
                ("grid_a", "L2 并网电流"),
                ("lcl_v", "中点电压"),
                ("grid_inst_w", "电网瞬时功率"),
            ]
            self.sources["Cdc"] = [(k,label) for k,label in (
                ("bus_v","母线电压"),("bus_ripple_v","纹波电压"),("cap_a","纹波电流"),
                ("cap_rms","周期有效值")) if k in tr.signals]
            self.sources["Ldc"] = [(f"bdc{i}_a",f"Ldc{i}") for i in range(1,5)
                                     if f"bdc{i}_a" in tr.signals]+[("branch_a","电池桥合流")]
            self.sources["LPV"] = [("pv1_a","LPV1"),("pv1_diode_a","DPV1"),
                                   ("pv2_a","LPV2"),("pv2_diode_a","DPV2")]
            self.sources["DSP"] = [
                ("watch0", "Watch 0"),
                ("watch1", "Watch 1"),
                ("inv_duty", "PWM"),
                ("permit", "辅核许可"),
                ("debug_pin", "GPIO"),
            ]
        self.sources["Kgrid"] = [
            ("grid_relay_cmd", "并网命令"),
            ("grid_relay", "触点"),
            ("ac_request", "使能请求"),
            ("ac_enabled", "实际使能"),
            ("trip", "Trip"),
        ]
        self.group.configure(values=tuple(self.sources))
        if self.group.get() not in self.sources:
            self.group.current(0)
        self.rebuild()

    def choose(self, name):
        if name in self.sources and self.group.get() != name:
            self.group.set(name)
            self.rebuild()

    def rebuild(self):
        for w, _, _ in self.jacks.values():
            w.destroy()
        self.last.clear()
        self.jacks.clear()
        for i in range(1, 6):
            self.columnconfigure(i, weight=0, uniform="")
        for i, (k, title) in enumerate(self.sources[self.group.get()], 1):
            self.columnconfigure(i, weight=1, uniform="stage")
            tile = tk.Frame(self, bg="#f6f9fc", cursor="hand2", padx=1, pady=3)
            tile.grid(row=0, column=i, sticky="nsew", padx=(1, 0))
            name = tk.Label(
                tile, fg=BLUE, bg=tile.cget("bg"), text=title, font=theme.font(13, True), width=1
            )
            val = tk.Label(tile, fg=INK, bg=tile.cget("bg"), font=theme.font(14), width=1)
            name.pack(fill="x")
            val.pack(fill="x")
            for w in (name, val, tile):
                w.bind("<Button-1>", lambda e, a=k: self.b.pick(a, bool(e.state & 1), raw=True))
                w.bind("<Button-3>", lambda e, a=k: self.b.point_menu(a, e))
            self.jacks[k] = (tile, name, val)
        self.recolor()
        self.sync()

    def recolor(self):
        for k, (tile, name, val) in self.jacks.items():
            n = next((n for n, p in self.b.rack.active() if k in (p.key, p.minus)), None)
            bg = "#f3f7fb" if n is None else COLORS[n]
            title = dict(self.sources[self.group.get()])[k]
            name.configure(
                text=("◉ " if n is None else str(n + 1) + " · ") + title,
                fg=BLUE if n is None else BG,
                bg=bg,
            )
            val.configure(bg=bg)
            tile.configure(bg=bg)

    def sync(self):
        for k, (_, _, label) in self.jacks.items():
            reading = self.b.read(k)
            if reading != self.last.get(k):
                label.configure(text=reading)
                self.last[k] = reading


class Instrument:
    def __init__(self, b, parent):
        self.b = b
        self.host = parent
        self.armed = self.plus = None
        self.tool = "自动"
        self.wires = tk.BooleanVar(b, False)
        self.popped = self.full = False
        self.last_caption = None
        self.btns = []
        parent.configure(bg=PANEL)
        bar = tk.Frame(parent, bg=PANEL, padx=6, pady=5)
        bar.pack(fill="x")
        self.brand = heading(bar, "MSO  8", TEAL, 15)
        self.brand.pack(side="left", padx=5)
        self.state = heading(bar, "跟随", TEAL, 12)
        self.state.pack(side="left", padx=4)
        self.maximize = key(bar, "放大", self.expand, side="right")
        self.dock = key(bar, "独立", self.detach, side="right")
        self.one = key(bar, "单次", lambda: b.scope.single(), side="right", bg="#1663b5")
        self.pause = key(bar, "保持", self.hold, side="right")
        self.trig = key(bar, "触发", self.trigger_dialog, side="right")
        self.row = tk.Frame(parent, bg="#192f48", pady=4, padx=5)
        self.row.pack(fill="x")
        b.zoom = ttk.Combobox(
            self.row, values=STEPS, width=11, state="readonly", font=F(b, 12, compact=True)
        )
        b.zoom.current(0)
        b.zoom.pack(side="left", padx=4)
        b.zoom.bind("<<ComboboxSelected>>", lambda e: b.scope.change_zoom(b.zoom.current()))
        self.trigger_text = heading(self.row, "", FAINT, 11)
        self.trigger_text.pack(side="left", padx=2, fill="x", expand=True)
        self.meter = key(self.row, "测量", self.measure, side="right", padx=5)
        self.logic_key = key(self.row, "数字", self.logic, side="right", padx=5)
        self.options = tk.Menubutton(
            self.row,
            text="更多 ▾",
            font=F(b, 12, True, compact=True),
            bg=KEY,
            fg=WHITE,
            activebackground="#31567a",
            activeforeground=WHITE,
            padx=6,
            pady=4,
            relief="flat",
            cursor="hand2",
        )
        self.options.pack(side="right", padx=2)
        self.menu = m = tk.Menu(self.options, tearoff=False, font=F(b))
        self.options.configure(menu=m)
        m.add_command(label="定位并网正峰", command=b.crest)
        m.add_command(label="单次待触发并从头运行", command=lambda: b.scope.single(arm=True))
        m.add_command(label="叠加 / 分轨显示", command=self.overlay)
        m.add_command(label="清除游标 B", command=self.clear_b)
        m.add_command(label="保存当前参考波形 REF", command=self.reference)
        m.add_command(label="清除 REF", command=lambda: self.reference(True))
        m.add_command(label="导出当前窗口 CSV…", command=self.capture_csv)
        m.add_command(label="保存仪器设置…", command=lambda: self.settings(True))
        m.add_command(label="载入仪器设置…", command=lambda: self.settings(False))
        m.add_checkbutton(label="显示探头连线", variable=self.wires, command=self.paint)
        m.add_separator()
        m.add_command(label="示波器使用指南", command=self.guide)
        self.modebar = tk.Frame(parent, bg=PANEL, padx=5, pady=3)
        self.modebar.pack(side="bottom", fill="x")
        self.tool_var = tk.StringVar(b, self.tool)
        self.tool_box = ttk.Combobox(
            self.modebar,
            textvariable=self.tool_var,
            width=7,
            values=TYPES,
            state="readonly",
            font=F(b, 12, compact=True),
        )
        self.tool_box.pack(side="left", padx=4)
        self.tool_box.bind("<<ComboboxSelected>>", self.switch_tool)
        self.wire_button = key(self.modebar, "连线", self.toggle_wire, side="right", padx=5)
        key(self.modebar, "说明", self.guide, side="right", padx=5)
        self.advice = heading(self.modebar, "拖动 CH 到测点 · 右键设置", FAINT, 11)
        self.advice.configure(width=1)
        self.advice.pack(fill="x", expand=True, side="left", padx=4)
        self.bank = tk.Frame(parent, bg=PANEL, padx=5, pady=2)
        self.bank.pack(side="bottom", fill="x")
        for n, c in enumerate(COLORS):
            self.bank.columnconfigure(n % 4, weight=1, uniform="probe")
            tile = tk.Canvas(self.bank, bg=KEY, highlightthickness=0, height=49, width=1, cursor="hand2")
            tile.grid(row=n // 4, column=n % 4, padx=3, pady=2, sticky="ew")
            self.btns.append(tile)
            tile.bind("<Configure>", lambda _, index=n: self.port(index))
            tile.bind("<Button-1>", lambda e, index=n: self.start(index, e))
            tile.bind("<B1-Motion>", self.drag)
            tile.bind("<ButtonRelease-1>", self.drop)
            tile.bind("<Button-3>", lambda _, index=n: self.probe_dialog(index))
        cursor = tk.Frame(parent, bg="#112137", pady=3, padx=4)
        cursor.pack(side="bottom", fill="x")
        self.read = heading(cursor, "", WHITE, 12)
        self.read.configure(width=1)
        self.read.pack(side="left", expand=True, fill="x", padx=3)
        for name, fn in (("跳转", b.goto), ("+", lambda: b.scope.step(1)), ("−", lambda: b.scope.step(-1))):
            key(cursor, name, fn, side="right", padx=7)
        b.scope = Scope(parent, b)
        b.scope.pack(fill="both", expand=True)
        b.scope.bind("<space>", lambda _: b.toggle())
        parent.bind("<Configure>", self.fit)
        for canvas in (b.diagram.detail, b.diagram.paper):
            canvas.bind("<Motion>", self.hover, add="+")
            canvas.bind("<Leave>", lambda _: b.circuit.delete("wire-drag"), add="+")
            canvas.bind("<Escape>", lambda _: self.cancel())
        self.update_ports()

    def fit(self, e):
        if e.widget != self.host:
            return
        self.brand.configure(
            text="MSO 8   混合信号示波器" if e.width >= 705 else "MSO 8" if e.width > 500 else ""
        )
        self.dock.configure(text="停靠" if self.popped else "独立")
        for tile in self.btns:
            tile.configure(height=41 if e.height < 540 else 53)

    def port(self, n):
        tile = self.btns[n]
        width, h = tile.winfo_width(), tile.winfo_height()
        if width < 30:
            return
        c = COLORS[n]
        p = self.b.rack.slots[n]
        active = self.armed == n
        tile.delete("all")
        tile.configure(bg="#304964" if active else "#1e364e" if p else "#182c42")
        if active:
            tile.create_rectangle(1, 1, width - 2, h - 2, outline=c, width=2)
        x, y = 19, h / 2
        for r, col in ((12, "#879aaf"), (10, "#0a1521"), (8, c), (5, "#172232"), (2, "#eef7ff")):
            tile.create_oval(x - r, y - r, x + r, y + r, fill=col, outline="")
        size = min(self.b.app.font_size, 15 if width > 138 else 13)
        tile.create_text(37, y - 9, text=f"CH{n + 1}", font=theme.font(size, True), fill=c, anchor="w")
        name = "接探头"
        if p and self.b.trial and p.key in self.b.trial.signals:
            name = p.title(self.b.trial).split("（")[0]
            if p.minus:
                name = "ΔV · " + p.key
        if active:
            name = "选负端 −" if self.plus else "选择测点"
        cap = max(3, int((width - 36) / (size - 1)))
        if len(name) > cap + 1:
            name = name[:cap] + "…"
        tile.create_text(
            37,
            y + 9,
            text=name,
            font=theme.font(size - 1),
            fill=WHITE if p or active else FAINT,
            anchor="w",
        )

    def update_ports(self):
        for n in range(len(self.btns)):
            self.port(n)
        self.paint()

    def paint(self):
        c = self.b.circuit
        c.delete("lab-wires")
        self.wire_button.configure(fg=TEAL if self.wires.get() else WHITE)
        if not self.b.trial:
            return
        w, h = c.winfo_width(), c.winfo_height()
        if self.b.scope.logic and any(k.endswith("_gate") for k in self.b.scope.inputs):
            # Gate markers follow digital D0–D15. Keep the analog rack intact.
            for n, k in enumerate(self.b.scope.inputs):
                if not k.endswith("_gate"):
                    continue
                for pin in c.probes.sites:
                    if pin.key != k or not pin.marker:
                        continue
                    x, y = c._px((pin.x, pin.y))
                    col = COLORS[n % len(COLORS)]
                    c.create_rectangle(
                        x - 4, y - 4, x + 4, y + 4, fill=col, outline=INK, tags="lab-wires"
                    )
                    if c._scale >= 0.75:
                        c.create_text(x,y-14,text=f"D{n}",fill=INK,font=theme.font(11,True),tags="lab-wires")
            return
        for n, p in self.b.rack.active():
            for k in (p.key, p.minus):
                if not k:
                    continue
                pts = [s for s in c.probes.sites if s.key == k and s.marker]
                if not pts:
                    continue
                x, y = c._px((pts[0].x, pts[0].y))
                if not 0 <= x < w or not 0 <= y < h:
                    continue
                col = COLORS[n]
                label = f"{n + 1}" + (("−" if k == p.minus else "+") if p.minus else "")
                if self.wires.get():
                    sy = (n + 1) * h / 9
                    coords = (w - 1, sy, w - 70, sy, x + 40, y - 40, x, y)
                    for ink, thick in (("#344962", 4), (col, 2)):
                        c.create_line(*coords, fill=ink, smooth=True, width=thick, tags="lab-wires")
                px = x + 11 if x < w - 30 else x - 12
                py = y - 14 if y > 22 else y + 14
                if k == "bus_v" and c is self.b.diagram.paper:
                    px,py=x-13,y-16
                elif c is self.b.diagram.detail and c.mode == "lcl":
                    if pts[0].y > 420:
                        px, py = x, y - 20
                    elif k in ("cf_a", "rd_v"):
                        px, py = x - 16, y + 3
                    elif k == "lcl_v":
                        px, py = x - 15, y - 10
                    else:
                        px, py = x + 14 if x < w - 26 else x - 14, y + 10
                elif c is self.b.diagram.paper and k in ("cf_a", "grid_a", "grid_v", "lcl_v", "rd_v"):
                    dx, dy = {
                        "cf_a": (-21, 12),
                        "grid_a": (-6, 17),
                        "grid_v": (8, 17),
                        "lcl_v": (5, -17),
                        "rd_v": (-16, 10),
                    }[k]
                    px, py = x + dx, y + dy
                elif c is self.b.diagram.detail and pts[0].y >= 500:
                    px = x
                    py = y - 24
                elif c is self.b.diagram.paper and pts[0].y > 660:
                    px = x + 19
                    py = y + 4
                c.create_line(x, y, px, py, fill="#344962", width=1, tags="lab-wires")
                c.create_oval(px - 9, py - 9, px + 9, py + 9, fill=col, outline="#263849", tags="lab-wires")
                c.create_text(px, py, text=label, fill=BG, font=theme.font(11, True), tags="lab-wires")

    def toggle_wire(self):
        self.wires.set(not self.wires.get())
        self.paint()

    def switch_tool(self, _=None):
        self.tool = self.tool_var.get()
        self.cancel()
        self.advice.configure(text=f"{self.tool}探头 · 从通道拖到测点")

    def cancel(self):
        self.armed = self.plus = None
        self.b.circuit.probes.positive = None
        self.b.circuit.probes.paint()
        self.b.circuit.delete("wire-drag")
        self.advice.configure(text="拖动 CH 到测点 · 右键设置", fg=FAINT)
        self.update_ports()

    def start(self, n, e=None):
        self.start_at = (e.x_root, e.y_root) if e else (0, 0)
        if not self.b.trial:
            return
        if self.armed == n:
            self.cancel()
            return
        self.b.circuit.focus_set()
        self.armed, self.plus = n, None
        self.update_ports()
        msg = f"CH{n + 1}  选" + ("正端 +" if self.tool == "差分" else "择测点")
        self.advice.configure(text=msg + " · Esc 取消", fg=COLORS[n])
        self.b.app.status.set(msg + "。可拖动或再点测点。右键通道可指定内部信号。")

    def hover(self, e):
        if self.armed is not None:
            self.drag(e)

    def drag(self, e):
        c = self.b.circuit
        c.delete("wire-drag")
        if self.armed is None:
            return
        x, y = e.x_root - c.winfo_rootx(), e.y_root - c.winfo_rooty()
        w, h = c.winfo_width(), c.winfo_height()
        if not (0 <= x < w and 0 <= y < h):
            return
        point = c.probes.hit(x, y)
        if point:
            x, y = c._px((point.x, point.y))
        col = COLORS[self.armed]
        sy = (self.armed + 1) * h / 9
        for stroke, size in (("#273e55", 5), (col, 3)):
            c.create_line(
                w,
                sy,
                w - 65,
                sy,
                x + 45,
                y + 35,
                x,
                y,
                smooth=True,
                width=size,
                fill=stroke,
                tags="wire-drag",
            )
        c.create_oval(x - 7, y - 7, x + 7, y + 7, outline=INK, width=2, fill=col, tags="wire-drag")
        if point:
            self.advice.configure(text=f"CH{self.armed + 1}  " + point.name)

    def drop(self, e):
        b = self.b
        c = b.circuit
        c.delete("wire-drag")
        if self.armed is None:
            return
        if abs(e.x_root - self.start_at[0]) + abs(e.y_root - self.start_at[1]) < 6:
            if self.tool == "软件":
                self.probe_dialog(self.armed)
            return
        for k, w in {**b.pads, **{k: v[0] for k, v in b.jacks.jacks.items()}}.items():
            if not w.winfo_ismapped():
                continue
            if (
                0 <= e.x_root - w.winfo_rootx() < w.winfo_width()
                and 0 <= e.y_root - w.winfo_rooty() < w.winfo_height()
            ):
                self.place(k)
                return
        x, y = e.x_root - c.winfo_rootx(), e.y_root - c.winfo_rooty()
        pt = c.probes.hit(x, y)
        if pt and 0 <= x < c.winfo_width() and 0 <= y < c.winfo_height():
            self.place(pt.key)
        else:
            self.advice.configure(text="未接触测点 · 再点一次或 Esc")

    def place(self, k):
        n = self.armed
        if n is None:
            return False
        b = self.b
        t = kind(b.trial, k)
        if self.tool == "差分" and t == "电压":
            if not self.plus:
                self.plus = k
                b.circuit.probes.positive = k
                b.circuit.probes.paint()
                self.port(n)
                self.advice.configure(text="选择负端 · " + str(reference(k)))
                return True
            probe = Probe(self.plus, k)
        elif self.tool in ("自动", t):
            probe = Probe(k)
        else:
            self.advice.configure(text=f"此处为{t} · 请更换探头")
            return True
        try:
            b.rack.connect(n, probe)
        except ValueError as exc:
            self.advice.configure(text="参考点不兼容 · 重新选择")
            b.app.status.set(str(exc))
            return True
        self.cancel()
        from .loop_routes import route

        b.diagram.focus(route(k))
        b.device_scale(k)
        b.changed_channels()
        b.app.status.set(
            f"CH{n + 1}   {probe.title(b.trial)}    ·    "
            + ("差分" if probe.minus else t)
            + "探头已接入。右键通道可设置量程或拔出。"
        )
        return True

    def disconnect(self, n):
        self.b.rack.connect(n, None)
        self.cancel()
        self.b.changed_channels()

    def hold(self):
        s = self.b.scope
        if s.hold or s.waiting:
            s.follow()
        else:
            s.freeze()

    def readout(self):
        b = self.b
        s = b.scope
        if s.view.trial is None:
            return
        diff = ""
        if s.b_tick is not None:
            if s.native:
                diff = f"    Δ {(s.b_tick - s.tick)*100:+.4f} µs"
                if self.host.winfo_width()>=670:
                    diff=f"    B {s.b_tick / 10:.6f}"+diff
            else:
                diff = f"    B {s.b_tick / 10:g}   Δ {(s.b_tick - s.tick) / 10:+g} ms"
        trigger = s.trigger
        label = {
            "grid_relay_cmd": "Kgrid",
            "ac_enabled": "并网使能",
            "trip": "Trip",
            "grid_relay": "触点",
        }.get(trigger.source, trigger.source)
        digits = 6 if s.native else 1
        event = f"    T {s.hit / 10:.{digits}f} ms" if s.hit is not None else ""
        rate = ("逐开关 · 变步长" if s.native else f"{10 / s.view.stride:g} kS/s")
        if s.native and b.timer is not None and not s.hold and not s.waiting:
            rate="逐开关 · 慢放"
        text = f"A  {s.tick / 10:,.{digits}f} ms" + diff + event
        if s.native and s.bounds and not diff and not event and self.host.winfo_width()>=600:
            text += f"    起点 {s.bounds[0] / 10:.6f} ms"
        desc = f"{label}  {trigger.edge}   {trigger.level:g}"
        if self.host.winfo_width() < 600:
            desc = f"{label}  {trigger.edge}"
        status = s.mode + ("  REF" if b.rack.reference else "")
        if s.logic:
            status += "  D0–15"
        if s.overlay and not s.logic:
            status += "  叠加"
        caption = (status, desc, s.hold is not None or s.waiting is not None, rate)
        if self.last_caption != caption:
            self.last_caption = caption
            self.state.configure(text=status, fg=TEAL if s.mode == "跟随" else COLORS[0])
            self.trigger_text.configure(text=rate + "   ·   " + desc, width=1)
            self.pause.configure(text="跟随" if caption[2] else "保持")
            self.logic_key.configure(text="模拟" if s.logic else "数字", fg=TEAL if s.logic else WHITE)
        self.read.configure(text=text)

    def logic(self):
        s = self.b.scope
        if not s.view.trial:
            return
        s.logic = not s.logic
        if s.logic:
            if not set(s.inputs).issubset(s.view.trial.signals):
                s.inputs = list(LOGIC)
            self.b.app.status.set("数字探头 D0–D15。点左侧通道名可为该通道重新分配数字信号。")
        self.paint()
        s.invalidate()

    def digital_input(self, n, e):
        s = self.b.scope
        menu = tk.Menu(s, tearoff=False, font=F(self.b, 12))

        def assign(k):
            if k in s.inputs:
                s.inputs[s.inputs.index(k)] = s.inputs[n]
            s.inputs[n] = k
            self.paint()
            s.invalidate()

        for k, (name, _, _) in s.view.trial.signals.items():
            if kind(s.view.trial, k) == "数字":
                menu.add_command(
                    label=("✓ " if s.inputs[n] == k else "    ") + name,
                    command=lambda value=k: assign(value),
                )
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.destroy()

    def overlay(self):
        s = self.b.scope
        s.logic = False
        s.overlay = not s.overlay
        s.invalidate()

    def clear_b(self):
        self.b.scope.b_tick = None
        self.b.scope.refresh()

    def reference(self, clear=False):
        b = self.b
        if not clear and (not b.scope.view.active() or not b.scope.bounds or b.scope.pending is not None):
            return
        b.scope.save_reference(clear)
        b.app.status.set(
            "参考已清除。" if clear else "已存为 REF。同一通道、同一测点以灰色叠加，按仿真绝对时间对齐。"
        )

    def capture_csv(self):
        b = self.b
        s = b.scope
        if not s.bounds:
            return
        path = filedialog.asksaveasfilename(
            parent=self.host,
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
            initialfile="示波器-当前窗口.csv",
        )
        if not path:
            return
        try:
            s.window_export(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror("不能导出", str(exc), parent=self.host)
        else:
            b.app.status.set("已保存窗口数据到 " + path)

    def settings(self, save):
        b = self.b
        if not b.trial or b.calculating:
            return
        s = b.scope
        opts = dict(parent=self.host, filetypes=[("示波器设置", "*.json")])
        path = (
            filedialog.asksaveasfilename(
                **opts, initialfile="实验室-示波器设置.json", defaultextension=".json"
            )
            if save
            else filedialog.askopenfilename(**opts)
        )
        if not path:
            return
        try:
            if save:
                from .project import write_json

                data = b.rack.setup(s.trigger, b.zoom.current(), s.inputs, s.overlay)
                write_json(Path(path), data)
            else:
                f = Path(path)
                if f.stat().st_size > 128 * 1024:
                    raise ValueError("请选择仪器设置文件。")
                s.trigger, i, s.inputs, s.overlay = b.rack.restore(
                    json.loads(f.read_text(encoding="utf-8-sig"))
                )
                b.changed_channels()
                b.set_zoom(i)
        except (OSError, ValueError, RecursionError) as exc:
            messagebox.showerror("仪器设置", str(exc), parent=self.host)
        else:
            b.app.status.set(
                ("已保存" if save else "已载入") + "示波器设置。试验工况请通过工程文件单独保存。"
            )

    def expand(self):
        b = self.b
        if self.popped:
            self.host.tk.call(
                "wm",
                "state",
                self.host._w,
                "normal" if self.host.tk.call("wm", "state", self.host._w) == "zoomed" else "zoomed",
            )
            return
        if self.full:
            b.pane.insert(0, b.upper, weight=11)
            self.full = False
            b.after_idle(lambda: b.pane.sashpos(0, self.split))
        else:
            self.split = b.pane.sashpos(0)
            b.pane.forget(b.upper)
            self.full = True
        self.maximize.configure(text="还原" if self.full else "放大")

    def detach(self):
        b = self.b
        if self.full:
            self.expand()
        frame = self.host
        if not self.popped:
            self.dock_split = b.pane.sashpos(0)
            b.pane.forget(frame)
            try:
                frame.tk.call("wm", "manage", frame._w)
            except tk.TclError:
                b.pane.add(frame, weight=10)
                b.app.status.set("此窗口系统未提供独立停靠。可用「放大」查看全屏波形。")
                return
            frame.tk.call("wm", "title", frame._w, "虚拟电力电子实验室 · 混合信号示波器")
            frame.tk.call("wm", "minsize", frame._w, 490, 420)
            frame.tk.call("wm", "geometry", frame._w, "850x660")
            if not hasattr(self, "close_dock"):
                self.close_dock = frame.register(self.detach)
            frame.tk.call("wm", "protocol", frame._w, "WM_DELETE_WINDOW", self.close_dock)
            self.popped = True
        else:
            frame.tk.call("wm", "forget", frame._w)
            b.pane.add(frame, weight=10)
            self.popped = False
            b.after_idle(lambda: b.pane.sashpos(0, self.dock_split))
        self.dock.configure(text="停靠" if self.popped else "独立")

    def window(self, title):
        win = tk.Toplevel(self.host, bg="white", padx=16, pady=12)
        win.title(title)
        win.transient(self.host.winfo_toplevel() if not self.popped else self.b.app.root)
        win.bind("<Escape>", lambda e: win.destroy())
        win.grab_set()
        heading(win, title, INK, 15).pack(anchor="w", pady=(0, 9))
        return win

    def form(self, w):
        box = tk.Frame(w, bg="white")
        box.pack(fill="x")
        box.columnconfigure(1, weight=1)

        def add(title, default, options=None):
            row = box.grid_size()[1]
            lab = tk.Label(box, bg="white", fg=INK, text=title, font=F(w, 12, compact=True))
            lab.grid(row=row, column=0, sticky="w", pady=3, padx=(0, 14))
            if options:
                edit = ttk.Combobox(
                    box, width=32, values=tuple(options), state="readonly", font=F(w, 12, compact=True)
                )
                edit.set(default)
                edit.configure(height=16)
            else:
                edit = ttk.Entry(box, width=22, font=F(w, 12, compact=True))
                edit.insert(0, str(default))
            edit.grid(row=row, column=1, sticky="ew", pady=3)
            return edit

        return add

    def footer(self, w, msg):
        note = tk.Label(
            w,
            bg="white",
            fg=BLUE,
            text=msg,
            wraplength=464,
            justify="left",
            font=theme.font(13),
            anchor="w",
        )
        note.pack(fill="x", pady=8)
        foot = tk.Frame(w, bg="white")
        foot.pack(fill="x")
        key(foot, "取消", w.destroy, bg="#ecf1f7", fg=INK, side="right")
        return foot, note

    def probe_dialog(self, n):
        b = self.b
        tr = b.trial
        if not tr:
            return
        self.cancel()
        orig = b.rack.slots[n] or Probe("bus_v")
        w = self.window(f"CH{n + 1}   探头与垂直设置")
        add = self.form(w)
        files = catalog.entries(tr)
        options = {f"{x.name}   ·   {x.key}": k for k, x in files.items()}
        labels = {v: k for k, v in options.items()}
        source = add("测点 ／ 内部变量", labels[orig.key], options)
        minus = add("负端", labels.get(orig.minus, "按测点定义"), ["按测点定义"])

        def update(_=None):
            pos = options[source.get()]
            ref = reference(pos)
            opts = ["按测点定义"] + [
                name for name, k in options.items() if ref and reference(k) == ref and k != pos
            ]
            minus.configure(values=opts)
            if minus.get() not in opts:
                minus.current(0)

        update()
        source.bind("<<ComboboxSelected>>", update)
        reverse = add("方向", "反相" if orig.invert else "正向", ["正向", "反相"])
        ac = add("耦合", "AC · 10 Hz" if orig.ac else "DC", ["DC", "AC · 10 Hz"])
        gain = add("测量增益", orig.gain)
        zero = add("零偏 · 信号单位", orig.offset)
        bw = add("低通带宽 · Hz", orig.bandwidth)
        scale = add("每格量程", orig.scale)
        center = add("中心读数", orig.center)
        foot, note = self.footer(
            w,
            "负端仅列同一参考下的电压。带宽 0 为直通，每格量程 0 为自动。每轨纵向四格。设置只影响仪器，应用后退出保持。",
        )

        def apply():
            try:
                p = Probe(
                    options[source.get()],
                    options.get(minus.get(), ""),
                    bool(reverse.current()),
                    bool(ac.current()),
                    float(bw.get()),
                    float(gain.get()),
                    float(zero.get()),
                    float(scale.get()),
                    float(center.get()),
                )
                b.rack.connect(n, p)
            except (ValueError, KeyError) as exc:
                note.configure(text="请检查测点和数值。" + str(exc), fg=RED)
                return
            w.destroy()
            b.changed_channels()

        key(foot, "应用", apply, bg=BLUE, side="right")
        if b.rack.slots[n]:
            key(foot, "拔出", lambda: (self.disconnect(n), w.destroy()), bg="#ffecee", fg=RED)
        key(foot, "图上接线", lambda: (w.destroy(), self.start(n)), bg="#dfedfa", fg=BLUE)
        w.bind("<Return>", lambda _: apply())
        return w

    def trigger_dialog(self):
        b = self.b
        if not b.trial:
            return
        s = b.scope
        tr = s.trigger
        w = self.window("触发与采集")
        add = self.form(w)
        choices = {f"CH{n + 1}   {p.title(b.trial)}": f"CH{n + 1}" for n, p in b.rack.active()}
        choices.update({v.name + "   ·   " + k: k for k, v in catalog.entries(b.trial).items()})
        start = next((a for a, v in choices.items() if v == tr.source), next(iter(choices)))
        sel = add("触发源", start, choices)
        edge = add("条件", tr.edge, TRIGGERS)
        level = add("电平 ／ 窗口下限", tr.level)
        upper = add("窗口上限", tr.upper)
        pulse = add("最小脉宽 · ms", tr.width_ms)
        pre = add("预触发 · %", tr.pre)
        rates = {
            "10 kS/s · 每点 0.1 ms": 1,
            "5 kS/s · 每点 0.2 ms": 2,
            "2 kS/s · 每点 0.5 ms": 5,
            "1 kS/s · 每点 1 ms": 10,
        }
        rate = add("总览采样率", next(k for k, v in rates.items() if v == b.rack.stride), rates)
        foot, note = self.footer(
            w,
            "CH 采用探头读数，信号名采用原始值。双 DSP 在 500 µs/div 及以下按开关事件显示。暂停时可就近触发，待触发运行使用总览记录。",
        )

        def submit(action):
            try:
                t = Trigger(
                    choices[sel.get()],
                    edge.get(),
                    float(level.get()),
                    float(pre.get()),
                    float(upper.get()),
                    float(pulse.get()),
                )
                b.rack.source(t.source)
            except (KeyError, ValueError) as exc:
                note.configure(text="请检查触发参数。" + str(exc), fg=RED)
                return
            s.follow()
            s.trigger = t
            b.rack.stride = rates[rate.get()]
            w.destroy()
            if action:
                if action=="single" and s.fine:
                    # Redraw after leaving a held trace before reading the live probe.
                    s.draw()
                s.single(arm=action == "arm")

        key(foot, "应用", lambda: submit(""), side="right", bg=BLUE)
        key(foot, "抓取当前记录", lambda: submit("single"), bg="#dfedfa", fg=BLUE)
        key(foot, "等待并运行", lambda: submit("arm"), bg="#d9f3ec", fg="#006854")
        return w

    def measure(self):
        s = self.b.scope
        if not s.bounds or not s.lanes or s.pending is not None:
            return
        if not s.hold:
            s.freeze()
        tr = s.view.trial
        w = self.window("自动测量   /   当前时窗")
        a, b = s.bounds
        cursor = s.tick
        digits=6 if s.native else 1
        desc = f"{a / 10:.{digits}f} ～ {b / 10:.{digits}f} ms     ·     A  {cursor / 10:.{digits}f} ms"
        if s.b_tick is not None:
            desc += f"     B  {s.b_tick / 10:.{digits}f} ms     Δt  {(s.b_tick - cursor)*100:+.8g} µs"
        heading(w, desc, BLUE, 12).pack(anchor="w", pady=(0, 7))
        cols = ("通道与测点", "单位", "最小值", "最大值", "峰峰值", "均值", "RMS", "频率 Hz", "B − A")
        rows = ttk.Treeview(w, columns=cols, show="headings", height=min(16, len(s.lanes)))
        for j, col in enumerate(cols):
            rows.heading(col, text=col)
            rows.column(col, width=242 if not j else 62 if j == 1 else 92, anchor="w" if not j else "e")
        rows.pack(fill="both", expand=True)
        for n, p, y in s.samples:
            if p.raw and p.key=="cap_a" and not s.native and tr.peaks is not None:
                from .switch_record import capacitor_stats
                f=capacitor_stats(tr,a,b)
            else:
                f = stats(y,s.ticks,native=s.native,stepped=s.is_stepped(p))
            if s.b_tick is not None:
                va = s.value_at(p,y,cursor)
                vb = s.value_at(p,y,s.b_tick)
                if np.isfinite(va) and np.isfinite(vb):
                    f["delta"] = vb-va
            name = ("D" + str(n) if s.logic else "CH" + str(n + 1)) + "  " + p.title(tr)
            rows.insert(
                "",
                "end",
                values=(
                    name,
                    tr.signals[p.key][1] or "—",
                    *(
                        f"{f[k]:.5g}" if k in f else "—"
                        for k in ("low", "high", "pp", "mean", "rms", "hz", "delta")
                    ),
                ),
            )
        foot, _ = self.footer(
            w,
            "逐开关均值和 RMS 按时间加权。Cdc 直连电流总览用子步统计。频率取相邻上升沿的平均周期倒数。",
        )
        key(foot, "导出窗口 CSV", self.capture_csv, bg=BLUE)
        return w

    def guide(self):
        messagebox.showinfo(
            "示波器操作",
            "接探头   从 CH 拖到电路测点，或点通道再点测点。差分探头先点正端再点负端。Esc 取消。\n\n"
            "右击通道   指定信号、方向、耦合、量程或拔出。点击波形左侧名称也可设置，右击名称拔出。\n\n"
            "触发   暂停时点单次，逐开关信号在附近事件记录里找边沿，再点找下一处。慢速信号和「等待并运行」按总览采样率查找。\n\n"
            "游标   拖动 A，右击放置 B。滚轮缩放，方向键逐点移动。保持后可独立浏览，同步跟随时点波形会暂停设备。\n\n"
            "数字   显示 16 路逻辑时序。更多菜单可叠加轨迹、保存 REF。总览每 100 µs 取点，直连通道峰谷带保留子步极值。Ctrl+D 看两核时序。\n\n"
            "双 DSP   双击波形切到 20 µs/div，再双击回全程。500 µs/div 及以下自动读取开关事件。紫色标记为 IINV 采样，青色虚线标出 A 所在载波周期，1T 为该周期的峰峰值。选「常用组合 → 开关与采样」对照保持器和原码。逐开关回放时 1× 每秒走一屏。",
            parent=self.host,
        )
