"""Steady-state switching waveforms on a shared timebase for the PCS DC link."""
from __future__ import annotations

import math
import numpy as np

from .balance_model import balance_switching_waveform, calculate_balance
from .grid_control import simulate_grid_current
from .isolated_battery import battery_switching_waveform, calculate_isolated_battery
from .power_options import BATTERY_TOPOLOGIES, active_grid_control, phase_angles, split_link_offset_v

SAMPLES_PER_CARRIER = 48
MAX_SAMPLES = 600_000


def _carrier(time, frequency, phase=0.):
    return np.remainder(time * frequency + phase, 1.)


def _port_pulse(pulse, target, stage):
    """Match the stage's DC port power while preserving its pulse intervals."""
    mean = float(np.mean(pulse))
    if target == 0:
        return np.zeros_like(pulse)
    if mean == 0 or mean * target < 0:
        raise ValueError(f"{stage} 的导通脉冲分辨率不足。请检查占空比与载波频率。")
    return pulse * (target / mean)


def _boost(time, voltage, bus, inductance, frequency, current_mean, port_power, phase):
    if current_mean == 0:
        zero = np.zeros_like(time)
        return zero, zero, zero, "待机"
    duty = 1 - voltage / bus
    rise = voltage / (inductance * frequency)
    ripple = rise * duty
    carrier = _carrier(time, frequency, phase)
    if current_mean >= ripple / 2:
        on = carrier < duty
        triangle = np.where(on, carrier / duty, (1 - carrier) / (1 - duty))
        current = current_mean + ripple * (triangle - .5)
        return current, on, _port_pulse(np.where(on, 0., current), port_power / bus, "PV Boost"), "CCM"
    off_ratio = voltage / (bus - voltage)
    duty = math.sqrt(2 * current_mean / (rise * (1 + off_ratio)))
    off_duration = duty * off_ratio
    on = carrier < duty
    fall = (carrier >= duty) & (carrier < duty + off_duration)
    peak = rise * duty
    current = np.where(on, rise * carrier,
                       np.where(fall, peak * (1 - (carrier - duty) / off_duration), 0.))
    return current, on, _port_pulse(np.where(fall, current, 0.), port_power / bus, "PV Boost"), "DCM"


def _battery(time, values, bus_power, terminal_power, track, track_state):
    voltage, bus = values["low_v"], values["bus_v"]
    phases = int(values.get("phases", 1))
    current_mean = terminal_power / voltage / phases
    frequency = 1000 * values["dc_fs_khz"]
    duty = 1 - voltage / bus
    if not 0 < duty < 1:
        raise ValueError("BDC 波形需要电池端电压低于直流母线。")
    ripple = voltage * duty / (values["dc_l_uh"] * 1e-6 * frequency) if bus_power else 0.
    injection = np.zeros_like(time)
    terminal = np.zeros_like(time)
    for index, angle in enumerate(phase_angles(values, phases)):
        carrier = _carrier(time, frequency, angle / 360)
        high_on = (carrier >= duty) & bool(bus_power)
        triangle = np.where(carrier < duty, carrier / duty, (1 - carrier) / (1 - duty))
        current = current_mean + ripple * (triangle - .5)
        terminal += current
        injection += np.where(high_on, current, 0.)
        track(f"bdc{index+1}_inductor_a", f"BDC 相 {index+1} 电感电流", "A", "battery", current)
        track(f"bdc{index+1}_switch_v", f"BDC 相 {index+1} 半桥节点", "V", "battery", bus * high_on)
        state = np.where(high_on, 1, -1).astype(np.int8) if bus_power else np.zeros_like(carrier, dtype=np.int8)
        track_state(f"bdc{index+1}_state", f"BDC 相 {index+1} 半桥状态", "battery", state,
                    {-1: "接 DC−", 0: "停机", 1: "接 DC+"})
    track("battery_terminal_a", "电池端总电流（放电为正）", "A", "battery", terminal)
    return _port_pulse(injection, bus_power / bus, "BDC"), abs(current_mean) < ripple / 2


