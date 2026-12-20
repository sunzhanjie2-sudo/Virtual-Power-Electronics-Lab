"""Time-aligned event traces for the main scope. Horizontal coordinates are 100 µs ticks."""

from __future__ import annotations

import csv
import numpy as np

from . import switch_record
from .instruments import Probe, is_step, kind, lowpass


def sample(ticks, values, at, step):
    """Step signals are right-continuous. Never slope a logic edge or bridge transition."""
    if step:
        i = np.searchsorted(ticks, at, side="right") - 1
        return values[np.maximum(i, 0)]
    return np.interp(at, ticks, values)


def edges(ticks, lo, hi):
    i = np.searchsorted(ticks, lo + 1e-10, side="right")
    j = np.searchsorted(ticks, hi - 1e-10)
    return np.r_[lo, ticks[i:j], hi]


def measured(y, t, hz, seed, step):
    """One-pole response to an irregular sequence of linear ramps or held levels."""
    dx = np.diff(t) * (2 * np.pi * hz * 1.0e-4)
    k = -np.expm1(-dx)
    extra = np.zeros_like(k) if step else np.diff(y) * (1 - k / dx)
    result = np.empty_like(y)
    state = result[0] = seed if np.isfinite(seed) else y[0]
    for j, gain in enumerate(k):
        if np.isfinite(state) and np.isfinite(y[j + 1]):
            state += gain * (y[j] - state) + extra[j]
        else:
            state = y[j + 1]
        result[j + 1] = state
    return result


