"""PCS instruments. A tick is 100 µs. Native event times can use fractions of a tick."""

from dataclasses import dataclass, asdict
import csv
import math

import numpy as np

from .probes import domain
from .signal_catalog import MAX_LANES

# Tick counts in one of the ten horizontal divisions. 0 fits the entire file.
# Append to preserve the index stored by pelab-scope-1 configurations.
DIVS = (0, 1000, 500, 200, 100, 50, 20, 10, 5, 2, 1, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01)
STEPS = ("全程",) + tuple(f"{n / 10:g} ms/div" if n >= 10 else f"{n * 100:g} µs/div" for n in DIVS[1:])
NATIVE_START = DIVS.index(5)
LAST_COARSE = DIVS.index(1)
TRIGGERS = ("上升沿", "下降沿", "任一边沿", "进入窗口", "离开窗口", "高脉宽 ≥", "低脉宽 ≥")
TYPES = ("自动", "电压", "差分", "电流钳", "数字", "软件")
COLORS = ("#ffda58", "#42e1ec", "#ff88c5", "#8af0a7", "#b8a3ff", "#ffad73", "#68aaff", "#d3ed76")
LOGIC = (
    "kpre_cmd",
    "kpre",
    "bat_relay_cmd",
    "bat_relay",
    "dc_request",
    "dc_enabled",
    "grid_relay_cmd",
    "grid_relay",
    "ac_request",
    "ac_enabled",
    "trip",
    "fresh",
    "reset_n",
    "bms",
    "grid_good",
    "battery_input",
)


def bounds(stop, tick, index, pre=50):
    window = min(stop, DIVS[index] * 10 or stop)
    before = window * pre / 100
    if index < NATIVE_START:
        before = round(before)
        tick = round(tick)
    start = max(0, min(tick - before, stop - window))
    return start, start + window


def reference(key):
    # Only nodes with identical, explicit physical references may be subtracted.
    if key in ("bridge_v", "lcl_v", "rd_v", "inv_out_v"):
        return "INV_N"
    if key in ("cf_v", "l1_v", "l2_v"):
        # A two-terminal measurement is already a difference, not a shared ground.
        return {"cf_v": "Cf 与 Rd 连接点", "l1_v": "LCL 中点", "l2_v": "INV_L1"}[key]
    if key == "pin_ileak":
        return "辅核 AGND"
    if key.startswith("pin_"):
        return "主核 AGND"
    if key == "aux_v":
        return "辅源 GND"
    return domain(key, "dc_single")


def kind(trial, key):
    unit = trial.signals[key][1]
    if not unit and not key.startswith("watch"):
        return "数字"
    if unit == "V" and (reference(key) or key=="bus_ripple_v"):
        return "电压"
    if (key.startswith("bdc") and key.endswith("_a")) or key in (
        "bridge_a",
        "cf_a",
        "grid_a",
        "branch_a",
        "cap_a", "cap_rms", "pv1_diode_a", "pv2_diode_a",
        "ibat_total",
        "pre_a",
        "pv1_a",
        "pv2_a",
        "leak_input",
    ):
        return "电流钳"
    return "软件"


def is_step(trial, key):
    return (
        kind(trial, key) == "数字"
        or trial.signals[key][1] in ("计数", "码", "帧", "次", "序号")
        or key.endswith("_duty")
        or key.startswith(("hold_", "read_"))
        or key in ("cap_a","cap_rms","pv1_diode_a","pv2_diode_a","i_sample", "i_read", "v_read", "vbus_feedback", "stable", "grid_rms", "leak_ma")
    )


def lowpass(y, hz):
    # A causal RC, initialized with the first valid sample after a gap.
    alpha = -math.expm1(-2 * math.pi * hz / 10000)
    out = np.empty_like(y, dtype=float)
    state = math.nan
    for i, value in enumerate(y):
        state = state + alpha * (value - state) if math.isfinite(state) else value
        out[i] = state
    return out


