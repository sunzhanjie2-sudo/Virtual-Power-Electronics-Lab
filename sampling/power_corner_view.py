"""Interactive battery operating map, with a circuit and waveform at the selected cell."""

from concurrent.futures import ThreadPoolExecutor
from queue import Empty, Queue
from threading import Event
import tkinter as tk
from tkinter import ttk

from . import power_corners as corners, theme
from .diagrams import ArchitectureCanvas
from .power_options import BATTERY_TOPOLOGIES, SWITCH_DEVICES, INTERLEAVING_MODES

WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pcs-corners")


def _scan(queue, stop, top, values, volts, powers):
    for power in powers:
        for volt in volts:
            if stop.is_set():
                return
            try:
                cell = corners.solve(top, values, volt, power)
            except (ValueError, ArithmeticError) as exc:
                cell = {"error": str(exc)}
            queue.put(((volt, power), cell))


class CornerView(ttk.Frame):
    def __init__(self, parent, editor):
        super().__init__(parent, padding=(7, 5))
        self.editor = editor
        self.stop = self.job = self.future = self.selected = self.point = None
        self.cells, self.volts, self.powers = {}, [], []
        self.started = False
        self.columnconfigure(0, weight=1)
        self.rowconfigure(4, weight=1)
        bar = ttk.Frame(self)
        bar.grid(sticky="ew")
        self.voltage = tk.StringVar(self)
        self.power = tk.StringVar(self)
        for col, (name, var) in enumerate(
            (("电池电压 / V", self.voltage), ("电池端功率 / kW", self.power))
        ):
            ttk.Label(bar, text=name).grid(row=0, column=2 * col, sticky="w", padx=(0, 4))
            ttk.Entry(bar, textvariable=var, width=14, font=theme.font(14)).grid(
                row=0, column=2 * col + 1, sticky="ew", padx=(0, 8)
            )
            bar.columnconfigure(2 * col + 1, weight=1)
            var.trace_add("write", lambda *_: self.invalidate())
        ttk.Button(bar, text="生成工况图", command=self.start, style="SystemPrimary.TButton").grid(
            row=0, column=4
        )
        controls = ttk.Frame(self)
        controls.grid(row=1, column=0, sticky="ew", pady=4)
        self.metric = tk.StringVar(self, corners.METRICS["ripple"][0])
        picker = ttk.Combobox(
            controls,
            textvariable=self.metric,
            values=[v[0] for v in corners.METRICS.values()],
            state="readonly",
            font=theme.font(14),
            width=17,
        )
        picker.pack(side="left")
        picker.bind("<<ComboboxSelected>>", lambda _e: self.draw())
        self.unit = ttk.Label(controls, text="A RMS", font=theme.font(12), foreground=theme.MUTED)
        self.unit.pack(side="left", padx=4)
        ttk.Button(controls, text="定位最差点", command=self.worst, style="SystemMini.TButton").pack(
            side="left", padx=4
        )
        self.status = tk.StringVar(self, "电池放电为正，充电为负。")
        ttk.Label(controls, textvariable=self.status, font=theme.font(12), wraplength=230).pack(
            side="left", padx=4
        )
        self.map = tk.Canvas(self, bg="white", height=135, highlightthickness=0, takefocus=True)
        self.map.grid(row=2, column=0, sticky="ew")
        self.map.bind("<Configure>", lambda _e: self.draw())
        self.map.bind("<Button-1>", self.click)
        for key, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, -1), ("Down", 0, 1)):
            self.map.bind("<" + key + ">", lambda _e, x=dx, y=dy: self.move(x, y))
        self.summary = ttk.Label(self, wraplength=550, justify="left", foreground="#214e6a")
        self.summary.grid(row=3, column=0, sticky="ew", pady=5)
        self.summary.bind("<Configure>", lambda e: self.summary.configure(wraplength=max(120, e.width - 3)))
        pane = ttk.Panedwindow(self, orient="horizontal")
        pane.grid(row=4, column=0, sticky="nsew")
        self.circuit = ArchitectureCanvas(pane, topology=editor.kind, flows=False, width=230, height=155)
        self.scope = tk.Canvas(pane, bg="white", highlightthickness=0, width=240, height=155)
        pane.add(self.circuit, weight=1)
        pane.add(self.scope, weight=1)
        self.scope.bind("<Configure>", lambda _e: self.plot())
        self.bounds = None

    def enter(self):
        if not self.started and self.editor._last_calc_values:
            self.started = True
            v = self.editor._last_calc_values
            self.voltage.set(", ".join(f"{v['low_v'] * k:.7g}" for k in (0.8, 1, 1.2)))
            kw = max(1.0, abs(v["power_w"]) / 1000)
            self.power.set(f"{-kw:g}, 0, {kw:g}")
            self.start()

    def cancel(self):
        if self.stop:
            self.stop.set()
        if self.job:
            self.after_cancel(self.job)
        if self.future:
            self.future.cancel()
        self.job = self.stop = self.future = None

    def invalidate(self):
        self.cancel()
        self.cells, self.volts, self.powers = {}, [], []
        self.selected = self.point = self.bounds = None
        self.status.set("参数已修改，请重新生成。")
        self.summary.configure(text="")
        self.circuit.show_playback(None)
        self.draw()
        self.plot()

    def start(self):
        self.invalidate()
        if not self.editor.commit():
            self.status.set("请先修正主功率输入。")
            return
        try:
            volts = corners.axis_values(self.voltage.get(), voltage=True)
            powers = sorted((1000 * v for v in corners.axis_values(self.power.get())), reverse=True)
            if any(abs(v) > 1e9 for v in powers):
                raise ValueError("电池端功率超出工程输入范围。")
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.volts, self.powers = volts, powers
        values = dict(self.editor._last_calc_values)
        self.map.configure(height=35 + max(3, len(powers)) * 30)
        self.circuit.set_battery_topology(BATTERY_TOPOLOGIES[int(values["battery_topology"])])
        self.circuit.set_switch_device(SWITCH_DEVICES[int(values["switch_device"])])
        self.circuit.set_interleaving(INTERLEAVING_MODES[int(values["bdc_interleave"])])
        self.circuit.set_phase_count(int(values["phases"]))
        self.circuit.set_balance_bridge(bool(values.get("balance_enabled", 0)))
        self.circuit.focus_power_stage("battery")
        self.stop, self.queue = Event(), Queue()
        self.future = WORKER.submit(_scan, self.queue, self.stop, self.editor.kind, values, volts, powers)
        self.selected = (min(volts, key=lambda x: abs(x - values["low_v"])), powers[0])
        self.poll()

    def poll(self):
        self.job = None
        changed = set()
        try:
            while True:
                key, cell = self.queue.get_nowait()
                self.cells[key] = cell
                changed.add(key)
        except Empty:
            pass
        if self.selected in changed or not self.cells:
            self.show_selection()
        if changed or not self.cells:
            self.draw()
        total = len(self.volts) * len(self.powers)
        self.status.set(f"{len(self.cells)}/{total} 点 · 放电为正 · ! 超限")
        if len(self.cells) < total:
            if self.future.done() and self.future.exception():
                self.status.set(str(self.future.exception()))
            else:
                self.job = self.after(65, self.poll)

    def key(self):
        return next(k for k, v in corners.METRICS.items() if v[0] == self.metric.get())

    def _known(self):
        key = self.key()
        return {p: r[key] for p, r in self.cells.items() if r.get(key) is not None}

    def worst(self):
        values = self._known()
        if values:
            self.select((min if self.key() == "charge" else max)(values, key=values.get))
            if self.key() == "charge":
                adverse = sum(r.get("charge_status") == "方向不符" for r in self.cells.values())
                self.status.set(f"{len(values)} 个已知余量 · 已选最低值" + (f" · {adverse} 点方向不符" if adverse else ""))
        else:
            self.status.set("当前指标暂无可排序的有效值。")

    def draw(self):
        self.map.delete("all")
        self.unit.configure(text=corners.METRICS[self.key()][1])
        if not self.volts or not self.powers:
            return
        w, h = self.map.winfo_width(), self.map.winfo_height()
        if w < 70 or h < 35:
            return
        l, top = 61, 26
        dx, dy = (w - l - 3) / len(self.volts), (h - top - 2) / len(self.powers)
        self.bounds = (l, top, dx, dy)
        vals = self._known()
        lo, hi = (min(vals.values()), max(vals.values())) if vals else (0, 0)
        metric = self.key()
        self.map.create_text(4, 13, text="kW / V", anchor="w", fill=theme.MUTED, font=theme.font(12))
        for j, v in enumerate(self.volts):
            self.map.create_text(l + (j + 0.5) * dx, 13, text=f"{v:g}", font=theme.font(12, True))
        for i, p in enumerate(self.powers):
            self.map.create_text(
                l - 6, top + (i + 0.5) * dy, text=f"{p / 1000:+g}", anchor="e", font=theme.font(13, True)
            )
            for j, v in enumerate(self.volts):
                coord = (v, p)
                val = vals.get(coord)
                cell = self.cells.get(coord, {})
                text = (
                    "待算"
                    if not cell
                    else "未求得"
                    if "error" in cell
                    else cell.get("charge_status", "待核")
                    if metric == "charge"
                    else "待核"
                )
                fill = "#f0f3f6"
                if text == "方向不符":
                    fill = "#f5dace"
                if val is not None:
                    level = 0.5 if hi == lo else (val - lo) / (hi - lo)
                    if metric == "charge":
                        level = 1 - level
                    fill = ("#e8f3f5", "#bfdfe0", "#92c5ca", "#68a9b3", "#42848f")[min(4, int(level * 5))]
                    text = f"{val:.4g}" + (" !" if cell["violations"] else "")
                x, y = l + j * dx, top + i * dy
                picked = coord == self.selected
                self.map.create_rectangle(
                    x + 1,
                    y + 1,
                    x + dx - 1,
                    y + dy - 1,
                    fill=fill,
                    outline=theme.BLUE if picked else "white",
                    width=3 if picked else 1,
                )
                self.map.create_text(
                    x + dx / 2,
                    y + dy / 2,
                    text=text,
                    fill="white" if fill == "#42848f" else theme.INK,
                    font=theme.font(12, picked),
                )

    def select(self, key):
        self.selected = key
        self.show_selection()
        self.draw()

    def click(self, e):
        if self.bounds:
            l, t, dx, dy = self.bounds
            j, i = int((e.x - l) // dx), int((e.y - t) // dy)
            if 0 <= j < len(self.volts) and 0 <= i < len(self.powers):
                self.map.focus_set()
                self.select((self.volts[j], self.powers[i]))

    def move(self, x, y):
        if self.selected:
            v, p = self.selected
            self.select(
                (
                    self.volts[max(0, min(len(self.volts) - 1, self.volts.index(v) + x))],
                    self.powers[max(0, min(len(self.powers) - 1, self.powers.index(p) + y))],
                )
            )
        return "break"

    def show_selection(self):
        row = self.cells.get(self.selected)
        self.point = row
        if not row or "error" in row:
            self.summary.configure(text=row["error"] if row else "所选工况正在计算。")
            self.circuit.show_playback(None)
        else:
            states = {
                "不适用": "仅适用于 DAB MOSFET",
                "无换流": "零功率待机",
                "方向不符": "换流电流方向不符",
                "待补参数": "须补两桥电荷和死区",
            }
            charge = (
                states.get(row["charge_status"], "待核")
                if row["charge"] is None
                else f"{row['charge']:.4g} nC"
            )
            loss = "待核" if row["device"] is None else f"{row['ref']} {row['device']:.4g} W/只"
            detail = f"{row['voltage']:g} V　电池端 {row['actual_w']:+.2f} W　PCC {row['pcc_w']:+.2f} W\n{row['capacitor']} {row['ripple']:.4g} A RMS　最大器件损耗 {loss}　换流余量 {charge}"
            if row["violations"]:
                detail += "\n! 所选工况超限　" + "、".join(row["violations"])
            self.summary.configure(text=detail)
            self.circuit.show_playback(row["frame"])
        self.plot()

    def plot(self):
        c = self.scope
        c.delete("all")
        r = self.point
        if not r or "error" in r:
            return
        w, h = c.winfo_width(), c.winfo_height()
        if w < 100 or h < 72:
            return
        traces = r["traces"]
        t = r["time_us"]
        if not traces or len(t) < 2:
            return
        l, right = 43, w - 8

        def x(time):
            return l + (right - l) * time / t[-1]

        for idx, (name, v) in enumerate(traces):
            height = (h - 21) / len(traces)
            y = idx * height
            lo, hi = min(v), max(v)
            span = max(1e-8, hi - lo)

            def py(val):
                return y + height - 3 - (val - lo) / span * max(3, height - 22)

            c.create_text(5, y + 1, text=name + " / A", anchor="nw", fill=theme.INK, font=theme.font(11))
            c.create_text(
                l - 3, y + 18, text=f"{hi:.3g}", anchor="e", font=theme.font(10), fill=theme.MUTED
            )
            c.create_text(
                l - 3, y + height - 3, text=f"{lo:.3g}", anchor="e", font=theme.font(10), fill=theme.MUTED
            )
            c.create_line(
                *[z for a, b in zip(t, v) for z in (x(a), py(b))],
                fill=("#176e79", "#416eaa", "#946634", "#824887")[idx % 4],
            )
        peak = x(t[r["peak"]])
        c.create_line(peak, 16, peak, h - 20, fill="#8e652f", dash=(3, 3))
        c.create_text(l, h - 3, text="0", anchor="sw", font=theme.font(11))
        c.create_text(right, h - 3, text=f"{t[-1]:.4g} µs", anchor="se", font=theme.font(11))
