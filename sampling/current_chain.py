"""HERIC bridge-current feedback and protection timing on a shared PWM clock."""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from . import mcu
from .grid_control import _bandwidth, _resonator
from .model import METHODS, _feedback_poles, _make_network, _resistor_tol, _validated, calculate
from .power_model import finite_values
from .power_options import active_grid_control, grid_branch_power, grid_control_names

ROUTE = "current_chain"
POINT = "inverter_current"
TITLE = "逆变电流采样与过流保护"
SUPPORTED = ("dc_single", "ac_single")
PATHS = {"both": "两条路径并行", "hardware": "仅硬件关断", "software": "仅软件关断"}
PICKOFFS = {"independent": "独立快采", "shared": "共用 ADC 前端"}
NUMERIC_FIELDS = (
    ("trigger_pct", "PWM 触发位置", "%", 50., 0., 99.9),
    ("conversion_us", "采集后 ADC 转换", "µs", .8, 0., 1000.),
    ("confirm_samples", "连续越限确认", "拍", 2, 1, 16),
    ("hardware_limit_a", "硬件阈值 ±", "A", 48., .01, 1e6),
    ("hardware_tol_pct", "硬件阈值公差", "%", 2., 0., 30.),
    ("hardware_bw_khz", "独立快采带宽", "kHz", 120., .05, 100000.),
    ("hardware_delay_us", "比较器至 Trip", "µs", .75, 0., 1000.),
    ("driver_delay_us", "封锁至栅极撤销", "µs", .8, 0., 1000.),
    ("fault_target_a", "注入电流终值幅值", "A", 52., .01, 1e6),
    ("fault_slope_a_us", "注入电流斜率", "A/µs", .5, .01, 100.),
    ("fault_angle_deg", "注入时电网相角", "°", 0., 0., 360.),
    ("budget_us", "关断时间预算", "µs", 150., .1, 10000.),
    ("candidate_cap_nf", "对比电容 CFB", "nF", 2.2, 0., 1e8),
)
PHASE_SWEEP = 32
METHOD_NOTES = (
    "IINV 测量桥侧 L1 电流，向电网为正。电网与母线采用该工程的给定值。"
    "LCL 按 L1、L2、串联 Rd/Cf 及两只绕组 DCR 求解，名义母线在本时窗内固定。",
    "PWM 采用 HERIC 的正、负和旁路零电平。电流环在载波起点使用最近完成的 ADC 码，"
    "闭环含输入滤波与采样保持。准 PR 使用工频谐振项，死拍按 L1+L2 的离散电感反解下一拍桥压。"
    "理想基波设置在本页使用准 PR 闭环。",
    "在所选电网相角，IINV 输入从当时桥侧电流以指定斜率过渡到指定终值。"
    "注入用来测试阈值和时序。两条路径均以该注入信号计算，所选执行路径锁存撤销全部六路门极。"
    "关断以后图中保留注入信号，实际电流衰减、器件换流及关断应力需从故障电路模型或台架取得。",
    "采样滤波含运放 GBW、反馈极点、外部 RC 和 SAR 采集一阶建立。"
    "噪声列为 RMS 预算。定时扫点使用确定性参数，开关共模、实际比较器消隐和通道回灌由台架验证。",
    "角点包含 ADC 前端的静态误差、阻容端点与 32 个等间隔 ADC 触发相位。"
    "硬件通道按阈值端点及所选前端计算。延时以注入起点为参考，参数中的传播时间取填入值。",
)


