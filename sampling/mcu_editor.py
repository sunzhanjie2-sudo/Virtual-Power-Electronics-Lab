"""Native main/aux MCU inventory and sampling IO assignment editor."""
from __future__ import annotations

import csv
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, ttk

from .editor import _configure_styles
from .mcu import ROLES, inspect_bindings, normalize_config, normalize_device, pin_supports
from .theme import BOARD, INK, font


_UNASSIGNED = "未分配"
_ROLE_BY_LABEL = {label: role for role, label in ROLES.items()}
_STATUSES = {
    "ok": ("已连接", INK),
    "unassigned": ("未分配", "#8b570d"),
    "missing_pin": ("待补引脚", "#a33f20"),
    "incompatible": ("功能不匹配", "#b13730"),
    "conflict": ("引脚冲突", "#b13730"),
}
_FIELD_LIMIT_BYTES = 1_000_000
_FUNCTION_SEPARATORS = re.compile(r"[|/;；,，、\s]+")


def _table(parent, columns, *, height=10):
    holder = ttk.Frame(parent, style="SamplingCard.TFrame")
    view = ttk.Treeview(holder, columns=[key for key, *_ in columns], show="headings",
                        selectmode="browse", height=height)
    for key, title, width, stretch in columns:
        view.heading(key, text=title)
        view.column(key, width=width, minwidth=width, stretch=stretch)
    vertical = ttk.Scrollbar(holder, orient="vertical", command=view.yview)
    horizontal = ttk.Scrollbar(holder, orient="horizontal", command=view.xview)
    view.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
    view.grid(row=0, column=0, sticky="nsew")
    vertical.grid(row=0, column=1, sticky="ns")
    horizontal.grid(row=1, column=0, sticky="ew")
    holder.rowconfigure(0, weight=1)
    holder.columnconfigure(0, weight=1)
    return holder, view


def _read_text(path):
    source = Path(path)
    if source.stat().st_size > _FIELD_LIMIT_BYTES:
        raise ValueError("配置文件应小于 1 MB。")
    return source.read_text(encoding="utf-8-sig")


def _split_functions(value):
    return [part for part in _FUNCTION_SEPARATORS.split(value.strip()) if part]


def _parse_pin_table(text):
    text = text.lstrip("\ufeff")
    if not text.strip():
        raise ValueError("未读取到引脚表。")
    if len(text.encode("utf-8")) > _FIELD_LIMIT_BYTES:
        raise ValueError("引脚表应小于 1 MB。")
    first_line = text.splitlines()[0]
    parsed = csv.DictReader(StringIO(text), delimiter="\t" if "\t" in first_line else ",")
    headers = {key.strip().casefold(): key for key in parsed.fieldnames or () if key}
    aliases = (
        ("id", ("pin", "id", "引脚", "物理脚")),
        ("label", ("label", "name", "名称")),
        ("functions", ("functions", "function", "capabilities", "功能")),
        ("note", ("note", "备注")),
    )
    keys = {key: next((headers[name] for name in names if name in headers), None)
            for key, names in aliases}
    if not keys["id"] or not keys["functions"]:
        raise ValueError("引脚表需要 pin（物理脚）和 functions（功能）两列，可附 label、note。")

    def field(row, name):
        return (row.get(keys[name]) or "").strip()

    pins = []
    for row in parsed:
        if not any(value for value in row.values()):
            continue
        if None in row:
            raise ValueError(f"引脚表第 {parsed.line_num} 行列数超出表头。多种功能可用 | 分隔。")
        if not field(row, "id"):
            raise ValueError(f"引脚表第 {parsed.line_num} 行缺少物理脚号。")
        pins.append({"id": field(row, "id"), "label": field(row, "label"),
                     "functions": _split_functions(field(row, "functions")), "note": field(row, "note")})
    if not pins:
        raise ValueError("引脚表需要至少一条引脚记录。")
    return pins


