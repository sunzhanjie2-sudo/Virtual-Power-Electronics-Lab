"""One immutable simulation result and one cursor for the desktop and the F5 inspector."""

from bisect import bisect_left, bisect_right
from copy import deepcopy
from dataclasses import dataclass

import numpy as np

from . import prototype as vp, dsp
from .prototype_probes import channels, RELAYS, relay_edges

S = vp.S
GROUPS = {
    "双 DSP 故障与光照": tuple(dsp.ACTIONS),
    "光伏模拟器": ("pv_off", "pv_on"),
    "电池与启动": ("supply_only", "on", "off", "start", "stop", "reset", "derate", "restore"),
    "电网与保护": ("grid_loss", "grid_back", "trip", "trip_clear"),
    "触点": ("pre_open", "pre_ok", "bat_open", "bat_ok", "ac_open", "ac_ok", "weld", "unweld"),
    "采样与通信": ("adc_loss", "adc_back", "bms_loss", "bms_back", "aux_loss", "aux_back"),
}
SIGNALS = {
    "母线与采样": ("bus_v", "bus_ref", "pin_v", "code", "vbus_feedback", "fresh", "age"),
    "电池与功率": (
        "pre_a",
        "ibat_total",
        "branch_a",
        "bdc_w",
        "pv_w",
        "grid_rms",
        "grid_w",
        "setpoint",
        "phase",
    ),
    "状态与保护": (
        "state",
        "reason",
        "stable",
        "battery_input",
        "aux_v",
        "reset_n",
        "bms",
        "grid_good",
        "trip",
        "limited",
    ),
    "控制与执行": (
        "start",
        "stop",
        "reset",
        "dc_request",
        "dc_enabled",
        "ac_request",
        "ac_enabled",
        "active_cmp",
    ),
    "继电器": ("kpre_cmd", "kpre", "bat_relay_cmd", "bat_relay", "grid_relay_cmd", "grid_relay"),
}
PAIRS = {
    "母线与并网": ("bus_v", "ibat_total", "grid_w"),
    "预充与转接": ("bus_v", "vbus_feedback", "pre_a", "kpre", "bat_relay"),
    "母线采样链": ("bus_v", "pin_v", "code", "vbus_feedback", "fresh"),
    "保护动作": ("trip", "ac_request", "ac_enabled", "grid_relay_cmd", "grid_relay"),
    "电网恢复": ("grid_rms", "reset", "stable", "ac_enabled", "grid_w"),
    "电池桥控制": ("bus_v", "vbus_feedback", "dc_request", "dc_enabled", "ibat_total"),
}
DIGITAL = {
    "reset_n": ("复位释放", 2),
    "grid_good": ("电网有效", 8),
    "trip": ("外部 Trip", 16),
    "fresh": ("VBUS 数据有效", 32),
    "limited": ("电池限流", 256),
}
COMMANDS = {"start": ("启动请求", 1), "stop": ("停机请求", 2), "reset": ("复位请求", 4)}


def supported(data):
    return data["topology"] == "dc_single" and data["power"]["dc_single"]["battery_topology"] == 0


def modified(cfg, action=None, tick=None, replace_index=None):
    """Materialize only the stimulus program. State changes always come from the C host."""
    entries = vp.timeline(cfg)
    if replace_index is not None:
        entries.pop(replace_index)
    if action is not None:
        entries.append((tick, action))
    return vp.normalize(
        {
            **cfg,
            "scenario": "manual",
            "events": [dict(ms=k / 10, action=v) for k, v in sorted(entries, key=lambda x: x[0])],
        }
    )


def signals(a, has_mcu=False):
    table = channels(a)
    table["branch_a"] = ("电池桥支路电流", "A", a[:, S["bat_a"]] - a[:, S["pre_a"]])
    for k, label, field, unit in [
        ("state", "状态机", "state", "序号"),
        ("reason", "故障码", "reason", "序号"),
        ("stable", "稳定计数", "stable_ms", "ms"),
        ("phase", "同步相差", "phase_deg", "°"),
        ("age", "样本年龄", "sample_age_us", "µs"),
        ("pin_v", "VBUS 调理输出", "pin_v", "V"),
        ("code", "VBUS ADC", "code", "码"),
        ("dc_request", "BDC 使能请求", "dc_request", ""),
        ("ac_request", "并网使能请求", "ac_request", ""),
    ]:
        y = a[:, S[field]]
        if k in ("code", "age"):
            y = np.where(y >= 0, y, np.nan)
        table[k] = (label, unit, y)
    for items, col in [(DIGITAL, "io"), (COMMANDS, "requests")]:
        bits = a[:, S[col]].astype(int)
        for k, (name, mask) in items.items():
            table[k] = (name, "", ((bits & mask) != 0).astype(float))
    if has_mcu:
        cmp = a[:, S["active_cmp"]]
        table["active_cmp"] = ("BDC 生效比较值", "计数", np.where(cmp >= 0, cmp, np.nan))
    return table


