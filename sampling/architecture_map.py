"""Offline architecture diagrams. Geometry, actions and chapter links share the same nodes."""

from dataclasses import dataclass
from html import escape
from math import hypot

from . import project
from .current_chain import SUPPORTED

WIDTH, HEIGHT = 1240, 646
PAPER, INK, SUB, LINE = "#f6f9fc", "#122f49", "#475f76", "#66849e"
NAVY, BLUE, TEAL, INDIGO, CYAN = "#23496b", "#155fba", "#027664", "#5c50a7", "#096e8e"
RETURN = "#b45718"
VIEWS = {"flow": "设计流程图", "tree": "软件功能树"}
APP = "虚拟电力电子实验室"


@dataclass(frozen=True)
class Topic:
    name: str
    short: str
    chapter: str
    detail: str
    hotkey: str = ""


TOPICS = {
    "home": Topic(APP, "", "overview", "回到系统画布，点功率器件、采样流或 MCU 进入相应的设计页面。"),
    "project": Topic(
        "工程与交付",
        "新建 · 示例 · 已有工程",
        "data",
        "从系统画布新建工程、打开 JSON 或载入示例副本。确认工程名称后再选择功率拓扑。",
    ),
    "power": Topic(
        "主功率计算",
        "拓扑 · 功率 · 开关频率",
        "power",
        "选择直流或交流耦合、相数和器件。核对端口功率方向、公共母线和工作点。",
    ),
    "sampling": Topic(
        "采样与保护",
        "测点 · 调理 · 保护门限",
        "analog",
        "选择当前工程的测点。核对信号方向、模拟量程、偏置、噪声与保护阈值。",
    ),
    "mcu": Topic(
        "主辅 MCU 配置",
        "引脚复用 · ADC 规格",
        "timing",
        "将测点绑定到主、辅 MCU 的物理引脚，检查引脚冲突与 ADC 位数、参考电压。",
    ),
    "digital": Topic(
        "数字控制 *",
        "采样中断 · PWM 更新",
        "control",
        "在单相 HERIC 下比较控制器方案，检查采样至 PWM 生效的时延、跟踪误差与限幅。",
        "F9",
    ),
    "tools": Topic(
        "控制与验证", "", "control", "单相 HERIC 可以验证电流环和 C 控制器。扫频分析也可独立导入测量数据。"
    ),
    "find": Topic(
        "功能与测点", "", "paths", "按名称、测点编号、引脚或快捷键定位当前工程的功能。", "Ctrl+K"
    ),
    "tutorial": Topic(
        "使用教程",
        "",
        "paths",
        "按教程从 6 kW 示例开始，练习修改反馈电容、复核 ADC 采集窗和保存工程。",
        "F2",
    ),
    "manual": Topic(
        "采样计算方法", "", "analog", "查阅各采样方法的传递函数、器件误差、噪声来源与算例。", "F1"
    ),
    "history": Topic(
        "版本与更新记录",
        "",
        "data",
        "核对软件版本和历史改动。复现计算时应同时保存工程文件、输入数据和版本信息。",
    ),
    "output": Topic(
        "报告与归档",
        "工程 JSON · Word · Excel",
        "data",
        "保存工程 JSON，在主窗口右上角导出所需的报告。扫频、C 源码和仿真记录需另存。",
    ),
    "pv": Topic(
        "光伏 Boost", "", "power", "查看直流耦合的 PV 端与升压级，核对每路输入、占空比和电感电流。"
    ),
    "battery": Topic(
        "电池双向变换",
        "",
        "power",
        "核对电池充放电方向、并联支路和交错方式，比较 Buck/Boost、DAB 与 CLLC。",
    ),
    "grid": Topic(
        "逆变与整流", "", "power", "查看并网桥和滤波器。并网点向电网送电为正，交流耦合时还要核对 PCS 支路。"
    ),
    "bus": Topic(
        "母线与平衡桥",
        "",
        "power",
        "在主功率页核对耦合母线的纹波与储能。三相下可启用平衡桥，检查上下半母线偏差。",
    ),
    "wave": Topic(
        "波形与损耗",
        "电压电流极值 · 纹波",
        "power",
        "在主功率拓扑上选择要观察的波形。用电压、电流极值检查量程，另查损耗和温度边界。",
    ),
    "voltage": Topic(
        "电压采样", "", "analog", "选择电压测点，检查电阻串数、反馈比、共模电压和运放输出摆幅。"
    ),
    "current": Topic("电流采样", "", "analog", "核对电流正方向、零点偏置、满量程和过流时的削顶。"),
    "temperature": Topic(
        "温度检测", "", "analog", "为各位置分别填写温度范围。检查传感器激励、自热和温度换算。"
    ),
    "detect": Topic(
        "漏电、绝缘与 PE",
        "",
        "analog",
        "选择漏电流、绝缘阻抗或地线检测。绝缘与地线检测需另排激励、建立和读回时间。",
    ),
    "relay": Topic(
        "继电器斜采", "", "analog", "按开关状态核对斜采的两端节点、极性与量程，结合继电器动作时刻解释读数。"
    ),
    "main": Topic("主 MCU 引脚", "", "timing", "查看主 MCU 的封装、引脚、ADC 规格及测点绑定。"),
    "aux": Topic("辅 MCU 引脚", "", "timing", "在辅 MCU 页面检查通道分工和物理引脚占用。"),
    "scan": Topic(
        "ADC 扫描与时序",
        "采集窗 · 帧余量 · 首样",
        "timing",
        "按 MCU 和 ADC 检查扫描顺序、残差、结果就绪时间与帧预算。改变采集窗后应重算整帧。",
        "F7",
    ),
    "review": Topic(
        "工况与采样联检",
        "量程 · 门限码距 · 首样",
        "timing",
        "汇总功率工况和采样电路。检查量程、门限码距与首样残差，补齐缺少的温度等工况。",
        "F8",
    ),
    "gate": Topic(
        "满足要求？",
        "",
        "timing",
        "由工程师结合设计指标判断。修正未通过项并补齐缺失工况，通过后按需继续验证。",
    ),
    "revise": Topic(
        "修正参数",
        "定位测点 · 修改 · 重算",
        "timing",
        "从联检双击相应测点，调整模拟前端或采集窗。采用后返回联检，必要时重新检查 F7。",
    ),
    "trip": Topic(
        "逆变过流保护 *",
        "",
        "control",
        "查看 IINV 到比较器、ADC 判定和驱动关断的路径，比较硬件与软件保护动作时间。",
    ),
    "fra": Topic(
        "扫频与补偿",
        "频响 · 交越 · 稳定裕量",
        "lab",
        "导入扫频曲线并检查交越。仅在适用的单相控制器下将增益作为候选回写，再跑闭环。",
        "F10",
    ),
    "mag": Topic(
        "磁件实测",
        "阻抗拟合 · 电感回填",
        "lab",
        "导入复阻抗，结合实测频段选取等效电感。确认回填后重新核对功率波形与采样范围。",
        "F11",
    ),
    "joint": Topic(
        "联合仿真与整定",
        "时域 · 故障 · 自动复验",
        "control",
        "运行 F7、F9 与 F12 共同决定的闭环，查看扫频和验收。也可对读 PWR_SIM_YS 的 WFS 波形。",
        "F6",
    ),
    "sil": Topic(
        "C 代码闭环 *",
        "逐拍回放 · 跟踪误差",
        "control",
        "用工程的采样与功率参数运行可信的本地 C 控制器，核对 ADC 码、比较值与生效时刻。",
        "F12",
    ),
    "spice": Topic(
        "LTspice 仿真",
        "纯功率 · 功率与采样",
        "power",
        "从主功率页导出纯功率或联合仿真原理图。在 LTspice 中运行，按相同工况对照波形。",
    ),
    "check": Topic(
        "结果复核",
        "同工况 · 同方向 · 同窗口",
        "data",
        "对照测点极性、工况和时间窗，记录假设与未验证项。需要时返回联检或补做独立仿真。",
    ),
}