def _isolated_battery(time, values, port_power, state, track):
    count = state["total_modules"]
    injection = np.zeros_like(time)
    terminal = np.zeros_like(time)
    names = {"tank_current_a": ("换流支路电流（高压侧参考）", "A"),
             "bus_bridge_v": ("高压桥差模电压", "V"), "battery_bridge_v": ("电池桥差模电压", "V")}
    for index, angle in enumerate(phase_angles(values, count), 1):
        traces = battery_switching_waveform(state, time, phase_deg=angle)
        injection += traces["bus_current_a"]
        terminal += traces["battery_current_a"]
        for key, (name, unit) in names.items():
            track(f"bdc{index}_{key}", f"模块{index} {name}", unit, "battery", traces[key])
        if state["kind"] == "dab" and index == 1:
            for key, label, voltage, current_key in (
                ("hv", "高压桥", state["bus_v"], "bus_current_a"),
                ("lv", "电池桥", state["battery_v"], "battery_current_a"),
            ):
                track(f"dab_{key}_kw", f"模块1 {label}瞬时功率（放电为正）", "kW", "battery",
                      traces[current_key] * (voltage / 1000))
    # Match the terminal power budget while preserving the sum of the module ripples.
    terminal += state["terminal_power_w"] / values["low_v"] - float(np.mean(terminal))
    track("battery_terminal_a", "电池端总电流（放电为正）", "A", "battery", terminal)
    return _port_pulse(injection, port_power / values["bus_v"], state["kind"].upper())


def _ideal_ac_phasors(values, phases, phase_voltage, power_ac, angular):
    pf = values["pf"]
    q = abs(power_ac) * math.sqrt(max(0., 1 / pf**2 - 1))
    grid_current = complex(power_ac, -q) / (phases * phase_voltage)
    l1, l2 = values["ac_l1_uh"] * 1e-6, values["ac_l2_uh"] * 1e-6
    copper = values["ac_copper_mohm"] * 1e-3
    if phases == 3:
        cap = values["ac_cf_uf"] * 1e-6
        node = phase_voltage + (copper / 2 + angular * l2) * grid_current
        cf = node / (values["ac_rd_ohm"] + 1 / (angular * cap)) if power_ac else 0.
        bridge_current = grid_current + cf
        bridge_voltage = node + (copper / 2 + angular * l1) * bridge_current
    else:
        bridge_current = grid_current
        bridge_voltage = phase_voltage + (copper + angular * (l1 + l2)) * grid_current
    return grid_current, bridge_voltage, bridge_current