def normalize_settings(raw=None):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("电流链路设置应为对象。")
    result = {}
    for key, choices, default in (
        ("path", PATHS, "both"), ("pickoff", PICKOFFS, "independent"),
        ("software_dispatch", ("immediate", "carrier"), "immediate"),
    ):
        value = raw.get(key, default)
        if not isinstance(value, str) or value not in choices:
            raise ValueError("请选择有效的过流保护路径或执行方式。")
        result[key] = value
    for key, label, unit, default, low, high in NUMERIC_FIELDS:
        value = raw.get(key, default)
        try:
            if isinstance(value, bool):
                raise ValueError
            value = float(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{label}需要有效数值。") from None
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"{label}应在 {low:g}–{high:g} {unit}。")
        if key == "confirm_samples":
            if not value.is_integer():
                raise ValueError("连续越限确认需要整数拍数。")
            value = int(value)
        if key == "candidate_cap_nf" and 0 < value < 1e-6:
            raise ValueError("对比电容最小有效取值为 1 fF，填 0 表示不装。")
        result[key] = value
    return result


def _tau_filter(tau, step):
    return -math.expm1(-step / tau) if tau > 0 else 1.


@dataclass
class _FrontEnd:
    values: dict
    zero: float
    gain: float
    rails: tuple
    sensor_range: float
    slow_tau: float
    fast_tau: float
    zero_tau: float
    rc_tau: float
    hold_tau: float
    feedback_hz: float | None
    dc_error_v: float

    @property
    def lsb(self):
        return self.values["adc_ref_v"] / (1 << self.values["adc_bits"])

    def code(self, voltage):
        return max(0, min((1 << self.values["adc_bits"]) - 1, round(voltage / self.lsb)))

    def current(self, voltage):
        return (voltage - self.zero) / self.gain

    def phase(self, hz):
        factors = [math.atan(math.tau * hz * tau) for tau in (self.slow_tau, self.fast_tau, self.rc_tau)]
        return math.degrees(math.atan(math.tau * hz * self.zero_tau) - sum(factors))

    def path(self, step, initial, corner=0):
        v = self.values
        resistor = _resistor_tol(v)
        rc_scale = (1 + corner * resistor) * (1 + corner * v["cap_tol_pct"] / 100)
        fb_scale = (1 + corner * resistor) * (1 + corner * v.get("feedback_cap_tol_pct", 0.) / 100)
        if self.feedback_hz and corner:
            tau = fb_scale / (math.tau * self.feedback_hz)
            unity = v["op_gbw_mhz"] * 1e6
            noise_gain = 1 + (self.gain / v["r_shunt_ohm"] - int(self.zero_tau > 0))
            slow, fast = (1 / (math.tau * f) for f in _feedback_poles(tau, unity, noise_gain))
            zero = self.zero_tau * fb_scale
        else:
            slow, fast, zero = self.slow_tau, self.fast_tau, self.zero_tau
        return _AnalogPath(self, step, initial, slow, fast, zero, self.rc_tau * rc_scale)


class _AnalogPath:
    def __init__(self, front, step, initial, slow, fast, zero, added_rc):
        self.front = front
        self.weight = zero / slow if slow else 0.
        self.slow_mix = _tau_filter(slow, step)
        self.fast_mix = _tau_filter(fast, step)
        self.rc_mix = _tau_filter(added_rc, step)
        self.slew = front.values.get("op_slew_v_us", math.inf) * 1e6 * step
        voltage = front.zero + initial * front.gain
        self.low = self.pole = voltage
        self.op = self.adc = max(front.rails[0], min(front.rails[1], voltage))

    def advance(self, current):
        f = self.front
        voltage = f.zero + f.gain * max(-f.sensor_range, min(f.sensor_range, current))
        self.low += self.slow_mix * (voltage - self.low)
        mixed = self.low + self.weight * (voltage - self.low)
        self.pole += self.fast_mix * (mixed - self.pole)
        target = max(f.rails[0], min(f.rails[1], self.pole))
        self.op += max(-self.slew, min(self.slew, target - self.op))
        self.adc += self.rc_mix * (self.op - self.adc)
        return self.adc


