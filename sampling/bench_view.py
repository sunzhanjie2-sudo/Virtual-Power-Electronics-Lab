"""Single-screen PCS experiment. All readouts use one Trial, never a steady snapshot."""

from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from . import prototype as vp, dsp, signal_catalog as catalog
from .bench_canvas import GREEN, ORANGE
from .loop_map import LoopMap
from . import loop_routes
from .bench_logic import Trial, GROUPS, PAIRS, RELAYS, modified
from .lab_panel import Instrument, Sources, TestJacks
from .instruments import DIVS, Probe, Rack
from .display import screen_font as F
from .theme import BLUE, INK, MUTED

RED = "#b93741"
FILL = "#f2f6fb"
PADS = [
    ("aux_v", "辅源"),
    ("bms", "BMS"),
    ("kpre", "Kpre"),
    ("bat_relay", "Kbat"),
    ("dc_enabled", "BDC"),
    ("grid_good", "电网"),
    ("grid_relay", "Kgrid"),
    ("ac_enabled", "并网"),
    ("fresh", "VBUS"),
    ("trip", "Trip"),
]
EDIT = {
    "pre_a": ("预充支路", ("rpre", "pre_pct", "pre_ms", "relay_ms", "bleed")),
    "bat_relay": ("主接触器", ("relay_ms", "rpre", "pre_pct", "pre_ms")),
    "grid_relay": ("并网接触器", ("relay_ms", "recovery_ms", "ramp_ms")),
    "battery_input": ("电池与电池桥", ("low_v", "dc_i_limit", "boost_ms", "dc_l_uh")),
    "bus_v": ("直流母线", ("bus_v", "bus_cap_uf", "initial", "bleed")),
    "grid_rms": ("并网工况", ("power_w", "grid_v", "grid_hz", "grid_shift", "ramp_ms", "recovery_ms")),
    "lcl": ("LCL 滤波器", ("ac_l1_uh", "ac_l2_uh", "ac_cf_uf", "ac_rd_ohm", "ac_copper_mohm")),
    "pv_w": ("光伏端口", ("pv_power_w", "pv_eta")),
    "aux_v": ("启动与通信", ("aux_ms", "boot_ms", "bms_ms", "recovery_ms")),
    "state": (
        "试验设置",
        ("duration", "rpre", "pre_pct", "pre_ms", "relay_ms", "recovery_ms", "boost_ms", "ramp_ms"),
    ),
}
FIELDS = {
    "low_v": ("电池电压", "V"),
    "dc_i_limit": ("电池电流限值", "A"),
    "bus_v": ("母线目标", "V"),
    "bus_cap_uf": ("母线电容", "µF"),
    "power_w": ("并网有功", "W"),
    "grid_v": ("电网有效值", "V"),
    "grid_hz": ("电网频率", "Hz"),
    "pv_power_w": ("光伏输入功率", "W"),
    "pv_eta": ("光伏变换效率", "%"),
    "dc_l_uh": ("每相电感 · 虚拟 MCU", "µH"),
    "ac_l1_uh": ("逆变侧 L1", "µH"),
    "ac_l2_uh": ("电网侧 L2", "µH"),
    "ac_cf_uf": ("滤波电容 Cf", "µF"),
    "ac_rd_ohm": ("串联阻尼 Rd", "Ω"),
    "ac_copper_mohm": ("两电感总直流电阻", "mΩ"),
}
ALIAS = {
    "kpre": "pre_a",
    "branch_a": "battery_input",
    "ibat_total": "battery_input",
    "dc_enabled": "battery_input",
    "bdc_w": "battery_input",
    "bms": "aux_v",
    "grid_w": "grid_rms",
    "grid_good": "grid_rms",
    "ac_enabled": "grid_rms",
    **{
        k: "lcl"
        for k in (
            *catalog.LCL_CURRENTS,
            *catalog.LCL_VOLTAGES,
            *catalog.LCL_METERS[:3],
            "bridge_peak",
            "grid_peak",
        )
    },
    "grid_inst_w": "grid_rms",
    "grid_v": "grid_rms",
    "pv1_input_v": "pv_w",
    "pv2_input_v": "pv_w",
    "pv1_a": "pv_w",
    "pv2_a": "pv_w",
}
ACTIONS = {
    "pre_a": ("pre_open", "pre_ok"),
    "bat_relay": ("bat_open", "bat_ok"),
    "battery_input": ("supply_only", "start", "off", "derate", "restore"),
    "grid_rms": ("grid_loss", "grid_back"),
    "grid_relay": ("ac_open", "ac_ok", "weld", "unweld"),
    "vbus_feedback": ("adc_loss", "adc_back"),
    "fresh": ("adc_loss", "adc_back"),
    "bus_v": ("adc_loss", "adc_back"),
    "aux_v": ("aux_loss", "aux_back"),
    "bms": ("bms_loss", "bms_back"),
    "trip": ("trip", "trip_clear"),
}


def label(parent, text="", px=13, fg=INK, bold=False, **options):
    return tk.Label(
        parent,
        text=text,
        bg=parent.cget("bg"),
        fg=fg,
        font=F(parent, px, bold, compact=True),
        anchor="w",
        **options,
    )


def button(p, text, cmd, *, primary=False, side="left", width=None):
    btn = tk.Button(
        p,
        text=text,
        command=cmd,
        bd=0,
        highlightthickness=0,
        relief="flat",
        cursor="hand2",
        font=F(p, 13, primary, compact=True),
        bg=BLUE if primary else p.cget("bg"),
        fg="white" if primary else INK,
        activebackground="#1551a3" if primary else "#dfedff",
        activeforeground="white" if primary else BLUE,
        padx=7,
        pady=5,
    )
    if width:
        btn.configure(width=width)
    btn.pack(side=side, padx=2)
    return btn


def menu_button(p, text, side="left", dynamic=None):
    widget = tk.Menubutton(
        p,
        text=text + "  ▾",
        relief="flat",
        font=F(p, compact=True),
        bg=p.cget("bg"),
        fg=INK,
        activebackground="#dfedff",
        bd=0,
        padx=9,
        pady=5,
        cursor="hand2",
    )
    menu = tk.Menu(widget, tearoff=False, font=F(p))
    if dynamic:
        menu.configure(postcommand=dynamic)
    widget.configure(menu=menu)
    widget.pack(side=side, padx=1)
    return menu


def combo(p, options, width, index=0):
    widget = ttk.Combobox(p, state="readonly", values=list(options), width=width, font=F(p, compact=True))
    widget.current(index)
    widget.pack(side="left", padx=4)
    return widget


