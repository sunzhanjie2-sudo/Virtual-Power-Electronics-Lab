"""Native configuration, oscilloscope and event trace for the digital controller."""
from bisect import bisect_left, bisect_right
import tkinter as tk
from tkinter import filedialog, ttk

from . import digital_control as dc, theme
from .editor import _ScrollPage, _configure_styles, _input_text
from .comparison import ComparisonPane
from .time_cursors import EventCursors


def show_harmonics(tree, note, result):
    tree.delete(*tree.get_children())
    if not result:
        note.configure(text="运行仿真后显示网侧电压和电流频谱。")
        return
    quality = result["quality"]
    def number(value):
        return "—" if value is None else f"{value:.4f}"
    note.configure(text=f"最后一个工频周期   PF {number(quality['pf'])}    "
                        f"基波位移因数 {number(quality['dpf'])}    电流 THD₂–₂₅ {number(quality['i_thd_pct'])}%")
    base = quality["harmonics"][0]["i_rms"]
    for harmonic in quality["harmonics"]:
        current, order = harmonic["i_rms"], harmonic["order"]
        tree.insert("", "end", values=(order, f"{order * result['info']['line_hz']:g}",
                    number(harmonic["v_rms"]), number(current), number(100*current/base if base > 1e-12 else None)))


class DigitalControllerView(ttk.Frame):
    def __init__(self, parent, data, *, on_change, on_open):
        super().__init__(parent, padding=(12, 8))
        _configure_styles(self)
        self.data, self.on_change = data, on_change
        self.applied = dc.normalize(data.get(dc.ROUTE, {}).get(data["topology"]))
        self.branches = self.applied.get("pr_branches", {})
        self.result, self.baseline, self.vars = None, None, {}
        self.applied_result = None
        self.note = tk.StringVar()
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 7))
        self.fold = ttk.Button(bar, text="收起参数 ‹", style="SystemMini.TButton", command=self.toggle)
        self.fold.pack(side="left")
        ttk.Label(bar, text="单相 HERIC  /  数字电流闭环", font=theme.font(17, True)).pack(side="left", padx=12)
        for label, route in (("C 代码闭环", "c_sil"), ("主功率", "power"), ("IINV 电路", "channel"), ("ADC 时序", "scan"), ("环路扫频", "fra")):
            ttk.Button(bar, text=label, style="SystemMini.TButton",
                       command=lambda key=route: on_open(key)).pack(side="right", padx=(5, 0))
        self.left = _ScrollPage(self, width=330, padding=(15, 12))
        self.left.grid(row=1, column=0, sticky="ns", padx=(0, 8))
        self.form = self.left.content
        self.inputs_open = True
        self.form.columnconfigure(1, weight=1)
        self._heading(0, "控制任务")
        labels = {"algorithm": "控制算法", "profile": "给定工况", "load_edge": "PWM 装载沿"}
        for row, (key, opts) in enumerate(dc.CHOICES.items(), 1):
            var = self.vars[key] = tk.StringVar(value=opts[self.applied[key]])
            self._label(row, labels[key])
            ttk.Combobox(self.form, textvariable=var, values=tuple(opts.values()), state="readonly",
                         font=theme.font(14), style="System.TCombobox", width=15).grid(
                             row=row, column=1, columnspan=2, sticky="ew", pady=4)
        self._heading(4, "时序与调制")
        for row, (key, label, unit, *_) in enumerate(dc.FIELDS, 5):
            self._label(row, label)
            var = self.vars[key] = tk.StringVar(value=_input_text(self.applied[key]))
            entry = ttk.Entry(self.form, textvariable=var, width=11, font=theme.font(16), style="System.TEntry")
            entry.grid(row=row, column=1, sticky="ew", pady=4)
            entry.bind("<Return>", lambda _e: self.run())
            ttk.Label(self.form, text=unit, style="SamplingCard.TLabel").grid(row=row, column=2, padx=(4, 0))
        tip = ttk.Label(self.form, text="附加耗时叠加在 F7 的处理预算上。带宽填 0 时沿用主功率整定。",
                        style="SamplingCard.TLabel", foreground=theme.MUTED, wraplength=285)
        ttk.Button(self.form, text="配置多谐波准 PR 支路…", command=self.edit_branches,
                   style="SystemMini.TButton").grid(row=10, column=0, columnspan=3, sticky="ew", pady=(5, 0))
        tip.grid(row=11, column=0, columnspan=3, sticky="ew", pady=(6, 12))
        actions = ttk.Frame(self.form)
        actions.grid(row=12, column=0, columnspan=3, sticky="ew")
        self.run_button = ttk.Button(actions, text="试算候选", command=self.run, style="SystemMini.TButton")
        self.run_button.pack(side="left", fill="x", expand=True)
        self.apply_button = ttk.Button(actions, text="采用方案", command=self.commit, style="SystemPrimary.TButton")
        self.apply_button.pack(side="left", fill="x", expand=True, padx=3)
        ttk.Button(actions, text="撤销", command=self.discard_candidate, style="SystemMini.TButton").pack(side="left")
        self.export_button = ttk.Button(self.form, text="导出 C99 与回放数据…", command=self.export_c99,
                                        style="SystemMini.TButton")
        self.export_button.grid(row=13, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        self.message = ttk.Label(self.form, textvariable=self.note, wraplength=285, style="SamplingCard.TLabel")
        self.message.grid(row=14, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.left.connect_widgets()
        for var in self.vars.values():
            var.trace_add("write", lambda *_: self._pending())

        right = ttk.Frame(self)
        right.grid(row=1, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        ribbon = ttk.Frame(right, style="SystemCard.TFrame", padding=(12, 8))
        ribbon.grid(row=0, column=0, sticky="ew", pady=(0, 7))
        self.kpis = []
        for i, label in enumerate(("并网有功", "桥侧误差 RMS", "最晚采样至装载")):
            ribbon.columnconfigure(i, weight=1, uniform="metrics")
            ttk.Label(ribbon, text=label, style="SamplingCard.TLabel", foreground=theme.MUTED).grid(row=0, column=i, sticky="w")
            number = ttk.Label(ribbon, style="SamplingCard.TLabel", font=theme.font(21, True))
            number.grid(row=1, column=i, sticky="w")
            self.kpis.append(number)
        self.tabs = ttk.Notebook(right)
        self.tabs.grid(row=1, column=0, sticky="nsew")
        plot = ttk.Frame(self.tabs, style="SystemCard.TFrame", padding=(9, 7))
        self.tabs.add(plot, text="闭环波形")
        toolbar = ttk.Frame(plot, style="SystemCard.TFrame")
        toolbar.pack(fill="x")
        self.window = tk.StringVar(value="六个工频周期")
        selector = ttk.Combobox(toolbar, textvariable=self.window, values=("六个工频周期", "阶跃附近", "最后一周波", "游标所在中断"),
                                state="readonly", width=13, style="System.TCombobox", font=theme.font(14))
        selector.pack(side="left")
        selector.bind("<<ComboboxSelected>>", self.draw)
        self.baseline_button = ttk.Button(toolbar, text="保留本次作对照", style="SystemMini.TButton", command=self.toggle_baseline)
        self.baseline_button.pack(side="right")
        self.delta = ttk.Label(plot, style="SamplingCard.TLabel", foreground="#355b80", wraplength=540)
        self.cursors = EventCursors(plot, self)
        self.canvas = tk.Canvas(plot, bg=theme.CARD, highlightthickness=0, width=320, height=180)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.draw)
        self.canvas.bind("<Button-1>", self.cursors.click)
        self.canvas.bind("<B1-Motion>", self.cursors.drag)
        timeline = ttk.Frame(self.tabs, padding=5)
        self.tabs.add(timeline, text="逐次中断与 PWM")
        self.event_filter = tk.StringVar(value="启动")
        chooser = ttk.Combobox(timeline, state="readonly", width=18, textvariable=self.event_filter,
                               values=("启动", "阶跃附近", "最后 100 次", "延后装载", "忙丢样", "被覆盖"),
                               style="System.TCombobox", font=theme.font(14))
        chooser.pack(anchor="w", pady=(0, 5))
        chooser.bind("<<ComboboxSelected>>", lambda _e: self.show_events())
        self.event_count = ttk.Label(timeline)
        self.event_count.pack(side="bottom", anchor="w", pady=(5, 0))
        self.tree = self._table(timeline, dc.EVENT_COLUMNS, (108, 108, 120, 108, 68, 78, 86, 82))
        self.tree.bind("<Double-1>", self.inspect_event)
        self.tree.bind("<Return>", self.inspect_event)
        summary = ttk.Frame(self.tabs, padding=5)
        self.tabs.add(summary, text="工况与计算方法")
        self.details = tk.Text(summary, wrap="word", width=1, height=5, font=theme.font(14), fg=theme.INK,
                               bg=theme.CARD, relief="flat", padx=14, pady=9, spacing2=3, spacing3=4)
        scroll = ttk.Scrollbar(summary, command=self.details.yview)
        scroll.pack(side="right", fill="y")
        self.details.configure(yscrollcommand=scroll.set)
        self.details.pack(fill="both", expand=True)
        self.details.tag_configure("head", font=theme.font(16, True), foreground=theme.BLUE, spacing1=7)
        quality = ttk.Frame(self.tabs, padding=9)
        self.tabs.add(quality, text="功率质量")
        self.quality_note = ttk.Label(quality, wraplength=600, font=theme.font(14))
        self.quality_note.pack(anchor="w", pady=(0, 6))
        self.harmonics = self._table(quality, ("阶次", "频率 / Hz", "电压 / V RMS", "电流 / A RMS", "占基波电流 / %"),
                                     (74, 105, 120, 120, 140))
        self.comparison_page = ComparisonPane(self.tabs)
        self.tabs.add(self.comparison_page, text="方案对比")
        self.run()

    def edit_branches(self):
        window = tk.Toplevel(self)
        window.title("多谐波准 PR 支路")
        window.transient(self.winfo_toplevel())
        form = ttk.Frame(window, padding=16)
        form.pack(fill="both", expand=True)
        for col, label in enumerate(("阶次", "Kr / Kp", "阻尼带宽 / Hz")):
            ttk.Label(form, text=label).grid(row=0, column=col, padx=6)
        values = {}
        for row, (h, default) in enumerate(dc.PR_DEFAULTS.items(), 1):
            item = self.branches.get(str(h), {})
            ttk.Label(form, text=f"{h} 次").grid(row=row, column=0, padx=6)
            values[str(h)] = {}
            for col, (key, initial) in enumerate((("ratio", default), ("width_hz", 0)), 1):
                var = values[str(h)][key] = tk.StringVar(value=f"{item.get(key, initial):g}")
                ttk.Entry(form, textvariable=var, width=13, font=theme.font(15), style="System.TEntry").grid(row=row, column=col, pady=3, padx=4)
        notice = tk.StringVar(value="倍率为 0 时关闭该阶。带宽为 0 时取基频的 10%。")
        ttk.Label(form, textvariable=notice, wraplength=390).grid(row=5, columnspan=3, pady=8)
        def apply():
            try:
                branches = {h: {k: v.get() for k,v in item.items()} for h,item in values.items()}
                self.branches = dc.normalize({"algorithm":"multi_pr", "pr_branches":branches})["pr_branches"]
            except ValueError as exc:
                notice.set(str(exc))
                return
            self.vars["algorithm"].set(dc.ALGORITHMS["multi_pr"])
            self.run()
            window.destroy()
        ttk.Button(form, text="应用并运行", command=apply).grid(row=6, column=1, columnspan=2, sticky="e")
        window.grab_set()

    def _heading(self, row, text):
        ttk.Label(self.form, text=text, style="SamplingCard.TLabel", font=theme.font(15, True),
                  foreground=theme.BLUE).grid(row=row, column=0, columnspan=3, sticky="w", pady=(4, 5))

    def _label(self, row, text):
        ttk.Label(self.form, text=text, style="SamplingCard.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 9))

    @staticmethod
    def _table(parent, headers, widths):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        cols = tuple(range(len(headers)))
        tree = ttk.Treeview(frame, columns=cols, show="headings", height=5)
        for col, title, width in zip(cols, headers, widths):
            tree.heading(col, text=title)
            tree.column(col, width=width, minwidth=width-8, anchor="center")
        for orient, command, at, sticky in (("vertical", tree.yview, (0, 1), "ns"), ("horizontal", tree.xview, (1, 0), "ew")):
            bar = ttk.Scrollbar(frame, orient=orient, command=command)
            tree.configure(**{("y" if orient == "vertical" else "x") + "scrollcommand": bar.set})
            bar.grid(row=at[0], column=at[1], sticky=sticky)
        tree.grid(row=0, column=0, sticky="nsew")
        return tree

    def _pending(self):
        self.note.set("右侧保留上次试算结果。点击「试算候选」可查看修改后的结果。")
        self.message.configure(foreground=theme.MUTED)
        if hasattr(self, "comparison_page"):
            self.comparison_page.show(None, None, "控制参数已修改 · 待试算")

    def settings(self):
        raw = {key: var.get() for key, var in self.vars.items()}
        for key, options in dc.CHOICES.items():
            raw[key] = next((k for k, label in options.items() if label == raw[key]), None)
        if self.branches:
            raw["pr_branches"] = self.branches
        return dc.normalize(raw)

    def ready(self):
        try:
            cfg = self.settings()
        except ValueError as exc:
            self.note.set(str(exc))
            self.message.configure(foreground="#a03e30")
            return False
        if cfg != self.applied:
            self.note.set("有候选控制参数。请先采用方案或撤销试改。")
            return False
        return True

    def commit(self):
        try:
            cfg = self.settings()
        except ValueError as exc:
            self.note.set(str(exc))
            return False
        if self.result is None or cfg != self.result["config"]:
            if not self.run():
                return False
        if self.applied != cfg:
            self.on_change(cfg)
        self.applied, self.applied_result = cfg, self.result
        self.note.set("已采用当前控制参数。")
        self.render()
        return True

    def set_applied(self, cfg):
        self.applied = dc.normalize(cfg)
        self.branches = self.applied.get("pr_branches", {})
        for key, var in self.vars.items():
            value = self.applied[key]
            var.set(dc.CHOICES[key][value] if key in dc.CHOICES else _input_text(value))
        self.run()

    def discard_candidate(self):
        self.set_applied(self.applied)

    def run(self, *, capture_vectors=False):
        try:
            cfg = self.settings()
            self.result = dc.simulate(self.data, cfg, capture_vectors=capture_vectors)
        except (ArithmeticError, ValueError) as exc:
            self.result = None
            self.note.set(str(exc))
            self.message.configure(foreground="#a03e30")
        else:
            if cfg == self.applied:
                self.applied_result = self.result
            elif self.applied_result is not None:
                self.baseline = self.applied_result
                self.baseline_button.configure(text="清除对照")
            i, m = self.result["info"], self.result["metrics"]
            label = "当前方案" if cfg == self.applied else "候选试算 · 尚未采用"
            self.note.set(f"{label} · {dc.ALGORITHMS[i['algorithm']]} · ADC {i['sample_hz']/1000:g} kSa/s\n"
                          f"错过首沿 {m['late']} 次，忙丢样 {m['dropped']} 次。")
            self.message.configure(foreground="#9a542e" if m["late"] or m["dropped"] else "#087768")
        self.cursors.bind_result(self.result)
        self.render()
        return self.result is not None

    def export_c99(self):
        from .controller_c99 import write_bundle
        if not self.ready() or not self.run(capture_vectors=True):
            return
        chosen = filedialog.asksaveasfilename(parent=self.winfo_toplevel(), title="导出控制器与逐拍回放数据",
                                              defaultextension=".zip", initialfile="HERIC_电流环_C99.zip",
                                              filetypes=[("C99 回放包", "*.zip")])
        if chosen:
            try:
                write_bundle(chosen, self.data, self.result)
            except (OSError, ValueError) as exc:
                self.note.set(f"导出失败。{exc}")
                self.message.configure(foreground="#a03e30")
            else:
                count = len(self.result["replay"]["vectors"])
                self.note.set(f"已导出 C99 电流环和 {count} 拍输入。解压后按包内说明编译核对。")
                self.message.configure(foreground="#087768")

    def toggle(self):
        self.inputs_open = not self.inputs_open
        if self.inputs_open:
            self.left.grid()
        else:
            self.left.grid_remove()
        self.fold.configure(text="收起参数 ‹" if self.inputs_open else "展开参数 ›")

    def toggle_baseline(self):
        if self.baseline is None:
            if not self.run():
                return
            self.baseline = self.result
        else:
            self.baseline = None
        self.baseline_button.configure(text="清除对照" if self.baseline else "保留本次作对照")
        self.render()

    def render(self):
        def metrics(result):
            if not result:
                return None
            q, m = result["quality"], result["metrics"]
            items = (("五次电流", q["harmonics"][4]["i_rms"], "A RMS"), ("电流 THD（2–25 次）", q["i_thd_pct"], "%"),
                     ("总功率因数", q["pf"], ""), ("桥侧跟踪误差", m["tracking_rms_a"], "A RMS"),
                     ("采样至生效最大延迟", m["delay_max_us"], "µs"), ("并网有功", m["grid_w"], "W"))
            return {"metrics": [dict(label=k, value=v, unit=u) for k,v,u in items]}
        self.comparison_page.show(metrics(self.applied_result), metrics(self.result), "当前控制器与本次试算")
        show_harmonics(self.harmonics, self.quality_note, self.result)
        vals = ["—"] * 3
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        if self.result:
            m = self.result["metrics"]
            vals = [f"{m['grid_w']/1000:.3f} kW", f"{m['tracking_rms_a']:.3f} A",
                    f"{m['delay_max_us']:.2f} µs" if m["applied"] else "—"]
            self.details.insert("end", "本次工况\n", "head")
            for name, value in dc.summary_rows(self.result):
                self.details.insert("end", f"{name}　{value}\n")
            if self.result["notes"]:
                self.details.insert("end", "\n扫描与控制设置提示\n", "head")
                self.details.insert("end", "\n".join(self.result["notes"]) + "\n")
        self.details.insert("end", "\n模型与观察窗口\n", "head")
        self.details.insert("end", "\n\n".join(dc.METHOD))
        self.details.configure(state="disabled")
        for widget, value in zip(self.kpis, vals):
            widget.configure(text=value)
        if self.baseline and self.result:
            old, new = self.baseline["metrics"], self.result["metrics"]
            change = f"末周波误差 {new['tracking_rms_a']-old['tracking_rms_a']:+.3f} A"
            if old["step_rms_a"] is not None and new["step_rms_a"] is not None:
                change += f"　阶跃误差 {new['step_rms_a']-old['step_rms_a']:+.3f} A"
            self.delta.configure(text=f"相对对照　{change}　错过首沿 {new['late']-old['late']:+d} 次")
            self.delta.pack(fill="x", before=self.canvas, pady=(5, 0))
        else:
            self.delta.pack_forget()
        self.draw()
        self.show_events()

    def show_events(self):
        self.tree.delete(*self.tree.get_children())
        if not self.result:
            self.event_count.configure(text="无事件")
            return
        events = self.result["events"]
        choice = self.event_filter.get()
        if choice == "阶跃附近" and self.result["info"]["step_ms"] is not None:
            center = bisect_left([e.capture / 1e9 for e in events], self.result["info"]["step_ms"])
            subset = events[max(0, center - 15):center + 85]
        elif choice == "最后 100 次":
            subset = events[-100:]
        elif choice in ("延后装载", "忙丢样", "被覆盖"):
            subset = [e for e in events if e.status == choice][:100]
        elif choice == "阶跃附近":
            subset = []
        else:
            subset = events[:100]
        self.displayed_events = {str(event.capture): event for event in subset}
        for key, event in self.displayed_events.items():
            self.tree.insert("", "end", iid=key, values=tuple("—" if x is None else f"{x:.3f}" if isinstance(x, float) else x
                                                    for x in dc.event_row(event)))
        self.event_count.configure(text=f"当前显示 {len(subset)} 条，整个观察窗 {len(events)} 条。Excel 可导出全部事件。")

    def inspect_event(self, _event=None):
        selected = self.tree.selection()
        if selected:
            self.cursors.pair(self.displayed_events[selected[0]])
            self.cursors.zoom()

    def _held_series(self, key, start, end):
        info = self.result["info"]
        previous = None if key == "feedback_a" else 0.
        points = []
        for e in self.result["events"]:
            if key == "feedback_a":
                if e.finish is None:
                    continue
                at = e.ready / 1e9
                value = e.code * info["lsb_a"] - info["zero_v"] / info["gain_v_a"]
            else:
                if e.load is None:
                    continue
                at = e.load / 1e9
                value = 100 * e.compare / self.result["config"]["pwm_counts"]
            if at > end:
                break
            if at >= start:
                if previous is not None:
                    if not points:
                        points.append((start, previous))
                    points.append((at, previous))
                points.append((at, value))
            previous = value
        if previous is not None:
            if not points:
                points.append((start, previous))
            points.append((end, previous))
        return points

    def draw(self, _event=None):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 80 or h < 90:
            return
        if not self.result:
            c.create_text(w/2, h/2, text=self.note.get(), width=w-70, fill=theme.MUTED, font=theme.font(14))
            return
        wave, info = self.result["wave"], self.result["info"]
        t = wave["time_ms"]
        start, end = 0., t[-1]
        cycle = 1000 / info["line_hz"]
        if self.window.get() == "最后一周波":
            start = end - cycle
        elif self.window.get() == "阶跃附近" and info["step_ms"] is not None:
            start, end = info["step_ms"] - .08*cycle, info["step_ms"] + .18*cycle
        elif self.window.get() == "游标所在中断" and self.cursors.a is not None:
            first, last = sorted((self.cursors.a/1e9, (self.cursors.b if self.cursors.b is not None else self.cursors.a)/1e9))
            pad = max(1e3/info["pwm_hz"], (last-first)/5)
            start, end = max(0.,first-pad), min(t[-1], last+pad)
        low, high = bisect_left(t, start), bisect_right(t, end)
        left, right = 47, w-14
        def x(ms):
            return left + (ms - start) / (end - start) * (right - left)
        colors = {"bridge_a": "#087b70", "reference_a": "#b45d23", "feedback_a": "#3971b6", "duty_pct": "#365f9d"}
        groups = (("桥侧电流 / A", ("bridge_a", "feedback_a", "reference_a"), 30, .58*h),
                  ("有符号占空比 / %", ("duty_pct",), .58*h + 34, h-27))
        for title, keys, top, bottom in groups:
            if bottom <= top:
                continue
            magnitudes = [abs(v) for key in keys for v in wave[key][low:high] if v is not None]
            overlay = self.baseline["wave"][keys[0]] if self.baseline else None
            if overlay is not None:
                magnitudes.extend(abs(v) for v in overlay[low:high])
            limit = max(1., max(magnitudes, default=0.)) * 1.06
            def y(value):
                return (top + bottom)/2 - value * (bottom - top)/(2*limit)
            c.create_text(left, top-13, text=title, anchor="w", fill=theme.INK, font=theme.font(13, True))
            for val in (-limit, 0., limit):
                c.create_line(left, y(val), right, y(val), fill=theme.LINE)
                c.create_text(left-6, y(val), text=f"{val:.0f}", anchor="e", fill=theme.MUTED, font=theme.font(11))
            if overlay is not None and high-low > 1:
                c.create_line(*[xy for j in range(low, high) for xy in (x(t[j]), y(overlay[j]))],
                              fill="#778395", dash=(3, 3), width=2)
            for key in keys:
                if self.window.get() in ("阶跃附近", "游标所在中断") and key in ("feedback_a", "duty_pct"):
                    pts = [xy for at, val in self._held_series(key, start, end) for xy in (x(at), y(val))]
                else:
                    signal = wave[key]
                    visible = [(t[j], signal[j]) for j in range(low, high) if signal[j] is not None]
                    for edge,index,front in ((start,low,True),(end,high,False)):
                        if 0 < index < len(t) and t[index-1] < edge < t[index] and None not in (signal[index-1],signal[index]):
                            value=signal[index-1]+(signal[index]-signal[index-1])*(edge-t[index-1])/(t[index]-t[index-1])
                            if front: visible.insert(0,(edge,value))
                            else: visible.append((edge,value))
                    pts = [xy for at,val in visible for xy in (x(at),y(val))]
                if len(pts) >= 4:
                    opts = {"dash": (5, 3)} if key == "reference_a" else {}
                    c.create_line(*pts, fill=colors[key], width=1.6 if key == "bridge_a" else 1, **opts)
            if info["step_ms"] is not None and start <= info["step_ms"] <= end:
                at = x(info["step_ms"])
                c.create_line(at, top, at, bottom, fill="#988363", dash=(3, 3))
        for k in range(5):
            ms = start + (end - start)*k/4
            tick=f"{ms*1000:.5g} µs" if end-start<1 else f"{ms:.5g} ms"
            c.create_text(x(ms), h-13, anchor="e" if k==4 else "center", text=tick, fill=theme.MUTED, font=theme.font(11))
        for n, (text, key) in enumerate((("给定", "reference_a"), ("实际", "bridge_a"), ("ADC 反馈", "feedback_a"))):
            c.create_text(right-166+n*60, 17, text=text, anchor="w", fill=colors[key], font=theme.font(12, True))
        if self.baseline:
            c.create_text(right-217, 17, text="对照", anchor="w", fill="#68788a", font=theme.font(12, True))
        self.cursors.paint(start, end, left, right, h)