def reset_checks(row, spec):
    """Read the same input image as the reference supervisor including pre-contact feedback."""
    io = int(row[S["io"]])
    contacts = int(row[S["sampled_contacts"]])
    blocked = [
        title
        for flag, title in (
            (1, "电池断开"),
            (2, "辅助电源未就绪"),
            (4, "BMS 未应答"),
            (8, "电网无效"),
            (32, "VBUS 数据失效"),
        )
        if not io & flag
    ]
    if io & 16:
        blocked.append("Trip 未撤除")
    for bit, k in ((1, "Kpre"), (2, "Kbat"), (4, "Kgrid")):
        if contacts & bit:
            blocked.append(k + " 未断开")
    if row[S["adc_v"]] >= min(spec["overvolt"], 1.07 * spec["target"]):
        blocked.append("母线回读过高")
    return blocked


def diagnostic(row, p, *, custom=False):
    """Give an explanation of the current frame only, not of a future outcome."""
    state = int(row[S["state"]])
    adc = row[S["adc_v"]]
    io = int(row[S["io"]])
    stable = int(row[S["stable_ms"]])
    contacts = int(row[S["contacts"]])
    requests = int(row[S["requests"]])
    cause = vp.FAULTS[int(row[S["reason"]])]
    if custom:
        return f"自编固件 · {vp.STATES[state]}，故障记录 {cause}"
    if state == 13:
        blockers = reset_checks(row, p)
        why = ("复位仍需解除 " + "、".join(blockers)) if blockers else ""
        if not why:
            why = (
                f"复位稳定计数 {stable} / {p['recovery_ms']:g} 拍，每拍 1 ms"
                if stable < p["recovery_ms"]
                else "复位条件已满足，请先复位再启动"
            )
        return cause + " · " + why
    if io & 16 and row[S["ac_request"]] and not io & 128:
        return "外部 Trip 已封锁驱动。软件使能请求仍为 1，等待 1 ms 监控任务。"
    if io & 16:
        return "外部 Trip 有效，检查实际使能与下次监控任务。"
    if state == 0:
        return "等待电池接入"
    if state == 1:
        return f"辅助电源 {row[S['rail_v']]:.2f} V，复位释放门限 3.10 V"
    if state == 2:
        return f"等待 MCU 初始化完成，设定 {p['boot_ms']:g} ms"
    if state == 3:
        if not io & 32:
            return "等待有效的 VBUS 回读"
        if not io & 4:
            return "等待 BMS 应答"
        if not requests & 1:
            return "自检输入就绪，等待启动命令"
        return "等待自检时窗结束"
    if state == 4:
        target = p["battery"] * p["pre_pct"] / 100
        return (
            "" if contacts & 1 else "等待 Kpre 闭合 · "
        ) + f"回读 {adc:.1f} / {target:.1f} V，超时 {p['pre_ms']:g} ms"
    if state == 5:
        return "等待 Kbat 闭合反馈" if not contacts & 2 else "Kbat 已闭合，等待下一次监控任务"
    if state == 6:
        return f"目标 {p['target']:g} V · 需断开 Kpre，回读稳定在 ±1.2% 内 {stable} / 25 拍"
    if state == 7:
        return f"相差 {row[S['phase_deg']]:.2f}° · 并网前同步 {stable} / 60 拍"
    if state == 8:
        return "等待 Kgrid 闭合反馈" if not contacts & 4 else "Kgrid 已闭合，等待下一次监控任务"
    if state in (9, 10, 11):
        if not io & 8:
            return "电网失压，检查并网使能"
        if not io & 32:
            return "VBUS 回读已过期"
        return f"并网给定 {row[S['setpoint_w']] / 1000:+.2f} kW，实际 {row[S['grid_w']] / 1000:+.2f} kW"
    return "等待触点断开" if contacts else "等待启动命令"


def project_inputs(data):
    """A title change or save-as does not invalidate an electrical result."""
    return {k: v for k, v in data.items() if k not in ("title", vp.ROUTE)}


