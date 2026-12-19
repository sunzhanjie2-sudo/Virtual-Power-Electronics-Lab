"""Native desktop editor for one sampling and protection channel."""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import ttk
import webbrowser

from .devices import OP_AMPS, with_device
from .comparison import ComparisonPane, part_name
from .diagrams import CircuitCanvas
from .display import screen_font
from .engineering import quantity
from .model import KINDS, METHODS, calculate, default_values
from .theme import BG, BLUE, CARD, FONT, INK


PANEL = "#f8fafc"
MUTED = "#475569"
BLUE_DARK = "#134b9b"
BORDER = "#d5dfeb"

CHECK_STYLE = {
    "pass": ("满足", "#1a7f37", "#edf7ee"),
    "warn": ("复核", "#a04408", "#fff3e5"),
    "fail": ("超限", "#b03a2e", "#fbeeea"),
    "info": ("说明", "#275b8c", "#edf4fb"),
}


def _configure_styles(widget):
    style = ttk.Style(widget)
    style.configure("Sampling.TFrame", background=BG)
    style.configure("SamplingCard.TFrame", background=CARD)
    style.configure("SamplingCard.TLabel", background=CARD, foreground=INK,
                    font=screen_font(widget, compact=True))
    style.configure("SamplingTitle.TLabel", background=BG, foreground=INK,
                    font=(FONT, -20, "bold"))
    style.configure("SamplingHint.TLabel", background=BG, foreground=MUTED,
                    font=(FONT, -12))
    style.configure("SamplingProblem.TLabel", background=CARD, foreground="#b03a2e",
                    font=(FONT, -12))
    style.configure("Sampling.TButton", background=CARD, foreground=INK,
                    bordercolor=BORDER, padding=(10, 5), font=(FONT, -13))
    style.map("Sampling.TButton", background=[("active", "#eff6ff")],
              bordercolor=[("focus", BLUE)])
    style.configure("SamplingGroup.TButton", background="#e6eef8", foreground=BLUE_DARK,
                    bordercolor="#e6eef8", padding=(7, 5), anchor="w", font=screen_font(widget, 13, True))
    style.map("SamplingGroup.TButton", background=[("active", "#d9e8f9")],
              bordercolor=[("focus", BLUE)])
    style.configure("SamplingPrimary.TButton", background=BLUE, foreground=CARD,
                    bordercolor=BLUE, padding=(12, 7), font=(FONT, -13, "bold"))
    style.map("SamplingPrimary.TButton",
              background=[("pressed", BLUE_DARK), ("active", BLUE_DARK)],
              bordercolor=[("focus", "#82b7fc")])
    style.configure("Sampling.TEntry", fieldbackground=CARD, bordercolor=BORDER,
                    padding=(5, 4), foreground=INK)
    style.map("Sampling.TEntry",
              bordercolor=[("invalid", "#b03a2e"), ("focus", BLUE)],
              fieldbackground=[("invalid", "#fff5f3")])
    style.configure("Sampling.TCombobox", padding=(5, 4), fieldbackground=CARD,
                    foreground=INK, bordercolor=BORDER)
    style.map("Sampling.TCombobox", fieldbackground=[("readonly", CARD)])
    style.configure("Parameter.Sampling.TEntry", padding=(8, 6))
    style.configure("Parameter.Sampling.TCombobox", padding=(8, 6))
    style.configure("Sampling.TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
    style.configure("Sampling.TNotebook.Tab", background="#dde4ec", foreground=INK,
                    padding=(10, 7), font=(FONT, -13))
    style.map("Sampling.TNotebook.Tab", background=[("selected", CARD), ("active", "#e7eff8")],
              foreground=[("selected", BLUE)])


def _number(value):
    if value is None:
        return "待定"
    if not isinstance(value, (float, int)):
        return str(value)
    if not math.isfinite(value):
        return "未定义"
    if value == 0:
        return "0"
    return f"{value:.7g}"


def _input_text(value):
    return repr(value) if isinstance(value, float) else str(value)


class _ScrollPage(ttk.Frame):
    """A vertically scrolling control or report page without global wheel bindings."""

    def __init__(self, parent, *, width=320, padding=(12, 8)):
        super().__init__(parent, style="SamplingCard.TFrame")
        self.canvas = tk.Canvas(self, width=width, background=CARD, height=150,
                                highlightthickness=0, borderwidth=0)
        bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.content = ttk.Frame(self.canvas, padding=padding, style="SamplingCard.TFrame")
        self.handle = self.canvas.create_window(0, 0, window=self.content, anchor="nw")
        self._wraps = []
        self.canvas.bind("<Configure>", self._resize)
        self.content.bind("<Configure>", self._extent)
        self._bind_wheel(self.canvas)

    def _resize(self, event):
        self.canvas.itemconfigure(self.handle, width=max(10, event.width))
        for widget, fraction, margin in self._wraps:
            if widget.winfo_exists():
                widget.configure(wraplength=max(22, round((event.width - margin) * fraction)))
        self._extent()

    def _extent(self, _event=None):
        bounds = self.canvas.bbox(self.handle)
        if bounds:
            self.canvas.configure(scrollregion=bounds)

    def _wheel(self, event):
        steps = ((1 if event.delta < 0 else -1) * max(1, abs(event.delta) // 120)
                 if event.delta else (-1 if event.num == 4 else 1))
        self.canvas.yview_scroll(steps * 3, "units")
        return "break"

    def _bind_wheel(self, widget):
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(sequence, self._wheel)
        for child in widget.winfo_children():
            self._bind_wheel(child)

    def connect_widgets(self):
        self._bind_wheel(self.content)

    def wrap(self, widget, fraction=1, margin=32):
        self._wraps.append((widget, fraction, margin))
        widget.configure(wraplength=max(22, round((self.canvas.winfo_width() - margin) * fraction)))

    def clear(self, *, keep=None):
        for item in self.content.winfo_children():
            if item is not keep:
                item.destroy()
        self._wraps.clear()


class ChannelEditor(ttk.Frame):
    """Edit, calculate and inspect one sensor channel on its circuit and result pages."""

    parameter_title = "采样参数"
    page_titles = ("采样电路", "计算结果", "容差与保护", "响应曲线", "计算方法说明")
    summary_title = "输入与 ADC 读数"
    chart_titles = ("输入—输出传递", "模拟滤波幅频响应")
    empty_response = "未设置可计算的模拟滤波"
    show_adc_limits = True
    collapsible_parameters = True
    parameter_width = 400

    def __init__(self, parent, kind, method, values, *, title=None, measurement="", allowed_methods=None,
                 method_defaults=None, on_back, on_change):
        super().__init__(parent, style="Sampling.TFrame", padding=(12, 9, 12, 10))
        _configure_styles(self)
        self.kind = kind
        self._allowed_methods = allowed_methods
        self._channel_defaults = method_defaults
        self._catalog = self._method_catalog()
        self.method = method if method in self._catalog else next(iter(self._catalog))
        self.on_back = on_back
        self.on_change = on_change
        self.result = None
        self._committed = None
        self._applied_channel = None
        self._last_values = {}
        self._vars = {}
        self._fields = {}
        self._closed_parameter_groups = set()
        self._last_calc_values = None
        self._pending = None
        self._chart_canvas = None
        self._chart = None
        self._chart_dirty = True
        self._manual = None
        self._build_header(title or KINDS.get(kind) or self._catalog[self.method]["title"])
        if measurement:
            ttk.Label(self, text=measurement, style="SamplingHint.TLabel").pack(anchor="w", pady=(0, 7))
        self._build_panes()
        self._set_form({**self._defaults(self.method), **(values or {})})
        self.commit()

    def _method_catalog(self):
        methods = METHODS[self.kind]
        return methods if self._allowed_methods is None else {key: methods[key] for key in self._allowed_methods}

    def _defaults(self, method):
        if self._channel_defaults is not None:
            return self._channel_defaults(method)
        return default_values(self.kind, method)

    def _compute(self, values):
        return calculate(self.kind, self.method, values)

    def _make_circuit(self, parent):
        return CircuitCanvas(parent, on_component=self._focus_component)

    def _update_circuit(self, values, result):
        self.circuit.show(self.kind, self.method, values, result)
        metrics = {m["label"]: m["value"] for m in result["metrics"]}
        messages = []
        if "feedback_cap_nf" in values:
            self.filter_button.pack(side="right", padx=(6, 10))
            pole = metrics.get("反馈 RC 极点")
            messages.append(f"反馈 RC 极点  {pole:.5g} Hz" if pole else "反馈电容未接入")
        else:
            self.filter_button.pack_forget()
        cutoff = metrics.get("采样链 -3 dB 截止频率")
        if cutoff is not None:
            messages.append(f"整链 −3 dB  {cutoff:.5g} Hz")
        self.circuit_readout.configure(text="     ·     ".join(messages))

    def _build_header(self, title):
        head = ttk.Frame(self, style="Sampling.TFrame")
        head.pack(fill="x", pady=(0, 9))
        ttk.Label(head, text=title, style="SamplingTitle.TLabel").pack(side="left")
        self._result_status = tk.StringVar(self)
        ttk.Label(head, textvariable=self._result_status, style="SamplingHint.TLabel").pack(
            side="right", padx=(10, 0))
        return head

    def _build_panes(self):
        fonts = getattr(self._root(), "pcs_fonts", None)
        if fonts:
            self.parameter_width += max(0, min((fonts.size - 16) * 18,
                                               self._root().winfo_width() - 1100))
        self._split = split = ttk.Panedwindow(self, orient="horizontal", style="Sampling.TPanedwindow")
        split.pack(fill="both", expand=True)
        self._parameter_panel = left = ttk.Frame(split, width=self.parameter_width, padding=10,
                                                 style="SamplingCard.TFrame")
        self._right = right = ttk.Frame(split, style="Sampling.TFrame", width=680)
        split.add(left, weight=0)
        split.add(right, weight=1)

        caption = ttk.Frame(left, style="SamplingCard.TFrame")
        caption.pack(fill="x", pady=(0, 7))
        tk.Label(caption, text=self.parameter_title, bg=CARD, fg=INK, font=(FONT, -16, "bold"),
                 anchor="w").pack(side="left")
        tk.Label(caption, text="可输入 4.7kΩ、2kHz", bg=CARD, fg=MUTED, font=(FONT, -12)).pack(side="right")
        self._methods = list(self._catalog)
        if len(self._methods) > 1:
            ttk.Label(left, text="采样方法", style="SamplingCard.TLabel").pack(anchor="w", pady=(1, 3))
            methods = [self._catalog[name]["title"] for name in self._methods]
            self._method_picker = ttk.Combobox(left, values=methods, state="readonly",
                                              style="Parameter.Sampling.TCombobox", font=screen_font(self, 14, compact=True))
            self._method_picker.current(self._methods.index(self.method))
            self._method_picker.pack(fill="x", pady=(0, 8))
            self._method_picker.bind("<<ComboboxSelected>>", self._choose_method)
            self._bind_back(self._method_picker)
        self._desc = tk.Label(left, font=(FONT, -12), bg=CARD, fg=MUTED,
                              anchor="w", justify="left")
        self._desc.pack(fill="x", pady=(0, 8))
        self._desc.bind("<Configure>", lambda e: self._desc.configure(wraplength=max(100, e.width-2)))
        search_row = ttk.Frame(left, style="SamplingCard.TFrame")
        search_row.pack(fill="x", pady=(0, 8))
        ttk.Label(search_row, text="查找参数", style="SamplingCard.TLabel").pack(side="left", padx=(0, 7))
        self._query = tk.StringVar(self)
        self._search = ttk.Entry(search_row, textvariable=self._query, style="Parameter.Sampling.TEntry",
                                 font=screen_font(self, 14, compact=True), width=14)
        self._search.pack(side="left", fill="x", expand=True)
        self._search.bind("<Escape>", lambda _e: self._query.set(""))
        self._bind_back(self._search)
        self._query.trace_add("write", lambda *_: self._display_form())
        ttk.Separator(left).pack(fill="x")

        footer = ttk.Frame(left, padding=(0, 7, 0, 0), style="SamplingCard.TFrame")
        footer.pack(side="bottom", fill="x")
        self._error_var = tk.StringVar(self)
        error = ttk.Label(footer, style="SamplingProblem.TLabel", textvariable=self._error_var)
        error.pack(fill="x", pady=(0, 4))
        error.bind("<Configure>", lambda e: error.configure(wraplength=max(100, e.width-2)))
        ttk.Button(footer, text="采用方案" if self.kind in METHODS else "计算并应用", command=self.commit,
                   style="SamplingPrimary.TButton").pack(side="left", fill="x", expand=True)
        if self.kind in METHODS:
            ttk.Button(footer, text="撤销试改", command=self.discard_candidate,
                       style="Sampling.TButton").pack(side="left", padx=(5, 0))
        reset_label = "恢复本方法默认值" if len(self._methods) > 1 else "恢复默认值"
        ttk.Button(footer, text=reset_label, command=self._reset,
                   style="Sampling.TButton").pack(side="right", padx=(7, 0))
        self._form = _ScrollPage(left, width=self.parameter_width - 35, padding=(0, 4, 9, 6))
        self._form.pack(fill="both", expand=True)
        self._parameter_controls = ttk.Frame(self._form.content, style="SamplingCard.TFrame")
        self._build_parameter_controls(self._parameter_controls)

        self.tabs = ttk.Notebook(right, style="Sampling.TNotebook")
        self.tabs.pack(fill="both", expand=True)
        self.tabs.enable_traversal()
        self._circuit_page = ttk.Frame(self.tabs, style="SamplingCard.TFrame")
        self._summary = _ScrollPage(self.tabs, padding=(16, 11))
        self._review = _ScrollPage(self.tabs, padding=(16, 11))
        self._response = ttk.Frame(self.tabs, padding=8, style="SamplingCard.TFrame")
        self._method_page = ttk.Frame(self.tabs, padding=8, style="SamplingCard.TFrame")
        for frame, label in zip((self._circuit_page, self._summary, self._review, self._response,
                                 self._method_page), self.page_titles):
            self.tabs.add(frame, text=label)
        self._build_circuit()
        if self.kind in METHODS:
            self.comparison_page = ComparisonPane(self.tabs)
            self.tabs.add(self.comparison_page, text="方案对比")
        self._build_explanation()
        self.tabs.bind("<<NotebookTabChanged>>", self._activate_tab)
        self._bind_back(self.tabs)

    def _build_parameter_controls(self, parent):
        pass

    def _build_circuit(self, parent=None):
        parent = self._circuit_page if parent is None else parent
        bar = ttk.Frame(parent, padding=(10, 8), style="SamplingCard.TFrame")
        bar.pack(fill="x")
        self._circuit_title = ttk.Label(bar, style="SamplingCard.TLabel", font=(FONT, -14, "bold"))
        self._circuit_title.pack(side="left")
        self.circuit = self._make_circuit(parent)
        if self.kind in METHODS:
            base = ttk.Frame(parent, style="SamplingCard.TFrame")
            base.pack(side="bottom", fill="x", pady=(0, 5))
            self.filter_button = ttk.Button(base, text="试配反馈电容…", command=self.design_filter,
                                            style="SystemMini.TButton")
            self.circuit_readout = ttk.Label(base, style="SamplingCard.TLabel", foreground=BLUE_DARK,
                                             padding=(12, 5), anchor="w")
            self.circuit_readout.pack(side="left", fill="x", expand=True)
            self.circuit_readout.bind("<Configure>", lambda e: self.circuit_readout.configure(wraplength=max(100, e.width-25)))
        for label, action in (("适应画布", self.circuit.fit), ("＋", lambda: self.circuit.zoom_by(1.2)),
                              ("－", lambda: self.circuit.zoom_by(1 / 1.2))):
            ttk.Button(bar, text=label, command=action, style="Sampling.TButton").pack(
                side="right", padx=(4, 0))
        self.circuit.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def design_filter(self):
        from .filter_design import FilterDesign
        if self.preview() and "feedback_cap_nf" in self._vars:
            return FilterDesign(self)

    def _build_explanation(self):
        if self.kind in METHODS:
            bar = ttk.Frame(self._method_page, padding=(4, 2, 4, 8), style="SamplingCard.TFrame")
            bar.pack(fill="x")
            ttk.Label(bar, text="本通道的公式与假设", style="SamplingCard.TLabel").pack(side="left")
            self.manual_button = ttk.Button(bar, text="阅读采样方法手册 →", command=self.open_manual,
                                            style="Sampling.TButton")
            self.manual_button.pack(side="right")
        self._explanation = tk.Text(self._method_page, wrap="word", background=CARD,
                                    foreground=INK, insertbackground=BLUE, relief="flat",
                                    padx=12, pady=10, font=screen_font(self, 14), state="disabled")
        bar = ttk.Scrollbar(self._method_page, orient="vertical", command=self._explanation.yview)
        self._explanation.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self._explanation.pack(side="left", expand=True, fill="both")
        self._explanation.tag_configure("heading", font=screen_font(self, 17, True), foreground=BLUE_DARK,
                                       spacing1=13, spacing3=5)
        self._explanation.tag_configure("description", foreground=MUTED, spacing3=8)
        self._explanation.tag_configure("body", spacing1=1, spacing2=3, spacing3=2)

    def open_manual(self):
        from .manual import ManualPane

        if self._manual is None:
            # Use the right pane as the HTML parent. A native Tkhtml child
            # under ttk.Notebook can crash on 64-bit Windows when changing tabs.
            self._manual = ManualPane(self._right, on_return=self.close_manual,
                                      on_current=self._manual_for_method)
        self.tabs.pack_forget()
        self._manual.pack(fill="both", expand=True)
        self._manual_for_method()
        return self._manual

    def _manual_for_method(self):
        from .manual import METHOD_ANCHORS

        self._manual.goto(METHOD_ANCHORS[self.kind, self.method])

    def close_manual(self):
        self._manual.pack_forget()
        self.tabs.pack(fill="both", expand=True)
        self.tabs.select(self._method_page)

    def _set_form(self, initial):
        self._cancel_pending()
        self._spec = self._catalog[self.method]
        self._desc.configure(text=self._spec["description"])
        self._vars = {}
        for field in self._spec["fields"]:
            key = field["key"]
            variable = tk.StringVar(self, value=_input_text(initial.get(key, field["default"])))
            variable.trace_add("write", self._schedule)
            self._vars[key] = variable
        self._query.set("")

    def _parameter_fields(self):
        return self._spec["fields"]

    def focus_parameter(self, key):
        if key in self._vars:
            self._query.set(key)
            entry = self._fields[key]
            entry.focus_set()
            entry.selection_range(0, "end")

    def _focus_component(self, key):
        if key not in self._vars:
            return
        field = next(f for f in self._parameter_fields() if f["key"] == key)
        self._closed_parameter_groups.discard(field.get("group", "电路参数"))
        self._query.set("")
        entry = self._fields[key]
        self._form.update_idletasks()
        self._form.canvas.yview_moveto(max(0, entry.master.winfo_y() - 28) /
                                       max(1, self._form.content.winfo_reqheight()))
        entry.focus_set()
        entry.selection_range(0, "end")
        self.circuit.select_component(key)

    def _toggle_parameter_group(self, group):
        if group in self._closed_parameter_groups:
            self._closed_parameter_groups.remove(group)
        else:
            self._closed_parameter_groups.add(group)
        self._display_form(keep_scroll=True)

    def _display_form(self, *, keep_scroll=False):
        scroll_position = max(0, self._form.canvas.canvasy(0)) if keep_scroll else 0
        self._form.clear(keep=self._parameter_controls)
        self._fields = {}
        query = self._query.get().strip().casefold()
        if query or not self._parameter_controls.winfo_children():
            self._parameter_controls.pack_forget()
        else:
            self._parameter_controls.pack(fill="x")
        last_group = None
        found = False
        unit_width = 56
        show_devices = not query and all(
            key in self._vars for key in OP_AMPS[next(iter(OP_AMPS))]["values"]
        )
        for field in self._parameter_fields():
            key = field["key"]
            label = field["label"]
            group = field.get("group", "电路参数")
            note = field.get("note", "")
            search_text = f"{key} {label} {group} {field.get('unit', '')} {note}".casefold()
            if query and query not in search_text:
                continue
            found = True
            closed = not query and group in self._closed_parameter_groups
            if group != last_group:
                if self.collapsible_parameters and not query:
                    indicator = "▸" if closed else "▾"
                    ttk.Button(self._form.content, text=f"{indicator}  {group}",
                               style="SamplingGroup.TButton",
                               command=lambda name=group: self._toggle_parameter_group(name)).pack(
                        fill="x", pady=(8, 3))
                else:
                    self._section(self._form, group)
                if show_devices and group == "运放与接收":
                    self._device_picker()
                last_group = group
            if closed:
                continue
            line = ttk.Frame(self._form.content, padding=(3, 3), style="SamplingCard.TFrame")
            line.pack(fill="x")
            line.columnconfigure(0, weight=1)
            line.columnconfigure(2, minsize=unit_width)
            label_widget = tk.Label(line, text=label, anchor="w", justify="left", bg=CARD,
                                    fg=INK, width=1, font=screen_font(self))
            label_widget.grid(row=0, column=0, sticky="ew", padx=(0, 7))
            field_widget = ttk.Entry(line, textvariable=self._vars[key], width=12,
                                     style="Parameter.Sampling.TEntry", font=screen_font(self, 15), justify="right")
            field_widget.grid(row=0, column=1, sticky="e")
            label_widget.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(24, e.width - 6)))
            field_widget.bind("<Return>", self._enter_calculate)
            field_widget.bind("<FocusOut>", lambda _e, f=field: self._normalize_unit(f))
            self._bind_back(field_widget)
            self._fields[key] = field_widget
            if self.kind in METHODS:
                field_widget.bind("<FocusIn>", lambda _event, name=key: self.circuit.select_component(name))
            tk.Label(line, text=field.get("unit", ""), anchor="w", padx=4, bg=CARD,
                     fg=MUTED, font=screen_font(self, 11, compact=True)).grid(row=0, column=2, sticky="w")
            if note:
                tip = tk.Label(line, text=note, anchor="w", justify="left", bg=CARD,
                               fg=MUTED, font=screen_font(self, 11))
                tip.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(2, 0))
                self._form.wrap(tip, margin=24)
        if not found:
            ttk.Label(self._form.content, text="未找到匹配的参数", style="SamplingCard.TLabel").pack(
                anchor="w", pady=7)
        self._form.connect_widgets()
        if scroll_position:
            self._form.update_idletasks()
            self._form.canvas.yview_moveto(scroll_position / max(1, self._form.content.winfo_reqheight()))
        else:
            self._form.canvas.yview_moveto(0)

    def _device_picker(self):
        row = ttk.Frame(self._form.content, padding=(3, 4, 3, 0), style="SamplingCard.TFrame")
        row.pack(fill="x")
        picked = ttk.Combobox(row, values=list(OP_AMPS), state="readonly", width=9,
                             style="Sampling.TCombobox", font=(FONT, -13))
        current = self._selected_part()
        picked.set(current if current in OP_AMPS else next(iter(OP_AMPS)))
        picked.pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="预览对比", command=lambda: self.preview_device(picked.get()),
                   style="Sampling.TButton").pack(side="left", padx=(5, 0))
        ttk.Button(row, text="资料", command=lambda: webbrowser.open(OP_AMPS[picked.get()]["source"]),
                   style="Sampling.TButton").pack(side="left", padx=(5, 0))
        self._paragraph(self._form, "运放预设只替换失调、噪声、带宽、偏置电流和压摆率参数。")

    def _selected_part(self):
        try:
            return part_name(self._read())
        except ValueError:
            return ""

    def preview_device(self, name):
        try:
            values = self._read()
            candidate = with_device(values, name)
        except ValueError as exc:
            self._error_var.set(str(exc))
            return False
        for key in OP_AMPS[name]["values"]:
            if key in candidate:
                self._vars[key].set(_input_text(candidate[key]))
        self.tabs.select(self.comparison_page)
        return self.preview()

    def discard_candidate(self):
        if self._applied_channel:
            self.method, values, _ = self._applied_channel
            if len(self._methods) > 1:
                self._method_picker.current(self._methods.index(self.method))
            self._set_form(values)
            self.preview()

    def _enter_calculate(self, _event):
        for field in self._spec["fields"]:
            self._normalize_unit(field)
        self.preview() if self.kind in METHODS else self.commit()
        return "break"

    def _choose_method(self, _event):
        selected = self._methods[self._method_picker.current()]
        if selected == self.method:
            return
        self._last_values[self.method] = {k: v.get() for k, v in self._vars.items()}
        self.method = selected
        self._set_form(self._last_values.get(selected, self._defaults(selected)))
        self.preview() if self.kind in METHODS else self.commit()
        if self._manual is not None and self._manual.winfo_ismapped():
            self._manual_for_method()

    def _reset(self):
        self._set_form(self._defaults(self.method))
        self.preview() if self.kind in METHODS else self.commit()

    def _cancel_pending(self):
        if self._pending is not None:
            self.after_cancel(self._pending)
            self._pending = None

    def _schedule(self, *_):
        self._cancel_pending()
        self._pending = self.after(265, self.preview if self.kind in METHODS else self.commit)

    def destroy(self):
        self._cancel_pending()
        super().destroy()

    def _bind_back(self, widget):
        if self.on_back is not None:
            widget.bind("<Alt-Left>", self._leave)

    def _leave(self, _event=None):
        if self.on_back is not None and self.ready():
            self.on_back()
        return "break"

    def _normalize_unit(self, field):
        var = self._vars.get(field["key"])
        if var is None or not self.winfo_exists():
            return
        raw = var.get().strip()
        try:
            float(raw)
            return
        except ValueError:
            pass
        try:
            number = quantity(raw, field["unit"])
        except ValueError:
            return
        var.set(_input_text(number))

    def _read(self):
        values = {}
        for field in self._spec["fields"]:
            key = field["key"]
            entry = self._fields.get(key)
            if entry is not None:
                entry.state(["!invalid"])
            try:
                number = quantity(self._vars[key].get(), field["unit"])
                low, high = field.get("min", field.get("minimum")), field.get("max", field.get("maximum"))
                if low is not None and high is not None and not low <= number <= high:
                    raise ValueError(f"应在 {low:g} 到 {high:g} {field['unit']} 内。")
            except ValueError as exc:
                if entry is not None:
                    entry.state(["invalid"])
                raise ValueError(f"{field['label']}{exc}") from exc
            values[key] = number
        return values

    def ready(self):
        if self.kind not in METHODS:
            return self.commit()
        if not self.preview():
            return False
        if self._applied_channel is None or self._applied_channel[:2] != self._committed:
            self._error_var.set("有候选参数。请采用方案或撤销试改，再继续。")
            return False
        return True

    def commit(self):
        if not self.preview():
            return False
        if self.kind in METHODS:
            changed = self._applied_channel is None or self._applied_channel[:2] != self._committed
            self._applied_channel = (self.method, dict(self._last_calc_values), self.result)
            if changed:
                self.on_change(self.method, dict(self._last_calc_values))
            self._set_status()
            self._show_draft()
        return True

    def _show_draft(self):
        if self.kind not in METHODS:
            return
        old_method, values, old = self._applied_channel or (self.method, self._last_calc_values, self.result)
        changed = (old_method, values) != self._committed
        name = part_name(values) or self._catalog[old_method]["title"]
        other = part_name(self._last_calc_values) or self._spec["title"]
        differences = []
        if changed:
            if self.method != old_method:
                differences.append(self._catalog[old_method]["title"]+" → "+self._spec["title"])
            for field in self._spec["fields"]:
                key = field["key"]
                if key in values and values[key] != self._last_calc_values[key]:
                    differences.append(f"{field['label']} {values[key]:g} → {self._last_calc_values[key]:g} {field['unit']}")
        self.comparison_page.show(old, self.result, f"当前 {name}    →    候选 {other}" if changed else f"当前方案  ·  {name}",
                                  "　·　".join(differences) if differences else "同一测点、同一组工程参数")
        if changed:
            self._result_status.set("候选试算 · 尚未采用")

    def preview(self):
        """Recalculate without modifying the active sampling channel."""
        self._cancel_pending()
        try:
            values = self._read()
            signature = (self.method, values)
            if signature == self._committed:
                self._error_var.set("")
                self._set_status()
                if self.kind in METHODS and self._applied_channel and self._applied_channel[:2] != signature:
                    self._result_status.set("候选试算 · 尚未采用")
                if self.kind in METHODS and getattr(self, "_invalid_preview", False):
                    self._show_draft()
                    self._invalid_preview = False
                return True
            result = self._compute(values)
        except (ArithmeticError, ValueError) as exc:
            self._error_var.set(str(exc) or "这些参数超出了数值计算范围。")
            self._result_status.set("参数无效，仍显示上一组有效值" if self.result else "参数无效，请检查输入")
            if self.kind in METHODS:
                self._invalid_preview = True
                self.comparison_page.show(None, None, "候选参数无效")
            return False
        self._error_var.set("")
        self._committed = signature
        self._last_calc_values = dict(values)
        self.result = result
        self._set_status()
        self._circuit_title.configure(text=self._spec["title"])
        self._update_circuit(values, result)
        self._refresh_summary()
        self._refresh_review()
        self._refresh_explanation()
        self._chart_dirty = True
        self._activate_tab()
        if self.kind in METHODS:
            self._invalid_preview = False
            self._show_draft()
        else:
            self.on_change(self.method, dict(values))
        return True

    def _set_status(self):
        if not self.result:
            return
        checks = self.result.get("checks", [])
        failed = sum(check.get("state") == "fail" for check in checks)
        warnings = sum(check.get("state") == "warn" for check in checks)
        if failed:
            self._result_status.set(f"{failed} 项超限 · {warnings} 项待复核")
        elif warnings:
            self._result_status.set(f"{warnings} 项待复核")
        else:
            self._result_status.set("已更新计算结果")

    def _section(self, page, title):
        return tk.Label(page.content, text=title, anchor="w", padx=7, pady=5,
                        background="#e6eef8", foreground=BLUE_DARK,
                        font=screen_font(self, 13, True)).pack(fill="x", pady=(8, 3))

    @staticmethod
    def _quantity(metric):
        value = _number(metric.get("value"))
        unit = metric.get("unit")
        return f"{value} {unit}" if unit else value

    def _table(self, page, headings, rows, proportions):
        frame = ttk.Frame(page.content, style="SamplingCard.TFrame")
        frame.pack(fill="x", pady=(1, 6))
        for j, weight in enumerate(proportions):
            frame.columnconfigure(j, weight=weight, uniform="sampling-data",
                                  minsize=38)
        numbers = sum(proportions)
        for i, row in enumerate([headings, *rows]):
            for j, value in enumerate(row):
                background = "#edf2f8" if i == 0 else (CARD if i % 2 else "#f8fafc")
                label = tk.Label(frame, text=str(value), anchor="w", padx=7, pady=5,
                                 bg=background, fg=INK if j < 2 else MUTED,
                                 justify="left", font=screen_font(self, 13, i == 0))
                label.grid(row=i, column=j, sticky="nsew", padx=(0, 1), pady=(0, 1))
                page.wrap(label, fraction=proportions[j] / numbers, margin=52)

    def _paragraph(self, page, text):
        label = tk.Label(page.content, text=text, anchor="w", justify="left",
                         bg=CARD, fg=MUTED, font=screen_font(self), padx=3, pady=4)
        label.pack(fill="x")
        page.wrap(label, margin=42)

    @staticmethod
    def _metric_group(item):
        if item.get("group"):
            return item["group"]
        label = item.get("label", "")
        if any(term in label for term in ("噪声", "信噪", "带宽", "热噪")):
            return "noise"
        if any(term in label for term in ("容差", "偏差", "误差", "漂移", "低角", "高角")):
            return "tolerance"
        if any(term in label for term in ("阈值", "延迟", "保护", "迟滞", "动作")):
            return "protection"
        return "signal"

    def _metric_rows(self, metrics):
        return [(m["label"], self._quantity(m), m.get("note", "")) for m in metrics]

    def _refresh_summary(self):
        page = self._summary
        page.clear()
        metrics = [item for item in self.result["metrics"]
                   if self._metric_group(item) not in {"noise", "tolerance", "protection"}]
        self._section(page, self.summary_title)
        if metrics:
            self._table(page, ("计算项", "结果", "范围与工况"), self._metric_rows(metrics), (2, 2, 4))
        else:
            self._paragraph(page, "本模型的定量结果位于“容差与保护”。")
        parts = self.result["components"]
        if parts:
            self._section(page, "器件规格")
            rows = [(p["ref"], p["value"], p.get("note", "")) for p in parts]
            self._table(page, ("位号", "取值", "说明"), rows, (2, 2, 4))
        page.connect_widgets()

    def _refresh_review(self):
        page = self._review
        page.clear()
        metrics = self.result["metrics"]
        checks = self.result.get("checks", [])
        if checks:
            self._section(page, "工程检查")
            for i, check in enumerate(checks):
                status, color, light = CHECK_STYLE.get(check.get("state"), CHECK_STYLE["info"])
                row = ttk.Frame(page.content, style="SamplingCard.TFrame", padding=(0, 5))
                row.pack(fill="x")
                row.columnconfigure(1, weight=1)
                tk.Label(row, text=status, bg=light, fg=color, width=4,
                         font=(FONT, -12, "bold"), pady=4).grid(row=0, column=0, sticky="nw")
                ttk.Label(row, text=check["label"], style="SamplingCard.TLabel",
                          font=(FONT, -13, "bold")).grid(row=0, column=1, sticky="ew", padx=9)
                description = tk.Label(row, text=check.get("detail", ""), anchor="w",
                                       justify="left", bg=CARD, fg=MUTED, font=(FONT, -12))
                description.grid(row=1, column=1, sticky="ew", padx=9, pady=(3, 0))
                page.wrap(description, margin=105)
                if i < len(checks) - 1:
                    ttk.Separator(page.content).pack(fill="x")
        for group, title in (("tolerance", "容差与输入折算误差"), ("noise", "噪声预算"),
                             ("protection", "保护阈值与响应")):
            rows = [item for item in metrics if self._metric_group(item) == group]
            if rows:
                self._section(page, title)
                self._table(page, ("计算项", "结果", "范围与工况"), self._metric_rows(rows), (2, 2, 4))
        page.connect_widgets()


    def _refresh_explanation(self):
        text = self._explanation
        text.configure(state="normal")
        text.delete("1.0", "end")
        text.insert("end", self._spec["title"] + "\n", "heading")
        text.insert("end", self._spec["description"] + "\n", "description")
        for section in self.result.get("derivation", []):
            text.insert("end", section["title"] + "\n", "heading")
            text.insert("end", section["text"] + "\n", "body")
        text.configure(state="disabled")
        text.yview_moveto(0)

    def _activate_tab(self, _event=None):
        if self.result and self.tabs.select() == str(self._response) and self._chart_dirty:
            self._draw_charts()

    def _draw_charts(self):
        from matplotlib import font_manager
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
        from matplotlib.figure import Figure

        if self._chart is None:
            self._chart = Figure(figsize=(7.3, 4.3), dpi=100, facecolor=CARD, layout="constrained")
            self._chart_canvas = FigureCanvasTkAgg(self._chart, master=self._response)
            chart_widget = self._chart_canvas.get_tk_widget()
            bar = NavigationToolbar2Tk(self._chart_canvas, self._response, pack_toolbar=False)
            bar.pack(side="bottom", fill="x")
            self._chart_footnote = ttk.Label(self._response, style="SamplingCard.TLabel",
                                            foreground=MUTED)
            self._chart_footnote.pack(side="bottom", fill="x", padx=5, pady=3)
            self._chart_footnote.bind("<Configure>", lambda e: self._chart_footnote.configure(
                wraplength=max(100, e.width - 2)))
            chart_widget.pack(fill="both", expand=True)
        figure = self._chart
        figure.clear()
        dc, ac = figure.subplots(1, 2)
        family = next((name for name in (FONT, "Microsoft YaHei", "SimHei")
                       if any(font.name == name for font in font_manager.fontManager.ttflist)), "DejaVu Sans")
        for ax in (dc, ac):
            ax.set_facecolor(PANEL)
            ax.grid(color="#dbe4ee", linewidth=.8)
            ax.set_axisbelow(True)
            ax.spines[["top", "right"]].set_visible(False)
            for side in ("left", "bottom"):
                ax.spines[side].set_color("#aabccf")
            ax.tick_params(colors=MUTED, labelsize=9)
            ax.ticklabel_format(useOffset=False)
        dc_data = self.result.get("transfer", [])
        dc.set_title(self.chart_titles[0], fontfamily=family, fontsize=12, color=INK)
        dc.set_xlabel(self.result.get("x_label", "采样输入"), fontfamily=family, fontsize=10)
        dc.set_ylabel(self.result.get("y_label", "ADC 输入 (V)"), fontfamily=family, fontsize=10)
        if dc_data:
            x, y = zip(*dc_data)
            envelope = self.result.get("envelope", [])
            if envelope:
                points, lower, upper = zip(*envelope)
                dc.fill_between(points, lower, upper, color="#d9e9fc", label="容差包络")
            dc.plot(x, y, color=BLUE, linewidth=2.1, label="标称")
            reference = (self._last_calc_values or {}).get("adc_ref_v")
            if self.show_adc_limits and reference and (min(y) <= 0 or max(y) >= reference):
                dc.axhline(reference, color="#a04408", linestyle="--", linewidth=1)
                dc.axhline(0, color="#a04408", linestyle="--", linewidth=1)
            if envelope:
                dc.legend(loc="best", frameon=False, prop={"family": family, "size": 8})
        else:
            dc.text(.5, .5, "此模型无传递曲线", transform=dc.transAxes, va="center",
                    ha="center", fontfamily=family, color=MUTED)
        ac.set_title(self.chart_titles[1], fontfamily=family, fontsize=12, color=INK)
        ac.set_xlabel("频率 (Hz)", fontfamily=family, fontsize=10)
        ac.set_ylabel("幅值 (dB)", fontfamily=family, fontsize=10)
        ac_data = [(hz, db) for hz, db in self.result.get("frequency", []) if hz > 0]
        if ac_data:
            x, y = zip(*ac_data)
            ac.semilogx(x, y, color="#23816f", linewidth=2.1)
            ac.axhline(-3, color="#8094a5", linestyle="--", linewidth=.8)
        else:
            ac.text(.5, .5, self.empty_response, transform=ac.transAxes, va="center",
                    ha="center", fontfamily=family, color=MUTED)
        self._chart_footnote.configure(text=self.result.get("frequency_notes", "按当前电路参数计算。"))
        self._chart_canvas.draw_idle()
        self._chart_dirty = False
