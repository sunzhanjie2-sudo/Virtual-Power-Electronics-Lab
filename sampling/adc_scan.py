"""Frame scheduling and charge memory of multiplexed SAR inputs."""
from __future__ import annotations

from dataclasses import dataclass, field
import math

from . import mcu
from .model import adc_scan_port
from .sar import acquisition_matrix as acquisition_matrix, charge_fraction as charge_fraction


ROUTE = "adc_scan"
TITLE = "ADC 扫描与时序"
TRIGGERS = {"timer": "独立定时器", "grid": "并网 PWM", "battery": "电池 PWM", "pv": "光伏 PWM"}
MEMORY = {"hold": "保留上一通道", "zero": "每次复位到 0 V", "unknown": "未知初值"}
LANES = ("A", "B", "off")
STATES = {"fail": "超限", "warn": "需复核", "pass": "满足", "skip": "另行采集", "unbound": "待配引脚"}
DEFAULT_DEVICE = dict(trigger="timer", timer_hz=10000., divider=1, b_divider=1, clock_mhz=20.,
                      conversion_cycles=12.5, offset_us=0., firmware_us=3., memory="hold")
DEFAULT_SLOT = dict(lane="A", dummy=False, extra_ohm=0.)
LIMITS = {
    "timer_hz": ("定时器频率 / Hz", .01, 1e8), "divider": ("触发分频", 1, 65535),
    "b_divider": ("ADC B 每隔几帧触发", 1, 65535),
    "clock_mhz": ("ADC 时钟 / MHz", .001, 1000), "conversion_cycles": ("转换周期数", .5, 10000),
    "offset_us": ("触发偏移 / µs", 0., 1e7), "firmware_us": ("处理预算 / µs", 0., 1e7),
}
METHOD_NOTE = ("ADC A 每帧启动，ADC B 可再作整数分频。校核两核同时启动的一帧，核内依次采集和转换。"
               "每个参与通道每次扫描保留一个样本。固件从最后一个结果就绪起计，截止点为下一基准帧起点。"
               "换路残差使用通道标称阻容、静态输入、周期性回充和已绑定 MCU 的理想码宽。"
               "相邻估算取前级已建立的引脚包络，满阶跃按一个参考电压筛查。"
               "两项均按 0.5 LSB 判定。芯片的复位方式、独立 ADC 核数和固件耗时须按目标板确认。")


def triggers_for(topology):
    options = {"timer": None}
    if topology not in ("pv", "battery"):
        options["grid"] = "ac_fs_khz"
    if topology in ("pcs", "battery") or topology.startswith(("dc_", "ac_")):
        options["battery"] = "dc_fs_khz"
    if topology.startswith("dc_") or topology == "pv":
        options["pv"] = "dc_fs_khz" if topology == "pv" else "pv_fs_khz"
    return options


def _number(value, label, low, high):
    try:
        val = float(value)
    except (ValueError, TypeError, OverflowError):
        val = math.nan
    if isinstance(value, bool) or not math.isfinite(val) or not low <= val <= high:
        raise ValueError(f"{label}应在 {low:g} 至 {high:g} 之间。")
    return val


