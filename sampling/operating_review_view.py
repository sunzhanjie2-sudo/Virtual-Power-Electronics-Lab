"""Native operating-point review with drill-down to the owning circuit and MCU pin."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from functools import lru_cache
from math import ceil
import tkinter as tk
from tkinter import ttk

from . import adc_scan, mcu, project, theme
from .operating_review import STATES, assess, interval, power_spans


_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sampling-review")
_COLORS = {"fail": "#a13027", "warn": "#98600a", "missing": "#526987", "pass": "#18735d"}


@lru_cache(maxsize=2)
def _power_evidence(topology, settings):
    return power_spans(topology, dict(settings))


def _review(snapshot):
    topology = snapshot["topology"]
    settings = tuple(sorted(snapshot["power"][topology].items()))
    return assess(snapshot, _power_evidence(topology, settings))


class ReviewStrip(ttk.Frame):
    """Summary on the canvas. Reuse F8's worker and ignore replaced projects."""
    def __init__(self, parent, on_filter):
        super().__init__(parent, style="SystemCard.TFrame", padding=(10, 6))
        self._job = self._timer = None
        self._data = None
        self.summary = ttk.Label(self, font=theme.font(14, True), background=theme.CARD)
        self.summary.pack(side="left", padx=(2, 8))
        self.buttons = {}
        for key in ("fail", "warn", "missing", "first"):
            button = ttk.Button(self, style="SystemMini.TButton", command=lambda k=key:on_filter(k))
            button.pack(side="left", padx=3)
            self.buttons[key] = button
        ttk.Label(self, text="点击数字查看对应测点",font=theme.font(12),foreground=theme.MUTED,
                  background=theme.CARD).pack(side="right", padx=(0,6))

    def refresh(self, data):
        # Titles, C source and bench captures do not contribute to this calculation.
        top = data["topology"]
        current = {key:data[key] for key in ("topology", "channels", "mcu", "operating_bounds", adc_scan.ROUTE)}
        current["power"] = {top:data["power"][top]}
        if self._data == current:
            return
        self._data = deepcopy(current)
        if self._timer is not None:
            self.after_cancel(self._timer)
        if self._job is not None:
            self._job.cancel()
        power = current["power"][top]
        self.summary.configure(text=f"{power['power_w']/1000:+g} kW    ·    母线 {power['bus_v']:g} V")
        for key,button in self.buttons.items():
            button.configure(text=f"{STATES.get(key, '首样 > ½ 码')}  …", state="disabled")
        self._job = _WORKER.submit(_review, self._data)
        self._timer = self.after(65, self._poll)

    def _poll(self):
        if not self._job.done():
            self._timer = self.after(65, self._poll)
            return
        self._timer = None
        try:
            rows = self._job.result()
        except (ValueError, ArithmeticError, KeyError):
            self.summary.configure(text="联检未完成，请打开 F8 复核")
            self._data = None
            return
        counts = Counter(row.status for row in rows)
        counts["first"] = sum(row.first_risk for row in rows)
        for key,button in self.buttons.items():
            button.configure(text=f"{STATES.get(key, '首样 > ½ 码')}   {counts[key]}", state="normal")
            button.configure(style="Review" + key + ".TButton" if counts[key] else "SystemMini.TButton")


