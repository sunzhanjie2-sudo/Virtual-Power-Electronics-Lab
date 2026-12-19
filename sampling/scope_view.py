"""Synchronized engineering scope for C-SIL, WFS and bench captures."""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

import numpy as np
from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

from . import theme, lab_scope as lab

FONT = FontProperties(family=["Microsoft YaHei", "SimHei", "DejaVu Sans"], size=9)
BLUE, TEAL, ORANGE = "#1861be", "#007f78", "#c6621b"


def button(frame, name, command):
    item = ttk.Button(frame, text=name, command=command, style="SystemMini.TButton", width=-4)
    item.pack(side="left", padx=2)
    return item


def picker(frame, width, cmd):
    item = ttk.Combobox(frame, state="readonly", width=width, font=theme.font(13))
    item.pack(side="left", padx=3, ipady=3)
    item.bind("<<ComboboxSelected>>", lambda _: cmd())
    item.bind("<MouseWheel>", lambda _: "break")
    return item


def figure(frame):
    fig = Figure(figsize=(5, 3), dpi=100, facecolor="white")
    canvas = FigureCanvasTkAgg(fig, master=frame)

    def margins(event):
        if len(fig.axes) == 2:
            fig.subplots_adjust(
                left=min(0.16, max(0.095, 76 / max(1, event.width))),
                bottom=min(0.26, max(0.12, 47 / max(1, event.height))),
            )

    canvas.mpl_connect("resize_event", margins)
    canvas.get_tk_widget().pack(fill="both", expand=True)
    return fig, canvas


def style(ax, unit):
    ax.grid(True, color="#dbe5ee", lw=0.6, which="both")
    ax.set_axisbelow(True)
    ax.tick_params(colors="#41566d", labelsize=8, length=3)
    for spine in ax.spines.values():
        spine.set_color("#c7d6e4")
    ax.set_ylabel(unit, fontproperties=FONT, color=theme.MUTED)
    ax.margins(x=0.01, y=0.12)
    ax.legend(
        loc="upper left",
        prop=FONT,
        framealpha=0.87,
        ncol=3,
        borderpad=0.25,
        handlelength=1.5,
        columnspacing=1.2,
        frameon=True,
    )


def bode(frame, curves):
    fig, canvas = frame
    # Clearing a shared x axis propagates the default range (0, 1) to its siblings.
    # Switch them back to linear before clearing so zero is valid during the reset.
    if fig.axes and fig.axes[0].get_xscale() == "log":
        fig.axes[0].set_xscale("linear")
    # The empty-state label belongs to the figure, not either axis.
    fig.clear()
    if not curves:
        fig.text(0.5, 0.5, "本次没有可用的环路扫频数据", ha="center", fontproperties=FONT, color=theme.MUTED)
    else:
        axes = fig.subplots(2, 1, sharex=True)
        for i, (key, unit, zero) in enumerate(
            (("magnitude_db", "幅值 / dB", 0), ("phase_deg", "相位 / °", -180))
        ):
            ax = axes[i]
            for j, (name, c) in enumerate(curves):
                color = TEAL if j == len(curves) - 1 else "#8796a8"
                ax.semilogx(c["frequency_hz"], c[key], color=color, lw=1.7, label=name)
                hit = c["gain_crossings"] if i == 0 else c["phase_crossings"]
                ax.scatter(
                    [h["hz"] for h in hit], [zero if i == 0 else h["phase_deg"] for h in hit], s=22, c=color
                )
            ax.axhline(zero, color=ORANGE, ls="--", lw=0.9)
            style(ax, unit)
        axes[-1].set_xlabel("频率 / Hz", fontproperties=FONT)
        fig.subplots_adjust(left=0.105, right=0.97, bottom=0.14, top=0.96, hspace=0.13)
    canvas.draw_idle()


