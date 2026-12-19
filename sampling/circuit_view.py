"""Interactive inspection of the verified power graph. No parsing of presentation labels."""

from __future__ import annotations

from collections import Counter
import math
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import circuit, power_spice, project
from .power_model import POWER_FIELDS

INK = "#122c46"
SUB = "#536e86"
BLUE = "#145fc4"
TEAL = "#007a70"
ORANGE = "#aa530d"
PAPER = "#ffffff"
EDGE = "#d8e5ef"
WASH = "#f1f6fb"
FONT = "Microsoft YaHei UI"
TAGS = {
    "L1_L": ("IINV", "RSH_INV", "L1"),
    "L2_L": ("Igrid", "L2"),
    "C_F_L": ("Cf", "iCf", "cf_v"),
    "R_D_L": ("Rd",),
    "V_BAT": ("IBAT", "VBAT", "branch_a", "battery_input"),
    "C_DC": ("VBUS", "Cdc"),
    "V_GRID_L": ("VG", "grid_w"),
    "L_PV1": ("IB1", "LPV1"),
    "L_PV2": ("IB2", "LPV2"),
    **{f"L_BDC{i}": (f"Ldc{i}",) for i in range(1, 5)},
}
GROUPS = ("全图", "光伏", "电池", "母线", "逆变", "LCL", "平衡桥")


def region(p):
    if p.stage.startswith("PV"):
        return "光伏"
    if p.stage.startswith("BDC"):
        return "电池"
    if p.stage.startswith("LCL"):
        return "LCL"
    if p.stage.startswith("逆变"):
        return "逆变"
    return p.stage


def label(frame, text, size=14, color=INK, bold=False, **kwargs):
    return tk.Label(
        frame,
        text=text,
        fg=color,
        bg=frame.cget("bg"),
        anchor="w",
        justify="left",
        font=(FONT, -size, "bold" if bold else "normal"),
        **kwargs,
    )


def button(frame, text, call, *, bg=WASH, fg=BLUE, size=14):
    return tk.Button(
        frame,
        text=text,
        command=call,
        bg=bg,
        fg=fg,
        cursor="hand2",
        activeforeground=INK,
        activebackground="#d3e6ff",
        relief="flat",
        borderwidth=0,
        padx=11,
        pady=6,
        highlightthickness=0,
        font=(FONT, -size, "bold"),
    )


def locate(net, query):
    query = query.strip().casefold()
    for key in net.parts:
        if key.casefold() == query:
            return key
    for key in net.nets:
        if key.casefold() == query:
            return key
    for p in net.parts.values():
        aliases = (p.ref, p.signal, *TAGS.get(p.ref, ()))
        if query in (s.casefold() for s in aliases if s):
            return p.ref
    for node, (_, signal) in net.voltage_probes.items():
        if query == signal:
            return node
    for p in net.parts.values():
        if query and query in (p.ref + " " + p.label + " " + p.stage).casefold():
            return p.ref
    return None


