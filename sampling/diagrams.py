"""Native canvases for the power topology and the electrical sampling circuits."""

import math
import tkinter as tk

from .topology_playback import TopologyPlayback
from .probes import ProbeLayer


BOARD = "#f9fbfe"
PAPER = "#ffffff"
GRID = "#dce5ef"
INK = "#102238"
WIRE = "#29445f"
MUTED = "#526987"
BLUE = "#1469d8"
FLOW = {
    "voltage": ("V", "电压采样", BLUE, "#eaf2fd"),
    "current": ("I", "电流采样", "#167765", "#eaf6f0"),
    "temperature": ("T", "温度采样", "#a4502a", "#fbf0e8"),
}
GUIDE_COLORS = {"voltage": "#c0d6ef", "current": "#b9d8d2", "temperature": "#e3c8b5"}
BOOST_STATES = {1: "储能", -1: "送能", 0: "零电流"}
HERIC_STATES = {1: "正电平有源", -1: "负电平有源", 0: "旁路续流", 2: "待机"}
H4_STATES = {1: "正电平", -1: "负电平", 0: "零电平", 2: "待机"}
T_TYPE_STATES = {1: "P", -1: "N", 0: "O", 2: "待机"}


class _ElectricalCanvas(tk.Canvas):
    """Draw fixed logical coordinates, retaining crisp text and line widths on zoom."""

    world_size = (1120, 560)
    _paper = False

    def __init__(self, parent, **kwargs):
        kwargs.setdefault("background", BOARD)
        kwargs.setdefault("highlightthickness", 0)
        super().__init__(parent, **kwargs)
        self._scale = 1.0
        self._offset_x = self._offset_y = 0.0
        self._fit_mode = True
        self._draw_job = None
        self._frame_delayed = False
        self._scene_dirty = True
        self._painted = None
        self._grid_image = self._grid_item = self._grid_key = None
        self._pan = None
        self._press = None
        self._press_point = None
        self._flow_hover = None
        self._cursor = self.cget("cursor")
        self.bind("<Configure>", self._viewport_changed)
        self.bind("<MouseWheel>", self._mouse_wheel)
        self.bind("<Button-4>", lambda event: self._wheel_linux(event, 1.12))
        self.bind("<Button-5>", lambda event: self._wheel_linux(event, 1 / 1.12))
        self.bind("<ButtonPress-1>", self._mouse_down)
        self.bind("<B1-Motion>", self._mouse_drag)
        self.bind("<ButtonRelease-1>", self._mouse_up)
        self.bind("<Motion>", self._mouse_hover)
        self.bind("<Leave>", self._mouse_leave)
        self.bind("<Destroy>", self._stop_timer, add="+")

    def _stop_timer(self, event):
        if event.widget is not self:
            return
        # Release the Tcl image on the Tk thread. A closed canvas may be retained by a
        # cycle until a background simulation triggers Python's next collection.
        self._grid_image = self._grid_key = self._grid_item = None
        if self._draw_job is not None:
            self.after_cancel(self._draw_job)
            self._draw_job = None

    def _viewport_changed(self, _event):
        self._schedule_draw(interactive=self._painted is not None)

    def _redraw_later(self, _event=None):
        self._scene_dirty = True
        self._schedule_draw()

    def _schedule_draw(self, *, interactive=False):
        if self._draw_job is not None:
            if interactive or not self._frame_delayed:
                return
            self.after_cancel(self._draw_job)
        self._frame_delayed = interactive
        self._draw_job = self.after(16, self._redraw) if interactive else self.after_idle(self._redraw)

    def _finish_frame(self):
        if self._draw_job is not None:
            self.after_cancel(self._draw_job)
            self._redraw()

    def _fit_view(self, width, height):
        x0, y0, x1, y1 = self._fit_bounds()
        w, h = x1 - x0, y1 - y0
        self._scale = max(0.15, min((width - 32) / w, (height - 24) / h, 1.55))
        self._offset_x = (width - w * self._scale) / 2 - x0 * self._scale
        self._offset_y = (height - h * self._scale) / 2 - y0 * self._scale

    def _redraw(self):
        self._draw_job = None
        width, height = self.winfo_width(), self.winfo_height()
        if width < 5 or height < 5:
            return
        if self._fit_mode:
            self._fit_view(width, height)
        rebuild = self._scene_dirty or self._painted is None or self._painted[0] != self._scale
        if rebuild:
            self.delete("all")
            self._grid_item = None
        else:
            self._move_scene()
        self._sync_grid(width, height)
        if rebuild:
            self._scene()
            self._scene_dirty = False
        self._painted = self._scale, self._offset_x, self._offset_y

    def _sync_grid(self, width, height):
        if self._paper:
            self._grid_image = self._grid_key = None
            return
        step = max(13, round(self._scale * 24))
        background = self.cget("background")
        if self._grid_key is not None:
            old_step, old_bg, cached_w, cached_h = self._grid_key
        else:
            old_step, old_bg, cached_w, cached_h = (None, None, 0, 0)
        if step != old_step or background != old_bg or cached_w < width + step or cached_h < height + step:
            columns, rows = (width + step - 1) // step + 1, (height + step - 1) // step + 1
            bitmap_w, bitmap_h = columns * step, rows * step
            dot = bytes.fromhex(GRID[1:])
            blank = bytes(value // 257 for value in self.winfo_rgb(background))
            dotted_row = (dot + blank * (step - 1)) * columns
            tile_rows = dotted_row + blank * (bitmap_w * (step - 1))
            bitmap = f"P6\n{bitmap_w} {bitmap_h}\n255\n".encode("ascii") + tile_rows * rows
            self._grid_image = tk.PhotoImage(master=self, data=bitmap, format="PPM")
            self._grid_key = (step, background, bitmap_w, bitmap_h)
            if self._grid_item is not None:
                self.itemconfigure(self._grid_item, image=self._grid_image)
        if self._grid_item is None:
            self._grid_item = self.create_image(0, 0, image=self._grid_image, anchor="nw")
            self.tag_lower(self._grid_item)
        self._position_grid()

    def _position_grid(self):
        if self._grid_item is not None:
            step = self._grid_key[0]
            self.coords(self._grid_item, round(self._offset_x) % step - step, round(self._offset_y) % step - step)

    def _move_scene(self):
        _, last_x, last_y = self._painted
        dx, dy = self._offset_x - last_x, self._offset_y - last_y
        if dx or dy:
            self.move("all", dx, dy)
            self._position_grid()
            self._painted = self._scale, self._offset_x, self._offset_y

    def _fit_bounds(self):
        return (0, 0, *self.world_size)

    def _drawing_color(self, color):
        if not self._paper:
            return color
        if color == BOARD:
            return PAPER
        if color in (INK, WIRE, MUTED):
            return "#20252b"
        return color

    def fit(self):
        """Center the complete diagram and fit the current viewport."""
        self._fit_mode = True
        self._schedule_draw()

    def zoom_in(self):
        self.zoom_by(1.16)

    def zoom_out(self):
        self.zoom_by(1 / 1.16)

    def zoom_by(self, factor, x=None, y=None):
        width, height = self.winfo_width(), self.winfo_height()
        x = width / 2 if x is None else x
        y = height / 2 if y is None else y
        if self._fit_mode and min(width, height) >= 5:
            self._fit_view(width, height)
        new_scale = max(0.25, min(self._scale * factor, 3.25))
        ratio = new_scale / self._scale
        self._offset_x = x - (x - self._offset_x) * ratio
        self._offset_y = y - (y - self._offset_y) * ratio
        self._scale = new_scale
        self._fit_mode = False
        self._schedule_draw(interactive=True)

    def _mouse_wheel(self, event):
        if event.state & 4 and event.delta:
            self.zoom_by(1.12 if event.delta > 0 else 1 / 1.12, event.x, event.y)
            return "break"
        return None

    def _wheel_linux(self, event, factor):
        if event.state & 4:
            self.zoom_by(factor, event.x, event.y)
            return "break"
        return None

    def _flow_at(self, x, y):
        for item in reversed(self.find_overlapping(x - 4, y - 4, x + 4, y + 4)):
            for tag in self.gettags(item):
                if tag.startswith("flow:"):
                    return tag[5:]
        return None

    def _mouse_down(self, event):
        self._finish_frame()
        self._press_point = event.x, event.y
        self._press = self._flow_at(event.x, event.y)

    def _mouse_drag(self, event):
        if self._press_point is None:
            return
        if self._pan is None:
            x, y = self._press_point
            if (event.x - x) ** 2 + (event.y - y) ** 2 < 16:
                return
            self._press = None
            self._pan = self._press_point
        x, y = self._pan
        self._offset_x += event.x - x
        self._offset_y += event.y - y
        self._pan = event.x, event.y
        self._fit_mode = False
        self._set_cursor("fleur")
        if not self._scene_dirty and self._painted is not None and self._painted[0] == self._scale:
            self._move_scene()
        else:
            self._schedule_draw(interactive=True)

    def _mouse_up(self, event):
        pressed, self._press = self._press, None
        self._pan = self._press_point = None
        self._finish_frame()
        self._mouse_hover(event)
        if pressed and self._flow_hover == pressed:
            self._open_flow(pressed)

    def _mouse_hover(self, event):
        if self._pan is None:
            self._flow_hover = self._flow_at(event.x, event.y)
            self._set_cursor("hand2" if self._flow_hover else "")

    def _mouse_leave(self, _event):
        if self._pan is None:
            self._flow_hover = None
            self._set_cursor("")

    def _set_cursor(self, cursor):
        if cursor != self._cursor:
            self.configure(cursor=cursor)
            self._cursor = cursor

    def _open_flow(self, _kind):
        pass

    def _scene(self):
        pass

    def _px(self, coords):
        return [value * self._scale + (self._offset_x if i % 2 == 0 else self._offset_y)
                for i, value in enumerate(coords)]

    def line(self, *coords, color=WIRE, width=1.65, dash=(), tags=(), arrow=None):
        opts = dict(fill=self._drawing_color(color), width=max(1, width * self._scale),
                    capstyle=tk.ROUND, joinstyle=tk.ROUND, tags=tags)
        if dash:
            opts["dash"] = tuple(max(2, round(value * self._scale)) for value in dash)
        if arrow:
            opts["arrow"] = arrow
        return self.create_line(*self._px(coords), **opts)

    def text(self, x, y, value, *, size=14, bold=False, color=INK, anchor="center", tags=()):
        math_label = self._paper and value and value[0].isascii() and all(ord(c) < 128 or c in "−σ+/·" for c in value)
        family = "Cambria" if math_label else "Microsoft YaHei UI"
        size_px = self._label_pixels(size)
        return self.create_text(*self._px((x, y)), text=value, anchor=anchor,
                                fill=self._drawing_color(color), tags=tags,
                                font=(family, -size_px, "bold" if bold else "normal"))

    def _label_pixels(self, size):
        return max(9 if self._paper else 8, round(size * self._scale))

    def rect(self, x0, y0, x1, y1, *, fill=BOARD, outline=WIRE, width=1.5, tags=()):
        return self.create_rectangle(*self._px((x0, y0, x1, y1)),
                                     fill=self._drawing_color(fill), outline=self._drawing_color(outline),
                                     width=max(1, width * self._scale), tags=tags)

    def circle(self, x, y, radius, *, fill=BOARD, outline=WIRE, width=1.5, tags=()):
        return self.create_oval(*self._px((x - radius, y - radius, x + radius, y + radius)),
                                fill=self._drawing_color(fill), outline=self._drawing_color(outline),
                                width=max(1, width * self._scale),
                                tags=tags)

    def arc(self, box, start, extent, *, color=WIRE, width=1.55, tags=()):
        return self.create_arc(*self._px(box), start=start, extent=extent, style=tk.ARC,
                               outline=self._drawing_color(color), width=max(1, width * self._scale), tags=tags)

    def dot(self, x, y, color=WIRE):
        self.circle(x, y, 3.3, fill=color, outline=color)

    def terminal(self, x, y, color=WIRE):
        return self.circle(x, y, 4.1, outline=color)

    def ground(self, x, y, label=None):
        self.line(x, y, x, y + 14)
        for dx, dy in ((11, 14), (7, 19), (3, 24)):
            self.line(x - dx, y + dy, x + dx, y + dy)
        if label:
            self.text(x, y + 38, label, size=12, color=MUTED)

    def resistor_h(self, x0, x1, y, label, *, sub="", sub_size=12, body=43, temp=False):
        center = (x0 + x1) / 2
        half = min(body / 2, (x1 - x0) * .37)
        self.line(x0, y, center - half, y)
        self.rect(center - half, y - 8, center + half, y + 8)
        self.line(center + half, y, x1, y)
        self.text(center, y - 24, label, size=13, bold=True)
        if sub:
            self.text(center, y + 25, sub, size=sub_size, color=MUTED)
        if temp:
            self.line(center - 15, y + 14, center + 10, y - 12, center + 17, y - 12)

    def resistor_v(self, x, y0, y1, label, *, sub="", side="right", temp=False):
        center = (y0 + y1) / 2
        half = min(22, (y1 - y0) * .31)
        self.line(x, y0, x, center - half)
        self.rect(x - 8, center - half, x + 8, center + half)
        self.line(x, center + half, x, y1)
        direction = 1 if side == "right" else -1
        anchor = "w" if side == "right" else "e"
        self.text(x + direction * 20, center - 8, label, anchor=anchor, size=13, bold=True)
        if sub:
            self.text(x + direction * 20, center + 11, sub, anchor=anchor, size=12, color=MUTED)
        if temp:
            self.line(x - 14, center + 14, x + 13, center - 13, x + 13, center - 21)

    def capacitor(self, x, y0, y1, label, *, sub="", side="right"):
        y = (y0 + y1) / 2
        self.line(x, y0, x, y - 5)
        self.line(x - 14, y - 5, x + 14, y - 5, width=2)
        self.line(x - 14, y + 5, x + 14, y + 5, width=2)
        self.line(x, y + 5, x, y1)
        direction = 1 if side == "right" else -1
        anchor = "w" if side == "right" else "e"
        self.text(x + direction * 23, y - 7, label, size=13, anchor=anchor, bold=True)
        if sub:
            self.text(x + direction * 23, y + 13, sub, size=12, color=MUTED, anchor=anchor)

    def fuse(self, x0, x1, y, label):
        x = (x0 + x1) / 2
        self.line(x0, y, x1, y)
        self.rect(x - 18, y - 7, x + 18, y + 7, fill="")
        self.text(x, y - 21, label, size=12, color=MUTED)

    def inductor(self, x0, x1, y, label, *, label_x=None, label_y=None):
        count = 4
        diameter = min(18, (x1 - x0) / count)
        center = (x0 + x1) / 2
        left = center - count * diameter / 2
        self.line(x0, y, left, y)
        for i in range(count):
            start = left + i * diameter
            self.arc((start, y - diameter / 2, start + diameter, y + diameter / 2), 0, 180)
        self.line(left + diameter * count, y, x1, y)
        self.text(center if label_x is None else label_x, y - 24 if label_y is None else label_y,
                  label, size=12, color=MUTED)

    def _horizontal_capacitor(self, x0, x1, y, label):
        middle = (x0 + x1) / 2
        self.line(x0, y, middle - 5, y)
        self.line(middle - 5, y - 12, middle - 5, y + 12, width=2)
        self.line(middle + 5, y - 12, middle + 5, y + 12, width=2)
        self.line(middle + 5, y, x1, y)
        self.text(middle, y - 24, label, size=12, color=MUTED)

    def switch(self, x, y0, y1, label, *, gate_left=True, symbol_y=None, label_y=None, freewheel=False):
        """Controlled switch symbol with separate gate and two power terminals."""
        y = (y0 + y1) / 2 if symbol_y is None else symbol_y
        side = -1 if gate_left else 1
        igbt = getattr(self, "_switch_device", "mosfet") == "igbt"
        body = []
        if igbt:
            body.append(self.line(x, y0, x, y - 15, x + side * 5, y - 7))
            body.append(self.line(x + side * 5, y - 11, x + side * 5, y + 11, width=2))
            body.append(self.line(x + side * 5, y + 6, x, y + 15, arrow=tk.LAST))
            body.append(self.line(x, y + 15, x, y1))
            gate_offset = 12
        else:
            body.append(self.line(x, y0, x, y - 12))
            for lo, hi in ((-12, -5), (-3, 3), (5, 12)):
                body.append(self.line(x, y + lo, x, y + hi, width=2))
            body.append(self.line(x, y + 12, x, y1))
            gate_offset = 7
        self.line(x + side * gate_offset, y - 10, x + side * gate_offset, y + 10)
        self.line(x + side * gate_offset, y, x + side * 20, y)
        self.terminal(x + side * 23, y)
        label_offset = 12
        if freewheel and igbt:
            self.body_diode_v(x, x - side * 17, y - 16, y + 16, toward_top=True)
            label_offset = 25
        self.text(x - side * label_offset, y if label_y is None else label_y, label, size=13,
                  color=MUTED, anchor="w" if gate_left else "e")
        return body

    def diode(self, x0, x1, y, label):
        x = (x0 + x1) / 2
        body = (
            self.line(x0, y, x - 13, y),
            self.create_polygon(*self._px((x - 13, y - 11, x - 13, y + 11, x + 6, y)),
                                fill=self._drawing_color(BOARD), outline=self._drawing_color(WIRE),
                                width=max(1, 1.6 * self._scale)),
            self.line(x + 7, y - 12, x + 7, y + 12, width=1.8),
            self.line(x + 7, y, x1, y),
        )
        self.text(x, y - 25, label, size=12, color=MUTED)
        return body

    def body_diode_v(self, switch_x, diode_x, y0, y1, *, toward_top):
        y = (y0 + y1) / 2
        direction = -1 if toward_top else 1
        base, tip, cathode = y - 6 * direction, y + 5 * direction, y + 6 * direction
        self.line(switch_x, y0, diode_x, y0, diode_x, min(base, cathode), width=1.2)
        self.create_polygon(*self._px((diode_x - 5, base, diode_x + 5, base, diode_x, tip)),
                            fill=self._drawing_color(BOARD), outline=self._drawing_color(WIRE),
                            width=max(1, 1.15 * self._scale))
        self.line(diode_x - 6, cathode, diode_x + 6, cathode, width=1.15)
        self.line(diode_x, max(base, cathode), diode_x, y1, switch_x, y1, width=1.2)

    def source(self, x, y0, y1, label, *, alternating=False, photovoltaic=False,
               current=False):
        y = (y0 + y1) / 2
        if alternating or photovoltaic or current:
            self.line(x, y0, x, y - 21)
            self.circle(x, y, 21)
            self.line(x, y + 21, x, y1)
            if alternating:
                coords = [coord for i in range(25)
                          for coord in (x - 13 + 26 * i / 24, y - 6 * math.sin(i * math.tau / 24))]
                self.line(*coords, width=1.5)
            elif current:
                self.line(x, y + 10, x, y - 10, width=1.9, arrow=tk.LAST)
            else:
                self.text(x, y, "PV", size=11, bold=True)
                self.line(x - 29, y - 29, x - 17, y - 17, width=1.1, arrow=tk.LAST)
                self.line(x - 21, y - 34, x - 9, y - 22, width=1.1, arrow=tk.LAST)
        else:
            self.line(x, y0, x, y - 15)
            for half, level in ((16, -15), (8, -7), (16, 6), (8, 14)):
                self.line(x - half, y + level, x + half, y + level, width=1.85)
            self.line(x, y + 14, x, y1)
        self.text(x + 32, y + (39 if photovoltaic else 1), label, size=13, color=MUTED, anchor="w")

    def bridge_jump_h(self, x0, x_cross, x1, y, radius=8):
        self.line(x0, y, x_cross - radius, y)
        # A thin white clearance gives the jumper priority at the crossing.
        box = (x_cross - radius, y - radius, x_cross + radius, y + radius)
        self.arc(box, 0, 180, color=BOARD, width=5)
        self.arc(box, 0, 180)
        self.line(x_cross + radius, y, x1, y)

    def crossing_v(self, x, y0, y_cross, y1, *, color, tags):
        radius = 8
        self.line(x, y0, x, y_cross - radius, color=color, width=2.05, dash=(7, 5), tags=tags)
        box = (x - radius, y_cross - radius, x + radius, y_cross + radius)
        self.arc(box, -90, 180, color=BOARD, width=5, tags=tags)
        self.arc(box, -90, 180, color=color, width=2.05, tags=tags)
        self.line(x, y_cross + radius, x, y1, color=color, width=2.05, dash=(7, 5), tags=tags,
                  arrow=tk.LAST)


class ArchitectureCanvas(_ElectricalCanvas):
    """Connected power schematic and its navigable sampling overlay."""

    COUPLED = ("dc_single", "dc_three", "ac_single", "ac_three")
    TOPOLOGIES = ("pcs", "pv", "battery", "single", "heric", *COUPLED)
    BATTERY_NAMES = {"buck_boost": "双向 Buck/Boost", "dab": "双有源桥 DAB", "cllc": "谐振式 CLLC"}
    INTERLEAVING_NAMES = {"uniform": "均匀交错", "synchronous": "同相", "custom": "自定义相移"}

    def __init__(self, parent, on_open=None, topology="pcs", *, on_power=None, on_stage=None,
                 on_mcu=None, on_inspect=None, flows=True, **kwargs):
        self._on_open = on_open
        self._on_power = on_power
        self._on_stage = on_stage
        self._on_mcu = on_mcu
        self._on_inspect = on_inspect
        self._selected_route = None
        self._mcu_layout = ()
        self.flows = bool(flows)
        self._paper = not self.flows
        self._paper_stage = None
        self._region = None
        self._balance_bridge = False
        self._battery_topology = "buck_boost"
        self._switch_device = "mosfet"
        self._interleaving = "uniform"
        self._guides_visible = False
        self._phase_count = 2
        if self._paper:
            kwargs.setdefault("background", PAPER)
        super().__init__(parent, **kwargs)
        self._playback = TopologyPlayback(self)
        self.probes = ProbeLayer(self)
        self.select_topology(topology if topology in self.TOPOLOGIES else "pcs")

    def select_topology(self, key):
        if key not in self.TOPOLOGIES:
            raise ValueError(f"未知拓扑 {key!r}")
        if getattr(self, "topology", None) == key:
            return
        self.topology = key
        self._selected_route = None
        self._update_world_size()
        self.fit()
        self._redraw_later()

    def text(self, x, y, value, *, size=14, bold=False, color=INK, anchor="center", tags=()):
        # Below one third scale, reference designators overlap the switches.
        # Keep section names and port labels. Zooming restores all designators.
        if self.topology in self.COUPLED and self._scale < .37:
            if 62 < y < 663 and size < 16 and not str(value).startswith(("Grid", "EPS", "DC+", "DC−")):
                return None
        return super().text(x, y, value, size=size, bold=bold, color=color, anchor=anchor, tags=tags)

    @property
    def _balance_width(self):
        return 168 if self._balance_bridge and self.topology.endswith("_three") else 0

    def _update_world_size(self):
        width, height = ((1910 + self._balance_width, 1035 if self.flows else 690)
                         if self.topology in self.COUPLED else (1120, 560))
        self._mcu_y = height - 48 if self.topology in self.COUPLED else height + 8
        if self.flows and self._mcu_layout:
            height = self._mcu_y + self._mcu_height() + 58
        self.world_size = width, height

    def set_mcu_layout(self, controllers):
        if controllers != self._mcu_layout:
            self._mcu_layout = controllers
            self._update_world_size()
            self._redraw_later()

    def _mcu_height(self):
        rows = max((len(device["rows"]) + 1) // 2 for device in self._mcu_layout)
        return 113 + 27 * max(2, rows)

    def set_balance_bridge(self, enabled):
        enabled = bool(enabled)
        if enabled != self._balance_bridge:
            self._balance_bridge = enabled
            self._update_world_size()
            self._redraw_later()

    def set_flows_visible(self, enabled):
        enabled = bool(enabled)
        if enabled == self.flows:
            return
        self.flows = enabled
        self._paper = not self.flows
        self.configure(background=PAPER if self._paper else BOARD)
        self._update_world_size()
        self.fit()
        self._redraw_later()

    def set_battery_topology(self, topology):
        if topology not in self.BATTERY_NAMES:
            raise ValueError(f"未知电池拓扑 {topology!r}")
        if topology != self._battery_topology:
            self._battery_topology = topology
            self._redraw_later()

    def set_switch_device(self, device):
        if device not in ("mosfet", "igbt"):
            raise ValueError(f"未知功率器件 {device!r}")
        if device != self._switch_device:
            self._switch_device = device
            self._redraw_later()

    def set_interleaving(self, mode):
        if mode not in self.INTERLEAVING_NAMES:
            raise ValueError(f"未知交错方式 {mode!r}")
        if mode != self._interleaving:
            self._interleaving = mode
            self._redraw_later()

    def fit(self):
        if self._paper_stage is not None:
            self._redraw_later()
        self._paper_stage = None
        self._region = None
        super().fit()

    def focus_region(self, name):
        """Keep the live circuit and every click target when centering one area."""
        self._region = name
        super().fit()

    def focus_power_stage(self, stage):
        """Enlarge a subcircuit while preserving shared rails and device identities."""
        if not self._paper:
            return
        if stage not in (None, "pv", "battery", "grid", "balance"):
            raise ValueError(f"未知功率级 {stage!r}")
        if self._paper_stage != stage:
            self._paper_stage = stage
            self._redraw_later()
        super().fit()

    def _fit_bounds(self):
        if not self._paper:
            if self._region and self.topology in self.COUPLED:
                width, height = self.world_size
                edge = width - 40
                return {"input": (32, 42, 695 + self._balance_width, 662),
                        "output": (490 + self._balance_width, 52, edge, 680),
                        "ports": (36, 668, edge, self._mcu_y + 30),
                        "main": (35, self._mcu_y, width / 2, height - 45),
                        "aux": (width / 2, self._mcu_y, edge, height - 45)}[self._region]
            return super()._fit_bounds()
        if self.topology not in self.COUPLED:
            return (40, 75, 1080, 500)
        if self._paper_stage == "battery":
            return (49, 287, 681, 622)
        if self._paper_stage == "balance" and self._balance_width:
            return (46, 66, 627, 535)
        offset = self._balance_width
        if self._paper_stage == "grid":
            return (507, 74, 1860 + offset, 666)
        if self._paper_stage == "pv":
            if self.topology.startswith("dc"):
                return (45, 44, 420, 326)
            return (1536 + offset, 247, 1850 + offset, 598)
        return (36, 44 if self.topology.startswith("dc_") else 67, 1860 + offset, 673)

    def set_phase_count(self, number):
        if number not in (1, 2, 3, 4):
            raise ValueError("双向 DC/DC 相数应为 1–4 的整数")
        count = int(number)
        if count != self._phase_count:
            self._phase_count = count
            self._redraw_later()

    def _open_flow(self, kind):
        if kind.startswith("probe:"):
            self.probes.click(kind[6:])
            return
        if kind.startswith("mcu-") and self._on_mcu is not None:
            self._on_mcu(kind[4:])
        elif kind.startswith("power"):
            if kind.startswith("power-") and self._on_stage is not None:
                self._on_stage(kind.removeprefix("power-"))
            elif self._on_power is not None:
                self._on_power()
        elif self._on_open is not None:
            self._on_open(kind)

    def _scene(self):
        self.probes.reset()
        self._draw_architecture()
        self.probes.paint()

    def _draw_architecture(self):
        self._playback.reset_items()
        grid_count = len(self.find_all())
        if self._paper and self._paper_stage == "battery" and self.topology in self.COUPLED:
            self._battery_detail()
            self._playback.paint()
            return
        if self._paper and self._paper_stage == "balance" and self._balance_width:
            self._balance_detail()
            self._playback.paint()
            return
        if self.topology in ("single", "heric"):
            self._grid_bridge(heric=self.topology == "heric")
        elif self.topology == "pv":
            self._pv()
        elif self.topology == "battery":
            self._battery()
        elif self.topology in self.COUPLED:
            self._coupled()
        else:
            self._pcs()

        if self._on_power is not None:
            for item in self.find_all()[grid_count:]:
                if not any(tag.startswith(("flow:", "guide:")) for tag in self.gettags(item)):
                    self.addtag_withtag("flow:power", item)
            tag = ("flow:power",)
            button_right = 238 if self.topology in self.COUPLED else 206
            self.rect(68, 27, button_right, 60, fill="white", outline="#b6cee8", width=1, tags=tag)
            self.text(82, 43, "主功率计算", size=14, bold=True, color=BLUE, anchor="w", tags=tag)
            self.text(button_right - 20, 42, "›", size=21, color=BLUE, tags=tag)

        if self.flows and self._mcu_layout:
            self._draw_mcu_devices()
        if self.flows:
            self._highlight_guide(self._active_route(), True)

        y = self.world_size[1] - 31
        if self.flows:
            self.line(66, y, 99, y)
            self.text(110, y, "功率连接", color=MUTED, size=12, anchor="w")
            self.dot(225, y)
            self.text(237, y, "连接点", color=MUTED, size=12, anchor="w")
            self.bridge_jump_h(333, 345, 357, y, radius=6)
            self.text(369, y, "跨线不连接", color=MUTED, size=12, anchor="w")
        if self.flows:
            self.text(self.world_size[0] - 66, y, "点击功率器件、采样流或 MCU 打开对应页面"
                      if self._on_power else "点击虚线或采样标注进入电路",
                      color=MUTED, size=12, anchor="e")
        if self._paper:
            self._playback_overview_labels()
            self._playback.paint()

    def _playback_overview_labels(self):
        mark = self._playback.register_label
        if self.topology in self.COUPLED:
            x = 975 + self._balance_width
            mark("bus_v", x, 121, "Vdc", "V")
            if self.topology.endswith("_three"):
                mark("upper_bus_v", x + 210, 121, "V+", "V")
                mark("lower_bus_v", x + 420, 121, "V−", "V")
                for index, (phase, suffix) in enumerate((("A", ""), ("B", "_b"), ("C", "_c"))):
                    mark("bridge_state" + suffix, x + index * 191, 154, phase + " 相", choices=T_TYPE_STATES)
                if self._balance_width:
                    mark("balance_inductor_a", x, 187, "平衡电感", "A")
            else:
                mark("bridge_state", x, 154, "HERIC", choices=HERIC_STATES)
            if self.topology.startswith("dc_"):
                mark("pv1_state", 58, 56, "PV1", choices=BOOST_STATES, size=15)
                mark("pv2_state", 302, 56, "PV2", choices=BOOST_STATES, size=15)
        else:
            mark("bus_v", 79, 476, "Vdc", "V")
            if self.topology == "pv":
                mark("pv1_state", 249, 476, "Boost", choices=BOOST_STATES)
            elif self.topology != "battery":
                states = HERIC_STATES if self.topology == "heric" else H4_STATES
                mark("bridge_state", 249, 476, "桥输出", choices=states)

    def show_playback(self, frame):
        """Paint a sampled frame, or restore the schematic with None."""
        self._playback.show(frame if self._paper else None)

    def switch(self, x, y0, y1, label, *, playback_ref=None, **options):
        body = super().switch(x, y0, y1, label, **options)
        ref = playback_ref or label
        if ref:
            y=options.get("symbol_y") or (y0+y1)/2
            side=-1 if options.get("gate_left",True) else 1
            self.probes.span("gate:"+ref,ref+" · 理想导通状态",x,y,x+side*23,y,"状态",at=(x+side*23,y))
        if self._paper and ref:
            self._playback.register_component(ref, body)

    def diode(self, x0, x1, y, label):
        body = super().diode(x0, x1, y, label)
        if label.startswith("DPV") or self.topology=="pv":
            key="pv"+label[-1]+"_a"
            self.probes.add(key,label+" · 注入母线电流",(x0+x1)/2,y,"A")
        if self._paper:
            self._playback.register_component(label, body)

    def capacitor(self,x,y0,y1,label,**options):
        super().capacitor(x,y0,y1,label,**options)
        if label.startswith("Cdc"):
            rail={"Cdc+":("upper_bus_v","upper_cap_a","正半母线 DC+ 对 M"),
                  "Cdc−":("lower_bus_v","lower_cap_a","负半母线 M 对 DC−")}.get(label,("bus_v","cap_a","全母线 DC+ 对 DC−"))
            self.probes.add(rail[1],label+" · 电容电流",x,(y0+y1)/2,"A")
            self.probes.span(rail[0],rail[2],x,y0+10,x,(y0+y1)/2-14,at=(x,y0+(y1-y0)*.22),
                             marker=label!="Cdc")
        elif label.startswith("Cf"):
            suffix="_"+label[-1].lower() if label in ("CfB","CfC") else ""
            part = self._filter_part(label)
            self.probes.add(part.signal if part else "cf_a"+suffix,label+" · 滤波支路电流（L1 − L2）",x,(y0+y1)/2,"A")

    def _filter_part(self, label):
        network = getattr(self, "network", None)
        if not network:
            return None
        phase = label[-1] if label[-1:] in ("A","B","C") else "L"
        prefix = "C_F" if label.startswith("Cf") else label[:2]
        return network.parts.get(prefix + "_" + phase)

    def inductor(self, x0, x1, y, label, **options):
        super().inductor(x0, x1, y, label, **options)
        reversed_direction = label in ("Lbal", "Lσ", "LrH")
        if label == "Lbal":
            key = "balance_inductor_a"
        elif label in ("Lσ", "LrH"):
            key = "bdc1_tank_current_a"
        elif label == "Ldc" and self.topology == "pv":
            key = "pv1_inductor_a"
        elif label[:-1] == "LPV" and label[-1:].isdigit():
            key = f"pv{label[-1]}_inductor_a"
        elif label[:-1] == "Ldc" and label[-1:].isdigit():
            key = f"bdc{label[-1]}_inductor_a"
        elif label in ("L1", "L1A", "L1B", "L1C"):
            suffix = "_" + label[-1].lower() if label in ("L1B", "L1C") else ""
            key = "bridge_a" + suffix
        elif label in ("L2", "L2A", "L2B", "L2C"):
            suffix="_"+label[-1].lower() if label in ("L2B","L2C") else ""
            key="grid_a"+suffix
        else:
            return
        part = self._filter_part(label)
        if part is not None:
            key = part.signal
        self.probes.span(key,label+" · "+("高压侧换流电流" if label in ("Lσ","LrH") else "电感电流"),
                         x0+9,y-3,x1-9,y-3,"A")
        if not self._paper or label.startswith("L2"):
            return
        self._playback.register_current(key, x1 if reversed_direction else x0,
                                        x0 if reversed_direction else x1,
                                        y + (8 if label in ("Lσ", "LrH") else 15))

    def _mouse_up(self,event):
        self.probes.modifiers=getattr(event,"state",0)
        super()._mouse_up(event)

    def _mouse_drag(self,event):
        self.probes.hide_tip()
        super()._mouse_drag(event)

    def _mouse_hover(self, event):
        previous = self._active_route()
        super()._mouse_hover(event)
        if self._pan is None and self.probes.enabled:
            self.probes.hover(event.x,event.y)
        current = self._active_route()
        if previous != current:
            self._highlight_guide(previous, False)
            self._highlight_guide(current, True)
            if self._on_inspect:
                self._on_inspect(current)

    def _active_route(self):
        if self._flow_hover and self.find_withtag(f"guide:{self._flow_hover}"):
            return self._flow_hover
        return self._selected_route

    def select_route(self, route):
        old = self._active_route()
        self._selected_route = route
        current = self._active_route()
        if old != current:
            self._highlight_guide(old, False)
            self._highlight_guide(current, True)

    def _flow_at(self, x, y):
        hit=self.probes.hit(x,y)
        if hit is not None:
            return "probe:"+hit.key
        # At zoom-to-fit the click targets of adjacent sampling pads can overlap.
        nearest = None
        fallback = None
        for item in self.find_overlapping(x - 4, y - 4, x + 4, y + 4):
            tags = self.gettags(item)
            for tag in tags:
                if tag.startswith("pad:"):
                    x0, y0, x1, y1 = self.coords(item)
                    distance = (x - (x0 + x1) / 2)**2 + (y - (y0 + y1) / 2)**2
                    if nearest is None or distance < nearest[0]:
                        nearest = (distance, tag[4:])
                    break
            else:
                route = next((tag[5:] for tag in tags if tag.startswith("flow:")), None)
                if route:
                    fallback = route
        if self._paper and self.probes.enabled and self._on_stage and self.find_overlapping(x-2,y-2,x+2,y+2):
            return "probe:unavailable"
        return nearest[1] if nearest is not None else fallback

    def _mouse_leave(self, event):
        previous = self._active_route()
        self.probes.hide_tip()
        super()._mouse_leave(event)
        current = self._active_route()
        if previous != current:
            self._highlight_guide(previous, False)
            self._highlight_guide(current, True)
            if self._on_inspect:
                self._on_inspect(current)

    def _highlight_guide(self, route, active):
        if not route:
            return
        paths = self.find_withtag(f"guide:{route}")
        for path in paths:
            kind = next(tag.removeprefix("signal:") for tag in self.gettags(path) if tag.startswith("signal:"))
            fill = FLOW[kind][2] if active else (GUIDE_COLORS[kind] if self._guides_visible else "")
            self.itemconfigure(path, fill=fill,
                               width=max(1, self._scale * (2.6 if active else 1.2)))
        for path in self.find_withtag(f"mcu-guide:{route}"):
            kind = next(tag.removeprefix("signal:") for tag in self.gettags(path) if tag.startswith("signal:"))
            self.itemconfigure(path, fill=FLOW[kind][2] if active else GUIDE_COLORS[kind],
                               width=max(1, self._scale * (2.6 if active else 1.4)))
        for item in self.find_withtag(f"card-edge:{route}"):
            self.itemconfigure(item, outline=BLUE if active else "#b6c8d9",
                               width=max(1, self._scale * (3 if active else 1.5)))

    def set_guides_visible(self, enabled):
        enabled = bool(enabled)
        if enabled != self._guides_visible:
            self._guides_visible = enabled
            from .project import sampling_points

            for route in sampling_points(self.topology):
                self._highlight_guide(route, route == self._active_route())

    def _draw_mcu_devices(self):
        y = self._mcu_y
        w = (self.world_size[0] - 141) / 2
        self.text(55, y + 12, "采样与保护 → MCU", size=20, bold=True, anchor="w")
        self.text(self.world_size[0] - 60, y + 12, "同编号为同一信号 · 点击芯片或引脚打开 IO 配置",
                  color=MUTED, size=15, anchor="e")
        for index, device in enumerate(self._mcu_layout):
            x = 55 + index * (w + 30)
            self._draw_mcu_device(x, y + 33, w, self._mcu_height() - 34, device)

    def _draw_mcu_device(self, x, y, w, height, device):
        role_tag = (f"flow:mcu-{device['role']}",)
        self.rect(x, y, x + w, y + height, fill="#ffffff", outline="#bed0e0")
        self.rect(x, y, x + w, y + 32, fill="#edf4fb", outline="#bed0e0", tags=role_tag)
        self.text(x + 13, y + 16, device["title"], size=16, color=WIRE, bold=True, anchor="w", tags=role_tag)
        self.text(x + w - 13, y + 16, device["usage"], size=13, color=MUTED, anchor="e", tags=role_tag)
        body_left, body_right = x + w * .32, x + w * .68
        self.rect(body_left, y + 40, body_right, y + height - 9, outline=WIRE, fill="#f5f9fe", tags=role_tag)
        caption = device["caption"]
        if len(caption) > 30:
            caption = caption[:29] + "…"
        self.text((body_left + body_right) / 2, y + 56, caption, size=14, color=INK,
                  bold=True, tags=role_tag)
        for index, row in enumerate(device["rows"]):
            right = index % 2 == 1
            side = 1 if right else -1
            terminal_x = body_right if right else body_left
            pin_y = y + 83 + 27 * (index // 2)
            start = terminal_x + side * 51
            route, kind = row["route"], row["kind"]
            card_tag = (f"flow:{route}",)
            color, tint = FLOW[kind][2:]
            label_x = start + side * 34
            self.rect(label_x - 34, pin_y - 10, label_x + 34, pin_y + 10, fill=tint, outline="", tags=card_tag)
            if self._scale >= .37:
                self.text(label_x, pin_y, row["code"], size=13, color=color, bold=True, tags=card_tag)
            ready = row["ready"]
            wire_color = (color if self._flow_hover == route else GUIDE_COLORS[kind]) if ready else "#b15b32"
            self.line(start, pin_y, terminal_x, pin_y, color=wire_color, width=1.5,
                      dash=() if ready else (4, 4), arrow="last" if ready else None,
                      tags=(*card_tag, f"mcu-guide:{route}", f"signal:{kind}") if ready else card_tag)
            self.circle(terminal_x, pin_y, 4, fill="white", outline=wire_color, tags=role_tag)
            pin_label = row["pin"] if len(row["pin"]) <= 12 else row["pin"][:11] + "…"
            if self._scale >= .37:
                self.text(terminal_x - side * 9, pin_y, pin_label, size=13, color=WIRE if ready else "#a4502a",
                          anchor="e" if right else "w", tags=role_tag)

    def _tag_stage(self, since, stage):
        if self._on_stage is not None:
            for item in self.find_all()[since:]:
                self.addtag_withtag(f"flow:power-{stage}", item)
                self.addtag_withtag("flow:power", item)

    def _flow_label(self, x, y, kind):
        letter, name, color, tint = FLOW[kind]
        tag = (f"flow:{kind}",)
        self.rect(x - 91, y - 22, x + 91, y + 22, fill="white", outline=color, width=1.1, tags=tag)
        self.circle(x - 66, y, 13, fill=tint, outline="", tags=tag)
        self.text(x - 66, y, letter, size=13, bold=True, color=color, tags=tag)
        self.text(x - 44, y, name, size=15, bold=True, anchor="w", tags=tag)
        self.text(x + 74, y - 1, "›", size=24, color=color, tags=tag)

    def _flow_up(self, x, source_y, label_y, kind, *, point=True, label_x=None):
        if not self.flows:
            return
        label_x = x if label_x is None else label_x
        color = FLOW[kind][2]
        tag = (f"flow:{kind}",)
        points = ((x, source_y, x, label_y + 23) if label_x == x else
                  (x, source_y, x, label_y + 48, label_x, label_y + 48, label_x, label_y + 23))
        self.line(*points, color=color, width=2.1, dash=(7, 5),
                  tags=tag, arrow=tk.LAST)
        if point:
            self.circle(x, source_y, 5, fill=BOARD, outline=color, width=2.2, tags=tag)
        self._flow_label(label_x, label_y, kind)

    def _thermal_flow(self, x, source_y, cross_y=None, *, label_y=458):
        if not self.flows:
            return
        color = FLOW["temperature"][2]
        tag = ("flow:temperature",)
        last_item = len(self.find_all())
        self.resistor_h(x - 39, x + 39, source_y, "RT1", sub="", body=34, temp=True)
        self.terminal(x - 39, source_y)
        self.terminal(x + 39, source_y)
        self.text(x + 51, source_y, "散热器测点", size=12, color=MUTED, anchor="w")
        for item in self.find_all()[last_item:]:
            self.addtag_withtag(tag[0], item)
        if cross_y is None:
            self.line(x, source_y + 10, x, label_y - 23, color=color, width=2.1, dash=(7, 5),
                      tags=tag, arrow=tk.LAST)
        else:
            self.crossing_v(x, source_y + 10, cross_y, label_y - 23, color=color, tags=tag)
        self._flow_label(x, label_y, "temperature")

    def _lcl(self, x0, x_tap, x_shunt, x1, y_line, y_return):
        """Draw L1–(Cf + Rd)–L2 on the AC line with an explicit shunt return."""
        self.probes.span("grid_v","电网 L 对 N",x1,y_line,1010,y_line,at=(1010,y_line))
        self.probes.span("grid_a","并网支路电流",x_shunt+7,y_line,x1-7,y_line,"A",marker=False)
        self.inductor(x0, x_tap, y_line, "L1")
        self.inductor(x_tap, x_shunt, y_line, "L2")
        self.resistor_h(x_shunt, x1, y_line, "RSH", body=32)
        middle = (y_line + y_return) / 2
        self.capacitor(x_tap, y_line, middle, "Cf")
        self.resistor_v(x_tap, middle, y_return, "Rd")
        self.dot(x_tap, y_line)
        self.dot(x_tap, y_return)

    def _phase_bank(self, feed, top, bottom, positions, midpoints):
        """Connect each inductor from the battery-feed bus to one bridge midpoint."""
        self.probes.add("battery_input_v","电池端电压 · 固定工作点",feed,midpoints[0])
        if len(midpoints) > 1:
            self.line(feed, midpoints[0], feed, midpoints[-1])
        upper = (top + midpoints[0]) / 2
        lower = bottom - 37
        edge = positions[0] - 18
        for phase, (x, midpoint) in enumerate(zip(positions, midpoints)):
            self.switch(x, top, midpoint, f"Q{phase * 2 + 1}", symbol_y=upper)
            self.switch(x, midpoint, bottom, f"Q{phase * 2 + 2}", symbol_y=lower)
        for phase, (x, midpoint) in enumerate(zip(positions, midpoints)):
            self.inductor(feed, edge, midpoint, f"Ldc{phase + 1}")
            self.probes.span(f"bdc{phase+1}_switch_v",f"BDC {phase+1} · 半桥中点对 DC−",edge,midpoint,x,midpoint,at=(x,midpoint))
            previous = edge
            for cross in positions[:phase]:
                self.bridge_jump_h(previous, cross, cross + 10, midpoint)
                previous = cross + 10
            self.line(previous, midpoint, x, midpoint)
            self.dot(x, midpoint)
            self.dot(x, top)
            self.dot(x, bottom)
            if len(midpoints) > 1:
                self.dot(feed, midpoint)

    def _pcs(self):
        """Interleaved battery half bridges, shared DC link, and grid H bridge."""
        phase = self._phase_count
        positions, midpoints = {
            1: ((392,), (228,)),
            2: ((332, 453), (218, 278)),
            3: ((285, 369, 453), (190, 238, 286)),
            4: ((257, 323, 389, 455), (177, 222, 267, 312)),
        }[phase]
        self.source(78, midpoints[0], 383, "BAT")
        self.probes.add("battery_terminal_a","电池总电流",122,midpoints[0],"A")
        self.probes.span("bus_v","全母线 DC+ 对 DC−",positions[0],115,727,115,at=(540,115))
        self.probes.span("bridge_v","全桥差模输出",655,219,752,219,at=(655,219))
        self.fuse(78, 168, midpoints[0], "F1")
        self.line(positions[0], 115, 727, 115)
        self.line(78, 383, 727, 383)
        self._phase_bank(168, 115, 383, positions, midpoints)
        self.capacitor(540, 115, 383, "Cdc")
        ac = phase * 2 + 1
        self.switch(655, 115, 219, f"Q{ac}")
        self.switch(655, 219, 383, f"Q{ac + 1}")
        self.switch(727, 115, 307, f"Q{ac + 2}", symbol_y=169)
        self.switch(727, 307, 383, f"Q{ac + 3}")
        self.bridge_jump_h(655, 727, 752, 219)
        self.line(727, 307, 1010, 307)
        self._lcl(752, 814, 906, 970, 219, 307)
        self.line(970, 219, 1010, 219)
        self.source(1010, 219, 307, "AC", alternating=True)
        for x, y in [(540, 383), (655, 115), (655, 219), (655, 383), (727, 307)]:
            self.dot(x, y)
        self._flow_up(540, 115, 44, "voltage")
        self._flow_up(973, 212, 44, "current", point=False)
        self._thermal_flow(586, 342, cross_y=383)
        self.text(559, 137, "DC LINK", size=12, color=MUTED, anchor="w")

    def _grid_bridge(self, *, heric):
        top, bottom = 115, 378
        self.source(110, top, bottom, "DC")
        self.probes.span("bus_v","全母线 DC+ 对 DC−",253,top,620,top,at=(315,top))
        self.probes.span("bridge_v","全桥差模输出",504,210,797,210,at=(504,210))
        self.fuse(110, 253, top, "F1")
        self.line(253, top, 620, top)
        self.line(110, bottom, 620, bottom)
        self.capacitor(315, top, bottom, "Cdc")
        self.switch(504, top, 210, "Q1")
        self.switch(504, 210, bottom, "Q2")
        self.switch(620, top, 315, "Q3", symbol_y=163)
        self.switch(620, 315, bottom, "Q4")
        self.bridge_jump_h(504, 620, 797, 210)
        self.line(620, 315, 1010, 315)
        if heric:
            self.switch(744, 210, 261, "Q5")
            self.switch(744, 261, 315, "Q6")
            self.body_diode_v(744, 783, 210, 261, toward_top=True)
            self.body_diode_v(744, 783, 261, 315, toward_top=False)
            self.text(800, 264, "反向串联", size=11, color=MUTED, anchor="w")
            self.dot(744, 210)
            self.dot(744, 261)
            self.dot(744, 315)
            self.dot(783, 210)
            self.dot(783, 261)
            self.dot(783, 315)
        self._lcl(797, 856, 916, 970, 210, 315)
        self.line(970, 210, 1010, 210)
        self.source(1010, 210, 315, "AC", alternating=True)
        for x, y in ((315, bottom), (504, top), (504, bottom), (504, 210), (620, 315)):
            self.dot(x, y)
        self._flow_up(315, top, 43, "voltage")
        self._flow_up(973, 203, 43, "current", point=False)
        self._thermal_flow(438, 342, cross_y=bottom)

    def _pv(self):
        top, bottom = 218, 367
        self.source(108, top, bottom, "PV 端", photovoltaic=True)
        self.probes.span("pv1_input_v","PV 输入 · 固定工作点",108,top,225,top,at=(108,top))
        self.probes.add("pv1_switch_v","PV 开关节点对 DC−",416,top)
        self.probes.span("bus_v","全母线 DC+ 对 DC−",552,top,994,top,at=(667,top))
        self.probes.add("inverter_a","直流负载电流",994,(top+bottom)/2,"A")
        self.fuse(108, 225, top, "F1")
        self.resistor_h(225, 316, top, "RSH", body=42)
        self.inductor(316, 416, top, "Ldc")
        self.switch(416, top, bottom, "Q1")
        self.diode(416, 552, top, "D1")
        self.line(552, top, 994, top)
        self.line(108, bottom, 994, bottom)
        self.capacitor(667, top, bottom, "Cdc")
        self.resistor_v(994, top, bottom, "RL", side="left")
        for x, y in ((416, top), (416, bottom), (667, bottom)):
            self.dot(x, y)
        self._flow_up(667, top, 110, "voltage")
        self._flow_up(311, 211, 110, "current", point=False)
        self._thermal_flow(493, 325, cross_y=bottom)

    def _battery(self):
        top, bottom = 147, 381
        positions, midpoints = {
            1: ((566,), (236,)),
            2: ((493, 633), (219, 283)),
            3: ((462, 547, 632), (206, 249, 292)),
            4: ((427, 501, 575, 649), (199, 235, 271, 307)),
        }[self._phase_count]
        first = midpoints[0]
        self.source(108, first, bottom, "BAT")
        self.probes.span("battery_terminal_a","电池总电流",148,first,290,first,"A",at=(252,first))
        self.probes.span("bus_v","全母线 DC+ 对 DC−",positions[0],top,995,top,at=(726,top))
        self.probes.add("inverter_a","直流负载电流",995,(top+bottom)/2,"A")
        self.fuse(108, 202, first, "F1")
        self.resistor_h(202, 302, first, "RSH", body=42)
        self.line(positions[0], top, 995, top)
        self.line(108, bottom, 995, bottom)
        self._phase_bank(302, top, bottom, positions, midpoints)
        self.capacitor(726, top, bottom, "Cdc")
        self.resistor_v(995, top, bottom, "RL", side="left")
        self.dot(726, top)
        self.dot(726, bottom)
        self._flow_up(120, first, 102, "voltage", label_x=157)
        self._flow_up(297, first - 7, 102, "current", point=False, label_x=390)
        self._thermal_flow(577, 416)

    def _coupled(self):
        dc_coupled = self.topology.startswith("dc_")
        three_phase = self.topology.endswith("three")
        isolated = self._battery_topology != "buck_boost"
        top, bottom = 145, 550
        positions, midpoints = {
            1: ((432,), (404,)),
            2: ((350, 488), (373, 442)),
            3: ((336, 412, 488), (352, 408, 464)),
            4: ((312, 371, 430, 489), (333, 381, 429, 477)),
        }[self._phase_count]
        offset = self._balance_width
        right_rail = 932 + offset if three_phase else 774
        start_rail = min(392, positions[0]) if dc_coupled and not isolated else (
            392 if dc_coupled else 507 if isolated else positions[0])
        bottom_start = 507 if isolated else 45 if dc_coupled else 91
        battery_name = self.BATTERY_NAMES[self._battery_topology]
        if dc_coupled:
            self._section_box(56, 98, 405, 318, "PV 输入 / Boost")
        self._section_box(67, 345 if self._paper else 325, 511,
                          608 if isolated else 592, f"电池 / {battery_name}")
        self._section_box(514, 98, 950 + offset if three_phase else 919, 598,
                          "母线 / 三相 T 型三电平" if three_phase else "母线 / 单相 HERIC")
        self._section_box(954 + offset if three_phase else 924, 98, 1860 + offset, 662,
                          "LCL / RCD / 电网端口" if three_phase else "LCL / RCD / Grid 与 EPS")
        self.line(start_rail, top, right_rail, top)
        self.probes.span("bus_v","全母线 DC+ 对 DC−",start_rail,top,right_rail,top,at=(548,top))
        self.probes.add("inverter_a","逆变级母线取流",612,top,"A")
        self.probes.add("bdc_a","BDC 汇总注入母线",505,top,"A")
        self.probes.add("vbus_feedback","VBUS · ADC 回读",548,239)
        self.probes.add("bdc_w","BDC 向母线供电",505,top,"W")
        if not hasattr(self,"bench"):
            self.probes.add("grid_w","并网有功",1225+offset,294 if three_phase else 272,"W")
        self.probes.add("ac_enabled","并网驱动使能",653,185,"状态")
        self.probes.add("grid_relay","并网继电器 · 命令与反馈",1358,272,"状态")
        if dc_coupled:
            self.probes.add("pv_w","PV 汇总入母线功率",392,top,"W")
        self.line(bottom_start, bottom, right_rail, bottom)
        self.text(581, top - 16, "DC+", size=15, bold=True, color=WIRE)
        self.text(576, bottom + 16, "DC−", size=15, bold=True, color=WIRE)
        if self._paper:
            self.text(1830 + offset, 84, "MOSFET" if self._switch_device == "mosfet" else "IGBT",
                      size=17, bold=True, anchor="e")

        anchors = {}
        if dc_coupled:
            self._pv_boost_branches(top, 611 if isolated else bottom, anchors)
            if isolated:
                self.line(45, 611, 507, 611, 507, bottom)
        start = len(self.find_all())
        interleaving = self.INTERLEAVING_NAMES[self._interleaving]
        if isolated:
            anchors.update(self._draw_isolated_battery(top, bottom))
        else:
            self.source(91, midpoints[0], bottom, "BAT")
            self._battery_probes(91,midpoints[0],199)
            self.probes.add("dc_enabled","BDC 驱动使能",positions[0],(top+midpoints[0])/2,"状态")
            self.fuse(91, 163, midpoints[0], "FBAT")
            self.resistor_h(163, 235, midpoints[0], "RSH_B", body=30)
            self._phase_bank(235, top, bottom, positions, midpoints)
            phase_label = f"{self._phase_count} 相 · {interleaving}" if self._phase_count > 1 else "单相"
            self.text(309, bottom + 30, phase_label, size=15, bold=True)
            self.text(103, midpoints[0] + 15, "BAT+", size=13, color=MUTED, anchor="w")
            self.text(103, bottom + 16, "BAT−", size=13, color=MUTED, anchor="w")
            self.dot(91, bottom)
            self.dot(positions[0], top)
            anchors.update(bdc_current=((199, midpoints[0]),), battery_voltage=((91, midpoints[0]), (91, bottom)))
        self._tag_stage(start, "battery")
        anchors["bus_voltage"] = ((548, top), (548, bottom))

        if three_phase:
            self._three_phase_grid(top, bottom, anchors)
        else:
            self.capacitor(548, top, bottom, "Cdc", side="left")
            self._heric_grid(top, bottom, anchors)
            if not dc_coupled:
                self._single_phase_pv_source()
        self.dot(548, top)
        self.dot(548, bottom)

        anchors["insulation"] = ((524, top), (524, bottom),
                                 (1719 + offset, 615) if three_phase else (1719, 635))
        if self.flows:
            self._temperature_points(anchors)
            self._sampling_map(anchors)

    def _battery_probes(self,x,y,shunt):
        self.probes.add("battery_input_v","电池端电压 · 固定工作点",x,y)
        self.probes.add("battery_terminal_a","电池端总电流 · 放电为正",shunt,y,"A")
        self.probes.add("ibat_total","电池端电流 · 含预充",shunt,y,"A")
        self.probes.add("battery_input","电池接入信号",x,y,"状态")

    def _draw_isolated_battery(self, bus_top, bus_bottom):
        """Draw one isolated module between common battery and full bus terminals."""
        resonant = self._battery_topology == "cllc"
        battery_x, primary_top, primary_bottom = 82, 376, 566
        first, second, third, fourth = 163, 224, 405, 467
        upper, lower, bus_x = 426, 499, 507
        winding_p, winding_s = 307, 344
        self.source(battery_x, primary_top, primary_bottom, "")
        self._battery_probes(battery_x,primary_top,(114+first)/2)
        self.probes.add("bdc1_battery_bridge_v","模块 1 · 电池桥差模电压",first,upper)
        self.probes.add("bdc1_bus_bridge_v","模块 1 · 高压桥差模电压",third,upper)
        self.probes.add("bdc1_tank_current_a","模块 1 · 高压侧换流电流",winding_s,(upper+lower)/2,"A")
        self.fuse(battery_x, 114, primary_top, "FBAT")
        self.resistor_h(114, first, primary_top, "RSH_B", body=25)
        self.line(first, primary_top, second, primary_top)
        self.line(battery_x, primary_bottom, second, primary_bottom)
        self.line(third, primary_top, bus_x, primary_top, bus_x, bus_top)
        self.line(third, bus_bottom, bus_x, bus_bottom)
        for x, top, bottom, middle, ref in (
            (first, primary_top, primary_bottom, upper, ("QBL1", "QBL2")),
            (second, primary_top, primary_bottom, lower, ("QBL3", "QBL4")),
            (third, primary_top, bus_bottom, upper, ("QBH1", "QBH2")),
            (fourth, primary_top, bus_bottom, lower, ("QBH3", "QBH4"))
        ):
            above = (primary_top + upper) / 2
            below = (lower + bottom) / 2
            self.switch(x, top, middle, ref[0], symbol_y=above, label_y=above - 16, freewheel=True)
            self.switch(x, middle, bottom, ref[1], symbol_y=below, label_y=below - 16, freewheel=True)
            for y in (top, middle, bottom):
                self.dot(x, y)

        if resonant:
            shunt_x = 280
            self.inductor(first, second - 10, upper, "LrB", label_y=upper + 16)
            self.bridge_jump_h(second - 10, second, second + 12, upper)
            self._horizontal_capacitor(second + 12, shunt_x, upper, "CrB")
            self.line(shunt_x, upper, winding_p, upper)
            self._vertical_inductor(shunt_x, upper, lower, outward=-1)
            self.text(shunt_x - 14, (upper + lower) / 2, "Lm", size=12, anchor="e")
            self.dot(shunt_x, upper)
            self.dot(shunt_x, lower)
        else:
            self.bridge_jump_h(first, second, winding_p, upper)
        self.line(second, lower, winding_p, lower)

        self._transformer(winding_p, winding_s, upper, lower)
        self.line(winding_s, upper, third, upper)
        if resonant:
            self._horizontal_capacitor(winding_s, third - 12, lower, "CrH")
            self.bridge_jump_h(third - 12, third, third + 12, lower)
            self.inductor(third + 12, fourth, lower, "LrH")
        else:
            self.bridge_jump_h(winding_s, third, third + 12, lower)
            self.inductor(third + 12, fourth, lower, "Lσ")

        self.text(battery_x + 12, primary_top + 16, "BAT+", size=13, anchor="w")
        self.text(battery_x + 12, primary_bottom - 16, "BAT−", size=13, anchor="w")
        self.dot(bus_x, bus_top)
        self.dot(bus_x, bus_bottom)
        if self._phase_count > 1:
            mode = self.INTERLEAVING_NAMES[self._interleaving]
            self.text(286, 591, f"模块并联 × {self._phase_count} · {mode}", size=15, bold=True)
        else:
            self.text(286, 591, "单模块", size=15, bold=True)
        if self._paper:
            self._playback.register_label("bdc1_tank_current_a", 87, 611, "模块 1 · 换流", "A", size=14)
        return {"bdc_current": (((114 + first) / 2, primary_top),),
                "battery_voltage": ((battery_x, primary_top), (battery_x, primary_bottom))}

    def _battery_detail(self):
        top, bottom, bus_x = 376, 566, 507
        self.text(65, 311, self.BATTERY_NAMES[self._battery_topology], size=24, bold=True, anchor="w")
        device_label = "MOSFET" if self._switch_device == "mosfet" else "IGBT"
        self.text(639, 311, device_label, size=17, bold=True, anchor="e")
        self.line(65, 337, 639, 337, color="#cbd1d6", width=1)
        start = len(self.find_all())
        if self._battery_topology != "buck_boost":
            self._draw_isolated_battery(top, bottom)
        else:
            positions = (297, 363, 429, 495)[:self._phase_count]
            middle = {1: (458,), 2: (430, 488), 3: (414, 455, 496), 4: (404, 441, 478, 515)}
            first = middle[self._phase_count][0]
            self.source(82, first, bottom, "BAT")
            self._battery_probes(82,first,176)
            self.fuse(82, 146, first, "FBAT")
            self.resistor_h(146, 207, first, "RSH_B", body=30)
            self._phase_bank(207, top, bottom, positions, middle[self._phase_count])
            self.line(positions[0], top, bus_x, top)
            self.line(82, bottom, bus_x, bottom)
            if self._phase_count > 1:
                mode = self.INTERLEAVING_NAMES[self._interleaving]
                self.text(307, 590, f"{self._phase_count} 相 · {mode}", size=16, bold=True)
        for y, terminal in ((top, "DC+"), (bottom, "DC−")):
            self.line(bus_x, y, 624, y)
            self._terminal_label(624, y, terminal)
            self.dot(554, y)
        self.capacitor(554, top, bottom, "Cdc")
        self.probes.span("bus_v","全母线 DC+ 对 DC−",bus_x,top,624,top,at=(554,top))
        self._playback.register_label("bus_v", 568, 412, "Vdc", "V", size=14)
        if self._battery_topology == "buck_boost":
            self._playback.register_label("bdc_a", 73, 608, "BDC 注入母线", "A")
        else:
            self._playback.register_label("bdc1_battery_bridge_v", 283, 611, "电池桥", "V", size=14)
            self._playback.register_label("bdc1_bus_bridge_v", 428, 611, "高压桥", "V", size=14)
        self._tag_stage(start, "battery")

    def _balance_detail(self):
        top, middle, bottom = 164, 314, 464
        cap_x, bridge_x = 193, 422
        self.probes.span("bus_v","全母线 DC+ 对 DC−",cap_x,top,527,top,at=(cap_x,top))
        self.probes.add("lower_bus_v","中点 M 对 DC−",cap_x,middle)
        self.text(70, 90, "分裂母线有源平衡桥", size=24, bold=True, anchor="w")
        self.line(70, 114, 597, 114, color="#cbd1d6", width=1)
        for y, node in ((top, "DC+"), (bottom, "DC−")):
            self.line(cap_x, y, 527, y)
            self._terminal_label(527, y, node)
            self.dot(cap_x, y)
        self.capacitor(cap_x, top, middle, "Cdc+", side="left")
        self.capacitor(cap_x, middle, bottom, "Cdc−", side="left")
        self.line(106, middle, cap_x, middle)
        self.terminal(106, middle)
        self.text(92, middle, "M", size=16, bold=True, anchor="e")
        self.dot(cap_x, middle)
        self._draw_balance_leg(cap_x, bridge_x, top, middle, bottom)
        self._playback.register_label("balance_inductor_a", 75, 497, "流入 M", "A")
        self._playback.register_label("balance_switch_v", 276, 497, "SW_BAL 对 M", "V")

    def _draw_balance_leg(self, midpoint_x, bridge_x, top, middle, bottom):
        """Place the half bridge across both rails and Lbal from M to SW_BAL."""
        start = len(self.find_all())
        for y0, y1, ref in ((top, middle, "QBAL_H"), (middle, bottom, "QBAL_L")):
            y = (y0 + y1) / 2
            self.switch(bridge_x, y0, y1, "", playback_ref=ref)
            self.body_diode_v(bridge_x, bridge_x + 17, y - 16, y + 16, toward_top=True)
            self.text(bridge_x + 30, y, ref, size=13, color=MUTED, anchor="w")
        self.inductor(midpoint_x, bridge_x, middle, "Lbal")
        self.probes.add("balance_switch_v","平衡桥开关节点对 M",bridge_x,middle)
        self.text(bridge_x + 16, middle, "SW_BAL", size=12, color=MUTED, anchor="w")
        for y in (top, middle, bottom):
            self.dot(bridge_x, y)
        self._tag_stage(start, "balance")

    def _vertical_inductor(self, x, top, bottom, *, outward):
        loop = (bottom - top) / 5
        y = top + loop / 2
        self.line(x, top, x, y)
        for index in range(4):
            first = y + index * loop
            self.arc((x - loop / 2, first, x + loop / 2, first + loop),
                     -90 if outward > 0 else 90, 180)
        self.line(x, y + loop * 4, x, bottom)

    def _transformer(self, left, right, top, bottom):
        self._vertical_inductor(left, top, bottom, outward=1)
        self._vertical_inductor(right, top, bottom, outward=-1)
        middle = (left + right) / 2
        for x in (middle - 3, middle + 3):
            self.line(x, top + 12, x, bottom - 12, width=2)
        self.dot(left - 5, top + 13)
        self.dot(right + 5, top + 13)
        self.text(middle, top - 23, "T1", size=14, bold=True)

    def _section_box(self, x0, y0, x1, y1, title):
        if self._paper:
            self.text(x0, y0 - 15, title, size=19, bold=True, anchor="w")
            self.line(x0, y0 + 1, x1, y0 + 1, color="#cbd1d6", width=1)
            return
        self.create_rectangle(*self._px((x0, y0, x1, y1)), outline="#adbed1",
                              dash=(5, 3), width=max(1, self._scale))
        self.rect(x0, y0 - 23, x0 + 270, y0 + 3, fill="#e8f1fb", outline="")
        self.text(x0 + 12, y0 - 10, title, size=16, bold=True, color=WIRE, anchor="w")

    def _pv_boost_branches(self, top, bottom, anchors):
        start = len(self.find_all())
        junction = 392
        self.line(junction, top, junction, 248)
        self.line(45, top + 66, 45, bottom)
        for index, rail in enumerate((top, 248), 1):
            source_return = rail + 66
            self.source(86, rail, source_return, "", photovoltaic=True)
            self.probes.add(f"pv{index}_input_v",f"PV{index} 端电压",86,rail)
            if hasattr(self,"bench"):
                self.probes.add(f"pv{index}_a",f"Boost {index} 电感电流",188,rail,"A")
            self.probes.add(f"pv{index}_inductor_a",f"PV{index} 电感电流",188,rail,"A",marker=False)
            self.probes.span(f"pv{index}_switch_v",f"PV{index} · 开关节点对 DC−",285,rail,303,rail,at=(285,rail))
            self.fuse(86, 156, rail, f"FPV{index}")
            self.resistor_h(156, 219, rail, f"RPV{index}", body=24)
            self.inductor(219, 285, rail, f"LPV{index}")
            self.switch(285, rail, source_return, f"QPV{index}", gate_left=False)
            self.diode(285, junction, rail, f"DPV{index}")
            self.line(285, source_return, 45, source_return)
            self.text(90, rail + 12, f"PV{index}+", size=13, color=MUTED, anchor="w")
            self.text(90, source_return + 13, f"PV{index}−", size=13, color=MUTED, anchor="w")
            for x, y in ((86, source_return), (285, rail), (junction, rail), (45, source_return)):
                self.dot(x, y)
            anchors[f"pv_voltage_{index}"] = ((86, rail), (86, source_return))
            anchors[f"boost_current_{index}"] = (((156 + 219) / 2, rail),)
        self._tag_stage(start, "pv")

    def _heric_grid(self, top, bottom, anchors):
        start = len(self.find_all())
        outgoing, returning = 272, 391
        self.probes.span("bridge_v","HERIC · 两桥臂差模输出",653,outgoing,927,outgoing,at=(653,outgoing))
        shunt = self._filter_part("L1")
        self.probes.span(shunt.signal if shunt else "bridge_a","RSH_INV · 逆变侧 L1 电流",927,outgoing,1009,outgoing,"A",marker=hasattr(self,"bench"))
        if hasattr(self,"bench"):
            self.probes.span("grid_a","并网端电流 · 向电网为正",1544,outgoing,1628,outgoing,"A")
            self.probes.span("grid_v","电网 L 对 N",1630,outgoing,1714,outgoing)
            self.probes.span("grid_rms","电网电压有效值",1716,outgoing,1826,outgoing,at=(1770,outgoing))
        if not hasattr(self,"bench"):
            self.probes.span("grid_v","电网 L 对 N",1539,outgoing,1826,outgoing,at=(1770,outgoing))
            self.probes.span("grid_v","并网稳态 · 并网点 L 对 N",1163,outgoing,1310,outgoing,marker=False)
            self.probes.span("grid_rms","电网电压有效值",1539,outgoing,1826,outgoing,at=(1770,outgoing))
        self.switch(653, top, outgoing, "QH1", symbol_y=185)
        self.switch(653, outgoing, bottom, "QH2", symbol_y=461)
        self.switch(774, top, returning, "QH3", symbol_y=185)
        self.switch(774, returning, bottom, "QH4", symbol_y=461)
        self.bridge_jump_h(653, 774, 927, outgoing)
        self.line(774, returning, 1310, returning)
        self._back_to_back(865, outgoing, returning, "QH5", "QH6")
        self.resistor_h(927, 1009, outgoing, "RSH_INV", body=35)
        self.inductor(1009, 1070, outgoing, "L1")
        self.capacitor(1070, outgoing, 332, "Cf")
        self.resistor_v(1070, 332, returning, "Rd")
        self.dot(1070, outgoing)
        self.dot(1070, returning)
        self.inductor(1070, 1163, outgoing, "L2")
        self.line(1163, outgoing, 1310, outgoing)
        self._residual_core(1214, outgoing, returning)
        self.text(1270, outgoing - 32, "INV_L1", size=15, bold=True, color=WIRE)
        self.text(1250, returning - 31, "INV_N", size=15, bold=True, color=WIRE)

        for y, label in ((outgoing, "Grid_L"), (returning, "Grid_N")):
            self._relay_contact(1310, 1406, y)
            self.line(1406, y, 1443, y)
            self._relay_contact(1443, 1539, y)
            self.line(1539, y, 1770, y)
            self._terminal_label(1770, y, label)
        self.text(1358, outgoing - 31, "KG1", size=14, bold=True, color=MUTED)
        self.text(1490, outgoing - 31, "KG2", size=14, bold=True, color=MUTED)
        self._linked_contacts(1358, outgoing, returning)
        self._linked_contacts(1490, outgoing, returning)

        eps_l, eps_n = 483, 580
        self.line(1286, outgoing, 1286, returning - 8)
        self.arc((1278, returning - 8, 1294, returning + 8), -90, 180, color=BOARD, width=5)
        self.arc((1278, returning - 8, 1294, returning + 8), -90, 180)
        self.line(1286, returning + 8, 1286, eps_l)
        self.line(1309, returning, 1309, eps_n, 1357, eps_n)
        self._line_with_hops(1286, 1357, eps_l, (1309,))
        self.dot(1286, outgoing)
        self.dot(1309, returning)
        self.text(1402, eps_l - 31, "KEPS", size=14, bold=True, color=MUTED)
        for y, label in ((eps_l, "EPS_L"), (eps_n, "EPS_N")):
            self._relay_contact(1357, 1447, y)
            self.inductor(1447, 1542, y, "LE_L" if y == eps_l else "LE_N")
            if y == eps_l:
                self.resistor_h(1542, 1631, y, "RSH_EPS", body=37)
            else:
                self.line(1542, y, 1631, y)
            self.line(1631, y, 1770, y)
            self._terminal_label(1770, y, label)
        self._linked_contacts(1402, eps_l, eps_n)
        self._earth_port(1719, 436, "Grid_PE")
        self._earth_port(1719, 635, "EPS_PE")
        for x, y in ((653, top), (653, outgoing), (653, bottom), (774, returning)):
            self.dot(x, y)
        self._tag_stage(start, "grid")
        anchors.update(
            grid_voltage=((1757, outgoing), (1757, returning)),
            inverter_current=((953, outgoing),),
            inverter_dc_current=((989, outgoing),),
            leakage_current=((1214, 323),),
            inverter_voltage=((1245, outgoing), (1245, returning)),
            inverter_dc_voltage=((1263, outgoing), (1263, returning)),
            eps_voltage=((1750, eps_l), (1750, eps_n)),
            eps_current=((1586, eps_l),),
            pe_detection=((1739, 436),),
            relay_diag_1=((1302, outgoing), (1685, outgoing)),
            relay_diag_2=((1676, eps_n), (1662, outgoing)),
        )
    def _back_to_back(self, x, y0, y1, upper_ref, lower_ref):
        middle = (y0 + y1) / 2
        diode_x = x + 33
        self.switch(x, y0, middle, upper_ref, gate_left=False)
        self.switch(x, middle, y1, lower_ref, gate_left=False)
        self.body_diode_v(x, diode_x, y0, middle, toward_top=True)
        self.body_diode_v(x, diode_x, middle, y1, toward_top=False)
        for branch in (x, diode_x):
            for y in (y0, middle, y1):
                self.dot(branch, y)

    def _line_with_hops(self, x0, x1, y, crossings):
        for crossing in crossings:
            self.bridge_jump_h(x0, crossing, crossing + 8, y, radius=7)
            x0 = crossing + 8
        self.line(x0, y, x1, y)

    def _three_phase_grid(self, top, bottom, anchors):
        offset = self._balance_width
        outputs = (294, 370, 446)
        pv_taps = tuple(x + offset for x in (1588, 1634, 1680))
        if self.topology == "ac_three":
            self._three_phase_pv_ports(pv_taps, outputs)
        midpoint_cap, midpoint_rail, midpoint_x = 318, 206, 588
        legs = tuple(x + offset for x in (632, 782, 932))
        filter_taps = tuple(x + offset for x in (1165, 1126, 1087))
        filter_star = 543
        balance_x = 688
        if offset:
            self._draw_balance_leg(midpoint_x, balance_x, top, midpoint_cap, bottom)
            tag = ("flow:power-balance",) if self._on_stage is not None else ()
            self.text(638, 355, "有源平衡桥", size=14, bold=True, tags=tag)
        start = len(self.find_all())
        self.capacitor(548, top, midpoint_cap, "Cdc+", side="left")
        self.capacitor(548, midpoint_cap, bottom, "Cdc−", side="left")
        self.dot(548, midpoint_cap)
        self.probes.span("lower_bus_v","中点 M 对 DC−",548,midpoint_cap,midpoint_x,midpoint_cap,at=(548,midpoint_cap))
        self.line(548, midpoint_cap, midpoint_x, midpoint_cap, midpoint_x, midpoint_rail)
        if offset:
            self.dot(midpoint_x, midpoint_cap)
        self.text(595, midpoint_rail - 14, "M", size=15, bold=True, color=WIRE)
        for phase, x, y in zip("ABC", legs, outputs):
            self.switch(x, top, y, f"Q{phase}1", symbol_y=175)
            self.switch(x, y, bottom, f"Q{phase}2", symbol_y=519)
            self._back_to_back(x + 56, midpoint_rail, y, f"Q{phase}3", f"Q{phase}4")
            for level in (top, y, bottom):
                self.dot(x, level)
        crossings = (balance_x, *legs) if offset else legs
        self._line_with_hops(midpoint_x, legs[-1] + 89, midpoint_rail, crossings)

        grid_port = 1770 + offset
        for index, (phase, x, y, tap) in enumerate(zip("ABC", legs, outputs, filter_taps)):
            suffix=("","_b","_c")[index]
            self.probes.span("bridge_v"+suffix,phase+" 相 · 桥臂对中点 M",x,y,1039+offset,y,at=(x,y))
            self.probes.span("grid_v"+suffix,phase+" 相 · 对电网虚拟中性点",1532+offset,y,grid_port+45,y,at=(grid_port,y))
            self.probes.span("grid_a"+suffix,phase+" 相 · 并网电流",1263+offset,y,1314+offset,y,"A",marker=False)
            later_rail_crossings = [column + dx for column in legs[index + 1:] for dx in (0, 56, 89)]
            self._line_with_hops(x, 1039 + offset, y, later_rail_crossings)
            self.inductor(1039 + offset, tap, y, f"L1{phase}")
            self._line_with_hops(tap, 1194 + offset, y, reversed(filter_taps[:index]))
            self.inductor(1194 + offset, 1263 + offset, y, f"L2{phase}")
            self.resistor_h(1263 + offset, 1314 + offset, y, f"RSH{phase}", body=23)
            self.line(1314 + offset, y, 1380 + offset, y)
            self._relay_contact(1380 + offset, 1450 + offset, y)
            self.line(1450 + offset, y, 1462 + offset, y)
            self._relay_contact(1462 + offset, 1532 + offset, y)
            self._line_with_hops(1532 + offset, grid_port, y,
                                 pv_taps[:index] if self.topology == "ac_three" else ())
            self._terminal_label(grid_port, y, f"Grid_{phase}")
            self.capacitor(tap, y, y + 34, f"Cf{phase}")
            self.resistor_v(tap, y + 34, y + 67, f"Rd{phase}", side="left")
            self.line(tap, y + 67, tap, filter_star)
            self.dot(tap, y)
            self.dot(tap, filter_star)
        self.line(filter_taps[0], filter_star, filter_taps[-1], filter_star)
        self.text(1126 + offset, filter_star + 20, "滤波星点", size=14, color=MUTED)
        self._residual_core(1339 + offset, outputs[0], outputs[-1])
        for x, tag in ((1415, "KG1"), (1497, "KG2")):
            self._linked_contacts(x + offset, outputs[0], outputs[-1])
            self.text(x + offset, outputs[0] - 29, tag, size=14, bold=True, color=MUTED)
        self.text(1358 + offset, outputs[0] - 25, "INV_A", size=13, bold=True, color=WIRE)
        self.text(1358 + offset, outputs[1] - 25, "INV_B", size=13, bold=True, color=WIRE)
        self._earth_port(1719 + offset, 615, "Grid_PE", port=grid_port)
        self._tag_stage(start, "grid")
        anchors.update(
            upper_bus_voltage=((568, top), (558, midpoint_cap)),
            lower_bus_voltage=((575, midpoint_cap), (568, bottom)),
            grid_voltage=((1756 + offset, outputs[0]), (1756 + offset, outputs[1])),
            inverter_voltage=((1372 + offset, outputs[0]), (1372 + offset, outputs[1])),
            inverter_current=((1288 + offset, outputs[0]),),
            inverter_dc_current=((1074 + offset, outputs[0]),),
            leakage_current=((1339 + offset, 326),),
            pe_detection=((1744 + offset, 615),),
            relay_diag_1=((1359 + offset, outputs[0]), (1731 + offset, outputs[0])),
        )

    def _single_phase_pv_source(self):
        start = len(self.find_all())
        x, top, bottom = 1588, 272, 391
        self.source(x, top, bottom, "", current=True)
        self.dot(x, top)
        self.dot(x, bottom)
        self.text(x + 34, 330, "外部 PV 逆变器交流端", size=16, bold=True, anchor="w")
        self._tag_stage(start, "pv")

    def _three_phase_pv_ports(self, taps, outputs):
        start = len(self.find_all())
        for phase, x, y in zip("ABC", taps, outputs):
            self.line(x, y, x, 526)
            self.dot(x, y)
            self.terminal(x, 526)
            self.text(x, 548, phase, size=14, color=MUTED)
        self.text(taps[1], 574, "外部 PV 逆变器交流端", size=17, bold=True)
        self._tag_stage(start, "pv")

    def _terminal_label(self, x, y, label):
        self.terminal(x, y)
        self.text(x + 17, y, label, size=16, bold=True, anchor="w")

    def _earth_port(self, x, y, label, *, port=1770):
        self.ground(x, y)
        self.line(x, y, port, y)
        self._terminal_label(port, y, label)
        self.dot(x, y)

    def _relay_contact(self, x0, x1, y):
        middle = (x0 + x1) / 2
        self.line(x0, y, middle - 26, y)
        self.line(middle + 24, y, x1, y)
        self.line(middle - 25, y, middle + 16, y - 13, width=2)
        self.terminal(middle - 26, y)
        self.terminal(middle + 24, y)

    def _linked_contacts(self, x, top, bottom):
        self.line(x, top + 14, x, bottom - 14, color="#8196aa", width=1.2, dash=(4, 5))

    def _residual_core(self, x, top, bottom):
        self.create_oval(*self._px((x - 14, top - 18, x + 14, bottom + 19)),
                         outline="#487c79", width=max(1.2, self._scale * 2.8))
        self.text(x, top - 57, "RCD", color="#487c79", bold=True, size=16)

    def _temperature_points(self, anchors):
        offset = self._balance_width
        for route, x, ref in (
            ("bdc_switch_temp", 360, "RT_BDC"),
            ("bus_cap_temp", 566, "RT_BUS"),
            ("inverter_switch_temp", 759 + offset, "RT_INV"),
            ("inverter_ambient_temp", 940 + offset, "RT_AIR"),
        ):
            y = 628
            self.resistor_h(x - 38, x + 38, y, "", body=33, temp=True)
            self.terminal(x - 38, y)
            self.terminal(x + 38, y)
            self.text(x, y + 23, ref, size=14, color="#a4502a", bold=True)
            anchors[route] = ((x, y),)

    def _sampling_map(self, anchors):
        from .project import sampling_points

        self.text(55, 683, "采样与检测", size=20, bold=True, anchor="w")
        self.text(1845 + self._balance_width, 683, "悬停查看测点引线　点击打开采样电路", size=15,
                  color=MUTED, anchor="e")
        cards = [
            "pv_voltage_1", "boost_current_1", "pv_voltage_2", "boost_current_2",
            "battery_voltage", "bdc_current", "bdc_switch_temp", "bus_voltage",
            "upper_bus_voltage", "lower_bus_voltage", "bus_cap_temp", "insulation",
            "inverter_voltage", "inverter_dc_voltage",
            "inverter_current", "inverter_dc_current", "leakage_current", "inverter_switch_temp",
            "inverter_ambient_temp", "grid_voltage", "pe_detection", "relay_diag_1",
            "relay_diag_2", "eps_voltage", "eps_current",
        ]
        shortened = {
            "boost_current_1": "PV1 Boost 电流",
            "boost_current_2": "PV2 Boost 电流",
            "inverter_dc_voltage": "逆变 L1−N 电压直流分量",
            "inverter_dc_current": "逆变电感 L1 电流直流分量",
            "relay_diag_1": "逆变侧对 Grid_L · 斜采 1",
            "relay_diag_2": "EPS_N 对 Grid_L · 斜采 2",
        }
        if self.topology.endswith("_three"):
            shortened["inverter_dc_current"] = "逆变 L1A 电流直流分量"
            shortened["relay_diag_1"] = "逆变 A 对 Grid_A · 斜采 1"
        points = sampling_points(self.topology)
        active = [route for route in cards if route in points]
        for index, route in enumerate(active):
            point = points[route]
            row, col = divmod(index, 4)
            x0, y0 = 55 + (451 + self._balance_width / 3) * col, 704 + 44 * row
            x1 = x0 + 426
            color, tint = FLOW[point.kind][2:]
            tag = (f"flow:{route}",)
            for endpoint, (x, y) in enumerate(anchors[route]):
                self._sampling_guide(x, y, x0, y0 + 17, route, point.kind, endpoint)
                self.rect(x - 5, y - 5, x + 5, y + 5, fill=tint, outline=color,
                          width=2, tags=(*tag, f"pad:{route}"))
            self.rect(x0, y0, x1, y0 + 35, fill="#ffffff", outline="#b6c8d9", tags=(*tag, f"card-edge:{route}"))
            if self._scale < .37:
                self.text(x0 + 213, y0 + 18, point.code, color=color, size=14, bold=True, tags=tag)
                continue
            self.rect(x0 + 5, y0 + 4, x0 + 63, y0 + 31, fill=tint, outline="", tags=tag)
            self.text(x0 + 34, y0 + 18, point.code, color=color, size=14, bold=True, tags=tag)
            name = shortened.get(route, point.name)
            self.text(x0 + 78, y0 + 18, name, bold=True, size=16, anchor="w", tags=tag)

    def _sampling_guide(self, x, y, card_x, target_y, route, kind, endpoint):
        elbow_x = x - (12 + endpoint * 8)
        elbow_y = 665 - endpoint * 10
        junction_x = card_x - 12
        guide = (f"guide:{route}", f"signal:{kind}")
        fill = GUIDE_COLORS[kind] if self._guides_visible else ""
        line = self.line(x, y, elbow_x, y, elbow_x, elbow_y, junction_x, elbow_y,
                         junction_x, target_y, card_x, target_y,
                         color=fill, dash=(7, 5), tags=guide)
        if self._flow_hover == route:
            self.itemconfigure(line, fill=FLOW[kind][2], width=max(1, self._scale * 2.6))


class CircuitCanvas(_ElectricalCanvas):
    """Method-specific annotated schematics. Values come from the current calculation."""

    def _label_pixels(self, size):
        fonts = getattr(self._root(), "pcs_fonts", None)
        extra = (fonts.size - 12) // 2 if fonts else 0
        return super()._label_pixels(size) + min(extra, round(4 * self._scale))

    def __init__(self, parent, *, on_component=None, **kwargs):
        self._kind = "voltage"
        self._method = "divider"
        self._values = {}
        self._parts = {}
        self._label = ""
        self._on_component = on_component
        self._selected_key = None
        self._original_style = {}
        super().__init__(parent, **kwargs)

    def show(self, kind, method, values, result=None):
        if (kind, method) != (self._kind, self._method):
            self._fit_mode = True
            self._selected_key = None
        self._kind, self._method = kind, method
        self._values = dict(values or {})
        result = result or {}
        self._parts = {str(row["ref"]).upper(): str(row.get("value", ""))
                       for row in result.get("components", ()) if "ref" in row}
        self._label = str(result.get("title", ""))
        self._redraw_later()

    def _scene(self):
        self._original_style.clear()
        circuits = {
            ("voltage", "divider"): self._divider,
            ("voltage", "differential"): self._voltage_differential,
            ("voltage", "isolated"): self._isolated,
            ("voltage", "dc_component"): self._dc_component,
            ("voltage", "insulation"): self._insulation,
            ("voltage", "pe"): self._pe,
            ("current", "shunt"): self._shunt,
            ("current", "differential"): self._current_differential,
            ("current", "hall"): self._hall,
            ("current", "dc_component"): self._dc_component,
            ("current", "residual"): self._residual,
            ("temperature", "ntc"): self._ntc,
            ("temperature", "pt100"): self._pt100,
            ("temperature", "linear"): self._linear_temperature,
        }
        handler = circuits.get((self._kind, self._method))
        if handler is not None:
            handler()
        if "feedback_cap_nf" in self._values and self._number("feedback_cap_nf") == 0:
            self.text(1050, 50, "CFB 未接入 · 设置电容", color=BLUE, size=14, anchor="e",
                      tags=("flow:feedback_cap_nf",))
        self._legend()
        self.select_component(self._selected_key)

    def _legend(self):
        self.line(68, 489, 1048, 489, color="#d9e4ee", width=1.1)
        self.dot(75, 517)
        self.text(88, 517, "连接点", color=MUTED, size=12, anchor="w")
        self.terminal(158, 517, BLUE)
        self.text(171, 517, "端口或测点", color=MUTED, size=12, anchor="w")
        self.text(1048, 517, "同名参考节点在电路中相连", color=MUTED, size=12, anchor="e")

    def _open_flow(self, key):
        if self._on_component and key in self._values:
            self.select_component(key)
            self._on_component(key)

    def _mark_part(self, draw, label, *args, **kwargs):
        ref = label.split()[0]
        fields = {"CFB": "feedback_cap_nf", "CR": "feedback_cap_nf", "CF": "cap_nf", "RFILT": "filter_r_ohm",
                  "RF": "r_feedback" if "r_feedback" in self._values else "r_low", "RG": "r_gain",
                  "RL+": "r_low", "RL": "r_low", "RSH": "r_shunt_ohm", "RPU": "r_pullup", "RNTC": "r_ntc_25",
                  "RISO+": "iso_positive_kohm", "RISO−": "iso_negative_kohm", "RT+": "iso_test_plus_kohm",
                  "RT−": "iso_test_minus_kohm", "RTEST": "pe_test_ohm", "PE_PATH": "pe_path_ohm", "A1": "op_gbw_mhz"}
        key = "r_high" if ref.startswith("RH") else fields.get(ref)
        if key not in self._values:
            return draw(*args, label, **kwargs)
        previous = self.find_all()
        first = previous[-1] + 1 if previous else 1
        result = draw(*args, label, **kwargs)
        for item in range(first, self.find_all()[-1]+1):
            self.addtag_withtag(f"flow:{key}", item)
            self.addtag_withtag(f"part:{ref}", item)
        return result

    def resistor_h(self, x0, x1, y, label, **opts):
        return self._mark_part(super().resistor_h, label, x0, x1, y, **opts)

    def resistor_v(self, x, y0, y1, label, **opts):
        return self._mark_part(super().resistor_v, label, x, y0, y1, **opts)

    def capacitor(self, x, y0, y1, label, **opts):
        return self._mark_part(super().capacitor, label, x, y0, y1, **opts)

    def _horizontal_capacitor(self, x0, x1, y, label):
        return self._mark_part(super()._horizontal_capacitor, label, x0, x1, y)

    def select_component(self, key):
        self._selected_key = key
        for item, style in self._original_style.items():
            self.itemconfigure(item, **style)
        self._original_style.clear()
        items = [(item, BLUE) for item in self.find_withtag(f"flow:{key}")] if key else []
        if key == "feedback_cap_nf":
            items.extend((item, "#6b62a8") for item in self.find_withtag("part:RF"))
        for item, color in items:
            kind = self.type(item)
            ink = "fill" if kind in ("text", "line") else "outline"
            style = {ink: self.itemcget(item, ink)}
            opts = {ink: color}
            if kind != "text":
                style["width"] = self.itemcget(item, "width")
                opts["width"] = max(2, self._scale * 3)
            self._original_style[item] = style
            self.itemconfigure(item, **opts)

    def _part(self, ref, default=""):
        value = self._parts.get(ref.upper(), default)
        return value if len(value) <= 28 else value[:25] + "…"

    def _number(self, name, default=0.0):
        try:
            value = float(self._values.get(name, default))
        except (ValueError, TypeError):
            return default
        return value if math.isfinite(value) else default

    def _signal_port(self, x, y, label, *, output=False):
        self.terminal(x, y, BLUE)
        self.text(x + (19 if output else -15), y, label, color=BLUE,
                  size=13, bold=True, anchor="w" if output else "e")

    def _series(self, x0, x1, y, ref):
        n = max(1, int(self._number("series_count", 1)))
        if n == 1:
            self.resistor_h(x0, x1, y, ref, sub=self._part(ref))
            return
        seen = min(4, n)
        r = self._number("r_high")
        if r >= 1e6:
            value = f"{r / 1e6:.4g} MΩ"
        elif r >= 1e3:
            value = f"{r / 1e3:.4g} kΩ"
        else:
            value = f"{r:.4g} Ω" if r else ""
        step = (x1 - x0) / seen
        for i in range(seen):
            multiple = n - 3 if i == 3 and n > 4 else 1
            suffix = f"{i + 1}" if multiple == 1 else f"{i + 1}+"
            note = value if multiple == 1 else f"{multiple} 节"
            self.resistor_h(x0 + i * step, x0 + (i + 1) * step, y,
                            f"{ref}{suffix}", sub=note, sub_size=11, body=min(40, step * .60))

    def _filter(self, x, y, output, *, name="V_ADC", force=False, capacitor=True):
        """Single-pole ADC filter with a distinct return node."""
        rfilt = self._number("filter_r_ohm", 100.0 if force else 0.0)
        cap = self._number("cap_nf", 1.0)
        if rfilt > 0:
            at = min(x + 133, output - 62)
            self.resistor_h(x, at, y, "RFILT", sub=self._part("RFILT", f"{rfilt:g} Ω"))
        else:
            at = min(x + 110, output - 62)
            self.line(x, y, at, y)
        self.line(at, y, output, y)
        if capacitor and cap > 0:
            self.capacitor(at, y, y + 133, "CF", sub=self._part("CF", f"{cap:g} nF"))
            self.ground(at, y + 133, "AGND")
            self.dot(at, y)
        self._signal_port(output, y, name, output=True)

    def _opamp(self, x, y, name, *, minus_first=True):
        return self._mark_part(self._draw_opamp, name, x, y, minus_first=minus_first)

    def _draw_opamp(self, x, y, name, *, minus_first=True):
        w, h, d = 105, 62, 24
        self.create_polygon(*self._px((x, y - h, x, y + h, x + w, y)), fill="white",
                            outline=WIRE, width=max(1, 1.65 * self._scale))
        self.text(x + 13, y - d, "−" if minus_first else "+", size=20)
        self.text(x + 13, y + d, "+" if minus_first else "−", size=19)
        self.text(x + 31, y + 1, name, size=13, bold=True)
        return x + w, y

    def _feedback_capacitor(self, left, right, resistor_y, capacitor_y, cap_nf):
        self.line(left, resistor_y, left, capacitor_y)
        self.line(right, resistor_y, right, capacitor_y)
        value = self._part("CFB", f"{cap_nf:g} nF")
        self._horizontal_capacitor(left, right, capacitor_y, f"CFB  {value}")
        self.dot(left, resistor_y)
        self.dot(right, resistor_y)

    def _divider(self):
        y, a, r = 235, 515, 394
        self._signal_port(135, y, "V_IN")
        self.line(135, y, 171, y)
        self._series(171, a, y, "RH")
        self.resistor_v(a, y, r, "RL", sub=self._part("RL"), side="left")
        if self._number("offset") or self._number("v_ref"):
            self.terminal(a, r, BLUE)
            self.text(a, r + 20, "VREF", size=13, color=BLUE)
        else:
            self.ground(a, r, "AGND")
        self.dot(a, y)
        self._filter(a, y, 952)

    def _differential_core(self, *, input_x=150, top=190, bottom=288):
        x_opamp, y_mid = 610, (top + bottom) / 2
        feedback_cap = self._number("feedback_cap_nf")
        # Two equal-ratio input arms and the feedback/offset arms use separate nodes.
        self._series(input_x, 426, top, "RH−")
        self.line(426, top, 561, top, 561, y_mid - 24, x_opamp, y_mid - 24)
        self._series(input_x, 426, bottom, "RH+")
        self.line(426, bottom, 561, bottom, 561, y_mid + 24, x_opamp, y_mid + 24)
        neg, pos = 505, 453
        self.line(neg, top, neg, 109)
        self.resistor_h(neg, 728, 109, "RF", sub=self._part("RF"))
        self.line(728, 109, 751, 109, 751, y_mid)
        self.resistor_v(pos, bottom, 413, "RL+", sub=self._part("RL+"), side="right")
        ref_y = 413
        if feedback_cap > 0:
            self._feedback_capacitor(neg, 751, 109, 55, feedback_cap)
            self.line(pos, 315, 576, 315)
            self.capacitor(576, 315, 413, "CR", sub=self._part("CR", f"{feedback_cap:g} nF"))
            ref_y += 18
            self.line(576, 413, pos, 413, pos, ref_y)
            self.dot(pos, 315)
            self.dot(pos, 413)
        self.terminal(pos, ref_y, BLUE)
        self.text(pos, ref_y + 24, "VREF", size=13, color=BLUE)
        self.dot(neg, top)
        self.dot(pos, bottom)
        x_out, y_out = self._opamp(x_opamp, y_mid, "A1")
        self.line(x_out, y_out, 751, y_out)
        self.dot(751, y_out)
        self._filter(751, y_out, 985, force=True)

    def _voltage_differential(self):
        self._signal_port(150, 190, "V_IN−")
        self._signal_port(150, 288, "V_IN+")
        self._differential_core()

    def _isolated(self):
        y, tap = 226, 386
        self._signal_port(130, y, "VIN+")
        self._series(130, tap, y, "RH")
        self.line(tap, y, 540, y)
        self.resistor_v(tap, y, 389, "RL", side="left", sub=self._part("RL"))
        cap = self._number("cap_nf", 1.0)
        if cap > 0:
            self.capacitor(478, y, 389, "CF", sub=self._part("CF", f"{cap:g} nF"))
            self.dot(478, y)
            self.dot(478, 389)
        self.line(130, 389, 543, 389, 543, 275)
        self._signal_port(130, 389, "VIN−")
        self.dot(tap, y)
        self.dot(tap, 389)
        self.rect(543, 175, 769, 312, fill="white", outline="#55728e")
        self.line(648, 175, 648, 313, color="#7f98af", dash=(5, 5), width=1.2)
        self.text(596, 197, "UISO", size=16, bold=True)
        self.text(558, 224, "+", size=13, anchor="w")
        self.text(558, 275, "−", size=14, anchor="w")
        self.text(704, 198, "隔离侧输出", size=13, bold=True)
        self.text(648, 149, "隔离屏障", color=MUTED, size=12)
        self.line(769, 226, 973, 226)
        self._signal_port(973, 226, "V_ADC", output=True)
        self.line(695, 312, 695, 390)
        self.ground(695, 390, "AGND")
        self.line(733, 312, 733, 389, 815, 389)
        self._signal_port(815, 389, "VREF", output=True)

    def _shunt(self):
        y = 125
        self._signal_port(134, y, "I_IN")
        self.resistor_h(134, 491, y, "RSH", sub=self._part("RSH"))
        self._signal_port(491, y, "I_RET", output=True)
        self.line(208, y, 208, 242, 578, 242)
        self.dot(208, y)
        self.line(442, y, 442, 184)
        self.terminal(442, 184, BLUE)
        self.text(456, 184, "VREF", color=BLUE, size=13, anchor="w")
        self.dot(442, y)
        out, yy = self._opamp(578, 266, "A1", minus_first=False)
        self.line(578, 290, 522, 290, 522, 371)
        self.resistor_h(522, 738, 371, "RF", sub=self._part("RF"))
        self.resistor_h(357, 522, 371, "RG", sub=self._part("RG"))
        self._signal_port(357, 371, "VREF")
        self.line(out, yy, 738, yy, 738, 371)
        feedback_cap = self._number("feedback_cap_nf")
        if feedback_cap > 0:
            self._feedback_capacitor(522, 738, 371, 444, feedback_cap)
        else:
            self.dot(522, 371)
        self.dot(738, yy)
        self._filter(738, yy, 986, force=True)
        self.text(134, 447, "VREF 同时作为分流器低端和放大器参考", color=MUTED, size=12, anchor="w")

    def _current_differential(self):
        # In-line shunt with two independent Kelvin tap connections.
        start, end = 118, 430
        self._signal_port(start, 87, "I_IN")
        self.resistor_h(start, end, 87, "RSH", sub="", body=57)
        self._signal_port(end, 87, "I_RET", output=True)
        self.text((start + end) / 2, 115, self._part("RSH"), color=MUTED, size=12)
        self.line(195, 87, 195, 127, 112, 127, 112, 288, 175, 288)
        self.line(371, 87, 371, 140, 175, 140, 175, 190)
        self.dot(195, 87)
        self.dot(371, 87)
        self._differential_core(input_x=175)

    def _hall(self):
        left, right = 310, 577
        self.rect(left, 152, right, 327, fill="white", outline="#55728e")
        self.line(152, 181, 755, 181)
        self._signal_port(152, 181, "IP+")
        self._signal_port(755, 181, "IP−", output=True)
        self.line(left, 207, right, 207, color="#7f98af", dash=(5, 5), width=1.2)
        self.text(444, 235, "UHALL", size=17, bold=True)
        self.text(444, 277, "磁耦合电流传感器", size=13, color=MUTED)
        self.line(373, 327, 373, 403)
        self.terminal(373, 403, BLUE)
        self.text(373, 426, "VCC", size=13, color=BLUE)
        self.line(490, 327, 490, 397)
        self.ground(490, 397, "AGND")
        self._filter(right, 259, 982, force=True)

    def _dc_component(self):
        if self._kind == "current":
            self._current_differential()
        else:
            self._voltage_differential()
        self.text(1018, 460, "ADC 样本 → 整周期平均 → 直流分量",
                  size=14, bold=True, color=BLUE, anchor="e")

    def _test_contact(self, x, y0, y1, name):
        center = (y0 + y1) / 2
        self.line(x, y0, x, center - 19)
        self.line(x, center + 19, x, y1)
        self.line(x, center + 19, x + 13, center - 14, width=1.9)
        self.terminal(x, center + 19)
        self.terminal(x, center - 19)
        self.text(x + 22, center, name, size=13, bold=True, anchor="w")

    def _insulation(self):
        top, earth, bottom = 104, 250, 414
        self._signal_port(138, top, "DC+")
        self._signal_port(138, bottom, "DC−")
        self.line(138, top, 691, top)
        self.line(138, bottom, 518, bottom)
        self.line(250, earth, 681, earth)
        self.resistor_v(250, top, earth, "RISO+", sub=self._part("RISO+"), side="left")
        self.resistor_v(250, earth, bottom, "RISO−", sub=self._part("RISO−"), side="left")
        self.resistor_v(484, top, 190, "RT+", sub=self._part("RT+"), side="left")
        self._test_contact(484, 190, earth, "SW+")
        self._test_contact(484, earth, 320, "SW−")
        self.resistor_v(484, 320, bottom, "RT−", sub=self._part("RT−"), side="left")
        for x in (250, 484):
            for y in (top, earth, bottom):
                self.dot(x, y)
        self.ground(606, earth, "机壳 PE")
        self.dot(606, earth)
        self.line(691, top, 691, 179, 734, 179)
        self.line(681, earth, 734, earth)
        self.rect(734, 136, 939, 282, fill="white", outline=WIRE)
        self.text(836, 169, "UISO · 高阻读出", size=15, bold=True)
        self.text(836, 216, self._part("UISO"), size=13, color=MUTED)
        self.text(751, 180, "+", size=15)
        self.text(751, 250, "−", size=15)
        self.line(939, 216, 1009, 216)
        self._signal_port(1009, 216, "V_ADC", output=True)
        self.text(140, 466, "SW+ 与 SW− 互斥接入，两次读取同一 DC+ 对 PE 电压",
                  size=15, color=BLUE, anchor="w")

    def _pe(self):
        top, bottom = 210, 379
        self.source(173, top, bottom, "VTEST")
        self.text(180, bottom + 24, self._part("VTEST"), size=13, color=MUTED, anchor="w")
        self.resistor_h(173, 482, top, "RTEST", sub=self._part("RTEST"))
        self.resistor_v(482, top, bottom, "PE_PATH", sub=self._part("PE_PATH"), side="left")
        self.line(482, top, 969, top)
        self.line(173, bottom, 672, bottom)
        self.capacitor(672, top, bottom, "CPE", sub=self._part("CPE"))
        self.ground(672, bottom, "独立安装侧 PE")
        for x, y in ((482, top), (482, bottom), (672, top), (672, bottom)):
            self.dot(x, y)
        self.text(482, top - 32, "受检 Grid_PE", size=14, bold=True)
        self._signal_port(969, top, "V_ADC", output=True)
        self.text(133, 466, "隔离低压源经限流电阻注入，采样受检 PE 相对独立安装侧参考",
                  size=15, color=BLUE, anchor="w")

    def _residual(self):
        for y, label in ((171, "L 或 A"), (232, "N 或 B"), (293, "C（仅三相）")):
            self._signal_port(181, y, label)
            self.line(181, y, 502, y, dash=(7, 5) if y == 293 else ())
            self.terminal(502, y, BLUE)
        self.create_oval(*self._px((331, 136, 433, 330)), outline="#487c79",
                         width=max(2, self._scale * 4))
        self.text(382, 118, "RCM1", size=15, bold=True, color="#487c79")
        self.text(382, 351, self._part("RCM1"), size=13, color=MUTED)
        self.line(181, 407, 502, 407)
        self._signal_port(181, 407, "PE")
        self.terminal(502, 407, BLUE)
        self.line(433, 310, 575, 310, 575, 239, 627, 239)
        self.rect(627, 181, 762, 294, fill="white", outline=WIRE)
        self.text(694, 213, "剩余电流", size=15, bold=True)
        self.text(694, 255, "传感器输出", size=14)
        self._filter(762, 239, 973, force=True)
        self.text(133, 466, "所有有源导体共穿一芯，PE 从磁芯外通过",
                  size=15, color=BLUE, anchor="w")

    def _ntc(self):
        y, tap = 221, 517
        self._signal_port(168, y, "V_EXC")
        self.resistor_h(168, tap, y, "RPU", sub=self._part("RPU"))
        self.resistor_v(tap, y, 389, "RNTC", sub=self._part("RNTC"), side="left", temp=True)
        self.ground(tap, 389, "AGND")
        self.dot(tap, y)
        self._filter(tap, y, 970)

    def _pt100(self):
        x, t, b = 372, 228, 363
        self.terminal(x, 82, BLUE)
        self.text(x + 17, 82, "V_EXC", color=BLUE, size=13, anchor="w")
        self.line(x, 82, x, 113)
        self.circle(x, 140, 27)
        self.line(x, 122, x, 158, arrow=tk.LAST)
        self.text(x - 36, 134, "IEXC", size=13, bold=True, anchor="e")
        self.text(x - 36, 153, self._part("IEXC"), size=12, color=MUTED, anchor="e")
        count = min(4, max(2, round(self._number("wire_count", 4))))
        rlead = self._part("RLEAD")
        if count < 4:
            self.resistor_v(x, 167, t, "RLEAD+", sub=rlead, side="left")
        else:
            self.line(x, 167, x, t)
        self.resistor_v(x, t, b, "RRTD", sub=self._part("RRTD"), side="left", temp=True)
        if count < 4:
            self.resistor_v(x, b, 424, "RLEAD−", side="left")
        else:
            self.line(x, b, x, 424)
        self.ground(x, 424, "AGND")
        sense_pos = t if count == 4 else 167
        sense_neg = 424 if count == 2 else b
        self.line(x, sense_pos, 480, sense_pos, 480, 266, 548, 266)
        self.dot(x, sense_pos)
        self.line(x, sense_neg, 480, sense_neg, 480, 314, 548, 314)
        self.dot(x, sense_neg)
        self.rect(548, 222, 715, 356, fill="white", outline="#55728e")
        self.text(563, 266, "+", size=17)
        self.text(563, 314, "−", size=17)
        self.text(630, 252, "补偿接收" if count == 3 else "差分接收", size=14, bold=True)
        self.text(631, 295, f"{count} 线制校核", size=12, color=MUTED)
        self._filter(715, 289, 987, force=True)
        if count == 3:
            self.text(1048, 460, "三线接收器须实现引线补偿，模型按剩余失配计算",
                      size=12, anchor="e", color=MUTED)

    def _linear_temperature(self):
        self.rect(268, 170, 582, 335, fill="white", outline="#55728e")
        self.text(425, 215, "UTEMP", size=19, bold=True)
        self.text(425, 259, "线性电压输出温度传感器", size=14, color=MUTED)
        self.line(345, 170, 345, 117)
        self.terminal(345, 117, BLUE)
        self.text(345, 95, "VCC", size=13, color=BLUE)
        self.line(345, 335, 345, 377)
        self.ground(345, 377, "AGND")
        self._filter(582, 250, 978, force=True)