GROUPS = (
    ("project", NAVY, ("find", "tutorial", "manual", "history", "output")),
    ("power", BLUE, ("pv", "battery", "grid", "bus", "wave")),
    ("sampling", TEAL, ("voltage", "current", "temperature", "detect", "relay")),
    ("mcu", CYAN, ("main", "aux", "scan", "review", "trip")),
    ("tools", INDIGO, ("digital", "fra", "mag", "sil", "joint", "spice")),
)
CHANNELS = {"sampling", "voltage", "current", "temperature", "detect", "relay"}


def channels(top, key):
    """Keep the original route ID even for per-phase or legacy points."""

    def group(route, point):
        if route.startswith("relay_diag"):
            return "relay"
        if route in ("leakage_current", "insulation", "pe_detection"):
            return "detect"
        return point.kind

    choices = [
        (r, f"{p.code}  {p.name}")
        for r, p in project.sampling_points(top).items()
        if key == "sampling" or group(r, p) == key
    ]
    priority = {"bus_voltage": 0, "inverter_current": 1}
    choices.sort(key=lambda pair: priority.get(pair[0], 2))
    return dict(choices)


def unavailable(top, key):
    if key in ("digital", "sil", "trip") and top not in SUPPORTED:
        return "仅适用于单相 HERIC 的 PCS 工程"
    if top == key and key in ("pv", "battery"):
        return ""
    if key in ("mag", "battery", "grid", "bus") and top not in project.SYSTEM_TOPS:
        return "请先选择 PCS 工程"
    if key == "pv" and not top.startswith("dc_"):
        return "仅适用于直流耦合 PCS"
    if key in CHANNELS and not channels(top, key):
        return "当前拓扑没有此类测点"
    return ""


