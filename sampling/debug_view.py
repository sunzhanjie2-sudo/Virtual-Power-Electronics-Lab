"""One local diagnostic session, isolated from the active project until playback."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
import os
from pathlib import Path
from queue import SimpleQueue
from threading import Event
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

from . import lab_debug, project, lab_batch
from .bench_logic import project_inputs
from .debug_report import LABELS, STAGES, num
from .lab_view import F, NAVY, INK, MUTED, BG, BLUE, COLORS

GREEN = COLORS["pass"]
RED = COLORS["fail"]


def open_debug(b, path=None, index=None):
    b.pause()
    if b.calculating or not b.trial:
        b.app.status.set("请等待当前工程计算完成。")
        return
    old = getattr(b, "debug_panel", None)
    if old and old.winfo_exists():
        if old.future or path is None:
            old.lift()
            return old
        old.destroy()
    try:
        selected = lab_debug.from_case(path, index) if path else None
    except (KeyError, ValueError, OSError, TypeError) as e:
        messagebox.showerror("复现失败", str(e), parent=b)
        return
    b.debug_panel = Panel(b, selected, index)
    return b.debug_panel


class Panel(tk.Toplevel):
    def __init__(self, b, selected, index):
        super().__init__(b)
        self.b = b
        self.selected = selected
        self.future = self.timer = self.out = self.result = None
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.queue = SimpleQueue()
        self.stop = Event()
        self.transient(b.app.root)
        self.title("AI 自主调试  ·  虚拟电力电子实验室")
        w = min(1120, self.winfo_screenwidth() - 38)
        h = min(775, self.winfo_screenheight() - 100)
        self.geometry(f"{w}x{h}")
        self.minsize(min(920, w), min(580, h))
        self.configure(bg=BG)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Destroy>", self.cleanup, add=True)

        def bar(color=BG, pad=10, side="top"):
            f = tk.Frame(self, bg=color, padx=19, pady=pad)
            f.pack(side=side, fill="x")
            return f

        def label(f, text, fg=INK, size=14, bold=False, side="left"):
            t = tk.Label(
                f,
                text=text,
                bg=f["bg"],
                fg=fg,
                font=F(self, size, bold),
                anchor="w",
                justify="left",
            )
            t.pack(side=side)
            return t

        def button(f, txt, cmd, primary=False, side="left"):
            btn = tk.Button(
                f,
                text=txt,
                command=cmd,
                fg="white" if primary else INK,
                bg=BLUE if primary else "#e2ecf7",
                font=F(self, 14, primary),
                bd=0,
                padx=14,
                pady=7,
                cursor="hand2",
            )
            btn.pack(side=side, padx=3)
            return btn

        head = bar(NAVY, 14)
        label(head, "AI 自主调试", "white", 20, True)
        label(head, "     双 DSP   /   并网跟踪   /   死区与导通压降补偿", "#b7cee4")
        label(head, "本地仿真   ·   独立副本", "#69dbc9", 14, True, "right")
        top = bar("white")
        choices = ["当前工程", "四相 BDC 欠压示例"]
        if selected:
            choices.insert(0, f"自动化试验 · 第 {index} 项")
        self.mode = ttk.Combobox(
            top, values=choices, state="readonly", font=F(self, 15), width=23
        )
        self.mode.pack(side="left", padx=(0, 12))
        self.mode.current(
            0
            if selected
            or any(
                b.cfg.get("dsp", {}).get(k, 0) for k in ("bdc_dead_ns", "inv_dead_ns")
            )
            else 1
        )
        self.mode.bind("<<ComboboxSelected>>", self.reset)
        self.go = button(top, "▶  开始调试", self.run, True, "right")
        self.cancel = button(top, "停止", self.cancel_run, side="right")
        self.brief = label(top, "", MUTED)
        self.state = label(bar(pad=12), "", BLUE, 16, True)
        self.progress = ttk.Progressbar(self, mode="indeterminate")
        self.progress.pack(fill="x", padx=19)
        foot = bar("white", 11, "bottom")
        self.html = button(
            foot, "查看报告", lambda: os.startfile(self.out / "report.html")
        )
        self.folder = button(foot, "证据目录", lambda: os.startfile(self.out))
        self.after_btn = button(
            foot, "推荐方案上示波器", lambda: self.restore(True), True, "right"
        )
        self.before_btn = button(
            foot, "原工况上示波器", lambda: self.restore(False), side="right"
        )
        self.info = label(bar(pad=8, side="bottom"), "", MUTED, 13)
        self.test = label(bar("white", 8, "bottom"), "", INK, 14, True)
        self.detail = tk.Text(
            self,
            bg="#e3edf8",
            fg=INK,
            height=3,
            font=F(self, 14),
            wrap="word",
            padx=14,
            pady=10,
            bd=0,
            spacing1=3,
            state="disabled",
        )
        self.detail.pack(side="bottom", fill="x", padx=19, pady=8)
        box = tk.Frame(self, bg="white")
        box.pack(fill="both", expand=True, padx=19, pady=(9, 0))
        style = ttk.Style(self)
        style.configure(
            "Debug.Treeview",
            font=F(self, 14),
            rowheight=max(39, b.app.font_size + 20),
            foreground=INK,
        )
        style.configure("Debug.Treeview.Heading", font=F(self, 13, True))
        self.tree = ttk.Treeview(
            box,
            show="headings",
            style="Debug.Treeview",
            selectmode="browse",
            columns=list("abcdefgh"),
        )
        for k, title, width in zip(
            "abcdefgh",
            [
                "轮次 / 试验",
                "组别",
                "BDC / INV / 压降",
                "均压 V",
                "周期有功 W",
                "末端功率 W",
                "L1 峰值 A",
                "跟踪结果",
            ],
            [176, 72, 146, 86, 114, 114, 98, 152],
        ):
            self.tree.heading(k, text=title)
            self.tree.column(
                k, width=width, anchor="w" if k == "a" else "center", minwidth=58
            )
        for tag, color in (("pass", GREEN), ("fail", RED), ("control", MUTED)):
            self.tree.tag_configure(tag, foreground=color)
        vs = ttk.Scrollbar(box, command=self.tree.yview)
        vs.pack(side="right", fill="y")
        self.tree.config(yscrollcommand=vs.set)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.details)
        self.reset()

    def input(self):
        if self.mode.get() == "当前工程":
            return {
                **deepcopy(self.b.app.data),
                "prototype": deepcopy(self.b.cfg),
            }, None
        if "四相" in self.mode.get():
            return lab_debug.demo(), None
        return self.selected

    def describe(self, text):
        self.detail.config(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("end", text)
        self.detail.config(state="disabled")

    def reset(self, _=None):
        self.rows = []
        self.checks = []
        self.tree.delete(*self.tree.get_children())
        self.out = self.result = None
        data, _ = self.input()
        p = data["power"]["dc_single"]
        d = data["prototype"].get("dsp", {})
        self.brief.config(
            text=f"{p['power_w'] / 1000:g} kW   ·   {p['phases']:g} 相   ·   死区 {d.get('bdc_dead_ns', 0):g} / {d.get('inv_dead_ns', 0):g} ns"
        )
        self.state.config(
            text="复现工况    →    隔离变量    →    修正控制    →    独立复验    →    对比波形",
            fg=BLUE,
        )
        self.describe(
            "选择工程并开始调试。每轮记录首次故障、母线均压和有功偏差。\n补偿列按 BDC、逆变死区与桥臂压降前馈排列。仅对照组临时改变死区，候选保持原功率、时序和保护。"
        )
        self.test.config(
            text="复验项目    并网稳态   /   漏电联锁   /   心跳丢失   /   看门狗   /   光照阶跃"
        )
        self.info.config(
            text="请选择新结果的保存位置。仅在点击示波器复测后切换工作台，原工程文件不会被改写。"
        )
        self.busy(False)

    def busy(self, active):
        self.go.config(state="disabled" if active else "normal")
        self.mode.config(state="disabled" if active else "readonly")
        self.cancel.config(state="normal" if active else "disabled")
        ready = not active and self.result is not None
        for btn in (self.html, self.folder):
            btn.config(state="normal" if ready else "disabled")
        self.before_btn.config(state="normal" if ready and self.rows else "disabled")
        self.after_btn.config(
            state="normal" if ready and self.result["recommendation"] else "disabled"
        )

    def run(self, out=None):
        if self.future:
            return
        data, original = self.input()
        if out is None:
            folder = filedialog.askdirectory(
                parent=self, title="选择保存位置，将新建独立调试目录"
            )
            if not folder:
                return
            out = Path(folder) / datetime.now().strftime("自主调试-%Y%m%d-%H%M%S-%f")
        self.reset()
        self.out = Path(out)
        self.info.config(text=str(self.out))
        self.stop.clear()
        self.busy(True)
        self.progress.config(mode="indeterminate", value=0)
        self.progress.start(14)
        self.future = self.pool.submit(
            lab_debug.execute,
            data,
            self.out,
            original=original,
            notify=self.queue.put,
            stop=self.stop.is_set,
        )
        self.poll()

    def update_log(self, msg):
        self.state.config(text=msg["text"])
        if "row" in msg:
            r = msg["row"]
            self.rows.append(r)
            p = r["params"]
            i = str(r["id"])
            status = (
                "达标"
                if r["tracking_ok"]
                else r["reason"]
                if r["fault_ms"] is not None
                else "跟踪偏差"
            )
            tag = (
                "control"
                if r["stage"] == "control"
                else "pass"
                if r["tracking_ok"]
                else "fail"
            )
            self.tree.insert(
                "",
                "end",
                iid=i,
                values=(
                    f"  {int(i):02d}    " + r["title"],
                    STAGES[r["stage"]],
                    f"{p['bdc_comp']:g} / {p['inv_comp']:g} / " + (f"{p['ron_comp']:g}" if 'ron_comp' in p else "—"),
                    num(r["mean_v"]),
                    num(r["measured_w"]),
                    num(r["end_w"]),
                    num(r["peak_a"]),
                    status,
                ),
                tags=(tag,),
            )
            self.tree.selection_set(i)
            self.tree.see(i)
        if "test" in msg:
            t = msg["test"]
            self.checks.append(
                ("✓ " if t["verdict"] == "pass" else "× ")
                + t["name"]
                .replace("辅核", "")
                .replace("主核", "")
                .replace("与恢复", "")
            )
            self.test.config(text="    ".join(self.checks))

    def details(self, _=None):
        if not self.tree.selection():
            return
        r = self.rows[int(self.tree.selection()[0]) - 1]
        p = r["params"]
        text = f"{r['why']}    死区 {p['bdc_dead_ns']:g} / {p['inv_dead_ns']:g} ns。"
        if r["fault_ms"] is not None:
            text += f"    {r['fault_ms']:g} ms 首发{r['reason']}。"
        if r["balance"] and r["fault_ms"] is not None:
            text += f"    母线储能变化 {r['balance']['delta_j']:+.2f} J"
        if r["failures"]:
            text += "\n" + "  ·  ".join(r["failures"])
        if self.result and self.result.get("selected") == r["id"]:
            text += (
                "\n"
                + self.result["notes"][-1]
                + "    固件副本"
                + self.result["rebuild"]["state"]
            )
        self.describe(text)

    def poll(self):
        self.timer = None
        done = self.future.done()
        while not self.queue.empty():
            self.update_log(self.queue.get())
        if not done:
            self.timer = self.after(90, self.poll)
            return
        self.progress.stop()
        self.progress.config(mode="determinate", value=100)
        try:
            self.result = r = self.future.result()
            count = sum(c["verdict"] == "pass" for c in r["checks"])
            i = r.get("selected")
            line = (
                LABELS[r["outcome"]]
                + f"    ·    {count} / {len(r['checks'])} 项复验通过"
            )
            if i:
                self.tree.selection_set(str(i))
                line += f"    ·    第 {i} 轮    {num(self.rows[0]['end_w'])} → {num(self.rows[i - 1]['end_w'])} W"
                self.details()
            else:
                self.describe("\n".join(r["notes"][-2:]))
            self.state.config(text=line, fg=COLORS[r["verdict"]])
        except Exception as exc:
            self.state.config(text="未执行调试", fg=RED)
            self.describe(str(exc))
        self.future = None
        self.busy(False)

    def restore(self, recommended):
        if self.future or self.b.calculating:
            return
        file = "recommended.json" if recommended else "base.json"
        b = self.b
        try:
            if lab_batch.digest(self.out / file) != self.result["files"][file]:
                raise ValueError("复测工程文件已被更改。")
            data = project.read(self.out / file)
            old = deepcopy(b.app.data)
            old["power"]["dc_single"] = data["power"]["dc_single"]
            if project_inputs(old) != project_inputs(data):
                raise ValueError(
                    "当前工作台与复测工程的硬件配置不同，请通过文件菜单单独打开复测工程。"
                )
        except (ValueError, OSError) as e:
            messagebox.showerror("无法复测", str(e), parent=self)
            return

        def ready():
            b.scope.follow()
            b.scope.logic = False
            b.combo_signals(["bus_v", "grid_w", "branch_a", "bridge_a", "grid_a"])
            b.app.status.set("自主调试复测    ·    " + file + "    原文件未覆盖。")

        tick = round(10 * (self.rows[0]["fault_ms"] or data["prototype"]["duration"]))
        self.close()
        b.simulate(
            data["prototype"], power=data["power"]["dc_single"], tick=tick, done=ready
        )

    def cancel_run(self):
        self.stop.set()
        self.cancel.config(state="disabled")
        self.state.config(text="当前仿真结束后停止，保留已完成记录。")

    def close(self):
        if self.future:
            self.cancel_run()
        else:
            self.destroy()

    def cleanup(self, e):
        if e.widget is self:
            self.stop.set()
            if self.timer:
                self.after_cancel(self.timer)
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.b.debug_panel = None
