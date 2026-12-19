"""Desktop frequency-response workbench. Each topology retains one record per measurement plane."""

from copy import deepcopy
import tkinter as tk
from tkinter import filedialog, ttk

from . import adc_scan, digital_control as dc, frequency_response as fra, project, theme
from .editor import _ScrollPage, _configure_styles

MODEL_CONDITION = "桥压至 IINV 标称反馈，含采样模拟前端，时延另列"


class FrequencyWindow(tk.Toplevel):
    def __init__(self, owner, data, on_change, on_control):
        super().__init__(owner)
        self.data, self.on_change, self.on_control = data, on_change, on_control
        self.top = data["topology"]
        self.title(f"{fra.TITLE} · {data['title']}")
        self.geometry(
            f"{min(1170, self.winfo_screenwidth() - 60)}x{min(790, self.winfo_screenheight() - 100)}"
        )
        self.minsize(740, 520)
        self.transient(owner)
        _configure_styles(self)
        self.vars = {}
        self.fields = {}
        self.result = self.measurement = self.old = self.run_data = None
        self.run_inputs = None
        self.loading = True
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        bar = ttk.Frame(self, padding=(13, 8))
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(bar, text=fra.TITLE, font=theme.font(18, True)).pack(side="left")
        ttk.Button(bar, text="导入扫频…", command=self.import_file, style="SystemPrimary.TButton").pack(
            side="right", padx=3
        )
        ttk.Button(bar, text="使用工程 LCL", command=self.use_model).pack(side="right", padx=3)
        self.export_button = ttk.Button(bar, text="导出结果…", command=self.export)
        self.export_button.pack(side="right", padx=3)
        page = _ScrollPage(self, width=320, padding=(12, 8))
        page.grid(row=1, column=0, sticky="ns", padx=(8, 4), pady=(0, 5))
        self.form = page.content
        self.form.columnconfigure(1, weight=1)
        self.row = 0
        self._heading("测量条件")
        self._choice("plane", "注入环路", fra.PLANES)
        self._choice("meaning", "曲线含义", fra.MEANINGS)
        self._choice("provenance", "数据来源", fra.SOURCES)
        self._choice("polarity", "负反馈参考", fra.SIGNS)
        self._entry("condition", "注入点 / 工况")
        self._heading("测量时的控制器")
        self._choice("old_kind", "原补偿", fra.OLD)
        self._entry("old_kp", "原 Kp")
        self._entry("old_zero_hz", "原 PI 零点 / Hz")
        self.freeze_button = self._button("冻结此刻 F9 系数", self.freeze)
        self._heading("候选补偿")
        self._choice("new_kind", "候选控制器", fra.NEW)
        self._entry("new_kp", "候选 Kp")
        self._entry("new_zero_hz", "PI 零点 / Hz")
        self._entry("gain_db", "增益修正 / dB")
        self._entry("delay_us", "附加时延 / µs")
        self.delay_button = self._button("读入 F9 采样至装载时延", self.read_delay)
        self._entry("target_hz", "目标交越 / Hz")
        self._button("按目标交越调增益", self.tune)
        self._button("计算并存入工程", self.compare, primary=True)
        self.apply_button = self._button("将候选增益应用到 F9", self.apply_control)
        page.connect_widgets()
        right = ttk.Frame(self, padding=(6, 0, 9, 6))
        right.grid(row=1, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)
        self.source = ttk.Label(right, wraplength=570)
        self.source.grid(row=0, column=0, sticky="ew", pady=4)
        self.stats = ttk.Label(right, font=theme.font(16, True), foreground="#176963", wraplength=670)
        self.stats.grid(row=1, column=0, sticky="ew", pady=(0, 7))
        tabs = ttk.Notebook(right)
        tabs.grid(row=2, column=0, sticky="nsew")
        chart = ttk.Frame(tabs)
        tabs.add(chart, text="波特图")
        from .frequency_plot import mount

        self.figure, self.chart = mount(chart)
        crosses = ttk.Frame(tabs)
        tabs.add(crosses, text="全部交越点")
        from .digital_view import DigitalControllerView

        self.tree = DigitalControllerView._table(
            crosses, ("曲线", "交越", "频率 / Hz", "相位 / °", "裕量", "单位"), (78, 78, 100, 88, 78, 53)
        )
        guide = ttk.Frame(tabs, padding=12)
        tabs.add(guide, text="测量与公式")
        ttk.Label(
            guide,
            wraplength=490,
            justify="left",
            text=(
                "无表头三列依次为 Hz、dB、度。支持 Bode 100 CSV 及含单位的 CSV / TXT 幅相表。\n\n"
                "完整环路应采用负反馈分母 1+L 的参考方向。仪器记录若包含反向注入的负号，请选反相。"
                "测对象时，IINV 支路以桥压到反馈电流的 A/V 为参考，F9 控制器使用 V/A。\n\n"
                "完整环路更换控制器时 L新=L测×C新/C旧。沿用原控制器只调整增益时，无需拆出 C旧。"
                "PI 为 Kp(1+fz/jf)，零点设为 0 表示比例。数字控制器按实际离散系数计算。\n\n"
                "附加时延是额外纯延迟。原测量已包含的延时应填 0。工程 LCL 含标称采样滤波，PWM 保持效应需单独建模。"
                "交越点在对数频率上插值，PM 取至最近负实轴的有符号角距。Ms 是原频点上的最大灵敏度。\n\n"
                "设置和原始频点随工程保存。F9 回写只调整所用电流环的带宽与按比例联动的增益。"
            ),
        ).pack(anchor="nw")
        self.notice = tk.StringVar()
        ttk.Label(self, textvariable=self.notice, wraplength=925, padding=(12, 5)).grid(
            row=2, columnspan=2, sticky="ew"
        )
        for key, var in self.vars.items():
            if key != "plane":
                var.trace_add("write", lambda *_: self._pending())
        records = data.get(fra.ROUTE, {}).get(self.top, {})
        self.load_plane(next(iter(records), "iinv"))
        self.grab_set()

    def _heading(self, label):
        ttk.Label(self.form, text=label, font=theme.font(14, True), foreground=theme.BLUE).grid(
            row=self.row, columnspan=2, sticky="w", pady=(7, 3)
        )
        self.row += 1

    def _field(self, key, label, choices=None):
        var = self.vars[key] = tk.StringVar()
        ttk.Label(self.form, text=label).grid(row=self.row, column=0, sticky="w", pady=3, padx=(0, 6))
        if choices:
            widget = ttk.Combobox(
                self.form,
                textvariable=var,
                values=list(choices.values()),
                state="readonly",
                width=17,
                font=theme.font(14),
                style="System.TCombobox",
            )
        else:
            widget = ttk.Entry(
                self.form, textvariable=var, width=17, font=theme.font(15), style="System.TEntry"
            )
        widget.grid(row=self.row, column=1, sticky="ew", pady=3)
        self.fields[key] = widget
        self.row += 1
        return widget

    def _choice(self, key, label, options):
        field = self._field(key, label, options)
        if key == "plane":
            field.bind("<<ComboboxSelected>>", lambda _e: self.load_plane(self._plane()))

    def _entry(self, key, label):
        self._field(key, label)

    def _button(self, label, cmd, primary=False):
        button = ttk.Button(
            self.form,
            text=label,
            command=cmd,
            style="SystemPrimary.TButton" if primary else "SystemMini.TButton",
        )
        button.grid(row=self.row, columnspan=2, sticky="ew", pady=3)
        self.row += 1
        return button

    def _sync_controls(self):
        f9 = self._plane() == "iinv" and self.top in dc.SUPPORTED
        kind = self.vars["new_kind"].get()
        replacing = self.vars["meaning"].get() == fra.MEANINGS["loop"] and kind != fra.NEW["relative"]
        old_pi = replacing and self.vars["old_kind"].get() == fra.OLD["pi"]
        new_pi = kind == fra.NEW["pi"]
        self.fields["new_kind"].configure(
            values=[label for code, label in fra.NEW.items() if f9 or code != "f9"]
        )
        self.fields["old_kind"].configure(
            values=[label for code, label in fra.OLD.items() if f9 or code != "snapshot"]
        )
        for widget, enabled in (
            (self.fields["old_kind"], replacing),
            (self.fields["old_kp"], old_pi),
            (self.fields["old_zero_hz"], old_pi),
            (self.fields["new_kp"], new_pi),
            (self.fields["new_zero_hz"], new_pi),
            (self.freeze_button, f9 and replacing),
            (self.delay_button, f9),
            (self.apply_button, f9 and kind == fra.NEW["f9"]),
        ):
            widget.state(["!disabled" if enabled else "disabled"])

    def _pending(self):
        if not self.loading:
            self._sync_controls()
            self.result = None
            self.stats.configure(text="参数已修改，请重新计算。")
            self.export_button.state(["disabled"])

    def _plane(self):
        return next(k for k, v in fra.PLANES.items() if self.vars["plane"].get() == v)

    def load_plane(self, key):
        record = self.data.get(fra.ROUTE, {}).get(self.top, {}).get(key, {})
        self.measurement = record.get("measurement")
        c = fra.config(record.get("config", {"plane": key}))
        self.old = c.get("old_snapshot")
        self.loading = True
        for k, mapping in (
            ("plane", fra.PLANES),
            ("meaning", fra.MEANINGS),
            ("provenance", fra.SOURCES),
            ("polarity", fra.SIGNS),
            ("old_kind", fra.OLD),
            ("new_kind", fra.NEW),
        ):
            self.vars[k].set(mapping[c[k]])
        for k, val in c.items():
            if k in self.vars and k not in ("plane", "meaning", "polarity", "old_kind", "new_kind", "provenance"):
                self.vars[k].set(str(val))
        self.loading = False
        self._sync_controls()
        self.result = None
        fra.clear_axes(self.figure)
        self.chart.draw_idle()
        self.tree.delete(*self.tree.get_children())
        self.export_button.state(["disabled"])
        self.source.configure(
            text=self.measurement["name"]
            if self.measurement
            else "选择扫频文件，或从当前工程生成 LCL 对象。"
        )
        self.stats.configure(text="")
        self.notice.set("")
        if self.measurement:
            self.compare(save=False)

    def _config(self):
        c = {k: var.get() for k, var in self.vars.items()}
        for k, mapping in (
            ("plane", fra.PLANES),
            ("meaning", fra.MEANINGS),
            ("provenance", fra.SOURCES),
            ("polarity", fra.SIGNS),
            ("old_kind", fra.OLD),
            ("new_kind", fra.NEW),
        ):
            c[k] = next(code for code, label in mapping.items() if label == c[k])
        if self.old:
            c["old_snapshot"] = self.old
        return fra.config(c)

    def _controller_inputs(self):
        return (self.data["power"][self.top], self.data["channels"], self.data["mcu"],
                self.data.get(dc.ROUTE, {}).get(self.top), self.data.get(adc_scan.ROUTE, {}).get(self.top))

    def _run(self):
        inputs = self._controller_inputs()
        if self.run_data is None or inputs != self.run_inputs:
            self.run_data = dc.simulate(self.data)
            self.run_inputs = deepcopy(inputs)
        return self.run_data

    def import_file(self, path=None):
        path = path or filedialog.askopenfilename(
            parent=self,
            title="选择扫频幅相数据",
            filetypes=[("扫频数据", "*.csv *.txt *.tsv"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            measurement = fra.read_sweep(path)
        except (ValueError, OSError) as exc:
            self.notice.set(str(exc))
            return
        if (self.measurement and self.measurement["format"].startswith("连续小信号模型")
                and self.vars["condition"].get() == MODEL_CONDITION):
            self.vars["condition"].set("")
        self.measurement = measurement
        self.vars["provenance"].set(fra.SOURCES["auto"])
        self.source.configure(text=measurement["name"])
        self.compare()

    def use_model(self):
        try:
            run = self._run()
            measurement = fra.lcl_reference(self.data, run)
        except (ValueError, ArithmeticError) as exc:
            self.notice.set(str(exc))
            return
        self.load_plane("iinv")
        self.vars["meaning"].set(fra.MEANINGS["plant"])
        self.vars["provenance"].set(fra.SOURCES["auto"])
        self.vars["polarity"].set(fra.SIGNS["as_read"])
        scalar = run["info"]["algorithm"] == "deadbeat"
        self.vars["new_kind"].set(fra.NEW["pi" if scalar else "f9"])
        if scalar:
            self.vars["new_kp"].set("1")
            self.vars["new_zero_hz"].set("0")
        self.vars["gain_db"].set("0")
        self.vars["delay_us"].set("0")
        self.vars["condition"].set(MODEL_CONDITION)
        self.measurement = measurement
        self.compare()
        if scalar:
            self.notice.set(
                "已显示桥压至反馈电流的对象。当前死拍控制含前馈，扫频先采用 Kp = 1 V/A 的比例候选。"
            )

    def freeze(self):
        try:
            self.old = fra.snapshot(self._run())
        except (ValueError, ArithmeticError) as exc:
            self.notice.set(str(exc))
            return
        self.vars["old_kind"].set(fra.OLD["snapshot"])
        self.notice.set(f"已冻结当前控制器，Kp = {self.old['kp']:.6g}，采样率 {self.old['fs_hz']:g} Hz。")

    def read_delay(self):
        try:
            m = self._run()["metrics"]
            lo, hi = m["delay_min_us"], m["delay_max_us"]
            if lo is None or m["dropped"] or m["overwritten"] or hi - lo > 0.001:
                raise ValueError("F9 调度存在丢拍、覆盖或可变延时，当前工况不能等效成一个固定时延。")
            self.vars["delay_us"].set(f"{hi:.9g}")
            self.notice.set("已读入采样至 PWM 生效沿的时延。请核对测量中是否已经包含它。")
        except (ValueError, ArithmeticError) as exc:
            self.notice.set(str(exc))

    def compare(self, *, save=True):
        try:
            if self.measurement is None:
                raise ValueError("请先导入扫频文件或使用工程 LCL。")
            c = self._config()
            record = dict(measurement=self.measurement, config=c)
            run = self._run() if c["new_kind"] == "f9" else None
            result = fra.project_result(self.data, record, run)
        except (ArithmeticError, ValueError) as exc:
            self._pending()
            fra.clear_axes(self.figure)
            self.chart.draw_idle()
            self.tree.delete(*self.tree.get_children())
            self.notice.set(str(exc))
            return False
        if save:
            self.data.setdefault(fra.ROUTE, {}).setdefault(self.top, {})[c["plane"]] = deepcopy(record)
            self.on_change()
        self.result = result
        curve = result["candidate"]

        def measure(k, unit):
            val = curve.get(k)
            return "带内未观测到" if val is None else f"{val:.2f}{unit}"

        self.stats.configure(
            text=(f"最小 PM  {measure('worst_pm_deg', '°')}     最小 GM  {measure('worst_gm_db', ' dB')}"
                  if "gain_crossings" in curve else "对象频响 · 选择补偿器后可计算环路裕量")
        )
        f = curve["frequency_hz"]
        raw = result["baseline"]["frequency_hz"]
        self.source.configure(
            text=(f"{fra.provenance(result)}  ·  {self.measurement['name']}  ·  原始 {raw[0]:g}–{raw[-1]:g} Hz\n"
                  f"候选 {len(f)} 点  ·  {f[0]:g}–{f[-1]:g} Hz  ·  附加时延 {c['delay_us']:.4g} µs")
        )
        fra.draw_bode(self.figure, result)
        self.chart.draw_idle()
        self.tree.delete(*self.tree.get_children())
        for label, kind, hz, phase, margin, unit in fra.crossing_rows(result):
            self.tree.insert(
                "", "end", values=(label, kind, f"{hz:.4g}", f"{phase:.2f}", f"{margin:.2f}", unit)
            )
        self.export_button.state(["!disabled"])
        self.notice.set(" ".join(result["notes"]) or "已按测量范围计算全部交越点。")
        return True

    def tune(self):
        if not self.compare(save=False):
            return
        try:
            self.vars["gain_db"].set(f"{fra.tune_gain(self.result):.12g}")
        except ValueError as exc:
            self.notice.set(str(exc))
            return
        self.compare()

    def apply_control(self):
        if not self.compare(save=False):
            return
        c = self.result["config"]
        if c["new_kind"] != "f9":
            self.notice.set("选择候选控制器「使用当前 F9 电流环」后可回写增益。")
            return
        old = self._run()
        trial = dict(old["config"], bandwidth_hz=old["info"]["bandwidth_hz"] * 10 ** (c["gain_db"] / 20))
        try:
            run = dc.simulate(self.data, trial)
            self.on_control(run["config"])
        except (ValueError, ArithmeticError) as exc:
            self.notice.set(str(exc))
            return
        self.run_data = run
        self.run_inputs = deepcopy(self._controller_inputs())
        self.vars["gain_db"].set("0")
        if self.compare():
            self.notice.set(f"已将候选增益应用到 F9，带宽 {run['info']['bandwidth_hz']:.3f} Hz。")

    def export(self):
        if not self.compare():
            return
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension=".json", filetypes=[("分析结果", "*.json")]
        )
        if path:
            try:
                project.write_json(path, self.result)
            except OSError as exc:
                self.notice.set(str(exc))
                return
            self.notice.set("已导出幅相、全部交越点、候选系数、工况与来源指纹。")
