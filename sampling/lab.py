"""Headless instrument API. All times at the public boundary are milliseconds."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass
import math


import numpy as np

from . import (
    __version__,
    dsp,
    power_model,
    project,
    prototype,
    scope_data,
    signal_catalog,
    switch_record,
)
from .bench_logic import Trial, supported
from .instruments import Probe, stats

# Deliberate allow-list: screen-only loss and datasheet fields do not drive the plant.
POWER = """power_w bus_v bus_cap_uf pv_power_w pv1_share_pct pv_low_v pv2_low_v
pv_fs_khz pv_l_uh pv_dcr_mohm pv_peak_i_limit pv_input_cap_uf pv_voc_ratio
low_v dc_i_limit dc_fs_khz dc_l_uh dc_dcr_mohm phases grid_v grid_hz grid_limit_a
ac_fs_khz ac_l1_uh ac_l2_uh ac_cf_uf ac_rd_ohm ac_copper_mohm""".split()
NETWORK_POWER = frozenset(
    """switch_device bus_esr_mohm mos_r_mohm dc_mos_r_mohm
pv_mos_r_mohm pv_input_esr_mohm pv_rectifier_v igbt_vce_v igbt_r_mohm
igbt_diode_v igbt_diode_mohm""".split()
)
ALIASES = {
    **signal_catalog.DRIVE_PINS,
    "Cdc.current": "cap_a",
    "Cdc.ripple": "bus_ripple_v",
    "VBUS": "bus_v",
    "L1": "bridge_a",
    "L2": "grid_a",
    **{f"LPV{i}": f"pv{i}_a" for i in (1, 2)},
    **{f"Ldc{i}": f"bdc{i}_a" for i in range(1, 5)},
}
ALIASES.update({k + ".gate": v for k, v in signal_catalog.DRIVE_PINS.items()})


def number(x, name):
    if type(x) not in (int, float, np.float64) or not math.isfinite(x):
        raise ValueError(f"{name} 需要有限数值。")
    return x


def parameters():
    result = {
        "power." + x["key"]: dict(
            label=x["label"] + ("（网络闭环）" if x["key"] in NETWORK_POWER else ""),
            unit=x["unit"],
            low=x["minimum"],
            high=x["maximum"],
        )
        for x in power_model.POWER_FIELDS["dc_single"]
        if x["key"] in POWER or x["key"] in NETWORK_POWER
    }
    for prefix, fields in (("dsp", dsp.FIELDS), ("trial", prototype.FIELDS)):
        for key, (label, u, _, low, high) in fields.items():
            result[prefix + "." + key] = dict(label=label, unit=u, low=low, high=high)
    return result


def resolve(tr, key):
    if not isinstance(key, str):
        raise ValueError("探头必须是信号键或器件位号。")
    key = ALIASES.get(key, key)
    if key not in tr.signals:
        raise ValueError(f"测点 {key} 在当前工程中不存在。请检查相数及信号目录。")
    return key


def describe(tr):
    entries = signal_catalog.entries(tr)
    signals = {}
    for k, (name, unit, _) in tr.signals.items():
        info = asdict(entries[k]) if k in entries else dict(name=name, unit=unit)
        info.pop("terms", None)
        info["aliases"] = [a for a, key in ALIASES.items() if key == k]
        signals[k] = info
    return dict(
        format="pcs-lab-catalog-v1",
        version=__version__,
        parameters=parameters(),
        signals=signals,
        actions=prototype.ACTIONS,
        scenarios={k: s[0] for k, s in prototype.SCENARIOS.items()},
        probes_per_window=32,
        native_max_ms=90,
        overview_step_ms=0.1,
    )


@dataclass
class Capture:
    trial: Trial
    ticks: np.ndarray
    traces: list
    marks: np.ndarray
    values: dict
    mode: str

    def export(self, path):
        scope_data.export(path, self.trial, self.ticks, self.traces, False, self.marks)

    def measure(self, key, stat):
        value = self.values[resolve(self.trial, key)].get(stat)
        if value is None:
            raise ValueError(f"{key} 无有效的 {stat} 读数。")
        return value


class Lab:
    """Own an isolated project copy. Changing an input invalidates the previous run."""

    def __init__(self, data):
        self.data = project.checked(deepcopy(data))
        if not supported(self.data):
            raise ValueError("双 DSP 实验要求直流耦合单相 HERIC 与同步 Buck/Boost。")
        raw = deepcopy(self.data.get(prototype.ROUTE, {"scenario": "dsp_run"}))
        raw.setdefault("dsp", {})
        self.cfg = prototype.normalize(raw)
        self.power = self.data["power"]["dc_single"]
        self.trial = None
        self.probes = []
        self.network_fields = set()

    @classmethod
    def open(cls, path):
        return cls(project.read(path))

    def set(self, key, value):
        if key not in parameters():
            raise ValueError(f"未开放的参数 {key}。请查询 parameters。")
        group, field = key.split(".")
        number(value, key)
        if group == "power":
            self.power.update(
                power_model.finite_values("dc_single", {**self.power, field: value})
            )
            if field in NETWORK_POWER:
                self.network_fields.add(field)
        else:
            cfg = deepcopy(self.cfg)
            (cfg["dsp"] if group == "dsp" else cfg)[field] = value
            self.cfg = prototype.normalize(cfg)
        self.trial = None
        return self

    def inject(self, ms, action):
        events = [*self.cfg["events"], dict(ms=ms, action=action)]
        self.cfg = prototype.normalize({**self.cfg, "events": events})
        self.trial = None
        return self

    def probe(self, *keys):
        if not 1 <= len(keys) <= 32:
            raise ValueError("每个窗口支持 1 至 32 路测点。")
        self.probes = list(keys)
        return self

    def run(
        self,
        scenario=None,
        *,
        duration_ms=None,
        events=None,
        source=None,
        compiler=None,
    ):
        self.trial = None
        cfg = deepcopy(self.cfg)
        if scenario is not None:
            cfg["scenario"] = scenario
        if duration_ms is not None:
            cfg["duration"] = duration_ms
        if events is not None:
            cfg["events"] = events
        cfg = prototype.normalize(cfg)
        if self.network_fields and not cfg["dsp"]["network_ns"]:
            raise ValueError(
                "器件参数试验需要网络闭环。请设置 dsp.network_ns 为 250 至 2000 ns。"
            )
        tr = Trial.solve(self.data, cfg, source=source, compiler=compiler)
        for k in self.probes:
            resolve(tr, k)
        self.data[prototype.ROUTE] = self.cfg = deepcopy(tr.cfg)
        self.trial = tr
        return self

    def _active(self):
        if self.trial is None:
            raise ValueError("请先运行试验。参数变化后需重新运行。")
        return self.trial

    def catalog(self):
        return describe(self._active())

    def capture(self, start_ms, end_ms, mode="native"):
        tr = self._active()
        lo, hi = number(start_ms, "start_ms") * 10, number(end_ms, "end_ms") * 10
        if not 0 <= lo < hi <= tr.stop or hi - lo < 1e-7:
            raise ValueError(f"测量窗口须在 0 至 {tr.stop / 10:g} ms 内且有正时长。")
        keys = [resolve(tr, k) for k in self.probes]
        if not keys or len(set(keys)) != len(keys):
            raise ValueError("请接入测点，且同一窗口中的信号不能重复。")
        probes = [(i, Probe(k)) for i, k in enumerate(keys)]
        if mode == "native":
            if hi - lo > 900 + 1e-8:
                raise ValueError("逐开关窗口最多 90 ms。长记录可用 overview 或分窗。")
            center = round((lo + hi) / 2)
            radius = math.ceil(max(center - lo, hi - center)) + 2
            e = scope_data.Events(
                tr, switch_record.read_window(tr, center, radius, scope=True)
            )
            if not e.covers(tr, lo, hi):
                raise ValueError("逐开关记录未覆盖请求的时间段。")
            t, ys = e.window(probes, lo, hi)
            marks = e.marks[(e.marks >= lo) & (e.marks <= hi)]
        elif mode == "overview":
            if any(abs(x - round(x)) > 1e-8 for x in (lo, hi)):
                raise ValueError("总览窗口须对齐 0.1 ms。")
            lo, hi = round(lo), round(hi)
            t = np.arange(lo, hi + 1, dtype=float)
            ys = [(n, p, tr.signals[p.key][2][lo : hi + 1]) for n, p in probes]
            marks = np.array([])
        else:
            raise ValueError("mode 仅支持 native 和 overview。")
        values = {}
        for _, p, y in ys:
            k = p.key
            stepped = mode == "native" and e.stepped(p)
            m = stats(y, t, native=mode == "native", stepped=stepped)
            if mode == "overview" and k == "cap_a":
                m.update(switch_record.capacitor_stats(tr, lo, hi))
            if not np.isfinite(y).all():
                m = {"samples": int(np.isfinite(y).sum()), "incomplete": True}
            if mode == "native" and k.endswith("_gate"):
                m["on_us"] = float(np.diff(t)[y[:-1] > 0.5].sum() * 100)
                m["rises"] = int(np.sum(np.diff(y) > 0.5))
            values[k] = dict(
                m,
                name=tr.signals[k][0],
                unit=tr.signals[k][1],
                stepped=stepped,
                source=(
                    "100us"
                    if mode == "overview"
                    else "events"
                    if k in e.signals
                    else "100us_hold"
                ),
            )
        return Capture(tr, t, ys, marks, values, mode)

    def measure(self, key, stat, start_ms, end_ms, mode="native"):
        original = self.probes
        try:
            return self.probe(key).capture(start_ms, end_ms, mode).measure(key, stat)
        finally:
            self.probes = original
