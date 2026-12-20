"""A firmware editor and two-clock peripheral inspector for the PCS bench."""

from copy import deepcopy
import math
from pathlib import Path
import queue
import re
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import numpy as np
from . import dsp, prototype as vp, virtual_mcu as vm, native_controller as native
from .bench_view import BLUE, FILL, INK, MUTED, RED, F, label, button
from .bench_logic import Trial

NAVY = "#10263f"
TEAL = "#007766"
AMBER = "#ad5409"
GROUPS = [
    (
        "01   主 DSP",
        "ADC 帧完成后执行 ADC_ISR",
        ("cpu_mhz", "cycles", "irq_delay", "timer_mhz", "wd_us", "tau_i", "gate_ns", "bdc_dead_ns", "bdc_comp", "ron_comp"),
    ),
    (
        "02   辅 DSP",
        "AUX_ISR 独立采样与发布许可",
        (
            "aux_mhz",
            "aux_cycles",
            "aux_boot_ms",
            "heartbeat_ms",
            "latency_us",
            "timeout_ms",
            "leak_ma",
            "debounce",
        ),
    ),
    (
        "03   并网与光伏",
        "L1 电流 PI  ·  双路 Boost",
        ("kp", "ki", "mod_limit", "pv_tau_us", "mppt_ms", "mppt_v", "inv_dead_ns", "inv_comp", "network_ns"),
    ),
]
PARAM = {**vm.FIELDS, **dsp.FIELDS}
ROWS = (
    ("measured_w", "并网有功", "W"),
    ("bridge_rms_a", "L1 逆变电流有效值", "A"),
    ("cf_rms_a", "Cf 支路电流有效值", "A"),
    ("line_rms_a", "L2 并网电流有效值", "A"),
    ("pf", "有符号功率因数", ""),
    ("bus_mean_v", "母线均值", "V"),
    ("bus_pp_v", "母线峰峰值", "V"),
    ("pv_w", "光伏功率", "W"),
    ("bat_a", "电池电流", "A"),
    ("peak_bridge_a", "全程 L1 峰值", "A"),
    ("peak_line_a", "全程 L2 峰值", "A"),
    ("peak_boost_a", "单路 Boost 最大峰值", "A"),
    ("isr_write_us", "主核帧内写回", "µs"),
    ("first_block_us", "双 DSP 首次封锁", "µs"),
    ("main_calls", "主中断执行", "次"),
    ("aux_frames", "辅 ADC 帧数", "帧"),
    ("received", "收到心跳", "帧"),
)


def frame(p, bg="white", **kw):
    return tk.Frame(p, bg=bg, **kw)


def strip(p, bg="white", side="top", **kw):
    w = frame(p, bg, **kw)
    w.pack(fill="x", side=side)
    return w


def table(p, headers, widths, n):
    w = ttk.Treeview(
        p,
        columns=tuple(range(len(headers))),
        show="headings",
        height=n,
        style="DSP.Treeview",
        selectmode="browse",
    )
    for j, (text, width) in enumerate(zip(headers, widths)):
        w.heading(j, text=text, anchor="w")
        w.column(j, width=width, minwidth=40, anchor="w")
    w.tag_configure("odd", background="#f1f6fc")
    w.tag_configure("aux", background="#e4f7f4", foreground=TEAL)
    w.pack(fill="x", padx=10, pady=(3, 7))
    return w


def populate(w, lines):
    w.delete(*w.get_children())
    for i, row in enumerate(lines):
        w.insert("", "end", values=row, tags=("aux" if row[0] == "ILEAK" else "odd" if i % 2 else "",))


def sheet(parent):
    view = tk.Canvas(parent, bg=FILL, highlightthickness=0)
    sb = ttk.Scrollbar(parent, orient="vertical", command=view.yview)
    view.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    view.pack(fill="both", expand=True)
    body = frame(view, FILL)
    item = view.create_window(0, 0, window=body, anchor="nw")
    view.bind("<Configure>", lambda e: view.itemconfigure(item, width=e.width))
    body.bind("<Configure>", lambda _: view.configure(scrollregion=view.bbox("all")))
    return body, view


def shown(x):
    return "—" if x is None or x < 0 else f"{x:.4f}".rstrip("0").rstrip(".")


