"""Timing diagrams for the current-chain workbench and its engineering report."""
from __future__ import annotations

import numpy as np
from matplotlib import font_manager
from matplotlib.ticker import MaxNLocator

from .theme import BLUE, INK, MUTED

CURRENT = "#203e62"
ANALOG = "#087f72"
ADC = "#1672cb"
HARDWARE = "#ad5f1c"
FAULT = "#be4548"
PASS = "#147665"
GRID = "#e4ecf4"
PAPER = "#f9fbfe"
_FONTS = {font.name for font in font_manager.fontManager.ttflist}
CHART_FONT = next(name for name in ("Microsoft YaHei UI", "Microsoft YaHei", "SimHei", "DejaVu Sans") if name in _FONTS)

COMPARISON = (
    ("feedback_pole_hz", "反馈 RC 极点", "Hz", 0),
    ("adc_ripple_mvpp", "ADC 端载波纹波", "mV p-p", 2),
    ("phase_loop_deg", "环路评估频点的模拟相位", "°", 2),
    ("input_error_rms_a", "采样码折算误差", "A RMS", 3),
    ("noise_rms_a", "带内随机噪声预算", "A RMS", 4),
    ("hardware_latest_us", "硬件关断最晚", "µs", 1),
    ("software_latest_us", "软件关断最晚", "µs", 1),
)
EVENTS = (
    ("input_threshold_s", "IINV 越过软件名义阈值"),
    ("comparator_s", "比较器越限"),
    ("hardware_trip_s", "硬件 Trip"),
    ("sw_confirm_s", "ADC 连续越限确认"),
    ("software_command_s", "软件发出封锁"),
    ("hardware_gate_s", "仅硬件时栅极撤销"),
    ("software_gate_s", "仅软件时栅极撤销"),
    ("gate_off_s", "所选路径栅极撤销"),
)


def time_text(seconds):
    return "窗内未触发" if seconds is None else f"{seconds * 1e6:.1f} µs"


def _axis_style(axis):
    axis.set_facecolor(PAPER)
    axis.spines[["top", "right"]].set_visible(False)
    for side in ("bottom", "left"):
        axis.spines[side].set_color("#cbd9e8")
    axis.tick_params(axis="both", colors=MUTED, labelsize=8, length=3)
    axis.grid(color=GRID, linewidth=.7)
    axis.xaxis.set_major_locator(MaxNLocator(nbins=8))
    axis.set_axisbelow(True)


def _legend(axis):
    legend = axis.legend(loc="lower left", bbox_to_anchor=(0., 1.015), borderaxespad=0,
                         ncols=len(axis.get_legend_handles_labels()[0]), frameon=False,
                         handlelength=1.9, columnspacing=1.1, handletextpad=.45,
                         prop={"family": CHART_FONT, "size": 8.3})
    for label in legend.get_texts():
        label.set_color(INK)


def _markers(axes, lo, hi, gate=None):
    for axis in axes:
        if lo <= 0 <= hi:
            axis.axvline(0., color="#8295aa", ls=":", lw=1.1, zorder=2)
        if gate is not None and lo <= gate <= hi:
            axis.axvspan(gate, hi, color="#f9edef", alpha=.6, lw=0, zorder=0)
            axis.axvline(gate, color=FAULT, ls="--", lw=1.2, zorder=2)


