"""Electrical probe semantics shared by the system diagram, power study and F5."""

from dataclasses import dataclass
import math
from .topology_playback import active_components

COLORS = {"V": "#0561c5", "A": "#00836e", "W": "#a96010", "状态": "#8c4eae"}
# The fast study supplies switching data. These extra points only exist on F5.
SLOW = {
    "pre_a",
    "bat_relay",
    "grid_relay",
    "pv_w",
    "bdc_w",
    "grid_w",
    "dc_enabled",
    "ac_enabled",
    "aux_v",
    "bms",
    "ibat_total",
    "vbus_feedback",
    "kpre",
    "battery_input",
    "grid_rms",
}


@dataclass(frozen=True)
class Spot:
    key: str
    name: str
    unit: str
    x: float
    y: float
    start: tuple
    end: tuple
    marker: bool

    def distance(self, x, y):
        ax, ay = self.start
        bx, by = self.end
        dx, dy = bx - ax, by - ay
        k = min(1.0, max(0.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy or 1)))
        return math.hypot(x - ax - k * dx, y - ay - k * dy)


def domain(key, topology, values=None):
    """Only subtract measurements referred to the same physical node."""
    if key.startswith("grid_v"):
        return "三相电网虚拟中性点" if topology.endswith("_three") else "电网 N"
    if key.startswith("bridge_v"):
        return "M" if topology.endswith("_three") else "另一桥臂"
    if key == "balance_switch_v" or key == "upper_bus_v":
        return "M"
    if key == "battery_input_v" and values is not None and not values.get("battery_topology", 0):
        return "DC−"
    if key in ("bus_v", "lower_bus_v", "pv1_input_v", "pv2_input_v"):
        return "DC−"
    if key.startswith(("pv", "bdc")) and key.endswith("_switch_v"):
        return "DC−"
    return None


def _wave(label, unit, group, values):
    return dict(label=label, unit=unit, group=group, values=values)


def derived(key, series, topology, values):
    """Calculate only what was requested. No synthetic time base or substituted channel."""
    if key in series:
        return series[key]
    if key.startswith("diff:"):
        _, a, b = key.split(":")
        if (
            not domain(a, topology, values)
            or domain(a, topology, values) != domain(b, topology, values)
            or a == b
        ):
            return None
        t1, t2 = (derived(k, series, topology, values) for k in (a, b))
        if not t1 or not t2 or len(t1["values"]) != len(t2["values"]):
            return None
        return _wave(
            f"{t1['label']} − {t2['label']}",
            "V",
            t1["group"],
            [v - w for v, w in zip(t1["values"], t2["values"])],
        )
    if key.startswith("gate:"):
        ref = key[5:]
        phases = int(values.get("phases", 1))
        # Match the ideal conduction paths used for the existing animation, including
        # zero states and the two polarities of an isolated full bridge.
        for source, trace in series.items():
            if not (
                source.startswith(("bdc", "pv", "bridge_state", "balance_"))
                and ("_state" in source or source.endswith(("_bridge_v", "_gate")))
            ):
                continue
            if source.startswith("pv") and source.endswith("_gate"):
                continue
            outcomes = {
                state: int(ref in active_components({source: state}, topology, phases))
                for state in (-1, 0, 1, 2)
            }
            if any(outcomes.values()):

                def bit(value):
                    if source.endswith("_bridge_v"):
                        value = int(value > 0) - int(value < 0)
                    return outcomes.get(value, 0)

                wave = _wave(ref + " 理想导通状态", "状态", trace["group"], [bit(v) for v in trace["values"]])
                wave["levels"] = {0: "关断", 1: "导通"}
                return wave
    if key.startswith("cf_a"):
        suffix = key[4:]
        one, two = series.get("bridge_a" + suffix), series.get("grid_a" + suffix)
        if one and two:
            phase = suffix[-1].upper() if suffix else ("A" if topology.endswith("_three") else "")
            return _wave(
                f"Cf{phase} 支路电流（L1 − L2）",
                "A",
                "grid",
                [a - b for a, b in zip(one["values"], two["values"])],
            )
    if key in ("pv1_input_v", "pv2_input_v", "battery_input_v") and "bus_v" in series:
        if key == "battery_input_v":
            if "battery_terminal_a" not in series:
                return None
            value = values.get("low_v")
            label, group = "电池端电压（恒压源）", "battery"
        else:
            if key[:3] + "_inductor_a" not in series:
                return None
            value = values.get("pv_low_v", values.get("low_v"))
            if key.startswith("pv2"):
                value = values.get("pv2_low_v") or value
            label, group = key[:3].upper() + " 输入（固定工作点）", "pv"
        if value is not None:
            return _wave(label, "V", group, [value] * len(series["bus_v"]["values"]))
    return None