class NetworkCanvas(tk.Canvas):
    """The sheet supplies placement only. Component identity and all pins belong to the graph."""

    def __init__(self, master, view):
        super().__init__(master, bg=PAPER, highlightthickness=0, width=500, height=300)
        self.view = view
        self.fit_zone = "全图"
        self.scale = 1.0
        self.ox = self.oy = 0.0
        self.bind("<Configure>", lambda _: self.fit(self.fit_zone) if self.fit_zone else self.paint())
        self.bind("<MouseWheel>", lambda e: self.zoom(1.24 if e.delta > 0 else 1 / 1.24, e.x, e.y))
        self.bind("<ButtonPress-1>", self.start)
        self.bind("<B1-Motion>", self.drag)
        self.bind("<ButtonRelease-1>", self.end)
        self.bind("<Motion>", lambda e: self.configure(cursor="hand2" if self.hit(e) else "fleur"))
        self.drag_from = None

    def hit(self, e):
        for item in reversed(self.find_overlapping(e.x - 4, e.y - 4, e.x + 4, e.y + 4)):
            for tag in self.gettags(item):
                if tag.startswith("key:"):
                    return tag[4:]
        for ref, (x, y) in getattr(self, "positions", {}).items():
            if abs(e.x - x) <= 8 and abs(e.y - y) <= 8:
                return ref
        return None

    def start(self, e):
        self.drag_from = (e.x, e.y, self.ox, self.oy, self.hit(e))

    def drag(self, e):
        if not self.drag_from:
            return
        x, y, ox, oy, key = self.drag_from
        if abs(e.x - x) + abs(e.y - y) < 4:
            return
        self.fit_zone = None
        dx, dy = ox + e.x - x - self.ox, oy + e.y - y - self.oy
        self.move("all", dx, dy)
        self.ox += dx
        self.oy += dy

    def end(self, e):
        if self.drag_from:
            x, y, _, _, key = self.drag_from
            self.drag_from = None
            if abs(e.x - x) + abs(e.y - y) < 4 and key:
                self.view.choose(key)
            else:
                self.paint()

    def zoom(self, m, x=None, y=None):
        if x is None:
            x, y = self.winfo_width() / 2, self.winfo_height() / 2
        s = max(0.08, min(3.0, self.scale * m))
        self.ox = x + (self.ox - x) * s / self.scale
        self.oy = y + (self.oy - y) * s / self.scale
        self.fit_zone = None
        self.scale = s
        self.paint()

    def at(self, p):
        return self.ox + self.scale * p[0], self.oy + self.scale * p[1]

    def fit(self, zone):
        self.fit_zone = zone
        sheet = self.view.sheet
        area = [
            p
            for key, s in sheet.symbols.items()
            if zone == "全图" or region(self.view.net.parts[key]) == zone
            for p in s.pins
        ]
        if zone == "全图":
            area.extend(p for seg in self.view.bench.wire_nets for p in seg)
        if not area:
            return self.fit("全图")
        xs, ys = zip(*area)
        cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
        w, h = self.winfo_width(), self.winfo_height()
        if w < 32 or h < 32:
            return
        self.scale = max(
            0.06, min(1.9, (w - 50) / (max(xs) - min(xs) + 290), (h - 54) / (max(ys) - min(ys) + 240))
        )
        self.ox, self.oy = w / 2 - cx * self.scale, h / 2 - cy * self.scale
        self.paint()

    def paint(self):
        self.delete("all")
        v = self.view
        refs = v.net.parts
        primary = v.ref
        selected = v.node
        pins = Counter()
        sw = self.scale
        w, h = self.winfo_width(), self.winfo_height()
        for name, b in v.regions.items():
            b.configure(
                bg=BLUE if name == self.fit_zone else WASH, fg=PAPER if name == self.fit_zone else SUB
            )
        v.factor.configure(text=f"{sw * 100:.0f}%")
        # One colour for the entire electrical net including separated labelled gate stubs.
        for (a, b), net in v.bench.wire_nets.items():
            pins[a] += 1
            pins[b] += 1
            gate = net.startswith("G_")
            on = net == selected
            self.create_line(
                *self.at(a),
                *self.at(b),
                fill=BLUE if on else "#8768aa" if gate else "#577083",
                width=3 if on else 1.45,
                tags=("key:" + net, "wire"),
            )
        for p, count in pins.items():
            if count >= 3:
                x, y = self.at(p)
                self.create_oval(x - 3, y - 3, x + 3, y + 3, outline="", fill=INK, tags=("wire",))
        self.boxes = {}
        self.positions = {}
        for ref, part in refs.items():
            points = [self.at(p) for p in v.sheet.symbols[ref].pins]
            a, b = points[0], points[-1]
            x, y = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            self.positions[ref] = (round(x), round(y))
            pad = 7
            self.boxes[ref] = (
                min(a[0], b[0]) - pad,
                min(a[1], b[1]) - pad,
                max(a[0], b[0]) + pad,
                max(a[1], b[1]) + pad,
            )
            self.draw_part(part, points, ref == primary, selected in part.nodes)

        # Place short names beside symbols without covering a neighbour or a terminal.
        def caption(x, y, text, tag, color, size=12, weight="normal"):
            ident = self.create_text(x, y, text=text, font=(FONT, -size, weight), fill=color, tags=(tag,))
            a, b, c, d = self.bbox(ident)
            if (
                a < 1
                or c > w - 1
                or b < 1
                or d > h - 1
                or any("wire" in self.gettags(i) for i in self.find_overlapping(a - 1, b, c + 1, d))
                or any(a < r and c > l and b < t and d > u for l, u, r, t in self.boxes.values())
            ):
                self.delete(ident)
                return False
            self.boxes[ident] = (a - 3, b - 1, c + 3, d + 1)
            return True

        order = sorted(refs, key=lambda ref: (ref != primary, selected not in refs[ref].nodes, ref))
        for ref in order:
            p = refs[ref]
            x, y = self.positions[ref]
            vertical = self.view.sheet.symbols[ref].pins[0][0] == self.view.sheet.symbols[ref].pins[-1][0]
            off = 10 + min(32, sw * 26)
            size = max(11, min(16, round(10 + sw * 6)))
            name = ref
            if sw > 0.76 and p.kind not in ("nmos", "nigbt", "bi", "diode") and p.value:
                name += "  " + p.display()
            if sw < 0.24 and ref != primary and selected not in p.nodes:
                continue
            for text in dict.fromkeys((name, ref)):
                dx = off + len(text) * size * 0.32
                choices = (
                    [(dx, 0), (-dx, 0), (dx, 16), (-dx, -16), (dx, -16), (-dx, 16)]
                    if vertical
                    else [(0, -off), (0, off), (-12, -off), (12, off), (0, -off - 16), (0, off + 16)]
                )
                if any(
                    caption(
                        x + u,
                        y + v0,
                        text,
                        "key:" + ref,
                        TEAL if ref == primary else INK,
                        size,
                        "bold" if ref == primary else "normal",
                    )
                    for u, v0 in choices
                ):
                    break
        for pos, net in v.sheet.flags.items():
            x, y = self.at(pos)
            if net.startswith("G_") and sw < 0.52 and net != selected:
                self.create_oval(
                    x - 1.8, y - 1.8, x + 1.8, y + 1.8, outline="#8768aa", fill=PAPER, tags=("key:" + net,)
                )
                continue
            r = 3.4 if net == selected else 2.8
            self.create_oval(
                x - r, y - r, x + r, y + r, outline=BLUE, fill=PAPER, width=1.6, tags=("key:" + net,)
            )
            if sw < 0.22 and net != selected:
                continue
            near = 12 + 3 * len(net)
            for dx, dy in ((0, -16), (0, 16), (-near, -16), (near, 16), (near, -16), (-near, 16)):
                if caption(
                    x + dx,
                    y + dy,
                    net,
                    "key:" + net,
                    BLUE if not net.startswith("G_") else "#7144ac",
                    12,
                    "bold",
                ):
                    break

    def draw_part(self, part, pts, active, adjacent):
        a, b = pts[0], pts[-1]
        x, y = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        length = math.dist(a, b)
        dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        tag = ("key:" + part.ref,)
        color = TEAL if active else BLUE if adjacent else INK
        pen = 2.4 if active else 1.65
        size = min(1.25, max(0.25, length / 72))

        def xy(u, t):
            return x + size * (u * dx - t * dy), y + size * (u * dy + t * dx)

        def stroke(*pts):
            self.create_line(*(k for p in pts for k in p), fill=color, width=pen, tags=tag)

        def line(*p):
            stroke(*(xy(*i) for i in p))

        def polygon(*p, fill=PAPER):
            self.create_polygon(
                *(k for i in p for k in xy(*i)), outline=color, width=pen, fill=fill, tags=tag
            )

        lim = length / 2 / size
        if active or adjacent:
            r = max(9, 18 * size)
            halo = self.create_rectangle(
                min(a[0], b[0]) - r,
                min(a[1], b[1]) - r,
                max(a[0], b[0]) + r,
                max(a[1], b[1]) + r,
                outline=TEAL if active else "#a5c8f6",
                fill="#d9f7ee" if active else "#edf6ff",
                tags=tag,
            )
            self.tag_lower(halo)
        kind = part.kind
        if kind in ("nmos", "nigbt"):
            gate = pts[1]
            for sign in (-1, 1):
                line((sign * lim, 0), (sign * 18, 0), (sign * 18, 13))
            line((-23, 13), (23, 13))
            line((-17, 20), (17, 20))
            z = (gate[0] - x) * dx + (gate[1] - y) * dy
            stroke(gate, xy(z / size, 20), xy(8, 20))
            if kind == "nigbt":
                polygon((18, 3), (13, 11), (23, 11), fill=color)
        elif kind == "cap":
            for s in (-1, 1):
                line((lim * s, 0), (s * 5, 0))
                line((s * 5, -20), (s * 5, 20))
        elif kind == "res":
            line((-lim, 0), (-21, 0))
            line((21, 0), (lim, 0))
            polygon((-21, -9), (21, -9), (21, 9), (-21, 9))
        elif kind == "ind":
            line((-lim, 0), (-28, 0))
            line((28, 0), (lim, 0))
            sign = -1 if dx >= 0 else 1
            for j in range(4):
                line(
                    *[
                        (
                            -28 + j * 14 + 7 * (1 - math.cos(k * math.pi / 10)),
                            sign * 11 * math.sin(k * math.pi / 10),
                        )
                        for k in range(11)
                    ]
                )
        elif kind == "diode":
            line((-lim, 0), (-13, 0))
            line((13, 0), (lim, 0))
            polygon((-13, -14), (-13, 14), (13, 0))
            line((13, -14), (13, 14))
        else:
            line((-lim, 0), (-21, 0))
            line((21, 0), (lim, 0))
            r = size * 21
            self.create_oval(x - r, y - r, x + r, y + r, outline=color, fill=PAPER, width=pen, tags=tag)
            if kind == "bi":
                line((-12, 0), (12, 0))
                polygon((12, 0), (1, -5), (1, 5), fill=color)
            elif part.ref.startswith("V_GRID"):
                line(*[(9 * math.sin(math.pi * k / 12), k) for k in range(-12, 13)])
            else:
                line((-10, 6), (-10, -6))
                line((-16, 0), (-4, 0))
                line((10, 6), (10, -6))


