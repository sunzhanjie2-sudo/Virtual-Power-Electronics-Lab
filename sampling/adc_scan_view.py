"""Interactive scan timeline and before/after previews in the native workbench."""
from copy import deepcopy
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import adc_scan as scan, mcu, project, theme
from .model import METHODS, _validated


COLORS = {"pass": "#067364", "warn": "#95601b", "fail": "#ae382f",
          "skip": theme.MUTED, "unbound": "#805323"}
LANE_LABELS = {"A": "ADC A", "B": "ADC B", "off": "另行采集"}


def _fmt(value):
    if value is None:
        return "—"
    if 0 < abs(value) < .001:
        return "<0.001" if value > 0 else ">−0.001"
    if 10000 <= abs(value) < 1e7:
        return f"{value:,.0f}"
    return f"{value:.4g}"


class ScanView(ttk.Frame):
    def __init__(self, parent, data, *, state, on_change, on_open, on_help, on_status):
        super().__init__(parent, style="System.TFrame", padding=(16, 8, 16, 5))
        self.data, self.on_change, self.on_open = data, on_change, on_open
        self.on_status = on_status
        self.top = data["topology"]
        self.points = project.sampling_points(self.top)
        self.plan = scan.normalize(data.get(scan.ROUTE, {}).get(self.top, {}), self.top, self.points)
        self.role = state.get("role", "main") if state else "main"
        self.wanted = state.get("route", "") if state else ""
        self.problems = tk.BooleanVar(self, state.get("problems", False) if state else False)
        self.rows = {}
        self.result = {}
        self.role_var = tk.StringVar(self, mcu.ROLES[self.role])
        self.columnconfigure(0, weight=1)
        self.rowconfigure(4, weight=1)
        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        picker = ttk.Combobox(head, values=tuple(mcu.ROLES.values()), textvariable=self.role_var,
                              state="readonly", style="System.TCombobox", width=10, font=theme.font(14))
        picker.pack(side="left", padx=(0, 9))
        picker.bind("<<ComboboxSelected>>", lambda _e: self.select_role(("main", "aux")[picker.current()]))
        self.setup_line = ttk.Label(head, style="System.TLabel")
        self.setup_line.pack(side="left", fill="x", expand=True)
        ttk.Button(head, text="计算方法", style="SystemMini.TButton", command=on_help).pack(side="right")
        ttk.Button(head, text="触发与时钟…", style="SystemMini.TButton", command=self.edit_device).pack(side="right", padx=6)

        ribbon = ttk.Frame(self, style="SystemCard.TFrame", padding=(13, 6))
        ribbon.grid(row=1, column=0, sticky="ew")
        self.metrics = []
        for i, title in enumerate(("基准帧触发率", "最后结果就绪", "固件处理后帧余量")):
            ribbon.columnconfigure(i, weight=1, uniform="metric")
            cell = ttk.Frame(ribbon, style="SystemCard.TFrame")
            cell.grid(row=0, column=i, sticky="w")
            tk.Label(cell, text=title, bg=theme.CARD, fg=theme.MUTED, font=theme.font(12)).pack(anchor="w")
            value = tk.Label(cell, bg=theme.CARD, fg=theme.INK, font=theme.font(19, True))
            value.pack(anchor="w")
            self.metrics.append(value)
        self.timeline = tk.Canvas(self, height=107, bg=theme.CARD, highlightthickness=0)
        self.timeline.grid(row=2, column=0, sticky="ew", pady=(1, 6))
        self.timeline.bind("<Configure>", lambda _e: self.draw())

        bar = ttk.Frame(self)
        bar.grid(row=3, column=0, sticky="ew", pady=(0, 4))
        self.table_title = ttk.Label(bar, font=theme.font(14, True))
        self.table_title.pack(side="left")
        ttk.Checkbutton(bar, text="只看需处理项", variable=self.problems, command=self.render).pack(side="right")
        table = ttk.Frame(self)
        table.grid(row=4, column=0, sticky="nsew")
        columns = (("rank", "核 · 序", 57), ("code", "编号", 77), ("name", "采样通道", 172),
                   ("acq", "采集窗 / µs", 86), ("ready", "就绪 / µs", 84),
                   ("adjacent", "换路 / LSB", 93), ("full", "满阶跃 / LSB", 101), ("state", "判定", 83))
        self.tree = ttk.Treeview(table, columns=[c[0] for c in columns], show="headings",
                                 selectmode="browse", height=7)
        for key, title, w in columns:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=w, minwidth=48, stretch=key == "name",
                             anchor="w" if key in ("name", "code") else "center")
        for key, color in COLORS.items():
            self.tree.tag_configure(key, foreground=color)
        sx = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        sy = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(xscrollcommand=sx.set, yscrollcommand=sy.set)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sx.grid(row=1, column=0, sticky="ew")
        sy.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self.details())
        self.tree.bind("<Double-1>", self._double_click)
        self.tree.bind("<Return>", lambda _e: self.edit_slot())

        detail = ttk.Frame(self, style="SystemCard.TFrame", padding=(12, 7))
        detail.grid(row=5, column=0, sticky="ew", pady=(5, 0))
        self.detail_label = tk.Label(detail, bg=theme.CARD, fg=theme.INK, font=theme.font(13),
                                     justify="left", anchor="w", wraplength=900)
        self.detail_label.pack(fill="x")
        detail.bind("<Configure>", lambda e: self.detail_label.configure(wraplength=max(200, e.width - 30)))
        actions = ttk.Frame(detail, style="SystemCard.TFrame")
        actions.pack(fill="x", pady=(5, 0))
        self.tune = ttk.Button(actions, text="调整通道…", command=self.edit_slot, style="SystemPrimary.TButton")
        self.earlier = ttk.Button(actions, text="↑ 提前", command=lambda: self.move(-1), style="SystemMini.TButton")
        self.later = ttk.Button(actions, text="↓ 推后", command=lambda: self.move(1), style="SystemMini.TButton")
        self.circuit = ttk.Button(actions, text="打开采样电路", command=lambda: self.navigate("channel"), style="SystemMini.TButton")
        self.io = ttk.Button(actions, text="定位引脚", command=lambda: self.navigate("mcu"), style="SystemMini.TButton")
        self.bench = ttk.Button(actions, text="导出换路 LTspice…", command=self.export_bench, style="SystemMini.TButton")
        self.bench.pack(side="right")
        for button in (self.tune, self.earlier, self.later, self.circuit, self.io):
            button.pack(side="left", padx=(0, 6))
        self.refresh()

    def commit(self):
        return True  # Dialogs commit atomically and cancel without changing the project.

    def select_role(self, role):
        self.role = role
        self.role_var.set(mcu.ROLES[role])
        self.wanted = ""
        self.render()

    def refresh(self):
        self.result = scan.analyze(self.data, self.points, self.plan)
        self.render()

    def selected(self):
        selection = self.tree.selection()
        return self.rows.get(selection[0]) if selection else None

    def render(self):
        case = self.result[self.role]
        self.rows = {r.route: r for r in case["rows"]}
        cfg = case["config"]
        self.setup_line.configure(text=f"{case['device']['name']}   ·   {scan.TRIGGERS[cfg['trigger']]} ÷ {cfg['divider']}"
                                       f"   ·   ADC {cfg['clock_mhz']:g} MHz")
        for label, unit, number in zip(self.metrics, ("Sa/s", "µs", "µs"),
                                       (case["rate_hz"] if case["scheduled"] else None, case["last_us"], case["margin_us"])):
            label.configure(text=f"{_fmt(number)} {unit}" if number is not None else "—",
                            fg=COLORS["fail"] if number is not None and number < 0 else theme.INK)
        wanted = self.wanted
        self.tree.delete(*self.tree.get_children())
        visible = [r for r in case["rows"] if not self.problems.get() or r.state in ("warn", "fail", "unbound")]
        for row in visible:
            values = (f"{row.lane} · {row.rank}" if row.rank else "—", row.code, row.name,
                      _fmt(row.cycles / cfg["clock_mhz"]) if row.rank else "—",
                      _fmt(row.ready_us) if row.rank else "—", _fmt(row.adjacent_lsb),
                      _fmt(row.full_lsb), scan.STATES[row.state])
            self.tree.insert("", "end", iid=row.route, values=values, tags=(row.state,))
        self.table_title.configure(text=f"扫描顺序    {case['scheduled']} 路参与  /  {len(case['rows'])} 个测点")
        if visible:
            route = wanted if self.tree.exists(wanted) and wanted else visible[0].route
            self.tree.selection_set(route)
            self.tree.see(route)
        self.details()

    def details(self):
        if not self.result:
            return
        row = self.selected()
        self.bench.configure(state="normal" if row and row.full_lsb is not None else "disabled")
        for button in (self.tune, self.earlier, self.later, self.circuit, self.io):
            button.configure(state="normal" if row else "disabled")
        if row is None:
            self.detail_label.configure(text="当前筛选下没有测点。可切换 MCU 或显示全部通道。")
        else:
            self.wanted = row.route
            cfg = self.result[self.role]["config"]
            if not row.rank:
                self.earlier.state(["disabled"])
                self.later.state(["disabled"])
                if "adc_acq_us" not in self.data["channels"][row.route]["values"] or row.state == "unbound":
                    self.tune.state(["disabled"])
                heading = f"{row.code}   {row.name}"
            else:
                group = self.result[self.role]["groups"][row.lane]
                if row is group[0]:
                    self.earlier.state(["disabled"])
                if row is group[-1]:
                    self.later.state(["disabled"])
                heading = (f"{row.code}  ·  {row.pin}     {row.rate_hz:g} Sa/s     前一通道 {row.previous or '—'}     "
                           f"{row.cycles} 个采集时钟，{'虚采后' if row.slot['dummy'] else ''}于 {_fmt(row.capture_us)} µs 锁存"
                           f"     源阻 {_fmt(row.source)} Ω  /  引脚电容 {_fmt(row.cap_nf)} nF")
            message = " ".join(row.notes) or f"名义模型满足半码。目标 {row.target_hz:g} Sa/s，采用{scan.MEMORY[cfg['memory']]}。"
            self.detail_label.configure(text=heading + "\n" + message, fg=COLORS[row.state])
        self.draw()

    def draw(self):
        if not self.result:
            return
        c = self.timeline
        c.delete("all")
        case = self.result[self.role]
        period, last, margin = case["period_us"], case["last_us"], case["margin_us"]
        end = max(period, period - margin if margin is not None else 0)
        left, right = 56, max(160, c.winfo_width() - 53)
        def x(t):
            return left + t / end * (right - left)
        cfg = case["config"]
        selected = self.selected()
        for n, (label, color) in enumerate((("采集", "#108271"), ("转换", "#4585d0"),
                                            ("虚采", "#c2cbd8"), ("固件处理", "#d4a547"))):
            pos = left + 66*n
            c.create_rectangle(pos, 6, pos+10, 14, fill=color, outline="")
            c.create_text(pos+15, 10, anchor="w", text=label, fill=theme.MUTED, font=theme.font(12))
        if margin is not None and margin < 0:
            c.create_text(right, 10, anchor="e", text=f"超时 {_fmt(-margin)} µs   ·   可分核或增大触发分频",
                          fill=COLORS["fail"], font=theme.font(12, True))
        for i, (lane, group) in enumerate(case["groups"].items()):
            y = 31 + 22*i
            c.create_text(8, y, anchor="w", text="ADC " + lane, fill=theme.MUTED, font=theme.font(12, True))
            c.create_rectangle(left, y-7, right, y+7, fill="#eef3f8", outline="")
            for row in group:
                retained = row.capture_us - row.cycles / cfg["clock_mhz"]
                for start, stop, color in ((row.start_us, retained, "#c2cbd8"),
                        (retained, row.capture_us, "#108271"), (row.capture_us, row.ready_us, "#4585d0")):
                    if stop > start:
                        item = c.create_rectangle(x(start), y-7, max(x(start)+1, x(stop)), y+7, fill=color, outline="")
                        c.tag_bind(item, "<Button-1>", lambda _e, k=row.route: self.pick(k))
                if x(row.capture_us) - x(retained) >= 8 + 7*len(row.code):
                    label = c.create_text((x(retained)+x(row.capture_us))/2, y, text=row.code,
                                          font=theme.font(11, True), fill=theme.CARD)
                    c.tag_bind(label, "<Button-1>", lambda _e, k=row.route: self.pick(k))
                if selected is row:
                    outline = c.create_rectangle(x(row.start_us), y-9, max(x(row.start_us)+1, x(row.ready_us)), y+9,
                                                 outline="#103d67", width=2)
                    c.tag_bind(outline, "<Button-1>", lambda _e, k=row.route: self.pick(k))
        c.create_text(8, 75, anchor="w", text="固件", fill=theme.MUTED, font=theme.font(12, True))
        c.create_rectangle(left, 70, right, 80, fill="#eef3f8", outline="")
        if last is not None and cfg["firmware_us"]:
            c.create_rectangle(x(last), 70, x(period-margin), 80, fill="#d4a547", outline="")
        deadline = x(period)
        c.create_line(deadline, 21, deadline, 84, fill=COLORS["fail"] if margin is not None and margin < 0 else theme.MUTED, dash=(3,2))
        c.create_text(left, 94, text="0 µs", anchor="w", fill=theme.MUTED, font=theme.font(11))
        if deadline-left > 280:
            for fraction in (.25, .5, .75):
                pos = x(period*fraction)
                c.create_line(pos, 82, pos, 86, fill=theme.MUTED)
                c.create_text(pos, 94, text=_fmt(period*fraction), fill=theme.MUTED, font=theme.font(11))
        c.create_text(max(left+90, deadline), 94, text=f"帧截止 {_fmt(period)} µs", anchor="e",
                      fill=theme.INK, font=theme.font(12))

    def pick(self, route):
        if not self.tree.exists(route):
            self.wanted = route
            self.problems.set(False)
            self.render()
        self.tree.selection_set(route)
        self.tree.see(route)
        self.details()

    def _double_click(self, event):
        if route := self.tree.identify_row(event.y):
            self.pick(route)
            self.edit_slot()

    def navigate(self, target):
        row = self.selected()
        if row:
            self.on_open(target, {"route": row.route, "role": self.role, "problems": self.problems.get()})

    def accept(self, plan, update=None):
        self.plan = plan
        if update:
            route, values = update
            self.data["channels"][route]["values"] = values
        self.data[scan.ROUTE][self.top] = deepcopy(plan)
        self.on_change()
        self.refresh()

    def move(self, offset):
        row = self.selected()
        if row and row.rank:
            group = self.result[self.role]["groups"][row.lane]
            index = row.rank - 1 + offset
            if 0 <= index < len(group):
                plan = deepcopy(self.plan)
                order = plan["order"]
                a, b = order.index(row.route), order.index(group[index].route)
                order[a], order[b] = order[b], order[a]
                self.accept(plan)

    def edit_device(self):
        return ScanDialog(self)

    def edit_slot(self):
        row = self.selected()
        if row and self.tune.instate(("!disabled",)):
            return ScanDialog(self, row)

    def export_bench(self):
        from .adc_scan_spice import write
        row = self.selected()
        if row is None or row.full_lsb is None:
            return False
        path = filedialog.asksaveasfilename(parent=self.winfo_toplevel(), title="导出 ADC 换路台架",
            defaultextension=".cir", initialfile=f"{row.code}_ADC_scan.cir", filetypes=[("LTspice 网表", "*.cir")])
        if not path:
            return False
        try:
            write(path, self.result[self.role], row, self.data["channels"][row.route]["values"])
        except (OSError, ValueError) as exc:
            messagebox.showerror("导出失败", str(exc), parent=self.winfo_toplevel())
            return False
        self.on_status(f"已导出 {path}。LTspice 运行后在 SPICE Error Log 对照最后两帧的残差。")
        return True


