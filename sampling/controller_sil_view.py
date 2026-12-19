"""Interactive desktop bench for a compiled C current controller."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from threading import Event
import tkinter as tk
from tkinter import filedialog, ttk

from . import controller_c99, controller_sil as sil, digital_control as dc, project, theme
from .digital_view import DigitalControllerView, show_harmonics
from .editor import _ScrollPage, _configure_styles

_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pcs-c-sil")
COLORS = ("#0a7876", "#bc6326", "#2863a5")


class SilWindow(tk.Toplevel):
    def __init__(self, parent, data, on_change):
        super().__init__(parent)
        self.data, self.on_change, self.top = data, on_change, data["topology"]
        self.title(f"{sil.TITLE} · {data['title']}")
        self.geometry(
            f"{min(1240, self.winfo_screenwidth() - 44)}x{min(800, self.winfo_screenheight() - 95)}"
        )
        self.minsize(790, 540)
        self.transient(parent)
        _configure_styles(self)
        self.source = self.compiler = self.future = self.timer = self.cancel = self.result = None
        self.run_inputs = None
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        bar = ttk.Frame(self, padding=(10, 7))
        bar.grid(row=0, columnspan=2, sticky="ew")
        self.fold = ttk.Button(
            bar, text="收起参数 ‹", style="SystemMini.TButton", command=self.toggle_inputs
        )
        self.fold.pack(side="left", padx=(0, 8))
        ttk.Label(bar, text="HERIC · C 代码闭环", font=theme.font(18, True)).pack(side="left")
        self.run_button = ttk.Button(
            bar, text="运行 C 闭环", style="SystemPrimary.TButton", command=self.start
        )
        self.run_button.pack(side="right", padx=3)
        self.stop_button = ttk.Button(bar, text="停止", command=self.stop, state="disabled")
        self.stop_button.pack(side="right", padx=3)
        self.export_button = ttk.Button(bar, text="导出结果", command=self.export, state="disabled")
        self.export_button.pack(side="right", padx=3)
        source = ttk.Menubutton(bar, text="控制器源码 ▾", style="SystemMini.TMenubutton")
        source.pack(side="right", padx=3)
        menu = tk.Menu(source, tearoff=False)
        menu.add_command(label="查看或编辑当前 C 源码…", command=self.edit_source)
        menu.add_command(label="选用本机 .c 文件…", command=self.choose_source)
        menu.add_command(label="使用内置 C 控制器", command=lambda: self.select_source(None))
        menu.add_separator()
        menu.add_command(label="指定 GCC 或 Clang…", command=self.choose_cc)
        source.configure(menu=menu)

        self.side = _ScrollPage(self, width=285, padding=(12, 9))
        self.side.grid(row=1, column=0, sticky="ns", padx=(8, 4), pady=(0, 4))
        form = self.side.content
        form.columnconfigure(1, weight=1)
        env = sil.normalize(data.get(sil.ROUTE, {}).get(self.top))
        self.vars, self.physical_fields = {}, []
        self.source_label = ttk.Label(
            form,
            text="内置 pcs_current.c",
            foreground=theme.BLUE,
            style="SamplingCard.TLabel",
            wraplength=246,
        )
        self.source_label.grid(row=0, columnspan=3, sticky="w", pady=4)
        for row, (key, title, choices) in enumerate(
            (("model", "功率级", sil.MODELS), ("precision", "C 精度", sil.PRECISIONS)), 1
        ):
            ttk.Label(form, text=title, style="SamplingCard.TLabel").grid(row=row, column=0, sticky="w")
            var = self.vars[key] = tk.StringVar(self, choices[env[key]])
            ttk.Combobox(
                form,
                state="readonly",
                values=tuple(choices.values()),
                textvariable=var,
                width=17,
                font=theme.font(13),
            ).grid(row=row, column=1, columnspan=2, sticky="ew", pady=3)
        for row, (key, label, unit, *_) in enumerate(sil.FIELDS, 3):
            ttk.Label(form, text=label, style="SamplingCard.TLabel", font=theme.font(13)).grid(
                row=row, column=0, sticky="w"
            )
            var = self.vars[key] = tk.StringVar(self, str(env[key]))
            entry = ttk.Entry(form, textvariable=var, width=8, style="System.TEntry", font=theme.font(14))
            entry.grid(row=row, column=1, sticky="ew", padx=(5, 0), pady=3)
            if row < 8:
                self.physical_fields.append(entry)
            ttk.Label(form, text=unit, style="SamplingCard.TLabel", font=theme.font(12)).grid(
                row=row, column=2, sticky="w", padx=3
            )
        ttk.Label(
            form,
            text="母线、LCL 和采样前端取自工程。F9 提供系数，所选 C 源码决定控制律。",
            wraplength=246,
            style="SamplingCard.TLabel",
            foreground=theme.MUTED,
        ).grid(row=13, columnspan=3, sticky="w", pady=(6, 4))
        ttk.Button(form, text="恢复环境默认值", command=self.defaults).grid(
            row=14, columnspan=3, sticky="w"
        )
        self.side.connect_widgets()

        right = ttk.Frame(self, padding=(4, 0, 8, 4))
        right.grid(row=1, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        self.kpis = []
        ribbon = ttk.Frame(right, style="SystemCard.TFrame", padding=(8, 6))
        ribbon.grid(sticky="ew", pady=(0, 5))
        for i, title in enumerate(("PCC 有功", "桥侧跟踪 RMS", "网流 THD₂₋₂₅", "母线峰峰值")):
            ribbon.columnconfigure(i, weight=1, uniform="k")
            ttk.Label(
                ribbon, text=title, font=theme.font(12), style="SamplingCard.TLabel", foreground=theme.MUTED
            ).grid(row=0, column=i, sticky="w")
            v = ttk.Label(ribbon, text="—", font=theme.font(18, True), style="SamplingCard.TLabel")
            v.grid(row=1, column=i, sticky="w")
            self.kpis.append(v)
        self.tabs = ttk.Notebook(right)
        self.tabs.grid(row=1, column=0, sticky="nsew")
        self.plots = []
        for title in ("工频响应", "开关细节"):
            c = tk.Canvas(self.tabs, bg="white", highlightthickness=0, width=250, height=175)
            self.tabs.add(c, text=title)
            self.plots.append(c)
            c.bind("<Configure>", lambda _e: self.draw())
        events = ttk.Frame(self.tabs, padding=5)
        self.tabs.add(events, text="中断与 PWM")
        self.filter = tk.StringVar(self, "最后 100 次")
        chooser = ttk.Combobox(
            events,
            state="readonly",
            width=16,
            font=theme.font(13),
            textvariable=self.filter,
            values=("最后 100 次", "最初 100 次", "忙丢样", "延后装载", "被覆盖"),
        )
        chooser.pack(anchor="w", pady=(0, 4))
        chooser.bind("<<ComboboxSelected>>", lambda _e: self.show_events())
        self.tree = DigitalControllerView._table(events, dc.EVENT_COLUMNS, (90, 90, 90, 90, 68, 68, 85, 76))
        quality = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(quality, text="功率质量")
        self.quality_note = ttk.Label(quality, wraplength=650, font=theme.font(13))
        self.quality_note.pack(anchor="w", pady=(0, 6))
        self.harmonics = DigitalControllerView._table(
            quality,
            ("阶次", "频率 / Hz", "电压 / V RMS", "电流 / A RMS", "占基波电流 / %"),
            (70, 95, 115, 115, 120),
        )
        methods = ttk.Frame(self.tabs)
        self.tabs.add(methods, text="模型与工况")
        self.info = tk.Text(
            methods,
            wrap="word",
            width=1,
            height=2,
            font=theme.font(13),
            background="white",
            padx=12,
            pady=10,
            relief="flat",
        )
        y = ttk.Scrollbar(methods, command=self.info.yview)
        self.info.configure(yscrollcommand=y.set)
        y.pack(side="right", fill="y")
        self.info.pack(fill="both", expand=True)
        self.note = tk.StringVar(self)
        self.status = ttk.Label(
            self, textvariable=self.note, wraplength=750, foreground="#294d66", padding=(10, 5)
        )
        self.status.grid(row=2, columnspan=2, sticky="ew")
        self.status.bind("<Configure>", lambda e: self.status.configure(wraplength=max(250, e.width - 22)))
        self.tabs.bind("<<NotebookTabChanged>>", lambda _e: self.draw())
        self.bind("<FocusIn>", lambda _e: self.check_inputs())
        for var in self.vars.values():
            var.trace_add("write", self.invalidate)
        self.invalidate()
        self.note.set("点击「运行 C 闭环」。内置算法可离线运行，自定义源码会在本机编译。")

    def toggle_inputs(self):
        if self.side.winfo_manager():
            self.side.grid_remove()
            self.fold.configure(text="展开参数 ›")
        else:
            self.side.grid()
            self.fold.configure(text="收起参数 ‹")

    def settings(self):
        raw = {k: v.get() for k, v in self.vars.items()}
        for k, options in (("model", sil.MODELS), ("precision", sil.PRECISIONS)):
            raw[k] = next(code for code, label in options.items() if raw[k] == label)
        return sil.normalize(raw)

    def defaults(self):
        env = sil.normalize()
        for k, v in self.vars.items():
            v.set(
                sil.MODELS[env[k]]
                if k == "model"
                else sil.PRECISIONS[env[k]]
                if k == "precision"
                else str(env[k])
            )

    def invalidate(self, *_):
        if self.cancel:
            self.cancel.set()
        for entry in self.physical_fields:
            entry.state(
                ["!disabled" if self.vars["model"].get() == sil.MODELS["switching"] else "disabled"]
            )
        self.result = None
        self.export_button.state(["disabled"])
        for v in self.kpis:
            v.configure(text="—")
        self.show_events()
        show_harmonics(self.harmonics, self.quality_note, None)
        self.describe()
        self.draw()
        self.note.set("设置已改变，运行后刷新波形与中断。")

    def select_source(self, path):
        self.source = Path(path) if path else None
        self.source_label.configure(
            text="自定义 · " + self.source.name if self.source else "内置 pcs_current.c"
        )
        self.invalidate()

    def choose_source(self):
        path = filedialog.askopenfilename(
            parent=self, title="选用本机 C 控制器", filetypes=[("C 源码", "*.c")]
        )
        if path:
            self.select_source(path)

    def choose_cc(self):
        path = filedialog.askopenfilename(parent=self, title="选择 GCC 或 Clang 编译器")
        if path:
            self.compiler = path
            self.invalidate()
            self.note.set(f"自定义源码将使用 {path} 编译。")

    def edit_source(self):
        try:
            body = (self.source or controller_c99.ASSETS / "pcs_current.c").read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            self.note.set(str(exc))
            return
        editor = tk.Toplevel(self)
        editor.title("C 控制器源码")
        editor.transient(self)
        bar = ttk.Frame(editor, padding=6)
        bar.pack(fill="x")
        ttk.Label(bar, text="pcs_current_reset 初始化，pcs_current_step 每次有效中断执行。").pack(
            side="left"
        )
        box = tk.Text(editor, width=85, height=29, wrap="none", font=("Consolas", 11), undo=True)
        scroll = ttk.Scrollbar(editor, command=box.yview)
        box.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        box.pack(fill="both", expand=True)
        box.insert("1.0", body)

        def save():
            chosen = filedialog.asksaveasfilename(
                parent=editor,
                title="保存并选用控制器源码",
                initialfile="my_current.c",
                defaultextension=".c",
                filetypes=[("C 源码", "*.c")],
            )
            if chosen:
                try:
                    Path(chosen).write_text(box.get("1.0", "end-1c"), encoding="utf-8")
                except OSError as exc:
                    self.note.set(str(exc))
                    return
                self.select_source(chosen)
                editor.destroy()

        ttk.Button(bar, text="另存并选用…", command=save).pack(side="right")

    def start(self):
        if self.future is not None:
            return
        try:
            env = self.settings()
        except ValueError as exc:
            self.note.set(str(exc))
            return
        self.invalidate()
        data = deepcopy(self.data)
        self.run_inputs = self.inputs(data)
        data.setdefault(sil.ROUTE, {})[self.top] = env
        self.cancel = Event()
        self.run_button.state(["disabled"])
        self.stop_button.state(["!disabled"])
        self.note.set("正在执行 C 控制器与功率级闭环…")
        self.future = _WORKER.submit(
            sil.run, data, env, source=self.source, compiler=self.compiler, cancel=self.cancel
        )
        self.poll()

    def inputs(self, data):
        return (
            data["power"][self.top],
            data["channels"],
            data["mcu"],
            data.get("adc_scan", {}).get(self.top),
            data.get(dc.ROUTE, {}).get(self.top),
        )

    def check_inputs(self):
        if self.run_inputs is not None and self.inputs(self.data) != self.run_inputs:
            self.run_inputs = None
            self.invalidate()
            self.note.set("主功率、采样或 F9 控制参数已改变，请重新运行 C 闭环。")
            return False
        return True

    def stop(self):
        if self.cancel:
            self.cancel.set()
            self.note.set("正在停止本次仿真…")

    def poll(self):
        self.timer = None
        if not self.future.done():
            self.timer = self.after(70, self.poll)
            return
        try:
            if not self.check_inputs() or self.cancel.is_set():
                raise ValueError("本次仿真已停止，可修改设置后重算。")
            self.result = self.future.result()
        except (ValueError, ArithmeticError, OSError) as exc:
            self.note.set(str(exc))
        finally:
            self.future = self.cancel = None
            self.run_button.state(["!disabled"])
            self.stop_button.state(["disabled"])
        if self.result is None:
            return
        r = self.result
        n, m, q = r["native"], r["metrics"], r["quality"]
        self.data.setdefault(sil.ROUTE, {})[self.top] = dict(n["environment"])
        self.on_change()
        for label, value in zip(
            self.kpis,
            (
                f"{m['grid_w'] * 0.001:+.3f} kW",
                f"{m['tracking_rms_a']:.3f} A",
                "—" if q["i_thd_pct"] is None else f"{q['i_thd_pct']:.3f} %",
                f"{n['bus_pp_v']:.3f} V" if "bus_pp_v" in n else "恒压",
            ),
        ):
            label.configure(text=value)
        self.export_button.state(["!disabled"])
        self.note.set(
            f"{n['controller']['source']} · {n['controller']['precision_bits']} 位浮点 · C 中断 {n['isr_calls']} 次"
            f" · PWM 生效 {m['applied']} 次 · 忙丢样 {m['dropped']} 次 · ADC 削顶 {m['clipped']} 次"
        )
        self.describe()
        self.show_events()
        show_harmonics(self.harmonics, self.quality_note, r)
        self.draw()

    def describe(self):
        lines = list(sil.METHOD)
        if self.result:
            r = self.result
            n = r["native"]
            names = {
                "控制算法": "F9 系数配置",
                "准 PR 有效支路 / 网压五次注入": "F9 提供的支路系数 / 网压五次注入",
                "ISR 总耗时": "ISR 预算（加入随机耗时前）",
            }
            records = [
                f"C 源码　{n['controller']['source']} · {n['controller']['source_sha256']}",
                f"功率级　{sil.MODELS[n['environment']['model']]}",
                f"触及比较限幅　{r['metrics']['limited']} 次　　末周波积分点　{n['samples_per_final_cycle']}",
            ]
            if n["isr_elapsed_us"]:
                low, high = n["isr_elapsed_us"]
                records.append(f"本次中断的模拟执行耗时　{low:.3f} 至 {high:.3f} µs")
            if "dc_link" in n:
                link = n["dc_link"]
                records.append(f"直流母线　{link['bus_cap_uf']:g} µF · ESR {link['bus_esr_mohm']:g} mΩ")
            records.extend(
                f"{names.get(k, k)}　{v}" for k, v in dc.summary_rows(r) if k != "模拟端削顶 / 调制限幅"
            )
            lines[:0] = records
        self.info.configure(state="normal")
        self.info.delete("1.0", "end")
        self.info.insert("1.0", "\n\n".join(lines))
        self.info.configure(state="disabled")

    def show_events(self):
        self.tree.delete(*self.tree.get_children())
        if self.result:
            events = self.result["events"]
            choice = self.filter.get()
            subset = (
                events[-100:]
                if choice == "最后 100 次"
                else events[:100]
                if choice == "最初 100 次"
                else [e for e in events if e.status == choice][:100]
            )
            for e in subset:
                self.tree.insert(
                    "",
                    "end",
                    values=tuple(
                        "—" if v is None else f"{v:.3f}" if isinstance(v, float) else v
                        for v in dc.event_row(e)
                    ),
                )

    def draw(self):
        idx = self.tabs.index("current")
        if idx >= 2:
            return
        c = self.plots[idx]
        c.delete("all")
        if not self.result:
            return
        wave = self.result["wave"]
        n = self.result["native"]
        if idx == 0:
            t = wave["time_ms"]
            panels = [
                (
                    "电流 / A",
                    (
                        ("L1 实际", wave["bridge_a"]),
                        ("L1 给定", wave["reference_a"]),
                        ("L2 并网", wave["grid_a"]),
                    ),
                ),
                ("生效占空比 / %", (("PWM", wave["duty_pct"]),)),
            ]
            if n["bus_wave_v"]:
                panels.append(("母线端电压 / V", (("Vdc", n["bus_wave_v"]),)))
            unit = "ms"
        else:
            local = n.get("switch_wave")
            if not local:
                c.create_text(
                    12,
                    18,
                    anchor="nw",
                    text="选择 HERIC 开关桥可观察载波周期内的波形。",
                    font=theme.font(14),
                )
                return
            t = local["time_us"]
            panels = [
                ("桥端差模电压 / V", (("桥端", local["bridge_v"]),)),
                ("电感电流 / A", (("L1 桥侧", local["bridge_a"]), ("L2 并网", local["grid_a"]))),
                ("母线端电压 / V", (("Vdc", local["bus_v"]),)),
            ]
            unit = "µs"
        w, h = c.winfo_width(), c.winfo_height()
        if w < 120 or h < 90:
            return
        left, right = 53, w - 15
        height = (h - 29) / len(panels)

        def x(value):
            return left + (value - t[0]) * (right - left) / (t[-1] - t[0])

        for i, (label, curves) in enumerate(panels):
            top, bottom = i * height + 26, (i + 1) * height - 7
            lo = min(min(v) for _, v in curves)
            hi = max(max(v) for _, v in curves)
            if hi - lo < 1e-9:
                lo -= 0.5
                hi += 0.5

            def y(v):
                return bottom - (bottom - top) * (v - lo) / (hi - lo)

            c.create_text(
                8, i * height + 4, text=label, anchor="nw", font=theme.font(12, True), fill=theme.INK
            )
            for j, (name, vals) in enumerate(curves):
                c.create_text(
                    right - j * 78,
                    i * height + 4,
                    text=name,
                    anchor="ne",
                    font=theme.font(11),
                    fill=COLORS[j],
                )
            for z in (lo, (lo + hi) / 2, hi):
                c.create_line(left, y(z), right, y(z), fill="#e4ebf1")
                c.create_text(
                    left - 4, y(z), text=f"{z:.4g}", anchor="e", font=theme.font(11), fill=theme.MUTED
                )
            for j, (_, vals) in enumerate(curves):
                c.create_line(
                    *[coord for a, b in zip(t, vals) for coord in (x(a), y(b))], fill=COLORS[j], width=1.2
                )
        for k in range(5):
            tick = t[0] + (t[-1] - t[0]) * k / 4
            c.create_text(
                x(tick),
                h - 8,
                text=f"{tick:.4g} {unit}",
                anchor="e" if k == 4 else "w" if k == 0 else "center",
                font=theme.font(11),
            )

    def export(self):
        if not self.check_inputs() or self.result is None:
            return
        name = filedialog.asksaveasfilename(
            parent=self,
            title="导出本次 C 在环仿真",
            initialfile="C闭环结果.json",
            defaultextension=".json",
            filetypes=[("完整仿真结果", "*.json")],
        )
        if name:
            try:
                project.write_json(Path(name), sil.payload(self.result), compact=True)
            except (OSError, ValueError) as exc:
                self.note.set(str(exc))
            else:
                self.note.set(f"已导出工况、C 源码指纹、全部中断与波形到 {name}")

    def destroy(self):
        if self.cancel:
            self.cancel.set()
        if self.timer:
            self.after_cancel(self.timer)
        super().destroy()
