"""Interactive, resolution independent drawings on the existing Tk probe surface."""

from . import theme, signal_catalog as catalog, loop_routes as rt
from .probes import ProbeLayer
from .diagrams import CircuitCanvas

INK = "#132c43"
SUB = "#50677e"
BORDER = "#bcd0e1"
OFF = "#f4f8fc"
WHITE = "#ffffff"
BLUE = "#145eb4"
AMP = "#007963"
RED = "#ba3645"
PWM = "#6048b3"
CAN = "#a45508"
PALE = {BLUE: "#eaf3ff", PWM: "#f3efff", AMP: "#e5f7f4", RED: "#fff1f0", CAN: "#fff6e8"}
CATS = {"sample": AMP, "pwm": PWM, "trip": RED, "bus": CAN}


def tags(action):
    return ("flow:lab:" + action, "nav:" + action) if action else ()


class Drawing:
    """Primitive blocks, directed links and test points, in local schematic units."""

    def __init__(self, c):
        self.c = c
        self.b = c.bench
        self.tr = self.b.trial
        self.nav = self.b.diagram
        self.inks = []
        self.taps = []
        self.cache = {}
        self.status = []
        self.focus = []

    def txt(self, x, y, s, size=19, color=INK, bold=False, anchor="w", action=None, limit=None):
        c = self.c
        px = min(40, max(10, round(size * c._scale * (0.94 + (self.b.app.font_size - 12) * 0.013))))
        item = c.create_text(
            *c._px((x, y)), text=s, fill=color, font=theme.font(px, bold), anchor=anchor, tags=tags(action)
        )
        if limit and s:
            max_px = limit * c._scale
            box = c.bbox(item)
            if box and box[2] - box[0] > max_px:
                px = max(9, int(px * max_px / (box[2] - box[0])))
                c.itemconfigure(item, font=theme.font(px, bold))
                box = c.bbox(item)
                if box[2] - box[0] > max_px + 3 and len(s) > 4:
                    n = max(2, int(len(s) * max_px / (box[2] - box[0])) - 2)
                    c.itemconfigure(item, text=s[:n] + "…")
        return item

    def box(self, x, y, w, h, fill=WHITE, edge=BORDER, action=None, width=1):
        return self.c.create_rectangle(
            *self.c._px((x, y, x + w, y + h)),
            fill=fill,
            outline=edge,
            width=max(1, round(width * self.c._scale)),
            tags=tags(action),
        )

    def path(self, pts, group, action=None, *, active=True, arrow=True, dash=False):
        if not self.nav.layers[group].get():
            return
        c = self.c
        ink = CATS[group]
        width = max(1.3, min(3.5, c._scale * 2.4))
        opts = {
            "width": width,
            "fill": ink if active else "#afbdcd",
            "tags": tags(action) + ("link:" + group,),
            "joinstyle": "round",
        }
        if dash:
            opts["dash"] = (4, 3)
        if arrow:
            opts.update(arrow="last", arrowshape=(8, 9, 4))
        item = c.create_line(*c._px(pts), **opts)
        if active:
            self.inks.append((item, group))

    def cell(self, x, y, w, h, title, note, action, color=BLUE, *, selected=False, size=21):
        self.box(
            x,
            y,
            w,
            h,
            PALE[color] if selected else WHITE,
            color if selected else BORDER,
            action,
            2 if selected else 1,
        )
        self.box(x, y, 4, h, color, "", action)
        self.txt(
            x + 16, y + h * (0.31 if note else 0.5), title, size, color, True, action=action, limit=w - 48
        )
        if note:
            self.txt(x + 16, y + h * 0.72, note, size * 0.79, SUB, action=action, limit=w - 38)
        self.txt(x + w - 16, y + h * 0.5, "›", size + 6, color, True, "center", action)

    def pad(self, k, x, y, *, name=None):
        if not self.tr or k not in self.tr.signals:
            return False
        title, u, _ = self.tr.signals[k]
        shape = u if u in ("V", "A", "W") else "A" if u == "mA" else "状态"
        self.c.probes.add(k, name or title, x, y, shape)
        return True

    def live(self, k, x, y, size=19, color=INK, anchor="w", limit=155):
        if not self.tr or k not in self.tr.signals:
            self.txt(x, y, "—", size, SUB, False, anchor)
            return
        item = self.txt(x, y, "", size, color, True, anchor, "pick/" + k)
        self.taps.append((item, k, limit))
        return item

    def tap(self, x, y, w, h, k, title=None, color=BLUE, *, long=False):
        ok = self.tr and k in self.tr.signals
        act = "pick/" + k if ok else "enable"
        title = title or (self.tr.signals[k][0] if ok else k)
        self.box(x, y, w, h, WHITE, BORDER, act)
        self.pad(k, x + 20, y + h / 2)
        self.txt(x + 38, y + h * 0.29, title, 18, color if ok else SUB, True, action=act, limit=w - 44)
        if ok:
            self.live(k, x + 38, y + h * 0.71, 17 if long else 20, INK, limit=w - 44)
        else:
            self.txt(x + 38, y + h * 0.71, "启用双 DSP", 15, SUB, action=act, limit=w - 42)

    def flag(self, x, y, k):
        if self.tr and k in self.tr.signals:
            self.status.append(
                (self.c.circle(x, y, 9, fill="#aabbca", outline="", tags=tags("pick/" + k)), k)
            )

    def sync(self):
        tr = self.b.trial
        if not tr or tr is not self.tr:
            return
        for item, k, limit in self.taps:
            v = self.b.read(k)
            if self.cache.get(item) == v:
                continue
            self.cache[item] = v
            if v in ("未就绪", "未装载"):
                v = "—"
            self.c.itemconfigure(item, text=v)
        for item, k in self.status:
            v = tr.signals[k][2][tr.tick]
            color = ("#d33944" if k in ("trip", "dsp_trip", "wd") else "#079071") if v else "#a2b4c7"
            if self.cache.get(item) != color:
                self.c.itemconfigure(item, fill=color)
                self.cache[item] = color

    def root(self):
        c = self.c
        x0, x1 = self.nav.edges
        mid = (x0 + x1) / 2
        # Opposite directions, with a separate channel through the middle for
        # ADC, communication and asynchronous inhibit. No electrical junctions.
        gap = 105
        w = mid - gap - x0
        y = self.nav.deck
        l = x0
        r = mid + gap
        small = c._scale < 0.36
        tiny = c._scale < 0.29
        self.feeds = {}
        code = self.nav.code
        leg = rt.LOOPS.get(code, {"trip": "protect", "lcl": "inv"}.get(code, "relay"))
        for x, head, act, color in [(l, "控制与驱动", "control", PWM), (r, "采样与保护", "sense", AMP)]:
            self.box(x, y, w, 478, OFF, BORDER, "go/" + act, 2)
            self.box(x, y, w, 66, PALE[color], "", "go/" + act)
            self.txt(x + 22, y + 34, head, 35, color, True, action="go/" + act)
            self.txt(x + w - 25, y + 34, "展开  ›", 29, color, True, "e", "go/" + act)
        # Paired reference ports keep the power drawing legible even on a small screen.
        solar = "pv2" if leg == "pv2" else "pv1"
        for i, (key, txt, k) in enumerate(
            [
                (solar, solar.upper(), solar + "_eff_duty"),
                ("bdc", "BDC", "bdc_eff_duty"),
                ("inv", "HERIC", "inv_eff_duty"),
                ("relay", "Kgrid", "grid_relay_cmd"),
            ]
        ):
            x = l + w * (i + 0.5) / 4
            self.bus_port(
                x, y, k, txt, "pwm", True, leg == key or (key == "pv1" and leg == "pv2"), "go/" + key
            )
        ports = ["IBAT", "VBUS", "IINV", "ILEAK", "VG"]
        if code in rt.BANKS["pvbank"][1]:
            ports.insert(0, code)
        for i, key in enumerate(ports):
            x = r + w * (i + 0.5) / len(ports)
            txt = key
            self.bus_port(x, y, catalog.PATHS[key][1], txt, "sample", False, code == key, "go/" + key)
        self.cell(
            l + 16,
            y + 80,
            w - 32,
            106,
            "PWM 驱动与继电器" if not tiny else "驱动与继电器",
            "BDC   /   HERIC   /   Boost   /   K" if not small else None,
            "go/driver",
            PWM,
            selected=leg != "protect",
            size=32,
        )
        self.flag(l + w - 78, y + 120, "dc_enabled")
        self.flag(l + w - 120, y + 120, "ac_enabled")
        self.path((l + w * 0.25, y + 259, l + w * 0.25, y + 188), "pwm", "go/pwm")
        self.path((l + w * 0.75, y + 259, l + w * 0.75, y + 188), "trip", "go/protect")
        self.txt(l + w * 0.25 + 26, y + 223, "PWM", 26, PWM, True, action="go/pwm")
        self.txt(l + w * 0.75 + 26, y + 223, "Trip", 26, RED, True, action="go/protect")
        dual = "dsp" in self.b.cfg
        size = 31
        self.cell(
            l + 16,
            y + 261,
            w * 0.46,
            192,
            "主 DSP" if dual else "主控",
            "ADC · ISR" if dual else "配置",
            "go/main",
            BLUE,
            selected=code != "ILEAK",
            size=size,
        )
        self.cell(
            l + w * 0.54,
            y + 261,
            w * 0.46 - 16,
            192,
            "辅 DSP" if dual else "辅核",
            "许可 · CAN" if dual else "未启用",
            "go/aux",
            CAN,
            selected=code == "ILEAK",
            size=size,
        )
        self.flag(l + w * 0.46 - 40, y + 317, "fw_enable")
        self.flag(l + w - 65, y + 317, "permit")
        self.path((l + w * 0.54, y + 358, l + 16 + w * 0.46, y + 358), "bus", "go/link")
        for i, (target, title, note, style) in enumerate(
            [
                ("dc", "电池与母线", "IBAT · VBUS", AMP),
                ("ac", "交流侧", "VG · IINV", AMP),
                ("pvbank", "光伏", "PV1 · PV2", AMP),
                ("protect", "保护联锁", "Trip · ILEAK", RED),
            ]
        ):
            tx = r + 16 + i % 2 * (w - 16) / 2
            ty = y + 80 + i // 2 * 195
            if small:
                title = title.replace("电池与母线", "直流侧")
            self.cell(
                tx,
                ty,
                (w - 48) / 2,
                178,
                title,
                note,
                "go/" + target,
                style,
                selected=code in (rt.BANKS.get(target, ("", ["ILEAK"]))[1]),
                size=32,
            )
        self.flag(r + w - 66, y + 367, "trip")
        for row, group, text, go in [
            (0, "sample", "ADC", "sense"),
            (1, "trip", "封锁", "protect"),
            (2, "bus", "状态", "link"),
        ]:
            yy = y + 139 + row * 132
            if not self.nav.layers[group].get():
                continue
            self.path((r, yy, mid - gap, yy), group, "go/" + go, dash=group == "bus")
            self.txt(mid, yy - 31, text, 27, CATS[group], True, "center", "go/" + go, limit=gap * 1.75)
        if self.tr:
            base = y + 499
            self.txt(l + 10, base + 11, "追踪", 28, BLUE, True, action="trace", limit=110)
            self.txt(
                l + 128,
                base + 11,
                rt.caption(self.tr, code),
                28,
                INK,
                True,
                action="trace",
                limit=x1 - x0 - 594,
            )
            self.txt(
                x1 - 10,
                base + 11,
                "LCL 同测  ›" if code == "lcl" else "闭环同测  ›",
                29,
                BLUE,
                True,
                "e",
                "trace",
                limit=376,
            )
        if code != "lcl":
            self.highlight()

    def highlight(self):
        c = self.c
        code = self.nav.code
        if not self.tr:
            return
        targets = rt.tracked(code)
        primary = targets[0] if targets else ""
        if code == "relay":
            primary = "grid_relay"
        for s in c.probes.sites:
            if s.key == primary and s.marker and c.probes.valid(s):
                x, y = c._px((s.x, s.y))
                c.create_oval(
                    x - 11, y - 11, x + 11, y + 11, outline=AMP, width=2, dash=(3, 2), tags="chain-focus"
                )
                if "sample" in self.feeds and s.y < 600:
                    dx = {
                        "IBAT": -16,
                        "VBUS": -34,
                        "IINV": 0,
                        "VG": 26,
                        "ILEAK": 34,
                        "VPV1": -20,
                        "VPV2": -20,
                        "IB1": 0,
                        "IB2": 0,
                    }.get(code, 0)
                    self.lead(s, dx, 639, "sample")
                break
        if "pwm" in self.feeds and self.nav.layers["pwm"].get():
            leg = rt.LOOPS.get(code)
            dest = {"inv": "qh1_gate", "pv1": "pv1_gate", "pv2": "pv2_gate", "bdc": "bdc1_gate"}.get(leg)
            pin = next((v for v in c.probes.sites if v.key == dest), None)
            if pin:
                self.lead(pin, 16 if leg in ("pv1", "pv2") else -24, 609, "pwm")

    def lead(self, site, dx, lane, group):
        # Route only the highlighted pair. Small insulated bridges indicate
        # crossings with the power rails, including the EPS return.
        c = self.c
        x = site.x + dx
        to, y = self.feeds[group]
        pts = [site.x, site.y]
        if dx:
            pts.extend((x, site.y))
        candidates = [550] if x < 910 else [391] if x < 1280 else [391, 483, 580]
        if x < 300:
            candidates.extend([211, 248, 314, (404, 373, 352, 333)[c._phase_count - 1]])
        elif x < 520:
            candidates.extend(
                [(404,), (373, 442), (352, 408, 464), (333, 381, 429, 477)][c._phase_count - 1]
            )
        for y0 in sorted(set(candidates)):
            if site.y + 20 < y0 < lane - 13:
                pts.extend([x, y0 - 10, x + 8, y0 - 6, x + 11, y0, x + 8, y0 + 6, x, y0 + 10])
        pts.extend([x, lane, to, lane, to, y])
        col = CATS[group]
        # Stop the line short of the text at the destination port.
        pts[-1] = y - 67
        xy = c._px(pts)
        c.create_line(*xy, fill=WHITE, width=4, tags="chain-focus")
        c.create_line(
            *xy,
            fill=col,
            width=1.6,
            dash=(5, 2),
            arrow="last" if group == "sample" else "first",
            arrowshape=(6, 7, 3),
            tags="chain-focus",
        )

    def bus_port(self, x, y, key, caption, group, up, active, action):
        if not self.nav.layers[group].get():
            return
        color = CATS[group]
        if active:
            self.feeds[group] = (x, y - 67)
        self.path((x, y - 3, x, y - 65) if up else (x, y - 65, x, y - 3), group, action, active=True)
        if self.pad(key, x, y - 67):
            if active:
                self.c.circle(x, y - 67, 18, fill="", outline=color, width=2)
        self.txt(x, y - 108, caption, 29, color if active else SUB, True, "center", action, limit=194)

    def header(self, name, note, action=None, button=""):
        self.txt(28, 37, name, 28, INK, True, limit=755)
        self.txt(29, 78, note, 17, SUB, limit=810)
        if action:
            self.cell(860, 18, 232, 64, button, None, action, BLUE, size=19)
        self.box(28, 105, 1064, 2, BORDER, "")

    def footer(self, title, actions=()):
        x = 1090
        for text, a in reversed(actions):
            w = max(133, 41 + len(text) * 18)
            self.cell(x - w, 535, w, 53, text, None, a, BLUE, size=17)
            x -= w + 10
        self.txt(30, 562, title, 17, SUB, limit=x - 46)

    def sense(self):
        self.header(
            "采样与保护",
            "先选功能组，再进入通道。圆点、菱形和方形是可接探头的端子。",
            "go/protect",
            "保护联锁",
        )
        for i, (group, (title, codes)) in enumerate(rt.BANKS.items()):
            x = 30 + i % 3 * 360
            y = 133 + i // 3 * 189
            live = sum(self.live_code(code) for code in codes)
            self.cell(
                x,
                y,
                340,
                163,
                title,
                "  ".join(codes),
                "go/" + group,
                AMP if live else BLUE,
                selected=self.nav.code in codes,
                size=25,
            )
            self.txt(
                x + 16,
                y + 85,
                f"{len(codes)} 路    ·    {live} 路记录" if live else f"{len(codes)} 路    ·    电路设计",
                17,
                SUB,
                action="go/" + group,
            )
        self.footer(
            "电路设计通道可查看原理图与参数，未接入整机仿真的通道没有波形。",
            [("引脚分配", "pins"), ("ADC 扫描", "scan")],
        )

    def live_code(self, code):
        return bool(self.tr and code in catalog.PATHS and catalog.PATHS[code][2] in self.tr.signals)

    def bank(self, page):
        name, codes = rt.BANKS[page]
        self.header(
            name + "   /   采样通道",
            "点通道名称展开电路。点右侧端子可测量调理电压和软件回读。",
            "go/sense",
            "全部采样",
        )
        height = min(115, 400 / len(codes))
        for i, code in enumerate(codes):
            x = 30
            y = 127 + i * height
            route, p = rt.POINTS[code]
            title = p.name.replace("采样", "").replace("检测", "").split("（")[0]
            bind = rt.connection(self.tr, code) if self.tr else {}
            pin = bind.get("pin") or "未分配"
            role = "辅核" if bind.get("role") == "aux" else "主核"
            self.cell(
                x,
                y,
                451,
                height - 11,
                code + "    " + title,
                role + "  " + pin,
                "go/" + code,
                AMP,
                selected=code == self.nav.code,
                size=20,
            )
            if self.live_code(code):
                *_, analog, hold, raw, read = catalog.PATHS[code]
                self.tap(512, y, 256, height - 11, analog, "调理输出", AMP)
                self.path((768, y + (height - 11) / 2, 803, y + (height - 11) / 2), "sample")
                self.tap(805, y, 282, height - 11, read, "工程量回读")
            else:
                self.cell(
                    512,
                    y,
                    575,
                    height - 11,
                    "电路设计    ·    无整机记录",
                    None,
                    "go/" + code,
                    BLUE,
                    size=17,
                )
        self.footer("各端口与当前工程的分配一致。", [("引脚分配", "pins"), ("ADC 扫描", "scan")])

    def control(self):
        self.header(
            "控制器与通信",
            "主核执行采样中断和 PWM 更新，辅核发布漏电许可。端子对应仿真记录。",
            "studio",
            "C 固件与配置",
        )
        self.cell(
            30,
            138,
            393,
            109,
            "主 DSP    /    ADC_ISR",
            "电压、电流、控制与执行",
            "go/main",
            BLUE,
            selected=True,
            size=24,
        )
        self.cell(
            694,
            138,
            393,
            109,
            "辅 DSP    /    AUX_ISR",
            "漏电判定与心跳",
            "go/aux",
            CAN,
            selected=True,
            size=24,
        )
        self.path((694, 190, 424, 190), "bus", "go/link")
        self.txt(559, 159, "CAN  心跳", 19, CAN, True, "center", "go/link")
        self.path((694, 224, 424, 224), "trip", "go/protect")
        for i, (k, title) in enumerate(
            [
                ("isr_main", "主核 ISR"),
                ("fw_enable", "主核许可"),
                ("rx", "接收帧"),
                ("permit", "辅核许可"),
                ("aux_frame", "辅核帧"),
            ]
        ):
            self.tap(30 + i * 215, 268, 197, 86, k, title)
        for j, (name, sub, action, col) in enumerate(
            [
                ("PWM 寄存器", "CMP  /  TOP", "go/pwm", PWM),
                ("核间通信", "发送、接收与超时", "go/link", CAN),
                ("保护联锁", "许可、Trip 与封锁", "go/protect", RED),
            ]
        ):
            self.cell(30 + j * 359, 385, 340, 110, name, sub, action, col)
        self.footer("双击控制器框打开固件与参数。", [("引脚分配", "pins"), ("逐帧调试", "frame")])

    def chip(self, aux):
        name = "辅 DSP" if aux else "主 DSP"
        cfg = self.b.cfg.get("dsp", {})
        role = "aux" if aux else "main"
        device = self.b.app.data["mcu"]["devices"][role]
        mhz = cfg.get("aux_mhz" if aux else "cpu_mhz")
        note = f"{device['name']}     ·     {device['adc_bits']} bit     ·     {device['adc_ref_v']:g} V"
        if mhz:
            note += f"     ·     {mhz:g} MHz"
        self.header(name + "    /    " + ("AUX_ISR" if aux else "ADC_ISR"), note, "studio", "编辑 C 固件")
        pins = self.tr.r.get("mcu", {}).get("pins", {}) if self.tr else {}
        active = [(k, v) for k, v in pins.items() if v.get("role", "main") == role]
        self.box(28, 124, 495, 389, OFF)
        self.txt(46, 152, "ADC    /    物理引脚与锁存时刻", 18, BLUE, True)
        for i, (code, v) in enumerate(sorted(active, key=lambda pair: pair[1].get("start_us", 0))):
            y = 195 + i * 40
            action = "go/" + code
            self.box(39, y - 18, 474, 36, WHITE, "", action)
            self.txt(52, y, code, 17, AMP, True, action=action)
            self.txt(
                139,
                y,
                str(v["pin"]) + "  ·  " + v["lane"] + str(v["rank"]),
                16,
                INK,
                action=action,
                limit=109,
            )
            p = self.tr.r["inputs"]
            cap = v.get("capture_us", p.get("i_capture" if code == "IBAT" else "capture_us", 0))
            self.txt(263, y, f"{cap:g} µs", 16, SUB, action=action)
            read = catalog.PATHS[code][-1]
            self.pad(read, 359, y)
            self.live(read, 377, y, 16)
        if aux:
            for n, k in enumerate(["leak_input", "leak_ma", "leak_count"]):
                self.tap(45, 232 + n * 90, 458, 79, k)
        if not active:
            self.txt(49, 201, "当前模式未记录该核的引脚", 16, SUB)
        items = (
            [
                ("aux_frame", "转换帧"),
                ("permit", "GPIO 许可"),
                ("tx", "CAN 发送"),
                ("aux_stop", "辅核停顿"),
                ("leak_code", "漏电原码"),
                ("dsp_trip", "联锁原因"),
            ]
            if aux
            else [
                ("isr_main", "ISR 次数"),
                ("fw_enable", "固件许可"),
                ("watch0", "Watch 0"),
                ("watch1", "Watch 1"),
                ("ac_request", "并网请求"),
                ("debug_pin", "调试 GPIO"),
            ]
        )
        for i, (k, title) in enumerate(items):
            self.tap(558 + i % 2 * 273, 125 + i // 2 * 97, 258, 84, k, title, BLUE, long=True)
        self.cell(
            558,
            425,
            530,
            87,
            "心跳与通信" if aux else "PWM 寄存器",
            "CAN   /   许可线" if aux else "BDC   ·   INV   ·   BOOST1   ·   BOOST2",
            "go/link" if aux else "go/pwm",
            CAN if aux else PWM,
        )
        self.footer(
            "点引脚行查看电路，点数值接入示波器。",
            [("引脚分配", "pins"), ("ADC 扫描", "scan"), ("逐帧调试", "frame")],
        )

    def bus(self):
        self.header(
            "核间通信    /    CAN",
            "辅核发出许可报文，主核按单程延时接收。GPIO 许可与 CAN 心跳分开记录。",
            "studio",
            "通信参数",
        )
        for i, (label, title, key) in enumerate(
            [
                ("辅 DSP", "发送计数", "tx"),
                ("CAN 链路", "接收计数", "rx"),
                ("主 DSP", "链路有效", "link_ok"),
            ]
        ):
            x = 30 + i * 375
            self.cell(x, 137, 308, 88, label, None, ["go/aux", "studio", "go/main"][i], CAN)
            self.tap(x, 238, 308, 90, key, title)
            self.tap(
                x,
                342,
                308,
                90,
                ["permit", "rx_age", "can_value"][i],
                ["辅核许可", "报文年龄", "最近许可值"][i],
            )
            if i:
                self.path((x - 66, 181, x - 1, 181), "bus")
        if "dsp" in self.b.cfg:
            d = self.b.cfg["dsp"]
            self.txt(
                32,
                483,
                f"发送周期  {d['heartbeat_ms']:g} ms       单程延迟  {d['latency_us']:g} µs       超时窗  {d['timeout_ms']:g} ms",
                21,
                CAN,
                True,
            )
        self.footer(
            "在设备当前时刻注入操作，Ctrl+Z 可撤销。",
            [("同测", "set/link"), ("断开心跳", "act/can_loss"), ("恢复心跳", "act/can_ok")],
        )

    def drivers(self, pwm):
        self.header(
            "PWM 寄存器" if pwm else "驱动与执行",
            "比较寄存器按计数器归零时刻装载。端口表示逻辑通道，等效占空比供估算，选择 20 µs/div 查看脉冲。",
            "timing",
            "驱动参数",
        )
        for i, (leg, (name, title, code, cmp, enable, key)) in enumerate(rt.DRIVES.items()):
            y = 128 + 98 * i
            x = 30
            top = (
                self.tr.r["inputs"].get({"bdc": "top", "inv": "inv_top"}.get(leg, "pv_top"))
                if self.tr
                else None
            )
            text = f"TOP   {top:g}" if top else title
            self.cell(
                x,
                y,
                206,
                82,
                name + "   ›   " + title,
                text,
                "go/" + leg,
                PWM,
                selected=rt.LOOPS.get(self.nav.code) == leg,
                size=18,
            )
            for j, (k, title) in enumerate(
                [(cmp, "装载 CMP"), (leg + "_duty", "PWM"), (leg + "_eff_duty", "驱动后"), (key, "一次量")]
            ):
                x = 259 + j * 214
                if j:
                    self.path((x - 30, y + 41, x - 2, y + 41), "pwm")
                self.tap(x, y, 185, 82, k, title, PWM)
        self.footer(
            "点左侧驱动名称进入内部。空值表示未装载。",
            [("继电器", "go/relay"), ("保护联锁", "go/protect"), ("逐帧调试", "frame")],
        )

    def leg(self, leg):
        name, title, code, cmp, enabled, meas = rt.DRIVES[leg]
        d = self.b.cfg.get("dsp", {})
        delay = d.get("gate_ns", 0)
        dead = d.get(leg + "_dead_ns", 0)
        text = f"传播延时  {delay:g} ns      " + (
            f"互补死区  {dead:g} ns" if leg in ("bdc", "inv") else "单管 Boost，无互补死区"
        )
        self.header(name + "    /    " + title + "驱动", text + "     ·     逐开关求解", "timing", "驱动参数")
        nodes = [
            (cmp, "计数器装载"),
            (leg + "_duty", "PWM 命令"),
            (leg + "_eff_duty", "等效驱动"),
            (meas, "电流反馈"),
        ]
        for i, (k, title) in enumerate(nodes):
            x = 30 + i * 276
            self.tap(x, 166, 229, 106, k, title, PWM)
            if i:
                self.path((x - 46, 219, x - 2, 219), "pwm")
        self.path((972, 274, 972, 305, 145, 305, 145, 274), "sample", "go/" + code, dash=True)
        self.cell(30, 349, 233, 121, code + "  采样", "ADC 输入", "go/" + code, AMP)
        self.cell(305, 349, 233, 121, "主 DSP", "ADC_ISR", "go/main", BLUE)
        self.path((264, 410, 303, 410), "sample")
        self.tap(585, 349, 232, 121, enabled, "驱动使能", RED)
        self.path((702, 349, 702, 319), "trip", arrow=False)
        self.path((702, 291, 702, 274), "trip")
        self.cell(858, 349, 228, 121, "保护联锁", "Trip  /  许可", "go/protect", RED)
        self.path((857, 410, 819, 410), "trip")
        self.txt(
            30, 507, "探头显示占空比。双击示波器波形查看脉冲。故障封锁会清除待生效的驱动。", 17, SUB
        )
        self.footer(
            "驱动参数改变后将重新求解当前工况。",
            [("同测", "set/" + leg), ("逐帧调试", "frame"), ("返回驱动", "go/driver")],
        )

    def relays(self):
        self.header(
            "继电器    /    命令与触点",
            f"机械延时  {self.b.cfg['relay_ms']:g} ms    ·    Kgrid 的两级串联触点采用同一反馈。",
            "edit/grid_relay",
            "触点延时",
        )
        for i, (k, title) in enumerate(rt.RELAYS.items()):
            y = 142 + 126 * i
            self.cell(30, y, 259, 96, title + "继电器", ("Kpre", "Kbat", "Kgrid")[i], "set/" + k, BLUE)
            self.tap(340, y, 288, 96, k + "_cmd", "线圈命令")
            self.path((628, y + 48, 793, y + 48), "pwm")
            self.txt(709, y + 22, f"{self.b.cfg['relay_ms']:g} ms", 16, PWM, True, "center")
            self.tap(796, y, 288, 96, k, "触点反馈", AMP)
        self.footer(
            "单击左侧名称对比命令与反馈。",
            [("合闸实验", "exp/relay"), ("模拟拒动", "act/ac_open"), ("恢复", "act/ac_ok")],
        )

    def protect(self):
        self.header(
            "保护联锁    /    硬件与固件",
            "IBAT 比较器直接检测支路总电流，漏电由辅核按 ADC 帧判定。外部 Trip 单独封锁。",
            "exp/trip",
            "Trip 实验",
        )
        p = self.tr.r["inputs"] if self.tr else {}
        note = f"{p['trip_lo']:g} ～ {p['trip_hi']:g} A" if "trip_hi" in p else "需 MCU 模式"
        items = [
            ("branch_a", "支路电流", "IBAT 比较器", note, "go/IBAT", "dc_enabled", "BDC 使能"),
            (
                "leak_ma",
                "漏电回读",
                "辅核越限判定",
                "连续 " + str(int(self.b.cfg.get("dsp", {}).get("debounce", 0))) + " 帧",
                "go/ILEAK",
                "permit",
                "辅核许可",
            ),
            ("trip", "外部 Trip", "异步封锁", "请求与实际分开", "set/trip", "ac_enabled", "并网桥使能"),
        ]
        for i, (k, n, text, sub, action, out, desc) in enumerate(items):
            y = 133 + i * 113
            self.tap(30, y, 275, 91, k, n, RED)
            self.path((305, y + 45, 396, y + 45), "trip")
            self.cell(398, y, 328, 91, text, sub, action, RED)
            self.path((726, y + 45, 810, y + 45), "trip")
            self.tap(811, y, 277, 91, out, desc, RED)
        self.txt(31, 494, "整机采集 100 µs / 点。内部封锁时间请查看逐帧记录和首故障。", 18, SUB)
        self.footer(
            "点中间模块查看判定链。",
            [
                ("漏电实验", "exp/leak"),
                ("同测", "set/trip"),
                ("注入 Trip", "act/trip"),
                ("清除 Trip", "act/trip_clear"),
            ],
        )

    def lcl(self):
        c = self.c
        parts = self.nav.paper.network.parts
        if not self.tr or "grid_a" not in self.tr.signals:
            self.header("LCL 滤波器", "当前记录不含三支路电流。", "lcl/all", "启用双 DSP")
            self.txt(560, 270, "切换到双 DSP，按当前工程求解 L1、Cf 和 L2。", 23, SUB, True, "center")
            return
        self.header(
            "LCL 分流    /    逆变桥与电网",
            "瞬时电流按箭头取正。IINV 采样取自 RSH_INV，EPS 断开，电网端电流等于 L2 电流。",
            "edit/lcl",
            "滤波器参数",
        )
        # Register the physical points before the readout cards so an attached
        # channel number lands on the component, not on a duplicate label.
        y, n = 255, 390
        c.probes.span("bridge_a", "RSH_INV 与 L1 串联 · IINV", 109, y, 397, y, "A", at=(178, y))
        c.probes.span("grid_a", "L2 电流 · 向电网为正", 536, y, 700, y, "A", at=(661, y))
        c.probes.span("cf_a", "Cf 和 Rd 串联 · 向下为正", 470, 268, 470, 307, "A")
        c.probes.span("rd_v", "Rd 上端对 INV_N", 470, 317, 470, 372, at=(470, 329))
        c.probes.span("grid_relay", "Kgrid · 触点反馈", 823, y, 898, y, "状态", at=(831, y))
        c.probes.span("grid_a", "网端电流 · EPS 断开", 917, y, 984, y, "A")
        for x, key in [(55, "bridge_v"), (470, "lcl_v"), (756, "inv_out_v"), (1063, "grid_v")]:
            self.pad(key, x, y)
        for x, title, k in [
            (29, "L1   逆变电感电流", "bridge_a"),
            (403, "Cf   滤波支路电流", "cf_a"),
            (777, "L2   并网电流", "grid_a"),
        ]:
            self.box(x, 122, 314, 65, PALE[AMP], "#a4d8ca", "pick/" + k)
            self.txt(x + 14, 154, title, 18, AMP, True, action="pick/" + k, limit=157)
            self.live(k, x + 299, 154, 22, INK, "e", limit=133)
        for x, sign in [(373, "="), (747, "+")]:
            self.txt(x, 154, sign, 30, SUB, True, "center")
        c.terminal(55, y)
        c.terminal(55, n)
        c.line(55, y, 154, y)
        c.rect(154, y - 9, 202, y + 9)
        c.line(202, y, 229, y)
        c.inductor(229, 411, y, "")
        c.line(411, y, 470, y)
        c.inductor(470, 740, y, "")
        c.line(740, y, 833, y)
        c.line(55, n, 833, n)
        for yy in (y, n):
            c.line(892, yy, 1063, yy)
            c.line(833, yy, 892, yy, width=2, tags=(f"pole-{yy}",))
            for xx in (833, 892, 1063):
                c.terminal(xx, yy)
        c.line(862, 274, 862, 365, dash=(5, 6), color=BORDER)
        c.line(470, y, 470, 294)
        c.line(447, 294, 493, 294, width=2)
        c.line(447, 306, 493, 306, width=2)
        c.line(470, 306, 470, 338)
        c.rect(461, 338, 479, 372)
        c.line(470, 372, 470, n)
        for yy in (y, n):
            c.dot(470, yy)
        for x1, y1, x2, y2 in [(86, 236, 130, 236), (429, 276, 429, 320), (686, 236, 726, 236)]:
            c.line(x1, y1, x2, y2, color=AMP, width=2.5, arrow="last")
        for x, name, key in [
            (60, "HERIC", "bridge_v"),
            (178, "RSH_INV", "bridge_a"),
            (320, "L1  " + parts["L1_L"].display(), "bridge_a"),
            (470, "中点 X", "lcl_v"),
            (605, "L2  " + parts["L2_L"].display(), "grid_a"),
            (756, "INV_L1", "inv_out_v"),
            (862, "Kgrid", "grid_relay"),
            (1038, "Grid_L", "grid_v"),
        ]:
            self.txt(x, 212, name, 17, INK, True, "center", "pick/" + key, limit=124)
        self.txt(513, 296, "Cf   " + parts["C_F_L"].display(), 18, INK, True, action="pick/cf_v", limit=147)
        self.txt(513, 355, "Rd   " + parts["R_D_L"].display(), 18, INK, True, action="pick/rd_v", limit=147)
        self.txt(55, 365, "INV_N", 17, SUB, True)
        self.txt(1063, 365, "Grid_N", 17, SUB, True, "e")
        self.live("bridge_v", 55, 310, 20, BLUE)
        self.live("inv_out_v", 756, 310, 20, BLUE, "center")
        self.live("grid_v", 1063, 310, 20, BLUE, "e")
        self.live("grid_relay", 894, 332, 18, PWM)
        self.txt(212, 314, "IINV  →  ADC", 18, AMP, True, action="go/IINV")
        self.live("pin_iinv", 212, 348, 20, AMP)
        self.pad("pin_iinv", 187, 348)
        for i, (key, title) in enumerate(
            [
                ("l1_v", "L1 压降"),
                ("lcl_v", "X 对 INV_N"),
                ("cf_v", "Cf 两端"),
                ("rd_v", "Rd 两端"),
                ("l2_v", "L2 压降"),
                ("grid_inst_w", "网端瞬时功率"),
            ]
        ):
            self.tap(28 + i * 179, 422, 169, 83, key, title, CAN if i == 5 else BLUE)
        self.footer(
            "X 点电压 = Cf 电压 + Rd 电压",
            [
                ("同测三电流", "lcl/amps"),
                ("电压对照", "lcl/volts"),
                ("周期表", "lcl/rms"),
                ("八路同测", "lcl/all"),
                ("IINV 电路", "go/IINV"),
            ],
        )

    def channel(self, code):
        _, pt = rt.POINTS[code]
        live = self.live_code(code)
        bind = rt.connection(self.tr, code) if self.tr else {}
        role = "辅 DSP" if bind.get("role") == "aux" else "主 DSP"
        pin = bind.get("pin") or "未分配"
        self.txt(30, -45, code + "    /    " + pt.name, 23, INK, True, limit=558)
        self.txt(
            30,
            -9,
            role + "   " + pin + "     ·     " + ("整机同步" if live else "电路设计   ·   无整机记录"),
            17,
            AMP if live else SUB,
            True,
            limit=540,
        )
        self.cell(603, -69, 216, 70, "编辑元件", None, "tune/" + code, AMP, size=19)
        self.cell(836, -69, 256, 70, "详细计算与选型", None, "channel/" + code, BLUE, size=19)
        if live:
            keys = catalog.path_keys(code, self.tr.signals)
            width = (1060 - 18 * (len(keys) - 1)) / len(keys)
            for i, k in enumerate(keys):
                slot = catalog.PATHS[code].index(k)
                title = ("", "一次量", "调理输出", "已发布锁存值", "ADC 原码", "回读")[slot]
                x = 30 + i * (width + 18)
                if i:
                    self.path((x - 18, 553, x - 1, 553), "sample")
                self.tap(x, 512, width, 82, k, title, AMP if slot < 3 else BLUE, long=True)
            self.txt(30, 641, "点测点接探头，点器件改参数。", 17, SUB)
            self.cell(531, 611, 160, 58, "整链同测", None, "chain/" + code, AMP, size=17)
            self.cell(711, 611, 174, 58, "闭环同测", None, "trace", BLUE, size=17)
            self.cell(
                905,
                611,
                180,
                58,
                role,
                None,
                "go/" + ("aux" if role == "辅 DSP" else "main"),
                BLUE,
                size=17,
            )
        else:
            self.txt(32, 546, "该电路的计算与引脚配置可用。当前整机模型没有记录波形。", 19, SUB, limit=720)
            self.cell(793, 516, 290, 65, "引脚分配", None, "pins", BLUE, size=18)
            if code in catalog.PATHS:
                self.cell(793, 595, 290, 65, "启用双 DSP", None, "enable", AMP, size=18)

    def page(self, page):
        if page in rt.BANKS:
            self.bank(page)
        elif page in rt.DRIVES:
            self.leg(page)
        elif page in ("aux", "main"):
            self.chip(page == "aux")
        elif page in ("driver", "pwm"):
            self.drivers(page == "pwm")
        elif page == "link":
            self.bus()
        elif page == "relay":
            self.relays()
        else:
            getattr(self, page)()


class DetailCanvas(CircuitCanvas):
    """Use the actual editable channel schematic in the same pane as the bench."""

    def __init__(self, master, bench):
        self.bench = bench
        self.mode = "sense"
        self.art = None
        super().__init__(master, width=500, height=260, bg=WHITE)
        self.probes = ProbeLayer(self)
        self.probes.setup(bench.pick, read=bench.read, available=set())
        self.bind("<Button-3>", self.popup)
        self.bind("<Double-Button-1>", self.double)
        self.bind("<space>", lambda _: bench.toggle())

    def _fit_bounds(self):
        return (0, -80, 1120, 686) if self.mode in rt.POINTS else (0, 0, 1120, 609)

    def _fit_view(self, w, h):
        x, y, r, b = self._fit_bounds()
        self._scale = max(0.13, min((w - 8) / (r - x), (h - 8) / (b - y), 2.8))
        self._offset_x = (w - (r - x) * self._scale) / 2
        self._offset_y = (h - (b - y) * self._scale) / 2 - y * self._scale

    def _legend(self):
        self.line(28, 487, 1092, 487, color=BORDER, width=1)

    def _signal_port(self, x, y, label, *, output=False):
        super()._signal_port(x, y, label, output=output)
        if self.mode not in catalog.PATHS:
            return
        path = catalog.PATHS[self.mode]
        if label == "V_ADC":
            self.art.pad(path[2], x, y)
        elif not output and label not in ("VREF", "PE", "AGND", "GND") and not self._has_input:
            self.art.pad(path[1], x, y, name=path[0] + " · 一次量")
            self._has_input = True

    def _scene(self):
        if self is not self.bench.circuit:
            return
        self.probes.reset()
        self.art = Drawing(self)
        if self.mode in rt.POINTS:
            self._has_input = False
            super()._scene()
            self.art.channel(self.mode)
        else:
            self.art.page(self.mode)
        self.probes.paint()
        self.sync()
        if hasattr(self.bench, "lab"):
            self.bench.lab.paint()

    def sync(self):
        if self.art:
            self.art.sync()
            if self.mode == "lcl" and self.bench.trial and "grid_a" in self.bench.trial.signals:
                closed = bool(self.bench.trial.signals["grid_relay"][2][self.bench.trial.tick])
                if self.art.cache.get("kgrid") != closed:
                    self.art.cache["kgrid"] = closed
                    for y in (255, 390):
                        self.coords(f"pole-{y}", *self._px((833, y, 892, y if closed else y - 20)))

    def _flow_at(self, x, y):
        s = self.probes.hit(x, y)
        if s:
            return "probe:" + s.key
        return super()._flow_at(x, y)

    def _mouse_hover(self, e):
        super()._mouse_hover(e)
        if self._pan is None:
            self.probes.hover(e.x, e.y)

    def _mouse_leave(self, e):
        self.probes.hide_tip()
        super()._mouse_leave(e)

    def _mouse_up(self, e):
        self.probes.modifiers = e.state
        super()._mouse_up(e)

    def _open_flow(self, key):
        if key.startswith("probe:"):
            self.probes.click(key[6:])
        elif key.startswith("lab:"):
            act = key[4:]
            if act.startswith("pick/"):
                self.probes.click(act[5:])
            else:
                self.bench.diagram.act(act)
        elif self.mode in rt.POINTS and key in self._values:
            self.select_component(key)
            self.bench.diagram.tune(self.mode, key)

    def double(self, e):
        self._press = self._press_point = None
        if self.mode == "lcl":
            self.bench.configure_item("lcl")
        elif self.mode in ("main", "aux", "control"):
            self.bench.diagram.act("studio")
        elif self.mode in rt.DRIVES or self.mode == "driver":
            self.bench.diagram.act("timing")
        elif self.mode in rt.POINTS:
            self.bench.diagram.tune(self.mode)
        return "break"

    def popup(self, e):
        hit = self._flow_at(e.x, e.y) or ""
        if hit.startswith(("probe:", "lab:pick/")):
            self.bench.point_menu(hit.split("/")[-1] if "/" in hit else hit[6:], e)
        else:
            self.bench.diagram.back()
        return "break"
