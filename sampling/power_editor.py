"""Power path editor with the same parameter and result layout as sampling channels."""

import tkinter as tk
from tkinter import ttk

from .diagrams import ArchitectureCanvas
from .display import screen_font
from .editor import ChannelEditor, FONT
from .power_model import POWER_FIELDS, TITLES, calculate_power, default_power, power_field_stage
from .power_options import active_grid_control, grid_branch_power, grid_control_names
from . import circuit
from .power_views import PowerStudyViews
from .project import COUPLINGS, GRID_TYPES, SYSTEM_TOPS


GROUP_LABELS = {
    "system": "系统工况与母线",
    "pv": "光伏端",
    "battery": "电池与双向 DC/DC",
    "grid": "并网级与 LCL 滤波",
    "balance": "母线平衡桥",
    "device": "器件应力与散热",
}

BATTERY_TYPES = ("buck_boost", "dab", "cllc")
DEVICE_TYPES = ("mosfet", "igbt")
MODEL_CHOICES = (
    ("battery_topology", "电池拓扑", ("同步 Buck/Boost", "DAB", "CLLC"), (0, 1, 2), "bdc_topology_picker"),
    ("switch_device", "开关器件", ("MOSFET", "IGBT"), (0, 1), "switch_picker"),
    ("phases", "电池并联支路数", ("1 路", "2 路", "3 路", "4 路"), (1, 2, 3, 4), "phase_picker"),
    ("bdc_interleave", "交错方式", ("均匀交错", "同相", "自定义相差"), (0, 1, 2), "interleave_picker"),
    ("balance_enabled", "母线平衡桥", ("停用", "启用"), (0, 1), "balance_picker"),
)
CONTROL_KEYS = ("grid_inverter_control", "grid_rectifier_control")
CHOICE_KEYS = frozenset(choice[0] for choice in MODEL_CHOICES).union(CONTROL_KEYS)
GRID_DIRECTIONS = ("逆变送电", "整流取电", "待机")
MOSFET_RESISTANCE_KEYS = {"mos_r_mohm", "pv_mos_r_mohm", "dc_mos_r_mohm", "ac_bypass_r_mohm",
                          "ttype_mid_r_mohm", "balance_rds_mohm"}


