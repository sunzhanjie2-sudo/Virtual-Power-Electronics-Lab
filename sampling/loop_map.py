"""Drill-down navigation for one live instrument rack, independent of the viewing level."""

from copy import deepcopy
import tkinter as tk

from . import dsp, model, project, signal_catalog as catalog, loop_routes as rt
from .bench_canvas import BenchCanvas
from .loop_drawing import DetailCanvas, BLUE, INK, SUB, CATS
from .display import screen_font as F

OVERVIEWS = ("home", "power", "battery", "grid", "pv")
SETS = {
    "trip": rt.tracked("trip"),
    "link": ("tx", "rx", "rx_age", "link_ok", "can_value", "permit", "fw_enable", "ac_enabled"),
}


class LoopMap:
    def __init__(self, bench, board, bar):
        from .bench_view import menu_button, button

        self.b = bench
        self.page = "home"
        self.code = "IINV"
        self.edges = (-218, 1845)
        self.deck = 790
        self.layers = {k: tk.BooleanVar(bench, True) for k in CATS}
        self.paper = BenchCanvas(board, bench)
        self.detail = DetailCanvas(board, bench)
        bench.circuit = self.paper
        self.paper.pack(fill="both", expand=True)
        self.paper.bind("<space>", lambda _: bench.toggle())
        self.crumb = tk.Frame(bar, bg="white")
        self.crumb.pack(side="left")
        self.nav = menu_button(bar, "分区", side="right")
        for k in (
            "home",
            "power",
            "battery",
            "pv",
            "grid",
            "lcl",
            "sense",
            "control",
            "driver",
            "protect",
            "link",
            "relay",
        ):
            self.nav.add_command(label=rt.TITLES[k], command=lambda route=k: self.go(route))
        self.nav.add_separator()
        self.nav.add_command(label="当前闭环同测", command=self.trace)
        self.nav.add_command(label="上一级   Backspace", command=self.back)
        self.layer_menu = menu_button(bar, "图层", side="right")
        for k, title in [
            ("sample", "采样与 ADC"),
            ("pwm", "PWM 与驱动"),
            ("trip", "保护封锁"),
            ("bus", "通信与状态"),
        ]:
            self.layer_menu.add_checkbutton(
                label=title, variable=self.layers[k], command=self.redraw, foreground=CATS[k]
            )
        self.layer_menu.add_separator()
        self.layer_menu.add_command(label="全部显示", command=lambda: self.visibility(True))
        self.layer_menu.add_command(label="隐藏信号连线", command=lambda: self.visibility(False))
        self.titlebutton = button
        self.draw_crumb()
        for c in (self.paper, self.detail):
            c.bind("<BackSpace>", lambda e: self.back())
            c.bind("<Alt-Left>", lambda e: self.back())

    def visibility(self, on):
        for val in self.layers.values():
            val.set(on)
        self.redraw()

    def compact(self, h):
        b = self.b
        if not hasattr(b, "strip") or h < 100:
            return
        hidden = h < 640 or (h < 745 and b.user_log)
        if hidden and b.strip.winfo_manager():
            b.strip.pack_forget()
        elif not hidden and not b.strip.winfo_manager():
            b.strip.pack(side="bottom", fill="x", before=b.jacks if b.jacks.winfo_manager() else b.circuit)
        inline = self.page in rt.POINTS or self.page == "lcl"
        if (h < 570 or (h < 685 and b.user_log) or inline) and b.jacks.winfo_manager():
            b.jacks.pack_forget()
        elif h >= 570 and not (h < 685 and b.user_log) and not inline and not b.jacks.winfo_manager():
            b.jacks.pack(side="bottom", fill="x", padx=6, pady=(1, 4), before=b.circuit)

    def redraw(self):
        self.b.circuit._redraw_later()

    def draw_crumb(self):
        for w in self.crumb.winfo_children():
            w.destroy()
        pages = rt.trail(self.page)
        if self.page != "home":
            self.titlebutton(self.crumb, "‹", self.back).configure(fg=BLUE)
        n = len(pages)
        if n > 2 and self.b.winfo_width() < 1560:
            pages = [pages[0], pages[-1]]
        for k in pages:
            actual = k == self.page
            title = rt.TITLES[k]
            if not actual:
                title += "   /"
            t = self.titlebutton(self.crumb, title, lambda p=k: self.go(p))
            t.configure(fg=INK if actual else BLUE, padx=3, font=F(t, 14, actual, compact=True))
        if self.page == "home":
            tag = tk.Label(
                self.crumb,
                text="单相 HERIC",
                font=F(self.crumb, 12, True, compact=True),
                bg="white",
                fg=SUB,
            )
            tag.pack(side="left", padx=4)

    def back(self):
        self.go(rt.PARENT.get(self.page, "home"))
        return "break"

    def focus(self, code):
        if code not in catalog.PATHS and code not in ("relay", "trip", "lcl"):
            return
        if self.code != code:
            self.code = code
            if self.page not in rt.POINTS:
                self.redraw()

    def load_channel(self):
        route, pt = rt.POINTS[self.page]
        ch = self.b.app.data["channels"][route]
        values = ch["values"]
        result = model.calculate(pt.kind, ch["method"], values)
        self.detail.show(pt.kind, ch["method"], values, result)

    def loaded(self):
        b = self.b
        for c in (self.paper, self.detail):
            c.probes.available = set(b.trial.signals)
            c.probes.hide_tip()
        if self.page in rt.POINTS:
            self.load_channel()
        self.redraw()

    def go(self, page):
        b = self.b
        if page not in rt.TITLES:
            return
        if page in rt.POINTS and not b.trial:
            return
        old = b.circuit
        new = self.paper if page in OVERVIEWS else self.detail
        old.probes.hide_tip()
        old.delete("wire-drag")
        self.page = page
        if old is not new:
            old.pack_forget()
            b.circuit = new
            new.pack(fill="both", expand=True)
            new.probes.selected = old.probes.selected.copy()
            new.probes.positive = old.probes.positive
        new.mode = None if page == "home" else page
        new._pan = new._press_point = new._press = None
        new.probes.reset()
        if page in rt.POINTS:
            self.focus(page)
            b.jacks.choose(page)
            new._selected_key = None
            self.load_channel()
        if page in rt.DRIVES:
            self.focus(rt.DRIVES[page][2])
        if page == "lcl":
            self.focus("lcl")
            b.jacks.choose("LCL")
        if page == "relay":
            self.focus("relay")
            b.jacks.choose("Kgrid")
        if page == "protect":
            self.focus("ILEAK")
            b.jacks.choose("ILEAK")
        if page in ("control", "main", "aux", "link", "pwm"):
            b.jacks.choose("DSP")
        new.fit()
        new._redraw_later()
        self.draw_crumb()
        self.compact(b.winfo_height())
        new.focus_set()
        b.app.status.set(
            "  ›  ".join(rt.TITLES[k] for k in rt.trail(page))
            + "    ·    点框展开，点端子测量。Backspace 返回上级，Ctrl + 滚轮缩放。"
        )

    def trace(self):
        b = self.b
        if not b.trial:
            return
        keys = rt.tracked(self.code)
        if not set(keys).issubset(b.trial.signals):
            if "dsp" not in b.cfg:
                b.enable_dsp(self.trace)
            return
        b.pause()
        b.select(keys)
        b.jacks.choose({"relay": "Kgrid", "trip": "Kgrid", "lcl": "LCL"}.get(self.code, self.code))
        b.set_zoom(5)
        b.app.status.set("已同测    " + rt.caption(b.trial, self.code) + "   ·   各级共用仿真时间。")

    def timing(self):
        b = self.b
        if "dsp" not in b.cfg:
            return b.enable_dsp(self.timing)
        keys = ("gate_ns", "bdc_dead_ns", "inv_dead_ns")

        def submit(values):
            config = deepcopy(b.cfg)
            config["dsp"].update(zip(keys, values))
            return b.simulate(config, tick=b.trial.tick)

        return b.dialog(
            "驱动时序    /    双 DSP",
            [(dsp.FIELDS[k][0], b.cfg["dsp"][k], "ns") for k in keys],
            submit,
            tip="传播延时作用于四组 PWM 装载。死区内按各相电流方向选择续流通路。保护封锁立即清空待生效指令。填 0 可恢复理想驱动。",
        )

    def tune(self, code, chosen=None):
        b = self.b
        if not b.trial or b.calculating:
            return
        route, pt = rt.POINTS[code]
        ch = b.app.data["channels"][route]
        v = ch["values"]
        fields = {f["key"]: f for f in model.METHODS[pt.kind][ch["method"]]["fields"]}
        wanted = [
            chosen,
            "r_shunt_ohm",
            "r_high",
            "r_low",
            "series_count",
            "r_gain",
            "r_feedback",
            "feedback_cap_nf",
            "filter_r_ohm",
            "cap_nf",
            "offset",
            "threshold_high",
            "threshold_low",
            "r_pullup",
            "r_ntc_25",
            "op_gbw_mhz",
        ]
        keys = list(dict.fromkeys(k for k in wanted if k in v and k in fields))
        if len(keys) < 3:
            keys.extend(k for k in fields if k in v and k not in keys)
        keys = keys[: 10 if b.winfo_height() > 780 else 7]

        def submit(values):
            update = {**v, **dict(zip(keys, values))}
            model.calculate(pt.kind, ch["method"], update)
            data = deepcopy(b.app.data)
            data["channels"][route]["values"] = update
            checked = project.checked(data)
            return b.simulate(b.cfg, channels=checked["channels"], tick=b.trial.tick, force=True)

        return b.dialog(
            code + "    /    " + pt.name,
            [(fields[k]["label"], v[k], fields[k]["unit"]) for k in keys],
            submit,
            tip="元件值写入当前工程。求解成功后替换记录，保留游标和探头。Ctrl+Z 可撤销。"
            if code in catalog.PATHS
            else "该通道用于电路设计。调整参数会更新原理图和计算结果，整机没有该通道的波形。",
        )

    def act(self, action):
        b = self.b
        op, _, key = action.partition("/")
        if op == "go":
            return self.go(key)
        if not b.trial or b.calculating:
            b.app.status.set("请等当前求解完成。")
            return
        if op == "set":
            if key in rt.DRIVES:
                keys = rt.driver_keys(key)
            elif key in rt.RELAYS:
                keys = [key + "_cmd", key]
            else:
                keys = SETS[key]
            if not set(keys).issubset(b.trial.signals):
                return b.enable_dsp(lambda: self.act(action))
            b.pause()
            return b.select(keys)
        if op == "pins":
            return b.app.open_mcu()
        if op == "scan":
            return b.app.open_scan()
        if op == "channel":
            return b.app.open_channel(rt.POINTS[key][0])
        if op == "studio":
            w = b.studio()
            if w:
                w.tabs.select(1)
        if op == "frame":
            return b.frame_detail()
        if op == "enable":
            return b.enable_dsp(self.redraw)
        if op == "act":
            return b.sources.act(key)
        if op == "edit":
            return b.configure_item(key)
        if op == "tune":
            return self.tune(key)
        if op == "exp":
            return b.experiment(key)
        if op == "chain":
            return b.chain(key)
        if op == "timing":
            return self.timing()
        if op == "lcl":
            return b.lcl_view(key)
        if op == "trace":
            return self.trace()
