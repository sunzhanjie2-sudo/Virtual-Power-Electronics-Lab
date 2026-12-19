"""Small native LTspice sheet writer for generated power circuits."""
from __future__ import annotations

from .wiring import Placement


# Pin order and offsets of the stock LTspice symbols. Coordinates are on the
# native 16-unit wiring grid. A component is placed by its first electrical pin.
_PINS = {
    "res": ((16, 16), (16, 96)),
    "ind": ((16, 16), (16, 96)),
    "cap": ((16, 0), (16, 64)),
    "diode": ((16, 0), (16, 64)),
    "voltage": ((0, 16), (0, 96)),
    "bi": ((0, 0), (0, 80)),
    "bv": ((0, 16), (0, 96)),
    r"OpAmps\opamp2": ((-32, 80), (-32, 48), (0, 32), (0, 96), (32, 64)),
    "nmos": ((48, 0), (0, 80), (48, 96)),
    "nigbt": ((48, 0), (0, 80), (48, 96)),
    "sw": ((0, 16), (0, 96), (-48, 80), (-48, 32)),
}
_ROTATE = {
    "R0": lambda x, y: (x, y),
    "R90": lambda x, y: (-y, x),
    "R180": lambda x, y: (-x, -y),
    "R270": lambda x, y: (y, -x),
    "M0": lambda x, y: (-x, y),
}