class Scope(ttk.Frame):
    def __init__(self, parent, notify):
        super().__init__(parent, style="SystemCard.TFrame")
        self.notify = notify
        self.signals = {}
        self.reference = {}
        self.bench = {}
        self.run = None
        self.region = None
        self.marker = None
        self.drag = None
        self.fault = None
        top = ttk.Frame(self, padding=(6, 5))
        top.pack(fill="x")
        ttk.Label(top, text="上").pack(side="left")
        self.main = picker(top, 15, self.change)
        ttk.Label(top, text="下").pack(side="left")
        self.lower = picker(top, 14, self.change)
        self.view = picker(top, 9, self.select_view)
        self.view["values"] = ("全时域", "末段", "开关与采样", "故障定位", "频谱")
        self.view.current(0)
        button(top, "复位", self.reset)
        button(top, "叠加 CSV", self.import_bench)
        button(top, "导出", self.save)
        sub = ttk.Frame(self, padding=(7, 4))
        sub.pack(fill="x")
        self.sub = sub
        ttk.Label(sub, text="叠加").pack(side="left")
        self.overlay = picker(sub, 16, self.draw)
        ttk.Label(sub, text="偏移 µs").pack(side="left")
        self.offset = ttk.Entry(sub, width=7)
        self.offset.insert(0, "0")
        self.offset.pack(side="left", padx=3, ipady=2)
        self.offset.bind("<Return>", lambda _: self.draw())
        button(sub, "对齐", self.draw)
        ttk.Label(sub, text="取样相位").pack(side="left", padx=(10, 1))
        self.phase = ttk.Scale(sub, from_=0, to=99, command=self.move_phase)
        self.phase.pack(side="left", fill="x", expand=True, padx=4)
        self.phase_label = ttk.Label(sub, width=6, text="0 %")
        self.phase_label.pack(side="left")
        self.metrics = tk.Label(
            self,
            text="",
            bg="#eaf3fc",
            fg="#183d60",
            anchor="w",
            justify="left",
            padx=12,
            pady=5,
            font=theme.font(13, True),
        )
        self.metrics.pack(fill="x")
        self.metrics.bind("<Configure>", lambda e: self.metrics.config(wraplength=max(180, e.width - 24)))
        self.cursor = tk.Label(
            self, text="", bg="white", fg=theme.MUTED, anchor="w", padx=10, pady=5, font=theme.font(12)
        )
        self.cursor.pack(side="bottom", fill="x")
        self.fig, self.canvas = figure(self)
        self.canvas.mpl_connect("button_press_event", self.press)
        self.canvas.mpl_connect("button_release_event", self.release)
        self.canvas.mpl_connect("scroll_event", self.zoom)
        self.delayed = None

    def move_phase(self, _):
        self.phase_label.config(text=f"{self.phase.get():.0f} %")
        if self.signals and self.view.current() == 2:
            if self.delayed:
                self.after_cancel(self.delayed)
            self.delayed = self.after(55, self.draw)

    def load(self, signals, reference=None, run=None, fault=None, buck=False):
        self.signals = signals
        self.keys = list(signals)
        self.reference = reference or {}
        self.run, self.fault = run, fault
        self.buck = buck
        self.bench = {}
        self.offset.delete(0, "end")
        self.offset.insert(0, "0")
        for picker_, idx in ((self.main, 0), (self.lower, min(1, len(signals) - 1))):
            picker_["values"] = [s.name for s in signals.values()]
            picker_.current(idx)
        self.options()
        self.view.current(3 if fault else 0)
        self.select_view()

    def options(self):
        self.overlay["values"] = ["不叠加", "基线同通道", *[v.name for v in self.bench.values()]]
        self.overlay.current(2 if self.bench else 1 if self.reference else 0)

    def reset(self):
        self.region = None
        self.draw()

    def change(self):
        if self.view.current() in (2, 3):
            self.view.current(0)
        self.reset()

    def select_view(self):
        if not self.signals:
            return
        mode = self.view.current()
        if mode == 3 and not self.fault:
            self.notify("请运行故障对照并选择故障工况。")
            self.view.current(0)
            mode = 0
        if self.run:
            up, down = {2: ("sw_bridge_a", "sw_state"), 3: ("actual", "code"), 4: ("grid_a", "bridge_a")}.get(
                mode, ("bridge_a", "grid_a")
            )
            if mode == 3 and self.run["probe"]["blocked_us"]:
                down = "pwm_drive"
            if up not in self.keys:
                self.notify("平均桥没有局部开关记录，请在 F12 采用开关桥。")
                self.view.current(0)
                up, down = "bridge_a", "grid_a"
        else:
            up = self.keys[0]
            down = next(
                (k for k in ("il_a", "ir_a", "ilk_a", "sw_state") if k in self.keys),
                self.keys[min(1, len(self.keys) - 1)],
            )
            if mode == 2 and "sw_bridge_a" in self.keys:
                up, down = "sw_bridge_a", "sw_state"
            elif mode == 2 and "adc_vout_v" in self.keys:
                down = "adc_vout_v"
            if "sensor_a" in self.keys and "adc_a" in self.keys:
                up, down = "il_a", "pwm_h"
        self.main.current(self.keys.index(up))
        self.lower.current(self.keys.index(down))
        self.reset()

    def press(self, event):
        self.drag = None
        if not self.signals or event.xdata is None or self.view.current() == 4:
            return
        if event.button == 3:
            self.reset()
        elif event.button == 1:
            self.drag = event.xdata * 0.001

    def release(self, event):
        start, self.drag = self.drag, None
        if start is None or event.xdata is None:
            return
        end = event.xdata * 0.001
        if abs(end - start) > 0.01 * (self.bounds[1] - self.bounds[0]):
            self.region = tuple(sorted((start, end)))
            self.draw()
        else:
            values = []
            for picker_ in (self.main, self.lower):
                s = self.signals[self.keys[picker_.current()]]
                if s.t[0] <= end <= s.t[-1]:
                    values.append(f"{s.name}  {float(s.at(end)):.6g} {s.unit}")
            self.cursor.config(text=f"t = {end * 1000:.6f} ms     " + "     ".join(values))
            for line in self.lines:
                line.set_xdata([end * 1000] * 2)
                line.set_visible(True)
            self.canvas.draw_idle()

    def zoom(self, event):
        if not self.signals or event.xdata is None or self.view.current() == 4:
            return
        t = event.xdata * 0.001
        a, b = self.bounds
        factor = 0.70 if event.step > 0 else 1.45
        if (b - a) * factor > 1e-10:
            self.region = (t + (a - t) * factor, t + (b - t) * factor)
            self.draw()

    def import_bench(self):
        if not self.signals:
            return
        path = filedialog.askopenfilename(
            parent=self,
            title="时间列 time_s、time_ms 或 time_us，后接信号列",
            filetypes=[("台架记录", "*.csv"), ("波形", "*.wfs")],
        )
        if path:
            try:
                self.bench = lab.read_wfs(path) if path.lower().endswith(".wfs") else lab.read_csv(path)
                self.options()
                self.draw()
            except (ValueError, OSError) as exc:
                self.notify(str(exc))

    def draw(self):
        self.delayed = None
        if not self.signals:
            return
        try:
            self._draw()
        except (ArithmeticError, ValueError, OSError) as exc:
            self.metrics.configure(text=str(exc))
            self.canvas.draw_idle()

    def _draw(self):
        mode = self.view.current()
        k = self.keys[self.main.current()]
        a = self.signals[k]
        low = self.signals[self.keys[self.lower.current()]]
        start, stop = a.t[0], a.t[-1]
        if self.region:
            start, stop = max(start, self.region[0]), min(stop, self.region[1])
        elif mode in (1, 4):
            start = max(start, stop - (1 / self.run["info"]["line_hz"] if self.run else 0.001))
        elif mode == 2 and not k.startswith("sw_"):
            start = max(start, stop - 50e-6)
        elif mode == 3 and self.fault:
            d = max(0.00035, self.fault[1] - self.fault[0])
            start, stop = max(start, self.fault[0] - 2 * d), min(stop, self.fault[1] + 3 * d)
        m = lab.measure(a, start, stop)
        self.bounds = (start, stop)
        self.fig.clear()
        self.lines = []
        self.cursor.configure(
            text="单击读数　·　拖选区间放大　·　滚轮缩放　·　右键复位　·　统计取上窗可见区间"
        )
        axes = self.fig.subplots(2, 1, sharex=True)
        stats = f"均值 {m['mean']:.5g}    有效值 {m['rms']:.5g}    峰峰值 {m['pp']:.5g} {a.unit}"
        if mode == 4:
            axes[1].remove()
            axes[0].set_position([0.11, 0.17, 0.85, 0.75])
            ax = axes[0]
            f, y = lab.spectrum(a, start, stop)
            ax.plot(f, y, color=TEAL, lw=1.15, label=a.name)
            ax.tick_params(labelbottom=True)
            ax.set_xlabel("频率 / Hz", fontproperties=FONT)
            style(ax, a.unit)
            idx = int(np.argmax(y))
            self.metrics.config(
                text=f"Hann 窗 · 去直流 · 等间距重采样      最强谱线 {f[idx]:.5g} Hz     峰值 {y[idx]:.5g} {a.unit}"
            )
            self.cursor.configure(text="按上窗时间区间计算单边幅度谱，局部开关频谱请用高采样率原始记录。")
            self.canvas.draw_idle()
            return

        def trace(ax, s, color, label=None, shift=0.0, dash="-"):
            if s.t[0] + shift >= stop or s.t[-1] + shift <= start:
                return
            t, v = s.segment(start - shift, stop - shift)
            if len(t) > 16000:
                m = len(t) // 6000
                ids = np.arange(len(t) // m * m).reshape(-1, m)
                block = v[ids]
                row = np.arange(len(ids))
                ix = np.sort(np.r_[ids[row, block.argmin(1)], ids[row, block.argmax(1)], len(t) - 1])
                t, v = t[ix], v[ix]
            ax.plot(
                (t + shift) * 1e3,
                v,
                label=label or s.name,
                color=color,
                lw=1.25,
                ls=dash,
                drawstyle="steps-post" if s.step else "default",
            )

        for ax, s, color in zip(axes, (a, low), (BLUE, TEAL)):
            trace(ax, s, color)
            if self.fault and self.fault[0] < stop and self.fault[1] > start:
                ax.axvspan(
                    max(start, self.fault[0]) * 1e3, min(stop, self.fault[1]) * 1e3, alpha=0.12, color=ORANGE
                )
            self.lines.append(ax.axvline(start * 1e3, color="#526987", ls=":", visible=False))
        if k == "bridge_a" and "reference_a" in self.signals:
            trace(axes[0], self.signals["reference_a"], "#748497", "给定", dash="--")
        if k == "actual" and "adc" in self.signals:
            trace(axes[0], self.signals["adc"], TEAL, "ADC 回读", dash="--")
        if k == "il_a" and "adc_a" in self.signals and "sensor_a" in self.signals:
            trace(axes[0], self.signals["sensor_a"], TEAL, "工程前端")
            trace(axes[0], self.signals["adc_a"], ORANGE, "F7 回读", dash="--")
        idx = self.overlay.current()
        compare = (
            self.reference.get(k) if idx == 1 else list(self.bench.values())[idx - 2] if idx >= 2 else None
        )
        if compare is not None:
            delta = float(self.offset.get() or "0")
            err = lab.compare(a, compare, delta, start, stop)
            stats += f"    差值 RMS {err['rms']:.5g}   偏差 {err['bias']:+.4g}"
            trace(axes[0], compare, ORANGE, "基线" if idx == 1 else compare.name, delta * 1e-6, "--")
            if idx == 1 and self.keys[self.lower.current()] in self.reference:
                trace(
                    axes[1],
                    self.reference[self.keys[self.lower.current()]],
                    ORANGE,
                    "基线",
                    delta * 1e-6,
                    "--",
                )
        if k == "sw_bridge_a" and self.run:
            i = self.run["info"]
            analog = self.signals["sw_sensed_a"]
            trace(axes[0], analog, TEAL, "模拟前端", dash="--")
            t = analog.t[0] + (np.arange(4) + self.phase.get() / 100) / i["pwm_hz"]
            v = analog.at(t)
            lsb = i["ref_v"] / (1 << i["bits"])
            codes = np.clip(np.rint((i["zero_v"] + v * i["gain_v_a"]) / lsb), 0, (1 << i["bits"]) - 1)
            read = (codes * lsb - i["zero_v"]) / i["gain_v_a"]
            axes[0].scatter(t * 1e3, read, s=25, color=ORANGE, label="离线锁存", zorder=4)
            stats = (
                f"相对开关窗起点 +{1e4 * self.phase.get() / i['pwm_hz']:.3f} µs    "
                + "  /  ".join(f"{x:.3f}" for x in read)
                + " A"
            )
            self.cursor.configure(
                text="相位滑块仅重采样前端并量化，未重跑闭环。真实调度请改左侧整帧后移，再运行。"
            )
        if self.buck and k == "vout_v" and mode == 2:
            # Version 0.3.2 closed-loop Buck uses SOCA at ZERO, 100 kHz, 12 bit, 24 V span.
            origin = np.floor(a.t[-1] * 1e5 + 1e-6) - 5
            t = (origin + np.arange(5) + self.phase.get() / 100) / 1e5
            codes = np.clip(np.floor(a.at(t) * 4096 / 24), 0, 4095)
            axes[0].scatter(t * 1e3, codes * 24 / 4096, s=26, color=ORANGE, label="离线锁存", zorder=4)
            stats = (
                f"100 kHz　+{self.phase.get() / 10:.2f} µs　末五拍 "
                + " / ".join(str(int(c)) for c in codes)
                + " 码"
            )
            self.cursor.configure(
                text="上窗橙点按原版 Buck 的 24 V 满量程、12 位向下取整重采样。下窗为原始记录。"
            )
        phase_enabled = mode == 2 and ((k == "sw_bridge_a" and self.run) or (self.buck and k == "vout_v"))
        self.phase.state(["!disabled" if phase_enabled else "disabled"])
        for ax, s in zip(axes, (a, low)):
            if ax.get_legend_handles_labels()[0]:
                style(ax, s.unit)
            else:
                ax.text(
                    0.5,
                    0.5,
                    "该通道在当前时间窗内没有记录",
                    transform=ax.transAxes,
                    ha="center",
                    fontproperties=FONT,
                )
        axes[-1].set_xlim(start * 1e3, stop * 1e3)
        axes[-1].set_xlabel("时间 / ms", fontproperties=FONT)
        self.fig.subplots_adjust(
            left=min(0.16, max(0.097, 76 / max(1, self.fig.bbox.width))),
            right=0.968,
            bottom=min(0.26, max(0.12, 47 / max(1, self.fig.bbox.height))),
            top=0.96,
            hspace=0.15,
        )
        self.metrics.config(text=stats)
        self.canvas.draw_idle()

    def save(self):
        if not self.signals:
            return
        path = filedialog.asksaveasfilename(
            parent=self,
            defaultextension=".png",
            filetypes=[("当前图", "*.png"), ("上窗原始数据", "*.csv"), ("全部通道", "*.wfs")],
        )
        if not path:
            return
        try:
            s = self.signals[self.keys[self.main.current()]]
            ext = Path(path).suffix.lower()
            if ext == ".csv":
                t, y = s.segment(*self.bounds)
                text = lab.csv_text(("time_s", "signal_" + s.unit), zip(t, y))
                Path(path).write_text(text, encoding="utf-8-sig")
            elif ext == ".wfs":
                lab.write_wfs(path, self.signals, "PCS")
            else:
                self.fig.savefig(path, dpi=170)
            self.notify(f"已导出 {path}")
        except (OSError, ValueError) as exc:
            self.notify(str(exc))