def normalize(raw, topology, points):
    if not isinstance(raw, dict):
        raise ValueError("ADC 扫描配置应为对象。")
    devices = raw.get("devices", {})
    slots = raw.get("slots", {})
    order = raw.get("order", [])
    if not isinstance(devices, dict) or not isinstance(slots, dict) or not isinstance(order, list):
        raise ValueError("扫描器、通道或顺序格式无效。")
    if any(not isinstance(k, str) or k not in points for k in (*order, *slots)) or len(set(order)) != len(order):
        raise ValueError("扫描顺序或通道设置包含重复或不属于本拓扑的测点。")
    parsed = {}
    for role in mcu.ROLES:
        record = devices.get(role, {})
        if not isinstance(record, dict):
            raise ValueError("MCU 扫描参数应为对象。")
        cfg = {k: record.get(k, v) for k, v in DEFAULT_DEVICE.items()}
        if cfg["trigger"] not in tuple(triggers_for(topology)) or cfg["memory"] not in tuple(MEMORY):
            raise ValueError("请选择本拓扑可用的触发源和保持电容初态。")
        for key, limits in LIMITS.items():
            cfg[key] = _number(cfg[key], *limits)
        for key in ("divider", "b_divider"):
            if not cfg[key].is_integer():
                raise ValueError("触发分频必须为正整数。")
            cfg[key] = int(cfg[key])
        parsed[role] = cfg
    normalized_slots = {}
    for route, record in slots.items():
        if not isinstance(record, dict):
            raise ValueError("扫描通道应为对象。")
        slot = {k: record.get(k, v) for k, v in DEFAULT_SLOT.items()}
        if slot["lane"] not in LANES or not isinstance(slot["dummy"], bool):
            raise ValueError("请选择有效 ADC 核与虚采状态。")
        slot["extra_ohm"] = _number(slot["extra_ohm"], "附加源阻 / Ω", 0, 1e9)
        if slot != DEFAULT_SLOT:
            normalized_slots[route] = slot
    return dict(devices=parsed, order=order + [key for key in points if key not in order], slots=normalized_slots)


@dataclass
class ScanRow:
    route: str
    code: str
    name: str
    role: str
    pin: str
    lane: str
    slot: dict
    state: str = "pass"
    notes: list[str] = field(default_factory=list)
    rank: int = 0
    previous: str = ""
    span: tuple = ()
    source: float = 0.
    cap_nf: float = 0.
    cycles: int = 0
    target_hz: float = 0.
    rate_hz: float = 0.
    start_us: float = 0.
    capture_us: float = 0.
    ready_us: float = 0.
    step_v: float | None = None
    adjacent_lsb: float | None = None
    full_lsb: float | None = None

    def flag(self, state, text):
        if state == "fail" or self.state == "pass":
            self.state = state
        self.notes.append(text)


