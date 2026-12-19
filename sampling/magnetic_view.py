"""Measured magnetic component fit, residuals and explicit application to the power stage."""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from . import magnetic_fit as mag, theme
from .editor import _ScrollPage, _configure_styles
from .frequency_response import clear_axes


class MagneticWindow(tk.Toplevel):
    def __init__(self, owner, data, on_change, on_apply):
        super().__init__(owner)
        self.data, self.on_change, self.on_apply = data, on_change, on_apply
        self.top = data["topology"]
        self.title(f"{mag.TITLE} · {data['title']}")
        self.geometry(
            f"{min(1080, self.winfo_screenwidth() - 60)}x{min(710, self.winfo_screenheight() - 100)}"
        )
        self.minsize(735, 510)
        self.transient(owner)
        _configure_styles(self)
        self.measurement = self.result = None
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        bar = ttk.Frame(self, padding=(12, 8))
        bar.grid(row=0, columnspan=2, sticky="ew")
        ttk.Label(bar, text=mag.TITLE, font=theme.font(17, True)).pack(side="left")
        ttk.Button(bar, text="导入阻抗扫描…", command=self.import_file, style="SystemPrimary.TButton").pack(
            side="right"
        )
        ttk.Button(bar, text="导出 LTspice 子电路…", command=self.export).pack(side="right", padx=6)
        side = _ScrollPage(self, width=320, padding=(12, 10))
        side.grid(row=1, column=0, sticky="ns", padx=7)
        form = side.content
        form.columnconfigure(1, weight=1)
        choices = [mag.TARGETS[k] for k in mag.targets(data)]
        self.vars = {}
        fields = (
            ("target", "回填磁件", choices),
            ("model", "等效电路", list(mag.MODELS.values())),
            ("min_hz", "拟合起点 / Hz", None),
            ("max_hz", "拟合终点 / Hz", None),
            ("temperature_c", "样品温度 / °C", None),
            ("bias_a", "直流偏置 / A", None),
            ("fixture", "样品 / 接线", None),
        )
        for i, (key, label, options) in enumerate(fields):
            ttk.Label(form, text=label).grid(row=i, column=0, sticky="w", pady=5, padx=(0, 5))
            var = self.vars[key] = tk.StringVar()
            if options:
                widget = ttk.Combobox(
                    form,
                    textvariable=var,
                    values=options,
                    state="readonly",
                    width=20,
                    font=theme.font(14),
                    style="System.TCombobox",
                )
                widget.current(0)
            else:
                widget = ttk.Entry(
                    form, textvariable=var, width=20, font=theme.font(15), style="System.TEntry"
                )
            widget.grid(row=i, column=1, sticky="ew", pady=4)
            if key == "target":
                widget.bind("<<ComboboxSelected>>", lambda _e: self.load_target())
        ttk.Button(form, text="拟合并保存记录", command=self.evaluate, style="SystemPrimary.TButton").grid(
            row=7, columnspan=2, sticky="ew", pady=(10, 4)
        )
        ttk.Button(form, text="将拟合电感应用到主功率", command=self.apply).grid(
            row=8, columnspan=2, sticky="ew", pady=4
        )
        ttk.Label(
            form,
            wraplength=276,
            justify="left",
            text="频段留空表示全扫频。每 5 个频点留出 1 个核验，"
            "只回填支路电感。损耗计算所用的热态直流电阻需另行测量。",
        ).grid(row=9, columnspan=2, sticky="ew", pady=8)
        side.connect_widgets()
        right = ttk.Frame(self, padding=(5, 2, 12, 6))
        right.grid(row=1, column=1, sticky="nsew")
        self.source = ttk.Label(right, wraplength=510)
        self.source.pack(anchor="w", pady=4)
        self.metrics = ttk.Label(right, font=theme.font(15, True), foreground="#176963", wraplength=570)
        self.metrics.pack(anchor="w", pady=5)
        from .frequency_plot import mount

        self.figure, self.chart = mount(right)
        self.notice = tk.StringVar()
        ttk.Label(self, textvariable=self.notice, padding=(12, 5), wraplength=900).grid(
            row=2, columnspan=2, sticky="ew"
        )
        for key, var in self.vars.items():
            if key != "target":
                var.trace_add("write", lambda *_: self._pending())
        saved = data.get(mag.ROUTE, {}).get(self.top, {})
        first = next((k for k in saved if k in mag.targets(data)), None)
        if first:
            self.vars["target"].set(mag.TARGETS[first])
        self.load_target()
        self.grab_set()

    def _pending(self):
        self.result = None
        self.metrics.configure(text="设置已修改，重新拟合可更新曲线。")

    def target(self):
        return next(k for k, v in mag.TARGETS.items() if v == self.vars["target"].get())

    def load_target(self):
        record = self.data.get(mag.ROUTE, {}).get(self.top, {}).get(self.target(), {})
        self.measurement = record.get("measurement")
        self.result = None
        self.vars["model"].set(mag.MODELS[record.get("model", "rl")])
        for k in ("min_hz", "max_hz", "temperature_c", "bias_a", "fixture"):
            val = record.get(k)
            self.vars[k].set("" if val is None else str(val))
        clear_axes(self.figure)
        self.chart.draw_idle()
        self.source.configure(text=f"当前工程电感 {self.data['power'][self.top][self.target()]:g} µH")
        self.metrics.configure(text="")
        self.notice.set("导入包含 Frequency_Hz、Re_Ohm、Im_Ohm 的 CSV，或带幅值与相位的阻抗表。")
        if self.measurement:
            self.evaluate(save=False)

    def import_file(self, path=None):
        path = path or filedialog.askopenfilename(
            parent=self, title="选择阻抗数据", filetypes=[("阻抗扫描", "*.csv *.tsv *.txt")]
        )
        if not path:
            return
        try:
            self.measurement = mag.read_impedance(path)
        except (OSError, ValueError) as exc:
            self.notice.set(str(exc))
            return
        self.source.configure(text=self.measurement["name"])
        self.evaluate()

    def evaluate(self, *, save=True):
        try:
            if self.measurement is None:
                raise ValueError("请先导入阻抗扫描。")
            record = mag.normalize(
                {
                    **{k: v.get() for k, v in self.vars.items()},
                    "model": next(k for k, v in mag.MODELS.items() if v == self.vars["model"].get()),
                    "measurement": self.measurement,
                }
            )
            result = mag.fit(record)
        except (ValueError, ArithmeticError) as exc:
            self.result = None
            clear_axes(self.figure)
            self.chart.draw_idle()
            self.metrics.configure(text="当前设置无法拟合。")
            self.notice.set(str(exc))
            return False
        if save:
            self.data.setdefault(mag.ROUTE, {}).setdefault(self.top, {})[self.target()] = record
            self.on_change()
        self.result = result
        self.source.configure(
            text=f"{self.measurement['name']}   ·   工程当前值 {self.data['power'][self.top][self.target()]:.5g} µH"
        )
        cp = f"   Cp {result['cp_pf']:.5g} pF" if result["cp_pf"] else ""
        self.metrics.configure(text=f"L {result['l_uh']:.6g} µH   Rs {1000 * result['r_ohm']:.5g} mΩ{cp}")
        clear_axes(self.figure)
        amp, phase = self.figure.subplots(2, 1, sharex=True)
        f = result["frequency_hz"]
        for axis, y1, y2 in (
            (amp, "measured_ohm", "predicted_ohm"),
            (phase, "measured_phase_deg", "predicted_phase_deg"),
        ):
            axis.semilogx(f, result[y2], color="#176963", label="Fit", lw=1.6)
            step = max(1, len(f) // 300)
            axis.semilogx(f[::step], result[y1][::step], ".", color="#ad6a3c", label="Data", ms=3)
            axis.grid(True, which="both", alpha=0.23)
        amp.set_yscale("log")
        amp.set_ylabel("|Z| (ohm)")
        amp.legend(fontsize=8)
        phase.set_ylabel("Phase (deg)")
        phase.set_xlabel("Frequency (Hz)")
        self.figure.subplots_adjust(left=0.14, right=0.97, bottom=0.13, top=0.94, hspace=0.18)
        self.chart.draw_idle()
        self.notice.set(
            f"拟合 {result['fit_count']} 点，误差 {result['fit_rms_pct']:.4g}%。"
            f"留出 {result['validation_count']} 点，误差 {result['validation_rms_pct']:.4g}%。全频段最大误差 {result['max_error_pct']:.4g}%。"
        )
        return True

    def apply(self):
        if not self.evaluate():
            return
        key = self.target()
        try:
            updated = mag.replacement(self.data, key, self.result["l_uh"])
            before = self.data["power"][self.top][key]
            self.on_apply(key, updated)
        except (ValueError, ArithmeticError) as exc:
            self.notice.set(str(exc))
            return
        self.source.configure(text=f"{self.measurement['name']}   ·   工程当前值 {updated[key]:.5g} µH")
        self.notice.set(f"{mag.TARGETS[key]} 已从 {before:.6g} 更新至 {updated[key]:.6g} µH。")

    def export(self):
        if not self.evaluate():
            return
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension=".lib", filetypes=[("LTspice 子电路", "*.lib")]
        )
        if path:
            try:
                mag.write_spice(path, self.result)
            except (ValueError, OSError) as exc:
                self.notice.set(str(exc))
                return
            self.notice.set(f"已导出 {Path(path).name}，子电路名 PCS_MEASURED_L，引脚 P、N。")