def draw(figure, solution, mode, *, report=False):
    """Plot current and logic states with the same axes and origin."""
    figure.clear()
    baseline = solution["baseline"]
    mode_wave = "normal" if mode == "normal" else "fault"
    waves = baseline[mode_wave]
    x = waves["time_s"] * 1e6
    lo, hi = float(x[0]), float(x[-1])
    timing = baseline["timing"]
    if mode == "compare":
        axes = (figure.subplots(),)
        figure.subplots_adjust(left=.09, right=.985, bottom=.27, top=.83)
        upper = axes[0]
        upper.plot(x, waves["phase_current_a"], color="#9aa8b7", lw=1.05, ls=":", label="IINV 输入（当前）")
        upper.plot(x, waves["analog_a"], color=BLUE, lw=1.55, label=f"{solution['cap_nf']:g} nF")
        if candidate := solution["candidate"]:
            alternate = candidate["fault"]
            upper.plot(alternate["time_s"] * 1e6, alternate["analog_a"], color=ANALOG, lw=1.5,
                       label=f"{solution['settings']['candidate_cap_nf']:g} nF")
            hi = max(hi, float(alternate["time_s"][-1]) * 1e6)
        _markers(axes, lo, hi)
    else:
        upper, logic = figure.subplots(2, 1, sharex=True, gridspec_kw={"height_ratios": (1.65, 1)})
        axes = (upper, logic)
        figure.subplots_adjust(left=.09, right=.98, bottom=.14 if report else .20, top=.86, hspace=.14)
        if mode == "fault":
            upper.plot(x, waves["phase_current_a"], color=CURRENT, lw=1.5, label="IINV 实算／注入")
            upper.plot(x, waves["analog_a"], color=ANALOG, lw=1.6, label="ADC 引脚折算")
            if solution["settings"]["pickoff"] == "independent":
                upper.plot(x, waves["hardware_a"], color=HARDWARE, ls="--", lw=1.0, label="独立快采")
            polarity = timing["polarity"]
            software = timing["software_nominal_a"][int(polarity > 0)]
            hardware = solution["settings"]["hardware_limit_a"] * polarity
            upper.axhline(software, color=ADC, lw=.85, ls=":", alpha=.8)
            upper.axhline(hardware, color=HARDWARE, lw=.85, ls=":", alpha=.65)
        else:
            upper.plot(x, waves["reference_a"], color="#a3b1c1", lw=1.15, ls=":", label="L1 电流给定")
            upper.plot(x, waves["phase_current_a"], color=CURRENT, lw=1.45, label="L1 实算电流")
            upper.plot(x, waves["analog_a"], color=ANALOG, lw=1.45, label="ADC 引脚折算")
        samples = baseline["adc"]
        ready = samples["ready_s"] * 1e6
        inside = (ready >= lo) & (ready <= hi)
        upper.scatter(ready[inside], samples["current_a"][inside], s=17, edgecolors="white",
                      linewidth=.45, color=ADC, zorder=4, label="ADC 码可用")
        gate = timing["gate_off_s"]
        _markers(axes, lo, hi, gate * 1e6 if gate is not None else None)

        soc, close = samples["soc_s"] * 1e6, samples["capture_s"] * 1e6
        for trigger, hold in zip(soc[(close >= lo) & (soc <= hi)], close[(close >= lo) & (soc <= hi)]):
            logic.fill_between((trigger, hold), 3, 3.58, color=ADC, lw=0)
        logic.scatter(ready[inside], np.full(int(inside.sum()), 3.29), s=13, color=ADC, zorder=3, marker="o")
        if mode == "fault":
            for y, key, color in ((2., "hardware_trip_s", HARDWARE), (1., "software_command_s", ANALOG)):
                event = timing[key]
                if event is not None and event * 1e6 <= hi:
                    logic.fill_between((max(lo, event * 1e6), hi), y, y + .58, color=color, lw=0)
            logic.fill_between(x, 0, .58, where=waves["gate_enabled"], step="post", color="#385979", lw=0)
            labels = ("栅极许可", "软件命令", "硬件 Trip", "ADC")
        else:
            state = waves["bridge_state"]
            for y, code, color in ((2., 1, CURRENT), (1., 0, ANALOG), (0., -1, HARDWARE)):
                logic.fill_between(x, y, y + .58, where=state == code, step="post", color=color, lw=0)
            labels = ("负电平", "旁路续流", "正电平", "ADC")
        logic.set_yticks(np.arange(4) + .29, labels, fontfamily=CHART_FONT)
        logic.set_ylim(-.1, 3.7)
        logic.tick_params(axis="y", length=0)
    for axis in axes:
        _axis_style(axis)
        axis.set_xlim(lo, hi)
    upper.yaxis.set_major_locator(MaxNLocator(nbins=5))
    upper.set_ylabel("电流 (A)", fontfamily=CHART_FONT, color=INK, fontsize=9)
    _legend(upper)
    axes[-1].set_xlabel("相对注入时刻 (µs)" if mode != "normal" else "当前观察窗口 (µs)",
                        fontfamily=CHART_FONT, color=INK, fontsize=8.8, labelpad=2)
    if mode == "normal":
        from matplotlib.ticker import FuncFormatter
        axes[-1].xaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value - lo:.4g}"))
    return axes
