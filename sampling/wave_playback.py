"""Retained timeline controls for the synchronized topology and switching waveforms."""

from bisect import bisect_left, bisect_right
from math import isfinite
from time import monotonic
import tkinter as tk
from tkinter import ttk


_SPEEDS = {"0.25×": .25, "0.5×": .5, "1×": 1., "2×": 2., "4×": 4.}
_FRAME_MS = 40
_WINDOW_SECONDS_AT_1X = 8.


class WavePlayback(ttk.Frame):
    """Select a recorded sample and replay its window in slow motion."""

    def __init__(self, parent, on_frame):
        super().__init__(parent, style="SamplingCard.TFrame")
        self.on_frame = on_frame
        self.index = 0
        self.playing = False
        self._times = ()
        self._duration = 0.
        self._display_origin = 0.
        self._factor, self._unit = 1e6, "µs"
        self._job = None
        self._anchor_time = self._anchor_wall = 0.
        self._speed = 1.
        self._slider_value = tk.DoubleVar(self)
        self._time_text = tk.StringVar(self, "t —")
        self._readout = tk.StringVar(self)
        self.loop = tk.BooleanVar(self, True)
        self.speed_picker = ttk.Combobox(self, values=tuple(_SPEEDS), width=5, state="readonly",
                                         style="Sampling.TCombobox")
        self.speed_picker.set("1×")
        self.speed_picker.bind("<<ComboboxSelected>>", self._change_speed)
        self.slider = ttk.Scale(self, from_=0., to=1., variable=self._slider_value,
                                command=self._scrub, orient="horizontal")
        self.slider.grid(row=0, column=0, columnspan=6, sticky="ew")
        self.slider.bind("<Left>", lambda _event: self._keyboard_step(-1))
        self.slider.bind("<Right>", lambda _event: self._keyboard_step(1))

        self.previous_button = self._button("前一帧", 0, lambda: self.step(-1))
        self.play_button = self._button("播放", 1, self.toggle)
        self.next_button = self._button("后一帧", 2, lambda: self.step(1))
        self.speed_picker.grid(row=1, column=3, sticky="w", padx=(0, 5))
        ttk.Checkbutton(self, text="循环", variable=self.loop,
                        command=self._change_loop).grid(row=1, column=4, sticky="w")
        ttk.Label(self, textvariable=self._time_text, style="SamplingCard.TLabel",
                  anchor="e").grid(row=1, column=5, sticky="ew", padx=(4, 0))
        ttk.Label(self, textvariable=self._readout, style="SamplingCard.TLabel",
                  anchor="w", width=1).grid(row=2, column=0, columnspan=6, sticky="ew", pady=(3, 0))
        self.columnconfigure(5, weight=1)
        self._controls_enabled(False)
        self.bind("<Unmap>", self._on_hidden, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _button(self, title, column, action):
        button = ttk.Button(self, text=title, command=action, width=6, style="Sampling.TButton")
        button.grid(row=1, column=column, sticky="w", padx=(0, 5))
        return button

    def _controls_enabled(self, enabled):
        state = ["!disabled"] if enabled else ["disabled"]
        for widget in (self.slider, self.previous_button, self.play_button, self.next_button, self.speed_picker):
            widget.state(state)

    def set_window(self, time_s, index=None, *, unit=None, origin_s=None):
        """Use ordered sample positions, retaining one-to-one indices into the solved traces."""
        times = tuple(float(value) for value in time_s)
        if any(not isfinite(value) for value in times) or any(a > b for a, b in zip(times, times[1:])):
            raise ValueError("波形时间样本必须有限且按时间排序。")
        if unit not in (None, "ms", "µs"):
            raise ValueError("波形时间单位应为 ms 或 µs。")
        duration = times[-1] - times[0] if times else 0.
        if not isfinite(duration):
            raise ValueError("波形时窗超出数值范围。")
        self.pause()
        self._times = times
        self._duration = duration
        self._display_origin = (times[0] if times else 0.) if origin_s is None else origin_s
        self._unit = unit or ("µs" if self._duration < 1e-3 else "ms")
        self._factor = 1e6 if self._unit == "µs" else 1e3
        self.index = 0
        self._controls_enabled(len(times) > 1 and self._duration > 0.)
        self.set_readout("")
        if times:
            self._show(0 if index is None else index, force=True)
        else:
            self._slider_value.set(0.)
            self._time_text.set("t —")

    def set_readout(self, text):
        """Display values for the plotted signals at the current sample."""
        self._readout.set(text)

    def seek(self, index):
        """Pause and select a sample from a plot click or an external control."""
        self.pause()
        if self._times:
            self._show(index)

    def seek_time(self, time_s):
        """Pause at the sample nearest an absolute model time in seconds."""
        index = bisect_left(self._times, time_s)
        if 0 < index < len(self._times) and time_s - self._times[index - 1] <= self._times[index] - time_s:
            index -= 1
        self.seek(index)

    def step(self, delta):
        self.seek(self.index + delta)

    def _keyboard_step(self, delta):
        self.step(delta)
        return "break"

    def _show(self, index, *, force=False):
        index = max(0, min(round(index), len(self._times) - 1))
        elapsed = self._times[index] - self._times[0]
        self._slider_value.set(elapsed / self._duration if self._duration else 0.)
        if index != self.index or force:
            self.index = index
            self._time_text.set(f"t = {(self._times[index] - self._display_origin) * self._factor:.5g} {self._unit}")
            self.on_frame(index)

    def _scrub(self, fraction):
        if self._duration <= 0.:
            return
        target = self._times[0] + float(fraction) * self._duration
        self.seek_time(target)

    def play(self):
        if self.playing or self._duration <= 0.:
            return
        if self.index == len(self._times) - 1:
            self._show(0)
        self._anchor_time = self._times[self.index] - self._times[0]
        self._anchor_wall = monotonic()
        self.playing = True
        self.play_button.configure(text="暂停")
        self._job = self.after(_FRAME_MS, self._tick)

    def pause(self):
        if not self.playing:
            return
        self._stop()
        self.play_button.configure(text="播放")

    def toggle(self):
        if self.playing:
            self.pause()
        else:
            self.play()

    def _stop(self):
        self.playing = False
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None

    def _elapsed(self, now):
        return self._anchor_time + (now - self._anchor_wall) * (
            self._duration * self._speed / _WINDOW_SECONDS_AT_1X)

    def _change_speed(self, _event=None):
        if self.playing:
            now = monotonic()
            elapsed = self._elapsed(now)
            self._anchor_time = elapsed % self._duration if self.loop.get() else min(elapsed, self._duration)
            self._anchor_wall = now
        self._speed = _SPEEDS[self.speed_picker.get()]

    def _change_loop(self):
        if self.playing:
            now = monotonic()
            self._anchor_time = self._elapsed(now) % self._duration
            self._anchor_wall = now

    def _tick(self):
        self._job = None
        elapsed = self._elapsed(monotonic())
        if not self.loop.get() and elapsed >= self._duration:
            self._show(len(self._times) - 1)
            self.pause()
            return
        target = self._times[0] + elapsed % self._duration
        self._show(bisect_right(self._times, target) - 1)
        if self.playing:
            self._job = self.after(_FRAME_MS, self._tick)

    def _on_hidden(self, event):
        if event.widget is self:
            self.pause()

    def _on_destroy(self, event):
        if event.widget is self:
            self._stop()
