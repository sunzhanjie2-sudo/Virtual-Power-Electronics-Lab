"""Map one sampled operating point to retained schematic highlights."""

from math import isfinite


ACTIVE = "#1472c8"
CURRENT = "#187565"


def _number(frame, key):
    value = frame.get(key)
    return float(value) if isinstance(value, (float, int)) and isfinite(value) else None


def active_components(frame, topology, battery_phases):
    """Identify ideal conducting branches without inferring dead time or diode sharing."""
    active = set()
    for phase in range(1, 5):
        state = _number(frame, f"bdc{phase}_state")
        if state in (1, -1):
            active.add(f"Q{2 * phase - (state == 1)}")
    for string in range(1, 3):
        state = _number(frame, f"pv{string}_state")
        switch, diode = ("Q1", "D1") if topology == "pv" else (f"QPV{string}", f"DPV{string}")
        if state == 1:
            active.add(switch)
        elif state == -1:
            active.add(diode)
    if topology.endswith("_three"):
        for phase, suffix in (("A", ""), ("B", "_b"), ("C", "_c")):
            state = _number(frame, "bridge_state" + suffix)
            if state in (1, -1):
                active.add(f"Q{phase}{1 if state == 1 else 2}")
            elif state == 0:
                active.update((f"Q{phase}3", f"Q{phase}4"))
    else:
        state = _number(frame, "bridge_state")
        heric = topology.endswith("_single") or topology == "heric"
        offset = 2 * battery_phases if topology == "pcs" else 0
        refs = {1: (1, 4), -1: (2, 3), 0: (5, 6) if heric else ()}
        prefix = "QH" if topology.endswith("_single") else "Q"
        active.update(f"{prefix}{offset + ref}" for ref in refs.get(state, ()))

    # The drawing shows the first physical module. Additional module traces remain available.
    for key, prefix in (("bus_bridge_v", "QBH"), ("battery_bridge_v", "QBL")):
        voltage = _number(frame, f"bdc1_{key}")
        if voltage:
            active.update(f"{prefix}{ref}" for ref in ((1, 4) if voltage > 0 else (2, 3)))
    for side, ref in (("upper", "QBAL_H"), ("lower", "QBAL_L")):
        if _number(frame, f"balance_{side}_gate") == 1:
            active.add(ref)
    return active


class TopologyPlayback:
    """Own overlay and component IDs for the current static drawing."""

    def __init__(self, canvas):
        self.canvas = canvas
        self.frame = {}
        self.reset_items()

    def reset_items(self):
        self.components = {}
        self.arrows = {}
        self.labels = {}
        self.active = set()
        self.presentations = {}

    def register_component(self, ref, items):
        canvas = self.canvas
        colored = []
        for item in items:
            option = "outline" if canvas.type(item) == "polygon" else "fill"
            colored.append((item, option, canvas.itemcget(item, option)))
        self.components[ref] = colored

    def register_current(self, key, x0, x1, y):
        canvas = self.canvas
        item = canvas.line(x0, y, x1, y, color=CURRENT, width=3.6, tags=("playback", f"playback:{key}"))
        canvas.itemconfigure(item, state="hidden", arrowshape=(5, 7, 3))
        self.arrows[item] = key

    def register_label(self, key, x, y, caption, unit="", choices=None, *, size=17):
        item = self.canvas.text(x, y, "·", size=size, color=ACTIVE, bold=True, anchor="w", tags=("playback",))
        self.canvas.itemconfigure(item, state="hidden")
        self.labels[item] = key, caption, unit, choices

    def show(self, frame):
        self.frame = frame or {}
        self.paint()

    def paint(self):
        canvas = self.canvas
        active = active_components(self.frame, canvas.topology, canvas._phase_count) & self.components.keys()
        for ref in active ^ self.active:
            for item, option, original in self.components[ref]:
                canvas.itemconfigure(item, **{option: ACTIVE if ref in active else original})
        self.active = active
        for item, key in self.arrows.items():
            reading = _number(self.frame, key)
            arrow = "" if reading is None or abs(reading) < 1e-5 else "last" if reading > 0 else "first"
            if self.presentations.get(item) != arrow:
                canvas.itemconfigure(item, state="normal" if arrow else "hidden", arrow=arrow or "none")
                self.presentations[item] = arrow
        for item, (key, caption, unit, choices) in self.labels.items():
            reading = _number(self.frame, key)
            if reading is None:
                text = ""
            elif choices is not None:
                name = choices.get(reading, "")
                text = f"{caption} {name}" if name else ""
            else:
                text = f"{caption} {reading:.4g} {unit}"
            if self.presentations.get(item) != text:
                canvas.itemconfigure(item, state="normal" if text else "hidden", text=text)
                self.presentations[item] = text