class DSPStudio(tk.Toplevel):
    def __init__(self, bench):
        super().__init__(bench.app.root)
        self.w = bench
        self.app = bench.app
        self.title("双 DSP  ·  C 固件与逐帧调试")
        self.transient(self.app.root)
        width = min(1270, self.winfo_screenwidth() - 56)
        height = min(840, self.winfo_screenheight() - 104)
        self.geometry(
            f"{width}x{height}+{max(0, (self.winfo_screenwidth() - width) // 2)}+{max(0, (self.winfo_screenheight() - height) // 2 - 16)}"
        )
        self.minsize(min(985, width), min(575, height))
        self.configure(bg=FILL)
        self.busy = False
        self.default = (native.ASSETS / "pcs_sequence.h").read_bytes()
        self.current = bench.trial if bench.trial and "dsp" in bench.trial.cfg else None
        self.before = None
        self.trusted = bench.trial.source if bench.trial else None
        self.compiler = bench.trial.compiler if bench.trial else None
        self.vars = {}
        self.live = None
        self.repaint = None
        self.index = 0
        self.sheets = {}
        self.staged = deepcopy(bench.cfg)
        self.custom_required = self.staged.get("firmware_sha256") if not self.trusted else None
        h = strip(self, NAVY, padx=15, pady=10)
        label(h, "双 DSP", 19, "white", True).pack(side="left", padx=(0, 12))
        self.title_state = label(h, "", 13, "#b7d3f3")
        self.title_state.pack(side="right", padx=(7, 0))
        self.cases = list(vp.SCENARIOS)
        entry = self.staged["scenario"]
        if "dsp" not in self.staged and not self.staged["events"] and entry in ("cycle", "run"):
            entry = "dsp_run"
        self.scene = ttk.Combobox(
            h,
            state="readonly",
            width=24,
            font=F(self, 13, compact=True),
            values=[vp.SCENARIOS[k][0] for k in self.cases],
        )
        self.scene.current(self.cases.index(entry))
        self.scene.pack(side="left", padx=5)
        self.scene.bind("<<ComboboxSelected>>", self.changed)
        self.preset = label(h, "", 12, "#b7d3f3")
        self.preset.pack(side="left", padx=6)
        f = strip(self, "white", "bottom", padx=9, pady=8)
        self.run_button = button(f, "运行并应用   Ctrl + Enter", self.apply, side="right", primary=True)
        self.back = button(f, "返回波形", self.return_to_bench, side="right")
        self.info = label(f, "", 12, MUTED, justify="left", wraplength=max(410, width - 425))
        self.info.pack(side="left", fill="x", expand=True, padx=6)
        f.bind("<Configure>", lambda e: self.info.configure(wraplength=max(300, e.width - 435)))
        s = ttk.Style(self)
        s.configure(
            "DSP.Treeview",
            rowheight=max(24, min(self.app.font_size, 18) + 11),
            font=F(self, 13, compact=True),
        )
        s.configure("DSP.Treeview.Heading", font=F(self, 12, True, compact=True), foreground=INK)
        s.configure("DSP.TNotebook.Tab", font=F(self, 14, True, compact=True), padding=(17, 8))
        self.tabs = ttk.Notebook(self, style="DSP.TNotebook")
        self.tabs.pack(fill="both", expand=True, padx=10, pady=(10, 6))
        pages = []
        for i, name in enumerate(("外设与控制", "C 固件", "逐帧调试", "结果对比")):
            page = frame(self.tabs, FILL)
            self.tabs.add(page, text=name)
            if i == 1:
                pages.append(page)
            else:
                body, view = sheet(page)
                pages.append(body)
                self.sheets[i] = view
        self.setup_page(pages[0])
        self.editor_page(pages[1])
        self.frame_page(pages[2])
        self.compare_page(pages[3])
        self.replace(self.trusted or self.default)
        self.save_base = self.source()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _: self.close())
        self.bind("<Control-Return>", lambda _: self.apply())
        self.bind("<Control-s>", lambda _: self.save_source())
        self.bind("<MouseWheel>", self.wheel, add="+")
        for v in self.vars.values():
            v.trace_add("write", self.changed)
        self.changed()
        self.refresh_results()
        self.grab_set()
        if self.custom_required:
            self.notice("工程只保存了固件摘要。请载入对应的可信 .h 文件，或确认用当前模板替换。", AMBER)
        else:
            self.notice("选工况，运行后可沿波形光标查看每个 ADC 帧。F7 管理扫描顺序、采集时间和引脚。")

    def notice(self, text, color=MUTED):
        self.info.configure(text=text, fg=color)

    def wheel(self, e):
        view = self.sheets.get(self.tabs.index("current"))
        if view and view.yview() != (0.0, 1.0):
            view.yview_scroll(-int(e.delta / 120) * 2, "units")

    def setup_page(self, p):
        card = strip(p, "white", padx=12, pady=7)
        self.preview = label(card, "", 14, BLUE, True, justify="left", wraplength=925)
        self.preview.pack(side="left", fill="x", expand=True)
        button(card, "恢复默认参数", self.defaults, side="right")
        card.bind("<Configure>", lambda e: self.preview.configure(wraplength=max(380, e.width - 180)))
        inner = strip(p, FILL)
        for col, (title, hint, keys) in enumerate(GROUPS):
            inner.columnconfigure(col, weight=1, uniform="group")
            card = frame(inner, padx=13, pady=9)
            card.grid(row=0, column=col, sticky="nsew", padx=(4 if col else 0, 4 if col != 2 else 0), pady=8)
            card.columnconfigure(0, weight=1)
            label(card, title, 16, TEAL if col == 1 else BLUE, True).grid(
                row=0, column=0, columnspan=3, sticky="w"
            )
            label(card, hint, 12, MUTED).grid(row=1, column=0, columnspan=3, sticky="w", pady=(1, 8))
            for i, k in enumerate(keys, 2):
                text, unit, val, *_ = PARAM[k]
                value = self.staged.get("dsp" if k in dsp.FIELDS else "mcu", {}).get(k, val)
                var = self.vars[k] = tk.StringVar(self, f"{value:.15g}")
                name = label(card, text, 13, justify="left")
                name.grid(row=i, column=0, sticky="ew", padx=(0, 5))
                name.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(70, e.width - 4)))
                ttk.Entry(
                    card, textvariable=var, width=9, font=F(self, 14, compact=True), justify="right"
                ).grid(row=i, column=1, pady=4, ipady=3)
                label(card, unit, 12, MUTED).grid(row=i, column=2, padx=(6, 0), sticky="w")
        bottom = strip(p, "white", padx=12, pady=8)
        label(bottom, "一帧内的时序    /    µs", 14, INK, True).pack(anchor="w")
        self.timing = tk.Canvas(bottom, bg="white", height=122, highlightthickness=0)
        self.timing.pack(fill="x")
        self.spec = None
        self.timing.bind("<Configure>", lambda _: self.timeline())
        label(
            bottom,
            "浅蓝为 ADC 扫描，深蓝为主核计算，青色为辅核计算。橙色竖线是各 PWM 的计数归零点。每条时间轴从本核帧首计时。",
            12,
            MUTED,
            wraplength=930,
            justify="left",
        ).pack(anchor="w")
        foot = strip(p, FILL, padx=10, pady=7)
        label(
            foot,
            "控制器为通用行为模型。时钟与周期数决定执行耗时。单相主功率按 PWM 边沿求解，电网相位已知。双击示波器波形观察开关电流。",
            12,
            MUTED,
            wraplength=930,
            justify="left",
        ).pack(anchor="w")

    def defaults(self):
        for k, v in self.vars.items():
            v.set(f"{PARAM[k][2]:g}")

    def settings(self):
        cfg = deepcopy(self.staged)
        key = self.cases[self.scene.current()]
        if key != cfg["scenario"]:
            cfg.update(scenario=key, events=[])
        cfg.pop("firmware_sha256", None)
        for name, fields in (("dsp", dsp.FIELDS), ("mcu", vm.FIELDS)):
            cfg[name] = {}
            for k in fields:
                try:
                    cfg[name][k] = float(self.vars[k].get())
                except ValueError:
                    raise ValueError(f"请为{PARAM[k][0]}填写数字。") from None
        return vp.normalize(cfg)

    def changed(self, *_):
        if self.live:
            self.after_cancel(self.live)
        self.live = self.after(170, self.check)
        key = self.cases[self.scene.current()]
        self.preset.configure(
            text="切换工况将重置附加事件"
            if key != self.staged["scenario"] and self.staged["events"]
            else "主核控制   /   辅核联锁"
        )

    def check(self):
        self.live = None
        try:
            spec = self.spec = vp.prepare(self.app.data, self.settings())
            self.aux_scan = spec["aux_irq"] - float(self.vars["aux_cycles"].get()) / float(
                self.vars["aux_mhz"].get()
            )
            write = spec["end_scan"] + spec["irq_delay"] + spec["isr_us"]
            self.preview.configure(
                fg=TEAL,
                text=f"主核   {spec['sample_us']:g} µs / 帧     写回 {write:.3f} µs     剩余 {spec['sample_us'] - write:.3f} µs      |      辅核   {spec['aux_period']:g} µs / 帧     写回 {spec['aux_irq']:.3f} µs",
            )
        except (ArithmeticError, ValueError, KeyError) as exc:
            self.spec = None
            self.preview.configure(text=str(exc), fg=RED)
        self.timeline()
        self.badge()

    def timeline(self):
        c, p = self.timing, self.spec
        c.delete("all")
        if not p:
            c.create_text(26, 60, text="请先修正参数，再查看时序。", fill=RED, anchor="w", font=F(self, 14))
            return
        x0, x1 = 103, c.winfo_width() - 172
        if x1 <= x0:
            return

        def text(x, y, s, fg=INK):
            c.create_text(x, y, text=s, fill=fg, anchor="w", font=F(self, 12, compact=True))

        for i, (name, period, end, irq, write) in enumerate(
            (
                (
                    "主 ADC",
                    p["sample_us"],
                    p["end_scan"],
                    p["end_scan"] + p["irq_delay"],
                    p["end_scan"] + p["irq_delay"] + p["isr_us"],
                ),
                ("辅 ADC", p["aux_period"], self.aux_scan, p["aux_irq"], p["aux_irq"]),
            )
        ):
            y = 13 if i == 0 else 109
            scale = (x1 - x0) / period
            text(0, y, name)
            c.create_rectangle(x0, y - 7, x1, y + 7, fill="#eef3f8", outline="")
            c.create_rectangle(x0, y - 7, x0 + end * scale, y + 7, fill="#bad8f9", outline="")
            c.create_rectangle(
                x0 + irq * scale if not i else x0 + end * scale,
                y - 7,
                x0 + write * scale,
                y + 7,
                fill=TEAL if i else BLUE,
                outline="",
            )
            text(x1 + 12, y, f"{write:.3f} / {period:g} µs", TEAL if i else BLUE)
        w = p["end_scan"] + p["irq_delay"] + p["isr_us"]
        for i, (name, key) in enumerate(
            (("电池 BDC", "top"), ("并网 INV", "inv_top"), ("光伏 × 2", "pv_top"))
        ):
            y = 37 + 24 * i
            text(0, y, name)
            dt = p[key] / p["timer_mhz"]
            due = (math.floor((w + 1e-7) / dt) + 1) * dt
            scale = (x1 - x0) / p["sample_us"]
            c.create_line(x0, y, x1, y, fill="#abc3d9")
            for n in range(0, 1 + round(p["sample_us"] / dt), max(1, int(p["sample_us"] / dt / 150))):
                x = x0 + n * dt * scale
                if x <= x1 + 0.1:
                    c.create_line(x, y - 6, x, y + 6, fill=AMBER, width=2)
            if due <= p["sample_us"] + 1e-6:
                x = x0 + due * scale
                c.create_oval(x - 4, y - 4, x + 4, y + 4, fill=AMBER, outline="")
            text(x1 + 12, y, f"首帧目标   {due:.3f}", AMBER)

    def editor_page(self, p):
        tools = strip(p, "white", padx=7, pady=4)
        for text, fn in [
            ("打开 .h", self.open_source),
            ("另存 .h", self.save_source),
            ("内置模板", lambda: self.load_confirm(self.default)),
            ("半功率试验", self.half),
            ("选择编译器", self.browse_cc),
        ]:
            button(tools, text, fn)
        self.compiler_label = label(tools, "", 12, MUTED, width=1)
        self.compiler_label.pack(side="left", padx=8, fill="x", expand=True)
        self.show_cc()
        nav = strip(p, "#e7eff9", padx=8, pady=2)
        for fn in ("supervise", "ADC_ISR", "Grid_Current", "MPPT", "bdc_isr", "AUX_ISR"):
            button(nav, fn, lambda key=fn: self.jump(key))
        button(nav, "外设接口", self.hal, side="right")
        self.diagnostic = tk.Text(
            p,
            height=3,
            bg="#f6f9fe",
            fg=INK,
            font=F(self, 12, compact=True),
            bd=0,
            padx=10,
            pady=5,
            wrap="word",
            state="disabled",
        )
        self.diagnostic.pack(side="bottom", fill="x")
        self.log(
            "内置模板可直接运行。修改后由本机 C99 编译器构建。试试将 POWER_SCALE 改为 0.5，再从「结果对比」看并网功率。"
        )
        area = frame(p, NAVY)
        area.pack(fill="both", expand=True)
        sy = ttk.Scrollbar(area)
        sy.pack(side="right", fill="y")
        sx = ttk.Scrollbar(area, orient="horizontal")
        sx.pack(side="bottom", fill="x")
        self.gutter = tk.Canvas(area, bg="#152c47", highlightthickness=0, width=56)
        self.gutter.pack(side="left", fill="y")
        self.mono = ("Consolas", -max(14, min(self.app.font_size + 1, 21)))
        t = self.code = tk.Text(
            area,
            font=self.mono,
            relief="flat",
            borderwidth=0,
            bg="#0f2239",
            fg="#ecf3ff",
            insertbackground="white",
            padx=9,
            pady=5,
            wrap="none",
            undo=True,
            maxundo=300,
            selectbackground="#325b8b",
            tabs=("2c",),
            height=1,
            width=1,
        )
        t.pack(fill="both", expand=True)

        def scroll(*args):
            sy.set(*args)
            self.numbers()

        sy.configure(command=t.yview)
        sx.configure(command=t.xview)
        t.configure(yscrollcommand=scroll, xscrollcommand=sx.set)
        for tag, color in [
            ("keyword", "#91beff"),
            ("call", "#ffcf81"),
            ("comment", "#83bcb7"),
            ("directive", "#b2e99e"),
        ]:
            t.tag_configure(tag, foreground=color)
        t.tag_configure("mark", background="#424967")
        t.bind("<Configure>", lambda _: self.numbers())
        t.bind("<<Modified>>", self.edit)
        t.bind("<Tab>", lambda _: (t.insert("insert", "    "), "break")[-1])
        t.bind("<Control-Return>", lambda _: (self.apply(), "break")[-1])

    def numbers(self):
        if not self.code.winfo_ismapped():
            return
        self.gutter.delete("all")
        pos = self.code.index("@0,0")
        while (line := self.code.dlineinfo(pos)) is not None:
            self.gutter.create_text(
                46, line[1], anchor="ne", text=pos.split(".")[0], font=self.mono, fill="#8faac4"
            )
            pos = self.code.index(pos + " +1line")

    def edit(self, event=None):
        if not self.code.edit_modified():
            return
        self.code.edit_modified(False)
        self.code.tag_remove("mark", "1.0", "end")
        if self.repaint:
            self.after_cancel(self.repaint)
        self.repaint = self.after(200, self.colorize)

    def colorize(self):
        self.repaint = None
        body = self.code.get("1.0", "end-1c")
        pattern = r"(?P<comment>/\*.*?\*/|//[^\n]*)|(?P<directive>^\s*\#[^\n]*)|(?P<keyword>\b(?:double|int|static|void|struct|const|return|if|else|break|switch|case|default|for|enum|typedef|DspIO|Spec)\b)|(?P<call>\b\w+(?=\())"
        tags = {k: [] for k in ("keyword", "call", "comment", "directive")}
        if len(body) < 80000:
            for m in re.finditer(pattern, body, re.S | re.M):
                tags[m.lastgroup].extend((f"1.0+{m.start()}c", f"1.0+{m.end()}c"))
        for k, idx in tags.items():
            self.code.tag_remove(k, "1.0", "end")
            if idx:
                self.code.tag_add(k, *idx)
        self.badge()

    def badge(self):
        if self.busy:
            return
        source = self.source()
        kind = "内置 C" if source == self.default else "自编 C"
        matched = False
        if self.current:
            try:
                cfg = self.settings()
                if source != self.default:
                    cfg["firmware_sha256"] = native.plant_digest(source)
                matched = cfg == self.current.cfg
            except ValueError:
                pass
        self.title_state.configure(
            text=f"{kind}   ·   " + ("已运行" if matched else "待运行"),
            fg="#93e1d7" if matched else "#ffcd87",
        )

    def replace(self, body):
        self.loaded_text = body.decode("utf-8-sig").replace("\r\n", "\n")
        self.loaded_bytes = body
        self.code.delete("1.0", "end")
        self.code.insert("1.0", self.loaded_text)
        self.code.edit_reset()
        self.code.mark_set("insert", "1.0")
        self.code.see("1.0")
        self.code.edit_modified(False)
        self.colorize()

    def source(self):
        text = self.code.get("1.0", "end-1c")
        if text == self.loaded_text:
            return self.loaded_bytes
        return text.encode("utf-8")

    def discard(self):
        return self.source() in (self.save_base, self.trusted, self.default) or messagebox.askyesno(
            "保留修改", "当前编辑内容尚未另存或运行。放弃这些修改吗？", default="no", parent=self
        )

    def load_confirm(self, body):
        if not self.busy and self.discard():
            self.replace(body)
            self.save_base = body
            self.jump("ADC_ISR")
            self.notice("代码已载入，运行并应用后才会替换上一次结果。")

    def jump(self, name=None, line=None):
        t = self.code
        pos = (
            f"{line}.0"
            if line
            else t.search(
                "static " + ("double " if name == "bdc_isr" else "void ") + name + "(", "1.0", stopindex="end"
            )
        )
        if not pos:
            self.notice("当前源码中找不到该函数。", AMBER)
            return
        self.tabs.select(1)
        t.tag_remove("mark", "1.0", "end")
        t.tag_add("mark", pos, pos + " lineend")
        t.mark_set("insert", pos)
        t.yview(pos + " -2lines")
        t.focus_set()

    def half(self):
        if self.busy:
            return
        pos = self.code.search(r"^#define[ \t]+POWER_SCALE[ \t]+", "1.0", regexp=True)
        if not pos:
            self.notice("未找到 POWER_SCALE 宏。可载入内置模板后重试。", AMBER)
            return
        self.code.edit_separator()
        self.code.replace(pos, pos + " lineend", "#define POWER_SCALE 0.5")
        self.code.edit_separator()
        self.jump(line=pos.split(".")[0])
        self.log(
            "仅修改并网指令倍率，工程额定功率保持不变。运行后应观察到功率减半、母线纹波降低，原额定跟踪判据会显示偏离预设。"
        )

    def log(self, text, error=False):
        self.diagnostic.configure(state="normal", fg=RED if error else INK)
        self.diagnostic.delete("1.0", "end")
        self.diagnostic.insert("1.0", text)
        self.diagnostic.configure(state="disabled")

    def hal(self):
        win = tk.Toplevel(self)
        win.transient(self)
        win.title("dsp_io.h  ·  外设接口与约定")
        win.geometry(f"{min(self.winfo_screenwidth() - 70, 970)}x{min(self.winfo_screenheight() - 120, 700)}")
        v = ttk.Scrollbar(win)
        v.pack(side="right", fill="y")
        t = tk.Text(
            win, wrap="word", font=self.mono, bg=NAVY, fg="white", padx=13, pady=10, yscrollcommand=v.set
        )
        v.configure(command=t.yview)
        t.pack(fill="both", expand=True)
        t.insert(
            "end",
            "主核 ADC_ISR 每个主 ADC 帧执行一次，写入四个 PWM 影子寄存器。INV 的 0.5 对应零桥压。\n辅核 AUX_ISR 只读 ILEAK，输出 AUX_PERMIT 并向主核发送心跳。两核各有独立的 mem[32]。\nADC_Read 返回 V 或 A。io->now_us 为任务写回时刻，io->dt 以秒为单位。\nWatch(io,0,x) 和 Watch(io,1,y) 保留内部变量，可在信号库的「给定与控制」中叠加主核变量。\n\n"
            + (native.ASSETS / "dsp_io.h").read_text(encoding="utf-8"),
        )
        t.configure(state="disabled")

        def done():
            win.destroy()
            self.grab_set()

        win.protocol("WM_DELETE_WINDOW", done)
        win.bind("<Escape>", lambda _: done())
        win.grab_set()

    def open_source(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(
            parent=self, title="选择可信的固件源文件", filetypes=[("C 固件", "*.h *.c"), ("所有文件", "*.*")]
        )
        if not path:
            return
        try:
            with open(path, "rb") as f:
                body = f.read(512001)
            vm.verify_source({}, body)
            self.load_confirm(body)
        except (OSError, ValueError) as e:
            self.notice(str(e), RED)

    def save_source(self):
        path = filedialog.asksaveasfilename(
            parent=self, title="保存固件源码", initialfile="pcs_sequence.h", defaultextension=".h"
        )
        if not path:
            return
        try:
            Path(path).write_bytes(self.source())
            self.save_base = self.source()
            self.notice(f"已保存至 {path}", TEAL)
        except OSError as e:
            self.notice(str(e), RED)

    def show_cc(self):
        try:
            cc = native._compiler(self.compiler)
            self.compiler_label.configure(text="C99    " + str(cc))
        except ValueError:
            self.compiler_label.configure(text="编辑后需指定 GCC / Clang，内置固件可直接运行。")

    def browse_cc(self):
        if self.busy:
            return
        p = filedialog.askopenfilename(
            parent=self,
            title="选择本机 C99 编译器",
            filetypes=[("GCC / Clang", "*.exe"), ("所有文件", "*.*")],
        )
        if p:
            self.compiler = Path(p)
            self.show_cc()

    def frame_page(self, p):
        bar = strip(p, "white", padx=7, pady=6)
        button(bar, "波形光标", lambda: self.seek_us(self.current.tick * 100) if self.current else None)
        button(bar, "首个封锁", self.trip)
        button(bar, "首次装载", self.first_load)
        button(bar, "◀ 前帧", lambda: self.render_frame(self.index - 1))
        self.frame_var = tk.StringVar(self, "1")
        v = ttk.Entry(bar, textvariable=self.frame_var, width=8, font=F(self, 13), justify="right")
        v.pack(side="left")
        v.bind("<Return>", self.goto_frame)
        button(bar, "后帧 ▶", lambda: self.render_frame(self.index + 1))
        self.count = label(bar, "", 12, MUTED)
        self.count.pack(side="left", padx=6)
        button(bar, "在波形定位", self.locate, side="right", primary=True)
        self.frame_title = label(p, "", 14, BLUE, True, justify="left", wraplength=930)
        self.frame_title.pack(anchor="w", padx=10, pady=7)
        self.scan = table(
            p,
            ("通道", "引脚 / 队列", "起采 µs", "锁存 µs", "就绪 µs", "原码", "回读"),
            (88, 170, 100, 100, 100, 82, 150),
            9,
        )
        self.aux_text = label(p, "", 13, TEAL, justify="left", wraplength=938)
        self.aux_text.pack(anchor="w", padx=10, pady=(0, 4))
        self.pwm = table(
            p,
            ("PWM", "计数上限", "原 CMP", "新 CMP", "占空比", "计划装载 µs", "装载记录"),
            (94, 112, 91, 91, 104, 135, 176),
            4,
        )
        self.watch_text = label(p, "", 14, INK, True, justify="left", wraplength=944)
        self.watch_text.pack(anchor="w", padx=10, pady=5)
        label(
            p,
            "采样时间相对各自帧首。辅核取主核本帧结束时最近完成的一帧。装载时间为整机绝对时刻，若先触发保护，计划值可能被取消。",
            12,
            MUTED,
            wraplength=940,
            justify="left",
        ).pack(anchor="w", padx=10, pady=(0, 8))

    def goto_frame(self, event=None):
        try:
            self.render_frame(int(self.frame_var.get()) - 1)
        except ValueError:
            self.notice("帧号应为整数。", RED)
        return "break"

    def locate(self):
        if self.current and len(self.current.frames):
            self.w.seek(math.ceil(self.current.frames[self.index, 14] / 100))
            self.w.set_zoom(10)
            self.close()

    def trip(self):
        if not self.current:
            return
        t = self.current.r["dsp"]["first_block_us"]
        if t is None:
            t = self.current.r["metrics"]["first_fault_ms"]
            if t is None:
                self.notice("本次没有封锁或故障。")
                return
            t *= 1000
        frames = self.current.frames
        j = np.searchsorted(frames[:, 14], t, side="left")
        if j and frames[j - 1, 12] == 3 and frames[j - 1, 10] >= t:
            self.render_frame(j - 1)
            self.notice(f"封锁发生在 {t:.3f} µs，当前帧的电池 PWM 已写回，尚未装载。", AMBER)
        else:
            self.seek_us(t, True)
            self.notice(f"封锁或锁定发生在 {t:.3f} µs，已定位到对应主核帧。", AMBER)

    def first_load(self):
        if not self.current:
            return
        idx = np.flatnonzero(self.current.frames[:, 12] == 1)
        if len(idx):
            self.render_frame(idx[0])
        else:
            self.notice("本次没有有效电池桥装载。", AMBER)

    def seek_us(self, t, after=False):
        if not self.current:
            return
        f = self.current.frames
        i = np.searchsorted(f[:, 14], t, side="left" if after else "right")
        self.render_frame(i if after else i - 1)

    def render_frame(self, index):
        tr = self.current
        if tr is None or not len(tr.frames):
            self.frame_title.configure(text="尚无已执行的主核帧。请先运行，确认辅助电源已启动并完成初始化。")
            for w in (self.scan, self.pwm):
                populate(w, [])
            for w in (self.count, self.aux_text, self.watch_text):
                w.configure(text="")
            return
        self.index = int(np.clip(index, 0, len(tr.frames) - 1))
        self.frame_var.set(str(self.index + 1))
        self.count.configure(text=f"/ {len(tr.frames)}")
        p = tr.r["inputs"]
        f = dict(zip(vm.columns(p), tr.frames[self.index]))
        write = f["write_us"]
        status = int(f["status"])
        self.frame_title.configure(
            text=f"主核帧首  {f['trigger_us']:.3f} µs      "
            + ("ISR 停顿，预定写回" if status == 5 else "写回")
            + f"  {write:.3f} µs      帧内  +{write - f['trigger_us']:.3f} µs      BDC  ·  {vm.STATUS[status]}"
        )
        j = np.searchsorted(tr.aux[:, 2], write, side="right") - 1
        aux = dict(zip(dsp.AUX_FRAME, tr.aux[j])) if j >= 0 else None
        if aux:
            tx = "未发送"
            if aux["tx"]:
                tx = (
                    "链路丢弃"
                    if aux["scheduled_delivery_us"] < 0
                    else f"预计到达 {aux['scheduled_delivery_us']:.3f} µs"
                )
            self.aux_text.configure(
                text=f"辅核 #{j + 1}   {'停顿' if aux['halted'] else '完成'} {aux['finish_us']:.3f} µs     GPIO 许可 {int(aux['permit'])}     心跳 {tx}     Watch 0 / 1   {aux['watch0']:.5g} / {aux['watch1']:.5g}"
            )
        else:
            self.aux_text.configure(text="主核帧结束时，辅核尚无已完成帧。")
        rows = []
        pins = tr.r["mcu"]["pins"]
        for name, pin in sorted(pins.items(), key=lambda item: (item[0] == "ILEAK", item[1]["start_us"])):
            gain, offset, step = p.get(name + "_gain"), p.get(name + "_offset"), p["lsb"]
            if name in ("IBAT", "VBUS"):
                k = "i_" if name == "IBAT" else ""
                cap, ready = (p["i_capture"], p["i_ready"]) if k else (p["capture_us"], p["ready_us"])
                gain, offset = p[k + "gain"], p["i_zero" if k else "offset"]
                code = f["i_code" if k else "v_code"]
            else:
                cap, ready = pin["capture_us"], pin["ready_us"]
                if name == "ILEAK":
                    step = p["aux_lsb"]
                    code = aux["code"] if aux else -1
                else:
                    code = f[name + "_code"] if status != 5 else -1
            fb = (code * step - offset) / gain
            qty = (
                f"{1000 * fb:.4g} mA"
                if name == "ILEAK"
                else f"{fb:.6g} " + ("V" if name.startswith("V") else "A")
            )
            rows.append(
                (
                    name,
                    f"{pin['pin']}  ·  {pin['lane']}{pin['rank']}",
                    f"{pin['start_us']:.3f}",
                    f"{cap:.3f}",
                    f"{ready:.3f}",
                    shown(code),
                    qty if code >= 0 else "—",
                )
            )
        populate(self.scan, rows)
        out = []
        for key, top, old, shadow, due, actual in (
            ("BDC", "top", "previous_cmp", "shadow_cmp", "target_us", "applied_us"),
            ("INV", "inv_top", "inv_before", "inv_shadow", "inv_due_us", "inv_applied_us"),
            ("Boost 1", "pv_top", "pv1_before", "pv1_shadow", "pv_due_us", "pv1_applied_us"),
            ("Boost 2", "pv_top", "pv2_before", "pv2_shadow", "pv_due_us", "pv2_applied_us"),
        ):
            value = f[shadow]
            if status == 5:
                value = -1
            ratio = f"{value / p[top]:.3%}" if value >= 0 else "—"
            descr = (
                shown(f[actual]) + " µs"
                if f[actual] >= 0
                else vm.STATUS[status]
                if key == "BDC"
                else "未装载"
                if value >= 0
                else "无写入"
            )
            out.append(
                (
                    key,
                    shown(p[top]),
                    shown(f[old]),
                    shown(value),
                    ratio,
                    shown(f[due]) if value >= 0 else "—",
                    descr,
                )
            )
        populate(self.pwm, out)
        self.watch_text.configure(
            text=f"主核   Watch 0    {f['watch0']:.6g}         Watch 1    {f['watch1']:.6g}        GPIO    {int(f['gpio'])}        ISR    {int(f['main_isr'])}        心跳接收    {int(f['received'])}"
            + ("    ·    保持上次值" if status == 5 else "")
        )

    def compare_page(self, p):
        h = strip(p, "white", padx=10, pady=5)
        self.compare_msg = label(h, "", 13, BLUE, True, wraplength=780, justify="left")
        self.compare_msg.pack(side="left", fill="x", expand=True)
        button(h, "设为基准", self.baseline, side="right")
        self.stats = table(
            p, ("量", "单位", "基准 A", "本次 B", "B − A"), (236, 75, 190, 190, 180), len(ROWS)
        )
        self.differences = label(p, "", 13, INK, wraplength=930, justify="left")
        self.differences.pack(anchor="w", padx=10, pady=5)
        label(
            p,
            "周期指标取最后一次满足时长的连续运行区间末尾的一个工频周期。正功率为并网送出，电池电流正值为放电。空白项代表没有满足条件的记录。",
            12,
            MUTED,
            wraplength=930,
            justify="left",
        ).pack(anchor="w", padx=10, pady=5)

    def baseline(self):
        if self.current:
            self.before = self.current.r
            self.refresh_results()

    def refresh_results(self):
        if self.current:
            self.seek_us(self.current.tick * 100)
        else:
            self.render_frame(0)
        if not self.current:
            self.compare_msg.configure(text="先运行一次双 DSP，再修改参数或固件，比较两次仿真波形的统计值。")
            return
        now = self.current.r

        def desc(r):
            if not r:
                return "首次运行后自动保留基准"
            d = r["dsp"]
            window = (
                f"   {d['window_start_ms']:.1f} ~ {d['window_end_ms']:.1f} ms"
                if "window_start_ms" in d
                else ""
            )
            return f"{vp.SCENARIOS[r['settings']['scenario']][0]}   ·   {r['firmware'][:12]}" + window

        self.compare_msg.configure(text=f"A    {desc(self.before)}\nB    {desc(now)}")

        def fmt(x):
            return "—" if x is None else f"{x:.6f}".rstrip("0").rstrip(".")

        lines = []
        for key, name, unit in ROWS:
            a = self.before["dsp"].get(key) if self.before else None
            b = now["dsp"].get(key)
            diff = b - a if a is not None and b is not None else None
            lines.append((name, unit, fmt(a), fmt(b), fmt(diff)))
        populate(self.stats, lines)
        failed = [k for k, v in now["checks"].items() if not v]
        result = (
            "待复核   " + "、".join(failed)
            if failed
            else "本次为自由试验"
            if now["accepted"] is None
            else "符合工况预设"
        )
        self.differences.configure(text=result + "\n" + dsp.describe(now)[0], fg=AMBER if failed else TEAL)

    def apply(self):
        if self.busy:
            return
        try:
            cfg = self.settings()
            vp.prepare(self.app.data, cfg)
            body = self.source()
            source = None if body == self.default else body
            vm.verify_source({}, source)
            if self.custom_required and native.plant_digest(source) != self.custom_required:
                if not messagebox.askyesno(
                    "固件与工程不一致",
                    "工程保存的固件摘要与当前代码不同。确认改用当前编辑器内容运行并替换吗？",
                    default="no",
                    parent=self,
                ):
                    return
            compiler = native._compiler(self.compiler) if source else None
            if source and (source != self.trusted or not self.w.trial or compiler != self.w.trial.compiler):
                if not messagebox.askyesno(
                    "本机编译并运行",
                    "此 C 代码将以本机用户权限运行，可访问本机文件。仅运行你信任的内容。\n\n"
                    + str(compiler)
                    + "\n固件与宿主 SHA-256  "
                    + native.plant_digest(body)[:20]
                    + "\n\n确认编译并运行这一版吗？",
                    default="no",
                    parent=self,
                ):
                    return
        except (ArithmeticError, ValueError, OSError) as exc:
            self.notice(str(exc), RED)
            return
        data = deepcopy(self.app.data)
        q = queue.Queue()

        def run():
            try:
                q.put(Trial.solve(data, cfg, source=source, compiler=compiler))
            except Exception as exc:
                q.put(exc)

        self.busy = True
        self.run_button.configure(state="disabled")
        self.title_state.configure(text="正在运行…", fg="#ffcd87")
        self.notice("正在构建并执行 C 固件，原试验保留到新结果可用。", BLUE)
        threading.Thread(target=run, daemon=True).start()
        self.after(45, lambda: self.poll(q))

    def poll(self, q):
        try:
            result = q.get_nowait()
        except queue.Empty:
            self.after(45, lambda: self.poll(q))
            return
        self.busy = False
        self.run_button.configure(state="normal")
        if isinstance(result, Exception):
            self.badge()
            msg = str(result)
            self.log(msg, True)
            match = re.search(r"pcs_sequence\.h:(\d+):", msg)
            if match:
                self.jump(line=match[1])
            self.notice("未改变原试验。" + msg[:137], RED)
            return
        if self.before is None and self.current:
            self.before = self.current.r
        self.current = result
        self.trusted = result.source
        self.custom_required = None
        self.staged = deepcopy(result.cfg)
        self.app.data[vp.ROUTE] = deepcopy(result.cfg)
        self.app._update_dirty()
        self.w.show(result)
        self.w.dsp_group()
        self.refresh_results()
        self.badge()
        verdict = {True: "符合预设", False: "偏离预设", None: "自由试验"}[result.r["accepted"]]
        self.log(
            f"运行成功   ·   {verdict}   ·   SHA-256  {result.r['firmware']}\n自编固件请另存 .h 或导出整机试验记录。工程 JSON 仅保存摘要。"
        )
        self.notice(
            f"{verdict}  ·  已应用到仿真台。可查看逐帧调试、结果对比或返回波形。",
            TEAL if result.r["accepted"] is not False else AMBER,
        )
        self.tabs.select(3 if self.before else 2)

    def return_to_bench(self):
        self.close()

    def close(self):
        if self.busy or not self.discard():
            return
        for handle in (self.live, self.repaint):
            if handle:
                self.after_cancel(handle)
        self.grab_release()
        self.destroy()