class Events:
    """One bounded cache shared by every probe, the trigger and both cursors."""

    def __init__(self, trial, record):
        self.trial = trial
        self.signals = record
        self.ticks = record["time_us"] / 100.0
        self.end = trial.stop if trial.stop - self.ticks[-1] <= 0.100001 else self.ticks[-1]
        self.marks = self.ticks[record["capture"] > 0]
        self._processed = {}

    @classmethod
    def load(cls, trial, center):
        return cls(trial, switch_record.read_window(trial, center, 80, scope=True))

    def covers(self, tr, lo, hi):
        return self.trial is tr and self.ticks[0] <= lo + 1.0e-10 and hi <= self.end + 1.0e-10

    def stepped(self, p):
        def held(key):
            return (
                key not in self.signals
                or key
                in (
                    "bridge_v",
                    "l1_v",
                    "i_sample",
                    "cap_a",
                    "net_bdc_a",
                    "net_inv_a",
                    "net_kcl_a",
                    "pv1_diode_a",
                    "pv2_diode_a",
                    "leak_count",
                    "grid_peak",
                    "bridge_peak",
                    "pv_peak",
                    "mppt1",
                    "mppt2",
                    "watch0",
                    "watch1",
                    "l1_rms",
                    "cf_rms",
                    "l2_rms",
                    "solar_dc_w",
                    "inv_dc_w",
                )
                or is_step(self.trial, key)
            )

        return not p.bandwidth and (held(p.key) or bool(p.minus and held(p.minus)))

    def _source(self, key):
        if key in self.signals:
            return self.signals[key]
        # Supervisor/relay records really do hold until the next tick.
        return self.trial.signals[key][2][np.floor(self.ticks + 1.0e-10).astype(int)]

    def trace(self, p):
        if p.raw:
            return self._source(p.key)
        if p in self._processed:
            return self._processed[p]
        y = self._source(p.key)
        if p.minus:
            y = y - self._source(p.minus)
        if p.invert:
            y = 1 - y if kind(self.trial, p.key) == "数字" else -y
        # Initialize filters from the pre-window history, then integrate the
        # actual event spacings. Gain and DC offset remain the last stages.
        if p.ac or p.bandwidth:
            first = int(round(self.ticks[0]))
            base = Probe(p.key, p.minus, p.invert).measure(self.trial)[: first + 1]
            held = self.stepped(Probe(p.key, p.minus))
            if p.ac:
                dc = lowpass(base, 10.0)
                y = y - measured(y, self.ticks, 10.0, dc[-1], held)
                base = base - dc
            if p.bandwidth:
                y = measured(y, self.ticks, p.bandwidth, lowpass(base, p.bandwidth)[-1], held)
        if len(self._processed) >= 20:
            self._processed.clear()
        self._processed[p] = y * p.gain + p.offset
        return self._processed[p]

    def window(self, probes, lo, hi):
        t = edges(self.ticks, lo, hi)
        traces = []
        for n, p in probes:
            values = sample(self.ticks, self.trace(p), t, self.stepped(p))
            if hi == self.trial.stop and hi > self.ticks[-1]:
                values[-1] = p.measure(self.trial)[-1]
            traces.append((n, p, values))
        return t, traces

    def period(self, tick, probes):
        """One complete timer cycle, referenced to the physical carrier zero."""
        tr = self.trial
        spec = tr.r["inputs"]
        if tr.frames is None or not len(tr.frames) or tick * 100 < tr.frames[0, 0]:
            return None
        keys = {p.key for _, p in probes}
        group = "inv"
        if not any(k.startswith("qh") for k in keys) and not keys.intersection(
            ("bridge_a", "grid_a", "bridge_v", "l1_v", "l2_v", "cf_a", "pin_iinv", "inv_active")
        ):
            if any(
                k.startswith(("bdc", "pv")) or k in ("branch_a", "pin_ibat", "ibat_total") for k in keys
            ):
                group = (
                    "bdc"
                    if any(
                        k.startswith("bdc") or k in ("branch_a", "pin_ibat", "ibat_total") for k in keys
                    )
                    else "pv"
                )
        top, phase = {
            "inv": ("inv_top", "ac_phase_deg"),
            "bdc": ("top", "bdc_phase1_deg"),
            "pv": ("pv_top", "pv1_phase_deg"),
        }[group]
        # If only one interleaved branch is shown, align with its own counter.
        # A group measurement uses a common reference to compare all phases.
        if group == "bdc":
            legs = {k[3] for k in keys if k.startswith("bdc") and k[3:4].isdigit()}
            if len(legs) == 1:
                phase = f"bdc_phase{next(iter(legs))}_deg"
        elif (
            group == "pv"
            and any(k.startswith("pv2") for k in keys)
            and not any(k.startswith("pv1") for k in keys)
        ):
            phase = "pv2_phase_deg"
        period = spec[top] / spec["timer_mhz"] / 100
        origin = (tr.frames[0, 0] + spec["gate_delay_us"]) / 100 - period * spec[phase] / 360
        a = origin + np.floor((tick - origin) / period + 1.0e-9) * period
        b = a + period
        if b > tr.stop + 1.0e-9:
            a, b = a - period, a
        if not self.covers(tr, a, b):
            return None
        return float(a), float(b)

    def peak_to_peak(self, p, a, b):
        y = self.trace(p)
        i, j = np.searchsorted(self.ticks, [a - 1.0e-10, b - 1.0e-10])
        if self.stepped(p):
            # Include the initial level, exclude the next cycle's first edge.
            v = np.r_[sample(self.ticks, y, a + 1.0e-10, True), y[i:j]]
        else:
            v = np.r_[sample(self.ticks, y, [a, b], False), y[i:j]]
        return np.ptp(v) if np.isfinite(v).all() else None

    def find(self, trigger, probe, start):
        return trigger.find(self.trace(probe), start, ticks=self.ticks)


def export(path, tr, ticks, traces, logic, marks):
    if not traces:
        raise ValueError("请先接入信号。")
    header = ["时间 / ms"]
    cols = [ticks / 10]
    for n, p, y in traces:
        unit = tr.signals[p.key][1]
        ident = f"D{n}" if logic else f"CH{n + 1}"
        name = p.key + (f"-{p.minus}" if p.minus else "")
        header.append(f"{ident} {p.title(tr)}" + (f" / {unit}" if unit else "") + f" [{name}]")
        cols.append(y)
    flags = np.zeros(len(ticks))
    for t in marks:
        j = np.searchsorted(ticks, t - 1.0e-10)
        if j < len(ticks) and abs(ticks[j] - t) < 1.0e-9:
            flags[j] = 1.0
    header.append("IINV 采样时刻 [capture]")
    with open(path, "w", newline="", encoding="utf-8-sig") as stream:
        out = csv.writer(stream)
        out.writerow(header)
        for row in zip(*cols, flags):
            out.writerow([f"{x:.15g}" if np.isfinite(x) else "" for x in row])