def _inverter(time, values, topology, power_ac, power_dc, track, track_state, control_cache, *, step_demo=False):
    bus = values["bus_v"]
    phases = 3 if topology.endswith("three") else 1
    phase_voltage = values["grid_v"] / math.sqrt(phases)
    l1 = values["ac_l1_uh"] * 1e-6
    angular = 2j * math.pi * values["grid_hz"]
    algorithm = active_grid_control(values, power_ac) if power_ac else 0
    if algorithm:
        # The loss iteration changes DC port losses but uses the same AC problem and uniform time grid.
        key = (topology, power_ac, algorithm, step_demo, tuple(sorted(values.items())), time.size, time[0], time[-1])
        loop = control_cache.get(key) if control_cache is not None else None
        if loop is None:
            loop = simulate_grid_current(topology, values, power_ac, algorithm, time, step_demo=step_demo)
            if control_cache is not None:
                control_cache[key] = loop
    else:
        loop = None
        grid_current, bridge_voltage, bridge_current = _ideal_ac_phasors(values, phases, phase_voltage, power_ac, angular)
    rotor = np.exp(angular * time)
    differential_factor = 2 if topology in ("pcs", "single") else 1
    frequency = values["ac_fs_khz"] * 1000 * differential_factor
    cycle = _carrier(time, frequency, values.get("ac_phase_deg", 0.) / 360 * differential_factor)
    carrier = 2 * np.abs(cycle - .5)
    upper, lower = np.zeros_like(time), np.zeros_like(time)
    delivered_ac = np.zeros_like(time)
    clipped = bool(loop and loop["clipped"])
    imbalance = -split_link_offset_v(values)
    rail_p = bus / 2 + imbalance if phases == 3 else bus
    rail_n = bus / 2 - imbalance if phases == 3 else bus
    if min(rail_p, rail_n) <= 0:
        raise ValueError("T 型波形需要两个直流半母线电压均为正。")
    if phases == 3:
        zero_state = "O 接 M"
    elif topology in ("heric", "dc_single", "ac_single"):
        zero_state = "交流旁路续流"
    else:
        zero_state = "零电平"
    bridge_levels = {-1: "N 负电平", 0: zero_state, 1: "P 正电平", 2: "停机"}
    bridge_traces = []
    for index in range(phases):
        phasor = rotor * np.exp(-2j * math.pi * index / phases)
        grid_v = math.sqrt(2) * phase_voltage * phasor.real
        suffix = "" if index == 0 else "_" + "ABC"[index].lower()
        phase_name = "" if phases == 1 else " " + "ABC"[index] + " 相"
        if loop is None:
            grid_i = math.sqrt(2) * (grid_current * phasor).real
            reference = math.sqrt(2) * (bridge_voltage * phasor).real
            current = math.sqrt(2) * (bridge_current * phasor).real
        else:
            current = grid_i = loop["current_a"][index]
            reference = loop["voltage_cmd_v"][index]
            setpoint = loop["reference_a"][index]
            track("grid_ref_a" + suffix, "电流给定" + phase_name, "A", "control", setpoint)
            track("grid_error_a" + suffix, "电流给定 − 反馈" + phase_name, "A", "control", setpoint - grid_i)
            track("bridge_cmd_v" + suffix, "桥臂电压指令" + phase_name, "V", "control", reference)
        step = np.where(reference >= 0, rail_p, rail_n)
        duty = np.abs(reference) / step if power_ac else np.zeros_like(time)
        clipped |= bool(np.max(duty) > 1.)
        duty = np.minimum(duty, 1.)
        active = carrier < duty
        positive, negative = active & (reference >= 0), active & (reference < 0)
        switched_v = rail_p * positive - rail_n * negative
        delivered_ac += grid_v * grid_i
        if loop is not None:
            track("grid_modulation" + suffix, "带符号调制比" + phase_name, "p.u.", "control", np.sign(reference) * duty)
        track("grid_v" + suffix, "PCS 并网支路电压" + phase_name, "V", "grid", grid_v)
        track("grid_a" + suffix, "PCS 并网支路电流" + phase_name, "A", "grid", grid_i)
        track("bridge_v" + suffix, "桥臂 PWM 电压" + phase_name, "V", "grid", switched_v)
        state = positive.astype(np.int8) - negative.astype(np.int8) if power_ac else np.full_like(cycle, 2, dtype=np.int8)
        track_state("bridge_state" + suffix, "桥臂 PWM 状态" + phase_name, "grid", state, bridge_levels)
        # Integrate the centered active interval minus its volt-second average.
        # The first-order perturbation is periodic and antisymmetric each carrier.
        active_start = .5 * (1 - duty)
        pulses = np.minimum(np.maximum(cycle - active_start, 0.), duty)
        ripple = np.sign(reference) * step / (l1 * frequency) * (pulses - duty * cycle)
        bridge_traces.append((suffix, phase_name, positive, negative, current, ripple))

    # Floating three-wire filter star: only differential current can flow.
    common_ripple = sum(trace[-1] for trace in bridge_traces) / phases if phases == 3 else 0.
    for suffix, phase_name, positive, negative, fundamental, ripple in bridge_traces:
        current = fundamental + ripple - common_ripple
        upper += np.where(positive, current, 0.)
        lower -= np.where(negative, current, 0.)
        track("bridge_a" + suffix, "桥侧 L1 电流" + phase_name, "A", "grid", current)

    track("grid_power_w", "PCS 并网支路瞬时有功", "W", "grid", delivered_ac)
    neutral = lower - upper if phases == 3 else None
    if phases == 1:
        upper = upper + lower
        lower = upper
    control = None
    if loop is not None:
        measured = float(np.mean(delivered_ac))
        control = {"algorithm": algorithm, "power_ref_w": power_ac, "power_measured_w": measured,
                   **{key: loop[key] for key in ("tracking_rms_a", "sample_hz", "bandwidth_hz", "clipped")}}
        # Preserve the specified nominal loss, but retain the AC tracking deficit in the DC link.
        power_dc += measured - power_ac
    target = power_dc / bus
    upper_bias, lower_bias = float(target - np.mean(upper)), float(target - np.mean(lower))
    return upper + upper_bias, lower + lower_bias, neutral, upper_bias, lower_bias, clipped, control


