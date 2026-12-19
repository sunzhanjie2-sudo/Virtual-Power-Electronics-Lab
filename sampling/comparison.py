"""Present the same physical metrics from two independently calculated channel settings."""

from tkinter import ttk

from .devices import OP_AMPS
from . import theme


PRIORITY = (
    "未校准输入折算误差上界",
    "中点输入折算 RMS",
    "采样链 -3 dB 截止频率",
    "目标频率的相位",
    "目标频率的群延迟",
    "SAR 首次采集残差筛查",
    "SAR 半码所需窗口",
    "滤波阶跃到 90% 的保守时间",
    "采样链延迟分配",
    "反馈 RC 极点",
)


def readings(result):
    return {(m["label"], m["unit"]): m["value"] for m in result["metrics"]}


def comparison_rows(original, candidate):
    before, after = readings(original), readings(candidate)
    keys = list(dict.fromkeys((*before, *after)))
    keys.sort(key=lambda row: PRIORITY.index(row[0]) if row[0] in PRIORITY else len(PRIORITY))
    for label, unit in keys:
        a, b = before.get((label, unit)), after.get((label, unit))
        numeric = isinstance(a, (int, float)) and isinstance(b, (int, float))
        yield label, unit, a, b, b - a if numeric else None


def part_name(values):
    for name, part in OP_AMPS.items():
        if all(values.get(key) == val for key, val in part["values"].items()):
            return name
    return "自定义参数" if "op_gbw_mhz" in values else ""


def display_scale(unit, value):
    if unit in ("V", "A"):
        if 0 < value < 0.001:
            return 1e6, "µ" + unit
        if 0 < value < 1:
            return 1e3, "m" + unit
    if unit == "Hz" and value >= 1000:
        return 0.001, "kHz"
    return 1.0, unit


class ComparisonPane(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=8)
        self.heading = ttk.Label(self, font=theme.font(16, True))
        self.heading.pack(anchor="w", pady=(0, 6))
        self.changes = ttk.Label(self, foreground=theme.MUTED, wraplength=470)
        self.changes.pack(anchor="w", pady=(0, 4))
        self.tree = ttk.Treeview(self, columns=("item", "a", "b", "delta"), show="headings")
        for key, label, width in zip(
            self.tree["columns"], ("指标 · 单位", "当前", "候选", "差值"), (194, 93, 93, 100)
        ):
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, minwidth=43, anchor="w" if key == "item" else "center")
        y = ttk.Scrollbar(self, command=self.tree.yview)
        y.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=y.set)
        self.tree.tag_configure("primary", background="#edf5fb", foreground="#163c58")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Configure>", self._size)

    def _size(self, event):
        available = max(280, event.width - 4)
        for key, f in zip(self.tree["columns"], (0.40, 0.195, 0.195, 0.21)):
            self.tree.column(key, width=int(available * f))
        self.changes.configure(wraplength=available)

    def show(self, original, candidate, title, changes=""):
        self.heading.configure(text=title)
        self.changes.configure(text=changes)
        self.tree.delete(*self.tree.get_children())
        if not original or not candidate:
            return
        for label, unit, a, b, delta in comparison_rows(original, candidate):
            scale, shown_unit = (
                display_scale(unit, max(abs(a), abs(b))) if delta is not None else (1.0, unit)
            )

            def shown(x):
                return "—" if x is None else f"{scale * x:.7g}" if isinstance(x, (int, float)) else str(x)

            difference = "—"
            if delta is not None:
                factor, dunit = display_scale(unit, abs(delta))
                difference = f"{delta * factor:+.5g} {dunit}".strip() if delta else "0"
            self.tree.insert(
                "",
                "end",
                values=(f"{label} / {shown_unit}" if shown_unit else label, shown(a), shown(b), difference),
                tags=("primary",) if label in PRIORITY else (),
            )
