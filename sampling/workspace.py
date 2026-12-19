"""Offline examples, search and in-memory project checkpoints for the desktop workbench."""

from collections import deque
from copy import deepcopy
import json
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from . import digital_control, mcu, project, theme

BOOKS = Path(__file__).resolve().parent / "assets" / "help"
EXAMPLES = json.loads((BOOKS / "examples.json").read_text(encoding="utf-8"))


def example_path(index):
    return Path(__file__).resolve().parents[1] / "示例" / EXAMPLES[index][1]


def _change_name(old, new):
    top = new["topology"]
    if top != old["topology"]:
        return "切换拓扑"
    if new["channels"] != old["channels"]:
        changed = [
            pt.code
            for key, pt in project.sampling_points(top).items()
            if new["channels"].get(key) != old["channels"].get(key)
        ]
        return "、".join(changed[:3]) + " 采样参数"
    labels = {
        "power": "主功率参数",
        "title": "工程名称",
        "mcu": "MCU 引脚配置",
        "operating_bounds": "补充工况",
        "adc_scan": "ADC 扫描",
        "digital_control": "数字控制参数",
        "controller_sil": "C 闭环配置",
        "joint_sim": "联合仿真设置",
        "prototype": "虚拟样机试验",
        "frequency_response": "扫频记录",
        "magnetic_measurements": "磁件数据",
    }
    return next((label for key, label in labels.items() if old.get(key) != new.get(key)), "工程参数")


class ProjectHistory:
    """Share unchanged sections, especially imported frequency traces, between snapshots."""

    def __init__(self, data):
        self.current = deepcopy(data)
        self.past = deque(maxlen=20)
        self.future = deque(maxlen=20)

    def record(self, data):
        if data == self.current:
            return False
        label = _change_name(self.current, data)
        self.past.append((label, self.current))
        self.current = {
            k: self.current[k] if k in self.current and v == self.current[k] else deepcopy(v)
            for k, v in data.items()
        }
        self.future.clear()
        return True

    def step(self, redo=False):
        source, target = (self.future, self.past) if redo else (self.past, self.future)
        if not source:
            return None
        label, snapshot = source.pop()
        target.append((label, self.current))
        self.current = snapshot
        return label, deepcopy(snapshot)


def point_text(route, point, binding):
    fields = (
        point.code,
        point.name,
        point.nodes,
        point.group,
        route,
        mcu.ROLES.get(binding.get("role"), ""),
        binding.get("pin"),
        binding.get("chip"),
    )
    return " ".join(str(v) for v in fields if v)


def matches(text, query):
    text = text.casefold()
    return all(token in text for token in query.casefold().split())