def add_control_step_window(topology, values, waveforms):
    """Add the AC-only teaching experiment after the DC-link loss iteration."""
    control = waveforms["control"]
    if not control or "control_step" in waveforms["windows"]:
        return
    cycle = 1 / values["grid_hz"]
    step = cycle / 2
    ts = 1 / control["sample_hz"]
    tau = 1 / (2 * math.pi * control["bandwidth_hz"]) if control["bandwidth_hz"] else ts
    before = min(.2 * cycle, 12 * ts)
    after = min(.45 * cycle, max(36 * ts, 5 * tau))
    carrier_factor = 2 if topology in ("pcs", "single") else 1
    dt = max(ts / (SAMPLES_PER_CARRIER * carrier_factor), (before + after) / 4094)
    time = step + dt * np.arange(-math.floor(before / dt), math.floor(after / dt) + 1)
    series, animation = {}, {}

    def track(key, label, unit, group, data):
        series[key] = {"label": label, "unit": unit, "group": group, "values": data.tolist()}

    def track_state(key, label, group, data, levels):
        animation[key] = {"label": label, "unit": "状态", "group": group, "values": data.tolist(), "levels": levels}

    power = control["power_ref_w"]
    *_, step_control = _inverter(time, values, topology, power, power, track, track_state, None, step_demo=True)
    waveforms["windows"]["control_step"] = {
        "time_s": time.tolist(), "step_time_s": step, "clipped": step_control["clipped"],
        "series": series, "animation": animation,
    }


def _voltage(current, dt, capacitance, nominal, esr):
    charge = (np.cumsum(current) - .5 * current) * dt
    return nominal + (charge - np.mean(charge)) / capacitance + esr * current


def _cap(ref, current, voltage, esr):
    rms = float(np.sqrt(np.mean(current**2)))
    return {"ref": ref, "rms_a": rms, "esr_mohm": esr * 1000, "loss_w": esr * rms**2,
            "v_min": float(np.min(voltage)), "v_max": float(np.max(voltage)), "v_pp": float(np.ptp(voltage))}