def _front_end(method, values, span, *, require_trip=True):
    v = _validated(METHODS["current"][method], values, "current")
    net = _make_network("current", method, v)
    zero, gain = net.nominal(0.), net.nominal(1.) - net.nominal(0.)
    if gain <= 1e-12:
        raise ValueError("逆变电流的标称采样灵敏度过低。")
    if require_trip and not v["input_min"] <= v["threshold_low"] < 0 < v["threshold_high"] <= v["input_max"]:
        raise ValueError("请在 IINV 采样电路中将过流下限和上限分别设置为量程内的负值与正值。")
    slow = fast = lead = 0.
    fb_hz = None
    if net.feedback_ohm:
        unity = v["op_gbw_mhz"] * 1e6
        fb_tau = net.feedback_ohm * v["feedback_cap_nf"] * 1e-9
        if fb_tau:
            slow, fast = (1 / (math.tau * f) for f in _feedback_poles(fb_tau, unity, net.ng))
            fb_hz = 1 / (math.tau * fb_tau)
            lead = fb_tau / net.ng if net.noninverting else 0.
        else:
            slow = net.ng / (math.tau * unity)
    elif net.sensor_bandwidth_hz:
        slow = 1 / (math.tau * net.sensor_bandwidth_hz)

    def error_at(x):
        return max(abs(bound - net.nominal(x)) for bound in net.limits(x))
    analog_error = max(error_at(x) for x in (-span, 0., span))
    rails = max(0., v.get("op_output_low_v", 0.)), min(v["supply_v"], v.get("op_output_high_v", v["supply_v"]))
    if rails[0] >= rails[1]:
        raise ValueError("IINV 模拟输出摆幅与供电范围没有重叠。")
    return _FrontEnd(v, zero, gain, rails, v.get("sensor_range_a", math.inf), slow, fast, lead,
                     net.filter_r * v["cap_nf"] * 1e-9,
                     (net.adc_source_r + v["adc_switch_ohm"]) * v["adc_cap_pf"] * 1e-12, fb_hz, analog_error)


def lcl_matrix(values):
    """Rows for i1, vC, i2; columns for those states, bridge V and grid V."""
    from .circuit import Filter
    return np.array(Filter.from_values(values).state_matrix())


def state_transition(system, dt):
    matrix = system * dt
    # Scaling and squaring works for the zero pole as well as the damped pair.
    halves = max(0, math.ceil(math.log2(max(1., float(np.linalg.norm(matrix, ord=np.inf))))))
    matrix /= 2. ** halves
    total = term = np.eye(len(system))
    for n in range(1, 25):
        term = term @ matrix / n
        total = total + term
    for _ in range(halves):
        total = total @ total
    return total


def _transition(values, dt):
    """Zero-order-held bridge and grid inputs for the three-state LCL."""
    system = np.zeros((5, 5))
    system[:3] = lcl_matrix(values)
    return state_transition(system, dt)[:3].tolist()


def _adc_capture(front, prior, voltage, mix, ref_scale=1., offset_lsb=0.):
    held = prior + mix * (voltage - prior)
    code = front.code(held / ref_scale + offset_lsb * front.lsb)
    return held, code


def _first_comparison(time, signal, low, high, start):
    first = int(np.searchsorted(time, start))
    region = signal[first:]
    hit = np.flatnonzero((region <= low) | (region >= high))
    if not hit.size:
        return None
    index = first + int(hit[0])
    threshold = low if signal[index] <= low else high
    if index > first and signal[index] != signal[index - 1]:
        mix = (threshold - signal[index - 1]) / (signal[index] - signal[index - 1])
        return float(time[index - 1] + mix * (time[index] - time[index - 1]))
    return float(time[index])


def _request(ready, codes, limits, confirmations, latency, start):
    direction = streak = 0
    for clock, code in zip(ready, codes):
        if clock < start:
            continue
        sense = -1 if code <= limits[0] else 1 if code >= limits[1] else 0
        streak = (streak + 1 if sense == direction else 1) if sense else 0
        direction = sense
        if streak == confirmations:
            return float(clock), float(clock + latency)
    return None, None


def _gate_time(command, cfg, epoch, period, software=False):
    if command is None:
        return None
    if software and cfg["software_dispatch"] == "carrier":
        command = epoch + math.ceil((command - epoch) / period - 1e-10) * period
    return command + cfg["driver_delay_us"] * 1e-6


