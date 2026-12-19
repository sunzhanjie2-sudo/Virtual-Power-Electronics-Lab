"""Device probes for the single-phase switched PCS experiment."""

from dataclasses import replace
from .signal_catalog import DRIVE_PINS

from .diagrams import ArchitectureCanvas
from . import circuit
from . import theme
from .loop_drawing import Drawing

GREEN = "#007965"
ORANGE = "#b95b09"


class BenchCanvas(ArchitectureCanvas):
    def __init__(self, parent, bench):
        self.bench = bench
        self.mode = None
        self.art = None
        self.last_contacts = None
        super().__init__(parent, topology="dc_single", flows=False, width=500, height=260)
        circuit.apply_canvas(self, circuit.from_project(bench.app.data))
        self.probes.setup(bench.pick, read=bench.read, available=set())
        self.bind("<Double-Button-1>", self.edit)
        self.bind("<Button-3>", self.popup)

    def _fit_bounds(self):
        if self.mode is None:
            return (-240, -44, 1860, 1340)
        return {
            "battery": (-250, -30, 650, 640),
            "grid": (510, 45, 1865, 668),
            "pv": (-10, 10, 505, 350),
        }.get(self.mode, (-240, -30, 1860, 665))

    def _fit_view(self, w, h):
        if self.mode is not None:
            return super()._fit_view(w, h)
        nav = self.bench.diagram
        # Fit both halves and use the available width on landscape displays.
        self._scale = max(0.10, min((w - 12) / 2100, (h - 8) / 1384, 2.4))
        half = min(1690, max(1030, (w - 18) / (2 * self._scale)))
        if nav.edges != (810 - half, 810 + half):
            nav.edges = 810 - half, 810 + half
            self._scene_dirty = True
        self._offset_x = w / 2 - 810 * self._scale
        self._offset_y = h / 2 - 648 * self._scale

    def region(self, name=None):
        self.bench.diagram.go(name or "home")

    def _scene(self):
        if self is not self.bench.circuit:
            return
        self.contacts = []
        self.labels = []
        self.label_values = {}
        self.last_contacts = None
        self.probes.reset()
        self._draw_architecture()
        self._device_probes()
        self.probes.add("leak_input", "RCD · 漏电流输入", 1214, 326, "A")
        self.probes.add("lcl_v", "LCL 中点对 INV_N · 含 Rd 压降", 1070, 272)
        self.probes.span("rd_v", "Rd 上端对 INV_N", 1070, 332, 1070, 379)
        self.probes.span("inv_out_v", "触点前 INV_L1 对 INV_N", 1240, 272, 1308, 272)
        self.probes.add("grid_w", "网端有功 · 周期平均", 1229, 167, "W")
        self.art = Drawing(self)
        if self.mode in (None, "power", "grid"):
            self.art.cell(934, 134, 228, 64, "LCL 测点", None, "go/lcl", GREEN, size=28)
        if self.mode is None:
            self.art.root()
        self.probes.paint()
        if hasattr(self.bench, "lab"):
            self.bench.lab.paint()
        self.sync()

    def _device_probes(self):
        """Translate shared drawing references into signals in this running DUT."""
        mapped = []
        for point in self.probes.sites:
            k = point.key
            if k.startswith("gate:") and k[5:] in DRIVE_PINS:
                ref = k[5:]
                point = replace(point, key=DRIVE_PINS[ref], name=f"{ref} · 驱动输出 0 / 1")
            elif k.endswith("_inductor_a") and k.startswith(("pv", "bdc")):
                point = replace(point, key=k.replace("_inductor_a", "_a"))
            elif k in ("pv1_a", "pv2_a") and point.name.startswith("DPV"):
                point = replace(point, key=k.replace("_a", "_diode_a"))
            elif k in ("dc_enabled", "ac_enabled") and "qh1_gate" in self.probes.available:
                # On the transistor itself hit the actual gate, not stage enable.
                continue
            elif k == "cap_a":
                point = replace(point, name="Cdc · 纹波电流，流入正端为正")
            mapped.append(point)
        self.probes.sites[:] = mapped
        for key, y, caption, unit, label in (
            ("bus_ripple_v", 417, "Cdc · 纹波电压，扣除一周均值", "V", "ΔV"),
            ("cap_rms", 484, "Cdc · 电流有效值，最近一个电网周期", "A", "Irms"),
        ):
            self.probes.add(key, caption, 548, y, unit)
            if key in self.probes.available and self._scale >= 0.45:
                self.text(562, y, label, anchor="w", color=GREEN, size=14, bold=True)

    def _label_pixels(self, size):
        base = super()._label_pixels(size)
        # Keep reference designators inside the available space at overview scale.
        extra = (self.bench.app.font_size - 12) // 2
        return base + min(extra, max(1, round(self._scale * 7)))

    def _playback_overview_labels(self):
        # Show values that correspond to this C run only. No ideal instantaneous PWM here.
        for x, y, key, caption in [
            (550 if self.mode == "battery" else 720, 22, "bus_v", "DC"),
            (1720, 200, "grid_rms", "Grid"),
            (1373, 167, "grid_w", "P"),
            (-88, 234, "ibat_total", "IBAT"),
        ]:
            if self._scale < 0.35 and key in ("ibat_total", "grid_rms"):
                continue
            label = self.create_text(
                *self._px((x, y)),
                font=theme.font(min(23, max(10, self._label_pixels(18)) + 1), True),
                anchor="center",
                fill=theme.BLUE,
            )
            self.labels.append((label, key, caption))

    def text(self, x, y, value, **kw):
        if self._phase_count >= 3 and str(value) in ("Q1","Q2","Q3","Q4","Q5","Q6","Q7","Q8"):
            # Keep the reference away from the next leg's gate and CH badge.
            if self._scale < .53:
                return None
            y += 20
            x -= 4
        if self.mode is None and str(value).startswith(
            ("PV1+", "PV2+", "PV1−", "PV2−", "BAT+", "BAT−")
        ):
            return None
        if (
            self.mode is None
            and self._scale < 0.30
            and kw.get("size", 14) < 17
            and not str(value).startswith(("Grid", "EPS"))
        ):
            return None
        if self._scale < 0.6 and str(value).startswith(("FPV", "RPV", "RBAT", "RSH", "PV1+", "PV2+")):
            return None
        if self._scale < 0.46 and str(value).startswith(
            ("BAT+", "BAT−", "BAT-", "Ldc", "LPV", "QPV", "DPV")
        ):
            return None
        if self._scale < 0.34 and y < 61 and value in ("Kpre", "Rpre", "Dpre"):
            return None
        if self._scale < 0.34 and value == "Kbat":
            return None
        return super().text(x, y, value, **kw)

    def source(self, x, y0, y1, label, **kw):
        if label != "BAT":
            return super().source(x, y0, y1, label, **kw)
        # Kpre feeds DC+ via an independent one-way resistor branch. Kbat feeds BDC.
        bx = -183
        super().source(bx, y0, y1, "BAT")
        self.line(bx, y0, bx, 16, -147, 16)
        self._contact(-147, -43, 16, 1)
        self.text(-95, -12, "Kpre", size=17, bold=True)
        self.resistor_h(-43, 119, 16, "Rpre", body=63)
        self.diode(119, 257, 16, "Dpre")
        self.line(257, 16, 454, 16, 454, 145)
        self.dot(454, 145)
        self.line(bx, y0, -123, y0)
        self._contact(-123, -15, y0, 2)
        self.text(-69, y0 - 35, "Kbat", size=17, bold=True)
        self.bridge_jump_h(-15, 45, x, y0)
        self.line(bx, y1, 45, y1)
        self.dot(bx, y0)
        self.dot(45, y1)
        self.probes.span("kpre", "Kpre · 命令与触点", -147, 16, -43, 16, "状态", at=(-141, 16))
        self.probes.span("pre_a", "预充电流 · 流入 DC+", -43, 16, 119, 16, "A")
        self.probes.span("bus_v", "全母线 DC+ 对 DC−", 261, 16, 454, 16, marker=False)
        self.probes.span("bat_relay", "Kbat · 命令与触点", -123, y0, -15, y0, "状态", at=(-118, y0))
        self.probes.add("battery_input", "电池接入", bx, y0, "状态")
        self.probes.span(
            "ibat_total", "电池总电流 · 包含预充", bx, y0 + 22, bx, y1 - 22, "A", at=(bx, y0 + 38)
        )

    def _battery_probes(self, x, y, shunt):
        # The shunt is downstream of the separate precharge path.
        self.probes.span(
            "branch_a", "电池桥支路电流 · 电池总电流减预充", shunt - 34, y, shunt + 34, y, "A"
        )

    def _pv_boost_branches(self, top, bottom, anchors):
        # Both boost diodes join DC+ to the left of every BDC leg.
        # Even the four-phase layout must not draw Q1 through the PV2 diode.
        self.line(288, top, 392, top)
        self.line(288, top, 288, 248)
        self.line(45, top + 66, 45, bottom)
        for i, rail in enumerate((top, 248), 1):
            ret = rail + 66
            self.source(86, rail, ret, "", photovoltaic=True)
            self.probes.add(f"pv{i}_input_v", f"PV{i} 端电压", 86, rail)
            self.probes.span(
                f"pv{i}_a", f"RPV{i} · 同 LPV{i} 电流", 132, rail, 178, rail, "A", marker=False
            )
            self.fuse(86, 132, rail, f"FPV{i}")
            self.resistor_h(132, 178, rail, f"RPV{i}", body=21)
            self.inductor(178, 231, rail, f"LPV{i}")
            self.switch(231, rail, ret, f"QPV{i}", gate_left=False)
            self.diode(231, 288, rail, f"DPV{i}")
            self.line(231, ret, 45, ret)
            for x, y in ((86, ret), (231, rail), (45, ret)):
                self.dot(x, y)
        self.dot(288, top)

    def _section_box(self, x0, y0, x1, y1, title):
        if y0 > 300 or self._scale < 0.24:
            return
        if self._scale < 0.38:
            title = title.split(" / ")[0]
        super()._section_box(x0, y0, x1, y1, title)

    def _relay_contact(self, x0, x1, y):
        if y in (272, 391):
            self._contact(x0, x1, y, 4)
            # Two drawn poles and series contacts share one equivalent feedback in the plant.
            self.probes.span(
                "grid_relay", "并网继电器组 · 共用反馈", x0, y, x1, y, "状态", marker=False
            )
        else:
            super()._relay_contact(x0, x1, y)

    def _contact(self, x0, x1, y, bit):
        mid = (x0 + x1) / 2
        self.line(x0, y, mid - 26, y)
        self.line(mid + 24, y, x1, y)
        arm = self.line(mid - 25, y, mid + 16, y - 13, width=2)
        self.terminal(mid - 26, y)
        self.terminal(mid + 24, y)
        self.contacts.append((arm, mid, y, bit))

    def sync(self):
        trial = self.bench.trial
        if trial is None or not hasattr(self, "labels"):
            return
        if self.art:
            self.art.sync()
        row = trial.a[trial.tick]
        state = int(row[12]), int(row[13])
        if self.last_contacts != state:
            self.last_contacts = state
            for item, mid, y, bit in self.contacts:
                closed = bool(state[1] & bit)
                pending = bool((state[0] ^ state[1]) & bit)
                self.coords(
                    item,
                    *self._px((mid - 25, y, mid + (24 if closed else 16), y if closed else y - 16)),
                )
                self.itemconfigure(
                    item, fill=ORANGE if pending else GREEN if closed else "#384e65", width=2
                )
        for item, key, name in self.labels:
            text = name + "  " + self.bench.read(key)
            if self.label_values.get(item) != text:
                self.label_values[item] = text
                self.itemconfigure(item, text=text)

    def target(self, event):
        hit = self.probes.hit(event.x, event.y)
        if hit:
            return hit.key
        x = (event.x - self._offset_x) / self._scale
        y = (event.y - self._offset_y) / self._scale
        if -148 < x < 130 and -39 < y < 51:
            return "kpre" if x < -40 else "pre_a"
        if -154 < x < 5 and 300 < y < 423:
            return "bat_relay"
        if x < 0:
            return "battery_input"
        if x < 460:
            return "pv_w" if y < 326 else "ibat_total"
        if x < 615:
            return "bus_v"
        if x < 1280:
            return "ac_enabled"
        if x < 1542:
            return "grid_relay"
        return "grid_rms"

    def popup(self, event):
        if (
            not self.mode
            and (event.y - self._offset_y) / self._scale > 645
            and not self.probes.hit(event.x, event.y)
        ):
            self.bench.diagram.nav.tk_popup(event.x_root, event.y_root)
            return "break"
        self.bench.point_menu(self.target(event), event)

    def edit(self, event):
        self._press = None
        self._press_point = None
        target = self._flow_at(event.x, event.y) or ""
        if target.startswith("lab:") or (
            self.mode is None and (event.y - self._offset_y) / self._scale > 645
        ):
            return "break"
        key = self.target(event)
        self.after_idle(lambda: self.bench.configure_item(key))
        return "break"

    def _open_flow(self, kind):
        if kind.startswith("lab:"):
            self.bench.diagram.act(kind[4:])
        else:
            super()._open_flow(kind)

    def _mouse_up(self, event):
        # Do not silently convert a device without an averaged trace to another quantity.
        pressed = self._press_point
        super()._mouse_up(event)
        if (
            pressed
            and not self._flow_hover
            and self.find_overlapping(event.x - 2, event.y - 2, event.x + 2, event.y + 2)
        ):
            self.bench.app.status.set(
                "当前工况没有此处的独立记录。双 DSP 工况可点紫色门极、绿色电流或蓝色电压测点。"
            )
