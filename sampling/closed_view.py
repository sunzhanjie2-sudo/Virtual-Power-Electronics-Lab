"""Choose how the existing bench drives the power network and inspect the same trace."""

from copy import deepcopy
import tkinter as tk
from tkinter import ttk
import numpy as np
from . import prototype as vp
from .circuit_view import label, button, INK, BLUE, SUB, TEAL, PAPER, WASH, FONT
from .instruments import DIVS

NAVY = "#102b45"
MODES = ("网络闭环 · 器件与接线", "快速逐开关 · 专用方程")
GROUPS = {
    "逆变电流闭环": (
        (
            "bridge_a",
            "pin_iinv",
            "hold_iinv",
            "adc_iinv",
            "i_read",
            "inv_duty",
            "qh1_gate",
            "qh5_gate",
        ),
        0.5,
    ),
    "直流母线收支": (
        ("net_bdc_a", "pv1_diode_a", "pv2_diode_a", "net_inv_a", "cap_a", "net_kcl_a"),
        0.2,
    ),
    "母线电容与 ESR": (
        ("bus_v", "storage_v", "cap_a", "pin_v", "code", "vbus_feedback"),
        0.5,
    ),
    "漏电与驱动封锁": (
        (
            "leak_input",
            "leak_code",
            "leak_count",
            "permit",
            "dsp_trip",
            "qh1_gate",
            "bdc1_gate",
            "bridge_a",
        ),
        1,
    ),
    "整机上电顺序": (
        (
            "kpre",
            "bat_relay",
            "bus_v",
            "dc_enabled",
            "grid_relay",
            "ac_enabled",
            "grid_w",
        ),
        0,
    ),
}


def show_path(bench, name):
    tr = bench.trial
    if not tr:
        return
    bench.pause()
    bench.scope.follow()
    keys, span = GROUPS[name]
    bench.set_zoom(0)
    bench.select(keys)
    fault = tr.r["dsp"]["first_block_us"]
    if name == "漏电与驱动封锁":
        if fault is not None:
            bench.seek(round(fault / 100))
        else:
            span = 0
    elif span:
        run = tr.r["metrics"]["run_ms"]
        indices = np.flatnonzero(tr.signals["ac_enabled"][2] > 0)
        if run is not None:
            steady = indices[indices >= (run + 30) * 10]
            if len(steady):
                indices = steady[: int(1e4 / tr.r["inputs"]["grid_hz"]) + 1]
        if len(indices):
            bench.seek(int(indices[np.argmax(tr.signals["grid_v"][2][indices])]))
        else:
            span = 0
    bench.set_zoom(DIVS.index(span))
    if "network" in tr.r:
        stats = tr.r["network"]
        bench.app.status.set(
            f"网络闭环   ·   {name}     |     {stats['steps']:,} 个积分步     |     节点电流最大残差 {stats['kcl_peak_a']:.3g} A     |     实验 → 双 DSP 网络闭环 可切换模型。"
        )


def open_panel(bench):
    bench.pause()
    if bench.calculating:
        bench.after_ready = lambda: open_panel(bench)
        bench.app.status.set("当前试验完成后打开网络闭环配置。")
        return
    panel = getattr(bench, "closed_panel", None)
    if panel and panel.winfo_exists():
        panel.lift()
        return panel
    bench.closed_panel = ClosedPanel(bench)
    return bench.closed_panel