def analyze(data, points, raw=None):
    top = data["topology"]
    plan = normalize(data.get(ROUTE, {}).get(top, {}) if raw is None else raw, top, points)
    bindings = mcu.inspect_bindings(data["mcu"], points)
    results = {}
    for role, cfg in plan["devices"].items():
        device = data["mcu"]["devices"][role]
        pins = {pin["id"]: pin for pin in device["pins"]}
        key = triggers_for(top)[cfg["trigger"]]
        trigger_hz = data["power"][top][key] * 1000 if key else cfg["timer_hz"]
        rate = trigger_hz / cfg["divider"]
        period = 1e6 / rate
        conversion = cfg["conversion_cycles"] / cfg["clock_mhz"]
        reference = device["adc_ref_v"]
        lsb = reference / (2 ** device["adc_bits"])
        rows = []
        groups = {"A": [], "B": []}
        for route in plan["order"]:
            binding = bindings[route]
            if (binding["role"] or "main") != role:
                continue
            point = points[route]
            slot = plan["slots"].get(route, DEFAULT_SLOT)
            row = ScanRow(route, point.code, point.name, role, binding["pin"], slot["lane"], slot)
            rows.append(row)
            record = data["channels"][route]
            method, values = record["method"], record["values"]
            if binding["status"] != "ok":
                row.flag("unbound", binding["detail"])
            elif "adc_acq_us" not in values:
                row.flag("skip", "专项激励与读回序列，在核算此 MCU 的剩余时间内另行安排。")
            elif row.lane == "off":
                row.flag("skip", "本帧未安排，请在其他触发组或慢速任务中分配采集时间。")
            elif (lanes := mcu.adc_lanes(pins[binding["pin"]])) and row.lane not in lanes:
                available = "、".join(sorted(lanes))
                row.flag("fail", f"物理脚 {row.pin} 的复用表只列出 ADC {available}。请改用该核或重新绑定引脚。")
            else:
                groups[row.lane].append(row)
                row.target_hz = values["sample_rate_hz"]
                row.rate_hz = rate / (cfg["b_divider"] if row.lane == "B" else 1)
                row.span, source, row.cap_nf = adc_scan_port(point.kind, method, values)
                row.source = source + slot["extra_ohm"]
                if (values["adc_ref_v"], values["adc_bits"]) != (reference, device["adc_bits"]):
                    row.flag("warn", f"通道 ADC 与绑定 MCU 不一致，本页用 {device['adc_bits']} bit / {reference:g} V。")
                if row.span[0] < 0 or row.span[1] > min(reference, values["supply_v"]):
                    row.flag("fail", "声明量程的引脚包络越过 ADC 输入范围，请复核分压、增益或偏置。")
                elif (row.span[0] < values.get("op_output_low_v", 0)
                      or row.span[1] > values.get("op_output_high_v", values["supply_v"])):
                    row.flag("warn", "声明量程的前端输出超过保证摆幅，线性估算需复核。")
                if row.rate_hz < row.target_hz * (1 - 1e-12):
                    row.flag("fail", f"实际 {row.rate_hz:g} Sa/s，低于通道要求的 {row.target_hz:g} Sa/s。")
                elif method in ("dc_component", "residual") and not math.isclose(row.rate_hz, row.target_hz):
                    row.flag("warn", f"数字判据按 {row.target_hz:g} Sa/s 配置。请核对抽取后的数据率与计算窗口。")

        last_ready = 0.
        for group in groups.values():
            cursor = cfg["offset_us"]
            for i, row in enumerate(group):
                values = data["channels"][row.route]["values"]
                clocks = values["adc_acq_us"] * cfg["clock_mhz"]
                row.cycles = max(1, math.ceil(math.nextafter(clocks, -math.inf)))
                aperture = row.cycles / cfg["clock_mhz"]
                row.rank, row.start_us = i + 1, cursor
                row.capture_us = cursor + aperture + (aperture + conversion if row.slot["dummy"] else 0.)
                row.ready_us = cursor = row.capture_us + conversion
                if cursor > period * (1 + 1e-12):
                    row.flag("fail", "结果就绪越过下一帧起点，请缩短序列或降低触发频率。")
            if not group:
                continue
            last_ready = max(last_ready, cursor)
            lane_period = 1e6 / group[0].rate_hz
            if cursor - cfg["offset_us"] > lane_period * (1 + 1e-12):
                for row in group:
                    row.flag("fail", "本核扫描时长大于触发周期，周期回充与换路残差无有效解。")
                continue
            for i, row in enumerate(group):
                values = data["channels"][row.route]["values"]
                previous = group[i-1]
                row.previous = previous.code
                clip = lambda val: max(0., min(reference, val))
                low, high = map(clip, row.span)
                prev_low, prev_high = map(clip, previous.span)
                memory = cfg["memory"]
                if memory == "hold":
                    step = max(abs(high - prev_low), abs(prev_high - low)) if previous is not row else 0.
                    if previous is row:
                        row.notes.append("本核仅此通道，静态输入连续采样时相邻阶跃为零。变化输入可用满阶跃作边界筛查。")
                elif memory == "zero":
                    step = high
                else:
                    step = max(high, reference - low)
                fraction = charge_fraction(row.source, values["adc_switch_ohm"], row.cap_nf * 1e-9,
                                           values["adc_cap_pf"] * 1e-12,
                                           row.cycles / cfg["clock_mhz"] * 1e-6, conversion * 1e-6,
                                           lane_period * 1e-6, row.slot["dummy"], memory == "hold")
                row.step_v = step
                row.adjacent_lsb = fraction * step / lsb
                row.full_lsb = fraction * reference / lsb
                if row.adjacent_lsb > .5:
                    row.flag("fail", "换路残差超过半码，可延长采集窗、调整顺序或比较虚采。")
                elif row.full_lsb > .5:
                    row.flag("warn", "相邻工况满足半码，满阶跃超过半码。请校核首样与异常前态。")
        scheduled = sum(map(len, groups.values()))
        finish = last_ready + cfg["firmware_us"] if scheduled else None
        results[role] = dict(rows=rows, groups=groups, device=device, config=cfg, scheduled=scheduled,
                             period_us=period, rate_hz=rate, trigger_hz=trigger_hz, lsb=lsb,
                             last_us=last_ready if scheduled else None, margin_us=period-finish if scheduled else None)
    return results