class PowerEditor(ChannelEditor):
    parameter_title = "功率参数"
    page_titles = ("拓扑与波形", "计算结果", "工程校核", "工况曲线", "计算方法说明")
    summary_title = "额定工况与电气应力"
    chart_titles = ("工况扫描", "频域响应")
    empty_response = "当前模型未给出频域响应"
    show_adc_limits = False
    collapsible_parameters = True

    def __init__(self, parent, topology, values, *, on_change, on_topology_change=None, on_export_spice=None):
        self.active_stage = None
        self._result_sections = {}
        self._topology_change = on_topology_change
        self._export_spice = on_export_spice
        self._choice_widgets = {}
        self._inputs_hidden = False
        self._input_width = self.parameter_width
        self._rendered_model = None
        super().__init__(parent, topology, "power", values, title=TITLES[topology],
                         on_back=None, on_change=lambda _method, settings: on_change(settings))

    def _method_catalog(self):
        groups = {label: [] for label in GROUP_LABELS.values()}
        for item in POWER_FIELDS[self.kind]:
            key = item["key"]
            stage = "battery" if key.startswith(("dab_", "cllc_", "iso_")) else power_field_stage(key)
            group = GROUP_LABELS.get(stage, GROUP_LABELS["device"])
            groups[group].append(dict(item, group=group))
        return {"power": {"title": TITLES[self.kind],
                          "description": "按所选拓扑计算端口功率、稳态工作点和器件应力。",
                          "fields": [field for items in groups.values() for field in items]}}

    def _build_header(self, title):
        head = super()._build_header(title)
        self.input_toggle = ttk.Button(head, text="收起输入", style="Sampling.TButton",
                                       command=self._toggle_inputs)
        self.input_toggle.pack(side="right", padx=(0, 7))
        if self._export_spice is not None:
            self.spice_button = ttk.Menubutton(head, text="导出 LTspice", style="TMenubutton")
            self.spice_menu = tk.Menu(self.spice_button, tearoff=False, font=(FONT, -14))
            self.spice_menu.add_command(label="纯功率仿真…", command=self._export_spice)
            self.spice_menu.add_command(label="功率＋采样电路联合仿真…", command=lambda: self._export_spice(joint=True))
            self.spice_button.configure(menu=self.spice_menu)
            self.spice_button.pack(side="right", padx=(0, 7))
        return head

    def _toggle_inputs(self):
        if self._inputs_hidden:
            self._split.insert(0, self._parameter_panel, weight=0)
            self._split.update_idletasks()
            self._split.sashpos(0, self._input_width)
        else:
            self._input_width = self._split.sashpos(0) or self.parameter_width
            self._split.forget(self._parameter_panel)
        self._inputs_hidden = not self._inputs_hidden
        self.input_toggle.configure(text="展开输入" if self._inputs_hidden else "收起输入")

    def _build_parameter_controls(self, parent):
        available = {field["key"] for field in self._catalog["power"]["fields"]}
        if self.kind not in SYSTEM_TOPS and not available.intersection(CHOICE_KEYS):
            return
        expanded = self.winfo_toplevel().winfo_height() >= 760
        self._configuration_toggle = ttk.Button(parent, text=f"{'▾' if expanded else '▸'}  拓扑与器件",
                                                  style="SamplingGroup.TButton",
                                                  command=self._toggle_configuration)
        self._configuration_toggle.pack(fill="x", pady=(4, 4))
        self._configuration_panel = panel = ttk.Frame(parent, padding=(4, 0, 4, 0),
                                                        style="SamplingCard.TFrame")
        if expanded:
            panel.pack(fill="x", pady=(0, 7))
        panel.columnconfigure((0, 1), weight=1, uniform="power_config")
        index = 0
        if self.kind in SYSTEM_TOPS:
            coupling, grid = SYSTEM_TOPS[self.kind]
            self.coupling_picker = self._choice_box(panel, index, "耦合方式", tuple(COUPLINGS.values()))
            self.grid_picker = self._choice_box(panel, index + 1, "并网相制", tuple(GRID_TYPES.values()))
            self.coupling_picker.set(COUPLINGS[coupling])
            self.grid_picker.set(GRID_TYPES[grid])
            for widget in (self.coupling_picker, self.grid_picker):
                widget.bind("<<ComboboxSelected>>", self._select_system_topology)
                if self._topology_change is None:
                    widget.state(["disabled"])
            index += 2
        for key, label, names, values, attribute in MODEL_CHOICES:
            if key not in available:
                continue
            picker = self._choice_box(panel, index, label, names)
            picker.bind("<<ComboboxSelected>>", lambda _event, field=key: self._select_parameter(field))
            self._choice_widgets[key] = (picker, values)
            setattr(self, attribute, picker)
            index += 1
        if CONTROL_KEYS[0] in available:
            self._build_grid_controls(parent)

    def _build_grid_controls(self, parent):
        self._control_toggle = ttk.Button(parent, text="▸  并网电流控制",
                                          style="SamplingGroup.TButton", command=self._toggle_grid_controls)
        self._control_toggle.pack(fill="x", pady=(0, 4))
        panel = self._control_panel = ttk.Frame(parent, padding=(4, 0, 4, 0), style="SamplingCard.TFrame")
        panel.columnconfigure((0, 1), weight=1, uniform="grid_control")
        names = grid_control_names(self.kind)
        for index, (key, label) in enumerate(zip(CONTROL_KEYS, ("逆变算法", "整流算法"))):
            picker = self._choice_box(panel, index, label, names)
            picker.bind("<<ComboboxSelected>>", lambda _event, field=key: self._select_parameter(field))
            self._choice_widgets[key] = (picker, tuple(range(len(names))))
        self.direction_picker = self._choice_box(panel, 2, "PCS 交流支路方向", GRID_DIRECTIONS)
        self.direction_picker.bind("<<ComboboxSelected>>", self._change_grid_direction)
        self._observe_button = ttk.Button(panel, text="观察并网波形", style="Sampling.TButton",
                                          command=self._observe_grid_control)
        self._observe_button.grid(row=3, column=1, sticky="ew", padx=3)
        self._grid_setpoint = ttk.Label(panel, style="SamplingCard.TLabel", anchor="w", justify="left")
        self._grid_setpoint.grid(row=4, column=0, columnspan=2, sticky="ew", padx=3)
        self._grid_setpoint.bind("<Configure>", lambda event: self._grid_setpoint.configure(
            wraplength=max(100, event.width - 4)))

    def _toggle_grid_controls(self):
        if self._control_panel.winfo_manager():
            self._control_panel.pack_forget()
        else:
            if self._configuration_panel.winfo_manager():
                self._toggle_configuration()
            self._control_panel.pack(after=self._control_toggle, fill="x", pady=(0, 7))
        if self._last_calc_values is not None:
            self._sync_grid_direction(self._last_calc_values)

    def _sync_grid_direction(self, values):
        if not hasattr(self, "direction_picker"):
            return
        power = grid_branch_power(self.kind, values)
        index = 0 if power > 0 else 1 if power < 0 else 2
        self.direction_picker.current(index)
        algorithm = active_grid_control(values, power)
        active = grid_control_names(self.kind)[algorithm] if power else "停机"
        marker = "▾" if self._control_panel.winfo_manager() else "▸"
        self._control_toggle.configure(text=f"{marker}  并网电流控制 · {GRID_DIRECTIONS[index]} · {active}")
        self._observe_button.configure(text="观察电流跟踪" if power and algorithm else "观察并网波形")
        point = f"PCS 支路 {power:+g} W"
        if self.kind.startswith("ac_"):
            point += f"  ·  外部 PV {values['pv_power_w']:g} W  ·  PCC {values['power_w']:+g} W"
        if not power:
            point += "。从待机切换方向时采用 6 kW。"
        self._grid_setpoint.configure(text=point)

    def _change_grid_direction(self, _event=None):
        selected = self.direction_picker.current()
        if selected < 0:
            return
        try:
            values = self._read()
        except ValueError:
            self.commit()
            if self._last_calc_values is not None:
                self._sync_grid_direction(self._last_calc_values)
            return
        power = grid_branch_power(self.kind, values)
        magnitude = abs(power) or 6000.
        target = (magnitude, -magnitude, 0.)[selected]
        pv = values["pv_power_w"] if self.kind.startswith("ac_") else 0.
        self._vars["power_w"].set(str(pv + target))
        if self.commit():
            self._show_grid_tracking()
        elif self._last_calc_values is not None:
            self._sync_grid_direction(self._last_calc_values)

    def _observe_grid_control(self):
        if self.commit():
            self._show_grid_tracking()

    def _show_grid_tracking(self):
        values = self._last_calc_values
        power = grid_branch_power(self.kind, values)
        self.tabs.select(self._circuit_page)
        self._power_views.ensure(values, self.result)
        self._power_views.show_grid_tracking(bool(power and active_grid_control(values, power)))

    @staticmethod
    def _choice_box(parent, index, label, names):
        row, column = divmod(index, 2)
        label_widget = ttk.Label(parent, text=label, style="SamplingCard.TLabel")
        label_widget.grid(row=row * 2, column=column, sticky="w", padx=3)
        picker = ttk.Combobox(parent, values=names, state="readonly", width=12,
                              style="Parameter.Sampling.TCombobox", font=screen_font(parent, 14, compact=True))
        picker.grid(row=row * 2 + 1, column=column, sticky="ew", padx=3, pady=(1, 4))
        return picker

    def _toggle_configuration(self):
        panel = self._configuration_panel
        if panel.winfo_manager():
            panel.pack_forget()
            self._configuration_toggle.configure(text="▸  拓扑与器件")
        else:
            if hasattr(self, "_control_panel") and self._control_panel.winfo_manager():
                self._toggle_grid_controls()
            panel.pack(after=self._configuration_toggle, fill="x", pady=(0, 7))
            self._configuration_toggle.configure(text="▾  拓扑与器件")

    def _select_system_topology(self, _event):
        coupling = self.coupling_picker.current()
        grid = self.grid_picker.current()
        if min(coupling, grid) < 0:
            return
        requested = f"{tuple(COUPLINGS)[coupling]}_{tuple(GRID_TYPES)[grid]}"
        if requested == self.kind:
            return
        if self.commit() and self._topology_change is not None:
            self._topology_change(requested)
        else:
            coupling_key, grid_key = SYSTEM_TOPS[self.kind]
            self.coupling_picker.set(COUPLINGS[coupling_key])
            self.grid_picker.set(GRID_TYPES[grid_key])

    def _select_parameter(self, key):
        widget, values = self._choice_widgets[key]
        index = widget.current()
        if index >= 0:
            self._vars[key].set(str(values[index]))
            if key in CONTROL_KEYS:
                if self.commit():
                    power = grid_branch_power(self.kind, self._last_calc_values)
                    if power and key == CONTROL_KEYS[int(power < 0)]:
                        self._show_grid_tracking()
                return
            self._sync_parameter_controls()
            if key in ("battery_topology", "bdc_interleave"):
                self._closed_parameter_groups.discard(GROUP_LABELS["battery"])
            if key == "switch_device":
                self._closed_parameter_groups.discard(GROUP_LABELS["device"])
            if key == "balance_enabled":
                self._closed_parameter_groups.discard(GROUP_LABELS["balance"])
            self._display_form(keep_scroll=True)
            self.commit()

    def _set_form(self, initial):
        super()._set_form(initial)
        self._sync_parameter_controls()

    def _choice_value(self, key, fallback):
        variable = self._vars.get(key)
        try:
            return int(float(variable.get())) if variable is not None else fallback
        except (OverflowError, ValueError):
            return fallback

    def _sync_parameter_controls(self):
        for key, (widget, values) in self._choice_widgets.items():
            value = self._choice_value(key, values[0])
            widget.current(values.index(value) if value in values else 0)
        if "bdc_interleave" in self._choice_widgets:
            state = ["!disabled"] if self._choice_value("phases", 1) > 1 else ["disabled"]
            self.interleave_picker.state(state)

    def _parameter_fields(self):
        family = self._choice_value("battery_topology", 0)
        is_igbt = self._choice_value("switch_device", 0) == 1
        custom = self._choice_value("bdc_interleave", 0) == 2 and self._choice_value("phases", 1) > 1
        for field in self._spec["fields"]:
            key = field["key"]
            if key in CHOICE_KEYS or (key == "bdc_phase_step_deg" and not custom):
                continue
            if key.startswith("balance_") and not self._choice_value("balance_enabled", 0):
                continue
            if (key.startswith("dab_") and family != 1) or (key.startswith("cllc_") and family != 2):
                continue
            if is_igbt and key.startswith(("dab_hv_", "dab_lv_")):
                continue
            if not family and (key in {"dc_turns_ratio", "dc_lv_switch_v"} or key.startswith("iso_")):
                continue
            if key in {"dc_l_uh", "dc_dcr_mohm", "dc_core_w"} and family:
                continue
            if (key.startswith("igbt_") and not is_igbt) or (key in MOSFET_RESISTANCE_KEYS and is_igbt):
                continue
            if is_igbt and "VDS" in field["label"]:
                field = dict(field, label=field["label"].replace("VDS", "VCE"))
            yield field

    def _configuration_signature(self):
        return tuple(self._choice_value(key, 0) for key in self._choice_widgets if key not in CONTROL_KEYS)

    def _display_form(self, *, keep_scroll=False):
        super()._display_form(keep_scroll=keep_scroll)
        self._rendered_model = self._configuration_signature()

    def _build_panes(self):
        super()._build_panes()
        style = ttk.Style(self)
        style.configure("Power.TNotebook.Tab", font=(FONT, -12), padding=(6, 6))
        self.tabs.configure(style="Power.TNotebook")
        self.tabs.tab(self._summary, text="工作点")
        self.tabs.tab(self._review, text="校核")
        self.tabs.tab(self._method_page, text="公式说明")
        self._power_views = PowerStudyViews(self)
        self.tabs.insert(2, self._power_views.loss_page, text="频率与损耗")
        self.corner_view = None
        if self.kind in SYSTEM_TOPS:
            from .power_corner_view import CornerView
            self.corner_view = CornerView(self.tabs, self)
            self.tabs.add(self.corner_view, text="电池工况图")

    def _schedule(self, *_):
        corner = getattr(self,"corner_view",None)
        if corner and corner.started:
            corner.invalidate()
        super()._schedule()

    def _build_circuit(self):
        pane = self.circuit_split = ttk.Panedwindow(self._circuit_page, orient="vertical")
        pane.pack(fill="both", expand=True)
        topology = ttk.Frame(pane, height=240, style="SamplingCard.TFrame")
        self._wave_holder = ttk.Frame(pane, height=280, padding=(9, 3), style="SamplingCard.TFrame")
        topology.pack_propagate(False)
        self._wave_holder.grid_propagate(False)
        pane.add(topology, weight=3)
        pane.add(self._wave_holder, weight=2)
        super()._build_circuit(topology)

    def focus_stage(self, stage):
        if stage == "balance" and not self._choice_value("balance_enabled", 0):
            stage = None
        self.active_stage = stage
        if stage in ("pv", "battery", "grid", "balance"):
            self.circuit.focus_power_stage(stage)
            self._power_views.select_scope("bridge" if stage == "grid" else stage)
        if stage is None:
            return
        group = GROUP_LABELS.get(stage)
        self._closed_parameter_groups.discard(group)
        for field in self._parameter_fields():
            if field["group"] == group:
                if self._inputs_hidden:
                    self._toggle_inputs()
                if self._query.get():
                    self._query.set("")
                else:
                    self._display_form()
                self.after_idle(lambda key=field["key"]: self._scroll_to_field(key))
                break

    def _scroll_to_field(self, key):
        entry = self._fields.get(key)
        if entry is not None:
            self._form.update_idletasks()
            self._scroll_to(self._form, entry.master, margin=34)

    @staticmethod
    def _scroll_to(page, widget, margin=0):
        offset = max(0, widget.winfo_y() - margin)
        page.canvas.yview_moveto(offset / max(1, page.content.winfo_reqheight()))

    def _defaults(self, method):
        return default_power(self.kind)

    def _compute(self, values):
        return calculate_power(self.kind, values)

    def _make_circuit(self, parent):
        return ArchitectureCanvas(parent, on_open=lambda *_: None,
                                  topology=self.kind, on_stage=self.focus_stage, flows=False)

    def _update_circuit(self, values, result):
        if self.corner_view and self.corner_view.cells:
            self.corner_view.invalidate()
        self._circuit_title.configure(text="电路图")
        circuit.apply_canvas(self.circuit, circuit.compile_power(self.kind, values))
        self._sync_grid_direction(values)
        if self._configuration_signature() != self._rendered_model:
            self._sync_parameter_controls()
            self._display_form(keep_scroll=True)

    def _refresh_summary(self):
        if self.kind not in SYSTEM_TOPS:
            super()._refresh_summary()
            return
        page = self._summary
        page.clear()
        self._result_sections.clear()
        for stage in GROUP_LABELS:
            metrics = [item for item in self.result["metrics"] if item.get("stage", "system") == stage]
            if metrics:
                self._section(page, GROUP_LABELS[stage])
                self._result_sections[stage] = page.content.winfo_children()[-1]
                self._table(page, ("计算项", "结果", "范围与工况"), self._metric_rows(metrics), (2, 2, 4))
        if self.result["components"]:
            self._section(page, "器件规格")
            rows = [(p["ref"], p["value"], p.get("note", "")) for p in self.result["components"]]
            self._table(page, ("位号", "取值", "说明"), rows, (2, 2, 4))
        page.connect_widgets()

    def _activate_tab(self, event=None):
        super()._activate_tab(event)
        selected = self.tabs.select()
        views = self._power_views
        if selected != str(views.wave_page):
            views.playback.pause()
        study_pages = [views.wave_page, views.loss_page]
        if self._choice_value("balance_enabled", 0) or self._choice_value("battery_topology", 0) == 1:
            study_pages.extend((self._summary, self._review, self._method_page))
        if self.result and selected in map(str, study_pages):
            self._power_views.ensure(self._last_calc_values, self.result)
        if selected == str(views.wave_page):
            views.activate()
        if self.corner_view and selected == str(self.corner_view):
            self.corner_view.enter()
        section = self._result_sections.get(self.active_stage)
        if section is not None and selected == str(self._summary):
            self._summary.update_idletasks()
            self._scroll_to(self._summary, section)

    def apply_switching_study(self, study):
        point = study.get("operating_point")
        if not point:
            return
        flags = {"满足": "pass", "超限": "fail", "待复核": "warn"}
        checks = list(point["checks"])
        checks.extend({"label": row["label"], "state": flags[row["value"]], "detail": row["note"]}
                      for row in study.get("coupling", []) if row.get("value") in flags)
        self.result = dict(point, checks=checks)
        self._set_status()
        self._refresh_summary()
        self._refresh_review()
        self._refresh_explanation()
        self._chart_dirty = True
        self._activate_tab()

    def destroy(self):
        if self.corner_view:
            self.corner_view.cancel()
        self._power_views.close()
        super().destroy()