@dataclass(frozen=True)
class Box:
    key: str
    x: int
    y: int
    color: str
    kind: str = "flow"
    w: int = 236
    h: int = 86

    @property
    def title(self):
        if self.kind == "group" and self.key == "mcu":
            return "MCU 与联检"
        if self.kind == "flow" and self.key == "project":
            return "建立工程"
        return TOPICS[self.key].name

    def contains(self, x, y):
        dx, dy = abs(x - self.x) * 2 / self.w, abs(y - self.y) * 2 / self.h
        return dx + dy <= 1 if self.kind == "gate" else max(dx, dy) <= 1


@dataclass(frozen=True)
class Link:
    src: str
    dst: str
    points: tuple
    label: str = ""
    position: tuple = ()
    feedback: bool = False


def layout(view):
    if view == "tree":
        boxes = [Box("home", 620, 111, NAVY, "root", 366, 58)]
        links = []
        for i, (key, color, children) in enumerate(GROUPS):
            x = 136 + i * 242
            boxes.append(Box(key, x, 225, color, "group", 222, 56))
            links.append(Link("home", key, ((620, 140), (620, 168), (x, 168), (x, 197))))
            for j, child in enumerate(children):
                y = 287 + j * 55
                boxes.append(Box(child, x + 10, y, color, "leaf", 202, 50))
                links.append(Link(key, child, ((x - 104, 253), (x - 104, y), (x - 91, y))))
        return boxes, links

    boxes = [
        Box("project", 158, 120, NAVY),
        Box("power", 466, 120, BLUE),
        Box("sampling", 774, 120, TEAL),
        Box("mcu", 1082, 120, CYAN),
        Box("scan", 1082, 264, CYAN),
        Box("review", 774, 264, TEAL),
        Box("wave", 466, 264, BLUE),
        Box("mag", 158, 264, BLUE),
        Box("gate", 774, 408, TEAL, "gate", 228, 112),
        Box("revise", 1082, 408, RETURN),
        Box("digital", 466, 408, INDIGO),
        Box("fra", 158, 408, INDIGO),
        Box("sil", 158, 552, INDIGO),
        Box("spice", 1082, 552, BLUE),
        Box("check", 774, 552, NAVY),
        Box("output", 466, 552, NAVY),
    ]
    links = [
        Link("project", "power", ((276, 120), (348, 120))),
        Link("power", "sampling", ((584, 120), (656, 120))),
        Link("sampling", "mcu", ((892, 120), (964, 120))),
        Link("mcu", "scan", ((1082, 163), (1082, 221))),
        Link("scan", "review", ((964, 264), (892, 264))),
        Link("sampling", "review", ((774, 163), (774, 221)), "电路", (805, 192)),
        Link("power", "wave", ((466, 163), (466, 221))),
        Link("wave", "review", ((584, 264), (656, 264)), "极值", (620, 245)),
        Link("mag", "power", ((158, 221), (158, 192), (396, 192), (396, 163)), "回填", (277, 192), True),
        Link("review", "gate", ((774, 307), (774, 352))),
        Link("gate", "revise", ((888, 408), (964, 408)), "否", (926, 389)),
        Link(
            "revise",
            "review",
            ((1082, 365), (1082, 336), (850, 336), (850, 307)),
            "重新联检",
            (966, 336),
            True,
        ),
        Link("gate", "digital", ((660, 408), (584, 408)), "可选 *", (622, 389)),
        Link("digital", "fra", ((348, 389), (276, 389)), "时延", (312, 371)),
        Link("fra", "digital", ((276, 431), (348, 431)), "增益", (312, 449), True),
        Link("digital", "sil", ((466, 451), (466, 481), (158, 481), (158, 509)), "控制验证", (312, 481)),
        Link("gate", "check", ((774, 464), (774, 509)), "是", (798, 484)),
        Link("spice", "check", ((964, 552), (892, 552)), "对照", (928, 533)),
        Link("check", "output", ((656, 552), (584, 552))),
        Link("sil", "output", ((276, 552), (348, 552))),
    ]
    return boxes, links


