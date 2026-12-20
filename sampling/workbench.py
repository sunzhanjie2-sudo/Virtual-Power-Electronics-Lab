"""Native architecture workspace and sampling-channel editor navigation."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__, adc_scan, controller_sil, digital_control, display, frequency_response, magnetic_fit, mcu, project, report, theme
from .current_chain import POINT as IINV_POINT, ROUTE as CHAIN_ROUTE, SUPPORTED as CHAIN_TOPS, TITLE as CHAIN_TITLE
from .devices import OP_AMPS
from .diagrams import ArchitectureCanvas, CircuitCanvas
from .model import METHODS, calculate
from .operating_review import ROUTE as REVIEW_ROUTE, TITLE as REVIEW_TITLE
from .power_options import BATTERY_NAMES, SWITCH_NAMES
from . import circuit
from .workspace import EXAMPLES, Finder, ProjectHistory, example_path, matches, point_text


APP_NAME = "虚拟电力电子实验室"


def lab_demo(topology=project.DEFAULT_TOPOLOGY):
    """Only new desktop sessions start with the instrumented example."""
    from . import prototype
    data = project.fresh(topology)
    if topology == "dc_single":
        data[prototype.ROUTE] = prototype.normalize({"scenario": "dsp_run"})
        data["title"] = "6 kW PCS · 并网试验"
    return data


class Workbench:
    def __init__(self, root, *, remember_font=True):
        self.root = root
        self.data = lab_demo()
        self._trial = None
        self._restore_tick = None
        self._spice_routes = {}
        self.saved = deepcopy(self.data)
        self.history = ProjectHistory(self.data)
        self.path = None
        self.kind = None
        self.editor = None
        self._manual_window = None
        self.review_return = None
        self.scan_return = None
        self.digital_return = False
        self.font_path = display.preference_path() if remember_font else None
        self.font_size = display.read_size(self.font_path)
        self.font_choice = tk.StringVar(root, str(self.font_size))
        root.pcs_fonts = display.Fonts(root, self.font_size)
        root.bind("<Configure>", self._fit_fonts, add="+")
        root.option_add("*TCombobox*Listbox.font", root.pcs_fonts.get(13))
        self._point_index_key = None
        self._mcu_rows = {}
        self.status = tk.StringVar(value="点器件看功率，点测点看电路。按 Ctrl 滚轮缩放，拖动画布平移。首次使用可按 F2。")
        self.context = tk.StringVar(value=APP_NAME)
        self.save_state = tk.StringVar(value=APP_NAME)
        self.name = tk.StringVar(value=self.data["title"])
        self.power_configuration = tk.StringVar()
        root.title(f"{APP_NAME} v{__version__} · 系统工作台")
        root.geometry(f"{max(1000, min(1560, root.winfo_screenwidth()-45))}x{max(640, min(960, root.winfo_screenheight()-85))}")
        root.minsize(1000, 640)
        theme.apply(root, self.font_size)
        self._build_menu()
        self._build_header()
        self.body = ttk.Frame(root, style="System.TFrame")
        self.body.pack(fill="both", expand=True)
        self._build_architecture()
        footer = ttk.Label(root, textvariable=self.status, style="System.TLabel", padding=(21,7))
        footer.pack(side="bottom", fill="x", before=self.body)
        footer.bind("<Configure>", lambda event: footer.configure(wraplength=max(200,event.width-45)))
        self._refresh_arch()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Control-s>", lambda _e: self.save())
        root.bind("<Control-Shift-S>", lambda _e: self.save(save_as=True))
        root.bind("<Control-k>", lambda _e: self.finder())
        root.bind("<Control-f>", self.focus_query)
        root.bind("<Control-z>", lambda e: self.restore_project(event=e))
        root.bind("<Control-y>", lambda e: self.restore_project(redo=True, event=e))
        root.bind("<Control-o>", lambda _e: self.open_file())
        root.bind("<Control-Home>", lambda _e: self.open_bench())
        root.bind("<Control-d>", lambda _e: self.open_dsp() and "break")
        root.bind("<Control-g>", lambda _: self.open_network() and "break")
        root.bind("<Control-l>", lambda _e: self.editor.library() if self.kind == "bench" else None)
        for key in ("equal", "plus", "KP_Add"):
            root.bind(f"<Control-{key}>", lambda _e: self._adjust_font(2))
        for key in ("minus", "KP_Subtract"):
            root.bind(f"<Control-{key}>", lambda _e: self._adjust_font(-2))
        root.bind("<Control-0>", lambda _e: self._apply_font(display.DEFAULT))
        root.bind("<Control-e>", lambda _e: self.export(".docx"))
        root.bind("<Alt-Left>", lambda _e: self.go_back())
        root.bind("<F8>", lambda _e: self.open_review())
        root.bind("<F7>", lambda _e: self.open_scan())
        root.bind("<F6>", lambda _e: self.open_joint() and "break")
        root.bind("<F5>", lambda _e: self.open_prototype() and "break")
        root.bind("<F9>", lambda _e: self.open_digital())
        root.bind("<F10>", lambda _e: self.open_fra() and "break")
        root.bind("<F11>", lambda _e: self.open_magnetics() and "break")
        root.bind("<F12>", lambda _e: self.open_c_sil() and "break")
        root.bind("<F1>", lambda _e: self.help())
        root.bind("<F2>", lambda _e: self.tutorial())
        root.bind("<F3>", lambda _e: self.show_map())
        root.after_idle(self.canvas.fit)

    def _build_menu(self):
        bar = tk.Menu(self.root)
        menu = tk.Menu(bar, tearoff=False)
        menu.add_command(label="新建工程", command=self.new)
        menu.add_command(label="打开工程…", command=self.open_file, accelerator="Ctrl+O")
        self.examples = tk.Menu(menu, tearoff=False)
        self._populate_examples(self.examples)
        menu.add_cascade(label="示例工程 · 打开副本", menu=self.examples)
        menu.add_command(label="保存工程", command=self.save, accelerator="Ctrl+S")
        menu.add_command(label="另存为…", command=lambda: self.save(save_as=True), accelerator="Ctrl+Shift+S")
        menu.add_command(label=REVIEW_TITLE, command=self.open_review, accelerator="F8")
        menu.add_separator()
        menu.add_command(label="退出", command=self.close)
        bar.add_cascade(label="文件", menu=menu)
        self.edit_menu = tk.Menu(bar, tearoff=False)
        self.edit_menu.add_command(label="撤销", command=self.restore_project, accelerator="Ctrl+Z")
        self.edit_menu.add_command(label="重做", command=lambda:self.restore_project(redo=True), accelerator="Ctrl+Y")
        self.edit_menu.add_separator()
        self.edit_menu.add_command(label="查找功能与测点…", command=self.finder, accelerator="Ctrl+K")
        self.edit_menu.add_command(label="查找测点或参数", command=self.focus_query, accelerator="Ctrl+F")
        bar.add_cascade(label="编辑", menu=self.edit_menu)
        legacy = tk.Menu(bar, tearoff=False)
        for key, (title, _) in project.TOPS.items():
            if key not in project.SYSTEM_TOPS:
                legacy.add_command(label=title, command=lambda chosen=key: self.new(chosen))
        bar.add_cascade(label="独立电路示例", menu=legacy)
        self.devices_menu = tk.Menu(bar, tearoff=False)
        for name in OP_AMPS:
            self.devices_menu.add_command(label=f"试用 {name}…", command=lambda p=name: self.preview_device(p))
        self.devices_menu.add_separator()
        self.devices_menu.add_command(label="查看当前与候选方案…", command=self.preview_device)
        bar.add_cascade(label="运放器件",menu=self.devices_menu)
        controls = tk.Menu(bar, tearoff=False)
        controls.add_command(label="双 DSP 与 C 固件…", command=self.open_dsp, accelerator="Ctrl+D")
        controls.add_command(label=digital_control.TITLE, command=self.open_digital, accelerator="F9")
        controls.add_command(label=controller_sil.TITLE, command=self.open_c_sil, accelerator="F12")
        controls.add_command(label="联合仿真与整定", command=self.open_joint, accelerator="F6")
        controls.add_command(label=adc_scan.TITLE, command=self.open_scan, accelerator="F7")
        controls.add_separator()
        for role, label in mcu.ROLES.items():
            controls.add_command(label=f"{label} IO…", command=lambda target=role: self.open_mcu(target))
        bar.add_cascade(label="MCU 与数字控制", menu=controls)
        analysis = tk.Menu(bar,tearoff=False)
        analysis.add_command(label="整机仿真台",command=self.open_bench,accelerator="Ctrl+Home")
        analysis.add_command(label="开关波形与功率计算",command=self.open_switching)
        analysis.add_command(label="系统采样架构",command=self.back_to_architecture)
        analysis.add_command(label="电路模型与接线…",command=self.open_network,accelerator="Ctrl+G")
        analysis.add_command(label="通用开关网络…",command=self.open_network_lab)
        analysis.add_separator()
        analysis.add_command(label="PCS 虚拟样机 · 试验详情",command=self.open_prototype,accelerator="F5")
        analysis.add_command(label="联合仿真与整定",command=self.open_joint,accelerator="F6")
        analysis.add_command(label=frequency_response.TITLE,command=self.open_fra,accelerator="F10")
        analysis.add_command(label=magnetic_fit.TITLE,command=self.open_magnetics,accelerator="F11")
        bar.add_cascade(label="工程分析",menu=analysis)
        h = tk.Menu(bar, tearoff=False)
        h.add_command(label="工程手册 · 结构、功能与计算方法", command=self.open_handbook)
        h.add_command(label="使用教程", command=self.tutorial, accelerator="F2")
        h.add_command(label="软件架构图", command=self.show_map, accelerator="F3")
        h.add_command(label="软件功能架构", command=self.architecture_book)
        h.add_separator()
        h.add_command(label="采样计算方法与公式说明", command=self.help, accelerator="F1")
        h.add_command(label="工作台与主功率说明", command=self.workspace_help)
        h.add_separator()
        h.add_command(label="版本与更新记录", command=self.open_release_history)
        bar.add_cascade(label="帮助",menu=h)
        self.root.configure(menu=bar)

    def _build_header(self):
        h = ttk.Frame(self.root, style="Workbench.TFrame", padding=(18,10))
        h.pack(fill="x")
        self.back_button = ttk.Button(h, text="← 系统架构", style="Workbench.TButton", command=self.go_back)
        actions = ttk.Frame(h, style="Workbench.TFrame")
        actions.pack(side="right")
        self.calc_button = ttk.Button(actions, text="重新计算", command=self.recalculate, style="Workbench.TButton")
        self.chain_shortcut = ttk.Button(actions, text="逆变电流链路", command=self.open_current_chain,
                                         style="Workbench.TButton")
        ttk.Button(actions, text="仿真台", command=self.open_bench, style="Workbench.TButton").pack(
            side="left",padx=(0,10))
        ttk.Label(actions,text="字号",style="WorkbenchMeta.TLabel").pack(side="left",padx=(0,5))
        self.font_picker = self.size_picker(actions)
        self.font_picker.pack(side="left", padx=(0,10))
        ttk.Button(actions, text="保存工程", command=self.save, style="Workbench.TButton").pack(side="left",padx=(0,8))
        self.export_button = ttk.Menubutton(actions, text="导出报告", style="WorkbenchPrimary.TMenubutton")
        self.export_button.pack(side="left")
        menu = tk.Menu(self.export_button, tearoff=False)
        menu.add_command(label="Word 设计报告…", command=lambda: self.export(".docx"))
        menu.add_command(label="Excel 结果与曲线数据…", command=lambda: self.export(".xlsx"))
        menu.add_separator()
        menu.add_command(label="导出整机 Word 报告…", command=lambda: self.export(".docx", whole=True))
        self.export_button.configure(menu=menu)
        self._labels = ttk.Frame(h, style="Workbench.TFrame")
        self._labels.pack(side="left", fill="x", expand=True)
        ttk.Label(self._labels, textvariable=self.context, style="WorkbenchTitle.TLabel").pack(anchor="w")
        self._meta = ttk.Label(self._labels, textvariable=self.save_state, style="WorkbenchMeta.TLabel")
        self._meta.pack(anchor="w", pady=(2,0), fill="x")
        self._labels.bind("<Configure>",lambda e:self._meta.configure(wraplength=max(140,e.width-16)))
        self._header = h
        self._actions = actions

    def _build_architecture(self):
        area = self.arch = ttk.Frame(self.body)
        area.pack(fill="both", expand=True)
        bar = ttk.Frame(area, padding=(21,9,21,8))
        bar.pack(fill="x")
        ttk.Button(bar,text="新建工程", command=self.new, style="SystemToolbar.TButton").pack(side="left",padx=(0,8))
        ttk.Button(bar,text="打开工程…",command=self.open_file,style="SystemToolbar.TButton").pack(side="left",padx=(0,8))
        dropdown = ttk.Menubutton(bar, text="示例工程", style="WorkbenchPrimary.TMenubutton")
        sample_menu = tk.Menu(dropdown,tearoff=False)
        self._populate_examples(sample_menu)
        dropdown.configure(menu=sample_menu)
        dropdown.pack(side="left",padx=(0,8))
        ttk.Button(bar,text="使用教程  F2",command=self.tutorial,style="SystemToolbar.TButton").pack(side="left",padx=(0,8))
        ttk.Button(bar,text="架构图  F3",command=self.show_map,style="SystemToolbar.TButton").pack(side="left",padx=(0,8))
        self.name_entry = ttk.Entry(bar,textvariable=self.name,width=24,style="System.TEntry",font=theme.font(min(16,self.font_size)))
        self.name_entry.pack(side="right")
        self.name_entry.bind("<FocusOut>",lambda _e:self._rename())
        self.name_entry.bind("<Return>",lambda _e:self._rename())
        ttk.Label(bar,text="工程名称",style="System.TLabel").pack(side="right",padx=(0,8))

        from .operating_review_view import ReviewStrip
        self.review_strip = ReviewStrip(area, self.review_filter)
        self.review_strip.pack(fill="x", padx=21, pady=(0, 7))
        panes = ttk.Panedwindow(area, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=21, pady=(0,5))
        board = ttk.Frame(panes, style="SystemCard.TFrame")
        panes.add(board, weight=4)
        tools = tk.Frame(board, bg=theme.CARD, padx=14, pady=10)
        tools.pack(fill="x")
        title_area = tk.Frame(tools, bg=theme.CARD)
        title_area.pack(side="left", fill="x", expand=True)
        tk.Label(title_area,text="整体采样架构",bg=theme.CARD,fg=theme.INK,font=theme.font(16,True),anchor="w").pack(fill="x")
        config = tk.Label(title_area,textvariable=self.power_configuration,bg=theme.CARD,fg=theme.MUTED,
                          font=theme.font(12),anchor="w",justify="left",width=1)
        config.pack(fill="x",pady=(3,0))
        title_area.bind("<Configure>",lambda e: config.configure(wraplength=max(180,e.width-2)))
        self.canvas = ArchitectureCanvas(board, on_open=self.open_channel, topology=self.data["topology"],
                                         on_power=self.open_power, on_stage=self.open_power, on_mcu=self.open_mcu,
                                         on_inspect=self._inspect_point)
        self._point_cache = {}
        for label, callback in (("适应画布", self.canvas.fit),("＋",self.canvas.zoom_in),("－",self.canvas.zoom_out)):
            ttk.Button(tools, text=label, command=callback, width=8 if label == "适应画布" else 3,
                       style="SystemMini.TButton").pack(side="right", padx=3)
        self.show_guides = tk.BooleanVar(value=False)
        self.guide_check = ttk.Checkbutton(tools, text="显示采样引线", variable=self.show_guides,
                                           command=lambda: self.canvas.set_guides_visible(self.show_guides.get()))
        self.guide_check.pack(side="right", padx=(4, 8))
        self.probe_mode=tk.BooleanVar(value=False)
        self.canvas.probes.setup(self._architecture_probe,enabled=False)
        self.probe_check=ttk.Checkbutton(tools,text="波形探针",variable=self.probe_mode,
            command=lambda:self.canvas.probes.enable(self.probe_mode.get()))
        self.probe_check.pack(side="right",padx=3)
        self.region_button = ttk.Menubutton(tools, text="分区放大", style="WorkbenchPrimary.TMenubutton", width=7)
        regions = tk.Menu(self.region_button, tearoff=False)
        for key,title in (("input","直流输入与电池"),("output","逆变与交流端"),("ports","采样与检测"),
                          ("main","主 MCU"),("aux","辅 MCU")):
            regions.add_command(label=title, command=lambda name=key:self.canvas.focus_region(name))
        self.region_button.configure(menu=regions)
        self.region_button.pack(side="right", padx=5)
        self.canvas.pack(fill="both", expand=True)
        side = ttk.Frame(panes, style="SystemCard.TFrame", width=285)
        panes.add(side, weight=1)
        side.pack_propagate(False)
        shortcuts = ttk.Frame(side,style="SystemCard.TFrame")
        shortcuts.pack(fill="x",padx=12,pady=(10,0))
        shortcuts.columnconfigure((0,1),weight=1,uniform="tool")

        def shortcut(index, title, command):
            button=ttk.Button(shortcuts,text=title,command=command,width=1,
                              style="SystemMini.TButton" if index else "SystemPrimary.TButton")
            button.grid(row=index//2,column=index%2,sticky="nsew",padx=2,pady=2)
            return button
        shortcut(0,"主功率计算",self.open_power)
        self.review_entry=shortcut(1,"工况联检  F8",self.open_review)
        shortcut(2,"主辅 MCU IO",self.open_mcu)
        self.scan_entry=shortcut(3,"ADC 扫描  F7",self.open_scan)
        self.chain_entry=shortcut(4,"逆变过流保护",self.open_current_chain)
        self.digital_entry=shortcut(5,"数字控制  F9",self.open_digital)
        self.prototype_entry=shortcut(6,"虚拟样机  F5",self.open_prototype)
        self.joint_entry=shortcut(7,"联合仿真  F6",self.open_joint)
        self._build_point_list(side)

    def _build_point_list(self, side):
        self.point_heading = tk.Label(side, bg=theme.CARD, fg=theme.INK, font=theme.font(16, True), anchor="w")
        self.point_heading.pack(fill="x", padx=15, pady=(9, 5))
        search = ttk.Frame(side, style="SystemCard.TFrame")
        search.pack(fill="x", padx=15, pady=(0, 7))
        tk.Label(search, text="Ctrl+F", bg=theme.CARD, fg=theme.MUTED, font=theme.font(12)).pack(side="left", padx=(0, 6))
        self.point_query = tk.StringVar()
        entry = ttk.Entry(search, textvariable=self.point_query, style="System.TEntry", font=theme.font(13), width=1)
        entry.pack(side="left", fill="x", expand=True)
        self.point_entry = entry
        entry.bind("<Return>", self._open_selected_point)
        entry.bind("<Down>", lambda _e:self.point_tree.focus_set())
        entry.bind("<Escape>", lambda _e: self.point_query.set(""))
        self.point_query.trace_add("write", lambda *_: self._refresh_point_list())

        holder = ttk.Frame(side, style="SystemCard.TFrame")
        holder.pack(fill="both", expand=True, padx=12)
        self.point_tree = ttk.Treeview(holder, show="tree", selectmode="browse", height=1)
        self.point_tree.column("#0", width=210, minwidth=130)
        for kind, color in theme.FLOW_COLORS.items():
            self.point_tree.tag_configure(kind, foreground=color)
        scroll = ttk.Scrollbar(holder, orient="vertical", command=self.point_tree.yview)
        self.point_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.point_tree.pack(side="left", fill="both", expand=True)
        self.point_tree.bind("<<TreeviewSelect>>", self._point_selected)
        self.point_tree.bind("<Double-1>", self._open_selected_point)
        self.point_tree.bind("<Return>", self._open_selected_point)

        self.point_detail = tk.Label(side, bg=theme.CARD, fg=theme.MUTED, font=theme.font(12),
                                     anchor="w", justify="left", wraplength=224)
        self.point_detail.pack(fill="x", padx=15, pady=(6, 3))
        side.bind("<Configure>", lambda e: self.point_detail.configure(wraplength=max(125, e.width - 33)))
        self.point_open = ttk.Button(side, text="打开采样电路", style="SystemPrimary.TButton",
                                     command=self._open_selected_point)
        self.point_open.pack(fill="x", padx=15, pady=(1, 7))

    def _refresh_point_list(self):
        topology = self.data["topology"]
        query = self.point_query.get().strip().casefold()
        index_key = topology, query
        if self._point_index_key == index_key:
            self._point_selected()
            return
        self._point_index_key = index_key
        points = project.sampling_points(topology)
        selected = self.point_tree.selection()
        self.point_tree.delete(*self.point_tree.get_children())
        parents, found = {}, []
        for route, point in points.items():
            if not matches(point_text(route,point,self._mcu_rows.get(route,{})),query):
                continue
            found.append(route)
            if point.group not in parents:
                parents[point.group] = self.point_tree.insert("", "end", text=point.group, open=True)
            self.point_tree.insert(parents[point.group], "end", iid=route,
                                   text=f"{point.code}  {point.name}", tags=(point.kind,))
        self.point_heading.configure(text=f"采样测点   {len(found)} / {len(points)}" if query else f"采样测点   {len(points)}")
        previous = selected[0] if selected and selected[0] in found else None
        choice = next((r for r in found if points[r].code.casefold() == query), previous or (found[0] if query and found else None))
        if choice:
            self.point_tree.selection_set(choice)
            self.point_tree.focus(choice)
            self.point_tree.see(choice)
        self._point_selected()

    def _point_selected(self, _event=None):
        selected = self.point_tree.selection()
        route = selected[0] if selected else None
        self.canvas.select_route(route)
        self._inspect_point(route)
        self.point_open.configure(state="normal" if route in project.sampling_points(self.data["topology"]) else "disabled")

    def _inspect_point(self, route):
        points = project.sampling_points(self.data["topology"])
        point = points.get(route)
        destination = self._mcu_rows.get(route) if point else None
        info = f"{point.code}  {point.name}\n{point.nodes}" if point else (
            "无匹配测点，按 Esc 清空搜索。" if not self.point_tree.get_children() else "按名称、编号或 MCU 引脚查找。")
        if destination:
            if destination["status"] == "ok":
                info += f"\n→ {mcu.ROLES[destination['role']]} · {destination['chip']} · {destination['pin']}"
            else:
                info += f"\n→ {destination['detail']}"
        if point:
            if route not in self._point_cache:
                record = self.data["channels"][route]
                try:
                    result = calculate(point.kind, record["method"], record["values"])
                    metrics = {row["label"]: row for row in result["metrics"]}
                    row = next((metrics[k] for k in ("未校准输入折算误差上界", "两状态读数的误差上界",
                                                      "采样链 -3 dB 截止频率") if k in metrics), result["metrics"][0])
                    self._point_cache[route] = f"{row['label']}  {report.display(row['value'])} {row['unit']}"
                except (ArithmeticError, ValueError):
                    self._point_cache[route] = "该测点需要复核输入。"
            info += "\n" + self._point_cache[route]
        self.point_detail.configure(text=info)

    def _open_selected_point(self, _event=None):
        selected = self.point_tree.selection()
        if selected and selected[0] in project.sampling_points(self.data["topology"]):
            self.open_channel(selected[0])

    def _fit_fonts(self, event):
        if event.widget is self.root:
            self.root.pcs_fonts.resize(self.font_size, event.width)

    def size_picker(self, parent):
        picker = ttk.Combobox(parent, textvariable=self.font_choice, values=display.SIZES,
                              width=3, font=display.screen_font(parent, compact=True), state="readonly")
        picker.bind("<<ComboboxSelected>>", lambda _e: self._apply_font(int(self.font_choice.get())))
        return picker

    def _adjust_font(self, change):
        return self._apply_font(max(display.SIZES[0], min(display.SIZES[-1], self.font_size + change)))

    def _apply_font(self, size):
        if size == self.font_size:
            return "break"
        self.font_size = size
        self.font_choice.set(str(size))
        self.root.pcs_fonts.resize(size, self.root.winfo_width())
        theme.apply(self.root, size)
        self.name_entry.configure(font=theme.font(min(size, 16)))
        if self.kind == "bench":
            self.editor.resize_text()
        elif isinstance(getattr(self.editor, "circuit", None), CircuitCanvas):
            self.editor.circuit._redraw_later()
        try:
            display.save_size(self.font_path, size)
            self.status.set(f"界面字号 {size} px　·　Ctrl + 加号 / 减号调整，Ctrl + 0 恢复默认。")
        except OSError:
            self.status.set(f"界面字号 {size} px。本次已生效，无法保存到本机。")
        return "break"

    def _rename(self):
        t = self.name.get().strip()
        if not t or len(t) > 120:
            self.name.set(self.data["title"])
            return
        self.data["title"] = t
        self._update_dirty()

    def _update_dirty(self):
        changed = self.history.record(self.data)
        for i, (title, stack) in enumerate((("撤销", self.history.past), ("重做", self.history.future))):
            self.edit_menu.entryconfigure(i, label=title + (" · "+stack[-1][0] if stack else ""),
                                          state="normal" if stack else "disabled")
        self.save_state.set(f"{self.data['title']}  ·  {'有未保存修改' if self.data != self.saved else (self.path.name if self.path else '工作台')}")
        if changed and self.kind is None:
            self.review_strip.refresh(self.data)

    def restore_project(self, redo=False, event=None):
        if event is not None and isinstance(event.widget,(tk.Text, tk.Entry, ttk.Entry, ttk.Combobox)) and not (
            self.kind=="bench" and isinstance(event.widget,ttk.Combobox) and event.widget.instate(["readonly"])
        ):
            return
        if any(window is not None and window.winfo_exists() for window in
               (getattr(self, key, None) for key in ("_fra_window","_magnetic_window","_c_sil_window","_joint_window","_prototype_window"))):
            self.status.set("请先关闭独立分析窗口，再撤销或重做工程修改。")
            return "break"
        if not self._ready():
            return "break"
        result = self.history.step(redo)
        if not result:
            return "break"
        label, snapshot = result
        previous = self.kind
        restore = self._trial.tick if self._trial and previous=="bench" else None
        view = self.editor.capture_view() if previous == "bench" and self.editor.trial else None
        self._replace(snapshot, restoring=True)
        if previous=="bench":
            self._restore_tick=restore
            bench = self.open_bench()
            if bench is not None:
                bench.pending_view = view
        elif previous in project.sampling_points(snapshot["topology"]):
            self.open_channel(previous)
        elif previous == "power":
            self.open_power()
        elif previous == REVIEW_ROUTE:
            self.open_review()
        self.status.set(f"已{'重做' if redo else '撤销'} · {label}。磁盘文件保留上次保存的版本。")
        return "break"

    def review_filter(self, key):
        self.review_return = {"filter":key, "topology":self.data["topology"]}
        self.open_review()

    def finder(self):
        return Finder(self)

    def focus_query(self, _event=None):
        if self.editor is None:
            entry = self.point_entry
        else:
            entry = getattr(self.editor, "_search", None)
            if not isinstance(entry, ttk.Entry) or not entry.winfo_viewable():
                return self.finder()
        entry.focus_set()
        entry.selection_range(0, "end")
        return "break"

    def _populate_examples(self, menu):
        dual=tk.Menu(menu, tearoff=False)
        menu.add_cascade(label="双 DSP · 整机试验",menu=dual)
        menu.add_separator()
        for index,(label,path,_) in enumerate(EXAMPLES):
            section=dual if path.startswith("双DSP/") else menu
            section.add_command(label=label.removeprefix("双 DSP · "),command=lambda i=index:self.load_example(i))

    def load_example(self,index):
        try:
            data = project.read(example_path(index))
        except (OSError,ValueError,TypeError) as exc:
            messagebox.showerror("示例无法打开", str(exc), parent=self.root)
            return False
        if not self._leave_allowed():
            return False
        self._replace(data)
        self.open_bench()
        self.status.set("示例副本 · "+EXAMPLES[index][2]+"   Ctrl+S 另存为自己的工程。")
        return True

    def _change_power_topology(self, key):
        previous = self.data["topology"]
        if key == previous or self.kind != "power":
            return
        stage = self.editor.active_stage
        self._close_analysis_windows()
        self.editor.destroy()
        self.editor, self.kind = None, None
        project.select_topology(self.data, key)
        if self.digital_return and key not in digital_control.SUPPORTED:
            self.digital_return = False
            self.back_button.configure(text="← 系统架构")
        self._refresh_arch()
        self.open_power(stage)
        self.status.set("已应用主功率拓扑。各耦合与相制组合保留自己的功率参数。")

    def _refresh_arch(self):
        self._point_cache.clear()
        window = getattr(self, "_map_window", None)
        if window is not None and window.winfo_exists():
            window.refresh()
        key = self.data["topology"]
        item = project.TOPS[key]
        values = self.data["power"][key]
        battery = int(values.get("battery_topology", 0))
        switch = int(values.get("switch_device", 0))
        if key in project.SYSTEM_TOPS:
            self.power_configuration.set(f"{item[0]}   ·   {BATTERY_NAMES[battery]}   ·   {SWITCH_NAMES[switch]}")
            self.guide_check.state(["!disabled"])
            self.region_button.state(["!disabled"])
        else:
            self.power_configuration.set(f"{item[0]}   ·   {SWITCH_NAMES[switch]}")
            self.guide_check.state(["disabled"])
            self.region_button.state(["disabled"])
        self.chain_entry.state(["!disabled"] if key in CHAIN_TOPS else ["disabled"])
        self.digital_entry.state(["!disabled"] if key in digital_control.SUPPORTED else ["disabled"])
        self.name.set(self.data["title"])
        self.canvas.select_topology(key)
        circuit.apply_canvas(self.canvas, circuit.from_project(self.data))
        self._refresh_mcu()
        self._point_index_key = None
        self._refresh_point_list()
        self.review_strip.refresh(self.data)
        self._update_dirty()

    def open_channel(self, route):
        topology = self.data["topology"]
        point = project.sampling_points(topology).get(route)
        if point is None:
            raise ValueError("未知采样流。")
        if self.editor is not None:
            if not self._editor_ready():
                return
            self.editor.destroy()
        else:
            self._rename()
        from .editor import ChannelEditor
        if self.point_tree.exists(route):
            self.point_tree.selection_set(route)
        record = self.data["channels"][route]
        self.kind = route
        self.arch.pack_forget()
        self.back_button.pack(side="left", before=self._labels, padx=(0,12))
        self.calc_button.pack(side="left", before=self.export_button, padx=(0,8))
        self.context.set("采样计算")
        io = mcu.inspect_bindings(self.data["mcu"], project.sampling_points(topology))[route]
        measurement = point.nodes
        if io and io["status"] == "ok":
            measurement += f"　→ {mcu.ROLES[io['role']]} · {io['chip']} · {io['pin']}"
        self.editor = ChannelEditor(self.body, point.kind, record["method"], dict(record["values"]),
                                    title=point.name, measurement=measurement, allowed_methods=point.methods,
                                    method_defaults=lambda method: project.point_defaults(topology, route, method),
                                    on_back=self.go_back, on_change=self._changed_channel)
        self.editor.pack(fill="both",expand=True)
        self._chain_shortcut(route == IINV_POINT)
        self.status.set(f"{point.name} · {METHODS[point.kind][record['method']]['title']}")

    def _architecture_probe(self,key,add=False,ctrl=False):
        self.open_switching()
        if self.kind=="power":
            self.editor._power_views.probes.pick(key,False,ctrl)

    def open_network_lab(self):
        from .network_view import NetworkLab
        if not self._ready():
            return
        if self.kind=="bench":
            self.editor.pause()
        panel=getattr(self,"network_lab",None)
        if panel is None or not panel.winfo_exists():
            panel=self.network_lab=NetworkLab(self)
        panel.deiconify()
        panel.lift()
        return panel

    def open_network(self, signal=None):
        from .circuit_view import NetworkWindow
        if not self._ready():
            return
        if self.kind == "bench" and self.editor.calculating:
            self.status.set("整机正在计算，完成后即可查看接线。")
            return
        try:
            return NetworkWindow(self, signal)
        except (ArithmeticError, ValueError) as exc:
            messagebox.showerror("检查电路", str(exc), parent=self.root)

    def open_dsp(self):
        bench = self.open_bench()
        if bench:
            if bench.pending is not None:
                bench.after_cancel(bench.pending)
                bench.initial()
            return bench.studio()

    def open_bench(self):
        """Only the reference PCS has a complete C plant."""
        from .bench_logic import supported
        if self.kind=="bench":
            return self.editor
        if not self._ready():
            return
        if not supported(self.data):
            self.open_switching()
            self.status.set("当前拓扑使用开关波形。整机模型支持直流耦合、单相 HERIC 和同步 Buck/Boost。")
            return
        from .bench_view import LogicBench
        if self.editor is not None:
            self.editor.destroy()
        self.arch.pack_forget()
        self.back_button.pack_forget()
        self.calc_button.pack_forget()
        self._chain_shortcut(False)
        self.scan_return,self.review_return,self.digital_return=None,None,False
        self.back_button.configure(text="← 系统架构")
        self.context.set("PCS 实验台")
        self.kind="bench"
        self.editor=LogicBench(self)
        self.editor.pack(fill="both",expand=True)
        self.status.set("正在读取工程并运行整机试验…")
        return self.editor

    def open_switching(self):
        """Separate steady-state power study with its own high-speed window."""
        self.open_power()
        if self.kind!="power":
            return
        ed=self.editor
        ed.tabs.select(ed._circuit_page)
        self.context.set("开关波形 · 独立工况")
        if not ed._inputs_hidden:
            ed._toggle_inputs()
        views=ed._power_views
        if ed.kind not in ("pv","battery"):
            views.select_scope("bridge")
        self.status.set("独立开关工况，与整机记录分开。单击测波形　·　Shift 叠加　·　Ctrl 两点做差　·　仿真台返回整机游标")

    def open_power(self, stage=None):
        if self.editor is not None:
            if self.kind == "power":
                self.editor.focus_stage(stage)
                return
            if not self._editor_ready():
                return
            self.editor.destroy()
        else:
            self._rename()
        from .power_editor import PowerEditor
        key = self.data["topology"]
        self.kind = "power"
        self.arch.pack_forget()
        self.back_button.pack(side="left", before=self._labels, padx=(0,12))
        self.calc_button.pack(side="left", before=self.export_button, padx=(0,8))
        self.context.set("主功率计算")
        self.editor = PowerEditor(self.body, key, dict(self.data["power"][key]), on_change=self._changed_power,
                                  on_topology_change=self._change_power_topology,
                                  on_export_spice=self.export_power_spice)
        self.editor.pack(fill="both",expand=True)
        head=self.editor.input_toggle.master
        self.bench_control=ttk.Button(head,text="控制器  F9",style="SystemMini.TButton",command=self.open_digital)
        self.bench_control.pack(side="left",padx=3)
        self.editor.focus_stage(stage)
        self._chain_shortcut(True)
        self.status.set("左侧填写端口与器件参数，右侧查看功率平衡、纹波、应力及损耗。")

    def open_review(self):
        if self.kind == REVIEW_ROUTE:
            return
        if not self._ready():
            return
        if self.editor is not None:
            self.editor.destroy()
        from .operating_review_view import OperatingReview
        self.scan_return = None
        self.arch.pack_forget()
        self.kind = REVIEW_ROUTE
        self.context.set(REVIEW_TITLE)
        self.back_button.configure(text="← 系统架构")
        self.back_button.pack(side="left", before=self._labels, padx=(0, 12))
        self.calc_button.pack_forget()
        self._chain_shortcut(False)
        self.editor = OperatingReview(self.body, self.data, state=self.review_return or {},
                                      on_open=self._edit_from_review, on_change=self._update_dirty)
        self.review_return = None
        self.editor.pack(fill="both", expand=True)
        self.status.set("选择测点查看范围、数据来源和判据。双击打开电路，修改后返回联检可直接复算。")

    def _edit_from_review(self, target, state):
        self.review_return = state
        route = state["route"]
        if target == "power":
            self.open_power()
        elif target == "scan":
            self.open_scan()
        elif target == "mcu":
            binding = self.data["mcu"]["bindings"].get(route)
            self.open_mcu(binding["role"] if binding else None)
            self.editor.focus_route(route)
        else:
            self.open_channel(route)
            if target == "aperture" and self.kind == route:
                trial = state["trial_us"]
                self.editor._vars["adc_acq_us"].set(str(trial))
                self.editor.preview()
                self.editor.focus_parameter("adc_acq_us")
                self.editor.tabs.select(self.editor.comparison_page)
                self.status.set(f"首样试配 {trial:.6g} µs，按 F7 时钟向上取 {state['cycles']} 拍。"
                                "采用后请在 F7 核对附加源阻、换路回充与帧余量。")
        self.back_button.configure(text="← 返回联检")

    def go_back(self):
        if self.scan_return is not None:
            self.open_scan(self.scan_return)
            return self.kind == adc_scan.ROUTE
        if self.review_return is not None:
            self.open_review()
            return self.kind == REVIEW_ROUTE
        if self.digital_return:
            self.open_digital()
            return self.kind == digital_control.ROUTE
        return self.back_to_architecture()

    def open_digital(self):
        if self.kind == digital_control.ROUTE:
            return self.editor.run()
        key = self.data["topology"]
        if key not in digital_control.SUPPORTED:
            self.status.set("控制器试验台需要单相 HERIC。可在主功率计算中切换相制。")
            return
        if not self._ready():
            return
        if self.editor is not None:
            self.editor.destroy()
        from .digital_view import DigitalControllerView
        self.scan_return, self.review_return, self.digital_return = None, None, False
        self.kind = digital_control.ROUTE
        self.arch.pack_forget()
        self.context.set(digital_control.TITLE)
        self.back_button.configure(text="← 系统架构")
        self.back_button.pack(side="left", before=self._labels, padx=(0, 12))
        self.calc_button.pack_forget()
        self._chain_shortcut(False)
        self.editor = DigitalControllerView(self.body, self.data, on_change=self._changed_digital, on_open=self._edit_from_digital)
        self.editor.pack(fill="both", expand=True)
        self.status.set("从 ADC 码跟踪到 PWM 生效沿。可通过导出报告保存配置、闭环结果和逐次中断记录。")

    def _changed_digital(self, settings):
        self.data[digital_control.ROUTE][self.data["topology"]] = dict(settings)
        self._update_dirty()

    def _edit_from_digital(self, target):
        if target == "c_sil":
            return self.open_c_sil()
        if target == "fra":
            return self.open_fra()
        if not self._ready():
            return
        self.digital_return = True
        if target == "scan":
            binding = self.data["mcu"]["bindings"].get(IINV_POINT)
            self.open_scan({"role": binding["role"] if binding else "main", "route": IINV_POINT})
        elif target == "power":
            self.open_power("grid")
        else:
            self.open_channel(IINV_POINT)
        self.back_button.configure(text="← 返回控制器")

    def open_prototype(self):
        window = getattr(self, "_prototype_window", None)
        if window is not None and window.winfo_exists():
            window.lift()
            return window
        if not self._ready():
            return
        from .prototype_view import PrototypeWindow
        previous = self._trial if self._trial and self._trial.matches(self.data) else None
        self._prototype_window = PrototypeWindow(self.root, self.data, self._update_dirty,
                                                initial_trial=previous,on_return=self._return_trial)
        return self._prototype_window

    def _return_trial(self,trial):
        if trial.matches(self.data):
            self._trial=trial
            if self.kind=="bench" and self.editor.winfo_exists():
                self.editor.show(trial)

    def open_joint(self):
        window = getattr(self, "_joint_window", None)
        if window is not None and window.winfo_exists():
            window.lift()
            return window
        if not self._ready():
            return
        from .joint_view import JointWindow
        def apply(cfg):
            if self.kind == digital_control.ROUTE and not self.editor.ready():
                raise ValueError("请先在 F9 采用或撤销候选输入。")
            self._changed_digital(cfg)
            if self.kind == digital_control.ROUTE:
                self.editor.set_applied(cfg)
        self._joint_window = JointWindow(self.root, self.data, self._update_dirty, apply)
        return self._joint_window

    def open_c_sil(self):
        if self.data["topology"] not in digital_control.SUPPORTED:
            self.status.set("C 在环试验台支持直流或交流耦合的单相 HERIC。可在主功率计算中切换相制。")
            return
        if not self._ready():
            return
        window = getattr(self,"_c_sil_window",None)
        if window is not None and window.winfo_exists():
            window.lift()
            return window
        from .controller_sil_view import SilWindow
        self._c_sil_window = SilWindow(self.root,self.data,self._update_dirty)
        return self._c_sil_window

    def open_fra(self):
        window = getattr(self,"_fra_window",None)
        if window is not None and window.winfo_exists():
            window.lift()
            return window
        if not self._ready(): return
        from .frequency_view import FrequencyWindow
        def apply(cfg):
            if self.kind == digital_control.ROUTE and not self.editor.ready():
                raise ValueError("F9 有候选输入。请先在 F9 采用或撤销，再回写扫频增益。")
            self._changed_digital(cfg)
            if self.kind == digital_control.ROUTE:
                self.editor.set_applied(cfg)
        self._fra_window = FrequencyWindow(self.root,self.data,self._update_dirty,apply)
        return self._fra_window

    def open_magnetics(self):
        window = getattr(self,"_magnetic_window",None)
        if window is not None and window.winfo_exists():
            window.lift()
            return window
        if not self._ready(): return
        if not magnetic_fit.targets(self.data):
            self.status.set("磁件回填适用于直流或交流耦合 PCS，请在主功率计算选择工程拓扑。")
            return
        from .magnetic_view import MagneticWindow
        def apply(key,updated):
            if self.kind == "power":
                var=self.editor._vars[key]
                previous=var.get()
                var.set(str(updated[key]))
                if not self.editor.commit():
                    var.set(previous)
                    raise ValueError("主功率页未能应用该电感，请复核其余输入。")
            else:
                self._changed_power(updated)
                if self.kind == digital_control.ROUTE: self.editor.run()
        self._magnetic_window = MagneticWindow(self.root,self.data,self._update_dirty,apply)
        return self._magnetic_window

    def open_scan(self, state=None):
        if self.kind == adc_scan.ROUTE or not self._ready():
            return
        from .adc_scan_view import ScanView
        if state is None:
            if self.kind == REVIEW_ROUTE:
                self.review_return = self.editor.state_snapshot()
                route = self.review_return.get("route")
                binding = self.data["mcu"]["bindings"].get(route)
                state = {"role": binding["role"] if binding else "main", "route": route or ""}
            elif self.kind == "mcu":
                state = {"role": self.editor.role}
            elif self.kind in project.sampling_points(self.data["topology"]):
                binding = self.data["mcu"]["bindings"].get(self.kind)
                state = {"role": binding["role"] if binding else "main", "route": self.kind}
        if self.editor is not None:
            self.editor.destroy()
        self.scan_return = None
        self.kind = adc_scan.ROUTE
        self.arch.pack_forget()
        self.context.set(adc_scan.TITLE)
        self.back_button.configure(text="← 返回联检" if self.review_return is not None else
                                   "← 返回控制器" if self.digital_return else "← 系统架构")
        self.back_button.pack(side="left", before=self._labels, padx=(0, 12))
        self.calc_button.pack_forget()
        self._chain_shortcut(False)
        self.editor = ScanView(self.body, self.data, state=state, on_change=self._update_dirty,
                               on_open=self._edit_from_scan, on_help=self.help, on_status=self.status.set)
        self.editor.pack(fill="both", expand=True)
        self.status.set("双击通道可预览采集窗和虚采的影响。点时间轴上的采集段可定位到对应测点。")

    def _edit_from_scan(self, target, state):
        self.scan_return = state
        if target == "mcu":
            self.open_mcu(state["role"])
            self.editor.focus_route(state["route"])
        else:
            self.open_channel(state["route"])
            self.editor.focus_parameter("adc_acq_us")
        self.back_button.configure(text="← 返回扫描时序")

    def _chain_shortcut(self, visible):
        if visible and self.data["topology"] in CHAIN_TOPS:
            self.chain_shortcut.pack(side="left", before=self.export_button, padx=(0, 8))
        else:
            self.chain_shortcut.pack_forget()

    def open_current_chain(self):
        if self.kind == CHAIN_ROUTE:
            return
        key = self.data["topology"]
        if key not in CHAIN_TOPS:
            self.status.set("使用主功率计算中的单相 HERIC 拓扑打开逆变电流与过流保护。")
            return
        if self.editor is not None:
            if not self._editor_ready():
                return
            self.editor.destroy()
        else:
            self._rename()
        from .current_chain_editor import CurrentChainEditor

        self.kind = CHAIN_ROUTE
        self.arch.pack_forget()
        self.back_button.pack(side="left", before=self._labels, padx=(0, 12))
        self.calc_button.pack(side="left", before=self.export_button, padx=(0, 8))
        self._chain_shortcut(False)
        self.context.set("逆变电流链路")
        self.editor = CurrentChainEditor(self.body, self.data, on_change=self._changed_chain,
                                         on_apply_cap=self._apply_chain_cap,
                                         routes={"sampling": lambda: self.open_channel(IINV_POINT),
                                                 "power": lambda: self.open_power("grid"),
                                                 "mcu": self.open_mcu})
        self.editor.pack(fill="both", expand=True)
        self.status.set(f"{CHAIN_TITLE} · IINV 桥侧电流 · PWM 同步采样")

    def _changed_chain(self, settings):
        self.data[CHAIN_ROUTE][self.data["topology"]] = dict(settings)
        self._update_dirty()

    def _apply_chain_cap(self, capacitance):
        self.data["channels"][IINV_POINT]["values"]["feedback_cap_nf"] = capacitance
        self._update_dirty()

    def _changed_power(self, values):
        key = self.data["topology"]
        self.data["power"][key] = dict(values)
        self._update_dirty()

    def _refresh_mcu(self):
        points = project.sampling_points(self.data["topology"])
        config = self.data["mcu"]
        self._mcu_rows = mcu.inspect_bindings(config, points)
        layout = []
        for role, title in mcu.ROLES.items():
            device = config["devices"][role]
            entries = []
            for route, point in points.items():
                row = self._mcu_rows[route]
                if (row["role"] or "main") == role:
                    entries.append({"route": route, "kind": point.kind, "code": point.code,
                                    "ready": row["status"] == "ok",
                                    "pin": row["pin"] or "待分配"})
            ready = sum(item["ready"] for item in entries)
            layout.append({"role": role, "title": title, "caption": device["name"],
                           "usage": f"{ready}/{len(entries)} 已配 · {len(device['pins'])} 引脚", "rows": entries})
        self.canvas.set_mcu_layout(tuple(layout))

    def open_mcu(self, role=None):
        if self.kind == "mcu":
            if role is not None:
                self.editor.select_role(role)
            return
        if self.editor is not None:
            if not self._editor_ready():
                return
            self.editor.destroy()
        else:
            self._rename()
        from .mcu_editor import McuEditor

        self.kind = "mcu"
        self.arch.pack_forget()
        self.calc_button.pack_forget()
        self._chain_shortcut(False)
        self.back_button.pack(side="left", before=self._labels, padx=(0, 12))
        self.context.set("主辅 MCU IO 配置")
        self.editor = McuEditor(self.body, self.data["mcu"], project.sampling_points(self.data["topology"]),
                                on_change=self._changed_mcu, role=role, on_scan=self.open_scan,
                                on_controller=self.open_digital if self.data["topology"] in digital_control.SUPPORTED else None)
        self.editor.pack(fill="both", expand=True)
        self.status.set("可定义器件与引脚，将每个采样保护信号分配给主 MCU 或辅 MCU。")

    def _changed_mcu(self, config):
        self.data["mcu"] = config
        self._update_dirty()

    def _changed_channel(self, method, values):
        if self.kind is None:
            return
        record = self.data["channels"][self.kind]
        if record["method"] == method and record["values"] == values:
            return
        current = {"method":method,"values":dict(values)}
        for name,info in OP_AMPS.items():
            keys = [key for key in info["values"] if key in values]
            if keys and all(values[key] == info["values"][key] for key in keys):
                current["device"] = name
                break
        self.data["channels"][self.kind] = current
        self._update_dirty()

    def recalculate(self):
        if self.editor is not None:
            return self.editor.preview() if self.kind in project.sampling_points(self.data["topology"]) else self.editor.commit()
        return True

    def back_to_architecture(self):
        if self.editor is None:
            return True
        if not self._editor_ready():
            return False
        self.editor.destroy()
        self.editor,self.kind=None,None
        self.review_return = None
        self.scan_return = None
        self.digital_return = False
        self.back_button.configure(text="← 系统架构")
        self.back_button.pack_forget()
        self.calc_button.pack_forget()
        self._chain_shortcut(False)
        self.context.set(APP_NAME)
        self.arch.pack(fill="both",expand=True)
        self._refresh_arch()
        self.status.set("已回到架构。可继续打开其他采样流。")
        return True

    def _editor_ready(self):
        ready = getattr(self.editor, "ready", self.editor.commit)
        return ready()

    def _ready(self):
        self._rename()
        return self.editor is None or self._editor_ready()

    def save(self, save_as=False):
        if not self._ready():
            return False
        return self._save_applied(save_as)

    def _save_applied(self, save_as=False):
        path = self.path
        if path is None or save_as:
            chosen = filedialog.asksaveasfilename(parent=self.root,title="保存采样工程",defaultextension=".json",
                                                  initialfile=self.data["title"]+".json",filetypes=[("采样工程","*.json")])
            if not chosen:
                return False
            path = Path(chosen)
        try:
            project.write(path,self.data)
        except (OSError,ValueError) as exc:
            messagebox.showerror("保存失败",str(exc),parent=self.root)
            return False
        self.path,self.saved=path,deepcopy(self.data)
        self.status.set(f"已保存工程 {path}")
        self._update_dirty()
        return True

    def _leave_allowed(self):
        if not self._ready() and not messagebox.askyesno(
                "参数尚未应用","放弃尚未采用的输入并继续？",parent=self.root):
            return False
        if self.saved == self.data:
            return True
        response=messagebox.askyesnocancel("保存工程","保存当前工程的修改？",parent=self.root)
        return response is False or (response is True and self._save_applied())

    def _close_analysis_windows(self):
        for key in ("_fra_window", "_magnetic_window", "_c_sil_window", "_joint_window", "_prototype_window"):
            window = getattr(self, key, None)
            if window is not None and window.winfo_exists():
                window.destroy()

    def _replace(self,new,path=None, *, restoring=False):
        self._close_analysis_windows()
        self._trial = None
        self._restore_tick = None
        if not restoring:
            self.__dict__.pop("_bench_keys",None)
        self.review_return = None
        self.scan_return = None
        self.digital_return = False
        self.back_button.configure(text="← 系统架构")
        if self.editor is not None:
            self.editor.destroy()
            self.editor,self.kind=None,None
            self.back_button.pack_forget()
            self.calc_button.pack_forget()
            self._chain_shortcut(False)
            self.arch.pack(fill="both",expand=True)
        self.data = new
        if not restoring:
            self.history = ProjectHistory(new)
            self.saved,self.path=deepcopy(new),path
            self.point_query.set("")
            self.point_tree.selection_remove(*self.point_tree.selection())
        self._spice_routes.clear()
        self.context.set(APP_NAME)
        self._refresh_arch()
        self.canvas.fit()

    def new(self, topology=project.DEFAULT_TOPOLOGY):
        if self._leave_allowed():
            self._replace(lab_demo(topology))
            self.open_bench()
            self.status.set("已打开示例工程。可编辑后另存为自己的工程。")

    def open_file(self):
        if not self._leave_allowed():
            return
        path=filedialog.askopenfilename(parent=self.root,title="打开采样工程",filetypes=[("采样工程","*.json"),("所有文件","*")])
        if not path:
            return
        try:
            data=project.read(path)
        except (OSError,ValueError,TypeError) as exc:
            messagebox.showerror("打开失败",str(exc),parent=self.root)
            return
        self._replace(data,Path(path))
        self.open_bench()
        self.status.set(f"已打开 {path}")

    def export(self,suffix,whole=False):
        if not self._ready():
            return
        name = "Word" if suffix==".docx" else "Excel"
        chosen=filedialog.asksaveasfilename(parent=self.root,title=f"导出 {name} 报告",defaultextension=suffix,
                                              initialfile=self.data["title"]+suffix,filetypes=[(name,"*"+suffix)])
        if not chosen:
            return
        try:
            report.write(self.data,chosen,None if whole or not self.kind or self.kind=="bench" else (self.kind,))
        except (OSError,ValueError) as exc:
            messagebox.showerror("导出失败",str(exc),parent=self.root)
            return
        self.status.set(f"已导出 {chosen}")

    def export_power_spice(self, *, joint=False):
        if self.kind not in ("power","bench") or not self._ready():
            return False
        from .ltspice_plots import is_generated_plot
        from .power_spice import DRAWING_FORMAT, PORTABLE_FORMAT, write_project

        topology = self.data["topology"]
        routes = None
        if joint:
            from .spice_dialog import SamplingExportDialog
            picker = SamplingExportDialog(self.root, self.data, self._spice_routes.get(topology))
            self.root.wait_window(picker)
            routes = picker.result
            if not routes:
                return False
        layout = tk.StringVar(self.root, value=DRAWING_FORMAT)
        chosen = filedialog.asksaveasfilename(
            parent=self.root, title="导出功率与采样联合仿真" if joint else "导出 LTspice 纯功率原理图",
            defaultextension=".asc", initialfile=f"PCS_{topology}{'_sampling' if joint else ''}.asc", typevariable=layout,
            filetypes=[(DRAWING_FORMAT, "*.asc"), (PORTABLE_FORMAT, "*.asc")],
        )
        if not chosen:
            return False
        try:
            external = layout.get() != PORTABLE_FORMAT
            preset = Path(chosen).with_suffix(".plt")
            custom_plot = preset.is_file() and not is_generated_plot(preset.read_bytes())
            exported = write_project(self.data, chosen, routes=routes, external=external)
        except (OSError, ValueError, ArithmeticError) as error:
            messagebox.showerror("LTspice 导出失败", str(error), parent=self.root)
            return False
        files = "，配套 INC 模型在同一目录" if external else "，模型已内嵌"
        if joint:
            self._spice_routes[topology] = routes
        waves = "保留已有的自定义 PLT" if custom_plot else "Run 自动显示预选波形"
        mode = f"联合仿真（{len(routes)} 路采样）" if joint else "纯功率仿真"
        self.status.set(f"已导出{mode} {exported.name}{files}。图纸左侧列出关键模型，{waves}。")
        return True

    def preview_device(self, name=None):
        if self.kind not in project.sampling_points(self.data["topology"]) or self.editor is None:
            self.status.set("先打开一个采样通道，再比较候选方案。")
            return False
        if name is None:
            self.editor.tabs.select(self.editor.comparison_page)
            return self.editor.preview()
        return self.editor.preview_device(name)

    def apply_device(self, name):
        return self.preview_device(name) and self.editor.commit()

    def help(self):
        from .manual import MANUAL_TITLE, ManualPane

        if self.kind == digital_control.ROUTE:
            self.editor.tabs.select(2)
            return self.editor.details
        if self.kind in project.sampling_points(self.data["topology"]) and self.editor is not None:
            return self.editor.open_manual()
        if self._manual_window is not None and self._manual_window.winfo_exists():
            self._manual_window.lift()
            if self.kind == adc_scan.ROUTE:
                self._manual_window.pane.goto("adc-scan")
            return self._manual_window.pane
        window = self._manual_window = tk.Toplevel(self.root)
        window.title(MANUAL_TITLE)
        window.transient(self.root)
        window.geometry(f"{min(1070, self.root.winfo_screenwidth()-64)}x"
                        f"{min(830, self.root.winfo_screenheight()-110)}")
        window.minsize(590, 430)
        window.pane = ManualPane(window)
        window.pane.pack(fill="both", expand=True)
        if self.kind == adc_scan.ROUTE:
            window.pane.goto("adc-scan")
        return window.pane

    def open_handbook(self):
        """Use the system browser for the interactive, self-contained book."""
        import webbrowser

        path = Path(__file__).resolve().with_name("assets") / "help" / "handbook.html"
        try:
            if path.is_file() and webbrowser.open(path.as_uri()):
                return True
        except (OSError, webbrowser.Error):
            pass
        messagebox.showerror("工程手册", f"未能启动浏览器，请检查并手动打开文件。\n{path}", parent=self.root)
        return False

    def tutorial(self):
        return self._book("tutorial")

    def architecture_book(self):
        return self._book("architecture")

    def show_map(self, view=None):
        from .architecture_view import ArchitectureWindow
        window = getattr(self, "_map_window", None)
        if window is None or not window.winfo_exists():
            window = self._map_window = ArchitectureWindow(self, view or "flow")
        else:
            window.deiconify()
            window.lift()
            if view:
                window.show(view)
            else:
                window.refresh()
            window.canvas.focus_set()
        return window

    def _book(self, key):
        from .manual import GuideWindow
        window = getattr(self, "_guide_window", None)
        if window is None or not window.winfo_exists():
            window = self._guide_window = GuideWindow(self, key)
        else:
            window.show(key)
            window.deiconify()
            window.lift()
        return window

    def open_release_history(self):
        from .release_view import ReleaseWindow
        window = getattr(self, "_release_window", None)
        if window is None or not window.winfo_exists():
            self._release_window = ReleaseWindow(self.root)
        else:
            window.deiconify()
            window.lift()
        return self._release_window

    def workspace_help(self):
        win=tk.Toplevel(self.root)
        win.title("工作台与主功率说明")
        win.geometry("840x680")
        outer=ttk.Frame(win,padding=13)
        outer.pack(fill="both",expand=True)
        content=tk.Text(outer,wrap="word",bg=theme.CARD,fg=theme.INK,relief="flat",padx=18,pady=12,font=theme.font(14))
        scroll=ttk.Scrollbar(outer,orient="vertical",command=content.yview)
        scroll.pack(side="right",fill="y")
        content.pack(side="left",fill="both",expand=True)
        content.configure(yscrollcommand=scroll.set)
        content.tag_configure("head",font=theme.font(17,True),foreground=theme.BLUE,spacing1=12,spacing3=6)
        content.tag_configure("body",spacing2=4,spacing3=9)
        def section(title,text):
            content.insert("end",title+"\n","head")
            content.insert("end",text+"\n\n","body")
        section("从整机到测点","在架构画布选择功率拓扑。点击器件可打开主功率计算。点击颜色虚线或右侧采样流可打开相应采样电路。左侧填写物理参数和工程限值。")
        section("主功率计算","以端口功率、母线、PWM 和有效阻容计算稳态点、伏秒纹波、器件应力和损耗。单相拓扑给出 LCL 和母线 2f 储能，结果页标明连续导通、阻抗及热模型适用条件。")
        section(REVIEW_TITLE, "按 F8 将当前功率工况、测点量程、保护动作码与实际分配的 MCU 对齐。选中测点可录入正常工况边界及来源，或跳至电路与引脚。")
        section(digital_control.TITLE, "按 F9 打开单相 HERIC 电流环，修改 ISR 耗时、控制算法和 PWM 装载沿，比较真实采样时序对给定跟踪的影响。")
        section(frequency_response.TITLE, "按 F10 导入扫频、检查全部交越点。可用已知旧控制器还原对象，或用本工程 LCL 对照 F9 候选增益。")
        section(magnetic_fit.TITLE, "按 F11 导入阻抗实部和虚部，选定温度、直流偏置和拟合频段。可用留出频点检验误差、回填电感并导出 LTspice 子电路。")
        section("电压与电流","基础分压比 k = R下 / (R上 + R下)。差分电路通过两路阻抗配比重建差模，并预算电阻比差与共模耦合。分流器按 V = I·R 与 P = I²·R 检查灵敏度和损耗。")
        section("温度","NTC 按指定 R25 与 β 计算电阻曲线，温度用绝对温标代入。PT100 按温度特性和励磁计算电压。接线电阻、自热和转换端点按当前方法分别列在结果页。")
        section("滤波与保护","一阶极点 f = 1/(2πRC)，噪声带宽和阈值延迟取实际链路。ADC 孔径、数字或硬件延时、容差叠加及阈值方向在通道说明中可查。")
        section("原厂运放参数","OPA320 与 OPA333 预设只修改数据手册已录入的输入失调、偏置、噪声、GBW 和压摆。摆幅、共模与供电仍按电路条件输入。")
        if self.editor is not None and self._editor_ready() and getattr(self.editor, "result", None):
            for item in self.editor.result["derivation"]:
                section(item["title"], item["text"])
        content.configure(state="disabled")
        content.focus_set()

    def close(self):
        if self._leave_allowed():
            self.root.destroy()