@dataclass(frozen=True)
class Probe:
    key: str
    minus: str = ""
    invert: bool = False
    ac: bool = False
    bandwidth: float = 0.0
    gain: float = 1.0
    offset: float = 0.0
    scale: float = 0.0
    center: float = 0.0

    def check(self, tr):
        if self.key not in tr.signals:
            raise ValueError("工况没有记录这个信号。")
        if self.minus:
            r = reference(self.key)
            if (
                self.minus == self.key
                or self.minus not in tr.signals
                or not r
                or reference(self.minus) != r
                or tr.signals[self.minus][1] != "V"
                or tr.signals[self.key][1] != "V"
            ):
                raise ValueError("请选择同一参考点下两个不同的电压测点。")
        if any(
            not math.isfinite(v) or abs(v) > 1e9
            for v in (self.gain, self.offset, self.scale, self.center, self.bandwidth)
        ):
            raise ValueError("请使用绝对值不超过 10⁹ 的有限参数。")
        if not 0 < self.gain <= 1e6 or not 0 <= self.bandwidth < 5000 or self.scale < 0:
            raise ValueError("增益须在 0 到 10⁶ 之间且大于零，带宽须小于 5000 Hz，量程不能为负。")
        if self.scale and self.scale < 1e-9:
            raise ValueError("每格量程最小为 10⁻⁹。")
        if kind(tr, self.key) == "数字" and (
            self.ac or self.bandwidth or self.gain != 1 or self.offset
        ):
            raise ValueError("数字探头只支持反相。")
        return self

    def title(self, tr):
        name = tr.signals[self.key][0]
        if self.minus:
            name += " − " + tr.signals[self.minus][0]
        if self.invert:
            name = "反相 " + name
        return ("AC " if self.ac else "") + name

    @property
    def raw(self):
        return not (
            self.minus or self.invert or self.ac or self.bandwidth or self.gain != 1 or self.offset
        )

    def measure(self, tr):
        self.check(tr)
        y = tr.signals[self.key][2]
        if self.raw:
            return y
        if self.minus:
            y = y - tr.signals[self.minus][2]
        if self.invert:
            y = 1 - y if kind(tr, self.key) == "数字" else -y
        if self.ac:
            y = y - lowpass(y, 10.0)
        if self.bandwidth:
            y = lowpass(y, self.bandwidth)
        return y * self.gain + self.offset

    def reading(self, tr, y, tick):
        if self.raw:
            return tr.reading(self.key, tick)
        return f"{y[tick]:.5g} {tr.signals[self.key][1]}".rstrip() if np.isfinite(y[tick]) else "未就绪"


@dataclass(frozen=True)
class Trigger:
    source: str = "grid_relay_cmd"
    edge: str = "上升沿"
    level: float = 0.5
    pre: float = 70.0
    upper: float = 1.0
    width_ms: float = 1.0

    def __post_init__(self):
        if (
            self.edge not in TRIGGERS
            or not all(map(math.isfinite, [self.level, self.pre, self.upper, self.width_ms]))
            or not 0 <= self.pre <= 100
        ):
            raise ValueError("检查触发方式、阈值和预触发比例（0～100%）。")
        if "窗口" in self.edge and self.upper <= self.level:
            raise ValueError("上界必须高于下界。")
        if "脉宽" in self.edge and not 0 < self.width_ms <= 12000:
            raise ValueError("脉宽必须大于 0 且不超过 12000 ms。")

    def find(self, values, start=0, stride=1, *, ticks=None):
        """First qualifying recorded edge. Explicit times use the native event grid."""
        y = np.asarray(values)[::stride]
        left, right = y[:-1], y[1:]
        valid = np.isfinite(left) & np.isfinite(right)
        inside = y >= self.level
        if "窗口" in self.edge:
            inside &= y <= self.upper
        if self.edge in ("下降沿", "离开窗口", "低脉宽 ≥"):
            inside = ~inside
        cond = (inside[:-1] != inside[1:]) if self.edge == "任一边沿" else (~inside[:-1] & inside[1:])
        edges = np.flatnonzero(cond & valid) + 1
        if ticks is not None:
            ticks = np.asarray(ticks)[::stride]
            edges = edges[ticks[edges] >= start]
            if "脉宽" in self.edge:
                ends = np.flatnonzero(~inside | ~np.isfinite(y))
                limits = np.r_[ends, len(y) - 1][np.searchsorted(ends, edges)]
                fires = ticks[edges] + self.width_ms * 10
                hits = fires[(fires <= ticks[limits] + 1e-10) & np.isfinite(y[limits])]
                return float(hits[0]) if len(hits) else None
            return float(ticks[edges[0]]) if len(edges) else None
        edges = edges[edges * stride >= start]
        if not len(edges):
            return None
        if "脉宽" in self.edge:
            count = math.ceil(self.width_ms * 10 / stride - 1e-9)
            # Require an observed transition, then a contiguous valid level until
            # the threshold duration. A trailing invalid sample is not proof.
            end = np.flatnonzero(~inside | ~np.isfinite(y))
            limits = np.r_[end, len(y)][np.searchsorted(end, edges)]
            fired = edges[limits - edges >= count] + count
            edges = fired[(fired < len(y)) & np.isfinite(y[np.minimum(fired, len(y) - 1)])]
        return int(edges[0] * stride) if len(edges) else None


def stats(y, ticks, *, native=False, stepped=False):
    values = np.asarray(y)
    good = values[np.isfinite(values)]
    if not good.size:
        return {}
    lo, hi = float(good.min()), float(good.max())
    result = dict(
        low=lo,
        high=hi,
        mean=float(good.mean()),
        rms=float(np.sqrt(np.mean(good**2))),
        pp=hi - lo,
        samples=len(good),
    )
    if native:
        # An event grid is not a sampling clock. Integrate ramps for continuous
        # quantities and hold logic levels until the next transition.
        dt = np.diff(ticks)
        ok = (dt > 0) & np.isfinite(values[:-1]) & np.isfinite(values[1:])
        if ok.any():
            a = values[:-1][ok]
            b = a if stepped else values[1:][ok]
            weights = dt[ok] / dt[ok].sum()
            result.update(
                mean=float(weights @ ((a + b) * 0.5)),
                rms=float(np.sqrt(weights @ ((a * a + a * b + b * b) / 3))),
            )
    mid = (lo + hi) / 2
    edges = np.flatnonzero((values[:-1] < mid) & (values[1:] >= mid)) + 1
    if len(edges) >= 2 and good.size == len(values):
        times = np.asarray(ticks)[edges]
        if native and not stepped:
            frac = (mid - values[edges - 1]) / (values[edges] - values[edges - 1])
            times = times - (1 - frac) * (times - np.asarray(ticks)[edges - 1])
        result["hz"] = float(10000 * (len(edges) - 1) / (times[-1] - times[0]))
    return result


