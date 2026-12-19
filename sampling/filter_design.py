"""Preview feedback capacitance without committing the channel or changing its noise budget limit."""

import tkinter as tk
from tkinter import ttk

from . import theme
from .engineering import quantity
from .model import calculate, feedback_for_cutoff


class FilterDesign(tk.Toplevel):
    def __init__(self, editor):
        super().__init__(editor)
        self.title("按整链截止频率试配 CFB")
        self.transient(editor.winfo_toplevel())
        self.editor = editor
        self.values = dict(editor._last_calc_values)
        self.capacitance = None
        self.resizable(False, False)
        outer = ttk.Frame(self, padding=18)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="反馈电容试配", font=theme.font(19, True)).pack(anchor="w")
        ttk.Label(
            outer,
            text="按整链半功率点求解，计入运放 GBW 和外部 RC。保留原噪声积分上界。",
            font=theme.font(13),
            foreground=theme.MUTED,
        ).pack(anchor="w", pady=(4, 15))
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(0, 12))
        ttk.Label(bar, text="期望整链 −3 dB 频率").pack(side="left")
        self.target = tk.StringVar(self, f"{self.values['bandwidth_hz']:g}")
        field = ttk.Entry(
            bar, textvariable=self.target, width=14, style="System.TEntry", font=theme.font(16)
        )
        field.pack(side="left", padx=8)
        ttk.Label(bar, text="Hz").pack(side="left")
        ttk.Button(bar, text="重新试算", command=self.solve, style="System.TButton").pack(side="right")
        self.grid_view = ttk.Treeview(
            outer, columns=("name", "before", "after", "unit"), show="headings", height=6
        )
        for key, label, width, align in (
            ("name", "计算项", 186, "w"),
            ("before", "试配前", 102, "e"),
            ("after", "试配后", 102, "e"),
            ("unit", "单位", 76, "center"),
        ):
            self.grid_view.heading(key, text=label, anchor=align)
            self.grid_view.column(key, width=width, anchor=align)
        self.grid_view.tag_configure("focus", background="#eaf3ff", foreground="#124f9f")
        self.grid_view.pack(fill="x")
        self.hint = ttk.Label(outer, wraplength=468, font=theme.font(13), justify="left")
        self.hint.pack(fill="x", pady=12)
        self.use = ttk.Button(
            outer, text="放入候选方案", command=self.accept, style="SystemPrimary.TButton"
        )
        self.use.pack(side="right")
        ttk.Button(outer, text="取消", command=self.destroy, style="System.TButton").pack(
            side="right", padx=8
        )
        self.target.trace_add("write", self.invalidate)
        self.bind("<Return>", lambda _e: self.solve())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.solve()
        self.update_idletasks()
        parent = editor.winfo_toplevel()
        self.geometry(
            f"+{parent.winfo_rootx() + max(0, (parent.winfo_width() - self.winfo_width()) // 2)}"
            f"+{parent.winfo_rooty() + max(0, (parent.winfo_height() - self.winfo_height()) // 2)}"
        )
        self.grab_set()
        field.focus_set()
        field.selection_range(0, "end")

    def invalidate(self, *_):
        self.capacitance = None
        self.use.state(["disabled"])
        self.grid_view.delete(*self.grid_view.get_children())
        self.hint.configure(text="按 Enter 试算，可输入 2 kHz。", foreground=theme.MUTED)

    def solve(self):
        self.invalidate()
        editor = self.editor
        try:
            hz = quantity(self.target.get(), "Hz")
            if not 0 < hz <= 1e12:
                raise ValueError("请填写大于 0 且不超过 1 THz 的截止频率。")
            cap = feedback_for_cutoff(editor.kind, editor.method, self.values, hz)
            updated = calculate(editor.kind, editor.method, dict(self.values, feedback_cap_nf=cap))
        except (ValueError, ArithmeticError) as exc:
            self.hint.configure(text=str(exc), foreground="#b03a2e")
            return
        self.capacitance = cap

        def readings(result):
            return {row["label"]: row["value"] for row in result["metrics"]}

        a, b = readings(editor.result), readings(updated)
        a["CFB"], b["CFB"] = self.values["feedback_cap_nf"], cap
        for key, label, unit in (
            ("CFB", "反馈电容 CFB", "nF"),
            ("采样链 -3 dB 截止频率", "整链 −3 dB", "Hz"),
            ("目标频率的幅度衰减", "带内观察点 · 幅度", "dB"),
            ("目标频率的相位", "带内观察点 · 相位", "°"),
            ("ADC 输入参考合成 RMS", "ADC 合成噪声", "µVrms"),
            ("滤波阶跃到 90% 的保守时间", "滤波阶跃至 90%", "µs"),
        ):
            self.grid_view.insert(
                "",
                "end",
                values=(label, f"{a[key]:.6g}", f"{b[key]:.6g}", unit),
                tags=("focus",) if key == "CFB" else (),
            )
        note = "差分两臂 CFB 和 CR 同值。" if editor.method != "shunt" else "计入非反相零点。"
        nyquist = self.values["sample_rate_hz"] / 2
        limit = (
            "截止频率达到或超过 Nyquist，请复核混叠。"
            if hz >= nyquist
            else "选定实际容值后，请复核公差和保护延迟。"
        )
        self.hint.configure(
            text=f"观察点 {self.values['bandwidth_hz']:g} Hz。{note}{limit}",
            foreground="#9a4e10" if hz >= nyquist else theme.MUTED,
        )
        self.use.state(["!disabled"])

    def accept(self):
        if self.capacitance is None:
            return
        self.editor._vars["feedback_cap_nf"].set(repr(self.capacitance))
        self.editor.preview()
        self.editor.tabs.select(self.editor.comparison_page)
        self.destroy()