class ClosedPanel(tk.Toplevel):
    def __init__(self, bench):
        super().__init__(bench, bg=WASH)
        self.bench = bench
        self.trial = bench.trial
        self.title("双 DSP 网络闭环   ·   虚拟电力电子实验室")
        self.transient(bench.winfo_toplevel())
        self.resizable(False, False)
        self.bind("<Escape>", lambda _: self.destroy())
        cfg = bench.cfg
        current = cfg.get("dsp", {})
        step = current.get("network_ns", 0)
        p = bench.app.data["power"]["dc_single"]
        header = tk.Frame(self, bg=NAVY, padx=22, pady=12)
        header.pack(fill="x")
        label(header, "双 DSP 网络闭环", 22, PAPER, True).pack(side="left")
        label(
            header,
            f"{p['power_w'] / 1000:+g} kW   /   {p['phases']:g} 相 BDC   /   HERIC",
            14,
            "#67e2cf",
            True,
        ).pack(side="right")
        flow = tk.Canvas(self, bg=NAVY, width=694, height=94, highlightthickness=0)
        flow.pack(fill="x")
        for i, (name, desc) in enumerate(
            (
                ("主功率", "Boost · BDC · LCL"),
                ("采样与 ADC", "调理 → 锁存 → 量化"),
                ("主核 + 辅核", "控制 ISR · 保护许可"),
                ("驱动与触点", "装载 · 死区 · 封锁"),
            )
        ):
            x = 20 + 168 * i
            flow.create_rectangle(x, 3, x + 145, 59, fill="#1c405e", outline="#305571")
            flow.create_text(
                x + 72, 19, text=name, fill=PAPER, font=(FONT, -15, "bold")
            )
            flow.create_text(x + 72, 42, text=desc, fill="#b9d1e8", font=(FONT, -12))
            if i < 3:
                flow.create_line(
                    x + 147, 30, x + 166, 30, arrow="last", fill="#65dfcb", width=1.6
                )
        flow.create_line(
            596, 60, 596, 76, 92, 76, 92, 60, arrow="last", fill="#65dfcb", width=1.5
        )
        flow.create_rectangle(249, 65, 439, 88, fill=NAVY, outline="")
        flow.create_text(
            344, 76, text="门极与触点改变功率回路", fill="#65dfcb", font=(FONT, -12)
        )
        body = tk.Frame(self, bg=PAPER, padx=22, pady=14)
        body.pack(fill="x", pady=(0, 1))

        def field(row, col, name, values, choice, width, state="readonly"):
            label(body, name, 13, SUB).grid(row=row, column=col, sticky="w")
            w = ttk.Combobox(
                body, width=width, font=(FONT, -15), values=values, state=state
            )
            w.set(choice)
            w.grid(
                row=row + 1,
                column=col,
                pady=(3, 10),
                padx=(0, 14),
                sticky="ew",
                ipady=2,
            )
            return w

        self.mode = field(0, 0, "功率模型", MODES, MODES[0], 23)
        self.step = field(
            0,
            1,
            "最大步长 / ns",
            ("2000", "1000", "500", "250"),
            f"{step or 2000:g}",
            15,
            "normal",
        )
        self.comp = field(
            0,
            2,
            "桥臂压降前馈 / 倍",
            ("1", "0", "0.5"),
            f"{current.get('ron_comp', 1):g}",
            17,
            "normal",
        )
        self.cases = list(
            dict.fromkeys(
                [
                    cfg["scenario"],
                    "dsp_run",
                    "dsp_leak",
                    "trip",
                    "dsp_shade",
                    "dsp_link",
                    "dsp_watch",
                    "cycle",
                ]
            )
        )
        names = [vp.SCENARIOS[k][0] for k in self.cases]
        self.scene = field(2, 0, "工况", names, names[0], 23)
        self.duration = field(
            2,
            1,
            "记录时长 / ms",
            ("2000", "3000", "4000"),
            f"{cfg['duration']:g}",
            15,
            "normal",
        )
        initial = "漏电与驱动封锁" if cfg["scenario"] == "dsp_leak" else "逆变电流闭环"
        self.group = field(2, 2, "运行后显示", tuple(GROUPS), initial, 17)
        self.mode.bind("<<ComboboxSelected>>", self.update_fields)
        self.scene.bind("<<ComboboxSelected>>", self.update_fields)
        self.hint = label(body, "", 13, TEAL, wraplength=640)
        self.hint.grid(row=4, column=0, columnspan=3, sticky="w")
        self.update_fields()
        status = tk.Frame(self, bg=WASH, padx=22, pady=12)
        status.pack(fill="x")
        tr = bench.trial
        model = (
            "网络闭环"
            if tr and "network" in tr.r
            else "快速逐开关"
            if tr and "dsp" in tr.r
            else "整机时序"
        )
        label(status, "当前记录   /   " + model, 14, INK, True).pack(anchor="w")
        if tr:
            stats = tr.r.get("network")
            suffix = (
                f"     ·     {stats['steps']:,} 步    ·    KCL {stats['kcl_peak_a']:.2g} A"
                if stats
                else ""
            )
            watts = tr.r.get("dsp", {}).get("measured_w")
            value = f"    ·    周期有功 {watts:+.2f} W" if watts is not None else ""
            label(status, tr.r["metrics"]["terminal"] + value + suffix, 14, TEAL).pack(
                anchor="w", pady=3
            )
        label(
            status,
            "本窗口使用当前 PCS 工程。切换工况将清除附加事件，不会读取独立网络编辑器的临时改线。",
            13,
            SUB,
        ).pack(anchor="w")
        self.error = label(status, "", 13, "#b84514", wraplength=641)
        self.error.pack(anchor="w")
        bar = tk.Frame(self, bg=PAPER, padx=16, pady=9)
        bar.pack(fill="x")
        self.submit = button(bar, "▶  运行整机", self.run, bg=BLUE, fg=PAPER, size=15)
        self.submit.pack(side="right")
        button(bar, "取消", self.destroy).pack(side="right", padx=6)
        if tr and "network" in tr.r:
            button(bar, "用当前记录看波形", self.review).pack(side="left")
        self.update_idletasks()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        self.geometry(
            f"+{max(0, (self.winfo_screenwidth() - w) // 2)}+{max(0, (self.winfo_screenheight() - h - 60) // 2)}"
        )

    def update_fields(self, event=None):
        active = self.mode.current() == 0
        for w in (self.comp, self.step):
            w.configure(state="normal" if active else "disabled")
        options = list(GROUPS)
        if not active:
            options.remove("直流母线收支")
            options.remove("母线电容与 ESR")
        self.group.configure(values=options)
        if self.group.get() not in options:
            self.group.current(0)
        if event and event.widget is self.scene:
            self.group.set(
                "漏电与驱动封锁"
                if self.cases[self.scene.current()] == "dsp_leak"
                else "逆变电流闭环"
            )
        self.hint.configure(
            text=(
                "从上电重新积分。1 倍按 MOSFET 导通电阻或 IGBT 与二极管压降补偿，填 0 关闭。步长减半可复核结果。"
                if active
                else "保留原有的逐开关快速模型和采样时序，适合多轮筛查。网络步长与压降前馈仅在网络闭环下生效。"
            )
        )

    def review(self):
        show_path(self.bench, self.group.get())
        self.destroy()

    def run(self):
        b = self.bench
        if b.trial is not self.trial or b.calculating:
            self.error.configure(text="当前记录已变化，请重新打开配置。")
            return
        try:
            cfg = deepcopy(b.cfg)
            choice = self.cases[self.scene.current()]
            if cfg["scenario"] != choice:
                cfg.update(scenario=choice, events=[])
            cfg["duration"] = float(self.duration.get())
            params = cfg.setdefault("dsp", {})
            active = self.mode.current() == 0
            ns = float(self.step.get()) if active else 0
            if active and not 250 <= ns <= 2000:
                raise ValueError("请选择 250 至 2000 ns 的最大步长。")
            params["network_ns"] = ns
            if active:
                params["ron_comp"] = float(self.comp.get())
            cfg = vp.normalize(cfg)
        except ValueError as e:
            self.error.configure(text=f"请检查输入　{e}")
            return
        name = self.group.get()
        self.destroy()
        b.simulate(cfg, force=True, done=lambda: show_path(b, name))