class LogicBench(tk.Frame):
    def __init__(self, app):
        super().__init__(app.body, bg=FILL)
        self.app = app
        self.trial = None
        self.pending_view = None
        self.timer = None
        self.pending = None
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pcs-run")
        self.future = self.poll_id = None
        self.after_ready = None
        self.pad_colors = {}
        self.active_item = None
        self.cfg = vp.normalize(app.data.get(vp.ROUTE))
        self.keys = list(getattr(app, "_bench_keys", PAIRS["母线与并网"]))
        self.saved_sets = app.__dict__.setdefault("_scope_sets", {})
        self.rack = Rack()
        self._header()
        self.pane = ttk.Panedwindow(self, orient="horizontal")
        self.pane.pack(fill="both", expand=True, padx=8, pady=(6, 0))
        self.upper = upper = tk.Frame(self.pane, bg="white", width=550, height=400)
        self.lower = lower = tk.Frame(self.pane, bg="white", width=520, height=400)
        for pane, weight in [(upper, 11), (lower, 10)]:
            pane.pack_propagate(False)
            self.pane.add(pane, weight=weight)
        self._ledger(upper)
        self.sources = Sources(self, upper)
        self._circuit(upper)
        self._wave(lower)
        self.lab = Instrument(self, lower)
        self.bind("<Configure>", self.layout)
        self.resize_text()
        app._header.pack_forget()
        self.pending = self.after_idle(self.initial)
        self.bind("<Destroy>", self.cleanup)
        self.bind("<Unmap>", lambda event: self.pause() if event.widget is self else None)

    def layout(self, event=None):
        if event and event.widget is not self:
            return
        h = self.winfo_height()
        expanded = self.user_log if self.user_log is not None else h >= 1010
        compact = max(37, self.event_toggle.master.winfo_reqheight())
        self.side.configure(height=max(128, min(183, round((h - 280) * 0.29))) if expanded else compact)
        self.event_toggle.configure(text="事件 ▾" if expanded else "事件 ▴")
        if hasattr(self, "diagram"):
            self.diagram.compact(h)
        if h > 680:
            self.why.configure(height=2)
        else:
            self.why.configure(height=1)

    def resize_text(self):
        size = self.app.font_size
        self.app.root.pcs_fonts.resize(size, self.app.root.winfo_width())
        self.layout()
        self.lab.update_ports()
        ttk.Style(self).configure("Bench.Treeview", rowheight=max(24, size + 12))
        self.events.column("time", width=max(62, 4 * size + 7))
        self.events.column("type", width=max(43, 2 * size + 14))
        if self.active_item is not None:
            self.events.see(str(self.active_item))
        self.circuit._redraw_later()
        self.scope.schedule()

    def _header(self):
        h = tk.Frame(self, bg="#11263e", padx=13, pady=8)
        h.pack(fill="x")
        label(h, "虚拟电力电子实验室", 16, "white", True).pack(side="left", padx=(1, 15))

        def dark(text, fn):
            b = button(h, text, fn, side="right")
            b.configure(bg="#203c59", fg="white")
            return b

        dark("保存", self.app.save)
        export = menu_button(h, "导出", side="right", dynamic=self.pause)
        export.master.configure(bg="#203c59", fg="white", pady=8)
        export.add_command(label="本次整机试验记录…", command=self.export)
        export.add_command(label="当前波形数据 CSV…", command=self.export_scope)
        export.add_command(label="整机 Word 报告…", command=lambda: self.app.export(".docx", whole=True))
        export.add_command(label="Excel 设计数据…", command=lambda: self.app.export(".xlsx", whole=True))
        export.add_separator()
        export.add_command(label="LTspice 纯功率原理图…", command=self.app.export_power_spice)
        export.add_command(
            label="LTspice 功率与采样…", command=lambda: self.app.export_power_spice(joint=True)
        )
        dark("试验详情", self.app.open_prototype)
        dark("采样架构", self.app.back_to_architecture)
        dark("独立开关工况", self.app.open_switching)
        dark("电路模型", self.app.open_network)
        self.dsp_button = dark("DSP · C", self.studio)
        self.dsp_button.configure(bg=BLUE)
        self.font_picker = self.app.size_picker(h)
        self.font_picker.pack(side="right", padx=(4, 14))
        label(h, "字号", 13, "white").pack(side="right")
        label(h, px=12, fg="#c5d9ee", textvariable=self.app.save_state, width=1).pack(
            side="left", expand=True, fill="x", padx=(0, 6)
        )
        bar = tk.Frame(self, bg="white", padx=8, pady=5)
        bar.pack(fill="x")
        self.run_button = button(bar, "▶  运行", self.run, primary=True, width=7)
        self.play_button = button(bar, "回放", self.toggle, width=5)
        self.stop_button = button(bar, "■ 停止", self.stop)
        self.speed = combo(bar, ["0.1 ×", "0.25 ×", "0.5 ×", "1 ×", "2 ×"], 6, 2)
        label(bar, "  工况", 13, MUTED).pack(side="left", padx=4)
        self.scene = combo(
            bar, [s[0] for s in vp.SCENARIOS.values()], 23, list(vp.SCENARIOS).index(self.cfg["scenario"])
        )
        self.scene.bind("<<ComboboxSelected>>", self.choose)
        self.action_menu = menu_button(bar, "在此刻操作")
        self.action_menu.configure(postcommand=self.pause)
        for k in ("start", "stop", "reset", "trip", "trip_clear"):
            self.action_menu.add_command(label=vp.ACTIONS[k], command=lambda cmd=k: self.inject(cmd))
        self.action_menu.add_separator()
        for name, items in GROUPS.items():
            m = tk.Menu(self.action_menu, tearoff=False, font=F(self))
            for k in items:
                m.add_command(label=vp.ACTIONS[k], command=lambda cmd=k: self.inject(cmd))
            self.action_menu.add_cascade(label=name, menu=m)
        m = menu_button(bar, "参数", dynamic=self.pause)
        for k, (name, _) in EDIT.items():
            m.add_command(label=name + "…", command=lambda key=k: self.configure_item(key))
        m.add_separator()
        m.add_command(label="拓扑与完整功率参数…", command=lambda: self.app.open_power())
        m.add_command(label="母线采样前端…", command=lambda: self.app.open_channel("bus_voltage"))
        m.add_command(label="编排事件与试验参数…", command=self.advanced_edit)
        m = menu_button(bar, "控制器", dynamic=self.pause)
        m.add_command(label="强制重新计算并播放", command=lambda: self.run(force=True))
        m.add_command(label="双 DSP 配置与 C 固件…", command=self.studio)
        m.add_command(label="双 DSP 网络闭环…", command=self.open_closed)
        m.add_separator()
        self.virtual = tk.BooleanVar(self, value="mcu" in self.cfg)
        for name, func in [
            ("逐帧时序与 C 固件…", self.mcu_detail),
            ("ADC 扫描表…", self.app.open_scan),
            ("主 MCU 引脚…", lambda: self.app.open_mcu("main")),
            ("辅 MCU 引脚…", lambda: self.app.open_mcu("aux")),
        ]:
            m.add_command(label=name, command=func)
        m.add_separator()
        m.add_command(label="独立电流环试验…", command=self.app.open_digital)
        m.add_command(label="独立逆变 C 在环…", command=self.app.open_c_sil)
        self.clock = label(bar, "0.0 ms", 16, BLUE, True)
        self.clock.pack(side="right", padx=(4, 10))

    def _ledger(self, parent):
        self.user_log = None
        self.side = tk.Frame(parent, bg="#f6f9fd", height=145)
        self.side.pack(side="bottom", fill="x")
        self.side.pack_propagate(False)
        header = tk.Frame(self.side, bg="#e7f0fb", padx=7, pady=2)
        header.pack(fill="x")
        self.state = label(header, "准备试验", 14, BLUE, True)
        self.state.pack(side="left")
        self.verdict = label(header, "", 12, MUTED)
        self.verdict.pack(side="left", padx=8)
        self.verdict.bind("<Button-1>", lambda _: self.first_fault())
        self.event_toggle = button(header, "事件 ▴", self.toggle_log, side="right")
        button(header, "下一个 ›", lambda: self.jump(1), side="right")
        button(header, "‹ 上一个", lambda: self.jump(-1), side="right")
        self.delay = label(header, px=11, fg=ORANGE, width=1)
        self.delay.pack(side="left", fill="x", expand=True)
        self.why = label(self.side, px=12, justify="left", wraplength=530, height=2)
        self.why.pack(fill="x", padx=9, pady=1)
        self.side.bind("<Configure>", lambda e: self.why.configure(wraplength=max(120, e.width - 24)))
        holder = tk.Frame(self.side, bg="#f6f9fd")
        holder.pack(fill="both", expand=True)
        style = ttk.Style(self)
        style.configure(
            "Bench.Treeview",
            rowheight=24,
            font=F(self, 12),
            background="#f6f9fd",
            fieldbackground="#f6f9fd",
            borderwidth=0,
            foreground=INK,
        )
        style.map(
            "Bench.Treeview", background=[("selected", "#d9eaff")], foreground=[("selected", "#114d9e")]
        )
        table = self.events = ttk.Treeview(
            holder,
            columns=("time", "type", "name"),
            show="",
            selectmode="browse",
            style="Bench.Treeview",
            height=3,
        )
        for key, size in [("time", 62), ("type", 43), ("name", 170)]:
            table.column(key, width=size, anchor="center" if key != "name" else "w", stretch=key == "name")
        for tag, color in [("故障", RED), ("联锁", RED), ("操作", BLUE), ("触点", GREEN), ("命令", ORANGE)]:
            table.tag_configure(tag, foreground=color)
        scroll = ttk.Scrollbar(holder, command=table.yview)
        scroll.pack(side="right", fill="y")
        table.configure(yscrollcommand=scroll.set)
        table.pack(fill="both", expand=True)
        table.bind("<ButtonRelease-1>", self.to_event)
        table.bind("<Return>", self.to_event)
        table.bind("<Double-Button-1>", self.edit_event)
        table.bind("<Button-3>", self.edit_event)

    def toggle_log(self):
        self.user_log = not (self.user_log if self.user_log is not None else self.winfo_height() >= 1010)
        self.layout()
        if self.user_log and self.active_item is not None:
            self.events.see(str(self.active_item))

    def _circuit(self, parent):
        board = tk.Frame(parent, bg="white")
        board.pack(fill="both", expand=True)
        bar = tk.Frame(board, bg="white", padx=9, pady=3)
        bar.pack(fill="x")
        self.mode = label(bar, "逐开关", 12, MUTED)
        button(bar, "全图", lambda: self.diagram.go("home"), side="right")
        button(bar, "＋", lambda: self.circuit.zoom_in(), side="right")
        button(bar, "－", lambda: self.circuit.zoom_out(), side="right")
        self.strip = tk.Frame(board, bg="#f2f6fb")
        self.strip.pack(side="bottom", fill="x")
        self.pads = {}
        for index, (key, name) in enumerate(PADS):
            self.strip.columnconfigure(index, weight=1, uniform="pads")
            t = label(self.strip, "● " + name, 11, MUTED, True, cursor="hand2", height=1)
            t.configure(anchor="center", width=1)
            t.grid(column=index, row=0, sticky="ew", padx=1, pady=1)
            t.bind("<Button-1>", lambda e, k=key: self.pick(k, bool(e.state & 1)))
            t.bind("<Button-3>", lambda e, k=key: self.point_menu(k, e))
            t.bind("<Double-Button-1>", lambda e, k=key: self.configure_item(k))
            self.pads[key] = t
        self.strip.columnconfigure(len(PADS), weight=1, uniform="pads")
        chip = self.chip = label(self.strip, "主 MCU", 12, BLUE, True, cursor="hand2", height=1)
        chip.configure(anchor="center", width=1, bg="#dfedff")
        chip.grid(column=len(PADS), row=0, sticky="ew", padx=1, pady=1)
        chip.bind("<Button-1>", lambda _: self.studio() if "dsp" in self.cfg else self.mcu_detail())
        self.strip.bind(
            "<Configure>",
            lambda e: chip.configure(
                text="双 DSP" if "dsp" in self.cfg else ("MCU" if e.width < 800 else "主 MCU")
            ),
        )
        self.jacks = TestJacks(board, self)
        self.diagram = LoopMap(self, board, bar)
        self.mode.pack(side="left", fill="x", expand=True)
        self.mode.bind("<Configure>", self._mode_caption)

    def _wave(self, parent):
        bar = tk.Frame(parent, bg="#f5f9fd", padx=4, pady=3)
        bar.pack(fill="x")
        self.library_button = button(bar, "信号库", self.library, primary=True)
        self.chain_menu = menu_button(bar, "采样链", dynamic=self.pause)
        self.pairs_menu = menu_button(bar, "常用组合", dynamic=self.pause)
        self.device_menu = menu_button(bar, "器件测点", dynamic=self.pause)
        button(bar, "清空", lambda: self.select([]), side="right")
        self.lab_menu = menu_button(bar, "实验", dynamic=self.pause)
        self.lab_menu.add_command(label="双 DSP 网络闭环…", command=self.open_closed)
        self.lab_menu.add_command(label="通用开关网络…",command=self.app.open_network_lab)
        from .lab_view import open_panel
        from .debug_view import open_debug
        self.lab_menu.add_command(label="AI 自主调试…", command=lambda:open_debug(self))
        self.lab_menu.add_command(label="AI 自动化试验…", command=lambda:open_panel(self))
        self.lab_menu.add_separator()
        for code, title in [
            ("lcl", "LCL 三支路同测"),
            ("ibat", "BDC 采样与驱动"),
            ("grid", "并网电压和电流"),
            ("relay", "Kgrid 合闸延迟"),
            ("loop", "采样到控制输出"),
            ("trip", "硬件 Trip 封锁"),
            ("leak", "漏电联锁"),
            ("pv", "光伏失光与恢复"),
        ]:
            self.lab_menu.add_command(label=title, command=lambda key=code: self.experiment(key))

    def open_closed(self):
        from .closed_view import open_panel
        return open_panel(self)

    def crest(self):
        """Place A at a positive grid crest, preferring 30 cycles of settled output."""
        import numpy as np

        s = self.scope
        t = s.view.trial
        if not t or "dsp" not in t.r:
            self.app.status.set("请先运行双 DSP 并网跟踪工况。")
            return
        self.pause()
        run = t.r["metrics"]["run_ms"] or 0
        period = 10000 / t.r["inputs"]["grid_hz"]
        choices = np.flatnonzero(t.signals["ac_enabled"][2] > 0)
        if not len(choices):
            self.app.status.set("当前记录没有并网使能。请检查启动与保护时序。")
            return
        settled = choices[choices >= round(run * 10 + 30 * period)]
        if len(settled) >= period:
            choices = settled[: round(period)]
        line = t.signals["grid_v"][2]
        s.seek(int(choices[np.argmax(line[choices])]))
        self.app.status.set("A 已定位到并网电压正峰。滚轮放大或选择 20 µs/div 观察开关纹波。")

    def build_device_menu(self):
        menu = self.device_menu
        menu.delete(0, "end")
        for child in menu.winfo_children():
            child.destroy()
        if "dsp" not in self.cfg:
            menu.add_command(
                label="启用双 DSP 逐开关记录", command=lambda: self.enable_dsp(lambda: None)
            )
            return
        menu.add_command(label="全部管子驱动 · 数字 16 路", command=self.all_drives)
        menu.add_command(label="定位并网正峰", command=self.crest)
        menu.add_command(
            label="驱动使能与封锁",
            command=lambda: self.combo_signals(
                ("dc_request", "dc_enabled", "ac_request", "ac_enabled", "fw_enable", "trip")
            ),
        )
        menu.add_separator()
        pins = catalog.DRIVE_PINS
        groups = (
            ("光伏升压", ("pv1_a", "pv1_diode_a", "pv1_gate", "pv2_a", "pv2_diode_a", "pv2_gate")),
            ("电池电感", ("branch_a", *(f"bdc{i}_a" for i in range(1, 5)))),
            ("电池桥驱动", tuple(pins[f"Q{i}"] for i in range(1, 9))),
            ("母线电容", ("bus_v", "bus_ripple_v", "cap_a", "cap_rms")),
            ("逆变桥驱动", tuple(pins[f"QH{i}"] for i in range(1, 7))),
        )
        for name, keys in groups:
            keys = tuple(k for k in keys if k in self.trial.signals)
            sub = tk.Menu(menu, tearoff=False, font=F(self))
            menu.add_cascade(label=name, menu=sub)
            sub.add_command(label="本组同测", command=lambda a=keys: self.cycle_signals(a))
            if "cap_a" in keys:
                sub.add_command(label="工频纹波 · 5 ms/div", command=self.cap_overview)
            sub.add_separator()
            for k in keys:
                sub.add_command(label=self.trial.signals[k][0], command=lambda k=k: self.pick(k))

    def cap_overview(self):
        self.combo_signals(("bus_v", "bus_ripple_v", "cap_a", "cap_rms"))
        self.jacks.choose("Cdc")
        self.set_zoom(DIVS.index(50))
        self.app.status.set("Cdc 电流总览为每 100 µs 的均值和峰谷带。周期有效值按逐开关电流平方积分。")

    def all_drives(self):
        self.pause()
        s = self.scope
        s.follow()
        s.inputs = catalog.drive_pod(self.trial.signals)
        s.logic = True
        self.lab.paint()
        self.set_zoom(DIVS.index(0.2))
        self.app.status.set("逐管驱动逻辑 · 1 开，0 关。空余数字路显示联锁信号。点「模拟」返回原通道。")

    def device_scale(self, key):
        if (
            key.endswith(("_gate", "_diode_a"))
            or key in ("cap_a", "pv1_a", "pv2_a")
            or (key.startswith("bdc") and key.endswith("_a"))
        ):
            if self.zoom.current() < DIVS.index(5):
                self.set_zoom(DIVS.index(0.2))
        if key in ("cap_a", "cap_rms", "bus_ripple_v"):
            self.jacks.choose("Cdc")
            if key == "bus_ripple_v" and self.zoom.current() < 5:
                self.set_zoom(5)
        elif key.startswith("bdc") and (key.endswith("_a") or key.endswith("_gate")):
            self.jacks.choose("Ldc")
        elif key in ("pv1_a", "pv2_a", "pv1_gate", "pv2_gate", "pv1_diode_a", "pv2_diode_a"):
            self.jacks.choose("LPV")

    def cycle_signals(self, keys):
        self.combo_signals(keys)
        if "cap_a" in keys:
            self.jacks.choose("Cdc")
        elif "i_sample" in keys:
            self.jacks.choose("IINV")
        elif "bdc1_a" in keys or "bdc1_gate" in keys:
            self.jacks.choose("Ldc")
        elif "pv1_gate" in keys:
            self.jacks.choose("LPV")
        self.set_zoom(DIVS.index(0.2))
        self.app.status.set(
            "滚轮缩放，左右键逐点移动。青色虚线标出 A 所在的载波周期，紫色虚线标出 IINV 采样时刻。"
        )

    def experiment(self, case):
        from .instruments import Trigger

        cfg = {
            **self.cfg,
            "scenario": {"trip": "trip", "leak": "dsp_leak"}.get(case, "dsp_run"),
            "dsp": self.cfg.get("dsp", {}),
            "events": [],
        }
        if case == "pv":
            cfg["events"] = [{"ms": 1600, "action": "pv_off"}, {"ms": 2300, "action": "pv_on"}]
        cfg["duration"] = max(cfg["duration"], 3000)

        def ready():
            if case == "lcl":
                self.lcl_view("all")
                return
            if case == "ibat":
                self.diagram.go("home")
                self.diagram.focus("IBAT")
                self.diagram.trace()
                self.set_zoom(0)
                self.app.status.set(
                    "BDC 升压    ·    从 IBAT 追踪到 PWM 与驱动。点「电池与母线」进入电路，点驱动框查看延时和死区。"
                )
                return
            self.diagram.focus(
                {"grid": "lcl", "relay": "relay", "leak": "ILEAK", "pv": "VPV1", "trip": "trip"}.get(
                    case, "IINV"
                )
            )
            presets = {
                "grid": (("grid_v", "grid_a", "grid_inst_w", "grid_w", "bus_v"), None, 5),
                "loop": (
                    (
                        "bridge_a",
                        "pin_iinv",
                        "adc_iinv",
                        "i_read",
                        "watch0",
                        "watch1",
                        "inv_duty",
                        "ac_enabled",
                    ),
                    None,
                    5,
                ),
                "relay": (catalog.QUICK["并网命令与反馈"], Trigger("grid_relay_cmd", pre=30), 5),
                "trip": (
                    ("bridge_a", "pin_iinv", "trip", "ac_request", "ac_enabled", "grid_relay"),
                    Trigger("trip", pre=70),
                    5,
                ),
                "leak": (
                    ("leak_input", "pin_ileak", "leak_ma", "permit", "ac_enabled"),
                    Trigger("permit", "下降沿"),
                    7,
                ),
                "pv": (
                    ("sun", "pv_w", "ibat_total", "bus_v", "grid_w"),
                    Trigger("sun", "下降沿", pre=25),
                    1,
                ),
            }
            keys, trigger, zoom = presets[case]
            self.select(keys)
            self.jacks.choose(
                {"grid": "LCL", "relay": "Kgrid", "pv": "VPV1", "trip": "Kgrid", "leak": "ILEAK"}.get(
                    case, "IINV"
                )
            )
            self.set_zoom(zoom)
            if trigger:
                self.scope.trigger = trigger
                self.scope.single()
                if self.scope.hit is not None:
                    self.seek(self.scope.hit)
            self.app.status.set("已载入实验。点「保持 / 跟随」切换独立游标。左键拖动 A，右击画面放置 B。")

        self.simulate(
            cfg, done=ready, tick={"ibat": 8159, "grid": 14440, "loop": 14440, "lcl": 12798}.get(case)
        )

    def lcl_view(self, mode="all"):
        if not self.trial or self.calculating:
            return
        self.pause()
        if "dsp" not in self.cfg:
            return self.enable_dsp(lambda: self.lcl_view(mode))
        self.diagram.go("lcl")
        self.combo_signals(
            {
                "all": catalog.LCL_PROBES,
                "amps": catalog.LCL_CURRENTS,
                "volts": catalog.LCL_VOLTAGES,
                "rms": catalog.LCL_METERS,
            }[mode]
        )
        self.app.status.set(
            "LCL   ·   iL1 = iCf + iL2　　IINV 取 L1，电网功率取 L2。点击端子测量，双击修改滤波器参数。"
        )

    def initial(self):
        self.pending = None
        previous = self.app._trial
        if previous and previous.matches(self.app.data):
            self.show(previous)
        else:
            tick, self.app._restore_tick = self.app._restore_tick, None
            self.simulate(
                self.cfg, tick=tick, done=self.dsp_group if tick is None and "dsp" in self.cfg else None
            )

    def commit(self):
        self.pause()
        return True

    def capture_view(self):
        """Retain only the front panel and route, never old Tk objects or waveforms."""
        s = self.scope
        return (
            self.diagram.page,
            self.diagram.code,
            {k: v.get() for k, v in self.diagram.layers.items()},
            self.rack.setup(s.trigger, self.zoom.current(), s.inputs, s.overlay),
            s.b_tick,
            s.logic,
        )

    def restore_view(self):
        page, route, layers, setup, cursor, logic = self.pending_view
        self.pending_view = None
        for k, visible in layers.items():
            self.diagram.layers[k].set(visible)
        s = self.scope
        try:
            s.trigger, zoom, s.inputs, s.overlay = self.rack.restore(setup)
        except ValueError:
            # The revised project may use a faster solver with fewer signals.
            pass
        else:
            s.logic = logic
            self.set_zoom(zoom)
        if cursor is not None and 0 <= cursor <= self.trial.stop:
            s.b_tick = cursor
        self.diagram.go(page)
        self.diagram.focus(route)
        if page == "home":
            self.jacks.choose("LCL" if route == "lcl" else route)

    def cleanup(self, event):
        if event.widget is not self:
            return
        if self.pending is not None:
            self.after_cancel(self.pending)
        if self.timer is not None:
            self.after_cancel(self.timer)
        self.cancel_job(reset=False)
        self.worker.shutdown(wait=False, cancel_futures=True)
        # The frame, diagram and rack form cycles. Drop Tcl resources synchronously
        # while on the Tk thread, before the next solve can trigger cyclic GC.
        self.diagram.layers.clear()
        self.virtual = self.lab.wires = self.lab.tool_var = None
        self.scope.photo = None
        if self.app._trial is self.trial and self.trial is not None:
            self.app._bench_keys = list(self.keys)
        if self.app._header.winfo_exists():
            self.app._header.pack(fill="x", before=self.app.body)

    def _mode_caption(self, _event=None):
        detail = "电池桥 MCU" if self.virtual.get() else "时序校验"
        if "dsp" in self.cfg:
            detail = "双 DSP · 自编 C" if "firmware_sha256" in self.cfg else "双 DSP · C"
        width = self.mode.winfo_width()
        available = width / min(self.app.font_size, self.app.root.pcs_fonts.limit)
        model = "逐开关求解" if "dsp" in self.cfg else "整机时序"
        if self.cfg.get("dsp",{}).get("network_ns"):
            model = "网络闭环"
            if available < 15:
                detail = "网络闭环"
        self.mode.configure(
            text=((model + "  ·  " + detail)
                  if available >= 15 else detail if available >= 6 else "")
        )

    def show(self, tr):
        self.cancel_job(reset=False)
        self.scope.shutdown()
        if self.trial is not tr:
            self.scope.rendered = None
        self.pause()
        from . import circuit
        self.trial = self.app._trial = tr
        circuit.apply_canvas(self.diagram.paper, circuit.from_project(tr.inputs))
        self.cfg = tr.cfg
        self.rack.attach(tr)
        self.sources.changed()
        self.jacks.attach()
        self.scene.current(list(vp.SCENARIOS).index(self.cfg["scenario"]))
        self.virtual.set("mcu" in self.cfg)
        self._mode_caption()
        self.verdict.configure(
            text={True: "符合预设", False: "偏离预设", None: "自由试验"}[tr.r["accepted"]],
            fg={True: GREEN, False: RED, None: MUTED}[tr.r["accepted"]],
        )
        fault = tr.r["metrics"]["first_fault_ms"] is not None
        self.verdict.configure(
            cursor="hand2" if fault else "",
            text=self.verdict.cget("text") + ("  ·  首故障 ›" if fault else ""),
        )
        self.diagram.loaded()
        self.active_item = None
        self.events.delete(*self.events.get_children())
        for i, e in enumerate(tr.events):
            caption = "复位被拒" if e["kind"] == "联锁" else e["text"]
            self.events.insert(
                "", "end", iid=str(i), values=(f"{e['ms']:.1f}", e["kind"], caption), tags=(e["kind"],)
            )
        dual = "dsp" in self.cfg
        self.chip.configure(
            text="双 DSP" if dual else ("MCU" if self.strip.winfo_width() < 800 else "主 MCU")
        )
        self.dsp_button.configure(text="双 DSP · C" if dual else "DSP · C", bg=GREEN if dual else BLUE)
        self.build_pairs()
        kept = [k for k in self.keys if k in tr.signals]
        if not self.rack.active() and self.keys:
            self.rack.arrange(kept or PAIRS["母线与并网"])
        if self.pending_view is not None:
            self.restore_view()
        self.scope.update_record()
        self.changed_channels(reset=False)
        self.app.status.set(
            "从右侧 CH 拖探头到电路　·　双击波形放大，滚轮调时基　·　Ctrl+L 信号库　·　右键注入事件　·　Ctrl+D 逐帧调试"
        )

    def library(self, query=""):
        from .signal_view import Library

        self.pause()
        if self.calculating:
            self.after_ready = lambda: self.library(query)
            self.app.status.set("本次计算完成后自动打开信号库。")
        elif self.trial:
            return Library(self, query)

    def enable_dsp(self, done):
        self.pause()
        if "dsp" in self.cfg:
            done()
            return
        cfg = {**self.cfg, "dsp": {}}
        self.simulate(cfg, tick=self.trial.tick if self.trial else None, done=done)

    def chain(self, code):
        self.pause()
        self.diagram.focus(code)
        if "dsp" not in self.cfg and code != "VBUS":
            self.enable_dsp(lambda: self.chain(code))
            return
        keys = catalog.path_keys(code, self.trial.signals)
        self.jacks.choose(code)
        self.select(keys)
        if code in ("VG", "IINV") and self.zoom.current() < 5:
            self.set_zoom(5)
        name = catalog.PATHS[code][0]
        stages = (
            "一次量 → 调理输出 → " + ("已发布锁存值 → " if len(keys) == 5 else "") + "ADC 原码 → 工程量回读"
        )
        self.app.status.set(f"{code}   {name}    ·    {stages}    ·    拖动游标对照同一时刻的各级读数")

    def build_pairs(self):
        self.build_device_menu()
        dual = "dsp" in self.cfg
        self.chain_menu.delete(0, "end")
        for code, (name, *_) in catalog.PATHS.items():
            note = "" if dual or code == "VBUS" else "   ·   启用双 DSP"
            self.chain_menu.add_command(
                label=f"{code}    {name}{note}", command=lambda c=code: self.chain(c)
            )
        menu = self.pairs_menu
        menu.delete(0, "end")
        for child in menu.winfo_children():
            child.destroy()
        if self.trial and "network" in self.trial.r:
            from .closed_view import GROUPS, show_path
            paths = tk.Menu(menu,tearoff=False,font=F(self))
            menu.add_cascade(label="网络闭环",menu=paths)
            for name in GROUPS:
                paths.add_command(label=name, command=lambda k=name: show_path(self,k))
        if dual:
            cycle = tk.Menu(menu, tearoff=False, font=F(self))
            for name, keys in (
                ("逆变桥与 LCL", ("bridge_v", "bridge_a", "cf_a", "grid_a", "bus_v")),
                ("L1 电流采样时序", ("bridge_a", "pin_iinv", "i_sample", "adc_iinv", "i_read")),
                (
                    "逆变桥换流与封锁",
                    ("inv_active", "inv_bypass", "inv_blank", "bridge_v", "bridge_a", "grid_a", "trip"),
                ),
                ("电池交错", tuple(f"bdc{i}_{k}" for k in ("gate", "a") for i in range(1, 5))),
                ("双路 Boost", ("pv1_gate","pv1_a","pv1_diode_a","pv2_gate","pv2_a","pv2_diode_a","bus_v")),
                ("母线电容纹波", ("bus_v","bus_ripple_v","cap_a","cap_rms")),
                ("HERIC 六管驱动", (*(f"qh{i}_gate" for i in range(1,7)), "bridge_v","bridge_a")),
                ("电池桥上下管驱动", tuple(f"bdc{i}_{k}" for i in range(1,5) for k in ("gate","low_gate"))),
                ("全部电感电流", ("pv1_a","pv2_a",*(f"bdc{i}_a" for i in range(1,5)),"bridge_a","grid_a")),
            ):
                cycle.add_command(label=name, command=lambda a=keys: self.cycle_signals(a))
            cycle.add_separator()
            cycle.add_command(label="全部管子驱动 · 数字 16 路",command=self.all_drives)
            menu.add_cascade(label="开关与采样   ·   20 µs/div", menu=cycle)
        groups = [self.saved_sets, catalog.QUICK, dsp.PAIRS if dual else {}, PAIRS]
        for group in groups:
            available = [
                (name, keys) for name, keys in group.items() if set(keys).issubset(self.trial.signals)
            ]
            if group is catalog.QUICK and not dual:
                available.insert(0, ("电网电压与电流   ·   启用双 DSP", catalog.QUICK["电网电压与电流"]))
            if available and menu.index("end") is not None:
                menu.add_separator()
            for name, keys in available:
                prefix = "★  " if group is self.saved_sets else ""
                menu.add_command(label=prefix + name, command=lambda a=keys: self.combo_signals(a))

    def combo_signals(self, keys):
        self.pause()
        if not set(keys).issubset(self.trial.signals) and "dsp" not in self.cfg:
            self.enable_dsp(lambda: self.combo_signals(keys))
            return
        self.select(keys)
        if "grid_a" in keys or "lcl_v" in keys or "l2_rms" in keys:
            self.diagram.focus("lcl")
            self.jacks.choose("LCL")
        if ("grid_v" in keys or "bridge_a" in keys or "grid_a" in keys) and self.zoom.current() < 5:
            self.set_zoom(5)

    @property
    def calculating(self):
        return self.future is not None

    def cancel_job(self, reset=True):
        if self.poll_id is not None:
            self.after_cancel(self.poll_id)
            self.poll_id = None
        if self.future is not None:
            self.future.cancel()
            self.future = self.after_ready = None
            if self.run_button.winfo_exists():
                self.run_button.configure(text="▶  运行")
            if reset:
                self.scene.current(list(vp.SCENARIOS).index(self.cfg["scenario"]))
                self.virtual.set("mcu" in self.cfg)
                self.app.status.set("已取消本次更新，保留上次记录。")

    def failed(self, exc):
        self.scene.current(list(vp.SCENARIOS).index(self.cfg["scenario"]))
        self.virtual.set("mcu" in self.cfg)
        self.app.status.set(f"未运行。{exc}")
        self.why.configure(text=("保留上次结果。 " if self.trial else "") + str(exc), fg=RED)
        return False

    def simulate(self, cfg, *, tick=None, power=None, channels=None, done=None, force=False):
        self.pause()
        self.cancel_job(reset=False)
        app = self.app
        data = app.data
        if channels is not None:
            data = {**data, "channels": channels}
        try:
            cfg = vp.normalize(cfg)
            if power is not None:
                from .power_model import finite_values, calculate_power

                power = finite_values("dc_single", power)
                calculate_power("dc_single", power)
                data = {**data, "power": {**data["power"], "dc_single": power}}
            source = self.trial.source if self.trial and "firmware_sha256" in cfg else None
            compiler = self.trial.compiler if source else None
            if not force and self.trial and self.trial.cfg == cfg and self.trial.matches(data):
                if tick is not None:
                    self.seek(tick)
                if done:
                    done()
                return True
            if "mcu" in cfg or force:
                # No Tk calls in a worker. Only the latest request may commit.
                original = deepcopy(app.data)
                self.future = self.worker.submit(
                    Trial.solve, deepcopy(data), cfg, tick=tick, source=source, compiler=compiler
                )
                self.run_button.configure(text="取消计算")
                self.app.status.set(
                    ("正在进行网络闭环计算「" if cfg.get("dsp",{}).get("network_ns") else "正在后台计算「") + vp.SCENARIOS[cfg["scenario"]][0] + "」。波形仍显示上次完成的记录。"
                )

                def poll():
                    self.poll_id = None
                    if not self.future.done():
                        self.poll_id = self.after(16, poll)
                        return
                    future, after_ready = self.future, self.after_ready
                    self.future = self.after_ready = None
                    self.run_button.configure(text="▶  运行")
                    try:
                        result = future.result()
                    except Exception as exc:
                        self.failed(exc)
                    else:
                        if app.data != original:
                            self.failed("等待计算时工程已修改，未应用旧结果。")
                        else:
                            self.accept(result, power, done, channels)
                    if after_ready and self.winfo_exists():
                        self.after_idle(after_ready)

                self.poll_id = self.after(16, poll)
                return True
            tr = Trial.solve(data, cfg, tick=tick, source=source, compiler=compiler)
        except (ArithmeticError, ValueError, OSError) as exc:
            return self.failed(exc)
        self.accept(tr, power, done, channels)
        return True

    def accept(self, tr, power, done, channels=None):
        app = self.app
        if channels is not None:
            app.data["channels"] = channels
        if power is not None:
            app.data["power"]["dc_single"] = power
        if tr.cfg != vp.normalize(app.data.get(vp.ROUTE)):
            app.data[vp.ROUTE] = deepcopy(tr.cfg)
        app._update_dirty()
        self.show(tr)
        if done:
            done()

    def choose(self, _=None):
        key = list(vp.SCENARIOS)[self.scene.current()]
        cfg = {**self.cfg, "scenario": key, "events": []}

        def selected():
            if key in dsp.CASE_GROUP:
                self.dsp_group()
                return
            self.select(
                PAIRS[
                    {
                        "precharge": "预充与转接",
                        "battery": "预充与转接",
                        "trip": "保护动作",
                        "adc": "母线采样链",
                        "recovery": "电网恢复",
                        "weld": "保护动作",
                    }.get(key, "母线与并网")
                ]
            )
            self.set_zoom(0)

        self.simulate(cfg, tick=1200 if key == "standby_power" else None, done=selected)

    def studio(self):
        from .dsp_view import DSPStudio

        if self.calculating:
            self.after_ready = self.studio
            self.app.status.set("将在本次计算完成后打开双 DSP 配置。")
            return
        self.pause()
        return DSPStudio(self)

    def dsp_group(self, group=None):
        key = self.cfg["scenario"]
        group = group or dsp.CASE_GROUP.get(key, "母线功率平衡")
        self.select(dsp.PAIRS[group])
        self.jacks.choose(
            {"光伏与 MPPT": "VPV1", "漏电联锁": "ILEAK", "心跳与超时": "DSP", "主核看门狗": "DSP"}.get(
                group, "IINV"
            )
        )
        if key == "dsp_shade" and self.trial.stop > 18000:
            self.seek(18000)
        self.set_zoom(
            {"L1 电流环": 5, "桥臂与并网": 5, "漏电联锁": 7, "主核看门狗": 7, "心跳与超时": 5}.get(group, 0)
        )

    def fast(self):
        self.virtual.set(False)
        self.change_mcu()

    def change_mcu(self):
        cfg = deepcopy(self.cfg)
        if self.virtual.get():
            cfg["mcu"] = {}
        else:
            try:
                cfg = dsp.quick(cfg)
            except ValueError as exc:
                self.virtual.set(True)
                self.app.status.set(str(exc))
                return

        def done():
            if "mcu" in self.cfg:
                self.select(("bus_v", "ibat_total", "dc_request", "active_cmp"))

        self.simulate(cfg, tick=self.trial.tick if self.trial else None, done=done)

    def run(self, force=False):
        if self.calculating and not force:
            self.cancel_job()
            return
        self.simulate(self.cfg, tick=0, done=self.toggle, force=force)

    def stop(self):
        self.cancel_job()
        self.pause()
        if not self.scope.hold:
            self.scope.fraction=None
        self.seek(0)

    def pause(self):
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None
            self.play_button.configure(text="回放")
            self.scope.refresh()

    def toggle(self):
        if self.timer is not None:
            self.pause()
        elif self.trial:
            if self.trial.tick >= self.trial.stop:
                self.seek(0)
            self.play_button.configure(text="暂停")
            self.last = time.monotonic()
            self.advance()

    def advance(self):
        now = time.monotonic()
        speed = (0.1, 0.25, 0.5, 1, 2)[self.speed.current()]
        micro = self.scope.playback(now - self.last,speed)
        if not micro:
            self.seek(self.trial.tick + round((now - self.last) * 10000 * speed))
        self.last = now
        if (self.scope.tick if micro else self.trial.tick) >= self.trial.stop:
            self.pause()
        else:
            self.timer = self.after_idle(self.next_frame)

    def next_frame(self):
        self.timer = self.after(max(5, round(25 - (time.monotonic() - self.last) * 1000)), self.advance)

    def seek(self, tick):
        tr = self.trial
        if not tr:
            return
        tr.seek(tick)
        if not self.scope.hold and self.scope.fraction is not None and int(self.scope.fraction)!=tr.tick:
            self.scope.fraction=None
        row = tr.a[tr.tick]
        self.clock.configure(text=f"{tr.tick / 10:,.1f} ms")
        inhibited = tr.signals["ac_request"][2][tr.tick] and not tr.signals["ac_enabled"][2][tr.tick]
        color = RED if row[2] else ORANGE if inhibited else BLUE
        self.state.configure(
            text="驱动已封锁" if inhibited and not row[2] else vp.STATES[int(row[1])], fg=color
        )
        self.why.configure(text=tr.explain(), fg=color if row[2] or inhibited else INK)
        i = bisect_right(tr.times, tr.tick) - 1
        if i != self.active_item:
            self.active_item = i
            self.events.selection_set(str(i))
            self.events.see(str(i))
        for key, w in self.pads.items():
            v = tr.signals[key][2][tr.tick]
            color = GREEN if v else MUTED
            if key == "trip" and v:
                color = RED
            if key == "aux_v" and not tr.signals["reset_n"][2][tr.tick]:
                color = MUTED
            if key in RELAYS and tr.signals[key + "_cmd"][2][tr.tick] != v:
                color = ORANGE
            if self.pad_colors.get(key) != color:
                self.pad_colors[key] = color
                w.configure(fg=color)
        self.circuit.sync()
        self.sources.sync()
        self.jacks.sync()
        self.scope.advance()
        text = ""
        for k, pairs in tr.pairs.items():
            if k in self.keys and k + "_cmd" in self.keys and pairs:
                a, b = min(pairs, key=lambda pair: abs(pair[0] - tr.tick))
                prefix = "吸合" if tr.signals[k + "_cmd"][2][a] else "释放"
                text = f"最近{prefix}   {a / 10:g} → {b / 10:g} ms    Δt = {(b - a) / 10:g} ms"
        self.delay.configure(text=text)

    def jump(self, d):
        self.pause()
        if self.trial:
            self.seek(self.trial.adjacent(d))

    def first_fault(self):
        if not self.trial:
            return
        fault = self.trial.r["metrics"]["first_fault_ms"]
        if fault is None:
            return
        self.pause()
        self.seek(round(fault * 10))
        self.fault_signals()

    def fault_signals(self):
        reason = int(self.trial.a[self.trial.tick, 2])
        if "dsp" in self.cfg:
            reason = reason or int(self.trial.signals["dsp_trip"][2][self.trial.tick])
            if reason >= 16:
                self.select(
                    dsp.PAIRS[
                        {
                            16: "漏电联锁",
                            17: "心跳与超时",
                            18: "主核看门狗",
                            19: "桥臂与并网",
                            20: "光伏与 MPPT",
                        }.get(reason, "母线功率平衡")
                    ]
                )
                return
        presets = {
            1: "预充与转接",
            2: "预充与转接",
            4: "电网恢复",
            5: "母线采样链",
            6: "母线采样链",
            7: "保护动作",
            9: "保护动作",
            10: "保护动作",
            12: "母线采样链",
            15: "电池桥控制",
        }
        if reason in presets:
            self.select(PAIRS[presets[reason]])
        else:
            self.select(("aux_v", "reset_n", "bms", "ac_enabled", "bus_v"))

    def step(self, d):
        self.pause()
        if self.trial:
            self.seek(self.trial.tick + d)

    def to_event(self, e):
        i = (
            self.events.identify_row(e.y)
            if e.type == tk.EventType.ButtonRelease
            else next(iter(self.events.selection()), None)
        )
        if self.trial and i:
            self.pause()
            self.seek(self.trial.times[int(i)])
            self.events.selection_set(i)
            event = self.trial.events[int(i)]
            if event["kind"] == "操作":
                self.app.status.set(
                    "双击操作行可修改时刻或删除。控制器命令、触点反馈及状态按模型重新计算。"
                )
            elif event["kind"] == "外设" and not self.trial.signals["dsp_trip"][2][self.trial.tick]:
                self.select(dsp.PAIRS["心跳与超时"])
            elif event["kind"] in ("故障", "外设"):
                self.fault_signals()
            elif event["kind"] == "联锁":
                self.select(PAIRS["电网恢复"])
            elif event["kind"] in ("触点", "命令"):
                ref = event["text"].split()[0]
                for k, (name, _) in RELAYS.items():
                    if name.startswith(ref):
                        self.pick(k)

    def read(self, key):
        if not self.trial:
            return ""
        s=self.scope
        if (s.native and not s.hold and s.bounds and s.buffer and key in s.buffer.signals
                and s.buffer.covers(self.trial,s.tick,s.tick) and s.tick<=s.buffer.ticks[-1]):
            from .scope_data import sample
            y=s.buffer.signals[key]
            v=sample(s.buffer.ticks,y,s.tick,s.buffer.stepped(Probe(key)))
            return self.trial.format_value(key,v,self.trial.tick)
        return self.trial.reading(key)

    def pick(self, key, add=False, ctrl=False, *, raw=False):
        if not self.trial or key not in self.trial.signals:
            return
        route = loop_routes.route(key)
        self.diagram.focus(route)
        if route == "lcl":
            self.jacks.choose("LCL")
        elif key in ("bridge_a", "grid_v"):
            self.jacks.choose(route)
        if self.lab.place(key):
            return
        self.pause()
        if not add:
            self.device_scale(key)
        if key in RELAYS and not raw:
            group = [key + "_cmd", key]
            if key == "grid_relay":
                self.jacks.choose("Kgrid")
        elif ctrl and key in ("bus_v", "vbus_feedback"):
            group = ["bus_v", "vbus_feedback"]
        elif ctrl and key in catalog.PATH_OF and "dsp" in self.cfg:
            self.chain(catalog.PATH_OF[key])
            return
        else:
            group = [key]
        if not add:
            self.select(group)
            return
        # A Shift measurement must not renumber an existing lead or reset
        # its differential reference, range, gain or coupling.
        wanted = [k for k in group if k not in self.keys]
        free = [n for n, p in enumerate(self.rack.slots) if p is None]
        if len(wanted) > len(free):
            self.app.status.set("最多 8 条，右击通道设置或拔出探头。")
            return
        if wanted:
            for n, k in zip(free, wanted):
                self.rack.connect(n, Probe(k))
        else:
            for n, p in self.rack.active():
                if p.key in group:
                    self.rack.connect(n, None)
        self.changed_channels()

    def select(self, keys):
        if not self.trial:
            return
        keys = list(dict.fromkeys(k for k in keys if k in self.trial.signals))[: catalog.MAX_LANES]
        self.rack.arrange(keys)
        self.changed_channels()

    def changed_channels(self, reset=True):
        self.lab.cancel()
        if reset:
            self.scope.follow()
            self.scope.logic = False
        if self.scope.trigger.source not in self.trial.signals:
            try:
                self.rack.source(self.scope.trigger.source)
            except ValueError:
                from .instruments import Trigger

                self.scope.trigger = Trigger()
        self.keys = keys = [p.key for _, p in self.rack.active()]
        self.library_button.configure(text=f"信号库  {len(keys)}/{catalog.MAX_LANES}")
        self.jacks.recolor()
        self.circuit.probes.selected = set(keys) | {p.minus for _, p in self.rack.active() if p.minus}
        self.circuit.probes.paint()
        self.lab.update_ports()
        for key, w in self.pads.items():
            w.configure(bg="#dceafc" if key in keys else FILL)
        self.scope.schedule()
        self.seek(self.trial.tick)

    def set_zoom(self, index):
        self.scope.change_zoom(index)

    def inject(self, key, resume=False):
        if not self.trial:
            return
        if key in dsp.ACTIONS and "dsp" not in self.cfg:
            self.app.status.set("请先在工况下拉框选择「双 DSP · 并网跟踪」，或打开 DSP · C 启用控制器。")
            return
        t = self.trial.tick
        try:
            cfg = modified(self.cfg, key, t)
        except ValueError as exc:
            self.app.status.set(str(exc))
            return

        def done():
            self.app.status.set(
                f"{t / 10:g} ms 已加入「{vp.ACTIONS[key]}」并重算，后续计划保留。点回放或下一事件查看响应，Ctrl+Z 撤销。"
            )
            if resume and self.timer is None:
                self.toggle()

        self.simulate(cfg, tick=t, done=done)

    def point_menu(self, key, e):
        self.pause()
        if hasattr(self, "popup"):
            self.popup.destroy()
        m = self.popup = tk.Menu(self, tearoff=False, font=F(self))
        k = ALIAS.get(key, key)
        if self.trial and key in self.trial.signals:
            m.add_command(
                label=self.trial.signals[key][0] + "   " + self.read(key), command=lambda: self.pick(key)
            )
            m.add_command(label="叠加或取消", command=lambda: self.pick(key, True))
        code = catalog.PATH_OF.get(key, "VG" if key == "grid_rms" else "")
        if k == "lcl" or key in ("grid_v", "grid_inst_w", "grid_w"):
            m.add_command(label="展开 LCL 测点", command=lambda: self.diagram.go("lcl"))
            m.add_command(label="同测 L1、Cf、L2", command=lambda: self.lcl_view("amps"))
        if code:
            note = "" if "dsp" in self.cfg or code == "VBUS" else "   ·   启用双 DSP"
            m.add_command(label=f"查看 {code} 采样链{note}", command=lambda: self.chain(code))
            m.add_command(label=f"展开 {code} 采样电路", command=lambda: self.diagram.go(code))
        m.add_command(label="定位电路模型…", command=lambda: self.app.open_network(key))
        m.add_command(label="信号库…", command=self.library, accelerator="Ctrl+L")
        m.add_command(label="编辑参数…", command=lambda: self.configure_item(key))
        m.add_separator()
        actions = ACTIONS.get(key, ACTIONS.get(k, ("trip", "trip_clear")))
        if "dsp" in self.cfg:
            m.add_command(label="查看这时的 ADC 与 PWM 帧…", command=self.frame_detail)
            if k == "pv_w":
                actions = ("shade", "sun")
            elif k == "aux_v":
                actions = actions + ("can_loss", "can_ok", "aux_halt", "aux_resume")
            elif k == "trip":
                actions = actions + ("leak_on", "leak_off", "cpu_halt", "cpu_back")
        for action in actions:
            m.add_command(label=vp.ACTIONS[action], command=lambda a=action: self.inject(a))
        m.add_cascade(label="其他操作", menu=self.action_menu)
        m.tk_popup(e.x_root, e.y_root)

    def frame_detail(self):
        w = self.studio()
        w.tabs.select(2)

    def mcu_detail(self):
        window = self.app.open_prototype()
        if window:
            window.update_idletasks()
            window.book.select(window.mcu.page)

    def advanced_edit(self):
        window = self.app.open_prototype()
        if window:
            window.update_idletasks()
            window.configure_run()

    def export_scope(self):
        self.pause()
        if not self.trial or not self.keys:
            self.app.status.set("请先选择要导出的波形。")
            return
        path = filedialog.asksaveasfilename(
            parent=self,
            defaultextension=".csv",
            filetypes=[("波形数据", "*.csv")],
            initialfile=self.app.data["title"] + "-波形.csv",
        )
        if path:
            try:
                self.rack.export(path)
            except (OSError, ValueError) as exc:
                messagebox.showerror("导出失败", str(exc), parent=self)
            else:
                self.app.status.set(f"已导出所选 {len(self.keys)} 路全程数据到 {path}")

    def export(self):
        self.pause()
        if not self.trial:
            return
        path = filedialog.asksaveasfilename(
            parent=self,
            defaultextension=".zip",
            filetypes=[("整机记录", "*.zip")],
            initialfile=self.app.data["title"] + "-整机试验.zip",
        )
        if path:
            try:
                self.trial.export(path, self.app.data)
            except (OSError, ValueError) as exc:
                messagebox.showerror("导出失败", str(exc), parent=self)
            else:
                self.app.status.set(f"已导出 {path}")

    def dialog(self, title, rows, submit, *, remove=None, tip=None, confirm="应用并重算"):
        self.pause()
        top = tk.Toplevel(self)
        top.title(title)
        top.transient(self.app.root)
        top.resizable(False, False)
        form = tk.Frame(top, bg="white", padx=20, pady=16)
        form.pack()
        label(form, title, 16, INK, True).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))
        entries = []
        for i, (caption, x, u) in enumerate(rows, 1):
            label(form, caption).grid(row=i, column=0, sticky="w", pady=5, padx=(0, 24))
            box = ttk.Entry(form, width=15, font=F(form, 15), justify="right", style="System.TEntry")
            box.insert(0, f"{x:g}")
            box.grid(row=i, column=1, pady=3)
            label(form, u, 12, MUTED).grid(row=i, column=2, sticky="w", padx=(8, 2))
            entries.append(box)
        error = label(form, tip or "", 12, MUTED, wraplength=405, justify="left")
        error.grid(row=60, column=0, columnspan=3, sticky="w", pady=7)
        foot = tk.Frame(form, bg="white")
        foot.grid(row=61, column=0, columnspan=3, sticky="ew")

        def apply(delete=False):
            try:
                values = [] if delete else [float(box.get().strip()) for box in entries]
                result = remove() if delete else submit(values)
                if result is False:
                    error.configure(text=self.app.status.get(), fg=RED)
                    return
            except (ValueError, ArithmeticError) as exc:
                error.configure(text=str(exc), fg=RED)
                return
            top.destroy()

        if remove:
            button(foot, "删除此操作", lambda: apply(True)).configure(fg=RED)
        button(foot, confirm, apply, primary=True, side="right")
        button(foot, "取消", top.destroy, side="right")
        top.bind("<Return>", lambda _: apply())
        top.bind("<Escape>", lambda _: top.destroy())
        top.update_idletasks()
        top.geometry(
            f"+{max(0, self.winfo_rootx() + (self.winfo_width() - top.winfo_width()) // 2)}+{max(0, self.winfo_rooty() + (self.winfo_height() - top.winfo_height()) // 2)}"
        )
        top.grab_set()
        entries[0].focus_set()
        entries[0].selection_range(0, "end")
        return top

    def goto(self):
        if not self.trial:
            return

        def seek(v):
            if not 0 <= v[0] <= self.scope.view.trial.stop / 10:
                raise ValueError("超出记录时长。")
            self.scope.seek(v[0] * 10)

        self.dialog("跳到指定时刻", [("试验时间", self.scope.tick / 10, "ms")], seek, confirm="定位")

    def edit_event(self, e):
        if not self.trial:
            return
        idx = self.events.identify_row(e.y)
        if not idx:
            return
        evt = self.trial.events[int(idx)]
        if evt["kind"] != "操作":
            self.app.status.set("蓝色的操作事件可改时间或删除。状态、命令与反馈由控制器和模型计算。")
            return
        i = sum(1 for x in self.trial.events[: int(idx)] if x["kind"] == "操作")
        tick, action = vp.timeline(self.cfg)[i]

        def submit(values):
            t = values[0] * 10
            if not 0 <= t <= self.trial.stop or abs(t - round(t)) > 1e-7:
                raise ValueError("请在仿真范围内按 0.1 ms 设置。")
            return self.simulate(modified(self.cfg, action, round(t), i), tick=t)

        self.dialog(
            "事件 · " + evt["text"],
            [("发生时刻", tick / 10, "ms")],
            submit,
            remove=lambda: self.simulate(modified(self.cfg, replace_index=i), tick=tick),
            tip="修改后转为自由试验，保留其余操作。Ctrl+Z 可撤销。",
        )

    def apply_settings(self, changes):
        p = deepcopy(self.app.data["power"]["dc_single"])
        cfg = deepcopy(self.cfg)
        for k, v in changes.items():
            if k in vp.FIELDS:
                cfg[k] = v
            else:
                p[k] = v
        if any(t > cfg["duration"] * 10 for t, _ in vp.timeline(self.cfg)):
            raise ValueError("时长短于已安排的操作，请先调整时间表。")
        return self.simulate(cfg, power=p, tick=self.trial.tick if self.trial else None)

    def configure_item(self, key):
        self.pause()
        if key in ("fresh", "vbus_feedback", "pin_v", "code"):
            self.app.open_channel("bus_voltage")
            return
        k = ALIAS.get(key, key)
        title, keys = EDIT.get(k, EDIT["state"])
        rows = []
        for field in keys:
            if field in vp.FIELDS:
                name, u = vp.FIELDS[field][:2]
                value = self.cfg[field]
            else:
                name, u = FIELDS[field]
                value = self.app.data["power"]["dc_single"][field]
            rows.append((name, value, u))
        return self.dialog(
            title,
            rows,
            lambda vs: self.apply_settings(dict(zip(keys, vs))),
            tip=(
                "L1、L2 各分配一半绕组电阻。双 DSP 重新求解三状态 LCL，保留当前测量时刻。"
                if k == "lcl"
                else "修改会写入当前工程，重算后保留游标位置。"
            ),
        )
