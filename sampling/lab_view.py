"""Desktop front panel for the same headless lab plans."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
from queue import SimpleQueue
from threading import Event
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

from . import lab_batch as batch, lab_presets, project
from .display import screen_font as F
from .instruments import DIVS

NAVY = "#10273f"
BG = "#f0f5fb"
BLUE = "#1065db"
INK = "#142e49"
MUTED = "#4d6481"
COLORS = {
    "pass": "#00735d",
    "fail": "#bb3533",
    "error": "#b64a0a",
    "unrated": MUTED,
    "cancelled": MUTED,
}
PRESETS = {
    "check": (
        "并网与漏电保护",
        "核对并网功率、母线纹波和桥臂重叠，1800 ms 注入漏电并核对封锁时间。",
    ),
    "stress": (
        "四相 BDC 故障复测",
        "四相并网、漏电联锁与附加死区。最后一项用于复现母线欠压，按正常并网条件验收。",
    ),
    "sweep": (
        "母线电容选值",
        "比较 2200、2720、3300 µF，在通过全部判据的候选中找出母线纹波最小的一项。",
    ),
    "tune": (
        "电流环 Kp 扫描",
        "每个 Kp 都要通过并网和漏电复验。在合格候选中找出逆变电感峰值最小的一项。",
    ),
}


def open_panel(bench):
    bench.pause()
    if bench.calculating or not bench.trial:
        bench.app.status.set("请等待当前工程计算完成。")
        return
    panel = getattr(bench, "auto_panel", None)
    if panel and panel.winfo_exists():
        panel.lift()
        return panel
    bench.auto_panel = Panel(bench)
    return bench.auto_panel


class Panel(tk.Toplevel):
    def __init__(self, b):
        super().__init__(b)
        self.b = b
        self.transient(b.app.root)
        self.title("AI 自动化试验  ·  虚拟电力电子实验室")
        self.configure(bg=BG)
        self.geometry(
            f"{min(1050, self.winfo_screenwidth() - 60)}x{min(705, self.winfo_screenheight() - 100)}"
        )
        self.minsize(820, 550)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.stop = Event()
        self.future = None
        self.timer = None
        self.rows = []
        self.out = None
        self.plan = None
        self.data = deepcopy(b.app.data)
        self.data["prototype"] = deepcopy(b.cfg)
        self.source = b.trial.source
        self.compiler = b.trial.compiler
        self.queue = SimpleQueue()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Destroy>", self.cleanup, add=True)

        def bar(color=BG, pad=16, py=8, side="top"):
            frame = tk.Frame(self, bg=color, padx=pad, pady=py)
            frame.pack(side=side, fill="x")
            return frame

        def label(parent, text, fg=INK, px=14, bold=False, side="left", **kw):
            w = tk.Label(
                parent,
                text=text,
                font=F(self, px, bold),
                bg=parent["bg"],
                fg=fg,
                anchor="w",
                **kw,
            )
            w.pack(side=side)
            return w

        def btn(parent, title, command, primary=False, side="left"):
            w = tk.Button(
                parent,
                text=title,
                command=command,
                font=F(self, 14, primary),
                bg=BLUE if primary else "#e4edf7",
                fg="white" if primary else INK,
                bd=0,
                relief="flat",
                cursor="hand2",
                padx=14,
                pady=7,
            )
            w.pack(side=side, padx=3)
            return w

        h = bar(NAVY, py=15)
        label(h, "AI 自动化试验", "white", 21, True)
        label(h, "双 DSP   /   C 固件   ·   工程副本", "#9ed9ff", 14, side="right")
        top = bar("white", py=13)
        self.choice = ttk.Combobox(
            top,
            values=[v[0] for v in PRESETS.values()] + ["自定义清单"],
            width=21,
            font=F(self, 15, True),
            state="readonly",
        )
        self.choice.pack(side="left", padx=(0, 6))
        self.choice.current(0)
        self.choice.bind("<<ComboboxSelected>>", self.choose)
        self.editbtn = btn(top, "编辑清单", self.edit)
        self.importbtn = btn(top, "载入清单", self.load)
        self.go = btn(top, "▶  运行试验", self.run, True, "right")
        self.cancel = btn(top, "停止", self.cancel_run, side="right")
        self.caption = label(bar(), "", MUTED, 14, wraplength=760, justify="left")
        self.progress = ttk.Progressbar(self, maximum=1)
        self.progress.pack(fill="x", padx=16)
        foot = bar("white", py=12, side="bottom")
        self.replay = btn(foot, "在示波器复测", self.restore, True, "right")
        self.window = ttk.Combobox(foot, state="readonly", width=21, font=F(self, 13))
        self.window.pack(side="right", padx=5)
        self.html = btn(
            foot, "打开报告", lambda: os.startfile(self.out / "report.html")
        )
        self.folder = btn(foot, "数据目录", lambda: os.startfile(self.out))
        self.debug = btn(foot, "调试此项", self.diagnose)
        self.debug.config(state="disabled")
        self.note = label(
            bar(side="bottom"), "", MUTED, 13, wraplength=770, justify="left"
        )
        self.message = label(bar(), "", BLUE, 15, True)
        self.detail = tk.Text(
            self,
            height=5,
            bg="#e4edf7",
            fg=INK,
            bd=0,
            padx=14,
            pady=8,
            font=F(self, 14),
            wrap="word",
        )
        self.detail.pack(side="bottom", fill="x", padx=16)
        frame = tk.Frame(self, bg="white")
        frame.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        scroll = ttk.Scrollbar(frame)
        scroll.pack(side="right", fill="y")
        cols = ["case", "status", "watts", "ripple", "fault", "reason"]
        style = ttk.Style(self)
        style.configure(
            "AI.Treeview",
            font=F(self, 14),
            rowheight=max(35, self.b.app.font_size + 17),
        )
        style.configure("AI.Treeview.Heading", font=F(self, 13, True))
        self.tree = tree = ttk.Treeview(
            frame,
            columns=cols,
            show="headings",
            selectmode="browse",
            height=4,
            style="AI.Treeview",
            yscrollcommand=scroll.set,
        )
        for k, title, width in zip(
            cols,
            ("工况", "验收", "周期有功 / W", "纹波 / Vpp", "故障 / ms", "原因"),
            (266, 85, 108, 100, 99, 142),
        ):
            tree.heading(k, text=title)
            tree.column(
                k, width=width, anchor="w" if k == "case" else "center", minwidth=60
            )
        for key, c in COLORS.items():
            tree.tag_configure(key, foreground=c)
        tree.pack(fill="both", expand=True)
        scroll.configure(command=tree.yview)
        tree.bind("<<TreeviewSelect>>", self.details)
        tree.bind("<Double-1>", lambda e: self.restore())
        self.custom = None
        self.choose()
        self.grab_set()

    def choose(self, _=None):
        i = self.choice.current()
        if i == len(PRESETS) and self.custom is None:
            self.choice.current(0)
            self.edit()
            return
        if i < len(PRESETS):
            k = list(PRESETS)[i]
            self.plan = lab_presets.example(k)
            text = PRESETS[k][1]
        else:
            self.plan = self.custom
            text = (
                "使用当前工程副本。清单仅指定试验条件，不从清单读取其他工程或外部代码。"
            )
        self.caption.config(text=text)
        self.note.config(
            text="额定 6 kW 示例限值可在清单中调整。"
            + ("使用当前已载入的自编固件。" if self.source else "使用内置固件。")
            + "每次运行单独保存，原工程不变。"
        )
        self.rows = []
        self.out = None
        self.tree.delete(*self.tree.get_children())
        rows = batch.expand(self.plan)
        for i, (_, case) in enumerate(rows):
            self.tree.insert(
                "",
                "end",
                iid=str(i),
                values=(case["name"], "待运行", "—", "—", "—", "—"),
            )
        self.progress.config(value=0, maximum=len(rows))
        self.message.config(text=f"待运行   /   {len(rows)} 项", fg=BLUE)
        self.window.set("")
        self.window.config(values=[])
        self.describe(
            "选择工况可查看测量窗口和判据。运行后双击已完成的工况，可把该工况载入工作台。"
        )
        self.busy(False)

    def describe(self, text):
        self.detail.config(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("end", text)
        self.detail.config(state="disabled")

    def load(self):
        f = filedialog.askopenfilename(
            parent=self,
            title="载入试验条件，沿用当前工程",
            filetypes=[("JSON", "*.json")],
        )
        if f:
            try:
                self.set_plan(batch.parse(f))
            except (ValueError, OSError, TypeError) as e:
                messagebox.showerror("清单无效", str(e), parent=self)

    def set_plan(self, plan):
        for _, c in batch.expand(plan):
            batch.limits(c)
            batch.windows(c)
        self.custom = {**plan, "project": "base.json"}
        self.choice.current(len(PRESETS))
        self.choose()

    def edit(self):
        dlg = tk.Toplevel(self)
        dlg.title("编辑自动化试验清单")
        dlg.transient(self)
        dlg.geometry(f"750x{min(670, self.winfo_screenheight() - 100)}")
        dlg.grab_set()

        def close():
            dlg.destroy()
            self.grab_set()

        dlg.protocol("WM_DELETE_WINDOW", close)

        def apply():
            try:
                self.set_plan(batch.loads(editor.get("1.0", "end")))
                close()
            except (ValueError, TypeError) as exc:
                messagebox.showerror("请检查清单", str(exc), parent=dlg)

        ttk.Button(dlg, text="应用清单", command=apply).pack(side="bottom", pady=10)
        tk.Label(
            dlg,
            text="以当前工程为基准。ms 为毫秒，limits 为闭区间，单侧不限填 null。",
            font=F(self, 14),
            padx=10,
            pady=10,
        ).pack()
        sb = ttk.Scrollbar(dlg)
        sb.pack(side="right", fill="y")
        editor = tk.Text(
            dlg,
            bg="#112339",
            fg="#ecf4ff",
            insertbackground="white",
            font=("Consolas", -16),
            undo=True,
            padx=14,
            pady=10,
            yscrollcommand=sb.set,
        )
        sb.config(command=editor.yview)
        editor.pack(fill="both", expand=True)
        editor.insert("1.0", json.dumps(self.plan, ensure_ascii=False, indent=2))

    def busy(self, flag):
        for w in (self.go, self.editbtn, self.importbtn):
            w.config(state="disabled" if flag else "normal")
        self.choice.config(state="disabled" if flag else "readonly")
        self.cancel.config(state="normal" if flag else "disabled")
        row = self.selected()
        self.debug.config(state="normal" if not flag and row and not self.source and row["inputs"].get("scenario","dsp_run")=="dsp_run" else "disabled")
        self.html.config(
            state="normal"
            if not flag and self.out and (self.out / "report.html").is_file()
            else "disabled"
        )
        self.folder.config(
            state="normal" if self.out and self.out.exists() else "disabled"
        )
        self.replay.config(
            state="normal" if not flag and self.selected() else "disabled"
        )

    def run(self, out=None):
        if self.future:
            return
        if out is None:
            path = filedialog.askdirectory(
                parent=self, title="选择保存位置，自动创建独立的试验目录"
            )
            if not path:
                return
            out = Path(path) / datetime.now().strftime("PCS-%Y%m%d-%H%M%S-%f")
        self.choose()
        self.out = Path(out)
        self.stop.clear()
        self.busy(True)
        self.message.config(text="正在运行   /   1")
        self.note.config(text=str(self.out))
        self.future = self.pool.submit(
            batch.execute,
            self.data,
            self.plan,
            self.out,
            notify=self.queue.put,
            stop=self.stop.is_set,
            source=self.source,
            compiler=self.compiler,
        )
        self.timer = self.after(70, self.poll)

    def poll(self):
        self.timer = None
        done = self.future.done()
        while not self.queue.empty():
            r = self.queue.get()
            i = str(len(self.rows))
            self.rows.append(r)
            d, m = r.get("dsp", {}), r.get("metrics", {})

            def val(v):
                return "—" if v is None else f"{v:.3f}"

            ripple, star = batch.ripple(r)
            self.tree.item(
                i,
                values=(
                    r["name"],
                    batch.LABEL[r["verdict"]],
                    val(d.get("measured_w")),
                    val(ripple) + star,
                    val(m.get("first_fault_ms")),
                    m.get("reason", "请查看详情"),
                ),
                tags=(r["verdict"],),
            )
            self.tree.selection_set(i)
            self.tree.see(i)
            self.progress.config(value=len(self.rows))
            self.message.config(text=f"已执行   /   {len(self.rows)} 项")
        if not done:
            self.timer = self.after(90, self.poll)
            return
        task, self.future = self.future, None
        try:
            s = task.result()
            count = sum(r["verdict"] == "pass" for r in self.rows)
            self.message.config(
                text=f"{batch.LABEL[s['verdict']]}    ·    通过 {count} / {s['total']} 项",
                fg=COLORS[s["verdict"]],
            )
            self.note.config(
                text="* 取最近运行周期的母线总览峰峰值。周期有功可能保留故障前读数。复测会把所选参数载入当前工作台。"
            )
            if s["best"]:
                self.note.config(
                    text="合格候选中最小值    "
                    + s["best"][0]["name"]
                    + "    "
                    + batch.title(s["best"][0]["objective"])
                    + f" = {s['best'][0]['value']:.5g}"
                )
        except Exception as exc:
            self.message.config(text="执行错误", fg=COLORS["error"])
            self.note.config(text=str(exc))
        self.busy(False)

    def selected(self):
        sel = self.tree.selection()
        if sel and int(sel[0]) < len(self.rows):
            r = self.rows[int(sel[0])]
            if r["status"] == "ok":
                return r

    def diagnose(self):
        from .debug_view import open_debug
        if not self.future and self.selected() and self.source is None:
            open_debug(self.b,self.out/"result.json",int(self.tree.selection()[0])+1)

    def details(self, _=None):
        self.debug.config(state="disabled")
        self.window.set("")
        self.window.config(values=[])
        self.replay.config(state="disabled")
        sel = self.tree.selection()
        if not sel:
            return
        i = int(sel[0])
        if i >= len(self.rows):
            case = batch.expand(self.plan)[i][1]
            self.describe(json.dumps(case, ensure_ascii=False))
            return
        r = self.rows[i]
        lines = r["failures"][:]
        if r["status"] == "ok":
            wins = r["windows"]
            self.window.config(
                values=[f"{k}  ·  {v['ms'][0]} ms" for k, v in wins.items()]
            )
            if wins:
                self.window.current(0)
            if not self.future:
                self.replay.config(state="normal")
                if self.source is None and r["inputs"].get("scenario","dsp_run")=="dsp_run":
                    self.debug.config(state="normal")
            lines += [
                "  ·  ".join(
                    f"{k} = {v:g} µs" for k, v in r["timing"].items() if v is not None
                )
            ]
            for rule in r["rules"]:
                value = rule["value"]
                lines.append(
                    ("✓ " if rule["passed"] else "× ")
                    + batch.title(rule["key"])
                    + "    "
                    + ("—" if value is None else f"{value:.6g}")
                    + f"    [{rule['low'] if rule['low'] is not None else '−∞'}, {rule['high'] if rule['high'] is not None else '+∞'}]"
                )
        self.describe("\n".join(x for x in lines if x) or "已执行，详见完整报告。")

    def restore(self):
        row = self.selected()
        if self.future or not row:
            return
        p = self.out / row["folder"] / "project.json"
        b = self.b
        try:
            if batch.digest(p) != row["files"]["project.json"]:
                raise ValueError("复测工程已被修改。")
            data = project.read(p)
        except (ValueError, OSError) as e:
            messagebox.showerror("复测失败", str(e), parent=self)
            return
        index = self.window.current()
        window = list(row["windows"].values())[index] if index >= 0 else None
        tick = round(sum(window["ms"]) * 5) if window else None

        def ready():
            if not window:
                return
            keys = list(window["signals"])
            b.scope.follow()
            if all(k.endswith("_gate") for k in keys):
                b.all_drives()
            else:
                b.scope.logic = False
                b.combo_signals(keys[:8])
            width = window["ms"][1] - window["ms"][0]
            b.set_zoom(
                min(
                    (i for i, v in enumerate(DIVS) if v >= width - 1e-8),
                    key=lambda i: DIVS[i],
                    default=0,
                )
            )
            b.app.status.set("已复测   ·   " + row["name"] + "    原工程文件未覆盖。")

        self.close()
        b.simulate(
            data["prototype"], tick=tick, power=data["power"]["dc_single"], done=ready
        )

    def cancel_run(self):
        self.stop.set()
        self.cancel.config(state="disabled")
        self.note.config(text="当前工况完成后停止，保留已完成记录。")

    def close(self):
        if self.future:
            self.cancel_run()
            return
        self.destroy()

    def cleanup(self, e):
        if e.widget is self:
            self.stop.set()
            if self.timer:
                self.after_cancel(self.timer)
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.b.auto_panel = None