class Rack:
    """Physical CH slots stay fixed, including after a lead is unplugged."""

    def __init__(self):
        self.slots = [None] * MAX_LANES
        self.trial = None
        self.cache = {}
        self.stride = 1
        self.reference = {}

    def active(self):
        return [(n, p) for n, p in enumerate(self.slots) if p]

    def attach(self, trial):
        self.trial = trial
        self.cache.clear()
        for n, p in self.active():
            if p.key not in trial.signals or (p.minus and p.minus not in trial.signals):
                self.slots[n] = None

    def arrange(self, keys):
        self.slots = [Probe(key) for key in keys][:MAX_LANES]
        self.slots.extend([None] * (MAX_LANES - len(self.slots)))
        self.cache.clear()

    def connect(self, n, probe):
        if probe:
            probe.check(self.trial)
        self.slots[n] = probe
        self.cache.pop(n, None)

    def trace(self, n):
        p = self.slots[n]
        if not p:
            raise ValueError(f"CH{n + 1} 尚未接入信号。")
        if n not in self.cache or self.cache[n][0] != p:
            self.cache[n] = (p, p.measure(self.trial))
        return self.cache[n][1]

    def source(self, source):
        if source.startswith("CH") and source[2:].isdigit() and 1 <= int(source[2:]) <= len(self.slots):
            return self.trace(int(source[2:]) - 1)
        if source not in self.trial.signals:
            raise ValueError("当前试验没有该触发源。")
        return self.trial.signals[source][2]

    def save_ref(self):
        self.reference = {n: (p, self.trace(n).copy()) for n, p in self.active()}

    def setup(self, trigger, index, inputs, overlay=False):
        return dict(
            format="pelab-scope-1",
            slots=[asdict(p) if p else None for p in self.slots],
            trigger=asdict(trigger),
            timebase=index,
            digital=list(inputs),
            stride=self.stride,
            overlay=overlay,
        )

    def restore(self, data):
        """Validate the complete front panel before disturbing the current leads."""
        if not isinstance(data, dict) or data.get("format") != "pelab-scope-1":
            raise ValueError("请选择本实验室保存的示波器设置。")
        try:
            parts = data["slots"]
            if not isinstance(parts, list) or len(parts) != MAX_LANES:
                raise ValueError("需要八个通道的位置。")
            tests = Rack()
            tests.attach(self.trial)
            for i, d in enumerate(parts):
                if d is None:
                    continue
                p = Probe(**d)
                if (
                    not isinstance(p.key, str)
                    or not isinstance(p.minus, str)
                    or any(type(x) is not bool for x in (p.ac, p.invert))
                ):
                    raise ValueError("通道设置无效。")
                tests.connect(i, p)
            trig = Trigger(**data["trigger"])
            if not isinstance(trig.source, str):
                raise ValueError("触发源无效。")
            tests.source(trig.source)
            tb, di, step, overlay = (data[k] for k in ("timebase", "digital", "stride", "overlay"))
            if (
                type(tb) is not int
                or not 0 <= tb < len(DIVS)
                or type(step) is not int
                or step not in (1, 2, 5, 10)
                or type(overlay) is not bool
            ):
                raise ValueError("时基或采样率无效。")
            if (
                not isinstance(di, list)
                or len(di) != len(LOGIC)
                or len(set(di)) != len(LOGIC)
                or any(k not in self.trial.signals or kind(self.trial, k) != "数字" for k in di)
            ):
                raise ValueError("请核对当前试验支持的数字通道。")
        except (KeyError, TypeError, OverflowError) as e:
            raise ValueError("示波器配置内容不完整或格式有误。") from e
        self.slots = tests.slots
        self.stride = step
        self.cache.clear()
        return trig, tb, di.copy(), overlay

    def export(self, path, window=None):
        if not self.active():
            raise ValueError("请先接入信号。")
        tr = self.trial
        lo, hi = window if window else (0, tr.stop)
        ticks = np.arange(lo + (-lo) % self.stride, hi + 1, self.stride)
        names = ["时间 / ms"]
        values = [tr.a[ticks, 0]]
        for n, p in self.active():
            unit = tr.signals[p.key][1]
            names.append(
                f"CH{n + 1} {p.title(tr)}"
                + (f" / {unit}" if unit else "")
                + f" [{p.key}"
                + (f"-{p.minus}" if p.minus else "")
                + "]"
            )
            values.append(self.trace(n)[ticks])
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(names)
            writer.writerows(
                [[f"{v:.12g}" if np.isfinite(v) else "" for v in row] for row in zip(*values)]
            )
