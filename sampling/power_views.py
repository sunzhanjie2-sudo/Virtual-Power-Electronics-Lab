"""Desktop plots and tables for a solved power-stage switching study."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import ttk

from .editor import _ScrollPage, BLUE, CARD, FONT, INK, MUTED, PANEL
from .power_options import split_link_offset_v
from .wave_playback import WavePlayback
from .time_cursors import COLORS, nearest_index


_STUDY_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="power-study")
_WINDOWS = {"line": "一个工频周期", "switching": "几个开关周期"}
_STAGES = {"system": "系统", "pv": "PV Boost", "battery": "电池 BDC",
           "grid": "逆变级", "bus": "直流母线", "rails": "母线分压与中点", "balance": "母线平衡桥"}
_SCOPES = {"bus": "母线与各级电流", "rails": "分裂母线", "neutral": "T 型中点",
           "pv": "PV Boost", "battery": "电池 BDC", "grid": "并网支路", "bridge": "逆变桥臂",
           "control": "并网电流跟踪", "balance": "母线平衡桥"}
_PALETTE = (BLUE, "#20796e", "#a55d2a", "#8054a0", "#a74257", "#405778", "#6b781a")
_PRESETS = {
    "bus": ("bus_v", "pv_a", "bdc_a", "inverter_a", "cap_a"),
    "rails": ("upper_bus_v", "lower_bus_v", "upper_cap_a", "lower_cap_a"),
    "neutral": ("neutral_v", "neutral_a", "midpoint_residual_a"),
    "pv": ("pv1_inductor_a", "pv1_switch_v", "pv2_inductor_a", "pv2_switch_v"),
    "battery": ("bdc1_inductor_a", "bdc1_switch_v", "bdc1_tank_current_a", "bdc1_bus_bridge_v"),
    "grid": ("grid_v", "grid_a"),
    "control": ("grid_ref_a", "grid_a", "grid_error_a"),
    "bridge": ("bridge_v", "bridge_a"),
    "balance": ("balance_inductor_a", "balance_switch_v"),
}


def _format(value, suffix=""):
    if value is None:
        return "—"
    return f"{value:.5g}{suffix}" if isinstance(value, (int, float)) else str(value)


def _scope_key(key, trace):
    if key.startswith(("neutral_", "midpoint_")):
        return "neutral"
    if key.startswith(("upper_", "lower_")):
        return "rails"
    if key.startswith(("bridge_v", "bridge_a", "bridge_state")):
        return "bridge"
    group = trace.get("group", "bus")
    return {"bdc": "battery", "inverter": "grid", "ac": "grid"}.get(group, group)


class PowerStudyViews:
    """Load the study once per committed input and share it between two notebook tabs."""

    def __init__(self, editor):
        self.editor = editor
        self.wave_page = editor._circuit_page
        self._wave_area = editor._wave_holder
        self.loss_page = _ScrollPage(editor.tabs, padding=(12, 9))
        self.study = None
        self.error = ""
        self._signature = None
        self._future = None
        self._poll_id = None
        self._figure = None
        self._canvas = None
        self._toolbar = None
        self._cursor_lines = []
        self._ab_lines = []
        self._ab = [None, None]
        self._mode = tk.StringVar(editor, "播放")
        self._dragging = False
        self._edges = {}
        self._background = None
        self._times = []
        self._coordinates = []
        self._series = {}
        self._frames = {}
        self._selected = None
        self._signal_vars = {}
        self._signal_menus = []
        self._wanted_scope = None
        self._before_step = None
        self._shown_window = None
        self._windows = dict(_WINDOWS)
        if editor.kind in ("pv", "battery"):
            self._windows["line"] = "运行概览"
        self._build_wave_controls()
        from .power_probes import PowerProbes
        self.probes=PowerProbes(self)

    def _build_wave_controls(self):
        bar = ttk.Frame(self._wave_area, style="SamplingCard.TFrame")
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(bar, text="支路", style="SamplingCard.TLabel").grid(row=0, column=0, padx=(0, 4))
        self.scope_picker = ttk.Combobox(bar, state="readonly", width=14, font=(FONT, -12),
                                        style="Sampling.TCombobox")
        self.scope_picker.grid(row=0, column=1, sticky="ew")
        self.scope_picker.bind("<<ComboboxSelected>>", self._select_scope_event)
        ttk.Label(bar, text="时窗", style="SamplingCard.TLabel").grid(row=0, column=2, padx=(8, 4))
        self.window_picker = ttk.Combobox(bar, values=list(self._windows.values()), state="readonly",
                                         width=14, font=(FONT, -12), style="Sampling.TCombobox")
        self.window_picker.grid(row=0, column=3, sticky="e")
        self.window_picker.current(1)
        self.window_picker.bind("<<ComboboxSelected>>", self._select_window_event)
        self._signal_picker = ttk.Menubutton(bar, text="选择信号", style="Sampling.TButton")
        self._signal_picker.grid(row=0, column=4, padx=(7, 0))
        self._watch_menu = tk.Menu(self._signal_picker, tearoff=False)
        self._signal_picker.configure(menu=self._watch_menu)
        cursor_button = ttk.Menubutton(bar, text="游标", style="Sampling.TButton")
        cursor_button.grid(row=0,column=5,padx=(4,0))
        self.cursor_menu = tk.Menu(cursor_button, tearoff=False)
        cursor_button.configure(menu=self.cursor_menu)
        for mode in ("播放", "A", "B"):
            label = "播放定位" if mode == "播放" else f"移动游标 {mode}"
            self.cursor_menu.add_radiobutton(label=label, value=mode, variable=self._mode, command=self._cursor_mode)
        self.cursor_menu.add_separator()
        for which, side in enumerate(("高压桥", "电池桥")):
            self.cursor_menu.add_command(label=f"{'AB'[which]} 到下一{side}换流沿", command=lambda j=which:self.next_edge(j))
        self._wave_area.columnconfigure(0, weight=1)
        self._wave_area.rowconfigure(1, weight=1)
        self._plot_holder = ttk.Frame(self._wave_area, style="SamplingCard.TFrame")
        self._plot_holder.grid(row=1, column=0, sticky="nsew")
        self.playback = WavePlayback(self._wave_area, self._show_frame)
        self.playback.grid(row=2, column=0, sticky="ew")
        self._notice = ttk.Label(self._wave_area, foreground=MUTED, style="SamplingCard.TLabel", anchor="w",
                                 justify="left")
        self._notice.grid(row=3, column=0, sticky="ew", pady=(2, 0))
        self._notice.bind("<Configure>", lambda event: self._notice.configure(wraplength=max(85, event.width - 4)))
        self.ab_readout = ttk.Label(self._wave_area, style="SamplingCard.TLabel", foreground="#174461", justify="left")
        self.ab_readout.bind("<Configure>", lambda e:self.ab_readout.configure(wraplength=max(120,e.width-8)))

    def select_window(self, name):
        self.window_picker.set(self._windows[name])
        self._select_window_event()

    def show_grid_tracking(self, closed_loop):
        window = "control_step" if closed_loop and self._window_key() == "control_step" else "line"
        self._before_step = None
        self._wanted_scope = "control" if closed_loop else "grid"
        self.select_window(window)

    def _window_key(self):
        return next((key for key, label in self._windows.items() if label == self.window_picker.get()), "line")

    def _select_window_event(self, _event=None):
        if self.study is None:
            return
        if self._window_key() == "control_step" and self._shown_window != "control_step":
            self._before_step = (self.scope_picker.get(), self._selected.copy() if self._selected is not None else None)
            self._wanted_scope = "control"
        elif self._window_key() != "control_step" and self._before_step is not None:
            scope, self._selected = self._before_step
            self.scope_picker.set(scope)
            self._before_step = None
        self._refresh_scopes()
        self._draw_wave()

    def select_scope(self, scope):
        if self.study and self._window_key() == "control_step" and _SCOPES[scope] not in self.scope_picker.cget("values"):
            self._before_step = None
            self._wanted_scope = scope
            self.select_window("line")
            return
        if self.study and _SCOPES[scope] in self.scope_picker.cget("values"):
            self._wanted_scope = None
            self.scope_picker.set(_SCOPES[scope])
            self._select_scope_event()
        else:
            self._wanted_scope = scope

    def _select_scope_event(self, _event=None):
        self._selected = None
        self.probes.focus=False
        self.probes.cancel()
        self._draw_wave()

    def ensure(self, values, operating_point):
        signature = tuple(sorted(values.items()))
        if self._signature == signature:
            return
        self.close()
        self.probes.reset()
        self._signature = signature
        self.study, self.error = None, ""
        self._times, self._coordinates = [], []
        self._shown_window = None
        self._before_step = None
        self._cursor_lines, self._background = [], None
        self._ab_lines, self._ab, self._edges = [], [None, None], {}
        self.ab_readout.grid_remove()
        self.playback.set_window([])
        for widget in (self.scope_picker, self.window_picker, self._signal_picker):
            widget.state(["disabled"])
        self.editor.circuit.show_playback(None)
        if self._figure is not None:
            self._figure.clear()
            self._canvas.draw_idle()
        self._notice.configure(text="正在计算母线和各级的同轴开关波形……")
        self._loss_message("正在计算频率、器件损耗和母线电容损耗……")
        from .power_study import calculate_switching_study

        self._future = _STUDY_WORKER.submit(calculate_switching_study, self.editor.kind, dict(values), operating_point)
        self._poll_id = self.editor.after(35, self._poll)

    def close(self):
        self.playback.pause()
        if self._poll_id is not None:
            self.editor.after_cancel(self._poll_id)
            self._poll_id = None
        if self._future is not None:
            self._future.cancel()
            self._future = None

    def _poll(self):
        self._poll_id = None
        if not self._future.done():
            self._poll_id = self.editor.after(35, self._poll)
            return
        future, self._future = self._future, None
        try:
            self.study = future.result()
        except (ArithmeticError, ValueError) as error:
            self.error = str(error) or "当前工况超出了波形模型的数值范围。"
            if self._figure is not None:
                self._figure.clear()
                self._canvas.draw_idle()
            self._notice.configure(text=self.error)
            self._loss_message(self.error)
            return
        windows = self.study.get("waveforms", {}).get("windows", {})
        if "control_step" in windows:
            self._windows["control_step"] = "电流给定阶跃"
        else:
            self._windows.pop("control_step", None)
        self.window_picker.configure(values=list(self._windows.values()))
        for widget in (self.scope_picker, self.window_picker, self._signal_picker):
            widget.state(["!disabled"])
        if self.window_picker.get() not in self._windows.values():
            self.window_picker.set(self._windows["line"])
        self._refresh_scopes()
        if self.editor.tabs.select() == str(self.wave_page):
            self._draw_wave()
        self._draw_losses()
        self.editor.apply_switching_study(self.study)

    def _refresh_scopes(self):
        waves = self.study.get("waveforms", {})
        data = waves.get("windows", {}).get(self._window_key(), {})
        available = {_scope_key(key, trace)
                     for key, trace in {**data.get("series", {}), **data.get("animation", {})}.items()}
        labels = [label for key, label in _SCOPES.items() if key in available]
        previous = _SCOPES.get(self._wanted_scope, self.scope_picker.get())
        if self._wanted_scope in available or previous not in labels:
            self._selected = None
        self._wanted_scope = None
        self.scope_picker.configure(values=labels)
        if labels:
            self.scope_picker.set(previous if previous in labels else labels[0])

    def _create_figure(self):
        from matplotlib import font_manager
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
        from matplotlib.figure import Figure

        names = {font.name for font in font_manager.fontManager.ttflist}
        self._font = next((name for name in (FONT, "Microsoft YaHei", "SimHei") if name in names), "DejaVu Sans")
        self._figure = Figure(figsize=(6.5, 4.0), dpi=100, facecolor=CARD)
        self._canvas = FigureCanvasTkAgg(self._figure, master=self._plot_holder)
        chart_widget = self._canvas.get_tk_widget()
        # The workbench already sets Windows DPI awareness. Keep the embedded
        # chart's backing pixels tied to its allotted Tk viewport on every map.
        chart_widget.unbind("<Map>")
        self._toolbar = NavigationToolbar2Tk(self._canvas, self._plot_holder, pack_toolbar=False)
        bar = self._signal_picker.master
        tools = ttk.Menubutton(bar, text="图表", style="Sampling.TButton")
        tools.grid(row=0, column=6, sticky="e", padx=(4, 0))
        bar.columnconfigure(6, weight=1)
        plot_menu = tk.Menu(tools, tearoff=False)
        tools.configure(menu=plot_menu)
        actions = (("复位图表", self._toolbar.home), ("平移图表", self._toolbar.pan),
                   ("框选缩放", self._toolbar.zoom), ("保存图片", self._toolbar.save_figure))
        for title, action in actions:
            plot_menu.add_command(label=title, command=action)
        chart_widget.pack(fill="both", expand=True)
        self._canvas.mpl_connect("button_press_event", self._seek_chart)
        self._canvas.mpl_connect("motion_notify_event", self._drag_cursor)
        self._canvas.mpl_connect("button_release_event", lambda _e: setattr(self, "_dragging", False))
        self._canvas.mpl_connect("draw_event", self._cache_chart)
        self._canvas.mpl_connect("resize_event", self._space_chart)

    def _space_chart(self, _event=None):
        width = max(90, self._figure.get_figwidth() * self._figure.dpi)
        height = max(65, self._figure.get_figheight() * self._figure.dpi)
        self._background = None
        self._figure.subplots_adjust(left=min(.28, 53 / width), right=1 - 15 / width,
                                     bottom=min(.43, 31 / height), top=1 - 8 / height, hspace=.25)

    def activate(self):
        if self.study is not None and self._shown_window is None:
            self._draw_wave()

    def _menu_signals(self):
        self._watch_menu.delete(0, "end")
        for menu in self._signal_menus:
            menu.destroy()
        self._signal_menus.clear()
        self._signal_vars.clear()
        for group, description in _SCOPES.items():
            traces = [(key, trace) for key, trace in self._series.items() if _scope_key(key, trace) == group]
            if not traces:
                continue
            menu = tk.Menu(self._watch_menu, tearoff=False)
            self._signal_menus.append(menu)
            for key, trace in traces:
                variable = self._signal_vars[key] = tk.BooleanVar(menu, value=key in self._selected)
                menu.add_checkbutton(label=trace["label"], variable=variable,
                                     command=lambda selected=key: self._toggle_signal(selected))
            self._watch_menu.add_cascade(label=description, menu=menu)
        self._signal_picker.configure(text=f"选择信号（{len(self._selected)}）")

    def _toggle_signal(self, key):
        if self._signal_vars[key].get():
            self._selected.add(key)
        else:
            self._selected.discard(key)
        self._draw_wave(refresh_menu=False)

    def _draw_wave(self, _event=None, *, refresh_menu=True):
        if self.study is None:
            return
        if self._figure is None:
            self._create_figure()
        waves = self.study.get("waveforms", {})
        windows = waves.get("windows", {})
        window = self._window_key()
        scope = next((key for key, label in _SCOPES.items() if label == self.scope_picker.get()), "bus")
        data = windows.get(window, {})
        samples = data.get("time_s", [])
        self._series = {**data.get("series", {}), **data.get("animation", {})}
        self.probes.extend()
        self._frames = {key: trace["values"] for key, trace in self._series.items() if len(trace["values"]) == len(samples)}
        self._edges = {}
        for side, ref in enumerate(("bdc1_bus_bridge_v", "bdc1_battery_bridge_v")):
            values = self._frames.get(ref, ())
            if window == "switching" and values:
                self._edges[side] = [i for i in range(1,len(values)) if values[i] != values[i-1]]
            self.cursor_menu.entryconfigure(4+side,state="normal" if self._edges.get(side) else "disabled")
        if self._selected is None:
            preset = {name for name in _PRESETS.get(scope, ()) if name in self._series}
            choices = [key for key, trace in self._series.items() if _scope_key(key, trace) == scope]
            self._selected = preset or set(choices[:3])
        else:
            self._selected.intersection_update(self._series)
        if refresh_menu:
            self._menu_signals()
        else:
            self._signal_picker.configure(text=f"选择信号（{len(self._selected)}）")
        traces = [(key, trace) for key, trace in self._series.items() if key in self._selected]
        factor, time_unit = (1e6, "µs") if window == "switching" else (1e3, "ms")
        self._axis_factor = factor
        x = [(value - samples[0]) * factor for value in samples] if len(samples) else []
        new_window = window != self._shown_window or samples is not self._times
        self._shown_window = window
        self._times, self._coordinates = samples, x
        self._cursor_lines = []
        self._background = None
        self._figure.clear()
        self._trace_colors = {}
        if not traces or len(x) < 2:
            axis = self._figure.subplots()
            axis.set_axis_off()
            message = "从「选择信号」勾选要观察的波形。" if windows else "当前拓扑未返回开关波形。"
            axis.text(.5, .5, message, transform=axis.transAxes, ha="center", va="center",
                      fontfamily=self._font, color=MUTED, wrap=True)
            self._notice.configure(text="")
        else:
            quantities = {}
            show_error_detail = any(key == "grid_a" or key.startswith("grid_ref_a") for key, _ in traces)
            for key, trace in traces:
                if key in ("upper_bus_v", "lower_bus_v") and not self.probes.focus:
                    values = self.editor._last_calc_values
                    half = values["bus_v"] / 2
                    offset = split_link_offset_v(values)
                    center = half - offset if key == "upper_bus_v" else half + offset
                    trace = dict(trace, label=f"{trace['label']} · 基准 {center:g} V", unit="ΔV (V)",
                                 values=[value - center for value in trace["values"]])
                if show_error_detail and key.startswith("grid_error_a"):
                    # Keep small tracking errors visible alongside the full-scale sinusoid.
                    trace = dict(trace, unit="ΔI (A)")
                unit = trace.get("unit", "")
                quantities.setdefault(unit, []).append((key, trace))
            axes = self._figure.subplots(len(quantities), 1, sharex=True, squeeze=False)[:, 0]
            for axis, (unit, series) in zip(axes, quantities.items()):
                self._plot_quantity(axis, x, unit, series)
                if window == "control_step" and "step_time_s" in data:
                    step_x = (data["step_time_s"] - samples[0]) * factor
                    axis.axvline(step_x, color="#9c5839", lw=1., linestyle=":")
                self._cursor_lines.append(axis.axvline(0., color="#243d57", alpha=.75, lw=.9,
                                                       linestyle="--", animated=True))
            axes[-1].set_xlabel(f"窗口时间 ({time_unit})", fontfamily=self._font, fontsize=8, labelpad=2, color=INK)
            notes = {
                "bus": "PV、BDC 向母线注入为正，逆变级取流为正。",
                "rails": "两半母线电压分别以各自工作点为基准显示偏差。",
                "neutral": "中点支路流出为正。",
                "pv": "电流由 PV 流向母线为正。",
                "battery": "放电电流为正，充电电流为负。",
                "grid": "PCS 向电网送电为正，整流取电为负。",
            }
            timing = ("工频概览采用抽样。观察 PWM 请切换开关时窗。" if window == "line"
                      else "蓝色表示理想开关状态，绿色箭头表示支路电流方向。")
            if window == "control_step":
                timing = "棕色虚线处，电流给定幅值从 50% 升至 100%。"
                timing += ("本次阶跃触及母线电压限幅，可勾选调制比观察。"
                           if data.get("clipped") else "可用时间游标观察电流反馈追上给定的过程。")
            elif scope == "control":
                timing = self._control_caption(waves)
            self._notice.configure(text=timing + notes.get(scope, ""))
        if new_window:
            self.playback.set_window(samples, unit=time_unit)
        elif samples:
            self._show_frame(self.playback.index)
        self._toolbar.update()
        self._ab_lines = [(axis.axvline(0., color=COLORS[key], lw=1.3, ls="--" if key=="A" else ":", animated=True),j)
                          for axis in self._figure.axes for j,key in enumerate(("A","B"))]
        if new_window:
            self._ab = [None,None]
        self._cursor_mode(redraw=False)
        self._space_chart()
        self._canvas.draw_idle()
        self.probes.finish()

    def _control_caption(self, waves):
        summary = waves.get("control") or {}
        error = summary.get("tracking_rms_a")
        measured = summary.get("power_measured_w")
        if error is None or measured is None:
            return "比较相电流给定、反馈和误差。在「选择信号」可同时观察电压指令和调制。"
        return (f"整周期跟踪误差 {error:.3g} A RMS  ·  PCS 输出有功 {measured:+.4g} W。"
                "勾选桥电压指令与调制量，可观察误差如何改变 PWM。")

    def _seek_chart(self, event):
        if event.button != 1 or not event.inaxes or event.xdata is None or not self._coordinates or self._toolbar.mode:
            return
        if self._mode.get() == "播放":
            self.playback.seek_time(self._times[0] + event.xdata / self._axis_factor)
        else:
            self.playback.pause()
            self._dragging = True
            self._drag_cursor(event)

    def _drag_cursor(self, event):
        if not self._dragging or not event.inaxes or event.xdata is None or self._toolbar.mode or not self._coordinates:
            return
        j = 0 if self._mode.get()=="A" else 1
        self._ab[j] = nearest_index(self._coordinates,event.xdata)
        self._cursor_mode()

    def next_edge(self, j):
        from bisect import bisect_right
        edges = self._edges.get(j, ())
        if edges:
            self._mode.set("AB"[j])
            index = self._ab[j]
            self._ab[j] = edges[bisect_right(edges,index if index is not None else -1) % len(edges)]
            self._cursor_mode()

    def _cursor_mode(self, redraw=True):
        active = self._mode.get() != "播放" and bool(self._coordinates)
        for line in self._cursor_lines:
            line.set_visible(not active)
        if active:
            self.playback.pause()
            self._ab = [n if n is not None and n<len(self._coordinates) else (len(self._coordinates)-1)*(j+1)//3
                        for j,n in enumerate(self._ab)]
        for line,j in self._ab_lines:
            line.set_visible(active)
            if active:
                x = self._coordinates[self._ab[j]]
                line.set_xdata((x,x))
        if active:
            a,b = self._ab
            dt = (self._times[b]-self._times[a])*1e6
            texts = [f"A {self._coordinates[a]:.5g}  ·  B {self._coordinates[b]:.5g} {'µs' if self._axis_factor==1e6 else 'ms'}  ·  Δt {dt:+.5g} µs"]
            refs = [k for k in ("bdc1_tank_current_a","bdc1_bus_bridge_v","bdc1_battery_bridge_v") if k in self._frames] if self.scope_picker.get()==_SCOPES["battery"] and not self.probes.focus else []
            for key in (refs or [k for k in self._series if k in self._selected and k in self._frames])[:3]:
                trace, vals = self._series[key], self._frames[key]
                texts.append(f"{trace['label']} {vals[a]:.4g} → {vals[b]:.4g} {trace['unit']}")
            self.ab_readout.configure(text="    ".join(texts))
            self.ab_readout.grid(row=4,column=0,sticky="ew")
            chosen = a if self._mode.get()=="A" else b
            if self.playback.index != chosen:
                self.playback.seek(chosen)
            self.probes.update_values(chosen)
            self.editor.circuit.show_playback({key: vals[chosen] for key,vals in self._frames.items()})
        else:
            self.ab_readout.grid_remove()
            if redraw and self._times:
                self._show_frame(self.playback.index)
        if redraw and self._canvas:
            self._paint_cursors()

    def _paint_cursors(self):
        if self._background is not None:
            self._canvas.restore_region(self._background)
            for line in self._cursor_lines + [l for l,_ in self._ab_lines]:
                if line.get_visible():
                    line.axes.draw_artist(line)
            self._canvas.blit()

    def _cache_chart(self, _event):
        if self._canvas.is_saving():
            return
        self._background = self._canvas.copy_from_bbox(self._figure.bbox) if self._cursor_lines else None
        for cursor in self._cursor_lines + [line for line,_ in self._ab_lines]:
            if cursor.get_visible():
                cursor.axes.draw_artist(cursor)

    def _show_frame(self, index):
        if not 0 <= index < len(self._times):
            return
        if self._mode.get() != "播放" and (self.playback.playing or index != self.probes.position()):
            self._mode.set("播放")
            for line, _ in self._ab_lines:
                line.set_visible(False)
            self.ab_readout.grid_remove()
        frame = {key: samples[index] for key, samples in self._frames.items()}
        if self._mode.get()=="播放":
            self.editor.circuit.show_playback(frame)
            self.probes.update_values(index)
        observed = []
        for key, trace in self._series.items():
            if key in self._selected and key in frame:
                value = frame[key]
                reading = trace.get("levels", {}).get(value, f"{_format(value)} {trace['unit']}")
                observed.append(f"{trace['label']} {reading}")
        self.playback.set_readout("  ·  ".join(observed[:3]))
        position = self._coordinates[index]
        for cursor in self._cursor_lines:
            cursor.set_visible(self._mode.get()=="播放")
            cursor.set_xdata((position, position))
        self._paint_cursors()

    def _plot_quantity(self, axis, x, unit, series):
        from matplotlib.ticker import FuncFormatter, MaxNLocator

        axis.set_facecolor(PANEL)
        axis.set_axisbelow(True)
        axis.grid(color="#dbe4ee", linewidth=.7)
        axis.spines[["top", "right"]].set_visible(False)
        axis.tick_params(colors=MUTED, labelsize=7, pad=2, length=2)
        axis.yaxis.set_major_locator(MaxNLocator(2, integer=(unit == "状态")))
        axis.yaxis.set_major_formatter(FuncFormatter(lambda value, _position: f"{value:.5g}"))
        axis.set_ylabel(unit or "状态", rotation=0, labelpad=5, fontfamily=self._font, fontsize=8, color=INK)
        for index, (key, trace) in enumerate(series):
            values = trace.get("values", [])
            if len(values) != len(x):
                continue
            color = _PALETTE[(index+{"A":1,"状态":3}.get(unit,0)) % len(_PALETTE)]
            self._trace_colors[key]=color
            is_state = (unit in ("state", "状态", "逻辑", "level") or key.endswith(("_gate", "_state", "_switch_v"))
                        or key.startswith("bridge_v"))
            axis.plot(x, values, label=trace.get("label", key), color=color, linewidth=1.0,
                      drawstyle="steps-post" if is_state else "default")
        if axis.get_lines():
            axis.legend(loc="upper right", ncol=min(3, len(axis.get_lines())), framealpha=.87,
                        prop={"family": self._font, "size": 6.5}, columnspacing=.65,
                        handlelength=1.4, borderpad=.2, labelspacing=.23)

    def _loss_message(self, message):
        self.loss_page.clear()
        self.editor._paragraph(self.loss_page, message)
        self.loss_page.connect_widgets()

    def _draw_losses(self):
        page = self.loss_page
        details = self.study.get("losses", {})
        page.clear()
        editor = self.editor
        frequency_rows = details.get("frequency_rows", [])
        if frequency_rows:
            editor._section(page, "载波、重复频率与周期")
            rows = []
            for item in frequency_rows:
                repeated = item.get("effective_khz")
                rows.append((f"{_STAGES.get(item['stage'], item['stage'])} · {item['ref']}",
                             _format(item.get("carrier_khz"), " kHz"), _format(repeated, " kHz"),
                             f"{_format(item.get('nominal_period_us'), ' µs')}\n{item.get('note', '')}"))
            editor._table(page, ("支路或器件", "载波", "有效", "周期与条件"), rows, (3, 2, 2, 5))
        loss_categories = (("conduction_w", "导通"), ("switching_w", "开关"), ("copper_w", "铜耗"),
                           ("core_w", "磁芯"), ("esr_w", "ESR"))
        summaries = details.get("totals", {})
        if summaries:
            editor._section(page, "分项损耗合计")
            rows = [(label, _format(summaries.get(key), " W")) for key, label in loss_categories]
            rows.append(("模型合计", _format(summaries.get("total_w"), " W")))
            editor._table(page, ("项目", "估算损耗"), rows, (3, 3))
        for stage in ("pv", "battery", "grid", "balance", "bus"):
            stage_items = [item for item in details.get("rows", []) if item.get("stage") == stage]
            if not stage_items:
                continue
            editor._section(page, _STAGES[stage] + "器件损耗")
            rows = []
            for item in stage_items:
                terms = [f"{label} {_format(item[key], ' W')}" for key, label in loss_categories
                         if item.get(key) is not None and item[key] != 0]
                device_w = item.get("device_w")
                temperature = item.get("temperature_c")
                measured = []
                if device_w is not None:
                    measured.append(f"最热单管 {_format(device_w, ' W')}")
                if temperature is not None:
                    measured.append(f"估算结温 {_format(temperature, ' °C')}")
                if item.get("note"):
                    measured.append(item["note"])
                rows.append((item["ref"], _format(item.get("total_w"), " W"), "\n".join(terms) or "—",
                             "\n".join(measured)))
            editor._table(page, ("器件", "合计", "分项", "结温与模型条件"), rows, (2, 2, 3, 5))
        budgets = details.get("budget_rows", [])
        if budgets:
            editor._section(page, "工作点损耗预算与器件模型核对")
            rows = [(item["ref"], _format(item.get("allocated_w"), " W"), _format(item.get("estimate_w"), " W"),
                     f"{_format(item.get('difference_w'), ' W')}\n{item.get('note', '')}") for item in budgets]
            editor._table(page, ("支路", "工作点预算", "器件估算", "差值与说明"), rows, (3, 2, 2, 5))
        coupling = self.study.get("coupling", [])
        if coupling:
            editor._section(page, "母线耦合校核")
            editor._table(page, ("指标", "结果", "工况与参考方向"), editor._metric_rows(coupling), (3, 2, 5))
        for note in details.get("notes", []):
            editor._paragraph(page, note)
        if not frequency_rows and not summaries and not coupling:
            editor._paragraph(page, "当前拓扑未返回频率和损耗明细。")
        page.connect_widgets()