class OperatingReview(ttk.Frame):
    def __init__(self, parent, data, *, state, on_open, on_change):
        super().__init__(parent, style="System.TFrame", padding=(17, 10, 17, 5))
        self.data, self.on_open, self.on_change = data, on_open, on_change
        self.rows = {}
        self._future = self._poll_id = None
        if state.get("topology") != data["topology"]:
            state = {}
        self.filter = state.get("filter", "all")
        self.sort_key = state.get("sort_key", "state")
        self.descending = state.get("descending", False)
        self.wanted = state.get("route", "")
        self.query = tk.StringVar(self, state.get("query", ""))
        topology = data["topology"]
        power = data["power"][topology]
        header = ttk.Frame(self, style="System.TFrame")
        header.pack(fill="x", pady=(0, 7))
        label = "PCC" if topology not in ("pv", "battery") else "直流输出"
        ttk.Label(header, text=f"{project.TOPS[topology][0]}     {label} {power['power_w']/1000:+g} kW"
                  f"     母线 {power['bus_v']:g} V", style="System.TLabel").pack(side="left")
        self.power_button = ttk.Button(header, text="修改功率工况", style="System.TButton",
                                       command=lambda: self.on_open("power", self.state_snapshot()))
        self.power_button.pack(side="right")

        controls = ttk.Frame(self, style="SystemCard.TFrame", padding=(10, 7))
        controls.pack(fill="x", pady=(0, 1))
        self.filters = {}
        for key, label in {"all": "全部", **STATES, "first": "首样 > ½ 码"}.items():
            button = ttk.Button(controls, command=lambda k=key: self._choose_filter(k),
                                text=label, style="SystemMini.TButton")
            button.pack(side="left", padx=(0, 5))
            self.filters[key] = button
        entry = ttk.Entry(controls, textvariable=self.query, width=19, style="System.TEntry")
        entry.pack(side="right", padx=(6, 0))
        entry.bind("<Escape>", lambda _e: self.query.set(""))
        ttk.Label(controls, text="查找测点", background=theme.CARD).pack(side="right")

        table = ttk.Frame(self, style="SystemCard.TFrame")
        table.pack(fill="both", expand=True)
        columns = (("state", "工况", 76), ("point", "测点", 220), ("input", "工况输入", 155),
                   ("range", "量程裕量", 105), ("swing", "模拟裕量 (mV)", 119), ("trip", "门限码距", 90),
                   ("first", "首样 (LSB)", 108))
        self.sort_labels = {key: label for key, label, _ in columns if key in ("state", "swing", "trip","first")}
        self.tree = ttk.Treeview(table, columns=[col[0] for col in columns], show="headings",
                                 height=5, selectmode="browse")
        for key, label, width in columns:
            self.tree.heading(key, text=label, anchor="w")
            if key in self.sort_labels:
                self.tree.heading(key, command=lambda k=key: self._sort(k))
            self.tree.column(key, width=width, minwidth=65, stretch=key in ("point", "input"), anchor="w")
        for key, color in _COLORS.items():
            self.tree.tag_configure(key, foreground=color)
        sy = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sy.set)
        sy.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._details())
        self.tree.bind("<Double-1>", lambda event: self._open_at(event.y))
        self.tree.bind("<Return>", lambda _e: self._open("channel"))

        panel = ttk.Frame(self, padding=(12, 6), style="SystemCard.TFrame")
        panel.pack(fill="x", pady=(5, 0))
        self.heading = tk.StringVar(self)
        ttk.Label(panel, textvariable=self.heading, background=theme.CARD, foreground=theme.INK,
                  font=theme.font(15, True)).pack(anchor="w")
        self.band = tk.Canvas(panel, height=41, bg=theme.CARD, highlightthickness=0)
        self.band.pack(fill="x", pady=(2, 1))
        self.band.bind("<Configure>", lambda _e: self._draw_band(self._selected()))
        body = ttk.Frame(panel)
        body.pack(fill="x")
        self.description = tk.Text(body, height=4, font=theme.font(13), bg=theme.CARD, fg=theme.INK,
                                   wrap="word", relief="flat", borderwidth=0, highlightthickness=0)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.description.yview)
        self.description.configure(yscrollcommand=scroll.set, state="disabled")
        scroll.pack(side="right", fill="y")
        self.description.pack(fill="x", expand=True)
        actions = ttk.Frame(panel, style="SystemCard.TFrame")
        actions.pack(fill="x", pady=(5, 0))
        self.open_button = ttk.Button(actions, text="打开采样电路", style="SystemPrimary.TButton",
                                      command=lambda: self._open("channel"))
        self.input_button = ttk.Button(actions, text="补充工况…", style="System.TButton", command=self.edit_bounds)
        self.io_button = ttk.Button(actions, text="定位 MCU 引脚", style="System.TButton",
                                    command=lambda: self._open("mcu"))
        self.sync_button = ttk.Button(actions, text="采用该 MCU 的 ADC 参数", style="System.TButton",
                                      command=self.sync_adc)
        self.scan_button = ttk.Button(actions, text="ADC 扫描时序", style="System.TButton",
                                     command=lambda: self._open("scan"))
        self.aperture_button = ttk.Button(actions, text="试配采集窗", style="System.TButton",
                                          command=self.trial_aperture)
        for button in (self.open_button, self.aperture_button, self.input_button, self.io_button, self.sync_button, self.scan_button):
            button.pack(side="left", padx=(0, 6))
        self.query.trace_add("write", lambda *_: self._render())
        self.refresh()

    def _selected(self):
        selection = self.tree.selection()
        return self.rows.get(selection[0]) if selection else None

    def state_snapshot(self):
        selected = self._selected()
        return {"filter": self.filter, "query": self.query.get(), "route": selected.route if selected else self.wanted,
                "topology": self.data["topology"], "sort_key": self.sort_key, "descending": self.descending}

    def refresh(self):
        self._cancel()
        self.wanted = self.state_snapshot()["route"]
        self.rows = {}
        self.tree.delete(*self.tree.get_children())
        self._details()
        self.heading.set("正在核对主功率工况和采样通道…")
        self._future = _WORKER.submit(_review, deepcopy(self.data))
        self._poll_id = self.after(35, self._poll)

    def _cancel(self):
        if self._poll_id is not None:
            self.after_cancel(self._poll_id)
            self._poll_id = None
        if self._future is not None:
            self._future.cancel()
            self._future = None

    def _poll(self):
        if not self._future.done():
            self._poll_id = self.after(35, self._poll)
            return
        future, self._future, self._poll_id = self._future, None, None
        try:
            self.rows = {row.route: row for row in future.result()}
        except (ValueError, ArithmeticError) as exc:
            self.heading.set(f"工况联检未完成　{exc}")
            return
        self._render()

    def _choose_filter(self, key):
        self.filter = key
        self._render()

    def _sort(self, key):
        self.descending = key == self.sort_key and not self.descending
        self.sort_key = key
        self._render()

    def _render(self):
        if not self.rows:
            return
        selected = self.state_snapshot()["route"]
        counts = Counter(row.status for row in self.rows.values())
        for key, button in self.filters.items():
            if key == "first":
                text = f"首样 > ½ 码   {sum(row.first_risk for row in self.rows.values())}"
            else:
                text = f"全部  {len(self.rows)}" if key == "all" else f"{STATES[key]}  {counts[key]}"
            button.configure(text=text, style="SystemPrimary.TButton" if key == self.filter else "SystemMini.TButton")
        self.tree.delete(*self.tree.get_children())
        query = self.query.get().strip().casefold()
        ordered = list(self.rows.values())
        if self.sort_key == "state":
            if self.descending:
                ordered.reverse()
        elif self.sort_key == "first":
            present = [row for row in ordered if row.first_lsb is not None]
            present.sort(key=lambda row: row.first_lsb, reverse=self.descending)
            ordered = present + [row for row in ordered if row.first_lsb is None]
        else:
            metric = "analog_margin_mv" if self.sort_key == "swing" else "trip_margin_codes"
            available = [row for row in ordered if metric in row.budget]
            available.sort(key=lambda row: row.budget[metric], reverse=self.descending)
            ordered = available + [row for row in ordered if metric not in row.budget]
        for key, label in self.sort_labels.items():
            arrow = ("  ▾" if self.descending else "  ▴") if key == self.sort_key else ""
            self.tree.heading(key, text=label + arrow)
        for row in ordered:
            if self.filter not in ("all", row.status) and not (self.filter == "first" and row.first_risk):
                continue
            if query not in f"{row.code} {row.name} {row.nodes}".casefold():
                continue
            budget = row.budget
            span = interval(row.span, row.unit) if row.limits else "专项判据"
            margin = f"{budget['range_margin']:.4g} {row.unit}" if "range_margin" in budget else "—"
            swing = f"{budget['analog_margin_mv']:.4g}" if "analog_margin_mv" in budget else "—"
            self.tree.insert("", "end", iid=row.route, tags=(row.status,), values=(
                STATES[row.status], f"{row.code}   {row.name}", span, margin, swing, budget.get("trip_margin_codes", "—"),
                (("!  " if row.first_risk else "") + f"{row.first_lsb:.4g}") if row.first_lsb is not None else "—"))
        items = self.tree.get_children()
        if items:
            choice = selected if selected in items else items[0]
            self.tree.selection_set(choice)
            self.tree.focus(choice)
            self.tree.see(choice)
        self._details()

    def _details(self):
        row = self._selected()
        self.open_button.state(["!disabled"] if row else ["disabled"])
        self.input_button.state(["!disabled"] if row and row.limits else ["disabled"])
        self.io_button.state(["!disabled"] if row else ["disabled"])
        self.scan_button.state(["!disabled"] if row else ["disabled"])
        self.sync_button.state(["!disabled"] if row and row.syncable else ["disabled"])
        self.aperture_button.state(["!disabled"] if row and row.first_risk and row.binding["status"] == "ok"
                                    and not row.syncable else ["disabled"])
        if not row and self.rows:
            self.heading.set("当前筛选没有匹配的测点")
        lines = []
        if row:
            self.wanted = row.route
            binding = row.binding
            target = f"{mcu.ROLES.get(binding['role'], '待分配')} {binding['pin']}"
            self.heading.set(f"{row.code}   {row.nodes}    →    {target}")
            lines.extend(row.reasons)
            lines.extend(f"{interval((s.low, s.high), row.unit)}　{s.source}" for s in row.evidence)
            if "pin_range" in row.budget:
                pins = interval(row.budget["pin_range"], "V")
                rails = interval(row.budget["rails"], "V")
                lines.append(f"容差下的 ADC 引脚电压 {pins}　允许窗口 {rails}")
            if "trip_codes" in row.budget:
                lower, upper = row.budget["trip_codes"]
                codes = interval(row.budget.get("code_range"))
                lines.append(f"ADC 工况码 {codes}　输入下限 / 上限动作码 {lower} / {upper}　"
                             "码距 ≤ 0 表示静态包络触及门限。")
        self.description.configure(state="normal")
        self.description.delete("1.0", "end")
        self.description.insert("1.0", "\n".join(lines))
        self.description.configure(state="disabled")
        self._draw_band(row)

    def _draw_band(self, row):
        c = self.band
        c.delete("all")
        if not row or not row.limits:
            return
        left, right = 10, max(30, c.winfo_width() - 10)
        lo, hi = row.limits
        bounds = (*row.limits, *(row.span or ()), *row.trips)
        scale = max(1., *map(abs, bounds))
        first, last = min(bounds) / scale, max(bounds) / scale

        def x(value):
            return left + (value / scale - first) / (last - first) * (right - left)

        c.create_line(x(lo), 11, x(hi), 11, width=8, fill="#d4e0ee")
        if row.span:
            a, b = row.span
            c.create_line(x(a), 11, max(x(a) + 2, x(b)), 11, width=5, fill=theme.BLUE)
        for threshold in row.trips:
            c.create_line(x(threshold), 3, x(threshold), 19, fill="#a85624", width=2)
        legend = f"灰色量程  {interval(row.limits, row.unit)}      蓝色工况  {interval(row.span, row.unit)}"
        c.create_text(left, 29, anchor="w", text=legend + f"      棕线动作值  {interval(row.trips, row.unit)}",
                      font=theme.font(12), fill=theme.MUTED)

    def _open_at(self, y):
        route = self.tree.identify_row(y)
        if route:
            self.tree.selection_set(route)
            self._open("channel")

    def _open(self, target):
        if self._selected():
            self.on_open(target, self.state_snapshot())

    def trial_aperture(self):
        row = self._selected()
        if not row or not row.first_risk or row.syncable or row.binding["status"] != "ok":
            return
        top = self.data["topology"]
        plan = adc_scan.normalize(self.data[adc_scan.ROUTE].get(top, {}), top, project.sampling_points(top))
        clock = plan["devices"][row.binding["role"]]["clock_mhz"]
        cycles = ceil(row.aperture_us * clock)
        trial = cycles / clock
        if trial > min(1e7, 1e6 / self.data["channels"][row.route]["values"]["sample_rate_hz"]):
            self.heading.set("首样半码窗口超过通道周期或模型上限，请复核源阻、引脚电容和采样率。")
            return
        self.on_open("aperture", dict(self.state_snapshot(), trial_us=trial, cycles=cycles))

    def sync_adc(self):
        row = self._selected()
        if not row or not row.syncable:
            return
        device = self.data["mcu"]["devices"][row.binding["role"]]
        record = self.data["channels"][row.route]
        values = dict(record["values"], adc_bits=device["adc_bits"], adc_ref_v=device["adc_ref_v"])
        point = project.sampling_points(self.data["topology"])[row.route]
        record["values"] = project.channel(point.kind, record["method"], values)["values"]
        self.on_change()
        self.refresh()

    def edit_bounds(self):
        row = self._selected()
        if not row or row.limits is None:
            return
        topology = self.data["topology"]
        extra = self.data["operating_bounds"].get(topology, {}).get(row.route, {})
        window = tk.Toplevel(self)
        window.title(f"{row.code} · 补充工况")
        window.transient(self.winfo_toplevel())
        window.resizable(False, False)
        box = ttk.Frame(window, padding=17)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=f"{row.name}　({row.unit})", font=theme.font(16, True)).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        ttk.Label(box, text="输入正常工作时的端口范围。联检会合并模型与补充工况的极值。").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(0, 6))
        inputs = {}
        for i, (key, label) in enumerate((("low", "下限"), ("high", "上限"), ("source", "工况 / 来源")), 2):
            ttk.Label(box, text=label).grid(row=i, column=0, sticky="w", padx=(0, 8))
            inputs[key] = tk.StringVar(window, value=extra.get(key, ""))
            entry = ttk.Entry(box, textvariable=inputs[key], width=38, style="System.TEntry")
            entry.grid(row=i, column=1, sticky="ew", pady=2)
            if key == "low":
                entry.focus_set()
        error = tk.StringVar(window)
        ttk.Label(box, textvariable=error, foreground=_COLORS["fail"]).grid(row=5, column=0, columnspan=2, sticky="w")
        buttons = ttk.Frame(box)
        buttons.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(6, 0))

        def apply(_event=None, *, clear=False):
            saved = self.data["operating_bounds"]
            if clear:
                if topology in saved:
                    saved[topology].pop(row.route, None)
                    if not saved[topology]:
                        del saved[topology]
            else:
                try:
                    low = inputs["low"].get().replace("−", "-")
                    high = inputs["high"].get().replace("−", "-")
                    item = project.operating_bound(low, high, inputs["source"].get())
                except ValueError as exc:
                    error.set(str(exc))
                    return
                saved.setdefault(topology, {})[row.route] = item
            window.destroy()
            self.on_change()
            self.refresh()

        if extra:
            ttk.Button(buttons, text="清除补充工况", command=lambda: apply(clear=True)).pack(side="left")
        ttk.Button(buttons, text="应用", style="SystemPrimary.TButton", command=apply).pack(side="right")
        ttk.Button(buttons, text="取消", command=window.destroy).pack(side="right", padx=7)
        window.bind("<Escape>", lambda _e: window.destroy())
        window.bind("<Return>", apply)
        window.grab_set()

    def commit(self):
        return True

    def destroy(self):
        self._cancel()
        super().destroy()
