"""Interactive single-timeline PCS bench. Rendering never changes the solved history."""

from bisect import bisect_right
from copy import deepcopy
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import numpy as np
from . import prototype as vp, prototype_report as report, theme

NAVY = "#102942"
BLUE = "#1666c4"
TEAL = "#007970"
AMBER = "#a76017"
RED = "#b93428"
DIM = "#526b80"
PALE = "#e5eff6"

PLOTS = {
    "母线与功率": [(4, "母线", "V", BLUE), (10, "并网", "W", TEAL)],
    "预充与能量": [(7, "预充", "A", AMBER), (8, "累计", "J", TEAL)],
    "电源与采样": [(3, "辅源", "V", TEAL), (5, "ADC", "V", BLUE)],
    "电池与光伏": [(9, "电池", "A", BLUE), (11, "光伏入母线", "W", TEAL)],
    "并网与锁相": [(18, "电网", "V", BLUE), (16, "相差", "°", AMBER)],
    "母线与回读": [(4, "实际", "V", BLUE), (5, "ADC", "V", AMBER)],
    "指令与响应": [(15, "给定", "W", BLUE), (10, "输出", "W", TEAL)],
}
F = theme.font


def picker(p, items, w, i=0):
    box = ttk.Combobox(p, values=tuple(items), state="readonly", width=w, font=F(13))
    box.current(i)
    return box


def button(p, title, func, style="SystemMini.TButton"):
    return ttk.Button(p, text=title, command=func, style=style)


def label(p, title, sz=13, fg=NAVY, bold=False, bg="white"):
    return tk.Label(p, text=title, font=F(sz, bold), fg=fg, bg=bg, anchor="w")


def textview(frame):
    t = tk.Text(
        frame,
        wrap="word",
        font=F(14),
        fg=NAVY,
        padx=18,
        pady=12,
        relief="flat",
        spacing1=5,
        spacing3=5,
        background="white",
        width=10,
        height=5,
    )
    bar = ttk.Scrollbar(frame, command=t.yview)
    bar.pack(side="right", fill="y")
    t.configure(yscrollcommand=bar.set)
    t.pack(side="left", expand=True, fill="both")
    t.tag_configure("h", font=F(16, True), foreground=BLUE)
    t.tag_configure("bad", foreground=RED)
    t.tag_configure("good", foreground=TEAL)
    return t