def paint(surface, view, *, selected="", hover="", disabled=()):
    """Use the same strokes, labels and geometry for Tk and scalable export."""
    tree = view == "tree"
    boxes, links = layout(view)
    rect, line, text = surface.rect, surface.line, surface.text
    rect(0, 0, WIDTH, HEIGHT, PAPER)
    rect(0, 0, WIDTH, 58, "#ffffff")
    rect(0, 0, 7, 58, BLUE)
    text(32, 29, "02" if tree else "01", 19, BLUE, True, "start")
    text(78, 29, VIEWS[view], 23, INK, True, "start")
    text(229, 30, "模块归属与功能入口" if tree else "从功率工况到采样、控制与交付", 16, SUB, False, "start")
    if tree:
        count = sum(b.kind == "leaf" for b in boxes)
        text(1208, 29, f"{len(GROUPS)} 个功能组　 /　 {count} 个功能入口", 16, SUB, False, "end")
    else:
        for x, color, label in ((850, LINE, "设计与校核"), (1040, RETURN, "修正或回填")):
            line(((x, 29), (x + 43, 29)), color, 2.3, color == RETURN)
            surface.poly(((x + 50, 29), (x + 40, 24), (x + 40, 34)), color)
            text(x + 61, 29, label, 16, SUB, False, "start")
    line(((0, 58), (WIDTH, 58)), "#dbe5ed", 1)

    path = {selected} if selected else set()
    if tree:
        for edge in reversed(links):
            if edge.dst in path:
                path.add(edge.src)

    def marked(e):
        return e.dst in path if tree else selected in (e.src, e.dst)

    for edge in sorted(links, key=marked):
        active = marked(edge)
        pen = RETURN if edge.feedback else BLUE if active else "#9ab0c2" if tree else LINE
        line(edge.points, pen, 3 if active else 2, edge.feedback)
        x, y = edge.points[-1]
        if not tree:
            x0, y0 = edge.points[-2]
            length = hypot(x - x0, y - y0)
            u, v = (x - x0) / length, (y - y0) / length
            surface.poly(
                (
                    (x, y),
                    (x - 11 * u + 5 * v, y - 11 * v - 5 * u),
                    (x - 11 * u - 5 * v, y - 11 * v + 5 * u),
                ),
                pen,
            )
        if edge.label:
            x, y = edge.position
            w = len(edge.label) * 8 + 7
            rect(x - w, y - 12, w * 2, 24, PAPER)
            text(x, y, edge.label, 15, RETURN if edge.feedback else SUB, True)

    for box in boxes:
        key, x, y, w, h = box.key, box.x, box.y, box.w, box.h
        topic = TOPICS[key]
        surface.begin(key)
        muted = key in disabled
        color = "#758699" if muted else box.color
        fg = "#687c90" if muted else INK
        active = key in (hover, selected)
        l, t = x - w / 2, y - h / 2
        frame = color if active else "#c4d4e2"
        fill = "#eef5ff" if active else "#edf2f6" if muted else "#ffffff"
        if box.kind == "gate":
            surface.poly(
                ((x, t), (l + w, y), (x, t + h), (l, y)),
                "#dcf5ef" if active else "#e8f7f3",
                color,
                3 if active else 2,
            )
            text(x, y, topic.name, 19, color, True)
        elif box.kind in ("root", "group"):
            if active:
                rect(l - 4, t - 4, w + 8, h + 8, PAPER, color, 2, 12)
            rect(l, t, w, h, color, r=8)
            text(x, y, box.title, 22 if box.kind == "root" else 20, "#ffffff", True)
        else:
            rect(l, t + 3, w, h, "#e4ecf3", r=8)
            rect(l, t, w, h, fill, frame, 2.6 if active else 1.3, 8)
            rect(l + 1, t + 8, 5, h - 16, color, r=2)
            leaf = box.kind == "leaf"
            text(l + 16, y if leaf else y - 15, box.title, 17 if leaf else 20, fg, True, "start")
            if not leaf:
                text(l + 16, y + 16, topic.short, 16, SUB, False, "start")
            if topic.hotkey:
                bw = 58 if len(topic.hotkey) > 3 else 39 if len(topic.hotkey) == 3 else 32
                yy = y if leaf else y - 15
                rect(l + w - bw - 10, yy - 12, bw, 24, "#e9eff7", r=5)
                text(l + w - bw / 2 - 10, yy, topic.hotkey, 14, color, True)
        surface.end()

    text(
        32,
        622,
        "* 仅适用于单相 HERIC　 ·　具体测点与可用功能随工程拓扑变化"
        if tree
        else "* 单相 HERIC 可选控制验证　 ·　箭头表示设计顺序或复核关系",
        15,
        SUB,
        False,
        "start",
    )
    text(1208, 622, "PCS   /   " + APP, 15, SUB, True, "end")


