"""F6 joint lab: native PCS and independently installed PWR_SIM_YS share one scope."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from queue import SimpleQueue
from threading import Event
import tempfile
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import (
    controller_sil as sil,
    digital_control as dc,
    frequency_response as fra,
    joint_export as export,
    joint_sim as sim,
    lab_scope,
    pwr_link,
    scope_view as sv,
    theme,
)
from .editor import _ScrollPage, _configure_styles

WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pcs-lab")
MUTED, WHITE = theme.MUTED, theme.CARD
fmt = export.fmt


def label(parent, text, size=13, bold=False, color=theme.INK, **kw):
    return tk.Label(
        parent, text=text, bg=WHITE, fg=color, font=theme.font(size, bold), anchor="w", justify="left", **kw
    )


def table(frame, columns, rows=6):
    wrap = ttk.Frame(frame)
    wrap.pack(fill="both", expand=True)
    wrap.columnconfigure(0, weight=1)
    wrap.rowconfigure(0, weight=1)
    tree = ttk.Treeview(
        wrap, columns=list(range(len(columns))), show="headings", height=rows, selectmode="browse"
    )
    for n, (text, width) in enumerate(columns):
        tree.heading(n, text=text)
        tree.column(n, anchor="center", width=width, minwidth=width)
    for orientation, pos, side, cmd in (("vertical", (0, 1), "ns", "y"), ("horizontal", (1, 0), "ew", "x")):
        bar = ttk.Scrollbar(wrap, orient=orientation, command=getattr(tree, cmd + "view"))
        tree.configure(**{cmd + "scrollcommand": bar.set})
        bar.grid(row=pos[0], column=pos[1], sticky=side)
    tree.grid(row=0, column=0, sticky="nsew")
    tree.tag_configure("warn", foreground="#934013", background="#fff2e4")
    tree.tag_configure("ok", foreground="#086453", background="#edf9f5")
    return tree


def clear(tree):
    tree.delete(*tree.get_children())


class JointWindow(tk.Toplevel):
    def __init__(self, parent, data, changed, apply):
        super().__init__(parent)
        self.data, self.top, self.changed, self.apply = data, data["topology"], changed, apply
        self.title(sim.TITLE + "   ·   " + data["title"])
        self.geometry(
            f"{min(1390, self.winfo_screenwidth() - 55)}x{min(876, self.winfo_screenheight() - 100)}"
        )
        self.minsize(980, 610)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        _configure_styles(self)
        self.future = self.timer = self.cancel = self.output = self.external = self.snapshot = None
        self.installed = pwr_link.locate()
        self.destination = None
        self.native = self.top in dc.SUPPORTED
        self.progress = SimpleQueue()
        self.vars = {}
        self.index = 0
        self.header()
        self.note = tk.StringVar(self, "")
        status = ttk.Label(
            self, textvariable=self.note, foreground="#263e59", padding=(12, 6), font=theme.font(13)
        )
        status.pack(side="bottom", fill="x")
        status.bind("<Configure>", lambda e: status.config(wraplength=max(300, e.width - 30)))
        self.body = ttk.Frame(self, padding=7)
        self.body.pack(fill="both", expand=True)
        self.body.rowconfigure(0, weight=1)
        self.body.columnconfigure(1, weight=1)
        self.side = ttk.Frame(self.body)
        self.side.grid(row=0, column=0, sticky="ns", padx=(0, 7))
        self.engine = ttk.Combobox(
            self.side,
            state="readonly",
            width=24,
            style="System.TCombobox",
            font=theme.font(14, True),
            values=["PCS  ·  工程闭环", "PWR_SIM_YS  ·  工程与算例"],
        )
        self.engine.current(0 if self.native else 1)
        self.engine.pack(fill="x", pady=(0, 6))
        self.engine.bind("<<ComboboxSelected>>", lambda _: self.show_engine())
        self.action = ttk.Button(self.side, style="SystemPrimary.TButton", text="运行", command=self.start)
        self.action.pack(side="bottom", fill="x", pady=(6, 0))
        self.pc = self.form()
        self.ext = self.form()
        self.native_panel()
        self.external_panel()
        self.show_engine()
        self.results_panel()
        self.grab_set()
        if self.native:
            self.timer = self.after_idle(self.start)
        else:
            self.notify("当前拓扑可运行独立参考算例或载入 WFS。工程闭环支持交流和直流耦合的单相 HERIC。")

    def header(self):
        top = ttk.Frame(self, padding=(12, 9), style="Workbench.TFrame")
        top.pack(fill="x")
        self.fold = ttk.Button(top, text="收起 ‹", style="Workbench.TButton", command=self.toggle)
        self.fold.pack(side="left", padx=(0, 12))
        ttk.Label(top, text="联合仿真与整定", style="WorkbenchTitle.TLabel").pack(side="left")
        for name, cmd, key in (
            ("导出结果包", self.save, "save_button"),
            ("原版示波器", self.open_scope, "scope_button"),
            ("打开波形", self.open_file, "import_button"),
            ("停止", self.stop, "stop_button"),
        ):
            btn = ttk.Button(top, text=name, command=cmd, style="Workbench.TButton")
            btn.pack(side="right", padx=3)
            setattr(self, key, btn)
        for btn in (self.save_button, self.scope_button, self.stop_button):
            btn.state(["disabled"])
        self.spinner = ttk.Progressbar(top, length=76, mode="indeterminate")
        self.spinner.pack(side="right", padx=8)

    def form(self):
        section = _ScrollPage(self.side, width=278, padding=(12, 10))
        section.content.columnconfigure(0, weight=1)
        return section

    def heading(self, form, text):
        label(form, text, 15, True, "#164c89").grid(
            row=form.grid_size()[1], column=0, sticky="ew", pady=(8, 5)
        )

    def tip(self, form, text):
        widget = label(form, text, 12, False, MUTED, wraplength=245)
        widget.grid(row=form.grid_size()[1], column=0, sticky="ew", pady=(3, 6))
        return widget

    def select(self, form, options, key):
        widget = ttk.Combobox(
            form,
            values=list(options.values()),
            state="readonly",
            style="System.TCombobox",
            font=theme.font(14),
            width=20,
        )
        widget.current(list(options).index(key))
        widget.grid(row=form.grid_size()[1], column=0, sticky="ew", pady=3)
        return widget

    def entry(self, form, name, unit, value):
        group = tk.Frame(form, bg=WHITE)
        group.grid(row=form.grid_size()[1], column=0, sticky="ew", pady=2)
        label(group, name).pack(side="left")
        label(group, unit, 12, False, MUTED, width=4).pack(side="right")
        var = tk.StringVar(self, f"{value:g}")
        box = ttk.Entry(group, width=9, style="System.TEntry", font=theme.font(14), textvariable=var)
        box.pack(side="right", padx=4)
        return var

    def sub(self, form):
        area = tk.Frame(form, bg=WHITE)
        area.columnconfigure(0, weight=1)
        area.grid(row=form.grid_size()[1], column=0, sticky="ew")
        return area

    def native_panel(self):
        f = self.pc.content
        if not self.native:
            self.tip(f, "当前拓扑没有单相 HERIC 闭环。可使用 PWR_SIM_YS 或打开已有记录。")
            return
        cfg = sim.normalize(self.data.get(sim.ROUTE, {}).get(self.top))
        p = self.data["power"][self.top]
        env = sil.normalize(self.data.get(sil.ROUTE, {}).get(self.top))
        self.heading(f, "01    试验方式")
        self.mode = self.select(f, sim.MODES, "run")
        self.mode.bind("<<ComboboxSelected>>", lambda _: self.update_fields())
        self.tip(
            f,
            f"单相 HERIC   /   {p['bus_v']:g} V   /   {p['ac_fs_khz']:g} kHz\nF7 扫描  →  F9 算法  →  F12 内置 C\n{sil.MODELS[env['model']]}   ·   {env['precision']} 位",
        )
        self.heading(f, "02    IINV 采样")
        self.memory = self.select(f, sim.MEMORY, cfg["memory"])
        self.vars["shift_us"] = self.entry(f, "整帧触发后移", "µs", cfg["shift_us"])
        self.tip(f, "F7 偏移上叠加，仅本试验生效。")
        self.pages = {}
        for key, heading in (
            ("fault", "故障注入"),
            ("matrix", "独立扫描 ± 偏差"),
            ("tune", "整定目标"),
            ("all", "试验约束"),
        ):
            sub = self.pages[key] = self.sub(f)
            self.heading(sub, heading)
            if key == "fault":
                self.fault = self.select(sub, sim.FAULTS, cfg["fault"])
                self.fault.bind("<<ComboboxSelected>>", lambda _: self.update_fields())
            for k, name, unit, *_ in sim.FIELDS[1:]:
                parent = (
                    "matrix"
                    if k in ("span_pct", "l_pct")
                    else "fault"
                    if k in ("start_ms", "length_us", "stall_us", "bias_lsb")
                    else "tune"
                    if k == "target_hz"
                    else "all"
                )
                if parent == key:
                    self.vars[k] = self.entry(sub, name, unit, cfg[k])
                    if k in ("stall_us", "bias_lsb"):
                        setattr(self, k + "_row", sub.grid_slaves(row=sub.grid_size()[1] - 1)[0])
        self.tip(f, "参数只用于试验。采用整定仅写入 F9 带宽，原始硬件保持不变。")
        ttk.Button(f, text="将试验设置记入工程", style="System.TButton", command=self.keep).grid(
            row=f.grid_size()[1], column=0, sticky="ew", pady=4
        )
        self.pc.connect_widgets()
        self.update_fields()

    def update_fields(self):
        mode = list(sim.MODES)[self.mode.current()]
        for key, panel in self.pages.items():
            if key in (mode, "all") or key == "matrix" and mode == "tune":
                panel.grid()
            else:
                panel.grid_remove()
        for key in ("stall", "bias"):
            row = getattr(self, "stall_us_row" if key == "stall" else "bias_lsb_row")
            if list(sim.FAULTS)[self.fault.current()] == key:
                row.grid()
            else:
                row.grid_remove()
        self.action.configure(text="运行" + sim.MODES[mode])
        self.pc.canvas.yview_moveto(0)

    def external_panel(self):
        f = self.ext.content
        self.heading(f, "01    本机独立安装")
        self.path_tip = self.tip(f, str(self.installed or "未找到独立安装。请选择目录。"))
        ttk.Button(f, text="选择 PWR_SIM_YS 目录", style="System.TButton", command=self.choose).grid(
            row=f.grid_size()[1], column=0, sticky="ew", pady=4
        )
        self.heading(f, "02    电路来源")
        self.demo = self.select(f, pwr_link.DEMOS, "buck")
        self.demo.bind("<<ComboboxSelected>>", lambda _: self.update_demo())
        self.demo_tip = self.tip(f, "")
        sub = self.auto = self.sub(f)
        self.heading(sub, "Buck  ·  3P3Z 自动设计")
        self.target = self.entry(sub, "目标交越", "Hz", 7000.0)
        self.pm = self.entry(sub, "目标相位裕度", "°", 55.0)
        self.points = self.select(sub, {48: "48 点 · 快速", 120: "120 点 · 常规", 240: "240 点 · 精细"}, 48)
        self.tip(sub, "依次测原环路、被控对象与候选环路。生成 C99 头文件和系数。耗时约几十秒至数分钟。")
        self.heading(f, "03    记录与许可")
        self.tip(f, "运行前选择结果根目录，每次在独立子目录保留波形。可打开已有 WFS 或时间序列 CSV。")
        self.tip(f, "仅选择可信的本机安装。外部程序按原项目非商业许可运行，商业使用请先向作者取得书面授权。")
        self.update_demo()
        self.ext.connect_widgets()

    def update_demo(self):
        mode = list(pwr_link.DEMOS)[self.demo.current()]
        self.demo_tip.config(
            text="取工程所选 PV 支路、预充母线和等效负载。固定占空比，按 F7 回放 IB 电流。仅限直流耦合、MOSFET 和连续电流。"
            if mode in ("pv1", "pv2")
            else "运行原版求解器。四个参考算例使用原项目硬件参数，结果不会写入 PCS 工程。"
        )
        if list(pwr_link.DEMOS)[self.demo.current()] == "tune":
            self.auto.grid()
        else:
            self.auto.grid_remove()

    def show_engine(self):
        pcs = self.engine.current() == 0
        self.pc.pack_forget()
        self.ext.pack_forget()
        (self.pc if pcs else self.ext).pack(fill="both", expand=True)
        if pcs and self.native:
            self.update_fields()
        else:
            self.action.config(text="运行 PWR_SIM_YS" if not pcs else "当前工程不支持")
        self.action.state(["disabled" if self.future or pcs and not self.native else "!disabled"])

    def toggle(self):
        if self.side.winfo_manager():
            self.side.grid_remove()
            self.fold.config(text="参数 ›")
        else:
            self.side.grid()
            self.fold.config(text="收起 ‹")

    def results_panel(self):
        body = ttk.Frame(self.body)
        body.grid(row=0, column=1, sticky="nsew")
        line = tk.Frame(body, bg=WHITE, padx=8, pady=7)
        line.pack(fill="x")
        label(line, "查看工况", 13, True).pack(side="left")
        self.which = sv.picker(line, 23, self.select_trial)
        self.source = label(line, "等待运行", 13, False, MUTED)
        self.source.pack(side="left", fill="x", expand=True, padx=4)
        self.adopt = ttk.Button(line, text="采用候选到 F9", style="SystemMini.TButton", command=self.accept)
        self.adopt.pack(side="right", padx=3)
        self.adopt.state(["disabled"])
        cards = ttk.Frame(body)
        cards.pack(fill="x", pady=(5, 7))
        self.cards = []
        for i in range(4):
            cards.columnconfigure(i, weight=1, uniform="card")
            card = tk.Frame(cards, bg=WHITE, padx=11, pady=6)
            card.grid(row=0, column=i, sticky="ew", padx=(0 if not i else 5, 0))
            name = label(card, "", 12, False, MUTED)
            name.pack(fill="x")
            value = label(card, "—", 19, True, [sv.BLUE, sv.TEAL, "#334d6c", "#804514"][i])
            value.pack(fill="x")
            self.cards.append((name, value))
        book = self.tabs = ttk.Notebook(body)
        book.pack(fill="both", expand=True)
        self.scope = sv.Scope(book, self.notify)
        self.timing, self.bode, self.matrix, self.help = [
            ttk.Frame(book, style="SystemCard.TFrame") for _ in range(4)
        ]
        for page, name in zip(
            (self.scope, self.timing, self.bode, self.matrix, self.help),
            ("示波器", "采样与 PWM", "环路扫频", "工况与验收", "计算方法"),
        ):
            book.add(page, text=name)
        self.timeline = label(self.timing, "", 13, False, MUTED, padx=10, pady=8)
        self.timeline.pack(fill="x")
        self.timeline.bind("<Configure>", lambda e: self.timeline.config(wraplength=max(180, e.width - 20)))
        self.events = table(
            self.timing,
            [
                ("锁存 µs", 83),
                ("就绪 µs", 83),
                ("完成 µs", 83),
                ("装载 µs", 83),
                ("ADC 码", 62),
                ("比较值", 60),
                ("装载情况", 80),
                ("错过首沿", 74),
                ("残差 µV", 73),
                ("注入", 68),
            ],
        )
        self.events.bind("<Double-1>", lambda _: self.jump())
        self.events.bind("<Return>", lambda _: self.jump())
        self.fra_top = tk.Frame(self.bode, bg=WHITE, padx=9, pady=5)
        self.fra_top.pack(fill="x")
        self.to_fra = ttk.Button(
            self.fra_top, text="存入 F10", command=self.store_fra, style="SystemMini.TButton"
        )
        self.to_fra.pack(side="right")
        self.fra_tip = label(self.fra_top, "", 13, True, "#174a72")
        self.fra_tip.pack(side="left", fill="x", expand=True)
        self.fra_tip.bind("<Configure>", lambda e: self.fra_tip.config(wraplength=max(e.width - 5, 160)))
        self.bode_plot = sv.figure(self.bode)
        self.compare = table(
            self.matrix,
            [
                ("工况", 153),
                ("有功 W", 74),
                ("峰值 A", 74),
                ("THD %", 72),
                ("交越 Hz", 75),
                ("PM °", 65),
                ("GM dB", 69),
                ("命中", 54),
                ("约束", 72),
            ],
            5,
        )
        self.compare.bind("<Double-1>", lambda _: self.jump_trial())
        self.compare.bind("<Return>", lambda _: self.jump_trial())
        self.check_tip = label(self.matrix, "", 13, False, MUTED, padx=10, pady=5)
        self.check_tip.pack(fill="x")
        self.check_tip.bind("<Configure>", lambda e: self.check_tip.config(wraplength=max(160, e.width - 20)))
        self.checks = table(
            self.matrix, [("判据", 130), ("本次", 94), ("约束", 110), ("单位", 65), ("判定", 85)], 6
        )
        docs = _ScrollPage(self.help, width=470, padding=(22, 12))
        docs.pack(fill="both", expand=True)
        for idx, (title, text) in enumerate(
            zip(
                ("C 闭环", "换路残差", "事件窗口", "正交注入", "扫频边界", "采用候选", "示波器"),
                (
                    *sim.METHOD,
                    "上、下窗可分别选通道。拖选后显示上窗时间加权统计，右键复位。导入 CSV 时首列须为 time_s、time_ms、time_us 或 time_ns，后续列用 _A、_V、_mA 等单位。正偏移把台架曲线向右平移。差值为上窗信号减叠加信号。",
                ),
            )
        ):
            label(docs.content, f"{idx + 1}    {title}", 16, True, sv.BLUE).pack(fill="x", pady=(10, 5))
            w = label(docs.content, text, 14)
            w.pack(fill="x")
            docs.wrap(w, margin=65)
        docs.connect_widgets()

    def notify(self, message):
        self.note.set(message)

    def settings(self):
        return sim.normalize(
            dict(
                memory=list(sim.MEMORY)[self.memory.current()],
                fault=list(sim.FAULTS)[self.fault.current()],
                **{k: v.get() for k, v in self.vars.items()},
            )
        )

    def choose(self):
        folder = filedialog.askdirectory(parent=self, title="选择可信的 PWR_SIM_YS 独立安装目录")
        if folder:
            try:
                pwr_link.installation(folder)
            except ValueError as exc:
                self.notify(str(exc))
                return
            self.installed = Path(folder)
            self.path_tip.config(text=str(self.installed))

    def busy(self, on):
        if on:
            self.spinner.start(15)
        else:
            self.spinner.stop()
        for widget in (self.action, self.import_button, self.scope_button, self.save_button):
            widget.state(["disabled" if on else "!disabled"])
        self.adopt.state(["disabled"])
        self.stop_button.state(["!disabled" if on else "disabled"])
        self.engine.configure(state="disabled" if on else "readonly")
        if not on:
            self.show_engine()
            self.actions()

    def start(self):
        if self.future is not None:
            return
        self.timer = None
        self.cancel = Event()
        try:
            self.is_pcs = self.engine.current() == 0
            if self.is_pcs:
                if not self.native:
                    return
                settings = self.settings()
                self.pending = deepcopy(self.data)
                mode = list(sim.MODES)[self.mode.current()]
                self.future = WORKER.submit(
                    sim.execute, self.pending, mode, settings, cancel=self.cancel, progress=self.progress.put
                )
            else:
                pwr_link.installation(self.installed)
                mode = list(pwr_link.DEMOS)[self.demo.current()]
                params = (
                    (float(self.target.get()), float(self.pm.get()), (48, 120, 240)[self.points.current()])
                    if mode == "tune"
                    else ()
                )
                if self.destination is None:
                    folder = filedialog.askdirectory(
                        parent=self, title="选择原版输出根目录，每次运行自动新建子目录"
                    )
                    if not folder:
                        return
                    self.destination = Path(folder)
                self.future = WORKER.submit(
                    pwr_link.run,
                    self.installed,
                    mode,
                    self.destination,
                    self.cancel,
                    self.progress.put,
                    *params,
                    data=deepcopy(self.data) if mode in ("pv1", "pv2") else None,
                )
        except (ValueError, OSError) as exc:
            self.notify(str(exc))
            return
        self.busy(True)
        self.notify("正在运行，已显示的曲线属于上一次试验。")
        self.timer = self.after(60, self.poll)

    def stop(self):
        if self.cancel:
            self.cancel.set()
            self.notify("正在停止本次试验…")

    def poll(self):
        self.timer = None
        while not self.progress.empty():
            self.notify("正在运行   /   " + self.progress.get() + "     ·    当前显示上一次记录")
        if not self.future.done():
            self.timer = self.after(85, self.poll)
            return
        try:
            result = self.future.result()
            if self.cancel.is_set():
                raise ValueError("已停止。")
            if self.is_pcs:
                self.output, self.snapshot, self.external = result, self.pending, None
                self.which["values"] = [t["label"] for t in result["trials"]]
                index = result["selected"] or (1 if result["mode"] == "fault" else 0)
                self.which.current(index)
                self.select_trial()
                page = {"run": self.scope, "fault": self.scope, "matrix": self.matrix, "tune": self.bode}[
                    result["mode"]
                ]
                self.tabs.select(page)
                if result["message"]:
                    self.notify(result["message"])
            else:
                self.show_external(result)
        except Exception as exc:
            self.notify(f"本次未更新结果　{exc}")
        finally:
            self.future = None
            self.cancel = None
            self.busy(False)

    def show_external(self, result):
        self.output = self.snapshot = None
        self.external = result
        self.which["values"] = ["原版基线", "3P3Z 整定后"] if result["curves"] else [result["title"]]
        self.which.current(len(result["signals"]) - 1)
        self.select_trial()
        self.tabs.select(self.bode if result["curves"] else self.scope)

    def actions(self):
        ok = self.output is not None and self.future is None
        valid = (
            ok
            and self.output["selected"] == self.index
            and not self.output["settings"]["shift_us"]
            and sim.fingerprint(self.data) == self.output["project_sha256"]
        )
        self.adopt.state(["!disabled" if valid else "disabled"])
        self.save_button.state(["!disabled" if ok else "disabled"])
        self.scope_button.state(["!disabled" if self.scope.signals and self.future is None else "disabled"])
        self.to_fra.state(
            ["!disabled" if ok and self.output["trials"][self.index].get("curve") else "disabled"]
        )

    def set_cards(self, items):
        for (title, body), (name, value) in zip(self.cards, items):
            title.config(text=name)
            body.config(text=value)

    def select_trial(self):
        idx = self.which.current()
        if idx < 0:
            return
        if self.output and "error" in self.output["trials"][idx]:
            self.notify(self.output["trials"][idx]["error"])
            self.which.current(self.index)
            return
        self.index = idx
        for tree in (self.events, self.compare, self.checks):
            clear(tree)
        curves = []
        if self.output:
            trials = self.output["trials"]
            t = trials[idx]
            r = t["run"]
            i, m, q, c, probe = r["info"], r["metrics"], r["quality"], t["curve"], r["probe"]
            cfg = self.output["settings"]
            window = None
            if t["fault"]:
                a = cfg["start_ms"] * 0.001
                window = (a, a + cfg["length_us"] * 1e-6)
            self.source.config(
                text=f"C · {r['native']['environment']['precision']} 位   /   {i['sample_hz'] / 1000:g} kSa/s   /   {i['pwm_hz'] / 1000:g} kHz"
            )
            self.set_cards(
                [
                    ("并网有功", f"{m['grid_w'] / 1000:+.3f} kW"),
                    ("L1 峰值", f"{probe['peak_a']:.2f} A"),
                    ("电流 THD", fmt(q["i_thd_pct"]) + " %"),
                    ("相位裕度", fmt(c.get("worst_pm_deg")) + " °"),
                ]
            )
            self.scope.load(
                lab_scope.pcs_signals(r), lab_scope.pcs_signals(trials[0]["run"]) if idx else None, r, window
            )
            self.show_timing(r)
            for n, trial in enumerate(trials):
                if "error" in trial:
                    self.compare.insert(
                        "",
                        "end",
                        iid=str(n),
                        values=[trial["label"], "失败", *(["—"] * 6), "异常"],
                        tags="warn",
                    )
                    continue
                u, cr = trial["run"], trial["curve"]
                vals = (
                    u["metrics"]["grid_w"],
                    u["probe"]["peak_a"],
                    u["quality"]["i_thd_pct"],
                    sim.vf.crossing(cr),
                    cr.get("worst_pm_deg"),
                    cr.get("worst_gm_db"),
                )
                self.compare.insert(
                    "",
                    "end",
                    iid=str(n),
                    values=(
                        trial["label"],
                        *map(fmt, vals),
                        len(u["probe"]["hits_us"]),
                        "满足" if trial["accepted"] else "需复核",
                    ),
                    tags="ok" if trial["accepted"] else "warn",
                )
                if cr and n in (0, idx):
                    curves.append((trial["label"], cr))
            self.compare.selection_set(str(idx))
            self.compare.see(str(idx))
            self.check_tip.config(text=f"{t['label']}   ·   双击上表行切换。" + "  ".join(r["notes"]))
            for a in t["checks"]:
                self.checks.insert(
                    "",
                    "end",
                    values=(
                        a["label"],
                        fmt(a["value"]),
                        a["op"] + fmt(a["limit"]),
                        a["unit"],
                        "满足" if a["ok"] else "需复核",
                    ),
                    tags="ok" if a["ok"] else "warn",
                )
            self.notify(
                ("本工况 8 项约束满足" if t["accepted"] else "存在待复核项")
                + "   ·   "
                + "  ".join(r["notes"] or ["选「开关与采样」拖动相位，或双击时序记录查看对应波形。"])
            )
            if cfg["shift_us"]:
                self.notify(
                    f"已临时后移 {cfg['shift_us']:g} µs。请先在 F7 设置实际偏移，清零临时后移再整定。"
                )
            if not c:
                curves = []
        elif self.external:
            result = self.external
            signals = result["signals"][idx]
            self.scope.load(
                signals, result["signals"][0] if idx else None, buck=result.get("mode") in ("buck", "tune")
            )
            self.source.config(text=result["title"])
            self.timeline.config(
                text="时序表对应 PCS 工程的 IINV 中断。原版算例请查看示波器中的 ADC 与 PWM 通道。"
            )
            self.check_tip.config(text="外部波形不套用 PCS 验收标准，原版扫频曲线见「环路扫频」。")
            s = next(iter(signals.values()))
            a, b = s.t[0], s.t[-1]
            stats = lab_scope.measure(s, max(a, b - 0.001), b)
            self.set_cards(
                [
                    ("可用通道", str(len(signals))),
                    ("记录长度", f"{(b - a) * 1000:.4g} ms"),
                    ("首通道末 1 ms 均值", fmt(stats["mean"]) + " " + s.unit),
                    ("首通道末 1 ms 峰峰值", fmt(stats["pp"]) + " " + s.unit),
                ]
            )
            curves = list(zip(("原始环路", "整定后复扫"), result["curves"]))
            note = f"独立记录   ·   {result['folder']}"
            pv = result.get("pv")
            if pv:
                self.set_cards(
                    [
                        ("目标均值", fmt(pv["current_a"]) + " A"),
                        ("末八周期均值", fmt(pv["measured_mean_a"]) + " A"),
                        ("理想纹波", fmt(pv["ideal_pp_a"]) + " A"),
                        ("仿真纹波", fmt(pv["measured_pp_a"]) + " A"),
                    ]
                )
                self.timeline.config(
                    text=f"IB{pv['branch']}　{pv['adc_rate_hz']:g} Sa/s　{pv['adc_bits']} 位　锁存 {pv['capture_us']:g} µs　"
                    f"灵敏度 {pv['gain_v_a'] * 1000:.4g} mV/A。只回放采样，无 ISR 控制。"
                )
                for n, (time, code) in enumerate(zip(signals["code"].t, signals["code"].y)):
                    self.events.insert(
                        "",
                        "end",
                        iid=str(n),
                        values=(
                            f"{time * 1e6:.3f}",
                            "—",
                            "—",
                            "—",
                            int(code),
                            "—",
                            "采样回放",
                            "—",
                            "—",
                            "—",
                        ),
                    )
                note = f"伏秒复核前 {pv['initial_mean_a']:.4f} A，选用后偏差 {pv['mean_error_pct']:+.2f}%　·　{pv['limits']}　{result['folder']}"
            if result.get("details", {}):
                note += "   ·   " + (
                    "采用回退设计，需复核实际交越和裕度。"
                    if result["details"].get("fallback_used")
                    else "已复扫。"
                )
            self.notify(note)
        sv.bode(self.bode_plot, curves)
        self.fra_tip.config(
            text="\n".join(
                f"{name}　fc {fmt(sim.vf.crossing(c))} Hz　PM {fmt(c['worst_pm_deg'])}°　GM {fmt(c['worst_gm_db'])} dB"
                + (f"　ρ {c['radius']:.5f}" if "radius" in c else f"　饱和 {c.get('saturated', 0)} 点")
                for name, c in curves
            )
            or "当前记录无可用扫频，请查看工况说明。"
        )
        self.actions()

    def show_timing(self, r):
        p, m, i = r["probe"], r["metrics"], r["info"]
        self.timeline.config(
            text=f"{i['pin']}　ADC {i['lane']} #{i['rank']}　前路 {p['previous']}　相邻残差上界 {fmt(p['adjacent_lsb'])} LSB　"
            f"装载 {m['applied']} / {m['samples']}　丢样 {m['dropped']}　错过首沿 {m['late']}　注入 {len(p['hits_us'])} 次。双击定位波形。"
        )
        hits = set(p["hits_us"])
        target = None
        for n, (event, s) in enumerate(zip(r["events"], p["adc"])):
            row = dc.event_row(event)
            fault = any(t in hits for t in row[:2] + (row[3],))
            vals = tuple("—" if x is None else f"{x:.3f}" if isinstance(x, float) else x for x in row)
            self.events.insert(
                "",
                "end",
                iid=str(n),
                values=(*vals, f"{1e6 * (s[4] - s[3]):+.2f}", "命中" if fault else ""),
                tags=("warn",) if fault or event.status in ("忙丢样", "被覆盖") else (),
            )
            if fault and target is None:
                target = str(n)
        if target:
            self.events.selection_set(target)
            self.events.see(target)

    def jump_trial(self):
        if self.compare.selection():
            self.which.current(int(self.compare.selection()[0]))
            self.select_trial()

    def jump(self):
        if not self.events.selection() or not self.output:
            return
        r = self.output["trials"][self.index]["run"]
        mid = r["events"][int(self.events.selection()[0])].capture / 1e12
        dt = 6 / r["info"]["sample_hz"]
        self.scope.view.current(0)
        self.scope.main.current(self.scope.keys.index("actual"))
        self.scope.lower.current(self.scope.keys.index("code"))
        self.scope.region = (mid - dt, mid + dt)
        self.scope.draw()
        self.tabs.select(self.scope)

    def keep(self):
        if self.future:
            return
        try:
            self.data.setdefault(sim.ROUTE, {})[self.top] = self.settings()
            self.changed()
            self.notify("已记录试验设置。请保存工程。整定前请用当前设置重新计算。")
            self.actions()
        except ValueError as exc:
            self.notify(str(exc))

    def accept(self):
        try:
            if not self.output or self.future or self.output["selected"] != self.index:
                raise ValueError("请先完成整定并选中通过复验的候选。")
            if (
                self.settings() != self.output["settings"]
                or self.output["settings"]["shift_us"]
                or sim.fingerprint(self.data) != self.output["project_sha256"]
            ):
                raise ValueError("工程、时序或约束有变化，请重新整定。")
            cfg = self.output["trials"][self.index]["run"]["config"]
            self.apply(deepcopy(cfg))
            self.actions()
            self.notify(
                f"已将带宽 {cfg['bandwidth_hz']:.3f} Hz 写入 F9。图中仍为本次原始对照，关闭后可撤销。"
            )
        except ValueError as exc:
            self.notify(str(exc))

    def store_fra(self):
        trial = self.output["trials"][self.index]
        records = self.data[fra.ROUTE].setdefault(self.top, {})
        if "iinv" in records and not messagebox.askyesno(
            "替换 IINV 扫频", "用当前仿真曲线替换 F10 的 IINV 记录？", parent=self
        ):
            return
        records["iinv"] = export.measurement(trial)
        self.changed()
        self.actions()
        self.notify("F10 已记录本次 IINV 环路和控制器快照，来源标记为仿真。")

    def open_file(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("波形记录", "*.wfs *.csv")])
        if path:
            try:
                wfs = path.lower().endswith(".wfs")
                signals = lab_scope.read_wfs(path) if wfs else lab_scope.read_csv(path)
                self.show_external(
                    dict(
                        title=Path(path).name,
                        folder=Path(path).parent,
                        files=[Path(path)] if wfs else [],
                        signals=[signals],
                        curves=[],
                    )
                )
            except (ValueError, OSError) as exc:
                self.notify(str(exc))

    def open_scope(self):
        try:
            if not self.installed:
                self.choose()
            if self.external and self.external["files"]:
                paths = list(self.external["files"])
                if self.external["curves"]:
                    paths.extend(self.external["folder"] / p for p in ("before.csv", "after.csv"))
            else:
                path = Path(tempfile.mkdtemp(prefix="pcs-scope-")) / "capture.wfs"
                lab_scope.write_wfs(path, self.scope.signals, "PCS")
                paths = [path]
            pwr_link.open_scope(self.installed, paths)
            self.notify(f"已请求原版示波器读取 {paths[0]}")
        except (ValueError, OSError) as exc:
            self.notify(str(exc))

    def save(self):
        if not self.output:
            return
        path = filedialog.asksaveasfilename(
            parent=self,
            initialfile="PCS_联合仿真.zip",
            defaultextension=".zip",
            filetypes=[("联合仿真结果包", "*.zip")],
        )
        if path:
            try:
                export.write(path, self.snapshot, self.output)
                self.notify(f"结果包已保存。解压后打开联合仿真记录。 {path}")
            except (OSError, ValueError) as exc:
                self.notify(str(exc))

    def destroy(self):
        self.stop()
        if self.timer:
            self.after_cancel(self.timer)
        if self.scope.delayed:
            self.scope.after_cancel(self.scope.delayed)
        super().destroy()
