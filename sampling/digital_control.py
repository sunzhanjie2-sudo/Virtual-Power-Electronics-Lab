"""Sampled-data SIL for one PCS current loop. Times are ordered in integer picoseconds."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache
import math

import numpy as np

from . import adc_scan, mcu
from .current_chain import POINT, SUPPORTED, _front_end, lcl_matrix, state_transition
from .grid_control import _bandwidth, _resonator, resonator_coefficients
from .power_quality import one_cycle
from .model import METHODS
from .power_model import finite_values
from .power_options import active_grid_control, grid_branch_power

ROUTE = "digital_control"
TITLE = "控制器软件配置"
PS = 10**12
PS_PER_US = 10**6
ALGORITHMS = {"project": "跟随主功率设置", "pr": "准 PR 电流环", "p": "比例电流环", "deadbeat": "预测死拍电流环",
              "multi_pr": "多谐波准 PR 电流环"}
PR_DEFAULTS = {1: 12., 3: 0., 5: 8., 7: 0.}
PROFILES = {"step": "50% → 100% 有功阶跃", "steady": "恒定功率指令"}
EDGES = {"zero": "载波谷底 ZERO", "period": "载波峰顶 PERIOD"}
CHOICES = {"algorithm": ALGORITHMS, "profile": PROFILES, "load_edge": EDGES}
FIELDS = (
    ("extra_us", "ISR 附加耗时", "µs", 0., 0., 10000.),
    ("bandwidth_hz", "电流环带宽", "Hz", 0., 0., 1e6),
    ("pwm_counts", "PWM 满幅计数", "计数", 2000, 2, 65535),
    ("limit_pct", "调制度上限", "%", 98., 1., 100.),
    ("grid_h5_pct", "网压五次谐波 / 基波", "%", 0., 0., 25.),
)
METHOD = (
    "IINV 测量 HERIC 桥侧电感 L1 电流，向电网送电为正。电网以基波正向过零同步，可叠加五次谐波。直流母线固定在工程输入值。"
    "功率级为按实际占空比驱动的平均桥和含串联阻尼、电容、两侧铜阻的三状态 LCL。",
    "按 F7 的触发源、分频、ADC 核、序位和孔径末端取样。前端按所选电路的标称增益、反馈电容、带宽和外部 RC 传播，"
    "在孔径末端做静态量程与摆幅限制，再按绑定 MCU 的参考和位数量化。换路余量见 F7，开关纹波、过载恢复及随机噪声另行验证。",
    "IINV 转换完成进入中断。执行时间为 F7 处理预算加附加耗时。按单任务、无排队建模，忙时丢弃新请求。"
    "写影子寄存器须早于所选装载沿，同刻先装载旧值。两次装载之间多次写入时，仅最后一笔生效。",
    "比例增益取目标角带宽与两侧总电感的乘积。准 PR 的谐振项按工频 Tustin 离散化。预测死拍按两侧总电感反解一拍电压。"
    "算法保持标称采样周期的系数，电网电压和相位按理想同步前馈。调制指令按限幅和整数比较计数返回功率级。"
    "预测死拍使用原一拍模型，额外时延、丢拍及 LCL 谐振会影响其跟踪。",
    "多谐波准 PR 共用一次比例项，各阶谐振器独立递推，再相加。网压五次扰动从电网侧注入 LCL，"
    "前馈与指令只使用基波。按最后完整工频周期等间隔的电网电压和 L2 电流计算有符号 PF、基波位移因数与第 2 至 25 次 THD。",
    "运行六个工频周期，电网从正向过零启动，LCL 初态为零。阶跃在第 2.25 个周期发生。"
    "跟踪误差是最后一个工频周期内桥侧实际电流与桥侧参考之差的 RMS，并网有功取电网电压与 L2 电流乘积的均值。"
    "积分使用等间隔中点，每工频周期至少 1536 点，阶跃误差窗口为阶跃后的 0.1 个工频周期。"
)


def normalize(raw=None):
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise ValueError("控制器设置应为参数对象。")
    cfg = {}
    for key, options in CHOICES.items():
        choice = raw.get(key, next(iter(options)))
        if not isinstance(choice, str) or choice not in options:
            raise ValueError("控制器算法、试验工况或 PWM 装载沿无效。")
        cfg[key] = choice
    for key, label, unit, default, low, high in FIELDS:
        value = raw.get(key, default)
        try:
            if isinstance(value, bool):
                raise ValueError
            value = float(value)
        except (ValueError, TypeError, OverflowError):
            raise ValueError(f"{label}需要有限数值。") from None
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"{label}应为 {low:g}–{high:g} {unit}。")
        if key == "pwm_counts":
            if not value.is_integer():
                raise ValueError("PWM 满幅计数需要整数。")
            value = int(value)
        cfg[key] = value
    if "pr_branches" in raw or cfg["algorithm"] == "multi_pr":
        branches = raw.get("pr_branches", {})
        if not isinstance(branches, dict) or set(branches) - {str(h) for h in PR_DEFAULTS}:
            raise ValueError("准 PR 支路只支持 1、3、5、7 次。")
        cfg["pr_branches"] = {}
        for h, default in PR_DEFAULTS.items():
            item = branches.get(str(h), {})
            if not isinstance(item, dict) or set(item) - {"ratio", "width_hz"}:
                raise ValueError("准 PR 支路需要增益倍率与带宽。")
            parsed = {}
            for key, fallback in (("ratio", default), ("width_hz", 0.)):
                value = item.get(key, fallback)
                try:
                    if isinstance(value, bool): raise ValueError
                    value = float(value)
                except (ValueError, TypeError, OverflowError):
                    raise ValueError(f"{h} 次准 PR 系数应为有限数值。") from None
                if not 0 <= value <= 1000:
                    raise ValueError(f"{h} 次准 PR 的倍率与带宽应在 0 至 1000 之间。")
                parsed[key] = value
            cfg["pr_branches"][str(h)] = parsed
    return cfg


@dataclass
class Conversion:
    capture: int
    ready: int
    finish: int | None = None
    load: int | None = None
    late: bool = False
    status: str = "窗外"
    code: int = 0
    compare: int | None = None


def _clock(rate, origin, end):
    count = max(0, math.ceil((end / PS - origin) * rate) + 1)
    return [tick for k in range(count) if 0 <= (tick := round((origin + k / rate) * PS)) <= end]


def _schedule(rate, pwm, trigger_origin, load_origin, capture_us, ready_us, wcet_us, duration, jitter=None, stall=None):
    """Plan exactly which conversion can change the active timer register."""
    end = round(duration * PS)
    # One extra carrier locates the first deadline even at the end of the recording.
    loads = _clock(pwm, load_origin, end + math.ceil(PS / pwm))
    captures = _clock(rate, trigger_origin + capture_us * 1e-6, end)
    samples, active = [], {}
    busy_until = -1
    for cap in captures:
        ready = cap + round((ready_us - capture_us) * PS_PER_US)
        event = Conversion(cap, ready)
        samples.append(event)
        if ready > end:
            continue
        if ready < busy_until:
            event.status = "忙丢样"
            continue
        elapsed = wcet_us + (jitter() if jitter else 0.)
        if stall:
            elapsed += stall(ready)
        event.finish = busy_until = ready + round(elapsed * PS_PER_US)
        target = bisect_right(loads, cap)
        event.late = event.finish >= loads[target]
        actual = bisect_right(loads, event.finish)
        if actual == len(loads) or loads[actual] > end:
            continue
        load = loads[actual]
        previous = active.get(load)
        if previous is not None:
            previous.status, previous.load = "被覆盖", None
        event.load, event.status = load, "延后装载" if event.late else "已装载"
        active[load] = event
    return samples, active


class _Plant:
    """Continuous LCL, ideal grid oscillator and linear IINV path, with a held bridge voltage."""
    def __init__(self, values, front, h5_pct=0.):
        self.peak = math.sqrt(2) * values["grid_v"]
        omega = math.tau * values["grid_hz"]
        # The first six states are i1, vC, i2, held voltage, sin(wt), cos(wt).
        poles = (front.slow_tau, front.fast_tau, front.rc_tau)
        self.h5_peak = self.peak * h5_pct / 100
        index = 8 if h5_pct else 6
        size = index + sum(tau > 0 for tau in poles)
        system = np.zeros((size, size))
        system[:3, :5] = lcl_matrix(values)
        system[:3, 4] *= self.peak
        system[4, 5], system[5, 4] = omega, -omega
        if h5_pct:
            system[:3, 6] = system[:3, 4] * (h5_pct / 100)
            system[6, 7], system[7, 6] = 5 * omega, -5 * omega
        source = np.zeros(size)
        source[0] = 1.
        for number, tau in enumerate(poles):
            if tau > 0:
                system[index] = source / tau
                system[index, index] = -1 / tau
                feedthrough = front.zero_tau / tau if number == 0 else 0.
                source = source * feedthrough
                source[index] = 1 - feedthrough
                index += 1
        self.pickoff = source
        self.state = np.zeros(size)
        self.state[5] = 1.
        if h5_pct:
            self.state[7] = 1.
        self.tick = 0
        self.system = system
        # Typical synchronised clocks reuse only a handful of transition matrices.
        self.transition = lru_cache(maxsize=512)(lambda dt: state_transition(system, dt / PS))

    def advance(self, tick):
        if tick != self.tick:
            self.state = self.transition(tick - self.tick) @ self.state
            self.tick = tick

    def grid_voltage(self):
        fundamental = self.state[4] * self.peak
        return fundamental + self.state[6] * self.h5_peak if self.h5_peak else fundamental


def _bridge_reference(values, power):
    omega = math.tau * values["grid_hz"]
    peak = math.sqrt(2) * values["grid_v"]
    reactive = abs(power) * math.sqrt(max(0., 1 / values["pf"]**2 - 1))
    grid = 2 * complex(power, -reactive) / peak
    z2 = complex(values["ac_copper_mohm"] * .0005, omega * values["ac_l2_uh"] * 1e-6)
    zc = complex(values["ac_rd_ohm"], -1 / (omega * values["ac_cf_uf"] * 1e-6))
    return grid + (peak + z2 * grid) / zc


def simulate(data, raw=None, *, capture_vectors=False, bench=None):
    from .project import sampling_points
    top = data["topology"]
    if top not in SUPPORTED:
        raise ValueError("数字闭环当前使用直流或交流耦合的单相 HERIC 以及 IINV 测点。")
    cfg = normalize(data.get(ROUTE, {}).get(top) if raw is None else raw)
    v = finite_values(top, data["power"][top])
    cases = adc_scan.analyze(data, sampling_points(top))
    case, row = next((c, r) for c in cases.values() for r in c["rows"] if r.route == POINT)
    if not row.rank:
        raise ValueError("IINV 没有可用的 ADC 序位。请检查 MCU IO 绑定和 F7 扫描分配。")
    rate, pwm, line = row.rate_hz, v["ac_fs_khz"] * 1000, v["grid_hz"]
    if case["groups"][row.lane][-1].ready_us > 1e6 / rate + 1e-9:
        raise ValueError("IINV 所在 ADC 核的扫描跨越下一次触发，请在 F7 调整扫描。")
    if min(rate, pwm) < 16 * line:
        raise ValueError("此电流环模型要求 ADC 与 PWM 频率均至少为工频的 16 倍。")
    duration = 6 / line
    if duration * max(rate, pwm) > 30000:
        raise ValueError("六个工频周期超过 30000 个 ADC 或 PWM 周期，请缩小仿真频率跨度。")
    sc = case["config"]
    wcet = sc["firmware_us"] + cfg["extra_us"]
    phase_key = {"grid": "ac_phase_deg", "pv": "pv_phase_deg", "battery": "bdc_phase_deg"}.get(sc["trigger"])
    origin = ((-v.get(phase_key, 0.) / 360) % 1) / case["trigger_hz"]
    edge = .5 if cfg["load_edge"] == "period" else 0.
    load_origin = ((edge - v["ac_phase_deg"] / 360) % 1) / pwm
    probe = getattr(bench, "probe", None)
    samples, active = _schedule(rate, pwm, origin, load_origin, row.capture_us, row.ready_us, wcet, duration,
                                bench.isr_jitter if bench else None, probe.stall if probe else None)
    device = case["device"]
    record = data["channels"][POINT]
    values = dict(record["values"], adc_bits=device["adc_bits"], adc_ref_v=device["adc_ref_v"])
    front = _front_end(record["method"], values, max(abs(values["input_min"]), abs(values["input_max"])), require_trip=False)
    if front.rails[0] >= device["adc_ref_v"]:
        raise ValueError("IINV 前端输出下限已达到 MCU 的 ADC 满量程，请检查摆幅与参考电压。")
    switching = bench is not None and bench.switching
    plant_values = v if probe is None else {**v, **probe.hardware}
    if switching:
        from .sil_plant import SwitchingPlant
        plant = SwitchingPlant(plant_values, front, cfg["grid_h5_pct"], bench.env)
    else:
        plant = _Plant(plant_values, front, cfg["grid_h5_pct"])
    power = grid_branch_power(top, v)
    project_algorithm = active_grid_control(v, power)
    algorithm = cfg["algorithm"]
    if algorithm == "project":
        algorithm = "deadbeat" if project_algorithm == 2 else "pr"
    bandwidth = _bandwidth(dict(v, grid_control_bw_hz=cfg["bandwidth_hz"] or v["grid_control_bw_hz"]),
                           rate, 2 if algorithm == "deadbeat" else 1)
    omega = math.tau * line
    inductance = (v["ac_l1_uh"] + v["ac_l2_uh"]) * 1e-6
    kp = math.tau * bandwidth * inductance
    gain, b1, b2 = _resonator(1 / rate, omega, kp)
    branches = [(1, gain, b1, b2)] if algorithm == "pr" else []
    if algorithm == "multi_pr":
        for order in PR_DEFAULTS:
            entry = cfg["pr_branches"][str(order)]
            if entry["ratio"]:
                if order * line >= rate / 2:
                    raise ValueError(f"{order} 次谐振频率达到或超过 ADC 奈奎斯特频率。")
                width = entry["width_hz"] or line * .1
                if width >= rate / 2:
                    raise ValueError(f"{order} 次准 PR 带宽达到或超过 ADC 奈奎斯特频率。")
                coeff = resonator_coefficients(1/rate, order*omega, entry["ratio"]*kp, math.tau*width)
                branches.append((order, *coeff))
    def stable(a1, a2):
        return abs(a2) < 1 and 1 + a1 + a2 > 0 and 1 - a1 + a2 > 0
    for order, _, a1, a2 in branches:
        if not stable(a1, a2):
            raise ValueError(f"{order} 次支路的双精度极点达到单位圆，请调整带宽。")
    unsafe32 = [order for order, _, a1, a2 in branches
                if not stable(float(np.float32(a1)), float(np.float32(a2)))]
    copper = v["ac_copper_mohm"] * .001
    inductive_gain = inductance * rate
    step = round(2.25 / line * PS)
    full = _bridge_reference(v, power)
    before = _bridge_reference(v, power / 2) if cfg["profile"] == "step" else full

    def reference(tick):
        phasor = before if tick < step else full
        angle = omega * tick / PS
        return phasor.real * math.sin(angle) + phasor.imag * math.cos(angle)

    observed = [round(k * PS / (384 * line)) for k in range(6 * 384 + 1)]
    density = max(1536, math.ceil(4 * max(rate, pwm) / line))
    if switching:
        density = max(density, math.ceil(32 * pwm / line))
    final_window = {round((5 + (k + .5) / density) * PS / line) for k in range(density)}
    transient_window = set()
    if cfg["profile"] == "step":
        count = math.ceil(density / 10)
        transient_window = {step + round(.1 * (k + .5) / count * PS / line) for k in range(count)}
    captures = {e.capture: e for e in samples}
    conversions = {e.ready: e for e in samples if e.ready <= observed[-1]}
    watch = set(observed)
    switch_ticks = plant.observations(pwm, load_origin, duration, line) if switching else set()
    if probe:
        probe.configure(case, row, front, duration, switching)
    times = sorted(watch | captures.keys() | conversions.keys() | active.keys() | final_window | transient_window | switch_ticks)
    e1 = e2 = 0.
    history = [[0., 0.] for _ in branches]
    scale, limit = cfg["pwm_counts"], math.floor(cfg["pwm_counts"] * cfg["limit_pct"] / 100)
    if not limit:
        raise ValueError("当前计数和调制度上限只允许零输出，请提高其中一项。")
    fundamental = next((row[1:] for row in branches if row[0] == 1), (0., 0., 0.))
    coefficients = dict(adc_max_code=(1 << device["adc_bits"]) - 1, adc_lsb_v=front.lsb, zero_v=front.zero,
                        gain_v_a=front.gain, bus_v=v["bus_v"], pwm_counts=scale, compare_limit=limit,
                        kp=kp, pr_b0=fundamental[0], pr_a1=fundamental[1], pr_a2=fundamental[2],
                        copper_ohm=copper, l_times_fs=inductive_gain)
    sections = [dict(order=h, b0=b, a1=a1, a2=a2) for h, b, a1, a2 in branches]
    if bench:
        bench.controller.start(algorithm, sections, unsafe32, coefficients)
    if probe:
        probe.meta["coefficients"] = coefficients
    compare = limited = clipped = 0
    vectors = [] if capture_vectors else None
    last_read = None
    square_error = watts = step_square = 0.
    line_voltages, line_currents = [], []
    wave = {k: [] for k in ("time_ms", "reference_a", "bridge_a", "grid_a", "feedback_a", "duty_pct", "grid_v")}
    for tick in times:
        plant.advance(tick)
        if tick in active:
            compare = active[tick].compare
            if not switching:
                plant.state[3] = plant_values["bus_v"] * compare / scale
        if switching and tick in plant.carriers:
            drive = probe.drive(tick, compare) if probe else compare
            plant.carrier(tick, drive, scale, cfg["load_edge"])
        if tick in captures:
            event = captures[tick]
            current = float(plant.pickoff @ plant.state)
            bounded = max(-front.sensor_range, min(front.sensor_range, current))
            pin = front.zero + bounded * front.gain * (bench.gain_factor if bench else 1.)
            lo, hi = front.rails[0], min(front.rails[1], device["adc_ref_v"])
            adc_pin = max(lo, min(hi, pin)) + (bench.adc_error_lsb()*front.lsb if bench else 0.)
            clipped += int(bounded != current or not lo <= pin <= hi or not 0 <= adc_pin <= device["adc_ref_v"])
            event.code = (probe.acquire(event, adc_pin, float(plant.state[0]), current)
                          if probe else front.code(adc_pin))
        if tick in conversions:
            event = conversions[tick]
            if event.finish is not None:
                last_read = front.current(event.code * front.lsb)
                ref_now = reference(tick)
                error = ref_now - last_read
                grid_v = plant.peak * math.sin(omega * tick / PS)
                ref_next = reference(tick + round(PS / rate)) if bench or algorithm == "deadbeat" else ref_now
                if bench:
                    counts = bench.controller.step(event.code, ref_now, ref_next, grid_v)
                elif algorithm == "deadbeat":
                    wanted = grid_v + copper * last_read + inductive_gain * (ref_next - last_read)
                else:
                    resonant = 0.
                    for (_, b0, a1, a2), past in zip(branches, history):
                        y = b0 * (error - e2) - a1 * past[0] - a2 * past[1]
                        past[1], past[0] = past[0], y
                        resonant += y
                    wanted = grid_v + kp * error + resonant
                    e2, e1 = e1, error
                if not bench:
                    counts = round(wanted / v["bus_v"] * scale)
                event.compare = max(-limit, min(limit, counts))
                limited += int(abs(counts) >= limit if bench else abs(counts) > limit)
                if vectors is not None:
                    vectors.append((len(vectors) + 1, event.code, ref_now,
                                    ref_next, grid_v,
                                    event.compare, event.capture, event.ready, event.finish,
                                    event.load if event.load is not None else -1))
        if tick in final_window:
            square_error += (float(plant.state[0]) - reference(tick))**2
            line_voltages.append(float(plant.grid_voltage()))
            line_currents.append(float(plant.state[2]))
            watts += line_voltages[-1] * line_currents[-1]
        if tick in transient_window:
            step_square += (float(plant.state[0]) - reference(tick))**2
        if probe:
            probe.observe(tick, plant)
        if tick in watch:
            if switching:
                bench.bus_wave.append(plant.terminal())
            entry = (tick / 1e9, reference(tick), float(plant.state[0]), float(plant.state[2]),
                     last_read, 100 * compare / scale, float(plant.grid_voltage()))
            for series, value in zip(wave.values(), entry):
                series.append(value)
    if not math.isfinite(square_error + watts + step_square):
        raise ValueError("当前模型参数在观察窗内产生非有限结果，请复核采样增益、滤波与控制设置。")
    applied = [e for e in samples if e.load is not None]
    delays = [(e.load - e.capture) / PS_PER_US for e in applied]
    metrics = dict(target_w=power, grid_w=watts / len(final_window),
                   tracking_rms_a=math.sqrt(square_error / len(final_window)),
                   step_rms_a=math.sqrt(step_square / len(transient_window)) if transient_window else None,
                   samples=len(samples), applied=len(applied),
                   late=sum(e.late for e in samples), dropped=sum(e.status == "忙丢样" for e in samples),
                   overwritten=sum(e.status == "被覆盖" for e in samples), clipped=clipped, limited=limited,
                   delay_min_us=min(delays, default=None), delay_max_us=max(delays, default=None))
    info = dict(topology=top, role=row.role, chip=device["name"], pin=row.pin, lane=row.lane, rank=row.rank,
                trigger=sc["trigger"], sample_hz=rate, pwm_hz=pwm, line_hz=line, bandwidth_hz=bandwidth,
                kp=kp, algorithm=algorithm, wcet_us=wcet, base_us=sc["firmware_us"], capture_us=row.capture_us,
                ready_us=row.ready_us, bits=device["adc_bits"], ref_v=device["adc_ref_v"], lsb_a=front.lsb / front.gain,
                gain_v_a=front.gain, zero_v=front.zero,
                bus_v=v["bus_v"], grid_v=v["grid_v"], l1_uh=v["ac_l1_uh"], l2_uh=v["ac_l2_uh"],
                cf_uf=v["ac_cf_uf"], rd_ohm=v["ac_rd_ohm"], copper_mohm=v["ac_copper_mohm"],
                sensing=METHODS["current"][record["method"]]["title"],
                step_ms=step / 1e9 if cfg["profile"] == "step" else None)
    notes = list(row.notes)
    if unsafe32:
        notes.append(f"{unsafe32} 次谐振支路的系数转成单精度后极点达到单位圆。导出的包只允许编译双精度模式。")
    if cfg["algorithm"] == "project" and project_algorithm == 0:
        notes.append("主功率设置为理想基波参考，本试验台使用准 PR 执行闭环。")
    info["pr_sections"] = sections
    info["unstable_float32_orders"] = unsafe32
    result = dict(config=cfg, info=info, metrics=metrics, wave=wave, events=samples, notes=notes,
                  quality=one_cycle(line_voltages, line_currents))
    if bench:
        result["native"] = bench.outcome(plant, density)
    if capture_vectors:
        result["replay"] = dict(vectors=vectors, coefficients=coefficients)
    return result


def summary_rows(result):
    i, m = result["info"], result["metrics"]
    def shown(number):
        return "—" if number is None else f"{number:.3f}"
    return [
        ("控制算法", ALGORITHMS[i["algorithm"]]),
        ("直流母线 / 电网基波有效值", f"{i['bus_v']:g} V / {i['grid_v']:g} V · {i['line_hz']:g} Hz"),
        ("LCL 功率滤波器", f"L1 {i['l1_uh']:g} µH，L2 {i['l2_uh']:g} µH，Cf {i['cf_uf']:g} µF，"
                            f"Rd {i['rd_ohm']:g} Ω，绕组总 DCR {i['copper_mohm']:g} mΩ"),
        ("采样方法 / 标称传递", f"{i['sensing']} · {i['gain_v_a']*1000:g} mV/A · 零电流 {i['zero_v']:g} V"),
        ("IINV 反馈", f"{mcu.ROLES[i['role']]} · {i['chip']} · {i['pin']} · ADC {i['lane']} #{i['rank']}"),
        ("触发源", adc_scan.TRIGGERS[i["trigger"]]),
        ("ADC / PWM", f"{i['sample_hz']:g} Sa/s / {i['pwm_hz']:g} Hz"),
        ("ADC 分辨率", f"{i['bits']} bit / {i['ref_v']:g} V / {i['lsb_a']:.5g} A/LSB"),
        ("触发至采样 / 就绪", f"{i['capture_us']:.3f} / {i['ready_us']:.3f} µs"),
        ("ISR 总耗时", f"{i['wcet_us']:g} µs"),
        ("PWM 装载沿 / 满幅计数", f"{EDGES[result['config']['load_edge']]} / {result['config']['pwm_counts']}"),
        ("调制度上限 / 工况", f"{result['config']['limit_pct']:g}% / {PROFILES[result['config']['profile']]}"),
        ("带宽 / Kp", f"{i['bandwidth_hz']:g} Hz / {i['kp']:.5g} V/A" if i['algorithm'] != "deadbeat" else "预测死拍按电感反解"),
        ("最后一周波有功 / 指令", f"{m['grid_w']:.2f} / {m['target_w']:.2f} W"),
        ("桥侧跟踪误差 RMS", f"{m['tracking_rms_a']:.4f} A"),
        ("阶跃后 0.1 个工频周期误差 RMS", f"{m['step_rms_a']:.4f} A" if m['step_rms_a'] is not None else "恒定指令"),
        ("采样至装载延迟", f"{shown(m['delay_min_us'])} 至 {shown(m['delay_max_us'])} µs" if m['applied'] else "观察窗内无装载"),
        ("采样 / 生效 / 错过首沿", f"{m['samples']} / {m['applied']} / {m['late']}"),
        ("忙丢样 / 影子值被覆盖", f"{m['dropped']} / {m['overwritten']}"),
        ("模拟端削顶 / 调制限幅", f"{m['clipped']} / {m['limited']} 次"),
        ("准 PR 有效支路 / 网压五次注入", (", ".join(str(b["order"]) for b in i["pr_sections"]) or "无")
          + f" / {result['config']['grid_h5_pct']:g}%"),
        ("总 PF / 基波位移因数（送电为正）", f"{shown(result['quality']['pf'])} / {shown(result['quality']['dpf'])}"),
        ("并网电流 / 网压 THD（2 至 25 次）", f"{shown(result['quality']['i_thd_pct'])}% / {shown(result['quality']['v_thd_pct'])}%"),
    ]


EVENT_COLUMNS = ("采样 / µs", "就绪 / µs", "ISR 完成 / µs", "生效 / µs", "ADC 码", "比较计数", "结果", "错过首沿")
WAVE_COLUMNS = ("时间 / ms", "桥侧给定 / A", "桥侧电流 / A", "并网电流 / A", "ISR 反馈 / A", "有符号占空比 / %", "电网电压 / V")


def event_row(event):
    return (*(t / PS_PER_US if t is not None else None for t in
              (event.capture, event.ready, event.finish, event.load)), event.code, event.compare, event.status,
            ("是" if event.late else "否") if event.finish is not None else "—")