def _timing(front, cfg, time, raw, fast, clocks, codes, epoch, period, line, polarity):
    v = front.values
    scan_start = -line
    limits = tuple(front.code(front.zero + front.gain * v[key]) for key in ("threshold_low", "threshold_high"))
    sw_lo, sw_hi = (front.current(code * front.lsb) for code in limits)
    ready = clocks[:, 2]
    confirmed, software = _request(ready, codes, limits, cfg["confirm_samples"], v["latency_us"] * 1e-6, scan_start)
    hw = cfg["hardware_limit_a"]
    tolerance = cfg["hardware_tol_pct"] / 100
    comparator = _first_comparison(time, fast, -hw, hw, scan_start)
    hardware = None if comparator is None else comparator + cfg["hardware_delay_us"] * 1e-6
    gate_hw = _gate_time(hardware, cfg, epoch, period)
    gate_sw = _gate_time(software, cfg, epoch, period, software=True)
    choices = {"hardware": gate_hw, "software": gate_sw}
    eligible = [(clock, path) for path, clock in choices.items() if clock is not None and cfg["path"] in ("both", path)]
    gate, winner = min(eligible, default=(None, None))

    delays = {"software": [], "hardware": []}
    healthy_trips = {"software": 0, "hardware": 0}
    common_tolerance = v["adc_ref_tol_pct"] / 100
    full_error = (front.dc_error_v + v["adc_ref_v"] * common_tolerance / (1 - common_tolerance)
                  + (v["adc_offset_lsb"] + .5) * front.lsb) / front.gain
    span = (gate is not None and gate >= 0)
    # Replay the identical injection at the analog endpoints, then relocate the ADC trigger.
    for corner in (-1, 1):
        analog = front.path(time[1] - time[0], float(raw[0]), corner)
        endpoint = np.fromiter((analog.advance(float(current)) for current in raw), dtype=float, count=len(raw))
        error_sign = -corner * polarity
        voltage = np.clip(endpoint + error_sign * front.dc_error_v, *front.rails)
        ref_scale = 1 - error_sign * common_tolerance
        offset = error_sign * v["adc_offset_lsb"]
        capture = v["adc_acq_us"] * 1e-6
        rtol = _resistor_tol(v)
        source = v["filter_r_ohm"] * (1 + corner * rtol) + v["adc_switch_ohm"]
        mix = _tau_filter(source * v["adc_cap_pf"] * (1 + corner * v["adc_cap_tol_pct"] / 100) * 1e-12, capture)
        cycle_start = np.arange(math.floor((scan_start - epoch) / period) - 2,
                                math.ceil((time[-1] - epoch) / period) + 1) * period + epoch
        for phase in np.arange(PHASE_SWEEP) / PHASE_SWEEP:
            ends = cycle_start + phase * period + capture
            read = ends + cfg["conversion_us"] * 1e-6
            valid = read <= time[-1]
            read, ends = read[valid], ends[valid]
            held = float(np.interp(ends[0], time, voltage))
            test_codes = []
            for adc in np.interp(ends, time, voltage):
                held, code = _adc_capture(front, held, adc, mix, ref_scale, offset)
                test_codes.append(code)
            healthy = int(np.searchsorted(read, 0.))
            _, before = _request(read[:healthy], test_codes[:healthy], limits, cfg["confirm_samples"],
                                 v["latency_us"] * 1e-6, scan_start)
            healthy_trips["software"] += int(before is not None)
            _, command = _request(read, test_codes, limits, cfg["confirm_samples"], v["latency_us"] * 1e-6, 0.)
            delays["software"].append(_gate_time(command, cfg, epoch, period, software=True))
        threshold = hw * (1 + corner * tolerance)
        signal = front.current(voltage) if cfg["pickoff"] == "shared" else fast
        detected = _first_comparison(time, signal, -threshold, threshold, 0.)
        normal = _first_comparison(time[:np.searchsorted(time, 0.)], signal[:np.searchsorted(time, 0.)],
                                   -threshold, threshold, scan_start)
        healthy_trips["hardware"] += int(normal is not None)
        delays["hardware"].append(None if detected is None else _gate_time(
            detected + cfg["hardware_delay_us"] * 1e-6, cfg, epoch, period))

    bounds = {}
    for path, nominal in choices.items():
        samples = [sample for sample in delays[path] if sample is not None]
        if nominal is not None and nominal >= 0:
            samples.append(nominal)
        complete = all(sample is not None for sample in delays[path])
        bounds[path] = {"earliest_us": min(samples) * 1e6 if samples else None,
                        "latest_us": max(samples) * 1e6 if complete and samples else None,
                        "observed": len(delays[path]) - delays[path].count(None),
                        "total": len(delays[path]), "healthy_trips": healthy_trips[path]}
    active_paths = PATHS if cfg["path"] == "both" else (cfg["path"],)
    latest = min((bounds[path]["latest_us"] for path in choices if path in active_paths
                  and bounds[path]["latest_us"] is not None), default=None)
    return {
        "sw_confirm_s": confirmed, "software_command_s": software, "software_gate_s": gate_sw,
        "comparator_s": comparator, "hardware_trip_s": hardware, "hardware_gate_s": gate_hw,
        "gate_off_s": gate, "winner": winner, "bounds": bounds,
        "software_codes": limits, "software_nominal_a": (sw_lo, sw_hi),
        "software_range_a": ((sw_lo - full_error, sw_lo + full_error), (sw_hi - full_error, sw_hi + full_error)),
        "hardware_range_a": (hw * (1 - tolerance), hw * (1 + tolerance)),
        "normal_trip": (gate is not None and not span),
        "corner_normal_trip": any(healthy_trips[path] for path in choices if path in active_paths),
        "selected_latest_us": latest,
        "budget_pass": span and (gate * 1e6 <= cfg["budget_us"]),
    }