@dataclass
class Trial:
    inputs: dict
    a: np.ndarray
    r: dict
    frames: object = None
    tick: int = 0
    source: bytes | None = None
    compiler: object = None
    aux: object = None
    peaks: object = None
    checkpoints: object = None
    ports: object = None

    def __post_init__(self):
        self.cfg = self.r["settings"]
        self.stop = len(self.a) - 1
        self.seek(self.tick)
        self.signals = signals(self.a, self.frames is not None)
        if "dsp" in self.cfg:
            from .switch_record import monitor
            self.signals.update(dsp.signal_map(self.a))
            self.signals.update(monitor(self))
            for phase in range(int(self.r["inputs"]["bdc_legs"]) + 1, 5):
                for name in ("a", "gate", "low_gate"):
                    del self.signals[f"bdc{phase}_{name}"]
        self.events = self.r["events"]
        self.times = [e["tick"] for e in self.events]
        self.edges = sorted(set(self.times))
        self.pairs = {k: list(relay_edges(self.signals[k + "_cmd"][2], self.signals[k][2])) for k in RELAYS}

    @classmethod
    def solve(cls, data, cfg, *, source=None, compiler=None, tick=None):
        trace = {}
        a, r = vp.simulate(data, cfg, trace=trace, source=source, compiler=compiler)
        if tick is None:
            m = r["metrics"]
            tick = round((m["first_fault_ms"] or ((m["run_ms"] + 50) if m["run_ms"] else 0)) * 10)
        return cls(
            deepcopy(project_inputs(data)),
            a,
            r,
            trace.get("frames"),
            tick,
            source,
            compiler,
            trace.get("aux"),
            trace.get("peaks"),
            trace.get("checkpoints"),
            trace.get("ports"),
        )

    def matches(self, data):
        return project_inputs(data) == self.inputs and vp.normalize(data.get(vp.ROUTE)) == self.cfg

    def seek(self, tick):
        self.tick = max(0, min(self.stop, round(tick)))

    def adjacent(self, direction):
        if direction > 0:
            i = bisect_right(self.edges, self.tick)
            return self.edges[i] if i < len(self.edges) else self.stop
        i = bisect_left(self.edges, self.tick)
        return self.edges[i - 1] if i else 0

    def explain(self):
        row = self.a[self.tick]
        if "dsp" in self.r:
            cause = int(self.signals["dsp_trip"][2][self.tick])
            if cause and (int(row[1]) != 13 or self.a[self.tick - 1, 1] != 13):
                return f"{vp.FAULTS[cause]} · 首次封锁 {self.r['dsp']['first_block_us'] / 1000:.6f} ms，监控任务每 1 ms 检查。"
            if row[1] == 13 and not self.signals["link_ok"][2][self.tick]:
                return "复位仍需恢复辅核心跳。"
            if row[1] == 13 and not self.signals["permit"][2][self.tick]:
                return "辅核许可已撤销，请检查漏电回读和连续越限计数。"
            if row[1] == 13 and self.signals["wd"][2][self.tick]:
                return "主核 ISR 停顿，看门狗计时超限。"
        text = diagnostic(row, self.r["inputs"], custom=self.source is not None)
        if (
            self.tick
            and self.tick % 10 == 0
            and int(row[S["requests"]]) & 4
            and self.a[self.tick - 1, S["state"]] == 13
        ):
            if row[S["state"]] == 13:
                return "复位被拒 · " + text
            if row[S["state"]] == 12:
                return "复位通过，已回到待机。启动需要独立命令。"
        if row[1] == 13 and not self.source:
            p = self.r["inputs"]
            reason = int(row[2])
            if self.tick and self.a[self.tick - 1, 1] != 13:
                if reason == 1:
                    stamp = f"预充超时 · {self.tick / 10:g} ms（限时 {p['pre_ms']:g} ms）"
                    if not int(row[S["sampled_contacts"]]) & 1:
                        return stamp + "\nKpre 未闭合，未达到转接条件"
                    target = p["battery"] * p["pre_pct"] / 100
                    return f"{stamp}\n回读 {row[S['adc_v']]:.2f} V，低于转接门限 {target:.1f} V"
                if reason in (5, 6):
                    threshold = p["overvolt"] if reason == 5 else 0.82 * p["target"]
                    return f"{vp.FAULTS[reason]} · 母线回读 {row[5]:.2f} V，门限 {threshold:.2f} V"
                if reason == 12:
                    return f"VBUS 数据超时 · 采样已超过 {max(3000.0, 2 * p['sample_us']) / 1000:g} ms 未更新"
                if reason == 4:
                    return "电网失压 · 已撤销并网使能，检查 Kgrid 断开反馈"
            if int(row[S["requests"]]) & 4 and self.tick % 10:
                return "复位请求已到达，等待下一次 1 ms 监控任务"
        return text

    def reading(self, key, tick=None):
        if key not in self.signals:
            return ""
        _, unit, values = self.signals[key]
        if tick is None:
            tick = self.tick
        return self.format_value(key, values[tick], tick)

    def format_value(self, key, v, tick):
        unit = self.signals[key][1]
        if not np.isfinite(v):
            return "未装载" if key.endswith(("_cmp", "_duty")) else "未就绪"
        if key == "state":
            return vp.STATES[int(v)]
        if key == "reason":
            return vp.FAULTS[int(v)]
        if key in RELAYS or key.removesuffix("_cmd") in RELAYS:
            return "合" if v else "分"
        if key.startswith("watch"):
            return f"{v:.6g}"
        if key == "dsp_trip":
            return vp.FAULTS[int(v)]
        if not unit:
            return str(int(v))
        if unit == "W" and abs(v) >= 1000:
            return f"{v / 1000:+.3f} kW"
        if key in ("bridge_a", "cf_a", "grid_a"):
            return f"{v:.4f} A" if abs(v) >= 0.00005 else "0 A"
        suffix = (
            " · 过期" if key in ("code", "vbus_feedback") and not self.signals["fresh"][2][tick] else ""
        )
        return f"{v:.5g} {unit}" + suffix

    def export(self, path, data):
        from .prototype_report import write

        if not self.matches(data):
            raise ValueError("工程已变更，请先重新运行。")
        write(path, data, self.a, self.r, frames=self.frames, source=self.source, aux=self.aux, ports=self.ports)