class ScanDialog(tk.Toplevel):
    def __init__(self, owner, row=None):
        super().__init__(owner)
        self.owner, self.row = owner, row
        self.transient(owner.winfo_toplevel())
        self.title("调整通道" if row else "触发与时钟")
        self.resizable(False, False)
        outer = ttk.Frame(self, padding=16)
        outer.pack(fill="both", expand=True)
        title = row.code + "   " + row.name if row else mcu.ROLES[owner.role] + "   触发与时钟"
        ttk.Label(outer, text=title, font=theme.font(16, True)).pack(anchor="w", pady=(0, 10))
        self.fields = ttk.Frame(outer)
        self.fields.pack(fill="x")
        self.vars = {}
        self.choices = {}
        self.inputs = {}
        cfg = owner.plan["devices"][owner.role]
        if row:
            slot = row.slot
            values = owner.data["channels"][row.route]["values"]
            self.add("lane", "采集核", slot["lane"], LANE_LABELS)
            self.add("dummy", "同通道预采", slot["dummy"], {False: "直接保留首样", True: "丢弃首样，再采一次"})
            self.add("adc_acq_us", "有效采集窗口 / µs", values["adc_acq_us"])
            self.add("extra_ohm", "附加驱动源阻 / Ω", slot["extra_ohm"])
            hint = "采集窗口同步写回该通道。附加源阻用于补入驱动器输出或布线串阻，外部滤波电阻已计入。"
        else:
            self.add("trigger", "触发源", cfg["trigger"], {k: scan.TRIGGERS[k] for k in scan.triggers_for(owner.top)})
            for k in ("timer_hz", "divider", "b_divider", "clock_mhz", "conversion_cycles", "offset_us", "firmware_us"):
                self.add(k, scan.LIMITS[k][0], cfg[k])
            self.add("memory", "转换后保持电容", cfg["memory"], scan.MEMORY)
            hint = "转换周期填采集窗以外的占用时钟。ADC B 用于具有第二个独立采样与转换核的器件。固件从全部结果就绪起计。"
        ttk.Label(outer, text=hint, wraplength=425, foreground=theme.MUTED).pack(fill="x", pady=(8, 5))
        self.preview = tk.Label(outer, anchor="w", justify="left", wraplength=440, bg="#e9f3fa",
                                fg=theme.INK, padx=9, pady=7, font=theme.font(13))
        self.preview.pack(fill="x")
        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(12, 0))
        self.apply = ttk.Button(buttons, text="应用到工程", style="SystemPrimary.TButton", command=self.save)
        self.apply.pack(side="right")
        ttk.Button(buttons, text="取消", style="System.TButton", command=self.destroy).pack(side="right", padx=7)
        for var in self.vars.values():
            var.trace_add("write", lambda *_: self.evaluate())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self.save())
        self.grab_set()
        self.evaluate()
        self.update_idletasks()
        parent = owner.winfo_toplevel()
        self.geometry(f"+{max(0, parent.winfo_rootx()+(parent.winfo_width()-self.winfo_reqwidth())//2)}"
                      f"+{max(0, parent.winfo_rooty()+(parent.winfo_height()-self.winfo_reqheight())//2)}")
        self.inputs["adc_acq_us" if row else "trigger"].focus_set()

    def add(self, key, label, value, options=None):
        i = len(self.vars)
        ttk.Label(self.fields, text=label).grid(row=i, column=0, sticky="w", pady=3, padx=(0, 14))
        variable = tk.StringVar(self, options[value] if options else f"{value:g}")
        self.vars[key] = variable
        if options:
            self.choices[key] = {text: k for k, text in options.items()}
            w = ttk.Combobox(self.fields, textvariable=variable, values=list(options.values()),
                             state="readonly", style="System.TCombobox", width=20, font=theme.font(14))
        else:
            w = ttk.Entry(self.fields, textvariable=variable, style="System.TEntry", width=22, font=theme.font(14))
        self.inputs[key] = w
        w.grid(row=i, column=1, sticky="ew", pady=3)

    def evaluate(self):
        owner = self.owner
        role = owner.role
        raw = {k: self.choices[k][v.get()] if k in self.choices else v.get() for k, v in self.vars.items()}
        plan = deepcopy(owner.plan)
        data, update = owner.data, None
        old = owner.result[role]
        try:
            if self.row is None:
                plan["devices"][role].update(raw)
                self.inputs["timer_hz"].configure(state="normal" if raw["trigger"] == "timer" else "disabled")
                if raw["trigger"] != "timer":
                    plan["devices"][role]["timer_hz"] = owner.plan["devices"][role]["timer_hz"]
            else:
                route = self.row.route
                record = data["channels"][route]
                kind = owner.points[route].kind
                values = _validated(METHODS[kind][record["method"]], {**record["values"], "adc_acq_us": raw.pop("adc_acq_us")}, kind)
                update = route, values
                data = {**data, "channels": {**data["channels"], route: {**record, "values": values}}}
                plan["slots"][route] = raw
            plan = scan.normalize(plan, owner.top, owner.points)
            case = scan.analyze(data, owner.points, plan)[role]
        except ValueError as exc:
            self.apply.state(["disabled"])
            self.preview.configure(text=str(exc), fg=COLORS["fail"])
            return None
        lines = [f"帧余量    {_fmt(old['margin_us'])} → {_fmt(case['margin_us'])} µs"]
        if self.row:
            new = next(r for r in case["rows"] if r.route == self.row.route)
            for title, attr in (("相邻换路", "adjacent_lsb"), ("满阶跃", "full_lsb")):
                lines.append(f"{title}    {_fmt(getattr(self.row, attr))} → {_fmt(getattr(new, attr))} LSB")
        else:
            lines.append(f"基准触发率    {_fmt(case['rate_hz'])} Hz     帧长    {_fmt(case['period_us'])} µs")
        self.preview.configure(text="\n".join(lines), fg=theme.INK)
        self.apply.state(["!disabled"])
        return plan, update

    def save(self):
        if result := self.evaluate():
            self.owner.accept(*result)
            self.destroy()