def _cut_window(arrays, start, end, gate, active):
    time = arrays["time_s"]
    indices = np.flatnonzero((time >= start) & (time <= end))
    stride = max(1, math.ceil(len(indices) / 4800))
    traces = {name: array[indices[::stride]] for name, array in arrays.items()}
    enabled = np.ones_like(traces["time_s"], dtype=bool) if active else np.zeros_like(traces["time_s"], dtype=bool)
    if gate is not None:
        enabled &= traces["time_s"] < gate
    traces["gate_enabled"] = enabled
    traces["bridge_state"] = np.where(enabled, traces["bridge_state"], 2)
    return traces


def _run(values, power, algorithm, front, cfg):
    fs = values["ac_fs_khz"] * 1e3
    grid_hz = values["grid_hz"]
    period, line = 1 / fs, 1 / grid_hz
    if fs < 16 * grid_hz:
        raise ValueError("电流闭环仿真的 PWM 频率应至少为工频的 16 倍。")
    v = front.values
    acq, conversion = v["adc_acq_us"] * 1e-6, cfg["conversion_us"] * 1e-6
    if acq + conversion >= period:
        raise ValueError("ADC 的采集时间与转换时间之和应小于 PWM 周期。可在 IINV 电路修改采集窗口。")
    resolution = 96
    dt = period / resolution
    crest = cfg["fault_angle_deg"] / 360 * line
    carrier = (values["ac_phase_deg"] % 360) / 360
    epoch = (math.floor((crest - 2.15 * line) / period + carrier) - carrier) * period - crest
    horizon = min(.05, max(14 * period, (cfg["budget_us"] * 2 + 80) * 1e-6,
                            v["latency_us"] * 1e-6 + 8 * period,
                            2 * cfg["fault_target_a"] * 1e-6 / cfg["fault_slope_a_us"] + 9 * period,
                            6 * max(front.slow_tau, front.rc_tau)))
    size = math.ceil((horizon - epoch) / dt) + 1
    if size > 620_000:
        raise ValueError("当前 PWM 频率、工频和故障时窗需要过多样本。请缩小参数跨度。")
    time = epoch + np.arange(size) * dt
    time[np.abs(time) < dt * 1e-8] = 0.
    phase = np.exp(1j * math.tau * grid_hz * (time + crest))
    grid_peak = math.sqrt(2) * values["grid_v"]
    grid = grid_peak * phase.real
    omega = math.tau * grid_hz
    q = abs(power) * math.sqrt(max(0., 1 / values["pf"] ** 2 - 1))
    i_grid = 2 * complex(power, -q) / grid_peak
    l1, l2 = values["ac_l1_uh"] * 1e-6, values["ac_l2_uh"] * 1e-6
    r = values["ac_copper_mohm"] * .5e-3
    cf = values["ac_cf_uf"] * 1e-6
    node = grid_peak + complex(r, omega * l2) * i_grid
    ic = node / complex(values["ac_rd_ohm"], -1 / (omega * cf)) if power else 0j
    i_bridge = i_grid + ic
    ref = (phase * i_bridge).real
    next_ref = (phase * i_bridge * np.exp(1j * omega * period)).real
    vg_mid = grid_peak * np.cos(omega * (time + crest + .5 * dt))
    initial_phase = phase[0]
    state = ((i_bridge * initial_phase).real, (ic * initial_phase / (1j * omega * cf)).real,
             (i_grid * initial_phase).real)
    raw, i2, adc_v, fast, feedback = (np.empty(size) for _ in range(5))
    pwm = np.empty(size, dtype=np.int8)
    adc_starts = epoch + (np.arange(math.ceil((time[-1] - epoch) / period)) + cfg["trigger_pct"] / 100) * period
    holds = adc_starts + acq
    ready = holds + conversion
    use = ready <= time[-1]
    clocks = np.stack((adc_starts[use], holds[use], ready[use]), axis=1)
    hold_steps = np.searchsorted(time, clocks[:, 1] - dt * 1e-10)
    read_steps = np.searchsorted(time, clocks[:, 2] - dt * 1e-10)
    codes = np.empty(len(clocks), dtype=np.int64)
    acquired = np.empty(len(clocks))
    acquire_index = read_index = 0
    analog = front.path(dt, state[0])
    held = analog.adc
    hold_mix = _tau_filter(front.hold_tau, acq)
    measured = front.current(front.code(held) * front.lsb)
    quick = state[0]
    quick_mix = _tau_filter(1 / (math.tau * cfg["hardware_bw_khz"] * 1e3), dt)
    width = _bandwidth(values, fs, algorithm)
    kp = math.tau * width * (l1 + l2)
    gain, b1, b2 = _resonator(period, omega, kp)
    error_1 = error_2 = resonant_1 = resonant_2 = 0.
    voltage = 0.
    bridge = values["bus_v"]
    transition = _transition(values, dt)
    a, b, c = transition
    overcurrent_index = int(np.searchsorted(time, 0.))
    reference_at_fault = (i_bridge * np.exp(1j * omega * crest)).real
    polarity = 1 if reference_at_fault >= 0 else -1
    target = polarity * cfg["fault_target_a"]
    inject_start = 0.
    for index in range(size):
        i1, capacitor_v, grid_i = state
        grid_i = grid_i if power else 0.
        if index == overcurrent_index:
            inject_start = i1
        actual = i1
        if index >= overcurrent_index:
            distance = cfg["fault_slope_a_us"] * 1e6 * time[index]
            actual = inject_start + max(-distance, min(distance, target - inject_start))
        raw[index], i2[index] = actual, grid_i
        ADC = adc_v[index] = analog.advance(actual)
        quick += quick_mix * (actual - quick)
        fast[index] = front.current(ADC) if cfg["pickoff"] == "shared" else quick
        if acquire_index < len(clocks) and index == hold_steps[acquire_index]:
            end = clocks[acquire_index, 1]
            ratio = max(0., min(1., 1 - (time[index] - end) / dt))
            voltage_at_end = adc_v[index - 1] + ratio * (ADC - adc_v[index - 1]) if index else ADC
            held, code = _adc_capture(front, held, voltage_at_end, hold_mix)
            acquired[acquire_index], codes[acquire_index] = held, code
            acquire_index += 1
        if read_index < len(clocks) and index == read_steps[read_index]:
            measured = front.current(codes[read_index] * front.lsb)
            read_index += 1
        # One published conversion per carrier. Reference and error drive the actual PWM.
        if index % resolution == 0 and power:
            if algorithm == 1:
                error = float(ref[index]) - measured
                resonant = gain * (error - error_2) - b1 * resonant_1 - b2 * resonant_2
                wanted = grid[index] + kp * error + resonant
                error_2, error_1, resonant_2, resonant_1 = error_1, error, resonant_1, resonant
            else:
                wanted = grid[index] + 2 * r * measured + (l1 + l2) / period * (next_ref[index] - measured)
            voltage = max(-bridge, min(bridge, float(wanted)))
        feedback[index] = measured
        duty = abs(voltage) / bridge
        active = abs((index % resolution + .5) / resolution - .5) < duty / 2
        level = (1 if voltage > 0 else -1) if active else 0
        pwm[index] = level if power else 2
        if power:
            switched, vg = level * bridge, vg_mid[index]
            state = (
                a[0] * i1 + a[1] * capacitor_v + a[2] * grid_i + a[3] * switched + a[4] * vg,
                b[0] * i1 + b[1] * capacitor_v + b[2] * grid_i + b[3] * switched + b[4] * vg,
                c[0] * i1 + c[1] * capacitor_v + c[2] * grid_i + c[3] * switched + c[4] * vg,
            )

    timing = _timing(front, cfg, time, raw, fast, clocks, codes, epoch, period, line, polarity)
    timing["input_threshold_s"] = _first_comparison(time, raw, *timing["software_nominal_a"], 0.)
    timing["polarity"] = polarity
    arrays = {"time_s": time, "phase_current_a": raw, "reference_a": ref,
              "adc_v": adc_v, "analog_a": (adc_v - front.zero) / front.gain, "feedback_a": feedback,
              "hardware_a": fast, "bridge_state": pwm}
    gate = timing["gate_off_s"]
    largest = max((clock for clock in (timing["software_gate_s"], timing["hardware_gate_s"])
                   if clock is not None and clock >= 0), default=horizon - period)
    end = min(horizon, max(4 * period, largest + 1.25 * period))
    fault = _cut_window(arrays, -1.2 * period, end, gate, power != 0)
    normal = _cut_window(arrays, -min(5 * period, line), -dt * .1,
                         gate if timing["normal_trip"] else None, power != 0)
    approach = slice(int(np.searchsorted(time, -line)), overcurrent_index)
    first_step = math.ceil(approach.start / resolution) * resolution
    last_step = (overcurrent_index - 1) // resolution * resolution
    carrier_v = adc_v[first_step:last_step + 1]
    ac_ripple = 0.
    if carrier_v.size > resolution:
        cycles = carrier_v[:-1].reshape(-1, resolution)
        endpoints = carrier_v[resolution::resolution]
        trend = cycles[:, :1] + (endpoints[:, None] - cycles[:, :1]) * np.arange(resolution) / resolution
        ac_ripple = float(np.max(np.ptp(cycles - trend, axis=1))) * 1e3
    adc_samples = {"soc_s": clocks[:, 0], "capture_s": clocks[:, 1], "ready_s": clocks[:, 2],
                   "code": codes, "hold_v": acquired, "current_a": (codes * front.lsb - front.zero) / front.gain}
    used = (adc_samples["ready_s"] >= -line) & (adc_samples["soc_s"] <= fault["time_s"][-1])
    adc_samples = {key: item[used] for key, item in adc_samples.items()}
    healthy = (clocks[:, 1] >= -line) & (clocks[:, 1] < 0.)
    reference_hz = width or v["bandwidth_hz"]
    metrics = {
        "adc_ripple_mvpp": ac_ripple, "phase_grid_deg": front.phase(grid_hz),
        "phase_loop_deg": front.phase(reference_hz), "phase_frequency_hz": reference_hz,
        "input_error_rms_a": float(np.sqrt(np.mean(((codes[healthy] * front.lsb - front.zero) / front.gain
                                                    - np.interp(clocks[healthy, 1], time, raw)) ** 2))),
        "measured_w": float(np.mean(grid[approach] * i2[approach])),
        "normal_peak_a": float(np.max(np.abs(raw[approach]))),
        "tracking_rms_a": float(np.sqrt(np.mean((raw[approach] - ref[approach]) ** 2))),
        "feedback_pole_hz": front.feedback_hz, "adc_lsb_a": front.lsb / front.gain,
        "window_us": horizon * 1e6, "resolution_us": dt * 1e6,
    }
    for path in ("hardware", "software"):
        event = timing[f"{path}_gate_s"]
        metrics[f"{path}_gate_us"] = event * 1e6 if event is not None else None
        metrics[f"{path}_latest_us"] = timing["bounds"][path]["latest_us"]
    return {"timing": timing, "metrics": metrics, "fault": fault, "normal": normal, "adc": adc_samples}


