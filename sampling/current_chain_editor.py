"""The HERIC current path, trigger timing and capacitor comparison workspace."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import tkinter as tk
from tkinter import ttk

import numpy as np

from . import mcu, theme
from .current_chain import (METHOD_NOTES, NUMERIC_FIELDS, PATHS, PICKOFFS, POINT, ROUTE, TITLE,
                            normalize_settings, solve)
from .current_chain_plot import ADC, ANALOG, CHART_FONT, COMPARISON, CURRENT, EVENTS, FAULT, HARDWARE, PASS, draw, time_text
from .editor import _ScrollPage, _configure_styles
from .power_options import grid_branch_power
from .wave_playback import WavePlayback

_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="current-chain")
_DISPATCH = {"immediate": "判定后立即封锁", "carrier": "等待 PWM 周期边界"}
_CHOICES = {"path": PATHS, "pickoff": PICKOFFS, "software_dispatch": _DISPATCH}
_VIEWS = {"fault": "故障时序", "normal": "稳态采样", "compare": "电容对比", "method": "校核与公式"}
_BRIDGE = {-1: "QH2 / QH3", 0: "QH5 / QH6  续流", 1: "QH1 / QH4", 2: "六路门极封锁"}


def _configure(widget):
    _configure_styles(widget)
    style = ttk.Style(widget)
    style.configure("Chain.TButton", padding=(11, 5), font=theme.font(13), background=theme.CARD,
                    bordercolor=theme.CARD, foreground=theme.MUTED)
    style.map("Chain.TButton", background=[("active", "#eff5fc")])
    style.configure("ChainActive.TButton", padding=(11, 5), font=theme.font(13, True),
                    background="#e7f0fc", bordercolor="#e7f0fc", foreground="#174d8b")
    style.map("ChainActive.TButton", background=[("active", "#d9e9fc")])
    style.configure("Chain.Treeview", font=theme.font(13), rowheight=24, bordercolor=theme.LINE,
                    fieldbackground=theme.CARD)


class _SignalDrawing(tk.Canvas):
    """Retain the ports and animate their values with the same chart cursor."""

    def __init__(self, master, routes):
        super().__init__(master, height=103, background=theme.CARD, highlightthickness=0)
        self.routes = routes
        self.details = {}
        self.state = {}
        self._style = {}
        self.bind("<Configure>", self._render)

    def set_context(self, pickoff, method, capacitor, adc, hall):
        self.details = {"pickoff": pickoff, "method": method, "capacitor": capacitor, "adc": adc, "hall": hall}
        self._render()

    def _render(self, _event=None):
        self.delete("all")
        self._style.clear()
        width = self.winfo_width()
        if width < 90:
            return
        x = [round(width * ratio) for ratio in (.02, .18, .216, .381, .414, .53, .571, .752, .813, .979)]
        left, y, low = x[0], 29, 77
        self.configure(cursor="arrow")
        self.create_line(left, y, x[-1], y, fill="#8197b0", width=1.4)
        take = (x[3] + x[4]) / 2 if self.details.get("pickoff") == "shared" else (x[1] + x[2]) / 2
        merge = (x[7] + x[8]) / 2
        self.create_line(take, y, take, low, merge, low, merge, y,
                         fill="#b38b62", width=1.45, tags=("hardware_wire",))
        for through in (x[4], x[6], x[8]):
            self.create_line(through - 12, y, through - 2, y, arrow="last",
                             arrowshape=(4, 5, 2), fill="#8197b0")
        for joint in (take, merge):
            self.create_oval(joint - 2.5, y - 2.5, joint + 2.5, y + 2.5, fill="#9e7348", outline="")

        def node(key, lo, hi, row, title, sub, color, target=None):
            tint = "#f3f7fc" if row == y else "#fcf5ed"
            tags = (f"node:{key}",)
            block = self.create_rectangle(lo, row - 17, hi, row + 18, fill=tint,
                                          outline="#d9e5f1" if row == y else "#eddfce", tags=tags)
            label = self.create_text((lo + hi) / 2, row - 5, text=title, fill=theme.INK,
                                     font=theme.font(12, True), tags=tags)
            reading = self.create_text((lo + hi) / 2, row + 9, text=sub, fill=color, font=theme.font(11), tags=tags)
            self._style[key] = block, label, reading, sub, color, tint
            if target:
                self.tag_bind(tags[0], "<Button-1>", lambda _e: self.routes[target]())
                self.tag_bind(tags[0], "<Enter>", lambda _e: self.configure(cursor="hand2"))
                self.tag_bind(tags[0], "<Leave>", lambda _e: self.configure(cursor="arrow"))

        rleft, rright = x[0] + 9, x[0] + 36
        hall = self.details.get("hall")
        if hall:
            self.create_oval(rleft + 4, y - 11, rright - 4, y + 11, outline=theme.INK, width=1.2)
        else:
            self.create_rectangle(rleft, y - 4, rright, y + 4, fill=theme.CARD, outline=theme.INK, width=1.2)
            for edge in (rleft, rright):
                self.create_line(edge, y + 1, edge, y + 10, fill=theme.INK)
                self.create_oval(edge - 1.8, y + 8.2, edge + 1.8, y + 11.8, fill=theme.INK, outline="")
        self.create_text(rright + 7, y - 7, anchor="w", text="霍尔" if hall else "RSH",
                         font=theme.font(12, True), fill=theme.INK)
        self.create_text(rright + 7, y + 7, anchor="w", text="IINV", font=theme.font(11), fill=ANALOG)

        cap = self.details.get("capacitor")
        method = self.details.get("method", "")
        node("analog", x[2], x[3], y, method, f"CFB {cap:g} nF" if cap is not None else "传感器带宽",
             ANALOG, "sampling")
        node("adc", x[4], x[5], y, "SAR ADC", self.details.get("adc", ""), ADC, "mcu")
        node("software", x[6], x[7], y, "控制 · 软件保护", "电流反馈", ADC, "mcu")
        node("gate", x[8], x[9], y, "栅极驱动", "六路 PWM", CURRENT, "power")
        node("hardware", x[6], x[7], low, "窗口比较器", PICKOFFS.get(self.details.get("pickoff"), ""),
             HARDWARE)
        self.create_text(take + 10, low - 9, anchor="w",
                         text="硬件快速路径", fill=HARDWARE, font=theme.font(11))
        self._paint()

    def show(self, **state):
        self.state = state
        self._paint()

    def _paint(self):
        for key, (block, _label, reading, subtitle, color, tint) in self._style.items():
            triggered = self.state.get(key, False)
            if key == "gate":
                status = self.state.get("bridge")
                text = _BRIDGE[status] if status is not None else subtitle
                self.itemconfigure(reading, text=text, fill=FAULT if triggered else color)
            elif key == "adc":
                text = "采集中" if triggered else subtitle
                self.itemconfigure(reading, text=text, fill=color)
            elif key in ("software", "hardware"):
                texts = {"software": "已发封锁", "hardware": "Trip 已发"}
                self.itemconfigure(reading, text=texts[key] if triggered else subtitle)
            background = {"gate": "#faeaec", "hardware": "#fbead7"}.get(key, "#e6f0fc")
            self.itemconfigure(block, fill=background if triggered else tint)


class CurrentChainEditor(ttk.Frame):
    def __init__(self, master, project, *, on_change, on_apply_cap, routes):
        super().__init__(master, style="System.TFrame", padding=(16, 10, 16, 1))
        _configure(self)
        self.project = project
        self.topology = project["topology"]
        self._applied = normalize_settings(project.get(ROUTE, {}).get(self.topology))
        self._change = on_change
        self._apply_cap = on_apply_cap
        self._routes = routes
        self._inputs = {}
        self._poll = None
        self._future = None
        self.solution = None
        self.error = ""
        self.mode = "fault"
        self._canvas = None
        self._axes = ()
        self._cursor = []
        self._copied = None
        self._wave = None
        self._control_note = tk.StringVar(self)
        self._status = tk.StringVar(self, "正在计算工程工况与过流时序…")
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        self._build_heading()
        self._build_parameters()
        self._build_display()
        self._run()

    def _build_heading(self):
        header = ttk.Frame(self, style="System.TFrame")
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        widget = ttk.Label(header, text=TITLE, style="SamplingTitle.TLabel")
        widget.pack(side="left")
        for title, route in (("主功率图", "power"), ("采样电路", "sampling")):
            ttk.Button(header, text=title, command=self._routes[route], style="SystemMini.TButton").pack(
                side="right", padx=(7, 0))
        self._side_button = ttk.Button(header, text="收起设置", command=self._toggle_parameters, style="SystemMini.TButton")
        self._side_button.pack(side="right", padx=(7, 0))
        context = ttk.Label(header, textvariable=self._control_note, style="SamplingHint.TLabel")
        context.pack(side="right", padx=6)

    @staticmethod
    def _text(parent, label, *, size=12, bold=False, color=theme.INK, background=theme.CARD, **kwargs):
        return tk.Label(parent, text=label, font=theme.font(size, bold), fg=color, bg=background,
                        anchor="w", justify="left", **kwargs)

    def _build_parameters(self):
        side = self._parameters = ttk.Frame(self, style="SystemCard.TFrame", width=258)
        side.grid(row=1, column=0, sticky="ns", padx=(0, 10))
        side.grid_propagate(False)
        side.columnconfigure(0, weight=1)
        side.rowconfigure(1, weight=1)
        self._text(side, "工况与保护设置", size=14, bold=True).grid(row=0, column=0, sticky="ew",
                                                                  padx=13, pady=(10, 4))
        parameters = _ScrollPage(side, width=240, padding=(12, 0, 10, 4))
        parameters.grid(row=1, column=0, sticky="nsew")
        panel = parameters.content
        panel.columnconfigure(1, weight=1)
        self._numeric_index = {field[0]: field[1:3] for field in NUMERIC_FIELDS}
        row = 0
        groups = (
            ("执行路径", ("path", "pickoff", "budget_us", "hardware_limit_a")),
            ("注入电流", ("fault_target_a", "fault_slope_a_us", "fault_angle_deg")),
            ("ADC 与软件", ("trigger_pct", "conversion_us", "confirm_samples", "software_dispatch")),
            ("比较器与驱动", ("hardware_tol_pct", "hardware_bw_khz", "hardware_delay_us", "driver_delay_us")),
        )
        labels = {"path": "执行方式", "pickoff": "比较器取样", "software_dispatch": "PWM 封锁方式"}
        for group, keys in groups:
            self._text(panel, group, bold=True, color="#365575").grid(
                row=row, column=0, columnspan=3, sticky="ew", pady=(7, 4))
            row += 1
            for key in keys:
                initial = self._applied[key]
                if key in _CHOICES:
                    pick = ttk.Combobox(panel, values=tuple(_CHOICES[key].values()), state="readonly",
                                        style="Sampling.TCombobox", width=12, font=theme.font(12))
                    pick.set(_CHOICES[key][initial])
                    self._inputs[key] = pick
                    self._text(panel, labels[key]).grid(row=row, column=0, sticky="w", pady=2)
                    pick.grid(row=row, column=1, columnspan=2, sticky="ew", padx=(5, 0), pady=2)
                else:
                    title, unit = self._numeric_index[key]
                    entry = ttk.Entry(panel, width=7, style="Sampling.TEntry", justify="right", font=theme.font(12))
                    entry.insert(0, f"{initial:g}")
                    entry.bind("<Return>", lambda _e: self.commit())
                    self._inputs[key] = entry
                    self._text(panel, title).grid(row=row, column=0, sticky="w", pady=2)
                    entry.grid(row=row, column=1, sticky="ew", padx=(5, 3), pady=2)
                    self._text(panel, unit, size=11, color=theme.MUTED).grid(row=row, column=2, sticky="w")
                row += 1
        parameters.connect_widgets()

        footer = ttk.Frame(side, style="SystemCard.TFrame", padding=(12, 6, 12, 9))
        footer.grid(row=2, column=0, sticky="ew")
        ttk.Button(footer, text="更新计算", style="SamplingPrimary.TButton", command=self.commit).pack(fill="x")
        self._text(footer, "", size=11, color=theme.MUTED, textvariable=self._status, wraplength=230).pack(
            fill="x", pady=(6, 0))

    def _toggle_parameters(self):
        if self._parameters.winfo_manager():
            self._parameters.grid_remove()
            self._side_button.configure(text="展开设置")
        else:
            self._parameters.grid()
            self._side_button.configure(text="收起设置")

    def _build_display(self):
        right = self.right = ttk.Frame(self, style="SystemCard.TFrame")
        right.grid(row=1, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(3, weight=1)

        cards = ttk.Frame(right, padding=(10, 7, 10, 4), style="SystemCard.TFrame")
        cards.grid(row=0, column=0, sticky="ew")
        cards.columnconfigure((0, 1, 2), weight=1, uniform="protection")
        self._cards = {}
        for index, (key, title, color, fill) in enumerate((
                ("action", "所选路径 · 栅极撤销", "#174d8b", "#eef5fd"),
                ("hardware", "硬件关断 · 角点最晚", HARDWARE, "#fcf5ee"),
                ("software", "软件关断 · 扫点最晚", ANALOG, "#edf8f6"))):
            item = tk.Frame(cards, background=fill, padx=9, pady=5)
            item.grid(row=0, column=index, sticky="ew", padx=(0 if index == 0 else 3, 0 if index == 2 else 3))
            self._text(item, title, size=11, color=color, background=fill).pack(fill="x")
            main = self._text(item, "—", size=19, bold=True, color=color, background=fill)
            main.pack(fill="x")
            caption = self._text(item, "正在求解", size=11, color=theme.MUTED, background=fill)
            caption.pack(fill="x")
            self._cards[key] = main, caption
        self.drawing = _SignalDrawing(right, self._routes)
        self.drawing.grid(row=1, column=0, sticky="ew", padx=9)

        selector = ttk.Frame(right, style="SystemCard.TFrame", padding=(10, 0, 8, 3))
        selector.grid(row=2, column=0, sticky="ew")
        self._tabs = {}
        for key, label in _VIEWS.items():
            button = ttk.Button(selector, text=label, style="Chain.TButton", command=lambda view=key: self.select_view(view))
            button.pack(side="left", padx=(0, 4))
            self._tabs[key] = button
        self._jump = ttk.Button(selector, text="定位关断", command=self._seek_gate, style="SystemMini.TButton")
        self._jump.pack(side="right")
        self._event_picker = ttk.Menubutton(selector, text="事件", style="Sampling.TButton")
        self._event_menu = tk.Menu(self._event_picker, tearoff=False)
        self._event_picker.configure(menu=self._event_menu)
        self._event_picker.pack(side="right", padx=(1, 4))

        stack = self.stack = ttk.Frame(right, style="SystemCard.TFrame", padding=(9, 1, 9, 0))
        stack.grid(row=3, column=0, sticky="nsew")
        stack.columnconfigure(0, weight=1)
        stack.rowconfigure(1, weight=1)
        self._compare = ttk.Frame(stack, style="SystemCard.TFrame")
        self._compare.columnconfigure(0, weight=1)
        self._matrix = ttk.Treeview(self._compare, columns=("label", "now", "next", "delta"), show="headings",
                                    height=len(COMPARISON), selectmode="none", style="Chain.Treeview")
        for key, width, title in (("label", 202, "指标"), ("now", 108, "当前"), ("next", 108, "对比"), ("delta", 102, "变化")):
            self._matrix.heading(key, text=title, anchor="w" if key == "label" else "center")
            self._matrix.column(key, width=width, minwidth=80, anchor="w" if key == "label" else "center")
        self._matrix.tag_configure("striped", background="#f4f8fc")
        self._matrix.grid(row=1, column=0, sticky="ew")
        comparison_tools = ttk.Frame(self._compare, style="SystemCard.TFrame")
        comparison_tools.grid(row=0, column=0, sticky="ew", pady=(1, 5))
        self._text(comparison_tools, "对比 CFB").pack(side="left", padx=(1, 6))
        capacitor = ttk.Entry(comparison_tools, width=8, justify="right", style="Sampling.TEntry")
        capacitor.insert(0, f"{self._applied['candidate_cap_nf']:g}")
        capacitor.bind("<Return>", lambda _event: self.commit())
        capacitor.pack(side="left")
        self._inputs["candidate_cap_nf"] = capacitor
        self._text(comparison_tools, "nF", color=theme.MUTED).pack(side="left", padx=(4, 7))
        ttk.Button(comparison_tools, text="更新对比", command=self.commit, style="SystemMini.TButton").pack(side="left")
        self._compare_apply = ttk.Button(comparison_tools, text="应用到 IINV", command=self._adopt,
                                         style="Sampling.TButton")
        self._compare_apply.pack(side="right", padx=(3, 0))
        self._chart_holder = ttk.Frame(stack, height=176, width=64, style="SystemCard.TFrame")
        self._chart_holder.grid(row=1, column=0, sticky="nsew")
        self._chart_holder.pack_propagate(False)
        self._method = _ScrollPage(stack, width=210, padding=(12, 5, 12, 10))
        self._footer = ttk.Frame(right, style="SystemCard.TFrame", padding=(10, 0, 10, 5))
        self._footer.grid(row=4, column=0, sticky="ew")
        self.playback = WavePlayback(self._footer, self._frame)
        self.playback.speed_picker.configure(font=theme.font(13))
        self.playback.pack(fill="x")
        self._note = self._text(self._footer, "", size=11, color=theme.MUTED)
        self._note.pack(fill="x", pady=(3, 0))
        self._note.bind("<Configure>", lambda event: self._note.configure(wraplength=max(40, event.width - 5)))
        self.select_view("fault")

    def commit(self):
        try:
            changed = {}
            for key, widget in self._inputs.items():
                raw = widget.get()
                if key in _CHOICES:
                    raw = next(name for name, label in _CHOICES[key].items() if label == raw)
                changed[key] = raw
            settings = normalize_settings({**self._applied, **changed})
        except (ValueError, StopIteration) as error:
            self._status.set(str(error) or "请选择有效的工况。")
            return False
        if settings != self._applied:
            self._applied = settings
            self._change(settings)
            self._run()
        elif self.error and self._future is None:
            self._run()
        return True

    def _adopt(self):
        if not self.commit() or self.solution is None or self.solution["candidate"] is None:
            return
        alternative = self._applied["candidate_cap_nf"]
        current = self.solution["cap_nf"]
        if current == alternative:
            return
        self._apply_cap(alternative)
        box = self._inputs["candidate_cap_nf"]
        box.delete(0, "end")
        box.insert(0, f"{current:g}")
        self.commit()

    def _run(self):
        self._cancel()
        self.solution = None
        self.error = ""
        self.playback.set_window([])
        self.drawing.show()
        self._status.set("正在计算工程工况与过流时序…")
        for main, cap in self._cards.values():
            main.configure(text="—")
            cap.configure(text="正在求解")
        values = self.project["power"][self.topology]
        power = grid_branch_power(self.topology, values)
        direction = "逆变" if power > 0 else "整流" if power < 0 else "待机"
        self._control_note.set(f"单相 HERIC  ·  {direction}  {abs(power)/1000:g} kW  ·  {values['ac_fs_khz']:g} kHz")
        self._future = _WORKER.submit(solve, deepcopy(self.project), dict(self._applied))
        self._poll = self.after(35, self._finish)
        self.select_view(self.mode)

    def _cancel(self):
        if self._poll is not None:
            self.after_cancel(self._poll)
            self._poll = None
        if self._future is not None:
            self._future.cancel()
            self._future = None

    def _finish(self):
        self._poll = None
        if not self._future.done():
            self._poll = self.after(35, self._finish)
            return
        future, self._future = self._future, None
        try:
            self.solution = future.result()
        except (ValueError, ArithmeticError) as error:
            self.error = str(error)
            self._status.set(self.error)
            self.select_view(self.mode)
            return
        self._status.set("参数已同步到工程" if self.project.get(ROUTE, {}).get(self.topology) else "使用默认保护和时序参数")
        self._profile()
        self.select_view(self.mode)

    def _profile(self):
        model = self.solution
        channel = model["channel"]
        io = model["mcu"]
        adc = f"{io['pin']} · {channel['adc_bits']} bit" if io["status"] == "ok" else "通道预设"
        method = {"differential": "差分放大", "shunt": "非反相放大", "hall": "霍尔传感"}[model["method"]]
        self.drawing.set_context(model["settings"]["pickoff"], method, model["cap_nf"], adc, model["method"] == "hall")
        self._tabs["compare"].state(["!disabled"] if model["candidate"] else ["disabled"])
        results = model["baseline"]["timing"]
        main, subtitle = self._cards["action"]
        latest, budget = results["selected_latest_us"], self._applied["budget_us"]
        if model["power_w"] == 0:
            main.configure(text="待机", fg=theme.MUTED)
            subtitle.configure(text="门极已封锁")
        else:
            failed = results["normal_trip"] or results["corner_normal_trip"] or latest is None or latest > budget
            main.configure(text=time_text(results["gate_off_s"]), fg=FAULT if failed else PASS)
            if results["normal_trip"] or results["corner_normal_trip"]:
                caption = "正常工况有越限"
            elif latest is None:
                caption = "所选路径有未触发扫点"
            else:
                path = {"hardware": "硬件先动", "software": "软件先动"}.get(results["winner"], "未动作")
                caption = f"{path} · 预算 {budget - latest:+.1f} µs"
            subtitle.configure(text=caption)
        for path in ("hardware", "software"):
            cell, foot = self._cards[path]
            bound = results["bounds"][path]
            latest_path = bound["latest_us"]
            color = FAULT if latest_path is None or latest_path > budget else HARDWARE if path == "hardware" else ANALOG
            cell.configure(text="含未触发" if latest_path is None else f"{latest_path:.1f} µs", fg=color)
            foot.configure(text=f"动作 {bound['observed']}/{bound['total']} · 正常越限 {bound['healthy_trips']}")
        self._fill_comparison()
        self._fill_method()

    def _fill_comparison(self):
        self._matrix.delete(*self._matrix.get_children())
        model = self.solution
        original, alternative = model["baseline"], model["candidate"]
        if alternative is None:
            return
        cap, proposed = model["cap_nf"], model["settings"]["candidate_cap_nf"]
        self._matrix.heading("now", text=f"当前 · {cap:g} nF")
        self._matrix.heading("next", text=f"对比 · {proposed:g} nF")
        for index, (key, label, unit, digits) in enumerate(COMPARISON):
            old, new = original["metrics"][key], alternative["metrics"][key]
            if key == "phase_loop_deg":
                hertz = original["metrics"]["phase_frequency_hz"]
                label = f"模拟相位 @ {hertz:g} Hz"
            def reading(value):
                return "—" if value is None else f"{value:.{digits}f} {unit}"
            if old is None or new is None:
                delta = "—"
            else:
                difference = round(new - old, digits)
                delta = f"{difference:+.{digits}f} {unit}" if difference else f"{0:.{digits}f} {unit}"
            self._matrix.insert("", "end", values=(label, reading(old), reading(new), delta),
                                tags=(("striped",) if index % 2 else ()))
        self._compare_apply.state(["disabled"] if cap == proposed else ["!disabled"])

    def _fill_method(self):
        page = self._method
        page.clear()
        solved = self.solution
        timing = solved["baseline"]["timing"]
        metrics = solved["baseline"]["metrics"]
        v, io = solved["channel"], solved["mcu"]
        role = mcu.ROLES.get(io["role"], "")
        adc = (f"{role} · {io['chip']} / {io['pin']} {io['pin_label']}"
               if io["status"] == "ok" else f"采样电路预设 · {io['detail']}")
        low, high = timing["software_range_a"]
        hard = timing["hardware_range_a"]
        items = [
            ("参考面与参数", f"IINV 位于桥侧 L1。PCS {solved['power_w']:+g} W，直流母线 {solved['bus_v']:g} V，"
             f"电网 {solved['grid_v']:g} V RMS / {solved['grid_hz']:g} Hz。\n{adc}，{v['adc_bits']} bit / {v['adc_ref_v']:g} V。"
             f" 控制为{solved['algorithm']}，实算稳态交流有功 {metrics['measured_w']:+.0f} W。"),
            ("保护阈值与量化", f"软件名义比较码 {timing['software_codes'][0]} / {timing['software_codes'][1]}。"
             f"对应线性误差包络为 {low[0]:.2f}～{low[1]:.2f} A / {high[0]:.2f}～{high[1]:.2f} A。\n"
             f"硬件比较器阈值幅值 {hard[0]:.2f}～{hard[1]:.2f} A。"
             "共用前端时，阻容与静态误差另外进入时域扫点。"),
            ("模拟与数字计算", f"VADC(0)={solved['adc_zero_v']:g} V，G={solved['adc_gain_v_a']:.5g} V/A。"
             f" 每码 {metrics['adc_lsb_a']:.5g} A。LSB=VREF/2ᴺ，I=(码值×LSB−VADC(0))/G。\n"
             "反馈极点 f=1/(2π·RF·CFB)，整链相位由模拟极点与非反相零点合成。"
             "ADC 端载波纹波取一个工频周期内各载波去线性趋势后的最大峰峰值。"),
            ("时间基准", f"t=0 为注入开始。PWM 周期 {1e6/solved['pwm_hz']:.2f} µs，"
             f"S/H 采集 {v['adc_acq_us']:g} µs，转换 {self._applied['conversion_us']:g} µs，"
             f"软件处理 {v['latency_us']:g} µs，驱动 {self._applied['driver_delay_us']:g} µs。"
             f"时域步长 {metrics['resolution_us']:.3f} µs，故障观察 {metrics['window_us']:.1f} µs。"),
        ]
        items.extend(("模型与验证", note) if i == 0 else ("", note) for i, note in enumerate(METHOD_NOTES))
        if solved["input_checks"]:
            items.append(("采样电路待复核", "\n".join(f"{row['label']}　{row['detail']}" for row in solved["input_checks"])))
        for title, details in items:
            if title:
                self._text(page.content, title, size=14, bold=True).pack(fill="x", pady=(10, 3))
            label = self._text(page.content, details, color=theme.MUTED)
            label.pack(fill="x", pady=(1, 5))
            page.wrap(label)
        page.connect_widgets()

    def _figure_init(self):
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
        from matplotlib.figure import Figure

        self.figure = Figure(figsize=(6, 2.8), dpi=100, facecolor=theme.CARD)
        self._canvas = FigureCanvasTkAgg(self.figure, master=self._chart_holder)
        widget = self._canvas.get_tk_widget()
        widget.unbind("<Map>")
        widget.pack(fill="both", expand=True)
        self._canvas.mpl_connect("button_press_event", self._click_chart)
        self._canvas.mpl_connect("draw_event", self._cache_chart)

    def select_view(self, mode):
        if mode == "compare" and self.solution and self.solution["candidate"] is None:
            mode = "fault"
        self.playback.pause()
        self.mode = mode
        for name, widget in self._tabs.items():
            widget.configure(style="ChainActive.TButton" if name == mode else "Chain.TButton")
        self._compare.grid_remove()
        self._method.grid_remove()
        self._chart_holder.grid_remove()
        self._footer.grid_remove()
        self._jump.state(["disabled"])
        self._event_picker.state(["disabled"])
        if mode in ("compare", "method"):
            self.drawing.grid_remove()
        else:
            self.drawing.grid()
        if mode == "method":
            self._method.grid(row=0, column=0, rowspan=2, sticky="nsew")
            if self.solution is None:
                self._method.clear()
            self.drawing.show()
            return
        self._chart_holder.grid()
        if mode == "compare" and self.solution:
            self._compare.grid(row=0, column=0, sticky="ew")
        else:
            self._footer.grid()
        self._note.configure(text="")
        if self._canvas is None:
            self._figure_init()
        self._copied = None
        self._cursor = []
        if self.solution is None:
            self.figure.clear()
            self._wave = None
            self._axes = ()
            axis = self.figure.subplots()
            axis.set_axis_off()
            axis.text(.5, .5, self.error or "正在求解 IINV 电流与过流时序…",
                      transform=axis.transAxes, ha="center", va="center", fontfamily=CHART_FONT, color=theme.MUTED)
            self._canvas.draw_idle()
            return
        self._axes = draw(self.figure, self.solution, mode)
        if mode == "compare":
            self.drawing.show()
            self._canvas.draw_idle()
            return
        self._wave = self.solution["baseline"][mode]
        time = self._wave["time_s"]
        self._cursor = [ax.axvline(time[0] * 1e6, c="#445e7d", lw=1., ls="--", animated=True) for ax in self._axes]
        origin = 0. if mode == "fault" else time[0]
        self.playback.set_window(time, index=int(np.argmin(abs(time - origin))), unit="µs", origin_s=origin)
        if mode == "fault":
            timing = self.solution["baseline"]["timing"]
            gate = timing["gate_off_s"]
            if gate is not None and time[0] <= gate <= time[-1]:
                self._jump.state(["!disabled"])
            self._event_menu.delete(0, "end")
            self._event_menu.add_command(label="电流注入开始   0 µs", command=lambda: self.playback.seek_time(0.))
            for key, name in EVENTS:
                clock = timing[key]
                if clock is not None and time[0] <= clock <= time[-1]:
                    self._event_menu.add_command(label=f"{name}   {time_text(clock)}",
                                                 command=lambda t=clock: self.playback.seek_time(t))
            self._event_picker.state(["!disabled"])
            self._note.configure(text="红线为栅极撤销，之后保留试验注入。蓝、棕水平点线分别是软件与硬件阈值。")
        else:
            self._note.configure(text="蓝点表示转换结果可用。每个载波起点用最近完成的 ADC 码更新电流环。")
        self._canvas.draw_idle()

    def _seek_gate(self):
        if self.solution and self.mode == "fault":
            gate = self.solution["baseline"]["timing"]["gate_off_s"]
            if gate is not None:
                self.playback.seek_time(gate + self.solution["baseline"]["metrics"]["resolution_us"] * .501e-6)

    def _frame(self, index):
        if self._wave is None or self.solution is None:
            return
        wave = self._wave
        t = wave["time_s"][index]
        study = self.solution["baseline"]
        adc = study["adc"]
        capture = np.searchsorted(adc["soc_s"], t, side="right") - 1
        read = np.searchsorted(adc["ready_s"], t, side="right") - 1
        events = study["timing"]
        bridge = int(wave["bridge_state"][index])
        trips = {key: bool(self.mode == "fault" and (event := events[name]) is not None and t >= event)
                 for key, name in (("hardware", "hardware_trip_s"), ("software", "software_command_s"))}
        self.drawing.show(bridge=bridge, gate=bridge == 2,
                          adc=(capture >= 0 and t < adc["capture_s"][capture]), **trips)
        shown = str(adc["code"][read]) if read >= 0 else "—"
        self.playback.set_readout(f"IINV {wave['phase_current_a'][index]:+.2f} A  ·  "
                                  f"ADC 引脚 {wave['adc_v'][index]:.3f} V  ·  ADC 码 {shown}  ·  "
                                  f"反馈 {wave['feedback_a'][index]:+.2f} A")
        for cursor in self._cursor:
            cursor.set_xdata((t * 1e6, t * 1e6))
        if self._copied is not None:
            self._canvas.restore_region(self._copied)
            for cursor in self._cursor:
                cursor.axes.draw_artist(cursor)
            self._canvas.blit()

    def _cache_chart(self, _event):
        self._copied = self._canvas.copy_from_bbox(self.figure.bbox) if self._cursor else None
        for cursor in self._cursor:
            cursor.axes.draw_artist(cursor)

    def _click_chart(self, event):
        if event.button == 1 and event.inaxes in self._axes and event.xdata is not None and self.mode in ("fault", "normal"):
            self.playback.seek_time(event.xdata * 1e-6)

    def destroy(self):
        self._cancel()
        self.playback.pause()
        super().destroy()
