"""Piecewise-linear differential HERIC bridge, finite DC link, LCL and IINV path."""

import math
from functools import lru_cache

import numpy as np

from .digital_control import PS, _Plant, _clock
from .current_chain import state_transition


def pulse_segments(start, end, compare, scale, load_edge, current, dead_ns):
    """Effective active/zero intervals. One correction of volt-seconds per full carrier."""
    ticks = end - start
    if compare == 0:
        return [(start, 0)]
    sign = 1 if compare > 0 else -1
    direction = (current > 0) - (current < 0)
    width = min(ticks, max(0, round(ticks * abs(compare) / scale - sign * direction * dead_ns * 1000)))
    if width == 0 or width == ticks:
        return [(start, sign if width else 0)]
    if load_edge == "period":
        at = start + (ticks - width) // 2
        pairs = [(start, 0), (at, sign), (at + width, 0)]
    else:
        pairs = [(start, sign), (start + width // 2, 0), (end - (width - width // 2), sign)]
    return list({t: level for t, level in pairs if t < end}.items())


class SwitchingPlant(_Plant):
    def __init__(self, values, front, h5_pct, env):
        self.env = env
        self.nominal = values["bus_v"]
        self.lg = env["grid_l_uh"] * 1e-6
        self.rg = env["grid_r_mohm"] * 0.001
        self.rpath = env["path_mohm"] * 0.001
        effective = {**values, "ac_l2_uh": values["ac_l2_uh"] + env["grid_l_uh"]}
        super().__init__(effective, front, h5_pct)
        l1 = values["ac_l1_uh"] * 1e-6
        l2 = effective["ac_l2_uh"] * 1e-6
        cap = values["bus_cap_uf"] * 1e-6
        rs, rc = env["source_mohm"] * 0.001, values["bus_esr_mohm"] * 0.001
        self.alpha = rs / (rs + rc) if rs else 0.0
        self.series_r = self.alpha * rc
        # Derive Vterminal from both KCL at the DC terminals and Vterminal = Vc + ESR*iC.
        # The final state is the constant upstream Thevenin voltage.
        base = np.pad(self.system, ((0, 1), (0, 1)))
        base[0, 0] -= self.rpath / l1
        base[2, 2] -= self.rg / l2
        self.matrices = {}
        for mode in (-1, 0, 1):
            m = base.copy()
            m[0, 3] = mode * self.alpha / l1
            m[0, -1] = mode * (1 - self.alpha) / l1
            m[0, 0] -= self.series_r * mode**2 / l1
            if rs:
                m[3, 0] = -self.alpha * mode / cap
                m[3, 3] = -1 / ((rs + rc) * cap)
                m[3, -1] = -m[3, 3]
            self.matrices[mode] = m
        self.state[3] = self.nominal
        self.state = np.append(self.state, self.nominal)
        self.pickoff = np.append(self.pickoff, 0.0)
        matrices = self.matrices
        self.transition = lru_cache(maxsize=4096)(
            lambda mode, dt: state_transition(matrices[mode], dt / PS)
        )
        self.mode = 0
        self.pending = []
        self.local = {k: [] for k in ("time_us", "state", "bridge_v", "bus_v", "bridge_a", "grid_a", "sensed_a")}
        self.final_start = round(5 * PS / values["grid_hz"])
        self.bus_min, self.bus_max = math.inf, -math.inf
        self.peak_a = 0.0
        self.full_peak_a = 0.0

    def observations(self, pwm, origin, duration, line):
        bounds = _clock(pwm, origin, round(duration * PS) + math.ceil(PS / pwm) + 2)
        self.carriers = dict(zip(bounds, bounds[1:]))
        self.carriers = {t: end for t, end in self.carriers.items() if t <= round(duration * PS)}
        self.trace_start = round(5.25 * PS / line)
        self.trace_end = self.trace_start + round(4 * PS / pwm)
        self.trace_ticks = {
            self.trace_start + round(k * (self.trace_end - self.trace_start) / 256) for k in range(257)
        }
        return self.carriers.keys() | self.trace_ticks

    def terminal(self):
        return float(
            self.alpha * self.state[3]
            + (1 - self.alpha) * self.nominal
            - self.series_r * self.mode * self.state[0]
        )

    def grid_voltage(self):
        # PCC on the converter side of the external grid impedance.
        di_dt = self.matrices[self.mode][2] @ self.state
        return float(super().grid_voltage() + self.rg * self.state[2] + self.lg * di_dt)

    def _observe(self, edge=False):
        self.full_peak_a = max(self.full_peak_a, abs(float(self.state[0])))
        if self.tick >= self.final_start:
            terminal = self.terminal()
            self.bus_min, self.bus_max = min(self.bus_min, terminal), max(self.bus_max, terminal)
            self.peak_a = max(self.peak_a, abs(float(self.state[0])))
        if self.trace_start <= self.tick <= self.trace_end and (edge or self.tick in self.trace_ticks):
            bus, current = self.terminal(), float(self.state[0])
            vals = (
                (self.tick - self.trace_start) / 1e6,
                self.mode,
                self.mode * bus - self.rpath * current,
                bus,
                current,
                float(self.state[2]),
                float(self.pickoff @ self.state),
            )
            # Preserve both sides of a voltage edge at the same physical timestamp.
            if not self.local["time_us"] or (vals[0], vals[1]) != (
                self.local["time_us"][-1],
                self.local["state"][-1],
            ):
                for col, val in zip(self.local.values(), vals):
                    col.append(val)

    def _segment(self, tick):
        if tick > self.tick:
            self.state = self.transition(self.mode, tick - self.tick) @ self.state
            self.tick = tick

    def _set_mode(self, mode):
        if self.mode != mode:
            self._observe(edge=True)
            self.mode = mode
            self._observe(edge=True)

    def advance(self, tick):
        while self.pending and self.pending[0][0] <= tick:
            edge, mode = self.pending.pop(0)
            self._segment(edge)
            self._set_mode(mode)
        self._segment(tick)
        self._observe()
        if not 0 < self.state[3] < 5 * self.nominal:
            raise ValueError("母线电容电压已超出正电压模型范围，请检查源阻抗、功率和控制工况。")

    def carrier(self, tick, compare, scale, edge):
        pulses = pulse_segments(
            tick, self.carriers[tick], compare, scale, edge, float(self.state[0]), self.env["dead_ns"]
        )
        self._set_mode(pulses[0][1])
        self.pending = pulses[1:]