class PrototypeWindow(tk.Toplevel):
    def __init__(self, parent, data, changed, *, initial_trial=None, on_return=None):
        super().__init__(parent)
        self.record = initial_trial
        self.on_return = on_return
        self.data, self.changed = data, changed
        self.source = initial_trial.source if initial_trial else None
        self.compiler = initial_trial.compiler if initial_trial else None
        self.cfg = vp.normalize(data.get(vp.ROUTE))
        self.a = self.r = None
        self.tick = 0
        self.timer = self.pending = None
        self.updating = False
        self.title("F5　" + vp.TITLE + "　 /　" + data["title"])
        self.geometry(
            f"{min(1420, self.winfo_screenwidth() - 44)}x{min(885, self.winfo_screenheight() - 87)}"
        )
        self.minsize(986, 594)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.grab_set()
        head = tk.Frame(self, bg=NAVY, padx=14, pady=9)
        head.pack(fill="x")
        label(head, "PCS  虚拟样机", 19, "white", True, NAVY).pack(side="left")
        label(head, "   /   整机时序   ·   C99", 13, "#aacadd", False, NAVY).pack(side="left")
        for title, cmd in [
            ("导出记录", self.export),
            ("写入工程", self.commit),
            ("参数与事件", self.configure_run),
        ]:
            button(head, title, cmd, "Workbench.TButton").pack(side="right", padx=4)
        row = ttk.Frame(self, padding=(10, 8, 10, 6))
        row.pack(fill="x")
        self.scene = picker(
            row, [v[0] for v in vp.SCENARIOS.values()], 24, list(vp.SCENARIOS).index(self.cfg["scenario"])
        )
        self.scene.pack(side="left", padx=(0, 5))
        self.scene.bind("<<ComboboxSelected>>", self.choose)
        self.run_btn = button(row, "从头运行", self.run, "SystemPrimary.TButton")
        self.run_btn.pack(side="left", padx=3)
        self.play_btn = button(row, "播放", self.toggle)
        self.play_btn.pack(side="left", padx=3)
        self.speed = picker(row, ["0.1 ×", "0.25 ×", "0.5 ×", "1 ×", "2 ×"], 6, 2)
        self.speed.pack(side="left", padx=2)
        self.action = picker(row, vp.ACTIONS.values(), 15, list(vp.ACTIONS).index("trip"))
        self.inject_btn = button(row, "在此刻注入", self.inject)
        self.inject_btn.pack(side="right")
        self.action.pack(side="right", padx=6)
        self.plug = button(row, "接入电池", self.battery)
        self.plug.pack(side="right", padx=4)
        self.tiles = tk.Frame(self, bg="white", padx=8, pady=6)
        self.tiles.pack(fill="x", padx=11, pady=(0, 6))
        self.tiles.columnconfigure(tuple(range(5)), weight=1, uniform="tile")
        self.indicators = []
        for i, name in enumerate(["当前状态", "母线电压", "电池电流", "并网有功", "当前故障"]):
            label(self.tiles, name, 12, DIM).grid(row=0, column=i, sticky="ew", padx=7)
            t = label(self.tiles, "—", 16, BLUE, True)
            t.grid(row=1, column=i, sticky="ew", padx=7)
            self.indicators.append(t)
        self.status = label(self, "", 13, DIM, False, theme.BG)
        self.status.pack(side="bottom", fill="x", padx=13, pady=(4, 7))
        line = ttk.Frame(self, padding=(10, 5, 10, 0))
        line.pack(side="bottom", fill="x")
        self.clock = label(line, "0.0 ms", 14, NAVY, True, theme.BG)
        self.clock.configure(width=12)
        self.clock.pack(side="left")
        button(line, "下一事件 ›", lambda: self.next_event(1)).pack(side="right", padx=2)
        button(line, "‹ 上一事件", lambda: self.next_event(-1)).pack(side="right", padx=2)
        self.track = ttk.Scale(line, from_=0, to=40000, command=self.scrub)
        self.track.pack(side="left", fill="x", expand=True, padx=6)
        self.book = ttk.Notebook(self)
        self.book.pack(fill="both", expand=True, padx=10)
        pages = []
        for name in ["运行与波形", "虚拟 IO", "虚拟 MCU", "试验判据", "计算方法", "整机拓扑探针"]:
            page = tk.Frame(self.book, bg="white")
            self.book.add(page, text=name)
            pages.append(page)
        from .prototype_mcu_view import PeripheralPanel

        self.mcu = PeripheralPanel(self, pages[2])
        from .prototype_probes import TrialProbes
        self.trial = TrialProbes(self, pages[5])
        self.review = textview(pages[3])
        self.manual = textview(pages[4])
        self.io = ttk.Treeview(
            pages[1], columns=("pin", "cmd", "position", "source"), show="headings", selectmode="none"
        )
        for col, title, width in zip(
            self.io["columns"], ("信号", "命令 / 输入", "实际值", "仿真接口与含义"), (180, 140, 155, 490)
        ):
            self.io.column(col, width=width, anchor="w")
            self.io.heading(col, text=title, anchor="w")
        vs = ttk.Scrollbar(pages[1], command=self.io.yview)
        self.io.configure(yscrollcommand=vs.set)
        vs.pack(side="right", fill="y")
        self.io.pack(fill="both", expand=True)
        self.book.bind("<<NotebookTabChanged>>", self.refresh)
        main = pages[0]
        right = tk.Frame(main, bg="#f3f7fb", width=263)
        right.pack(side="right", fill="y")
        right.pack_propagate(False)
        line = tk.Frame(right, bg="#e5eef7", padx=7, pady=4)
        line.pack(fill="x")
        label(line, "事件记录", 13, NAVY, True, "#e5eef7").pack(side="left")
        self.filter = picker(line, ["关键事件", "全部信号", "命令与触点", "故障与操作"], 12)
        self.filter.pack(side="right")
        self.filter.bind("<<ComboboxSelected>>", self.log)
        self.ledger = ttk.Treeview(right, columns=("time", "event"), show="headings", height=5)
        self.ledger.heading("time", text="ms")
        self.ledger.heading("event", text="单击定位")
        self.ledger.column("time", anchor="center", width=66, stretch=False)
        self.ledger.column("event", width=167)
        bar = ttk.Scrollbar(right, command=self.ledger.yview)
        bar.pack(side="right", fill="y")
        self.ledger.configure(yscrollcommand=bar.set)
        self.ledger.tag_configure("故障", foreground=RED)
        self.ledger.tag_configure("操作", foreground=BLUE)
        self.ledger.tag_configure("触点", foreground=TEAL)
        self.ledger.pack(fill="both", expand=True)
        self.ledger.bind("<ButtonRelease-1>", self.jump)
        self.ledger.bind("<Return>", self.jump)
        left = tk.Frame(main, bg="white")
        left.pack(side="left", fill="both", expand=True)
        top = tk.Frame(left, bg="white", padx=8, pady=5)
        top.pack(fill="x")
        self.plot = picker(top, PLOTS, 13)
        self.plot.pack(side="left")
        self.zoom = picker(top, ["全程", "前后 250 ms", "前后 25 ms", "前后 2 ms"], 12)
        self.zoom.pack(side="left", padx=6)
        for c in (self.plot, self.zoom):
            c.bind("<<ComboboxSelected>>", self.redraw)
        self.origin = label(top, "", 12, DIM)
        self.origin.pack(side="right")
        self.canvas = tk.Canvas(left, bg="white", height=160, width=380, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.redraw)
        self.canvas.bind("<Button-1>", self.pick)
        self.canvas.bind("<B1-Motion>", self.pick)
        self.bind(
            "<space>", lambda e: self.toggle() if e.widget.winfo_class() in ("Toplevel", "Canvas") else None
        )
        self.bounds = (0, 1)
        self.startup = self.after_idle(self.initial)

    def initial(self):
        self.startup = None
        if self.record:
            self.display(self.record, False, self.record.tick)
        else:
            self.run(play=False)
        if "firmware_sha256" in self.cfg:
            self.book.select(self.mcu.page)

    def notify(self, text, bad=False):
        self.status.configure(text=text, fg=RED if bad else DIM)

    def choose(self, _=None):
        key = list(vp.SCENARIOS)[self.scene.current()]
        cfg = {**self.cfg, "scenario": key, "events": []}
        self.run(cfg, play=False)

    def run(self, cfg=None, play=True, position=None):
        from .bench_logic import Trial
        self.pause()
        cfg = self.cfg if cfg is None else cfg
        try:
            record = Trial.solve(self.data,cfg,source=self.source,compiler=self.compiler)
        except (ValueError, OSError, ArithmeticError) as exc:
            self.scene.current(list(vp.SCENARIOS).index(self.cfg["scenario"]))
            self.notify(str(exc), True)
            if self.r is None:
                self.canvas.delete("all")
                self.canvas.create_text(
                    28, 65, text=str(exc), width=530, anchor="nw", fill=RED, font=F(15, True)
                )
            return False
        return self.display(record,play,position)

    def display(self,record,play,position):
        self.record=record
        cfg,a,r=record.cfg,record.a,record.r
        self.cfg, self.a, self.r = cfg, a, r
        self.mcu.update(record.frames)
        self.trial.load(a)
        self.scene.current(list(vp.SCENARIOS).index(cfg["scenario"]))
        self.stop_tick = len(a) - 1
        m = r["metrics"]
        mark = m["first_fault_ms"] or (m["run_ms"] + 50 if m["run_ms"] else 0)
        self.tick = int(position if position is not None else 0 if play else round(mark * 10))
        self.tick = min(self.tick, self.stop_tick)
        self.track.configure(to=self.stop_tick)
        self.log()
        self.explain()
        self.book.select(0)
        p = r["inputs"]
        self.origin.configure(
            text=("双 DSP　·　" if "dsp" in r else "虚拟 MCU　·　" if "mcu" in r else "")
            + f"{p['battery']:g} → {p['target']:g} V　·　{p['power'] / 1000:+g} kW　·　{p['grid_rms']:g} V"
        )
        self.notify(
            f"{report.verdict(r)}　 /　 首次运行 {report.clock(m['run_ms'])}　·　预充 {m['energy_j']:.2f} J　·　末态 {m['terminal']} {m['end_v']:.1f} V　 /　* 命令与反馈不同",
            r["accepted"] is False,
        )
        self.redraw()
        if play:
            self.toggle()
        return True

    def pause(self):
        if self.timer is not None:
            self.after_cancel(self.timer)
        self.timer = None
        self.play_btn.configure(text="播放")

    def toggle(self):
        if self.a is None:
            return
        if self.timer is not None:
            self.pause()
            return
        if self.tick >= self.stop_tick:
            self.tick = 0
        self.last = time.monotonic()
        self.play_btn.configure(text="暂停")
        self.advance()

    def advance(self):
        now = time.monotonic()
        speed = (0.1, 0.25, 0.5, 1, 2)[self.speed.current()]
        self.seek(self.tick + round((now - self.last) * 10000 * speed))
        self.last = now
        if self.tick >= self.stop_tick:
            self.pause()
        else:
            self.timer = self.after(35, self.advance)

    def scrub(self, value):
        if not self.updating and self.r:
            self.pause()
            self.seek(round(float(value)))

    def seek(self, tick):
        if not self.r:
            return
        self.mcu.index = None
        self.tick = max(0, min(self.stop_tick, tick))
        if self.zoom.current() and not self.bounds[0] < self.tick < self.bounds[1]:
            self.redraw()
        else:
            self.refresh()

    def pick(self, e):
        if self.r and 9 <= e.y <= 70 and e.type == tk.EventType.ButtonPress:
            self.trial.tile(e)
            return
        if self.r and e.y > 82:
            self.pause()
            lo, hi = self.bounds
            self.seek(round(lo + (hi - lo) * (e.x - 70) / max(1, self.canvas.winfo_width() - 88)))

    def next_event(self, direction):
        if not self.r:
            return
        self.pause()
        times = self.times if direction > 0 else reversed(self.times)
        self.seek(
            next(
                (t for t in times if (t - self.tick) * direction > 0), self.stop_tick if direction > 0 else 0
            )
        )

    def jump(self, e):
        if self.ledger.selection():
            self.pause()
            self.seek(self.times[int(self.ledger.selection()[0])])

    def log(self, _=None):
        if not self.r:
            return
        self.ledger.delete(*self.ledger.get_children())
        self.times = []
        self.active = -1
        for e in self.r["events"]:
            if (
                e["kind"]
                not in (
                    ("操作", "状态", "故障", "联锁", "触点"),
                    ("操作", "状态", "故障", "联锁", "信号", "触点", "命令"),
                    ("触点", "命令"),
                    ("操作", "故障", "联锁"),
                )[self.filter.current()]
            ):
                continue
            self.ledger.insert(
                "", "end", iid=str(len(self.times)), values=(f"{e['ms']:.1f}", e["text"]), tags=(e["kind"],)
            )
            self.times.append(e["tick"])
        self.refresh()

    def refresh(self, _=None):
        if self.book.index("current") == 2:
            self.mcu.draw()
        if self.a is None:
            return
        row = self.a[self.tick]
        state, reason = int(row[1]), int(row[2])
        self.updating = True
        self.track.set(self.tick)
        self.updating = False
        self.clock.configure(text=f"{row[0]:.1f} ms")
        for i, (cell, s) in enumerate(
            zip(
                self.indicators,
                [
                    vp.STATES[state],
                    f"{row[4]:.2f} V",
                    f"{row[9]:+.2f} A",
                    f"{row[10] * 0.001:+.3f} kW",
                    vp.FAULTS[reason],
                ],
            )
        ):
            cell.configure(text=s, fg=RED if reason and i in (0, 4) else TEAL if i in (0, 4) else BLUE)
        idx = bisect_right(self.times, self.tick) - 1
        if idx != self.active:
            self.active = idx
            if idx >= 0:
                self.ledger.selection_set(str(idx))
                self.ledger.see(str(idx))
            else:
                self.ledger.selection_remove(*self.ledger.selection())
        if self.book.index("current") == 1:
            self.draw_io(row)
        if self.book.index("current") == 5:
            self.trial.refresh()
        if self.book.index("current") != 0:
            return
        c = self.canvas
        c.delete("cursor")
        w = c.winfo_width()
        if w < 160:
            return
        self.schematic(row, w)
        left, right = self.bounds
        x = 70 + (w - 88) * (self.tick - left) / max(1, right - left)
        c.create_line(x, 90, x, c.winfo_height() - 22, fill=AMBER, width=2, dash=(4, 3), tags="cursor")
        for j, (col, title, unit, color) in enumerate(PLOTS[self.plot.get()]):
            y = 91 + j * (c.winfo_height() - 114) / 2
            val = f"{row[col]:.2f} {unit}" if col != 5 or row[6] >= 0 else "未就绪"
            c.create_text(
                72, y, text=title + "　" + val, fill=color, font=F(13, True), tags="cursor", anchor="nw"
            )

    def schematic(self, row, w):
        c = self.canvas
        cmd, pos, io = map(int, row[12:15])
        entries = [
            ("电池", io & 1, "接入", "断开"),
            ("3.3 V", io & 2, f"{row[3]:.2f} V", f"{row[3]:.2f} V"),
            ("BMS", io & 4, "应答", "等待"),
            ("Kpre", pos & 1, "闭合", "断开"),
            ("Kbat", pos & 2, "闭合", "断开"),
            ("BDC", io & 64, "使能", "封锁"),
            ("Kgrid", pos & 4, "闭合", "断开"),
            ("并网桥", io & 128, "使能", "封锁"),
        ]
        step = (w - 14) / len(entries)
        for i, (name, on, yes, no) in enumerate(entries):
            x = 7 + i * step
            mid = x + step / 2
            pending = i in [3, 4, 6] and (cmd ^ pos) & {3: 1, 4: 2, 6: 4}[i]
            color = AMBER if pending else TEAL if on else DIM
            c.create_rectangle(
                x + 4,
                9,
                x + step - 4,
                70,
                fill="#fff5df" if pending else "#e6f5f3" if on else "#f1f5f9",
                outline="",
                tags="cursor",
            )
            c.create_text(mid, 24, text=name, font=F(13, True), fill=NAVY, tags="cursor")
            if i in [3, 4, 6]:
                c.create_line(
                    mid - 18, 41, mid - 9, 41, mid + 8, 41 if on else 34, fill=color, width=2, tags="cursor"
                )
                c.create_line(mid + 8, 41, mid + 18, 41, fill=color, width=2, tags="cursor")
            else:
                c.create_line(mid - 9, 40, mid + 9, 40, width=3, fill=color, tags="cursor")
            c.create_text(
                mid,
                57,
                text=(yes if on else no) + (" *" if pending else ""),
                font=F(12),
                fill=color,
                tags="cursor",
            )

    def redraw(self, _=None):
        if self.a is None:
            return
        c = self.canvas
        w, h = c.winfo_width(), c.winfo_height()
        if w < 190 or h < 175:
            return
        c.delete("all")
        span = (self.stop_tick, 2500, 250, 20)[self.zoom.current()]
        lo, hi = max(0, self.tick - span), min(self.stop_tick, self.tick + span)
        self.bounds = lo, hi
        left, right = 70, w - 18
        for n in range(6):
            x = left + (right - left) * n / 5
            c.create_line(x, 112, x, h - 22, fill=PALE)
            c.create_text(
                x,
                h - 10,
                text=f"{(lo + (hi - lo) * n / 5) / 10:g}",
                anchor="e" if n == 5 else "center",
                fill=DIM,
                font=F(11),
            )
        c.create_text(12, h - 10, text="ms", anchor="w", font=F(12), fill=DIM)
        for e in self.r["events"]:
            if e["kind"] not in ("状态", "故障") or not lo <= e["tick"] <= hi:
                continue
            x = left + (right - left) * (e["tick"] - lo) / (hi - lo)
            c.create_line(x, 81, x, h - 23, fill=RED if e["kind"] == "故障" else "#acc0d3", dash=(2, 4))
        for j, (col, title, unit, color) in enumerate(PLOTS[self.plot.get()]):
            lane = (h - 114) / 2
            top = 112 + j * lane
            bottom = top + lane - 25
            ys = self.a[lo : hi + 1, col]
            low, high = float(ys.min()), float(ys.max())
            if not self.zoom.current():
                low, high = min(low, 0), max(high, 0)
            if high - low < 1e-5:
                high = low + 1
            for k in range(3):
                y = top + (bottom - top) * k / 2
                c.create_line(left, y, right, y, fill=PALE)
                c.create_text(
                    left - 8, y, text=f"{high - (high - low) * k / 2:.4g}", anchor="e", font=F(11), fill=DIM
                )
            # Draw min and max of every horizontal bin in their original time order.
            stride = max(1, len(ys) // max(1, right - left))
            n = len(ys) // stride
            groups = ys[: n * stride].reshape(-1, stride)
            base = np.arange(n) * stride
            indices = np.unique(np.r_[0, base + groups.argmin(1), base + groups.argmax(1), len(ys) - 1])
            points = np.column_stack(
                (
                    left + indices * (right - left) / (hi - lo),
                    bottom - (ys[indices] - low) * (bottom - top) / (high - low),
                )
            )
            c.create_line(*points.ravel().tolist(), fill=color, width=2)
        self.refresh()

    def draw_io(self, v):
        cmd, pos, io = map(int, v[12:15])

        def state(bit):
            return "有效" if io & bit else "无效"

        rows = [
            ("3.3 V", "电池辅助供电", f"{v[3]:.3f} V", "虚拟电源轨，带上升和跌落时间"),
            ("RESET_N", "监控器", state(2), "高电平释放 MCU 复位"),
            ("BMS_OK", "握手", state(4), "模拟应答，不解码 CAN 帧"),
            ("GRID_OK", "电网有效", state(8), f"同步相差 {v[16]:.3f}°"),
            ("TRIP", "硬件输入", state(16), "直接撤销使能，控制任务随后记录"),
            (
                "VBUS",
                f"{v[4]:.3f} V",
                f"{int(v[6])} 码" if v[6] >= 0 else "未就绪",
                f"回读 {v[5]:.3f} V　·　数据{state(32)}",
            ),
        ]
        for key, bit, where in (
            ("Kpre", 1, "预充支路"),
            ("Kbat", 2, "电池主接触器"),
            ("Kgrid", 4, "并网继电器"),
        ):
            rows.append(
                (
                    key,
                    "请求合" if cmd & bit else "请求分",
                    "闭合" if pos & bit else "断开",
                    where + ("　·　命令与反馈不一致" if (cmd ^ pos) & bit else ""),
                )
            )
        rows.extend(
            [
                ("BMS 限流", "额定值的 25%", state(256), "限流时供电不足可导致母线欠压"),
                ("BDC_EN", "母线控制", state(64), f"BDC 向母线 {v[19]:.1f} W"),
                ("INV_EN", f"{v[15]:.0f} W", state(128), f"向电网 {v[10]:.1f} W"),
            ]
        )
        for i, line in enumerate(rows):
            if self.io.exists(str(i)):
                self.io.item(str(i), values=line)
            else:
                self.io.insert("", "end", iid=str(i), values=line)

    def explain(self):
        for text in (self.review, self.manual):
            text.configure(state="normal")
            text.delete("1.0", "end")
        for i, line in enumerate(report.describe(self.r)):
            self.review.insert(
                "end", line + "\n", "h" if i == 0 else "bad" if line.startswith("待复核") else ""
            )
        self.review.insert("end", "\n试验判据\n", "h")
        for name, ok in self.r["checks"].items():
            self.review.insert(
                "end", ("符合" if ok else "复核") + "　" + name + "\n", "good" if ok else "bad"
            )
        for t in report.methods(self.r):
            self.manual.insert("end", t + "\n", "h" if len(t) < 18 else "")
        for text in (self.review, self.manual):
            text.configure(state="disabled")

    def battery(self):
        cfg = {**self.cfg, "scenario": "manual", "events": [dict(ms=20.0, action="on")]}
        self.action.current(list(vp.ACTIONS).index("trip"))
        self.run(cfg)

    def inject(self):
        if not self.r:
            return
        key = list(vp.ACTIONS)[self.action.current()]
        # Keep all planned stimuli. Convert the preset into an explicit replayable script.
        events = [dict(ms=k / 10, action=a) for k, a in vp.timeline(self.cfg)]
        events.append(dict(ms=self.tick / 10, action=key))
        self.run({**self.cfg, "scenario": "manual", "events": events}, True, self.tick)

    def configure_run(self):
        self.pause()
        dialog = tk.Toplevel(self)
        dialog.transient(self)
        dialog.title("样机参数与事件编排")
        dialog.geometry(
            f"{min(930, self.winfo_screenwidth() - 80)}x{min(690, self.winfo_screenheight() - 80)}"
        )
        dialog.minsize(810, 520)
        dialog.grab_set()

        def close():
            dialog.destroy()
            self.grab_set()

        dialog.protocol("WM_DELETE_WINDOW", close)
        top = tk.Frame(dialog, bg=NAVY, padx=14, pady=11)
        top.pack(fill="x")
        label(top, "样机参数与事件编排", 17, "white", True, NAVY).pack(side="left")
        label(top, "硬件额定值继承当前工程　 /　 时间基准 0.1 ms", 13, "#cae3f3", False, NAVY).pack(
            side="right"
        )
        pages = ttk.Notebook(dialog)
        form = ttk.Frame(pages, padding=15)
        script = ttk.Frame(pages, padding=12)
        pages.add(form, text="试验参数")
        pages.add(script, text="事件时间表")
        fields = {}
        for i, (k, (name, unit, _, lo, hi)) in enumerate(vp.FIELDS.items()):
            col = i // 8 * 3
            ttk.Label(form, text=name, font=F(14)).grid(
                row=i % 8, column=col, padx=(8, 5), pady=6, sticky="w"
            )
            var = fields[k] = tk.StringVar(dialog, f"{self.cfg[k]:g}")
            ttk.Entry(form, textvariable=var, width=10, font=F(15)).grid(
                row=i % 8, column=col + 1, padx=5, sticky="ew"
            )
            ttk.Label(form, text=unit).grid(row=i % 8, column=col + 2, padx=(0, 19), sticky="w")
            form.columnconfigure(col + 1, weight=1)
        ttk.Label(
            form,
            text="选择预设会替换事件表。参数用于这次试验，点击「写入工程」后再用 Ctrl+S 保存。",
            foreground=DIM,
        ).grid(row=8, column=0, columnspan=6, pady=10, sticky="w")
        row = ttk.Frame(script)
        row.pack(fill="x", pady=(2, 9))
        ttk.Label(row, text="时刻 / ms").pack(side="left")
        at = tk.StringVar(dialog, f"{self.tick / 10:g}")
        ttk.Entry(row, textvariable=at, width=10, font=F(15)).pack(side="left", padx=8)
        choice = picker(row, vp.ACTIONS.values(), 18, self.action.current())
        choice.pack(side="left")
        table = ttk.Treeview(script, columns=("ms", "action"), show="headings", height=6)
        table.heading("ms", text="仿真时刻 / ms")
        table.heading("action", text="外部输入或操作")
        table.column("ms", width=175, stretch=False, anchor="center")
        rows = vp.timeline(self.cfg)
        original = list(rows)

        def render():
            table.delete(*table.get_children())
            for i, (k, a) in enumerate(rows):
                table.insert("", "end", iid=str(i), values=(f"{k / 10:.1f}", vp.ACTIONS[a]))

        def append():
            try:
                t = float(at.get())
                if not 0 <= t <= 12000 or abs(t * 10 - round(t * 10)) > 1e-7:
                    raise ValueError
            except ValueError:
                messagebox.showerror("时间无效", "请输入 0 至 12000 ms，步距 0.1 ms。", parent=dialog)
                return
            rows.append((round(t * 10), list(vp.ACTIONS)[choice.current()]))
            rows.sort(key=lambda x: x[0])
            render()

        def remove():
            for i in sorted(map(int, table.selection()), reverse=True):
                rows.pop(i)
            render()

        for title, cmd in [
            ("增加", append),
            ("删除选中", remove),
            ("清空", lambda: (rows.clear(), render())),
        ]:
            button(row, title, cmd).pack(side="left", padx=5)
        render()
        bar = ttk.Scrollbar(script, command=table.yview)
        table.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        table.pack(fill="both", expand=True)

        def apply():
            try:
                cfg = {**self.cfg, **{k: float(v.get()) for k, v in fields.items()}}
                if rows == original:
                    cfg.update(scenario=self.cfg["scenario"], events=self.cfg["events"])
                else:
                    cfg.update(scenario="manual", events=[dict(ms=t / 10, action=k) for t, k in rows])
                if self.run(vp.normalize(cfg), play=False):
                    close()
                else:
                    messagebox.showerror("试验未执行", self.status.cget("text"), parent=dialog)
            except ValueError as e:
                messagebox.showerror("检查参数", str(e), parent=dialog)

        foot = ttk.Frame(dialog, padding=10)
        foot.pack(side="bottom", fill="x")
        button(foot, "重算试验", apply, "SystemPrimary.TButton").pack(side="right", padx=6)
        button(foot, "取消", close).pack(side="right")
        pages.pack(fill="both", expand=True, padx=10, pady=(9, 0))

    def commit(self):
        if not self.r:
            return
        self.data[vp.ROUTE] = deepcopy(self.cfg)
        self.changed()
        self.return_record()
        self.notify("试验设置和事件已写入当前工程。关闭样机后按 Ctrl+S 保存。")

    def export(self):
        if not self.r:
            return
        self.pause()
        path = filedialog.asksaveasfilename(
            parent=self,
            title="导出可复算样机记录",
            initialfile="PCS虚拟样机记录.zip",
            defaultextension=".zip",
            filetypes=[("ZIP", ".zip")],
        )
        if path:
            try:
                report.write(path, self.data, self.a, self.r, frames=self.mcu.frames, source=self.source, aux=self.record.aux)
                self.notify("记录已保存。解压后打开虚拟样机试验记录。 " + path)
            except (ValueError, OSError) as e:
                self.notify(str(e), True)

    def return_record(self):
        if self.record is not None and self.on_return and self.r is self.record.r:
            self.record.seek(self.tick)
            self.on_return(self.record)

    def destroy(self):
        if self.startup:
            self.after_cancel(self.startup)
        self.pause()
        self.return_record()
        super().destroy()