class ProbeLayer:
    """Store geometry in schematic units. Pan and zoom never change the selected net."""

    def __init__(self, canvas):
        self.c = canvas
        self.enabled = False
        self.callback = None
        self.read = None
        self.available = None
        self.selected = set()
        self.positive = None
        self.sites = []
        self.hovered = None
        self.modifiers = 0

    def setup(self, callback, *, read=None, available=None, enabled=True):
        self.callback = callback
        self.read = read
        self.available = available
        self.enable(enabled)

    def enable(self, on):
        self.enabled = on
        self.positive = None
        self.hide_tip()
        self.paint()

    def reset(self):
        self.sites.clear()
        self.hovered = None

    def add(self, key, name, x, y, unit="V", *, start=None, end=None, marker=True):
        self.sites.append(Spot(key, name, unit, x, y, start or (x, y), end or (x, y), marker))

    def span(self, key, name, x0, y0, x1, y1, unit="V", *, at=None, marker=True):
        x, y = at or ((x0 + x1) / 2, (y0 + y1) / 2)
        self.add(key, name, x, y, unit, start=(x0, y0), end=(x1, y1), marker=marker)

    def valid(self, s):
        if self.available is not None:
            return s.key in self.available
        return s.key not in SLOW

    def hit(self, x, y):
        if not self.enabled or self.callback is None:
            return None
        c = self.c
        scale = c._scale
        wx, wy = (x - c._offset_x) / scale, (y - c._offset_y) / scale
        best = None
        score = 9.5
        for s in self.sites:
            if not self.valid(s):
                continue
            dx = (s.x - wx) * scale
            dy = (s.y - wy) * scale
            d = math.hypot(dx, dy)
            if d < 7:
                dist = d * 0.35
            else:
                dist = s.distance(wx, wy) * scale + 3
            if dist < score:
                best, score = s, dist
        return best

    def paint(self):
        c = self.c
        c.delete("probes")
        if not self.enabled:
            return
        for s in self.sites:
            if not s.marker or not self.valid(s):
                continue
            active = s.key in self.selected or s.key == self.positive
            if s.key.startswith("gate:") and not active and c._scale < 0.65:
                continue
            x, y = c._px((s.x, s.y))
            color = COLORS[s.unit]
            r = max(3.2, min(5.5, 6 * c._scale))
            tags = ("probes", "probe:" + s.key)
            if active:
                c.create_oval(
                    x - r - 4, y - r - 4, x + r + 4, y + r + 4, outline="#ed8713", width=2, tags=tags
                )
            style = dict(outline=color, fill=color if active else "#ffffff", width=1.8, tags=tags)
            if s.unit == "A":
                c.create_polygon(x - r - 1, y, x, y - r - 1, x + r + 1, y, x, y + r + 1, **style)
            elif s.unit == "V":
                c.create_oval(x - r, y - r, x + r, y + r, **style)
            else:
                c.create_rectangle(x - r, y - r, x + r, y + r, **style)
        c.tag_raise("probe_tip")

    def hide_tip(self):
        if self.hovered is not None:
            self.c.delete("probe_tip")
            self.hovered = None

    def hover(self, x, y):
        s = self.hit(x, y)
        if not s:
            self.hide_tip()
            return
        c = self.c
        c._set_cursor("crosshair")
        msg = s.name
        if self.read:
            value = self.read(s.key)
            if value:
                msg += "　" + value
        desc = (s.key, msg)
        if self.hovered == desc:
            return
        c.delete("probe_tip")
        self.hovered = desc
        tag = "probe_tip"
        item = c.create_text(
            0, 0, anchor="nw", text=msg, fill="white", font=("Microsoft YaHei UI", -13, "bold"), tags=tag
        )
        a, b, d, e = c.bbox(item)
        back = c.create_rectangle(a - 8, b - 4, d + 8, e + 4, fill="#153650", outline="", tags=tag)
        c.tag_lower(back, item)
        c.move(tag, max(10, min(c.winfo_width() - (d - a) - 12, x + 14)), y - 37 if y > 43 else y + 16)

    def click(self, key):
        self.hide_tip()
        if self.callback:
            self.callback(key, bool(self.modifiers & 1), bool(self.modifiers & 4))