class NetworkWindow(tk.Toplevel):
    """A draft may be inspected or exported without changing the engineering project."""

    def __init__(self, app, signal=None):
        self.app = app
        self.original = circuit.from_project(app.data)
        self.channels = self.original.channel_bindings(app.data)
        self.net = self.original
        self.bench = power_spice.compiled_network(self.net)
        self.sheet = self.bench.sheet
        self.ref = locate(self.net, signal or "") or (
            "L1_" + self.net.phases[0]
            if self.net.phases
            else self.net.pv[0].ref
            if self.net.pv
            else self.net.bdc[0].ref
        )
        if self.ref in self.net.nets:
            self.node = self.ref
            self.ref = self.net.nets[self.node][0][0]
        else:
            self.node = self.net.parts[self.ref].nodes[-1 if self.ref.startswith("L1_") else 0]
        self.fields = {p["key"]: p for p in POWER_FIELDS[self.net.topology]}
        self.inputs = {}
        self.draft = False
        self.trial = app.editor.trial if app.kind == "bench" else None
        super().__init__(app.root, bg=EDGE)
        self.withdraw()
        self.title("电路模型与接线  ·  虚拟电力电子实验室")
        self.transient(app.root)
        w, h = min(1470, self.winfo_screenwidth() - 42), min(900, self.winfo_screenheight() - 96)
        self.geometry(
            f"{w}x{h}+{max(0, (self.winfo_screenwidth() - w) // 2)}+{max(0, (self.winfo_screenheight() - h) // 2 - 22)}"
        )
        self.minsize(min(1000, w), min(665, h))
        self.protocol("WM_DELETE_WINDOW", self.dismiss)
        self.bind("<Escape>", lambda _: self.dismiss())
        self.head()
        self.main()
        self.sync()
        self.deiconify()
        self.grab_set()
        self.focus_set()
        self.canvas.fit_zone = region(self.net.parts[self.ref]) if signal else "全图"
        self.canvas.fit(self.canvas.fit_zone)

    def head(self):
        top = tk.Frame(self, bg=INK, padx=18, pady=12)
        top.pack(fill="x")
        label(top, "电路模型", 20, PAPER, True).pack(side="left")
        label(top, project.TOPS[self.net.topology][0], 15, "#c1d9eb").pack(side="left", padx=18)
        button(top, "导出仿真网表 .cir", lambda: self.export(".cir"), bg=BLUE, fg=PAPER).pack(side="right")
        button(top, "导出连接表 .json", lambda: self.export(".json"), bg="#284661", fg=PAPER).pack(
            side="right", padx=8
        )
        self.check = label(top, "", 14, "#72ebce", True)
        self.check.pack(side="right", padx=14)
        line = tk.Frame(self, bg=PAPER, padx=14, pady=9)
        line.pack(fill="x")
        label(line, "定位", 14, SUB, True).pack(side="left")
        self.search = ttk.Combobox(line, font=(FONT, -15), width=18, height=16)
        self.search.pack(side="left", padx=7)
        self.search.bind("<Return>", self.find)
        self.search.bind("<<ComboboxSelected>>", self.find)
        button(line, "查找", self.find).pack(side="left")
        self.change = {}
        for key, title, options in [
            ("phases", "电池支路" if self.net.bdc else "隔离模块", ["1", "2", "3", "4"]),
            ("switch_device", "功率管", ["MOSFET", "IGBT"]),
            ("balance_enabled", "平衡桥", ["断开", "接入"]),
        ]:
            if key not in self.net.values:
                continue
            label(line, title, 14, SUB).pack(side="left", padx=(21, 5))
            box = ttk.Combobox(
                line, width=max(map(len, options)) + 2, state="readonly", values=options, font=(FONT, -14)
            )
            box.pack(side="left")
            self.change[key] = box
            box.bind("<<ComboboxSelected>>", lambda _: self.preview())
        self.tag = label(line, "", 13, TEAL, True)
        self.tag.pack(side="right")
        bottom = tk.Frame(self, bg=WASH, padx=14, pady=9)
        bottom.pack(side="bottom", fill="x")
        self.apply_button = button(
            bottom, "应用并重算" if self.trial else "应用到工程", self.apply, bg=TEAL, fg=PAPER, size=15
        )
        self.apply_button.pack(side="right")
        button(bottom, "还原草稿", self.reset, bg="#dfeaf5").pack(side="right", padx=10)
        self.hint = label(bottom, "", 14, SUB)
        self.hint.pack(side="left", fill="x", expand=True)
        self.hint.bind("<Configure>", lambda e: self.hint.configure(wraplength=max(150, e.width - 10)))

    def main(self):
        side = tk.Frame(self, bg=PAPER, padx=16, pady=12, width=372)
        side.pack(side="right", fill="y", pady=1)
        side.pack_propagate(False)
        self.side = side
        self.title_line = label(side, "", 21, INK, True)
        self.title_line.pack(fill="x")
        self.value_line = label(side, "", 15, TEAL, True)
        self.value_line.pack(fill="x", pady=(2, 4))
        self.pins = tk.Frame(side, bg=PAPER)
        self.pins.pack(fill="x")
        self.param = tk.Frame(side, bg=PAPER)
        self.param.pack(fill="x", pady=(12, 3))
        self.preview_line = tk.Frame(side, bg=PAPER)
        self.preview_line.pack(fill="x")
        self.preview_button = button(self.preview_line, "预览修改", self.preview)
        self.preview_button.pack(side="left")
        self.probe = button(self.preview_line, "接示波器", self.measure, bg="#dff5ef", fg=TEAL)
        self.probe.pack(side="right")
        self.note = label(side, "", 13, SUB, wraplength=335)
        self.note.pack(fill="x", pady=6)
        node_row = tk.Frame(side, bg=PAPER)
        node_row.pack(fill="x", pady=(5, 4))
        self.adj = label(node_row, "", 15, BLUE, True)
        self.adj.pack(side="left")
        self.voltage = button(
            node_row, "", lambda: self.measure(self.net.voltage_probes[self.node][1]), size=13
        )
        self.voltage.configure(padx=6, pady=4)
        box = tk.Frame(side, bg=WASH)
        box.pack(fill="both", expand=True)
        self.connections = tk.Listbox(
            box,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            bg=WASH,
            font=(FONT, -15),
            fg=INK,
            selectbackground="#d6e9ff",
            selectforeground=BLUE,
            activestyle="none",
            exportselection=False,
            cursor="hand2",
        )
        sb = ttk.Scrollbar(box, orient="vertical", command=self.connections.yview)
        sb.pack(side="right", fill="y")
        self.connections.configure(yscrollcommand=sb.set)
        self.connections.pack(fill="both", expand=True)
        self.connections.bind("<<ListboxSelect>>", self.neighbour)
        stack = tk.Frame(self, bg=PAPER)
        stack.pack(fill="both", expand=True, pady=1, padx=(0, 1))
        tools = tk.Frame(stack, bg=PAPER, pady=8, padx=11)
        tools.pack(fill="x")
        self.regions = {}
        self.canvas = NetworkCanvas(stack, self)
        for name in GROUPS:
            if (
                name != "全图"
                and name not in {region(p) for p in self.net.parts.values()}
                and not (name == "平衡桥" and self.net.split)
            ):
                continue
            b = button(tools, name, lambda g=name: self.canvas.fit(g), size=13)
            b.configure(padx=8, pady=4)
            b.pack(side="left", padx=2)
            self.regions[name] = b
        for name, m in (("＋", 1.22), ("－", 1 / 1.22)):
            b = button(tools, name, lambda step=m: self.canvas.zoom(step), size=13)
            b.configure(padx=8, pady=4)
            b.pack(side="right", padx=1)
        self.factor = label(tools, "", 13, SUB)
        self.factor.pack(side="right", padx=7)
        base = tk.Frame(stack, bg="#f4f8fc", pady=8, padx=13)
        base.pack(side="bottom", fill="x")
        self.branch = label(base, "", 14, INK, True)
        self.branch.pack(fill="x")
        self.foot = label(base, "", 13, SUB)
        self.foot.pack(fill="x", pady=(4, 0))
        self.canvas.pack(fill="both", expand=True)

    def sync(self):
        n = self.net
        self.draft = n.net_id != self.original.net_id
        self.tag.configure(
            text=("待应用" if self.draft else "工程值") + "   ·   " + n.net_id[:10],
            fg=ORANGE if self.draft else TEAL,
        )
        self.check.configure(text=f"✓ 接线核对通过    {len(n.parts)} 个器件   {len(n.nets)} 个网络")
        self.search.configure(values=list(n.parts) + list(n.nets))
        for key, b in self.change.items():
            b.current(int(n.values[key]) - (key == "phases"))
        if "平衡桥" in self.regions:
            self.regions["平衡桥"].configure(state="normal" if "L_BAL" in n.parts else "disabled")
        self.apply_button.configure(
            text=("应用并重算" if self.trial else "应用到工程") if self.draft else "完成"
        )
        if self.ref not in n.parts:
            self.ref = next(iter(n.parts))
        if self.node not in n.parts[self.ref].nodes:
            self.node = n.parts[self.ref].nodes[0]
        self.describe()
        zone = self.canvas.fit_zone
        if zone:
            self.canvas.fit(zone)
        else:
            self.canvas.paint()
        self.message(
            "预览未写入工程。应用成功后可用 Ctrl+Z 撤销。"
            if self.draft
            else "点击器件改值，点击导线查看同网引脚。滚轮缩放，拖动平移。"
        )

    def message(self, text, error=False):
        self.hint.configure(text=text, fg=ORANGE if error else SUB)

    def choose(self, key, center=False, keep_node=False):
        if not self.preview():
            return
        if key in self.net.nets:
            self.node = key
            if key not in self.net.parts[self.ref].nodes:
                self.ref = self.net.nets[key][0][0]
        elif key in self.net.parts:
            self.ref = key
            p = self.net.parts[key]
            if not keep_node or self.node not in p.nodes:
                self.node = p.nodes[-1] if key.startswith("L1_") else p.nodes[0]
        else:
            return
        self.describe()
        if center:
            self.canvas.fit(region(self.net.parts[self.ref]))
        else:
            self.canvas.paint()

    def find(self, _event=None):
        key = locate(self.net, self.search.get())
        if key:
            self.choose(key, True)
        else:
            self.message("找不到这个器件或网络。可输入 IINV、L1_L、Cf、X_L、DC_P 等名称。", True)

    def neighbour(self, _event):
        sel = self.connections.curselection()
        if sel:
            self.choose(self.net.nets[self.node][sel[0]][0], True, True)

    def describe(self):
        n, p = self.net, self.net.parts[self.ref]
        self.title_line.configure(text=f"{p.ref}   {p.label}")
        value = p.display() if p.value is not None else ""
        if p.series_ohm is not None:
            value += f"    ·    串联 {p.series_ohm * 1e3:.5g} mΩ"
        if p.kind == "nigbt":
            value = "斜率电阻   " + value
        if p.kind == "nmos":
            value = "导通电阻   " + value
        if p.ref.startswith("V_GRID"):
            value += " RMS"
        self.value_line.configure(text=value)
        for box in (self.pins, self.param):
            for widget in box.winfo_children():
                widget.destroy()
        for i, (pin, net) in enumerate(zip(p.pins, p.nodes)):
            selected = net == self.node
            b = button(
                self.pins,
                f"{pin}   {net}",
                lambda node=net: self.choose(node),
                bg="#e0edff" if selected else WASH,
                fg=BLUE if selected else SUB,
                size=13,
            )
            b.configure(padx=6, pady=5)
            b.grid(row=i // 2, column=i % 2, sticky="ew", padx=(0, 3), pady=2)
            self.pins.columnconfigure(i % 2, weight=1)
        self.inputs = {}
        for i, key in enumerate(p.fields):
            meta = self.fields[key]
            name = meta["label"]
            if len(name) > 15:
                name = name[:14] + "…"
            label(self.param, name, 14).grid(row=i, column=0, sticky="w", pady=4)
            entry = ttk.Entry(self.param, font=(FONT, -15), width=10, justify="right")
            entry.insert(0, format(n.values[key], ".12g"))
            entry.grid(row=i, column=1, sticky="ew", padx=6, pady=3)
            entry.bind("<Return>", lambda _: self.preview())
            entry.bind(
                "<KeyRelease>",
                lambda _: self.apply_button.config(text="应用并重算" if self.trial else "应用到工程"),
            )
            self.inputs[key] = (entry, entry.get())
            label(self.param, meta["unit"], 13, SUB).grid(row=i, column=2, sticky="w")
        self.param.columnconfigure(1, weight=1)
        self.preview_button.configure(state="normal" if p.fields else "disabled")
        signal = p.signal
        ok = (
            self.trial
            and not self.draft
            and signal in self.trial.signals
            and self.trial.r.get("power_network_sha256") == n.net_id
        )
        self.probe.configure(
            state="normal" if ok else "disabled",
            text=("接示波器   " + self.trial.reading(signal)) if ok else "接示波器",
        )
        tags = [
            route
            for route, port in n.ports.items()
            if port.branch == p.ref or (not port.branch and (port.pos, port.neg) == p.nodes)
        ]
        notes = []
        if tags:
            names = []
            for route in tags:
                entry = self.channels[route]
                pin = entry["binding"]
                dest = (
                    ("主" if pin["role"] == "main" else "辅") + pin["pin"]
                    if pin["status"] == "ok"
                    else "未分配"
                )
                names.append(f"{entry['code']} → {dest}")
            notes.append("采样　" + " / ".join(names))
        if ok:
            notes.append("示波器　" + self.trial.signals[signal][0])
        if p.fields:
            shared = [other.ref for other in n.parts.values() if other != p and p.fields[0] in other.fields]
            if shared:
                notes.append("首项同步修改 " + "、".join(shared[:3]) + (" 等" if len(shared) > 3 else ""))
        else:
            notes.append("台架固定参数，随拓扑生成。")
        if not notes:
            notes.append("参数使用工程单位，导出网表按 SI 单位换算。")
        self.note.configure(text="　·　".join(notes))
        links = n.nets[self.node]
        self.adj.configure(text=f"{self.node}   /   {len(links)} 个引脚")
        ref, voltage = n.voltage_probes.get(self.node, ("", ""))
        if (
            self.trial
            and not self.draft
            and voltage in self.trial.signals
            and self.trial.r.get("power_network_sha256") == n.net_id
        ):
            self.voltage.configure(text=f"对 {ref}   {self.trial.reading(voltage)}")
            self.voltage.pack(side="right")
        else:
            self.voltage.pack_forget()
        self.connections.delete(0, "end")
        for j, (ref, pin) in enumerate(links):
            self.connections.insert("end", f"  {ref}  ·  {pin}      {n.parts[ref].label}")
            if ref == p.ref:
                self.connections.itemconfigure(j, foreground=TEAL, bg="#daf5ef")
        self.branch.configure(
            text=f"{p.stage}     /     {p.ref}     ·     "
            + "      ".join(f"{pin} → {node}" for pin, node in zip(p.pins, p.nodes))
        )
        if n.topology == "dc_single" and n.bdc:
            eq = n.plant()
            self.foot.configure(
                text=f"整机等效    BDC {n.modules} 相并联    {eq['inductance'] * 1e6:.5g} µH   /   {eq['resistance'] * 1e3:.5g} mΩ     ·     图中触点按闭合处理，EPS 断开"
            )
        else:
            self.foot.configure(
                text="主功率开关电路    ·    端口按运行工况连接，外部 PWM 从同名控制网络接入。"
            )

    def edits(self):
        changes = {k: b.current() + (k == "phases") for k, b in self.change.items()}
        changes.update({k: e.get() for k, (e, old) in self.inputs.items() if e.get() != old})
        return {k: v for k, v in changes.items() if v != self.net.values[k]}

    def preview(self):
        delta = self.edits()
        if not delta:
            return True
        try:
            candidate = circuit.compile_power(self.net.topology, {**self.net.values, **delta})
            verified = power_spice.compiled_network(candidate)
        except (ArithmeticError, ValueError) as exc:
            self.message(str(exc), True)
            return False
        self.net = candidate
        self.bench = verified
        self.sheet = verified.sheet
        self.sync()
        return True

    def reset(self):
        self.net = self.original
        self.bench = power_spice.compiled_network(self.net)
        self.sheet = self.bench.sheet
        self.sync()

    def dismiss(self):
        if (self.draft or self.edits()) and not messagebox.askyesno(
            "退出电路模型", "放弃本次未应用的电路修改？", parent=self
        ):
            return
        self.destroy()

    def measure(self, key=None):
        if self.draft or self.edits():
            self.message("请先应用电路修改，待计算完成后再接探头。", True)
            return
        key = key or self.net.parts[self.ref].signal
        if self.trial and key in self.trial.signals and self.trial is self.app.editor.trial:
            self.destroy()
            self.app.editor.pick(key)

    def apply(self):
        if not self.preview():
            return False
        if not self.draft:
            self.destroy()
            return True
        app = self.app
        if self.original.net_id != circuit.from_project(app.data).net_id:
            self.message("原工程已改变。请关闭并重新打开电路模型。", True)
            return False
        values = dict(self.net.values)
        if app.kind == "bench":
            b = app.editor
            if not b.simulate(b.cfg, tick=self.trial.tick if self.trial else None, power=values):
                return False
            self.destroy()
        else:
            # Rebuild editors against the new project revision so a stale form cannot
            # silently overwrite the graph on the next save. Keep the existing undo stack.
            data = {**app.data, "power": {**app.data["power"], self.net.topology: values}}
            go_power = app.kind == "power"
            self.destroy()
            app._replace(data, app.path, restoring=True)
            if go_power:
                app.open_power()
            app.status.set("电路模型已应用。Ctrl+Z 可撤销。")
        return True

    def export(self, suffix):
        if not self.preview():
            return
        name = "LTspice 主功率网表" if suffix == ".cir" else "主功率连接表"
        path = filedialog.asksaveasfilename(
            parent=self,
            title="导出" + name,
            defaultextension=suffix,
            initialfile=f"PCS_{self.net.topology}_{self.net.net_id[:8]}{suffix}",
            filetypes=[(name, "*" + suffix)],
        )
        if not path:
            return
        try:
            target = Path(path)
            if target.suffix.lower() != suffix or (
                self.app.path and target.resolve() == self.app.path.resolve()
            ):
                raise ValueError("请选择相应扩展名的新文件，请勿覆盖当前工程。")
            power_spice.export_network(self.bench, target, data=self.app.data)
        except (ValueError, OSError) as exc:
            self.message(str(exc), True)
            return
        self.message(f"已导出{('草稿' if self.draft else '工程')}   {target.name}")