def solve(project, settings=None):
    """Use the saved power, ADC input and MCU mapping for both capacitor choices."""
    from .project import sampling_points

    topology = project["topology"]
    if topology not in SUPPORTED:
        raise ValueError("逆变电流链路适用于直流耦合或交流耦合的单相 HERIC。")
    configs = project.get(ROUTE, {})
    cfg = normalize_settings(configs.get(topology) if settings is None else settings)
    values = finite_values(topology, project["power"][topology])
    power = grid_branch_power(topology, values)
    selection = active_grid_control(values, power)
    algorithm = selection or 1
    record = project["channels"][POINT]
    sampling = dict(record["values"], sample_rate_hz=values["ac_fs_khz"] * 1000)
    mapping = mcu.inspect_bindings(project["mcu"], sampling_points(topology))[POINT]
    if mapping["status"] == "ok":
        chip = project["mcu"]["devices"][mapping["role"]]
        sampling.update(adc_ref_v=chip["adc_ref_v"], adc_bits=chip["adc_bits"])
    method = record["method"]
    estimate = math.sqrt(2) * abs(power) / (values["grid_v"] * values["pf"])
    span = max(cfg["fault_target_a"], estimate, abs(sampling["input_min"]), abs(sampling["input_max"]))
    front = _front_end(method, sampling, span)
    baseline = _run(values, power, algorithm, front, cfg)
    nominal = calculate("current", method, sampling)
    lookup = {item["label"]: item["value"] for item in nominal["metrics"]}
    baseline["metrics"]["noise_rms_a"] = lookup["中点输入折算 RMS"]
    cap = sampling.get("feedback_cap_nf")
    candidate = None
    if cap is not None:
        proposed = dict(sampling, feedback_cap_nf=cfg["candidate_cap_nf"])
        alternative = _front_end(method, proposed, span)
        candidate = baseline if cap == cfg["candidate_cap_nf"] else _run(values, power, algorithm, alternative, cfg)
        budget = calculate("current", method, proposed)
        candidate["metrics"]["noise_rms_a"] = next(item["value"] for item in budget["metrics"]
                                                    if item["label"] == "中点输入折算 RMS")
    return {
        "topology": topology, "settings": cfg, "power_w": power, "pcc_w": values["power_w"],
        "bus_v": values["bus_v"], "grid_v": values["grid_v"], "grid_hz": values["grid_hz"],
        "pwm_hz": values["ac_fs_khz"] * 1e3, "algorithm": grid_control_names(topology)[algorithm],
        "algorithm_defaulted": not selection, "mcu": mapping, "method": method, "cap_nf": cap,
        "channel": sampling, "adc_gain_v_a": front.gain, "adc_zero_v": front.zero,
        "input_checks": [item for item in nominal["checks"] if item["state"] in ("warn", "fail")],
        "baseline": baseline, "candidate": candidate,
    }
