"""Time-aligned instrument display. The retained grid and traces are independent of the DUT cursor."""

import tkinter as tk
import numpy as np
from PIL import Image, ImageDraw, ImageTk
from . import theme, switch_record, scope_data
from .instruments import NATIVE_START, LAST_COARSE
from .prototype_probes import envelope
from .instruments import COLORS, DIVS, LOGIC, Probe, Rack, Trigger, bounds, is_step, kind

# Darker swatches are used for the light signal browser.
PALETTE = ("#936000", "#007779", "#b34175", "#126b48", "#6945ab", "#b14c13", "#155db2", "#718012")
BG = "#0b1625"
FAINT = "#99b1c9"
GRID = "#23364a"
WHITE = "#edf6ff"


class Scope(tk.Canvas):
    def __init__(self, parent, bench):
        super().__init__(parent, bg=BG, highlightthickness=0, height=180, width=360)
        self.bench = bench
        self.bounds = None
        self.lanes = []
        self.left = 150
        self.pending = self.photo = self.drag = self.drag_tick = self.rendered = None
        self.trigger = Trigger()
        self.hold = self.hit = self.waiting = self.b_tick = None
        self.logic = False
        self.inputs = list(LOGIC)
        self.overlay = False
        self.mode = "跟随"
        self.job = self.poll_id = self.loading_trial = self.buffer = self.load_error = None
        self.fraction = None
        self.native = False
        self.samples = []
        self.native_ref = {}
        self.bind("<Configure>", self.schedule)
        self.bind("<Button-1>", self.scrub)
        self.bind("<B1-Motion>", self.scrub)
        self.bind("<ButtonRelease-1>", self.flush_drag)
        self.bind("<MouseWheel>", self.wheel)
        self.bind("<Button-3>", self.options)
        self.bind("<Double-Button-1>", self.double)
        self.bind("<Destroy>", self.shutdown)
        for key, inc in [("Left", -1), ("Right", 1), ("Prior", -10), ("Next", 10)]:
            self.bind("<" + key + ">", lambda e, d=inc: self.step(d))

    @property
    def view(self):
        return self.hold or self.bench.rack

    @property
    def fine(self):
        tr = self.view.trial
        return tr is not None and "dsp" in tr.r and self.bench.zoom.current() >= NATIVE_START

    @property
    def tick(self):
        t = self.cursor if self.hold else self.view.trial.tick
        if self.fine:
            if self.fraction is not None and int(self.fraction) == t:
                return self.fraction
            return t
        return t - t % self.view.stride

    def change_zoom(self, index):
        if not self.view.trial or "dsp" not in self.view.trial.r:
            if index > LAST_COARSE:
                self.bench.app.status.set("微秒时基需要双 DSP 逐开关记录。当前工况只提供 100 µs 总览。")
                index = LAST_COARSE
        self.bench.zoom.current(index)
        self.load_error = None
        self.invalidate()

    def _poll(self):
        self.poll_id = None
        if not self.job.done():
            self.poll_id = self.after(12, self._poll)
            return
        f, self.job = self.job, None
        if self.loading_trial is self.view.trial:
            try:
                self.buffer = f.result()
            except Exception as exc:
                self.load_error = str(exc)
        self.loading_trial = None
        self.invalidate()

    def _load(self, tr, center):
        if self.job is None and self.load_error is None:
            self.loading_trial = tr
            self.job = self.bench.worker.submit(scope_data.Events.load, tr, center)
            self.poll_id = self.after(12, self._poll)
        self.delete("all")
        self.bounds = self.rendered = self.photo = None
        self.lanes = []
        self.samples = []
        msg = self.load_error or "正在读取逐开关记录…"
        self.text(
            self.winfo_width() / 2,
            self.winfo_height() / 2,
            msg,
            "#ffa294" if self.load_error else WHITE,
            14,
            anchor="center",
            width=max(180, self.winfo_width() - 30),
        )
        self.bench.lab.readout()

    def _probes(self):
        if self.logic:
            if not set(self.inputs).issubset(self.view.trial.signals):
                self.inputs = list(LOGIC)
            return [(i, Probe(key)) for i, key in enumerate(self.inputs)]
        return self.view.active()

    def is_stepped(self, p):
        if self.native:
            return self.buffer.stepped(p)
        return is_step(self.view.trial, p.key)

    def value_at(self, p, y, t):
        if self.ticks[0] - 1e-9 <= t <= self.ticks[-1] + 1e-9:
            return scope_data.sample(self.ticks, y, t, self.is_stepped(p))
        if self.native and self.buffer.covers(self.view.trial, t, t):
            return scope_data.sample(self.buffer.ticks, self.buffer.trace(p), t, self.is_stepped(p))
        if not self.native and 0 <= t <= self.view.trial.stop:
            return p.measure(self.view.trial)[int(round(t))]
        return np.nan

    def window_export(self, path):
        if not self.bounds or self.pending is not None or not self.samples:
            raise ValueError("请等待示波器完成读取并接入信号。")
        if self.native:
            scope_data.export(
                path, self.view.trial, self.ticks, self.samples, self.logic, self.buffer.marks
            )
        elif self.logic:
            from .signal_catalog import export_csv

            export_csv(path, self.view.trial, self.inputs, window=self.bounds, stride=self.view.stride)
        else:
            self.view.export(path, self.bounds)

    def save_reference(self, clear=False):
        self.native_ref = {}
        rack = self.bench.rack
        if clear:
            rack.reference.clear()
        else:
            self.view.save_ref()
            rack.reference = self.view.reference
            if self.native and self.bounds and not self.logic:
                self.native_ref = {n: (p, self.ticks.copy(), y.copy()) for n, p, y in self.samples}
        self.invalidate()

    def shutdown(self, _=None):
        if self.poll_id is not None:
            self.after_cancel(self.poll_id)
            self.poll_id = None
        if self.job is not None:
            self.job.cancel()
            self.job = self.loading_trial = None
        self.load_error = None
        if not self.hold or _ is not None:
            self.fraction = None
            self.buffer = None
        if self.drag is not None:
            self.after_cancel(self.drag)
            self.drag = self.drag_tick = None
        if self.pending is not None:
            self.after_cancel(self.pending)
            self.pending = None

    def schedule(self, _=None):
        if self.pending is None:
            self.pending = self.after_idle(self.draw)

    def x(self, tick):
        return self.left + (tick - self.bounds[0]) * self.scale

    def time(self, x):
        if self.native:
            t = min(self.bounds[1], max(self.bounds[0], (x - self.left) / self.scale + self.bounds[0]))
            # Snap only for nearby points. Between them use a held level or
            # a linear segment of the solved analog trajectory.
            i = min(len(self.ticks) - 1, np.searchsorted(self.ticks, t))
            if i > 0 and t - self.ticks[i - 1] < self.ticks[i] - t:
                i -= 1
            return float(self.ticks[i] if abs(self.ticks[i] - t) * self.scale <= 4 else t)
        d = self.view.stride
        return (
            round(
                min(self.bounds[1], max(self.bounds[0], (x - self.left) / self.scale + self.bounds[0]))
                / d
            )
            * d
        )

    def text(self, x, y, t, fg=FAINT, size=12, bold=False, anchor="w", **kw):
        return self.create_text(
            x, y, text=t, fill=fg, font=theme.font(int(size), bold), anchor=anchor, **kw
        )

    def invalidate(self):
        self.rendered = None
        self.schedule()

    def follow(self):
        if self.hold:
            self.fraction = None
        self.hold = self.hit = self.waiting = self.b_tick = None
        self.mode = "跟随"
        self.invalidate()

    def freeze(self, at=None):
        live = self.bench.rack
        if live.trial is None:
            return
        # Keep one record by reference. No copy of the plant, firmware or ADC frames.
        self.hold = Rack()
        self.hold.attach(live.trial)
        self.hold.slots = live.slots.copy()
        self.hold.cache = live.cache.copy()
        self.hold.stride = live.stride
        self.cursor = live.trial.tick if at is None else int(at)
        if at is not None:
            self.fraction = float(at) if self.fine else None
            self.b_tick = None
        self.waiting = None
        self.hit = at
        self.mode = "保持" if at is None else "已触发"
        if at is None and self.bounds:
            self.refresh()
        else:
            self.invalidate()

    def single(self, *, arm=False):
        b = self.bench
        if not b.trial:
            return
        trig = self.trigger
        if not arm and not b.timer and self.fine and self.view.trial is b.trial:
            if not self.native or self.pending is not None or not self.bounds:
                b.app.status.set("请等逐开关记录就绪后再触发。")
                return
            src = trig.source
            if src.startswith("CH") and src[2:].isdigit() and 1 <= int(src[2:]) <= len(self.view.slots):
                probe = self.view.slots[int(src[2:]) - 1]
            else:
                probe = Probe(src)
            if probe and probe.key in self.buffer.signals:
                start = self.hit + 1.0e-8 if self.hit is not None else self.tick
                hit = self.buffer.find(trig, probe, start)
                if hit is None:
                    hit = self.buffer.find(trig, probe, 0)
                if hit is None:
                    b.app.status.set("附近的逐开关记录中未找到目标边沿。移动 A 或调整触发条件后再试。")
                else:
                    self.freeze(hit)
                return
        if not arm and self.hit is not None and self.hold.trial is b.trial:
            start = int(self.hit) + 1
        else:
            start = 0 if arm or not b.timer else b.trial.tick
        try:
            hit = trig.find(b.rack.source(trig.source), start, b.rack.stride)
        except ValueError as e:
            b.app.status.set(str(e))
            return
        if hit is None and start and not b.timer and not arm:
            hit = trig.find(b.rack.source(trig.source), 0, b.rack.stride)
        self.follow()
        if arm or b.timer:
            self.waiting = (b.trial, hit, start)
            self.mode = "等待触发"
            if arm:
                b.run()
        elif hit is not None:
            self.freeze(hit)
        else:
            self.mode = "未触发"
            b.app.status.set("整段记录中未找到符合条件的边沿。请核对触发源、电平与方向。")

    def update_record(self):
        # A live stimulus replaces the solved record at its event time. Keep
        # the original arming point so injected faults can still be captured.
        if self.waiting:
            start = self.waiting[2]
            rack = self.bench.rack
            try:
                hit = self.trigger.find(rack.source(self.trigger.source), start, rack.stride)
            except ValueError:
                self.follow()
            else:
                self.waiting = (rack.trial, hit, start)
                self.mode = "等待触发"

    def advance(self):
        if self.waiting:
            tr, hit, _ = self.waiting
            current = self.bench.trial
            if current is not tr:
                self.follow()
            if self.waiting and hit is not None:
                end = bounds(tr.stop, hit, self.bench.zoom.current(), self.trigger.pre)[1]
                if current.tick >= end:
                    self.freeze(hit)
                elif current.tick >= hit:
                    self.mode = "采集后段"
            elif self.waiting and current.tick >= current.stop:
                self.mode = "未触发"
                self.waiting = None
                self.invalidate()
        self.refresh()

    def seek(self, tick, *, running=False):
        tr = self.view.trial
        if tr is None:
            return
        t = min(tr.stop, max(0, tick))
        self.fraction = float(t) if self.fine else None
        index = int(t) if self.fine else round(t)
        if self.hold:
            self.cursor = index
            self.refresh()
        else:
            if not running:
                self.bench.pause()
            self.bench.seek(index)

    def step(self, delta):
        if not self.view.trial:
            return
        if self.native and self.buffer and self.bounds:
            t = self.buffer.ticks
            i = np.searchsorted(t, self.tick + 1e-9 if delta > 0 else self.tick - 1e-9)
            i += delta - 1 if delta > 0 else delta
            if 0 <= i < len(t):
                self.seek(float(t[i]))
            else:
                self.seek(self.tick + delta * 0.02)
        else:
            self.seek(self.tick + delta * self.view.stride)

    def playback(self, elapsed, speed):
        # One window per wall second at 1x so the edges remain visible.
        if self.fine and not self.hold and not self.waiting:
            if self.bounds is not None and self.native:
                step = elapsed * speed * DIVS[self.bench.zoom.current()] * 10
                self.seek(self.tick + step, running=True)
            return True
        return False

    def scrub(self, e):
        if not self.bounds:
            return
        if e.type == tk.EventType.ButtonPress:
            self.focus_set()
        if e.x < self.left:
            if e.type == tk.EventType.ButtonPress:
                for n, _, _, _, _, top, bot, *_ in self.lanes:
                    if top - 3 <= e.y <= bot + 3:
                        if self.logic:
                            self.bench.lab.digital_input(n, e)
                        else:
                            self.bench.lab.probe_dialog(n)
                        break
            return
        if e.state & 1:
            self.b_tick = min(self.time(e.x), self.view.trial.stop)
            self.refresh()
            return
        self.drag_tick = self.time(e.x)
        if e.type == tk.EventType.ButtonPress:
            self.flush_drag()
        elif self.drag is None:
            self.drag = self.after(15, self.flush_drag)

    def flush_drag(self, _=None):
        if self.drag is not None:
            self.after_cancel(self.drag)
            self.drag = None
        tick, self.drag_tick = self.drag_tick, None
        if tick is not None and self.view.trial and tick != self.tick:
            self.seek(tick)

    def double(self, e):
        if self.bounds and e.x >= self.left:
            self.seek(self.time(e.x))
            if "dsp" in self.view.trial.r:
                self.bench.set_zoom(0 if self.fine else DIVS.index(0.2))
            else:
                self.bench.set_zoom(0 if self.bench.zoom.current() else 5)
        return "break"

    def wheel(self, e):
        if self.view.trial:
            if not self.hold:
                self.bench.pause()
            index = self.bench.zoom.current() + (1 if e.delta > 0 else -1)
            self.bench.set_zoom(min(len(DIVS) - 1, max(0, index)))
        return "break"

    def options(self, e):
        if not self.bounds:
            return
        if e.x >= self.left:
            self.b_tick = self.time(e.x)
            self.refresh()
        elif not self.logic:
            for n, _, _, _, _, top, bot, *_ in self.lanes:
                if top - 3 <= e.y <= bot + 3:
                    self.bench.lab.disconnect(n)
                    break

    def channels(self):
        if self.logic:
            tr = self.view.trial
            if not set(self.inputs).issubset(tr.signals):
                self.inputs = list(LOGIC)
            return [(n, Probe(k), tr.signals[k][2]) for n, k in enumerate(self.inputs)]
        return [(n, p, self.view.trace(n)) for n, p in self.view.active()]

    def draw(self):
        if self.pending is not None:
            self.after_cancel(self.pending)
            self.pending = None
        b, rack = self.bench, self.view
        tr = rack.trial
        w, h = self.winfo_width(), self.winfo_height()
        font = min(b.app.font_size, 18 if w >= 680 else 15 if w >= 520 else 13)
        self.left = min(int(w * 0.37), max(137, font * 11 + 5))
        if w < 250 or h < 84 or tr is None:
            self.delete("all")
            self.bounds = self.rendered = self.photo = None
            self.lanes = []
            if tr is None:
                self.text(w / 2, h / 2, "正在准备 C 仿真记录…", anchor="center", size=15)
            return
        was_native = self.native
        self.native = self.fine
        index = b.zoom.current()
        if not self.native:
            index = min(index, LAST_COARSE)
            if b.zoom.current() != index:
                b.zoom.current(index)
        center = self.hit if self.hit is not None else self.tick
        lo, hi = bounds(tr.stop, center, index, self.trigger.pre if self.hit is not None else 50)
        if self.tick < lo or self.tick > hi:
            lo, hi = bounds(tr.stop, self.tick, index)
        d = 1 if self.native else rack.stride
        if not self.native:
            lo, hi = round(lo), round(hi)
        if self.native and self.waiting:
            self.delete("all")
            self.bounds = self.rendered = self.photo = None
            self.lanes = []
            self.samples = []
            self.text(w / 2, h / 2, "正在等待触发并采集后段…", WHITE, 14, anchor="center")
            b.lab.readout()
            return
        if self.native and (self.buffer is None or not self.buffer.covers(tr, lo, hi)):
            self._load(tr, (lo + hi) / 2)
            return
        stamp = (
            id(tr),
            w,
            h,
            font,
            lo,
            hi,
            tuple(rack.slots),
            d,
            self.hit,
            self.logic,
            self.overlay,
            self.native,
            tuple(self.inputs),
        )
        if self.rendered == stamp:
            self.refresh()
            return
        self.rendered = stamp
        self.delete("all")
        self.lanes = []
        self.bounds = lo, hi
        left = self.left
        pw, ph = w - left - 11, h - 31
        self.scale = pw / (hi - lo)
        self.create_rectangle(0, 0, left, h, fill="#101f31", outline="")
        photo_id = self.create_image(left, 4, anchor="nw")
        image = Image.new("RGB", (2 * pw + 2, 2 * ph + 2), BG)
        pen = ImageDraw.Draw(image)
        for i in range(11):
            x = pw * i / 10
            pen.line((x * 2, 0, x * 2, ph * 2), fill=GRID if i != 5 else "#364961", width=2)
            if i % (1 if pw > 820 else 2 if pw > 350 else 5) == 0:
                self.text(
                    left + x,
                    h - 13,
                    f"{(hi - lo) * i * 10:g}" if self.native else f"{(lo + (hi - lo) * i / 10) / 10:g}",
                    size=min(font - 1, 13),
                    anchor="e" if i == 10 else "w" if not i else "center",
                )
        self.text(10, h - 13, "相对 / µs" if self.native else "时间  /  ms", size=min(font - 1, 13))
        self.pps = []
        self.last_period = None
        if self.native:
            ticks, channels = self.buffer.window(self._probes(), lo, hi)
            for mark in self.buffer.marks:
                if lo <= mark <= hi:
                    x = (mark - lo) * self.scale * 2
                    for j in range(0, 2 * ph, 15):
                        pen.line((x, j, x, j + 5), fill="#a28bda", width=2)
                    pen.polygon((x - 7, 0, x + 7, 0, x, 10), fill="#c2a6ff")
            self.text(left - 6, h - 13, "▾ IINV", "#c2a6ff", 12, True, "e")
        else:
            ticks = np.arange(lo + (-lo) % d, hi + 1, d)
            channels = [(n, p, y[ticks]) for n, p, y in self.channels()]
        self.ticks = ticks
        self.samples = channels
        if (self.native or was_native) and not self.hold:
            b.circuit.sync()
            b.jacks.sync()
            b.sources.sync()
        overlay = self.overlay and not self.logic
        lane = ph / max(len(channels), 1)
        if not channels:
            self.text((w + left) / 2, h / 2 - 12, "从 CH 拖动探头到电路", WHITE, 14, True, "center")
            self.text((w + left) / 2, h / 2 + 16, "或按 Ctrl+L 选择信号", FAINT, 13, False, "center")
        has_peaks = False
        for i, (n, p, y) in enumerate(channels):
            color = COLORS[n % 8]
            key = p.key
            valid = np.isfinite(y)
            low, high = (float(np.nanmin(y)), float(np.nanmax(y))) if valid.any() else (0.0, 1.0)
            bands = None
            if (
                not self.native
                and tr.peaks is not None
                and p.raw
                and d == 1
                and (not self.logic or key in switch_record.GATES)
                and key in switch_record.ENVELOPE
                and hi > lo
            ):
                bands = tr.peaks[lo:hi, :, switch_record.ENVELOPE.index(key)]
                low, high = min(low, bands[:, 0].min()), max(high, bands[:, 1].max())
                has_peaks = True
            ref = b.rack.reference.get(n)
            match = ref and not self.logic and ref[0].key == key and ref[0].minus == p.minus
            if self.native:
                ref = self.native_ref.get(n)
                match = ref and not self.logic and ref[0] == p
            if match:
                if self.native:
                    prior = scope_data.sample(ref[1], ref[2], ticks, self.is_stepped(p))
                    prior[(ticks < ref[1][0]) | (ticks > ref[1][-1])] = np.nan
                else:
                    old = ref[1]
                    prior = old[ticks[ticks < len(old)]]
                if np.isfinite(prior).any():
                    low = min(low, float(np.nanmin(prior)))
                    high = max(high, float(np.nanmax(prior)))
            logic = kind(tr, key) == "数字"
            if logic:
                low, high = -0.15, 1.15
            elif p.scale:
                low, high = p.center - 2 * p.scale, p.center + 2 * p.scale
            elif key == "cap_rms" and p.raw:
                low, high = 0., max(.1,high*1.12)
            elif high - low < 1e-11:
                pad = max(0.01, abs(low) * 0.05)
                low, high = low - pad, high + pad
            else:
                pad = (high - low) * 0.12
                low, high = low - pad, high + pad
            y0 = 4 + i * lane
            top, bot = y0 + 2, y0 + lane - 2
            a, z = (7, h - 29) if overlay else (top, bot)
            self.create_line(0, y0, left, y0, fill=GRID)
            self.create_line(3, top, 3, bot, width=3, fill=color)
            short = p.title(tr).split("（")[0]
            if self.logic and key.endswith("_gate"):
                short = short.split(" ")[0]
            if short.startswith("Watch ") and "firmware_sha256" not in tr.cfg:
                short = "给定 · W0" if key == "watch0" else "误差 · W1"
            ident = f"D{n}" if self.logic else f"{n + 1}"
            small = min(font, max(10, int(lane * 0.37)))
            if lane >= 42:
                pp_line = self.native and key!="cap_rms" and not logic and not overlay and lane >= 72
                title = self.text(
                    11,
                    y0 + lane * (0.21 if pp_line else 0.29),
                    ident + "  " + short,
                    WHITE,
                    small - 1,
                    True,
                )
                while len(short) > 2 and self.bbox(title)[2] > left - 2:
                    short = short.rstrip("…")[:-1]
                    self.itemconfigure(title, text=ident + "  " + short + "…")
                value = self.text(11, y0 + lane * (0.51 if pp_line else 0.71), "", color, small, True)
                if pp_line:
                    item = self.text(11, y0 + lane * 0.81, "", "#91b6cb", min(13, small - 1))
                    self.pps.append((item, p))
                elif lane >= 68 and not logic:
                    per = (high - low) / 4
                    self.text(left - 6, y0 + lane * 0.71, f"{per:.3g}/格", FAINT, 11, False, "e")
            else:
                px = max(9, min(font - 2, int(lane * 0.7)))
                if not p.minus:
                    short = {
                        "bridge_a": "L1 逆变",
                        "grid_a": "L2 并网",
                        "cf_a": "Cf 支路",
                        "bridge_v": "桥端电压",
                        "grid_inst_w": "网端功率",
                        "grid_v": "电网电压",
                        "lcl_v": "中点电压",
                        "inv_out_v": "滤波输出",
                        "cf_v": "Cf 电压",
                        "rd_v": "Rd 电压",
                    }.get(key, short)
                if not self.logic and len(short) > 7:
                    short = short[:6] + "…"
                item = self.text(9, y0 + lane / 2, ident + " " + short, WHITE, px)
                # Reserve room for signed readings even on eight stacked channels.
                width = max(24, left - 16 - int((1.9 if logic else 6.7) * px))
                while len(short) > 1 and self.bbox(item)[2] - self.bbox(item)[0] > width:
                    short = short.rstrip("…")[:-1]
                    self.itemconfigure(item, text=ident + " " + short + "…")
                value = self.text(left - 6, y0 + lane / 2, "", color, px, True, "e")
            if not overlay or i == 0:
                for j in range(5):
                    yp = 2 * (a + (z - a) * j / 4 - 4)
                    pen.line((0, yp, 2 * pw, yp), fill="#344960" if j in (0, 4) else "#192a3e", width=1)
            if low < 0 < high and not logic:
                yy = 2 * ((z - 4) + low * (z - a) / (high - low))
                pen.line((0, yy, 2 * pw, yy), fill="#405169", width=1)

            def trace(data, ink, thickness, stepped):
                ranges = np.flatnonzero(np.diff(np.r_[False, np.isfinite(data), False]))
                for start, end in zip(ranges[::2], ranges[1::2]):
                    if stepped and (self.native or end - start <= 5000 or logic and key != "debug_pin"):
                        changes = np.flatnonzero(np.diff(data[start:end])) + start + 1
                        xx = np.r_[start, np.repeat(changes, 2), end - 1]
                        ii = xx.copy()
                        ii[1:-1:2] -= 1
                    else:
                        ii = start + envelope(data[start:end], pw)
                        xx = ii
                    xp = (ticks[xx] - lo) * self.scale * 2
                    yp = 2 * ((z - 4) - np.clip((data[ii] - low) / (high - low), 0, 1) * (z - a))
                    if end - start == 1:
                        pen.ellipse((xp[0] - 3, yp[0] - 3, xp[0] + 3, yp[0] + 3), fill=ink)
                    else:
                        pen.line(np.column_stack((xp, yp)).ravel().tolist(), fill=ink, width=thickness)

            if bands is not None:
                # Preserve substep range without inventing a PWM edge between display samples.
                lefts = np.linspace(0, len(bands), min(len(bands), pw) + 1, dtype=int)
                start = lefts[:-1]
                lower = np.minimum.reduceat(bands[:, 0], start)
                upper = np.maximum.reduceat(bands[:, 1], start)
                xs = np.repeat(lefts * self.scale * 2, 2)[1:-1]
                yy = np.r_[np.repeat(lower, 2), np.repeat(upper[::-1], 2)]
                yy = 2 * (z - 4 - np.clip((yy - low) / (high - low), 0, 1) * (z - a))
                shade = tuple(
                    int(int(color[j : j + 2], 16) * 0.43 + k) for j, k in ((1, 7), (3, 13), (5, 22))
                )
                pen.polygon(np.column_stack((np.r_[xs, xs[::-1]], yy)).ravel().tolist(), fill=shade)
                if key == "bridge_v" or key in switch_record.GATES:
                    for xx, y_edge in ((xs, yy[: len(xs)]), (xs[::-1], yy[len(xs) :])):
                        pen.line(np.column_stack((xx, y_edge)).ravel().tolist(), fill=color, width=2)
            stepped = self.is_stepped(p)
            if match:
                trace(prior, "#96a3b5", 2, stepped)
            if bands is None or (key != "bridge_v" and key not in switch_record.GATES):
                trace(y, color, 3, stepped)
            if p.scale and valid.any() and (np.nanmin(y) < low or np.nanmax(y) > high):
                self.text(left - 8, top + 8, "↕", "#ff896e", 13, True, "e")
            self.lanes.append((n, p, y, value, color, top, bot, a, z, low, high))
        if has_peaks:
            self.text(left - 7, h - 13, "峰谷带", "#6ad6c7", min(13, font - 2), False, "e")
        self.photo = ImageTk.PhotoImage(
            image.resize((pw + 1, ph + 1), Image.Resampling.BOX), master=self
        )
        self.itemconfigure(photo_id, image=self.photo)
        if self.hit is not None and lo <= self.hit <= hi:
            x = self.x(self.hit)
            self.create_line(x, 2, x, h - 25, fill="#ffb24c", dash=(4, 4), width=2)
            self.create_polygon(x - 6, 1, x + 6, 1, x, 10, fill="#ffb24c")
        self.cycle_lines = [
            self.create_line(0, 0, 0, 0, fill="#4ebda9", dash=(3, 6), state="hidden") for _ in range(2)
        ]
        self.future_mask = self.create_rectangle(0, 0, 0, 0, fill=BG, outline="", state="hidden")
        self.cursor_line = self.create_line(0, 0, 0, h - 25, fill="#f1f6ff", dash=(5, 2))
        self.mark_b = self.create_line(0, 0, 0, h - 25, fill="#ff9abd", dash=(4, 2))
        self.dots = [self.create_oval(0, 0, 0, 0, outline=BG, fill=r[4]) for r in self.lanes]
        self.readouts = [None] * len(self.lanes)
        self.refresh()

    def _period(self, t, lo, hi):
        if not self.native or self.logic or self.overlay:
            return
        probes = [(n, p) for n, p, _ in self.samples]
        span = self.buffer.period(t, probes)
        if span == self.last_period:
            return
        self.last_period = span
        for item in self.cycle_lines:
            self.itemconfigure(item, state="hidden")
        if span:
            for item, at in zip(self.cycle_lines, span):
                if lo <= at <= hi:
                    x = self.x(at)
                    self.coords(item, x, 4, x, self.winfo_height() - 26)
                    self.itemconfigure(item, state="normal")
        for item, p in self.pps:
            pp = self.buffer.peak_to_peak(p, *span) if span else None
            unit = self.view.trial.signals[p.key][1]
            text = f"1T 峰峰值  {pp:.4g} {unit}" if pp is not None else ""
            self.itemconfigure(item, text=text)

    def refresh(self):
        b = self.bench
        tr = self.view.trial
        if tr is None or not self.bounds or self.pending is not None:
            return
        t = self.tick
        lo, hi = self.bounds
        if not lo <= t <= hi:
            self.schedule()
            return
        self._period(t, lo, hi)
        x = self.x(t)
        if b.timer is not None and not self.hold:
            self.coords(self.future_mask, x, 4, self.winfo_width(), self.winfo_height() - 26)
            self.itemconfigure(self.future_mask, state="normal")
        else:
            self.itemconfigure(self.future_mask, state="hidden")
        self.coords(self.cursor_line, x, 1, x, self.winfo_height() - 26)
        bx = self.x(self.b_tick) if self.b_tick is not None and lo <= self.b_tick <= hi else -10
        self.coords(self.mark_b, bx, 1, bx, self.winfo_height() - 26)
        for i, (n, p, ys, item, color, _, _, a, z, low, high) in enumerate(self.lanes):
            v = self.value_at(p, ys, t)
            reading = (
                tr.format_value(p.key, v, round(t))
                if p.raw
                else f"{v:.5g} {tr.signals[p.key][1]}".rstrip()
                if np.isfinite(v)
                else "未就绪"
            )
            if reading != self.readouts[i]:
                self.readouts[i] = reading
                self.itemconfigure(item, text=reading)
            if np.isfinite(v):
                y = z - max(0, min(1, (v - low) / (high - low))) * (z - a)
                self.coords(self.dots[i], x - 3.4, y - 3.4, x + 3.4, y + 3.4)
            else:
                self.coords(self.dots[i], -6, -6, -6, -6)
        b.lab.readout()