class McuEditor(ttk.Frame):
    """Edit reusable package pin lists and the per-project signal destinations."""

    def __init__(self, parent, config, points, *, on_change, role=None, on_scan=None, on_controller=None):
        super().__init__(parent, padding=(12, 9, 12, 10), style="Sampling.TFrame")
        _configure_styles(self)
        self._points = dict(points)
        self.on_change = on_change
        self._config = normalize_config(config)
        self._saved = deepcopy(self._config)
        self.role = role if role in ROLES else "main"
        self.role_var = tk.StringVar(self, ROLES[self.role])
        self.part_var = tk.StringVar(self)
        self.package_var = tk.StringVar(self)
        self.adc_bits_var = tk.StringVar(self)
        self.adc_ref_var = tk.StringVar(self)
        self.io_voltage_var = tk.StringVar(self)
        self.pin_query = tk.StringVar(self)
        self.route_query = tk.StringVar(self)
        self.route_device_var = tk.StringVar(self, _UNASSIGNED)
        self.route_pin_var = tk.StringVar(self)
        self._pin_info = tk.StringVar(self)
        self._route_info = tk.StringVar(self)
        self._summary = tk.StringVar(self)
        self._message = tk.StringVar(self)

        title = ttk.Frame(self, style="Sampling.TFrame")
        title.pack(fill="x", pady=(0, 9))
        ttk.Label(title, text="主辅 MCU IO 配置", style="SamplingTitle.TLabel").pack(side="left")
        ttk.Button(title, text="应用到工程", style="SamplingPrimary.TButton",
                   command=self.commit).pack(side="right")
        if on_scan:
            ttk.Button(title, text="ADC 扫描与时序", style="Sampling.TButton",
                       command=on_scan).pack(side="right", padx=6)
        if on_controller:
            ttk.Button(title, text="控制器软件配置", style="Sampling.TButton",
                       command=on_controller).pack(side="right", padx=3)
        panes = ttk.Panedwindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True)
        device_page = ttk.Frame(panes, padding=(12, 10), style="SamplingCard.TFrame")
        route_page = ttk.Frame(panes, padding=(12, 10), style="SamplingCard.TFrame")
        panes.add(device_page, weight=3)
        panes.add(route_page, weight=5)
        self._build_device_page(device_page)
        self._build_route_page(route_page)
        tk.Label(self, textvariable=self._message, bg=BOARD, fg="#a33f20", font=font(12),
                 anchor="w").pack(fill="x", pady=(6, 0))
        self.pin_query.trace_add("write", lambda *_: self._render_pins())
        self.route_query.trace_add("write", lambda *_: self._render_routes())
        self._load_device()
        self._render_routes()

    @staticmethod
    def _entry(parent, variable, *, width=10):
        return ttk.Entry(parent, textvariable=variable, width=width, style="Sampling.TEntry")

    @staticmethod
    def _button(parent, text, action):
        return ttk.Button(parent, text=text, command=action, style="Sampling.TButton")

    @staticmethod
    def _label(parent, text="", *, variable=None):
        if variable is None:
            return ttk.Label(parent, text=text, style="SamplingCard.TLabel")
        return ttk.Label(parent, textvariable=variable, style="SamplingCard.TLabel")

    @staticmethod
    def _shortcuts(view, action):
        view.bind("<Double-1>", action)
        view.bind("<Return>", action)

    @staticmethod
    def _detail(widget):
        widget.configure(justify="left")
        parent = widget.master
        parent.bind("<Configure>", lambda e: widget.configure(wraplength=max(100, e.width - 24)), add="+")

    def _build_device_page(self, page):
        selector = ttk.Frame(page, style="SamplingCard.TFrame")
        selector.pack(fill="x", pady=(0, 6))
        self.role_picker = ttk.Combobox(selector, textvariable=self.role_var, values=tuple(ROLES.values()),
                                        state="readonly", width=11, style="Sampling.TCombobox")
        self.role_picker.pack(side="left")
        self.role_picker.bind("<<ComboboxSelected>>", lambda _e: self.select_role(_ROLE_BY_LABEL[self.role_var.get()]))
        menu = ttk.Menubutton(selector, text="导入 / 导出", style="Sampling.TButton")
        menu.pack(side="right")
        choices = tk.Menu(menu, tearoff=False)
        choices.add_command(label="粘贴引脚表…", command=self._paste_dialog)
        choices.add_command(label="导入引脚 CSV…", command=self._import_pins)
        choices.add_command(label="导出引脚 CSV…", command=self._export_pins)
        choices.add_separator()
        choices.add_command(label="导入 MCU 或完整配置 JSON…", command=self._import_json)
        choices.add_command(label="导出当前 MCU 模板 JSON…", command=lambda: self._export_json(device_only=True))
        choices.add_command(label="导出主辅 MCU 与绑定 JSON…", command=self._export_json)
        menu.configure(menu=choices)

        properties = ttk.Frame(page, style="SamplingCard.TFrame")
        properties.pack(fill="x", pady=(0, 8))
        properties.columnconfigure(1, weight=1)
        properties.columnconfigure(3, weight=1)
        fields = (("型号", self.part_var), ("封装", self.package_var), ("ADC 位数", self.adc_bits_var),
                  ("ADC 参考 (V)", self.adc_ref_var), ("IO 电压 (V)", self.io_voltage_var))
        for index, (label, value) in enumerate(fields):
            row, pair = divmod(index, 2)
            column = 2 * pair
            self._label(properties, label).grid(row=row, column=column, sticky="w", padx=(0, 4), pady=2)
            self._entry(properties, value, width=8).grid(row=row, column=column + 1, sticky="ew",
                                                       padx=(0, 7 if pair == 0 else 0), pady=2)

        pin_bar = ttk.Frame(page, style="SamplingCard.TFrame")
        pin_bar.pack(fill="x", pady=(0, 6))
        self._label(pin_bar, "查找引脚").pack(side="left", padx=(0, 6))
        self._entry(pin_bar, self.pin_query).pack(side="left", fill="x", expand=True)

        holder, self.pin_tree = _table(page, (
            ("pin", "物理脚", 68, False), ("label", "名称", 92, True), ("functions", "复用功能", 116, True),
        ))
        holder.pack(fill="both", expand=True)
        self.pin_tree.bind("<<TreeviewSelect>>", self._pin_selected)
        self._shortcuts(self.pin_tree, lambda _e: self._pin_dialog(edit=True) if self.pin_tree.selection() else None)
        pin_actions = ttk.Frame(page, style="SamplingCard.TFrame")
        pin_actions.pack(fill="x", pady=(6, 3))
        self._button(pin_actions, "新增引脚", self._pin_dialog).pack(side="left", padx=(0, 5))
        self._button(pin_actions, "编辑", lambda: self._pin_dialog(edit=True)).pack(side="left", padx=(0, 5))
        self._button(pin_actions, "删除", self._delete_pin).pack(side="left")
        info = self._label(page, variable=self._pin_info)
        info.pack(fill="x")
        self._detail(info)

    def _build_route_page(self, page):
        tools = ttk.Frame(page, style="SamplingCard.TFrame")
        tools.pack(fill="x", pady=(0, 7))
        self._label(tools, "查找采样流").pack(side="left", padx=(0, 6))
        self._entry(tools, self.route_query).pack(side="left", fill="x", expand=True)
        self._label(tools, variable=self._summary).pack(side="right", padx=(8, 0))

        holder, self.route_tree = _table(page, (
            ("signal", "采样与保护流", 147, True), ("requirement", "接口", 51, False),
            ("role", "接收 MCU", 76, False), ("pin", "物理脚", 70, True), ("state", "校核", 79, False),
        ))
        holder.pack(fill="both", expand=True)
        for status, (_, color) in _STATUSES.items():
            self.route_tree.tag_configure(status, foreground=color)
        self.route_tree.bind("<<TreeviewSelect>>", self._route_selected)
        self._shortcuts(self.route_tree, lambda _event: self.route_device_picker.focus_set())

        details = ttk.Frame(page, style="SamplingCard.TFrame")
        details.pack(fill="x", pady=(6, 2))
        self._label(details, "去向").pack(side="left", padx=(0, 4))
        self.route_device_picker = ttk.Combobox(details, values=(_UNASSIGNED, *ROLES.values()),
                                               textvariable=self.route_device_var, state="readonly", width=9,
                                               style="Sampling.TCombobox")
        self.route_device_picker.pack(side="left", padx=(0, 7))
        self.route_device_picker.bind("<<ComboboxSelected>>", lambda _e: self._refresh_pin_choices(reset=True))
        self.route_pin_picker = ttk.Combobox(details, textvariable=self.route_pin_var, width=10,
                                            style="Sampling.TCombobox")
        self.route_pin_picker.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.route_pin_picker.bind("<Return>", lambda _e: self._apply_binding())
        self._button(details, "应用绑定", self._apply_binding).pack(side="left")
        info = self._label(page, variable=self._route_info)
        info.pack(fill="x")
        self._detail(info)

    def _load_device(self):
        self.role_var.set(ROLES[self.role])
        device = self._config["devices"][self.role]
        self.part_var.set(device["name"])
        self.package_var.set(device["package"])
        self.adc_bits_var.set(f"{device['adc_bits']:g}")
        self.adc_ref_var.set(f"{device['adc_ref_v']:g}")
        self.io_voltage_var.set(f"{device['io_voltage_v']:g}")
        self.pin_query.set("")

    def _capture_device(self):
        self._config["devices"][self.role] = normalize_device({
            **self._config["devices"][self.role],
            "name": self.part_var.get(), "package": self.package_var.get(),
            "adc_bits": self.adc_bits_var.get(), "adc_ref_v": self.adc_ref_var.get(),
            "io_voltage_v": self.io_voltage_var.get(),
        })

    def select_role(self, role):
        if role not in ROLES or role == self.role:
            self.role_var.set(ROLES[self.role])
            return
        try:
            self._capture_device()
        except ValueError as error:
            self._message.set(str(error))
            self.role_var.set(ROLES[self.role])
            return
        self.role = role
        self._load_device()
        self._render_routes()
        self._message.set("")

    def commit(self):
        try:
            self._capture_device()
            config = normalize_config(self._config)
        except ValueError as error:
            self._message.set(str(error))
            return False
        self._config = config
        if config != self._saved:
            self.on_change(deepcopy(config))
            self._saved = deepcopy(config)
        self._render_routes()
        self._message.set("")
        return True

    def _render_pins(self, selected=None):
        query = self.pin_query.get().casefold().strip()
        view = self.pin_tree
        selected = selected or (view.selection()[0] if view.selection() else None)
        view.delete(*view.get_children())
        for pin in self._config["devices"][self.role]["pins"]:
            values = (pin["id"], pin["label"], " / ".join(pin["functions"]))
            if query in " ".join((*values, pin["note"])).casefold():
                view.insert("", "end", iid=pin["id"], values=values)
        if selected and view.exists(selected):
            view.selection_set(selected)
            view.see(selected)
        self._pin_selected()

    def _pin_selected(self, _event=None):
        selected = self.pin_tree.selection()
        pins = self._config["devices"][self.role]["pins"]
        pin = next((p for p in pins if selected and p["id"] == selected[0]), None)
        if pin:
            users = [self._points[route].code for route, binding in self._config["bindings"].items()
                     if route in self._points and binding == {"role": self.role, "pin": pin["id"]}]
            description = (pin["id"], pin["label"], " / ".join(pin["functions"]), pin["note"],
                           "已接 " + "、".join(users) if users else "")
            self._pin_info.set("  ·  ".join(filter(None, description)))
        else:
            self._pin_info.set(f"{len(pins)} 个物理引脚")

    def apply_pin(self, pin, replacing=None):
        """Add or edit one pin in the selected package draft."""
        device = self._config["devices"][self.role]
        pins = list(device["pins"])
        index = next((i for i, row in enumerate(pins) if row["id"] == replacing), len(pins))
        pins[index:index + 1] = [pin]
        updated = normalize_device({**device, "pins": pins})
        current = updated["pins"][index]["id"]
        if replacing and replacing != current:
            for binding in self._config["bindings"].values():
                if binding and binding["role"] == self.role and binding["pin"] == replacing:
                    binding["pin"] = current
        self._config["devices"][self.role] = updated
        self._render_pins(current)
        self._render_routes()

    def _delete_pin(self):
        selected = self.pin_tree.selection()
        if not selected:
            return
        pin_id = selected[0]
        device = self._config["devices"][self.role]
        self._config["devices"][self.role] = normalize_device({
            **device, "pins": [pin for pin in device["pins"] if pin["id"] != pin_id],
        })
        self._render_pins()
        self._render_routes()
        self._message.set(f"已从引脚表移除 {pin_id}。受影响的采样绑定会显示待补引脚。")

    def _dialog(self, title):
        window = tk.Toplevel(self)
        window.title(title)
        window.transient(self.winfo_toplevel())
        window.resizable(True, False)
        window.grab_set()
        body = ttk.Frame(window, padding=(14, 12), style="SamplingCard.TFrame")
        body.pack(fill="both", expand=True)
        action_error = tk.StringVar(window)
        return window, body, action_error

    def _dialog_actions(self, window, body, action_error, operation):
        bar = ttk.Frame(body, style="SamplingCard.TFrame")
        bar.pack(fill="x", pady=(8, 0))
        ttk.Label(body, textvariable=action_error, style="SamplingProblem.TLabel",
                  wraplength=400, justify="left").pack(fill="x", pady=(5, 0))

        def accept():
            try:
                operation()
            except (ValueError, csv.Error) as error:
                action_error.set(str(error))
            else:
                self._message.set("")
                window.destroy()

        self._button(bar, "取消", window.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(bar, text="应用", command=accept, style="SamplingPrimary.TButton").pack(side="right")
        window.bind("<Escape>", lambda _e: window.destroy())

    def _pin_dialog(self, edit=False):
        selected = self.pin_tree.selection()
        pin = next((p for p in self._config["devices"][self.role]["pins"]
                    if edit and selected and p["id"] == selected[0]), None)
        if edit and not pin:
            return
        current = pin or {"id": "", "label": "", "functions": ["ADC"], "note": ""}
        window, body, error = self._dialog("编辑物理引脚" if edit else "新增物理引脚")
        grid = ttk.Frame(body, style="SamplingCard.TFrame")
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        values = {}
        for row, (key, text) in enumerate((("id", "物理脚号"), ("label", "引脚名称"),
                                           ("functions", "复用功能"), ("note", "备注"))):
            value = " | ".join(current[key]) if key == "functions" else current[key]
            variable = values[key] = tk.StringVar(window, value)
            self._label(grid, text).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)
            entry = self._entry(grid, variable, width=33)
            entry.grid(row=row, column=1, sticky="ew", pady=4)
            if row == 0:
                entry.focus_set()
        self._label(body, "功能用 | 分隔，例如 ADC | GPIO_IN | I2C_SDA。").pack(anchor="w", pady=(4, 0))

        def update():
            edited = {key: value.get() for key, value in values.items()}
            edited["functions"] = _split_functions(edited["functions"])
            self.apply_pin(edited, replacing=current["id"] if edit else None)

        self._dialog_actions(window, body, error, update)

    def focus_route(self, route):
        """Select the physical pin binding when arriving from a measurement review."""
        self.route_query.set("")
        self._render_routes(selected=route)
        self.route_tree.focus_set()

    def _render_routes(self, selected=None):
        view = self.route_tree
        selected = selected or (view.selection()[0] if view.selection() else None)
        self._review = inspect_bindings(self._config, self._points)
        query = self.route_query.get().casefold().strip()
        view.delete(*view.get_children())
        ok = sum(row["status"] == "ok" for row in self._review.values())
        self._summary.set(f"{len(self._review)} 路 / {ok} 已接")
        for route, result in self._review.items():
            point = self._points[route]
            label = _STATUSES[result["status"]][0]
            chip = ROLES.get(result["role"], "—")
            values = (f"{point.code}  {point.name}", result["signal"], chip, result["pin"] or "—", label)
            if query in " ".join((*values, result["chip"], result["pin_label"], result["detail"])).casefold():
                view.insert("", "end", iid=route, values=values, tags=(result["status"],))
        if selected and view.exists(selected):
            view.selection_set(selected)
            view.see(selected)
        elif view.get_children():
            view.selection_set(view.get_children()[0])
        self._route_selected()

    def _route_selected(self, _event=None):
        selected = self.route_tree.selection()
        if not selected:
            self._route_info.set("选择一条采样流后设置接收 MCU 与物理脚。")
            self.route_device_var.set(_UNASSIGNED)
            self._refresh_pin_choices(reset=True)
            return
        route = selected[0]
        point = self._points[route]
        row = self._review[route]
        role_label = ROLES.get(row["role"], _UNASSIGNED)
        destination = " · ".join(filter(None, (role_label, row["chip"], row["pin"], row["pin_label"])))
        self._route_info.set(f"{point.name} · {point.nodes}\n{destination}。{row['detail']}")
        self.route_device_var.set(role_label)
        self.route_pin_var.set(row["pin"] or "")
        self._refresh_pin_choices()

    def _refresh_pin_choices(self, reset=False):
        role = _ROLE_BY_LABEL.get(self.route_device_var.get())
        selected = self.route_tree.selection()
        values = ()
        if role and selected:
            signal = self._review[selected[0]]["signal"]
            values = tuple(p["id"] for p in self._config["devices"][role]["pins"] if pin_supports(p, signal))
        self.route_pin_picker.configure(values=values, state="normal" if role else "disabled")
        if reset:
            self.route_pin_var.set("")

    def set_route_binding(self, route, role, pin=None):
        """Assign or clear a route, retaining incomplete assignments for review."""
        if route not in self._points:
            raise ValueError("请选择当前拓扑的一条采样流。")
        assigned = {"role": role, "pin": pin or ""} if role else None
        updates = {**self._config["bindings"], route: assigned}
        self._config = normalize_config({**self._config, "bindings": updates})
        self._render_pins()
        self._render_routes(route)

    def _apply_binding(self):
        selected = self.route_tree.selection()
        if not selected:
            return
        try:
            self.set_route_binding(selected[0], _ROLE_BY_LABEL.get(self.route_device_var.get()), self.route_pin_var.get())
        except ValueError as error:
            self._message.set(str(error))
        else:
            self._message.set("")

    def _replace_pins(self, pins):
        self._capture_device()
        device = self._config["devices"][self.role]
        self._config["devices"][self.role] = normalize_device({**device, "pins": pins})
        self._load_device()
        self._render_routes()

    def _paste_dialog(self):
        window, body, error = self._dialog("批量粘贴引脚")
        self._label(body, "粘贴带表头的 CSV 或制表符表格，应用后替换当前 MCU 的引脚表。").pack(anchor="w")
        entry = tk.Text(body, height=12, width=55, font=font(13), undo=True, bd=1, relief="solid",
                        bg=BOARD, fg=INK, wrap="none")
        entry.pack(fill="both", expand=True, pady=(6, 0))
        entry.insert("1.0", "pin,label,functions,note\n")
        entry.tag_add("sel", "1.0", "end-1c")
        entry.focus_set()
        self._dialog_actions(window, body, error,
                             lambda: self._replace_pins(_parse_pin_table(entry.get("1.0", "end-1c"))))

    def _file_action(self, choose, operation, **kwargs):
        path = choose(parent=self.winfo_toplevel(), **kwargs)
        if not path:
            return
        try:
            operation(path)
        except (OSError, ValueError, csv.Error) as error:
            self._message.set(str(error))
        else:
            self._message.set("")

    def _import_pins(self):
        self._file_action(filedialog.askopenfilename,
                          lambda path: self._replace_pins(_parse_pin_table(_read_text(path))),
                          title="导入引脚表并替换当前 MCU 引脚", filetypes=(("CSV 或 TSV", "*.csv *.tsv"),))

    def _export_pins(self):
        def export(path):
            stream = StringIO(newline="")
            writer = csv.writer(stream)
            writer.writerow(("pin", "label", "functions", "note"))
            for pin in self._config["devices"][self.role]["pins"]:
                writer.writerow((pin["id"], pin["label"], " | ".join(pin["functions"]), pin["note"]))
            Path(path).write_text(stream.getvalue(), encoding="utf-8-sig", newline="")

        self._file_action(filedialog.asksaveasfilename, export, title="导出当前 MCU 引脚表",
                          defaultextension=".csv", filetypes=(("CSV", "*.csv"),))

    def _import_json(self):
        def apply(path):
            loaded = json.loads(_read_text(path))
            if isinstance(loaded, dict) and "devices" in loaded:
                self._config = normalize_config(loaded)
            else:
                self._config["devices"][self.role] = normalize_device(loaded)
            self._load_device()
            self._render_routes()

        self._file_action(filedialog.askopenfilename, apply, title="导入 MCU 模板或主辅 MCU 配置",
                          filetypes=(("JSON", "*.json"),))

    def _export_json(self, device_only=False):
        def export(path):
            self._capture_device()
            data = self._config["devices"][self.role] if device_only else self._config
            Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        self._file_action(filedialog.asksaveasfilename, export, title="导出 MCU 配置",
                          defaultextension=".json", filetypes=(("JSON", "*.json"),))