class Sheet:
    """Route native symbols and intentional junctions, keeping separate named nets apart."""

    def __init__(self, left_margin=0):
        # Keep the electrical drawing on its local grid when reserving a legend column.
        self.left_margin = left_margin
        self.wires = set()
        self.flags = {}
        self.components = {}
        self.symbols = {}
        self.pins = set()
        self.notes = []
        self.graphics = []

    def part(self, symbol, name, value, at, rotation="R0", *, prefix=None, options="", hide_value=False):
        if name.casefold() in self.components:
            raise ValueError(f"仿真位号重复：{name}")
        offsets = [_ROTATE[rotation](*xy) for xy in _PINS[symbol]]
        x, y = at[0] - offsets[0][0], at[1] - offsets[0][1]
        pins = tuple((x + dx, y + dy) for dx, dy in offsets)
        self.pins.update(pins)
        lines = [f"SYMBOL {symbol} {x + self.left_margin} {y} {rotation}"]
        if len(pins) == 2 and rotation in ("R90", "R270"):
            pin_a, pin_b = _PINS[symbol]
            center = (pin_a[1] + pin_b[1]) // 2
            gap = 40 if rotation == "R270" else -40
            lines.append(f"WINDOW 0 {pin_a[0] + gap} {center} VCenter 1")
            if not hide_value:
                lines.append(f"WINDOW 3 {pin_a[0] - gap} {center} VCenter 1")
        if symbol in ("nmos", "nigbt") and rotation in ("R90", "R270"):
            lines.append("WINDOW 0 104 48 VCenter 1")
        if hide_value:
            lines.append("WINDOW 3 0 0 Invisible 2")
        if symbol in ("cap", "ind") and " Rser=" in value:
            value, resistance = value.split(" Rser=", 1)
            options = f"Rser={resistance} {options}".strip()
        lines.extend((f"SYMATTR InstName {name}", f"SYMATTR Value {value}"))
        if prefix:
            lines.append(f"SYMATTR Prefix {prefix}")
        if options:
            lines.append(f"SYMATTR SpiceLine {options}")
        self.components[name.casefold()] = lines
        self.symbols[name] = Placement(symbol, pins, value, options, prefix)
        return pins

    def wire(self, *points):
        for a, b in zip(points, points[1:]):
            if a == b:
                continue
            if a[0] != b[0] and a[1] != b[1]:
                raise ValueError("LTspice 导线须水平或垂直。")
            self.wires.add(tuple(sorted((a, b))))

    def flag(self, point, net):
        if point in self.flags and self.flags[point] != net:
            raise ValueError(f"仿真节点冲突：{self.flags[point]} / {net}")
        self.flags[point] = net

    def link(self, at, net, dx=0, dy=0):
        end = (at[0] + dx, at[1] + dy)
        self.wire(at, end)
        self.flag(end, net)

    def spine(self, x, ports):
        """Connect a group of power terminals with one continuous vertical rail."""
        if not ports:
            return
        for port in ports:
            self.wire(port, (x, port[1]))
        heights = [port[1] for port in ports]
        self.wire((x, min(heights)), (x, max(heights)))

    def span(self, symbol, name, value, start, end, *, options="", hide_value=False):
        """Center a two-terminal symbol between real wire endpoints."""
        x0, y0 = start
        x1, y1 = end
        horizontal = y0 == y1
        if not horizontal and x0 != x1:
            raise ValueError("仿真器件两端须水平或垂直对齐。")
        span = x1 - x0 if horizontal else y1 - y0
        length = _PINS[symbol][1][1] - _PINS[symbol][0][1]
        if abs(span) < length:
            raise ValueError(f"{name} 的器件间距过小。")
        lead = (abs(span) - length) // 32 * 16
        signed = lead if span > 0 else -lead
        position = (x0 + signed, y0) if horizontal else (x0, y0 + signed)
        rotation = ("R270" if span > 0 else "R90") if horizontal else ("R0" if span > 0 else "R180")
        a, b = self.part(symbol, name, value, position, rotation, options=options, hide_value=hide_value)
        self.wire(start, a)
        self.wire(b, end)

    def text(self, x, y, message, *, size=2, directive=False):
        normalized = message.replace("\r", "").replace("\n", r"\n")
        self.notes.append((x + self.left_margin, y, size, directive, normalized))

    def section(self, x, y, width, title, description=""):
        self.text(x, y, title, size=3)
        start = x + self.left_margin
        self.graphics.append(f"LINE Normal {start} {y + 34} {start + width} {y + 34}")
        if description:
            self.text(x, y + 48, description, size=1)

    def segments(self):
        points = self.pins | self.flags.keys() | {p for segment in self.wires for p in segment}
        segments = set()
        for a, b in self.wires:
            # LTspice needs an actual vertex at a T junction. Interior/interior
            # crossings have no vertex and stay electrically independent.
            split = sorted(p for p in points if a[0] <= p[0] <= b[0] and a[1] <= p[1] <= b[1])
            segments.update(zip(split, split[1:]))
        # Give unrelated crossings a small, electrically continuous wire hop.
        # T junctions have already been split and retain LTspice's junction dot.
        vertical = [(a[0], a[1], b[1]) for a, b in segments if a[0] == b[0]]
        routed = set()
        for a, b in segments:
            if a[1] != b[1]:
                routed.add((a, b))
                continue
            y = a[1]
            crossings = sorted(x for x, top, bottom in vertical
                               if a[0]+32 <= x <= b[0]-32 and top < y-16 and y < bottom)
            prev = a
            for x in crossings:
                if x-32 < prev[0] or any((xx, y-16) in points for xx in (x-16, x, x+16)):
                    continue
                hop = [(x-32,y), (x-16,y-16), (x+16,y-16), (x+32,y)]
                for p in hop:
                    if prev != p:
                        routed.add((prev,p))
                    prev = p
            if prev != b:
                routed.add((prev,b))
        return routed

    def render(self):
        segments = self.segments()
        points = self.pins | self.flags.keys() | {p for segment in segments for p in segment}
        margin = self.left_margin
        width = margin + max(880, max((x for x, _ in points), default=0) + 176)
        height = max(680, max((y for _, y in points), default=0) + 80,
                     max((y for _, y, *_ in self.notes), default=0) + 80)
        lines = ["Version 4", f"SHEET 1 {width} {height}"]
        lines.extend(f"WIRE {a[0] + margin} {a[1]} {b[0] + margin} {b[1]}" for a, b in sorted(segments))
        lines.extend(f"FLAG {x + margin} {y} {net}" for (x, y), net in self.flags.items())
        for attrs in self.components.values():
            lines.extend(attrs)
        lines.extend(self.graphics)
        lines.extend(f"TEXT {x} {y} Left {size} {'!' if directive else ';'}{content}"
                     for x, y, size, directive, content in self.notes)
        return "\n".join(lines) + "\n"