def calculate_waveforms(topology, values, operating_point, *, control_cache=None):
    """Synthesize named stage currents and the shared DC-link response.

    Inverter DC power is positive out of the DC link. PV and BDC power are
    positive into the DC link. Capacitor heating is a full-link equivalent sink.
    """
    v = values
    op = operating_point
    has_grid = topology not in ("pv", "battery")
    has_pv = topology.startswith("dc_") or topology == "pv"
    has_battery = topology not in ("single", "heric", "pv")
    split = topology.endswith("three")
    balancing = split and bool(v.get("balance_enabled"))
    balance = None
    frequencies = []
    if has_grid:
        frequencies.append(v["ac_fs_khz"] * (2000 if topology in ("pcs", "single") else 1000))
    if has_battery:
        frequencies.append(v["dc_fs_khz"] * 1000)
    if has_pv:
        frequencies.append(v.get("pv_fs_khz", v.get("dc_fs_khz")) * 1000)
    if balancing:
        frequencies.append(v["balance_fs_khz"] * 1000)
    duration = 1 / v["grid_hz"] if has_grid else 64 / max(frequencies)
    sample_count = max(1024, math.ceil(duration * max(frequencies) * SAMPLES_PER_CARRIER))
    if sample_count > MAX_SAMPLES:
        raise ValueError("开关频率与工频跨度超过波形模型的时间网格容量。请缩小频率跨度后重新计算。")
    dt = duration / sample_count
    time = (np.arange(sample_count) + .5) * dt
    bus = v["bus_v"]
    offset = split_link_offset_v(v)
    upper_port_fraction = .5 - offset / bus if balancing else .5
    lower_port_fraction = 1 - upper_port_fraction
    esr = v.get("bus_esr_mohm", 0.) * 1e-3
    cap_eq = v["bus_cap_uf"] * 1e-6
    zero = np.zeros_like(time)
    signals = {}
    animation = {}

    def track(key, label, unit, group, data):
        signals[key] = (label, unit, group, data)

    def track_state(key, label, group, data, levels):
        animation[key] = (label, group, data, levels)

    notes = [
        "同一时轴重建各级 PWM 导通区间。调制采用名义母线电压。",
        "电容电流按有符号瞬时电流相加。ΔV=∫I_C dt/C + I_C·ESR，ESR 取给定等效值。",
        "长窗口显示抽取样本，开关细节见载波窗口。RMS、损耗及峰峰值采用全分辨率数据。",
    ]
    if has_pv or has_battery:
        notes.append("PV 与 BDC 的注入脉冲按效率设定的端口平均功率归一化，电感电流保留其伏秒计算值。")
    pv_current = zero
    if has_pv:
        pv_efficiency = v.get("pv_eta", v.get("dc_eta", 100.)) / 100
        pv_total = v.get("pv_power_w", v["power_w"] / pv_efficiency)
        pv_output = op.get("pv_bus_power_w", pv_total * pv_efficiency)
        pv1_share = v.get("pv1_share_pct", 100.) / 100
        pv1_voltage = v.get("pv_low_v", v.get("low_v"))
        pv_frequency = v.get("pv_fs_khz", v.get("dc_fs_khz")) * 1000
        pv_inductance = v.get("pv_l_uh", v.get("dc_l_uh")) * 1e-6
        pv1_phase = v.get("pv_phase_deg", 0.)
        inputs = [(pv1_share, pv1_voltage, pv1_phase)]
        if topology != "pv":
            inputs.append((1 - pv1_share, v.get("pv2_low_v") or pv1_voltage,
                           pv1_phase + v.get("pv2_phase_deg", 180.)))
        for index, (share, voltage, phase) in enumerate(inputs, 1):
            if pv_total * share and not 0 < voltage < bus:
                raise ValueError(f"PV{index} 波形需要 MPP 电压低于直流母线。")
            inductor, gated, injection, mode = _boost(time, voltage, bus, pv_inductance, pv_frequency,
                                                      pv_total * share / voltage, pv_output * share, phase / 360)
            pv_current = pv_current + injection
            track(f"pv{index}_a", f"PV{index} 注入母线", "A", "pv", injection)
            track(f"pv{index}_inductor_a", f"PV{index} 电感电流", "A", "pv", inductor)
            track(f"pv{index}_gate", f"PV{index} 低侧开关状态", "状态", "pv", gated)
            track(f"pv{index}_switch_v", f"PV{index} 开关节点电压", "V", "pv",
                  np.where(gated, 0., np.where(injection > 0, bus, voltage)))
            state = np.where(gated, 1, np.where(injection > 0, -1, 0)).astype(np.int8)
            track_state(f"pv{index}_state", f"PV{index} Boost 工作状态", "pv", state,
                        {-1: "二极管向母线送能", 0: "零电流／停机", 1: "低侧管导通储能"})
            notes.append(f"PV{index} 波形工作模式 {mode}。")
        track("pv_a", "PV 汇总注入母线", "A", "bus", pv_current)
    elif topology.startswith("ac_"):
        notes.append("外部 PV 通过 PCC 改变 PCS 交流支路工作点。储能直流母线由 BDC 和逆变级共享。")

    if has_battery:
        battery_power = op["battery_bus_power_w"]
        terminal_power = op.get("battery_terminal_power_w")
        if terminal_power is None:
            efficiency = v["dc_eta"] / 100 if battery_power >= 0 else v.get("dc_charge_eta", v["dc_eta"]) / 100
            terminal_power = battery_power / efficiency if battery_power >= 0 else battery_power * efficiency
        battery_topology = BATTERY_TOPOLOGIES[int(v.get("battery_topology", 0))]
        if battery_topology == "buck_boost":
            bdc_current, crosses_zero = _battery(time, v, battery_power, terminal_power, track, track_state)
        else:
            state = op.get("isolated_battery")
            if state is None:
                state = calculate_isolated_battery(battery_topology, v, battery_power, terminal_power)["state"]
            bdc_current = _isolated_battery(time, v, battery_power, state, track)
            crosses_zero = False
            notes.append(f"{battery_topology.upper()} 的隔离模块按各自载波初相叠加高压桥电流，"
                         "合成均值按电池母线侧有功归一。")
        track("bdc_a", "BDC 汇总注入母线", "A", "bus", bdc_current)
        if crosses_zero:
            notes.append("BDC 电流过零，波形按同步强制连续导通建模。")
    else:
        battery_power, bdc_current = 0., zero

    cap_heat = op.get("capacitor_loss_w", 0.)
    control = None
    clipped = False
    if has_grid:
        upper_inv, lower_inv, neutral, upper_bias, lower_bias, clipped, control = _inverter(
            time, v, topology, op["grid_power_w"], op["inverter_dc_power_w"], track, track_state, control_cache)
        if control:
            notes.extend((
                "闭环按单器件载波更新电压指令，驱动此处 PWM 与拓扑动画。网侧反馈采用 "
                "L1+L2 及铜阻的低频等效模型，网压相角理想已知，桥侧电流叠加 L1 的载波纹波。",
                "交流有功由网压和反馈电流逐点相乘并按相求和。母线桥电流的均值按实算交流有功加设定工作点损耗校正，"
                "设定功率与实算功率的差进入母线平均电流差额。",
            ))
            if clipped:
                notes.append("闭环电压指令达到母线轨限幅，反馈电流、功率差和开关占用均取限幅后的计算值。")
        else:
            if clipped:
                notes.append("PWM 参考量达到母线限幅。开关占用按饱和值显示，基波电流及平均功率取设定工况。")
            notes.append("桥端口电流叠加常量匹配输入的稳态端口功率。功率口径包含各级损耗及有限样本偏差。")
        if balancing:
            # Keep common-mode power normalization while retaining the original midpoint current.
            common_bias = upper_port_fraction * upper_bias + lower_port_fraction * lower_bias
            upper_inv += common_bias - upper_bias
            lower_inv += common_bias - lower_bias
            upper_bias = lower_bias = common_bias
        notes.append("桥侧 L1 开关纹波按每载波伏秒积分。三相三线制移除纹波的零序分量。")
        if topology in ("pcs", "single"):
            notes.append("H4 波形按全桥单极性调制重建，差模电平重复频率为器件载波的两倍。")
        if not has_battery:
            bdc_current = np.full_like(time, (op["inverter_dc_power_w"] + cap_heat) / bus)
            track("dc_source_a", "独立直流源恒定供电", "A", "bus", bdc_current)
    else:
        bus_source_power = pv_output if has_pv else battery_power
        upper_inv = np.full_like(time, op.get("inverter_dc_power_w", bus_source_power - cap_heat) / bus)
        lower_inv, neutral, upper_bias, lower_bias = upper_inv, None, 0., 0.

    equivalent_inv = (upper_inv + lower_inv) / 2
    track("inverter_a", "逆变级取自母线" if has_grid else "直流负载取自母线", "A", "bus", equivalent_inv)
    link_loss = cap_heat / bus
    track("link_loss_a", "电容损耗等效支路电流", "A", "bus", np.full_like(time, link_loss))
    balance_heat = op.get("balance_loss_w", 0.)
    if balancing:
        link_loss += balance_heat / bus
        track("balance_loss_a", "平衡桥损耗等效支路电流", "A", "bus", np.full_like(time, balance_heat / bus))
    pv_bdc_current = pv_current + bdc_current
    first = pv_bdc_current - upper_inv - link_loss
    second = pv_bdc_current - lower_inv - link_loss
    if balancing:
        balance = calculate_balance(v, float(np.mean(neutral)))
        branch = balance_switching_waveform(balance["state"], time)
        upper_draw = branch["upper_rail_draw_a"]
        lower_draw = branch["lower_rail_return_a"]
        # Account for the complete branch loss once through the full-link sink.
        # The common mean correction leaves the midpoint KCL intact at every sample.
        common_draw = float(np.mean(upper_port_fraction * upper_draw + lower_port_fraction * lower_draw))
        first -= upper_draw - common_draw
        second -= lower_draw - common_draw
        track("balance_inductor_a", "Lbal 电流（流入 M 为正）", "A", "balance", branch["inductor_a"])
        track("balance_switch_v", "平衡桥开关节点对 M 电压", "V", "balance", branch["switch_v"])
        track("balance_upper_gate", "平衡桥上管 PWM", "状态", "balance", branch["upper_gate"])
        track("balance_lower_gate", "平衡桥下管 PWM", "状态", "balance", branch["lower_gate"])
        track("midpoint_residual_a", "净中点电流（流出 M 为正）", "A", "bus",
              neutral - branch["midpoint_injection_a"])
    mean_residual = float(np.mean(upper_port_fraction * first + lower_port_fraction * second))
    upper_cap_i, lower_cap_i = first - np.mean(first), second - np.mean(second)
    cap_i = (upper_cap_i + lower_cap_i) / 2
    if abs(mean_residual) > 1e-6:
        notes.append("端口平均功率尚有差额。周期纹波用去除平均残差后的电流积分，平均差额列在结果中。")
    neutral_voltage_pp = 0.
    if split:
        upper_v = _voltage(upper_cap_i, dt, 2 * cap_eq, bus / 2 - offset, esr / 2)
        lower_v = _voltage(lower_cap_i, dt, 2 * cap_eq, bus / 2 + offset, esr / 2)
        bus_voltage = upper_v + lower_v
        neutral_v = (lower_v - upper_v) / 2
        neutral_voltage_pp = float(np.ptp(neutral_v))
        caps = [_cap("Cdc+", upper_cap_i, upper_v, esr / 2), _cap("Cdc−", lower_cap_i, lower_v, esr / 2)]
        track("upper_bus_v", "正半母线电压", "V", "bus", upper_v)
        track("lower_bus_v", "负半母线电压幅值", "V", "bus", lower_v)
        track("upper_cap_a", "正半母线电容电流", "A", "bus", upper_cap_i)
        track("lower_cap_a", "负半母线电容电流", "A", "bus", lower_cap_i)
        track("neutral_a", "T 型中点实际开关电流（流出为正）", "A", "bus", neutral)
        track("neutral_v", "中点相对母线算术中点的电压", "V", "bus", neutral_v)
        notes.append("T 型按 P/O/N 状态分别求上、下电容电流。分裂电容均为全母线串联等效容量的两倍，每只 ESR 取全母线的 1/2。")
        if balancing:
            notes.append("平衡桥上下管开关电流按中点 KCL 分别接入两半母线。功率回代按全母线等效损耗电流处理。")
            notes.append("周期纹波图围绕输入的中点工作偏移显示。平均净中点电流和电压漂移在工作点单独列出。")
        else:
            notes.append("平衡桥停用。周期纹波计算移除中点电流的直流分量，原始中点平均电流列于结果。")
    else:
        bus_voltage = _voltage(cap_i, dt, cap_eq, bus, esr)
        caps = [_cap("Cdc", cap_i, bus_voltage, esr)]
    track("bus_v", "直流母线端电压", "V", "bus", bus_voltage)
    track("cap_a", "全母线等效电容电流", "A", "bus", cap_i)
    if np.min(bus_voltage) <= 0 or any(cap["v_min"] <= 0 for cap in caps):
        notes.append("电容电压摆幅越过零电压，额定点线性纹波模型已超出适用域。")

    summary = {
        "voltage_min_v": float(np.min(bus_voltage)),
        "voltage_max_v": float(np.max(bus_voltage)),
        "voltage_pp_v": float(np.ptp(bus_voltage)),
        "cap_rms_a": float(np.sqrt(np.mean(cap_i**2))),
        "capacitor_loss_w": sum(cap["loss_w"] for cap in caps),
        "neutral_rms_a": float(np.sqrt(np.mean(neutral**2))) if split else 0.,
        "neutral_bias_a": float(np.mean(neutral)) if split else 0.,
        "midpoint_residual_a": float(np.mean(first - second)) if balancing else float(np.mean(neutral)) if split else 0.,
        "neutral_voltage_pp_v": neutral_voltage_pp,
        "inverter_upper_bias_a": upper_bias,
        "inverter_lower_bias_a": lower_bias,
        "mean_current_residual_a": mean_residual,
        "charge_residual_c": mean_residual * duration,
        "sample_count": sample_count,
        "sample_rate_hz": 1 / dt,
    }
    if not all(math.isfinite(value) for value in summary.values()):
        raise ValueError("波形结果超出数值范围，请检查母线、频率、功率及器件参数。")
    half_width = min(sample_count // 2, max(8, round(3 / min(frequencies) / dt)))
    center = sample_count // 2
    windows = {
        "line": np.linspace(0, sample_count - 1, min(2048, sample_count), dtype=int),
        "switching": np.linspace(center - half_width, center + half_width - 1, min(4096, 2 * half_width), dtype=int),
    }
    measured = ("bridge_a", "grid_a", "battery_terminal_a", "pv1_inductor_a", "pv2_inductor_a",
                "bus_v", "upper_bus_v", "lower_bus_v")
    input_extrema = {}
    for key in measured:
        if key in signals:
            data = signals[key][3]
            input_extrema[key] = (float(data.min()), float(data.max()))
    return {"summary": summary, "caps": caps, "notes": notes, "balance": balance, "control": control,
            "modulation_clipped": clipped,
            "input_extrema": input_extrema, "windows": {
        window: {
            "time_s": time[indices].tolist(),
            "series": {key: {"label": label, "unit": unit, "group": group, "values": data[indices].tolist()}
                       for key, (label, unit, group, data) in signals.items()},
            "animation": {key: {"label": label, "unit": "状态", "group": group,
                                "values": data[indices].tolist(), "levels": levels}
                          for key, (label, group, data, levels) in animation.items()},
        }
        for window, indices in windows.items()}}