class _SVG:
    def __init__(self, view, inline):
        self.inline = inline
        self.parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" width="{WIDTH}" height="{HEIGHT}" '
            f'role="{"group" if inline else "img"}" aria-label="{VIEWS[view]}" font-family="Microsoft YaHei UI, Microsoft YaHei, sans-serif">',
            f"<title>{APP} · {VIEWS[view]}</title>",
        ]

    def begin(self, key):
        topic = TOPICS[key]
        tag = f'a href="#{topic.chapter}"' if self.inline else "g"
        self.parts.append(f"<{tag}><title>{escape(topic.detail)}</title>")

    def end(self):
        self.parts.append("</a>" if self.inline else "</g>")

    @staticmethod
    def coords(points):
        return " ".join(f"{x:g},{y:g}" for x, y in points)

    def line(self, pts, color, width, dash=False):
        style = ' stroke-dasharray="7 5"' if dash else ""
        self.parts.append(
            f'<polyline points="{self.coords(pts)}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linejoin="round"{style}/>'
        )

    def rect(self, x, y, w, h, fill, stroke="none", width=0, r=0):
        self.parts.append(
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{r}" fill="{fill}" stroke="{stroke}" stroke-width="{width}"/>'
        )

    def poly(self, points, fill, stroke="none", width=0):
        self.parts.append(
            f'<polygon points="{self.coords(points)}" fill="{fill}" stroke="{stroke}" stroke-width="{width}"/>'
        )

    def text(self, x, y, value, size, color, bold=False, align="middle"):
        self.parts.append(
            f'<text x="{x:g}" y="{y + size * 0.34:g}" fill="{color}" font-size="{size}" font-weight="{700 if bold else 400}" text-anchor="{align}">{escape(value)}</text>'
        )


def svg(view, *, inline=False):
    surface = _SVG(view, inline)
    paint(surface, view)
    return "\n".join([*surface.parts, "</svg>"])
