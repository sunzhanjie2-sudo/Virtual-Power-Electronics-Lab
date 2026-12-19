"""Inspect one real C interrupt, at a finer resolution than the F5 time slider."""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import numpy as np
from . import native_controller as native, virtual_mcu as vm
from .prototype_view import BLUE, NAVY, TEAL, AMBER, DIM, F, button, label


class PeripheralPanel:
    def __init__(self, w, page):
        self.w, self.page = w, page
        self.frames = None
        self.index = None
        self.vars = {}
        top = tk.Frame(page, bg="white", padx=10, pady=8)
        top.pack(fill="x")
        for key, name in zip(vm.FIELDS, ("PWM 时钟 / MHz", "中断延迟 / µs", "电流时间常数 / µs")):
            label(top, name, 13).pack(side="left", padx=(5, 4))
            var = self.vars[key] = tk.StringVar(page, f"{w.cfg.get('mcu', {}).get(key, vm.FIELDS[key][2]):g}")
            field = ttk.Entry(top, width=7, textvariable=var, font=F(15))
            field.pack(side="left", padx=(0, 6))
            field.bind("<Return>", lambda e: self.apply())
        self.enable = button(top, "启用并重算", self.apply, "SystemPrimary.TButton")
        self.enable.pack(side="left", padx=4)
        self.simple = button(top, "快速模型", self.quick)
        self.simple.pack(side="left", padx=3)
        menu = ttk.Menubutton(top, text="C 固件")
        actions = tk.Menu(menu, tearoff=False)
        actions.add_command(label="另存内置固件模板…", command=self.template)
        actions.add_command(label="加载并编译可信的本地固件…", command=self.load)
        actions.add_command(label="选择 GCC 或 Clang…", command=self.compiler)
        actions.add_separator()
        actions.add_command(label="恢复内置固件", command=lambda: self.change_source(None))
        menu.configure(menu=actions)
        menu.pack(side="right")
        row = tk.Frame(page, bg="#ecf4fc", padx=12, pady=5)
        row.pack(fill="x")
        self.head = label(row, "", 14, BLUE, True, "#ecf4fc")
        self.head.pack(side="left")
        for name, op in (
            ("下一帧 ›", lambda: self.step(1)),
            ("‹ 上一帧", lambda: self.step(-1)),
            ("首次装载", lambda: self.locate(False)),
            ("比较器动作", lambda: self.locate(True)),
        ):
            button(row, name, op).pack(side="right", padx=3)
        self.detail = label(page, "", 13, DIM)
        self.detail.pack(side="bottom", fill="x", padx=14, pady=(0, 8))
        self.conclusion = label(page, "", 14, TEAL, True)
        self.conclusion.pack(side="bottom", fill="x", padx=14, pady=4)
        self.canvas = tk.Canvas(page, bg="white", highlightthickness=0, width=500, height=190)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _: self.draw())

    def change_source(self, source):
        old = self.w.source
        self.w.source = source
        if not self.apply(True):
            self.w.source = old

    def template(self):
        f = filedialog.asksaveasfilename(parent=self.w, initialfile="pcs_sequence.h", defaultextension=".h")
        if f:
            try:
                Path(f).write_bytes((native.ASSETS / "pcs_sequence.h").read_bytes())
                self.w.notify("已保存 C99 模板。supervise 处理整机时序，bdc_isr 返回电池桥上管比较值。")
            except OSError as e:
                self.w.notify(str(e), True)

    def compiler(self):
        f = filedialog.askopenfilename(
            parent=self.w, title="选择本机 GCC 或 Clang", filetypes=[("编译器", "*.exe")]
        )
        if f:
            self.w.compiler = f
            self.w.notify("本次窗口使用编译器 " + f)

    def load(self):
        self.w.pause()
        f = filedialog.askopenfilename(
            parent=self.w, title="选择自行检查过的 C99 固件", filetypes=[("C99 头文件", "*.h")]
        )
        if not f:
            return
        try:
            if Path(f).stat().st_size > 512000:
                raise ValueError("本地固件最大 500 KiB。")
            data = Path(f).read_bytes()
        except (ValueError, OSError) as e:
            self.w.notify(str(e), True)
            return
        if messagebox.askyesno(
            "执行本地 C 代码",
            f"文件将按当前用户权限编译运行。只应选择自己编写或核对过的源码。\n\n{f}\n\n确认运行本次选择的文件？",
            parent=self.w,
            default="no",
        ):
            self.change_source(data)

    def apply(self, replace=False):
        try:
            cfg = {**self.w.cfg, "mcu": vm.normalize({k: float(v.get()) for k, v in self.vars.items()})}
        except ValueError as e:
            self.w.notify("请核对 MCU 的数字输入。" + str(e), True)
            return False
        if replace:
            cfg.pop("firmware_sha256", None)
        if not self.w.run(cfg, play=False, position=self.w.tick if self.w.r else None):
            if self.w.source is not None:
                messagebox.showerror("固件试验失败", self.w.status.cget("text"), parent=self.w)
            return False
        self.w.book.select(self.page)
        self.draw()
        return True

    def quick(self):
        from . import dsp

        try:
            cfg = dsp.quick(self.w.cfg)
        except ValueError as exc:
            messagebox.showwarning("快速模式", str(exc), parent=self.page)
            return
        old = self.w.source
        self.w.source = None
        if not self.w.run(cfg, play=False, position=self.w.tick):
            self.w.source = old
        self.w.book.select(self.page)
        self.draw()

    def update(self, frames):
        self.frames = frames
        self.index = None
        self.enable.configure(text="应用并重算" if frames is not None else "启用并重算")
        self.simple.configure(
            state="normal" if frames is not None or "firmware_sha256" in self.w.cfg else "disabled"
        )
        if frames is not None:
            for k, v in self.vars.items():
                v.set(f"{self.w.cfg['mcu'][k]:g}")

    def current(self):
        if self.index is not None:
            return self.index
        return int(np.searchsorted(self.frames[:, 0], self.w.tick * 100 + 0.00001, side="right") - 1)

    def goto(self, i):
        self.w.pause()
        i = max(0, min(len(self.frames) - 1, i))
        self.w.seek(round(self.frames[i, 0] / 100))
        self.index = i
        self.draw()

    def step(self, inc):
        if self.frames is not None and len(self.frames):
            self.goto(self.current() + inc)

    def locate(self, trip):
        if self.frames is None or not len(self.frames):
            return
        if trip:
            t = self.w.r["mcu"]["comparator_us"]
            if t is None:
                self.w.notify("本次试验没有触发电池电流比较器。")
                return
            self.goto(np.searchsorted(self.frames[:, 0], t, side="right") - 1)
        else:
            idx = np.flatnonzero(self.frames[:, 12] == 1)
            if len(idx):
                self.goto(idx[0])
            else:
                self.w.notify("本次试验没有装载 PWM，检查预充、使能和反馈。")

    def draw(self):
        c = self.canvas
        width, h = c.winfo_width(), c.winfo_height()
        if width < 320 or h < 110:
            return
        c.delete("all")

        def text(x, y, s, color=NAVY, size=14, bold=False, anchor="w"):
            c.create_text(x, y, text=s, anchor=anchor, font=F(size, bold), fill=color)

        if self.frames is None or not self.w.r:
            locked = "firmware_sha256" in self.w.cfg
            self.head.configure(text="等待选择可信固件" if locked else "时序校验　 /　 虚拟 MCU 未启用")
            if locked:
                text(
                    30,
                    40,
                    "此工程记录了自编固件。请在右上角「C 固件」中明确选择同版源码，或恢复内置固件。",
                    AMBER,
                    15,
                    True,
                )
            else:
                text(30, 40, "一次母线采样，经过多久才能改变电池桥的占空比？", BLUE, 19, True)
            for j, (title, body) in enumerate(
                [
                    ("01    ADC 扫描", "沿用 F7 主 MCU 的通道顺序、采集窗、转换时长与整帧中断。"),
                    ("02    C 中断", "读取 IBAT 和 VBUS 的量化结果，计算电流指令和上管比较值。"),
                    ("03    PWM 装载", "计数归零后，新占空比才参与电感电流与母线能量计算。"),
                ]
            ):
                y = 45 + (j + 1) * (h - 69) / 3
                text(30, y, title, TEAL, 16, True)
                text(240, y, body, NAVY, 15)
            self.conclusion.configure(
                text="先点「启用并重算」，再将中断延迟由 0 改为 6 µs，观察装载时刻如何变化。", fg=BLUE
            )
            self.detail.configure(text="电池桥按相分别积分，记录为 100 µs 快照。返回「快速模型」只检查状态时序。")
            return
        i = self.current()
        r = self.w.r
        p, s = r["inputs"], r["mcu"]
        tag = "自编 C" if self.w.source is not None else "内置 C"
        if i < 0:
            self.head.configure(text=tag + "　 /　 等待首帧")
            text(24, 55, "尚无 ADC 帧。接入电池并等待 MCU 初始化，或单击「首次装载」。", BLUE, 16, True)
            self.conclusion.configure(text=f"整段记录　{s['frame_count']} 帧　 /　 已装载 {s['loads']} 次")
            self.detail.configure(text="")
            return
        f = self.frames[i]
        origin = f[0]
        self.head.configure(
            text=f"{tag}　 /　第 {i + 1:,} 帧　 /　起点 {origin / 1000:.4f} ms　 /　{vm.STATUS[int(f[12])]}"
        )
        end = p["sample_us"]
        period = s["period_us"]
        write = f[14] - origin
        first = f[10] - origin if f[10] >= 0 else 0
        span = max(end, first) * 1.035
        left, right = 131, width - 224

        def x(u):
            return left + (right - left) * u / span

        dh = (h - 42) / 5

        def y(j):
            return 29 + (j + 0.5) * dh

        labels = ["IBAT 锁存", "VBUS 锁存", "整帧中断", "PWM 归零", "上管比较值"]
        text(14, 16, "相对时间 / µs", DIM, 12, True)
        for j, k in enumerate(labels):
            if j % 2 == 0:
                c.create_rectangle(0, y(j) - dh * 0.49, width, y(j) + dh * 0.49, fill="#f4f8fc", outline="")
            text(15, y(j), k, NAVY, 14, True)
        for j in range(6):
            xx = x(span / 1.035 * j / 5)
            c.create_line(xx, 29, xx, h - 12, fill="#cfdeed", dash=(3, 4))
            text(xx, 15, f"{span / 1.035 * j / 5:.4g}", DIM, 12, False, "center")

        def band(j, start, stop, color, caption=""):
            yy = y(j)
            r = min(11, dh * 0.29)
            c.create_rectangle(x(start), yy - r, max(x(start) + 2, x(stop)), yy + r, fill=color, outline="")
            if caption:
                text(x(stop) + 7, yy, caption, color, 13, True)

        def val(j, s, color=BLUE):
            text(right + 9, y(j), s, color, 14, True)

        for j, key in enumerate(("i_", "")):
            a = p[key + "capture" + ("_us" if j else "")]
            b = p[key + "ready" + ("_us" if j else "")]
            pin = s["pins"][("IBAT", "VBUS")[j]]
            band(j, 0, pin["start_us"], "#e1eaf4")
            band(j, pin["start_us"], a, "#9ac9fa")
            band(j, a, b, BLUE)
            text(
                x(b) + 7 if b < span * 0.55 else x(a) - 6,
                y(j),
                f"{a:g} → {b:g} µs　{pin['pin'][:10]} · {pin['lane']}{pin['rank']}",
                BLUE,
                13,
                True,
                "w" if b < span * 0.55 else "e",
            )
        val(0, f"{int(f[3])} 码　{(f[3] * p['lsb'] - p['i_zero']) / p['i_gain']:+.3f} A")
        val(
            1,
            f"{int(f[6])} 码　{(f[6] * p['lsb'] - p['offset']) / p['gain']:.3f} V"
            if f[6] >= 0
            else "数据停更",
        )
        start = p["end_scan"]
        band(2, 0, start, "#d5e1ef")
        if p["irq_delay"]:
            band(2, start, start + p["irq_delay"], "#d89231")
        band(2, start + p["irq_delay"], write, TEAL)
        val(2, f"就绪 {start:g}　写回 {write:.4g} µs", TEAL)
        first_edge = period - ((origin - self.frames[0, 0]) % period)
        if f[10] >= 0:
            first_edge = first % period or period
        for j in range(min(180, int(span / period) + 1)):
            u = first_edge + j * period
            if u > span:
                break
            c.create_line(
                x(u),
                y(3) - dh * 0.3,
                x(u),
                y(3) + dh * 0.3,
                fill=TEAL if abs(u - first) < 1e-6 else "#778eaa",
                width=3,
            )
        val(3, f"周期 {period:.4g} µs　TOP {p['top']:.0f}", TEAL)
        if f[12] == 1:
            band(4, write, first, "#e9b45c")
            band(4, first, span, TEAL)
            val(4, f"CMP {f[9]:.0f}　{100 * f[9] / p['top']:.2f} %", TEAL)
            msg = f"写回后再等 {first - write:.4g} µs　 /　 帧起点至生效 {first:.4g} µs　 /　 IBAT 锁存至生效 {first - p['i_capture']:.5g} µs　 /　 电流给定 {f[8]:+.3f} A"
        else:
            val(4, vm.STATUS[int(f[12])], AMBER)
            msg = "当前帧未更新桥臂。点击「首次装载」查看第一笔实际生效的控制量。"
        self.conclusion.configure(text=msg, fg=TEAL if f[12] == 1 else AMBER)
        note = f"全程 {s['loads']:,} 次装载　·　总电感电流峰值 {s['peak_current_a']:.3f} A"
        if s["comparator_us"] is not None:
            note += f"　·　比较器动作 {s['comparator_us'] / 1000:.6f} ms"
        self.detail.configure(text=note + "　 /　浅蓝为采集，深蓝为转换，橙色为等待，绿色为执行或生效。")