class Finder(tk.Toplevel):
    """Keyboard and mouse navigation use the same callbacks as the main menus."""

    def __init__(self, app):
        super().__init__(app.root)
        self.title("查找功能与测点")
        self.transient(app.root)
        self.minsize(580, 370)
        self.geometry(
            f"706x480+{app.root.winfo_rootx() + max(0, (app.root.winfo_width() - 706) // 2)}"
            f"+{app.root.winfo_rooty() + max(0, (app.root.winfo_height() - 480) // 2)}"
        )
        self.actions = [
            ("设计", "主功率计算", "拓扑 频率 波形 损耗 MOS IGBT DAB CLLC LTspice", "", "", app.open_power),
            ("校核", "工况与采样联检", "量程 门限码距 保护 SAR 首样 采集窗口", "F8", "", app.open_review),
            ("校核", "ADC 扫描与时序", "多路 残差 虚采 时钟 帧", "F7", "", app.open_scan),
            ("配置", "主辅 MCU IO", "引脚 绑定 管脚", "", "", app.open_mcu),
            ("配置", "双 DSP 与 C 固件", "仿真台 逐帧调试 心跳 看门狗 MPPT ADC ISR PWM", "Ctrl+D", "", app.open_dsp),
            ("分析", "环路扫频与补偿", "FRA 波特图 谐波", "F10", "", app.open_fra),
            ("分析", "联合仿真与整定", "PWR_SIM_YS WFS 示波器 闭环 故障 仿真 复验", "F6", "", app.open_joint),
            ("分析", "PCS 虚拟样机", "上电 预充 BMS 启动 继电器 状态机 复位 保护 故障", "F5", "", app.open_prototype),
        ]
        top = app.data["topology"]
        if top in project.SYSTEM_TOPS:
            self.actions.append(("分析", "磁件阻抗与模型回填", "电感 导入", "F11", "", app.open_magnetics))
        if top in digital_control.SUPPORTED:
            self.actions.extend(
                [
                    ("保护", "逆变电流与过流保护", "硬件比较器 关断 延迟", "", "", app.open_current_chain),
                    ("控制", "控制器软件配置与闭环仿真", "数字 PWM 逐拍", "F9", "", app.open_digital),
                    ("控制", "C 代码闭环仿真", "C SIL 在环 中断 开关", "F12", "", app.open_c_sil),
                ]
            )
        points = project.sampling_points(top)
        pins = mcu.inspect_bindings(app.data["mcu"], points)
        for route, point in points.items():
            binding = pins[route]
            pin = binding.get("pin") or "待分配"
            self.actions.append(
                (
                    "测点",
                    point.name,
                    point_text(route, point, binding),
                    point.code,
                    pin,
                    lambda key=route: app.open_channel(key),
                )
            )
        self.actions.extend(
            [
                ("导航", "返回系统架构", "画布 首页", "", "", app.back_to_architecture),
                ("帮助", "使用教程", "入门 操作 示例", "F2", "", app.tutorial),
                ("帮助", "软件架构图", "流程图 功能树 树状图 模块 跳转 SVG", "F3", "", app.show_map),
                ("帮助", "软件功能架构", "模块 结构 数据流", "", "", app.architecture_book),
                ("帮助", "采样计算方法与公式说明", "手册 公式", "F1", "", app.help),
                ("帮助", "版本与更新记录", "版本号 日志", "", "", app.open_release_history),
                ("输出", "Word 设计报告", "导出 docx", "Ctrl+E", "", lambda: app.export(".docx")),
                ("输出", "Excel 结果与曲线数据", "导出 xlsx", "", "", lambda: app.export(".xlsx")),
            ]
        )
        for i, (name, _, tip) in enumerate(EXAMPLES):
            self.actions.append(("示例", name, tip, "副本", "", lambda idx=i: app.load_example(idx)))
        wrap = ttk.Frame(self, padding=14)
        wrap.pack(fill="both", expand=True)
        ttk.Label(wrap, text="查找功能、示例或测点", font=theme.font(18, True)).pack(anchor="w")
        self.query = tk.StringVar(self)
        self.entry = ttk.Entry(wrap, textvariable=self.query, style="System.TEntry", font=theme.font(16))
        self.entry.pack(fill="x", pady=(9, 10))
        self.tip = ttk.Label(wrap, font=theme.font(13), foreground=theme.MUTED)
        self.tip.pack(side="bottom", anchor="w", pady=(10, 0))
        self.tree = ttk.Treeview(
            wrap, columns=("category", "name", "code", "pin"), show="headings", selectmode="browse"
        )
        for k, h, w in (
            ("category", "类型", 70),
            ("name", "功能或当前拓扑测点", 335),
            ("code", "快捷键 / 编号", 116),
            ("pin", "引脚", 93),
        ):
            self.tree.column(k, width=w, anchor="w", stretch=k == "name")
            self.tree.heading(k, text=h, anchor="w")
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.query.trace_add("write", self.refresh)
        self.entry.bind("<Down>", lambda _e: self.move(1))
        self.entry.bind("<Up>", lambda _e: self.move(-1))
        self.tree.bind("<Double-1>", lambda e: self.choose() if self.tree.identify_row(e.y) else None)
        self.bind("<Return>", lambda _e: self.choose())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.refresh()
        self.grab_set()
        self.entry.focus_set()

    def refresh(self, *_):
        query = self.query.get().strip()
        self.tree.delete(*self.tree.get_children())
        results = []
        for i, action in enumerate(self.actions):
            text = " ".join(action[:5])
            if matches(text, query):
                exact = query and query.casefold() in (
                    action[3].casefold(),
                    action[4].casefold(),
                    action[1].casefold(),
                )
                results.append((0 if exact else 1, i))
        for _, i in sorted(results):
            group, name, _, code, pin, _action = self.actions[i]
            self.tree.insert("", "end", iid=str(i), values=(group, name, code, pin))
        if results:
            self.move(0)
            self.tip.configure(
                text=f"共 {len(results)} 项     ↑ ↓ 选择    Enter 打开    Esc 退出    支持多个关键词，如 母线 电压"
            )
        else:
            self.tip.configure(text="没有匹配项。试试 VBUS、引脚号、F8 或「示例」。功能按当前拓扑列出。")

    def move(self, offset):
        items = self.tree.get_children()
        if items:
            index = items.index(self.tree.selection()[0]) if self.tree.selection() else 0
            key = items[max(0, min(len(items) - 1, index + offset))]
            self.tree.selection_set(key)
            self.tree.focus(key)
            self.tree.see(key)
        return "break"

    def choose(self):
        if self.tree.selection():
            callback = self.actions[int(self.tree.selection()[0])][-1]
            self.destroy()
            callback()
        return "break"
