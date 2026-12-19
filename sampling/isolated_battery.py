"""Per-module isolated battery bridge sizing for SPS DAB and CLLC."""
from __future__ import annotations

import cmath
import math

from .power_options import phase_angles


def _field(key, label, unit, default, note, minimum=0., maximum=1e6):
    return {"key": key, "label": label, "unit": unit, "default": default,
            "note": note, "minimum": minimum, "maximum": maximum}


ISOLATED_FIELDS = (
    _field("dc_turns_ratio", "变压器匝比 n = N高压／N电池", "—", 0,
           "填 0 时按母线标称电压／电池标称电压估算。", 0., 100.),
    _field("dc_lv_switch_v", "电池侧桥臂开关额定电压", "V", 650,
           "采用电池侧实际器件额定阻断电压。", .01),
    _field("iso_hv_dcr_mohm", "隔离变换器高压侧串联热态电阻", "mΩ", 20,
           "高压侧物理绕组与串联磁件合计电阻，每模块输入。"),
    _field("iso_lv_dcr_mohm", "隔离变换器电池侧串联热态电阻", "mΩ", 12,
           "电池侧物理绕组与串联磁件合计电阻，每模块输入。"),
    _field("iso_core_w", "隔离变换器磁芯损耗", "W", 1.5,
           "每模块磁芯损耗合计，采用额定工况计算或测试。"),
    _field("dab_leakage_uh", "DAB 串联换流电感", "µH", 65,
           "折算至高压侧，合计变压器漏感和外置串联电感。", .01),
    _field("dab_hv_leg_nc", "DAB 高压桥单桥臂换流总电荷", "nC", 0,
           "填写该端口电压、温度下上下管 Qoss 与节点寄生电荷之和，含并管。0 表示待测。"),
    _field("dab_hv_dead_ns", "DAB 高压桥有效死区", "ns", 0,
           "填写扣除驱动及器件延迟后可用于节点换流的时间，0 表示待测。"),
    _field("dab_lv_leg_nc", "DAB 电池桥单桥臂换流总电荷", "nC", 0,
           "填写电池侧实值，包含上下管和寄生。按实际换流电压取值，0 表示待测。"),
    _field("dab_lv_dead_ns", "DAB 电池桥有效死区", "ns", 0,
           "填写电池侧节点实际可用于换流的时间，0 表示待测。"),
    _field("cllc_hv_l_uh", "CLLC 高压侧串联谐振电感", "µH", 20, "包含高压侧等效漏感。", .01),
    _field("cllc_hv_c_nf", "CLLC 高压侧串联谐振电容", "nF", 790, "填每个模块的有效容值。", .01),
    _field("cllc_lv_l_uh", "CLLC 电池侧串联谐振电感", "µH", 0,
           "填电池侧实值。填 0 使折算至高压侧后的 L 与高压侧匹配。"),
    _field("cllc_lv_c_nf", "CLLC 电池侧串联谐振电容", "nF", 0,
           "填电池侧实值。填 0 使折算至高压侧后的 C 与高压侧匹配。"),
    _field("cllc_lm_uh", "CLLC 变压器励磁电感", "µH", 200, "折算至高压侧。", .01),
    _field("cllc_gain_error_pct", "CLLC 标称点允许增益偏差", "%", 5,
           "比较指定开关频率下的基波预测与目标端口电压。", .01, 25.),
)

ISOLATED_DEFAULTS = {item["key"]: item["default"] for item in ISOLATED_FIELDS}
FUNDAMENTAL = 2 * math.sqrt(2) / math.pi


class _Results:
    def __init__(self, state):
        self.data = {"metrics": [], "checks": [], "components": [], "derivation": [], "state": state}

    def metric(self, label, value, unit, note):
        self.data["metrics"].append({"label": label, "value": value, "unit": unit, "note": note, "stage": "battery"})

    def check(self, label, passed, detail, state=None):
        self.data["checks"].append({"label": label, "state": state or ("pass" if passed else "fail"),
                                    "detail": detail, "stage": "battery"})

    def component(self, ref, value, note):
        self.data["components"].append({"ref": ref, "value": value, "note": note, "stage": "battery"})

    def explain(self, title, text):
        self.data["derivation"].append({"title": title, "text": text, "stage": "battery"})


def _square(cycle):
    return 1. if cycle % 1 < .5 else -1.


def _dab_current(bus, referred_battery, frequency, inductance, shift):
    # Use carrier cycles as the independent variable. A positive battery shift leads the high-side bridge.
    edges = sorted({0., .5, 1., (-shift) % 1., (.5 - shift) % 1.})
    values = [0.]
    for a, b in zip(edges, edges[1:]):
        midpoint = (a + b) / 2
        voltage = referred_battery * _square(midpoint + shift) - bus * _square(midpoint)
        values.append(values[-1] + voltage * (b - a) / (frequency * inductance))
    area = sum((a + b) / 2 * (x2 - x1) for a, b, x1, x2 in zip(values, values[1:], edges, edges[1:]))
    values = [value - area for value in values]
    square_mean = 0.
    abs_mean = 0.
    for i0, i1, x0, x1 in zip(values, values[1:], edges, edges[1:]):
        length = x1 - x0
        square_mean += length * (i0*i0 + i0*i1 + i1*i1) / 3
        a, b = abs(i0), abs(i1)
        piece = (a*a + b*b) / (2 * (a + b)) if i0*i1 < 0 else (a + b)/2
        abs_mean += length * piece
    return edges, values, math.sqrt(square_mean), max(map(abs, values)), abs_mean


def _store_currents(state, high_rms, low_rms, high_peak, low_peak, high_abs, low_abs):
    state.update(high_bridge_rms_a=high_rms, low_bridge_rms_a=low_rms,
                 high_switch_rms_a=high_rms / math.sqrt(2), low_switch_rms_a=low_rms / math.sqrt(2),
                 high_switch_avg_a=high_abs/2, low_switch_avg_a=low_abs/2,
                 high_switch_peak_a=high_peak, low_switch_peak_a=low_peak)


def _dab_parallel_ripple(state, values):
    """AC RMS of the summed bridge DC currents, integrating between every module edge."""
    import numpy as np

    phases = np.asarray(phase_angles(values, state["total_modules"])) / 360
    offsets = (phases - phases[0]) % 1
    edges = np.asarray(state["time_knots"])
    current = state["current_knots"]
    # Currents are continuous in the transformer. Bridge polarity can jump at either endpoint.
    bounds = np.unique(np.r_[0., ((edges[:-1, None] - offsets) % 1).ravel(), 1.])
    start, stop = bounds[:-1], bounds[1:]
    duration = stop - start
    mid = (start + duration / 2)[:, None] + offsets
    left = np.interp((start[:, None] + offsets) % 1, edges, current)
    right = np.interp((stop[:, None] + offsets) % 1, edges, current)
    result = []
    for shift, ratio, voltage in ((0., 1., state["bus_v"]),
                                  (state["phase_cycles"], state["turns_ratio"], state["battery_v"])):
        sign = np.where((mid + shift) % 1 < .5, ratio, -ratio)
        mean = state["bus_power_w"] / voltage
        a = np.sum(sign * left, axis=1) - mean
        b = np.sum(sign * right, axis=1) - mean
        result.append(math.sqrt(float(duration @ (a*a + a*b + b*b)) / 3))
    return result


def _dab_port_stress(values, state, report, mean_abs):
    """Positive assisted current charges the rising midpoint during the dead time."""
    power = state["bus_power_w"]
    if not state["feasible"]:
        report.check("DAB 端口与换流应力", False, "请求功率超出 SPS 可达范围，此工况没有稳态端口结果。", state="info")
        return
    shift, n = state["phase_cycles"], state["turns_ratio"]
    edges, current = state["time_knots"], state["current_knots"]
    aiding_hv, aiding_lv = current[0], -n * current[edges.index((-shift) % 1.)]
    rms_hv, rms_lv = _dab_parallel_ripple(state, values)
    per_module = abs(power) / state["total_modules"]
    ports = state["dab_ports"] = {}
    for key, label, voltage, ratio, aiding, ripple in (
        ("hv", "高压桥", state["bus_v"], 1., aiding_hv, rms_hv),
        ("lv", "电池桥", state["battery_v"], n, aiding_lv, rms_lv),
    ):
        # For a bipolar full bridge, |p(t)| = V_port * |i_winding(t)|.
        reverse_w = max(0., (voltage * ratio * mean_abs - per_module) / 2)
        port = ports[key] = dict(reverse_w_per_module=reverse_w, ripple_rms_a=ripple,
                                 aiding_a=aiding if power else None, charge_margin_nc=None)
        report.metric(f"DAB {label}周期平均回流功率／模块", reverse_w, "W",
                      "取瞬时功率与本工况净功率反向的部分，对完整开关周期积分。该量不计入损耗。")
        report.metric(f"DAB {label}并联端口开关纹波", ripple, "A RMS",
                      "按各模块实际载波相位先相加再去直流。端口外电流近似恒定时，这是端口旁路电容承受的开关分量。")
        if not power:
            continue
        report.metric(f"DAB {label}换流助向电流", aiding, "A",
                      "每模块、所在桥交流差模电压从负翻正的边沿。正值推动桥臂中点向目标电源轨换流。")
        if values.get("switch_device", 0) == 1:
            continue
        charge = values[f"dab_{key}_leg_nc"]
        dead = values[f"dab_{key}_dead_ns"]
        title = f"DAB {label}死区电荷初筛"
        if aiding <= 0:
            report.check(title, False, f"助向电流 {aiding:.4g} A，边沿电流方向或幅值不支持本次自然换流。")
        elif not charge or not dead:
            report.check(title, False, "请填入该桥臂的换流总电荷和有效死区。仅凭电流方向无法确认 ZVS。", state="info")
        else:
            margin = aiding * dead - charge
            port["charge_margin_nc"] = margin
            report.metric(f"DAB {label}死区电荷余量", margin, "nC", "按边沿电流在有效死区内恒定估算，每个换流桥臂单独核算。")
            detail = f"{aiding:.4g} A × {dead:g} ns − {charge:g} nC = {margin:.4g} nC。"
            short_interval_ns = abs(shift) / state["frequency_hz"] * 1e9
            if dead >= short_interval_ns:
                report.check(title, False, detail + "死区达到最短桥间沿距，恒流估算需用开关波形复核。", state="warn")
            else:
                report.check(title, margin >= 0, detail + "实际 ZVS 需核对 VDS 与栅极开通的先后。")
    report.explain("DAB 端口回流、纹波与换流方向",
                   "两端瞬时功率均以电池向母线为正。对每个桥取瞬时功率绝对值的周期平均，减去每模块净功率幅值再除以二，即得回流功率。"
                   "公共端口的纹波按各模块桥电流的实际边沿分段，去掉总平均后逐段积分平方。整机母线电容还要叠加逆变与 PV 等支路。"
                   "高压桥翻正时取流入高压桥的漏感电流，电池桥翻正时取相反方向并折回电池侧。关断待机没有换流边沿。")


def _dab(values, state, report):
    bus, battery, n, frequency, modules = (state[key] for key in
        ("bus_v", "battery_v", "turns_ratio", "frequency_hz", "total_modules"))
    power = state["bus_power_w"]
    inductance = values["dab_leakage_uh"] * 1e-6
    base_power = bus * (n * battery) / (frequency * inductance)
    limit = base_power * modules / 8
    power_norm = min(.125, abs(power) / modules / base_power)
    # Algebraically equivalent to (1 - sqrt(1 - 8*p))/4 with good resolution near zero.
    shift = math.copysign(2 * power_norm / (1 + math.sqrt(1 - 8*power_norm)), power)
    edges, current, rms, peak, absolute_mean = _dab_current(bus, n*battery, frequency, inductance, shift)
    if not power:
        current = [0.] * len(current)
        rms = peak = absolute_mean = 0.
    state.update(phase_cycles=shift, phase_shift_deg=shift*360, time_knots=edges, current_knots=current,
                 max_transfer_w=limit, feasible=abs(power) <= limit*(1 + 1e-12))
    state.update(high_switch_commutation_a=abs(current[0]),
                 low_switch_commutation_a=n*abs(current[edges.index((-shift) % 1.)]))
    _store_currents(state, rms, n*rms, peak, n*peak, absolute_mean, n*absolute_mean)
    report.metric("DAB 电池桥相对高压桥移相", shift*360, "°", "放电为正，充电为负，移相在 SPS 低相角支路求解。")
    report.metric("DAB SPS 总传输功率上限", limit, "W", "双桥 50% 方波、均流，|φ|=90° 时达到理想上限。")
    report.metric("DAB 漏感电流有效值／模块", rms, "A RMS", "高压侧折算的分段线性电流。")
    report.metric("DAB 漏感电流峰值／模块", peak, "A", "高压侧折算，峰值取每个换流时刻。")
    report.check("DAB SPS 移相可达性", state["feasible"],
                 f"需要 {abs(power):.4g} W，理想上限 {limit:.4g} W。")
    report.component("Lσ", f"{values['dab_leakage_uh']:g} µH", "含等效漏感，统一折算至高压侧。")
    report.explain("DAB 单移相与电流", "母线侧放电为正。每模块 P=V_bus·nV_bat·d(1−2|d|)/(f_s Lσ)，"
                   "d=φ/360°，n=N高压/N电池。漏感按 u_L=n·u_bat−u_bus 分段积分并消除电流直流偏置。"
                   "TI 双有源桥参考设计 TIDA-010054 https://www.ti.com/lit/ug/tidues0f/tidues0f.pdf")


def _tank(frequency, source, load, magnetizing, resistance):
    angular = math.tau * frequency
    z_source = 1j * (angular * source[0] - 1 / (angular * source[1]))
    z_out = resistance + 1j * (angular * load[0] - 1 / (angular * load[1]))
    z_mag = 1j * angular * magnetizing
    node = z_out * z_mag / (z_out + z_mag)
    z_total = node + z_source
    transfer = node / z_total * resistance / z_out
    return transfer, z_total


def _matched_frequency(gain_at, target, low, high, setpoint):
    closest = None
    previous = low
    left = gain_at(low) - target
    for index in range(1, 161):
        actual = low * (high/low) ** (index/160)
        right = gain_at(actual) - target
        if left * right <= 0:
            a, b, fa = previous, actual, left
            for _ in range(32):
                center = (a+b)/2
                fc = gain_at(center) - target
                if fa * fc > 0:
                    a, fa = center, fc
                else:
                    b = center
            candidate = (a+b)/2
            if closest is None or abs(candidate-setpoint) < abs(closest-setpoint):
                closest = candidate
        previous, left = actual, right
    return closest


def _cllc(values, state, report):
    bus, battery, n, frequency, modules = (state[key] for key in
        ("bus_v", "battery_v", "turns_ratio", "frequency_hz", "total_modules"))
    power = state["bus_power_w"]
    discharge = power >= 0
    lv_referred = n*battery
    high = (values["cllc_hv_l_uh"] * 1e-6, values["cllc_hv_c_nf"] * 1e-9)
    lv_l = values["cllc_lv_l_uh"] * 1e-6 or high[0]/n**2
    lv_c = values["cllc_lv_c_nf"] * 1e-9 or high[1]*n**2
    low = (lv_l*n**2, lv_c/n**2)
    magnetizing = values["cllc_lm_uh"] * 1e-6
    high_resonance = 1 / (math.tau * math.sqrt(high[0]*high[1]))
    low_resonance = 1 / (math.tau * math.sqrt(low[0]*low[1]))
    source, load = (low, high) if discharge else (high, low)
    input_voltage, output_voltage = (lv_referred, bus) if discharge else (bus, lv_referred)
    output_power = abs(power if discharge else state["terminal_power_w"]) / modules
    desired_gain = output_voltage/input_voltage

    state.update(cllc_discharging=discharge, feasible=True, input_i=(0., 0.), output_i=(0., 0.),
                 output_phase_rad=0., predicted_output_power_w=0., high_switch_commutation_a=0.,
                 low_switch_commutation_a=0.)
    high_rms = low_rms = high_peak = low_peak = 0.
    if output_power:
        resistance = (FUNDAMENTAL*output_voltage)**2/output_power
        gain, impedance = _tank(frequency, source, load, magnetizing, resistance)
        input_i = FUNDAMENTAL*input_voltage/impedance
        output_i = FUNDAMENTAL*input_voltage*gain/resistance
        error_pct = 100 * (abs(gain)/desired_gain - 1)
        state.update(input_i=(input_i.real, input_i.imag), output_i=(output_i.real, output_i.imag),
                     output_phase_rad=cmath.phase(gain), feasible=abs(error_pct) <= values["cllc_gain_error_pct"],
                     predicted_output_power_w=abs(output_i)**2*resistance*modules)
        high_rms, low_rms = (abs(output_i), n*abs(input_i)) if discharge else (abs(input_i), n*abs(output_i))
        high_peak, low_peak = math.sqrt(2)*high_rms, math.sqrt(2)*low_rms
        drive_edge = math.sqrt(2)*abs(input_i.imag)
        state["low_switch_commutation_a" if discharge else "high_switch_commutation_a"] = drive_edge*(n if discharge else 1)
        report.metric("CLLC 当前频率的预测增益", abs(gain), "—", "按方向选取激励桥和同步整流桥，统一折算至高压侧。")
        report.metric("CLLC 标称点所需增益", desired_gain, "—", "输出桥直流电压／输入桥直流电压，均在同一折算侧。")
        report.metric("CLLC 增益偏差", error_pct, "%", "预测比值相对标称目标的偏差。")
        report.metric("CLLC 输出电压预测", abs(gain)*input_voltage/(1 if discharge else n), "V",
                      "固定等效负载、实际输出侧的直流电压。")
        report.metric("CLLC 输出功率预测", state["predicted_output_power_w"], "W",
                      "按基波等效负载计算的各模块合计。")
        report.metric("CLLC 励磁电流有效值／模块", abs(input_i-output_i), "A RMS", "高压侧参考。")
        report.metric("CLLC 输入阻抗相角", math.degrees(cmath.phase(impedance)), "°",
                      "正相角表示基波输入呈感性，用于软开关方向筛查。")
        limit = values["cllc_gain_error_pct"]
        report.check("CLLC 标称点增益", state["feasible"], f"计算偏差 {error_pct:.4g}%，允许幅值 {limit:g}%。")
        report.check("CLLC 输入感性区域", impedance.imag > 0,
                     "基波阻抗相角为正时满足电流滞后的方向条件，软开关仍由实际换流电荷和死区决定。",
                     state=None if impedance.imag > 0 else "warn")
        candidate = _matched_frequency(lambda f: abs(_tank(f, source, load, magnetizing, resistance)[0]),
                                       desired_gain, min(high_resonance, low_resonance)*.55,
                                       max(high_resonance, low_resonance)*1.8, frequency)
        report.metric("CLLC 最近增益匹配频率", candidate/1000 if candidate else "搜索区间内无交点",
                      "kHz" if candidate else "", "在两侧串联谐振频率的 0.55～1.8 倍包络内扫描。")
        report.metric("CLLC 高压谐振电容峰值电压／模块", high_peak/(math.tau*frequency*high[1]), "V",
                      "按高压侧串联支路的基波峰值电流。")
        report.metric("CLLC 电池侧谐振电容峰值电压／模块", low_peak/(math.tau*frequency*lv_c), "V",
                      "按电池侧串联支路的基波峰值电流。")
    _store_currents(state, high_rms, low_rms, high_peak, low_peak,
                    FUNDAMENTAL*high_rms, FUNDAMENTAL*low_rms)
    report.metric("CLLC 高压侧串联谐振频率", high_resonance/1000, "kHz", "1/(2π√(Lr·Cr))。")
    report.metric("CLLC 电池侧串联谐振频率", low_resonance/1000, "kHz", "按电池侧实际 Lr、Cr。")
    report.component("LrH/CrH", f"{high[0]*1e6:.4g} µH / {high[1]*1e9:.4g} nF", "高压侧串联谐振支路。")
    report.component("LrB/CrB", f"{lv_l*1e6:.4g} µH / {lv_c*1e9:.4g} nF", "电池侧串联谐振支路。")
    report.component("Lm", f"{magnetizing*1e6:.4g} µH", "高压侧参考的励磁支路。")
    report.explain("CLLC 基波近似", "两侧全桥均按 50% 双极性方波计算基波有效值 2√2·Vdc/π。"
                   "负载等效电阻 R_ac=V_1,rms²/P，以目标输出端电压、功率定义。正反向互换激励与整流桥。"
                   "励磁电感与整流侧串联支路并联，输入侧串联支路参与分压。CLLC 名称在此包含变压器独立励磁电感。"
                   "TI 双向谐振双桥参考设计 https://www.ti.com/tool/TIDM-02002")


def calculate_isolated_battery(topology, values, bus_power_w, terminal_power_w=None, *, bus_high_v=None):
    """Return metrics and waveform state for the whole isolated battery stage."""
    if topology not in ("dab", "cllc"):
        raise ValueError("请选择 DAB 或 CLLC 隔离电池拓扑。")
    values = {**ISOLATED_DEFAULTS, **values}
    bus, battery = values["bus_v"], values["low_v"]
    modules = int(values.get("phases", 1))
    frequency = values["dc_fs_khz"] * 1000
    if not all(math.isfinite(number) and number > 0 for number in (bus, battery, modules, frequency)):
        raise ValueError("隔离电池拓扑需要正的端口电压、匝比、模块数和开关频率。")
    n = values["dc_turns_ratio"] or bus/battery
    if not math.isfinite(n) or n <= 0:
        raise ValueError("变压器高压侧与电池侧匝数比必须为正。")
    state = {"kind": topology, "bus_v": bus, "battery_v": battery, "turns_ratio": n,
             "frequency_hz": frequency, "total_modules": modules, "bus_power_w": bus_power_w,
             "terminal_power_w": bus_power_w if terminal_power_w is None else terminal_power_w}
    result = _Results(state)
    result.metric("隔离电池级模块开关频率", frequency/1000, "kHz", "每个模块两个全桥采用同一载波频率。")
    result.metric("隔离电池级并联模块数", modules, "个", "并联模块平均分配端口功率。")
    result.metric("隔离变压器匝比", n, "—", "高压侧匝数除以电池侧匝数。")
    result.component("T1…Tn" if modules > 1 else "T1", f"{n:.4g} : 1", "高压侧：电池侧。")
    if topology == "dab":
        _dab(values, state, result)
    else:
        _cllc(values, state, result)
    for side, voltage, rated, current_key, ref in (
        ("高压桥", bus if bus_high_v is None else bus_high_v, values["dc_mos_v"], "high", "QBH1–QBH4"),
        ("电池桥", battery, values["dc_lv_switch_v"], "low", "QBL1–QBL4"),
    ):
        stress = voltage + values["overshoot_v"]
        limit = rated * values["peak_allow_pct"]/100
        result.metric(f"{side}单管阻断电压包络", stress, "V", "端口最大电压与输入的换流过冲之和。")
        result.metric(f"{side}单管电流有效值", state[f"{current_key}_switch_rms_a"], "A RMS",
                      "按两桥 50% 对称驱动，基于单管半周期通流。")
        result.metric(f"{side}单管电流峰值", state[f"{current_key}_switch_peak_a"], "A", "不含寄生尖峰。")
        result.metric(f"{side}理想换流点电流幅值", state[f"{current_key}_switch_commutation_a"], "A",
                      "DAB 取桥臂方波跃变时的漏感电流。CLLC 取激励桥基波换流电流，整流侧按基波过零。")
        result.check(f"{side}单管降额耐压", stress <= limit, f"电压包络 {stress:.4g} V，降额限值 {limit:.4g} V。")
        result.component(ref, f"{rated:g} V", f"每模块 {side} 四只开关。")
    if topology == "dab":
        _dab_port_stress(values, state, result, 2 * state["high_switch_avg_a"])
    return result.data


def battery_switching_waveform(state, time_s, *, phase_deg=0.):
    """Return one module's signed port currents and physical differential bridge voltages."""
    import numpy as np

    if not state["feasible"]:
        raise ValueError(f"{state['kind'].upper()} 在当前参数下无法达到请求的工作点，请查看电池级校核。")
    cycles = np.remainder(np.asarray(time_s)*state["frequency_hz"] + phase_deg/360, 1.)
    high, low, n = (state[key] for key in ("bus_v", "battery_v", "turns_ratio"))
    if not state["bus_power_w"]:
        zero = np.zeros_like(cycles)
        return {key: zero for key in ("bus_current_a", "battery_current_a", "tank_current_a",
                                      "bus_bridge_v", "battery_bridge_v")}
    if state["kind"] == "dab":
        high_state = np.where(cycles < .5, 1., -1.)
        shifted = np.remainder(cycles + state["phase_cycles"], 1.)
        low_state = np.where(shifted < .5, 1., -1.)
        current = np.interp(cycles, state["time_knots"], state["current_knots"])
        bus_current = high_state * current
        battery_current = n * low_state * current
    else:
        angle = math.tau*cycles
        rotating = np.exp(1j*angle)
        input_wave = math.sqrt(2) * (complex(*state["input_i"])*rotating).real
        output_wave = math.sqrt(2) * (complex(*state["output_i"])*rotating).real
        source_state = np.where(np.cos(angle) >= 0, 1., -1.)
        load_state = np.where(np.cos(angle + state["output_phase_rad"]) >= 0, 1., -1.)
        if state["cllc_discharging"]:
            high_state, low_state = load_state, source_state
            bus_current, battery_current, current = load_state*output_wave, n*source_state*input_wave, output_wave
        else:
            high_state, low_state = source_state, load_state
            bus_current, battery_current, current = -source_state*input_wave, -n*load_state*output_wave, -input_wave
    return {"bus_current_a": bus_current, "battery_current_a": battery_current, "tank_current_a": current,
            "bus_bridge_v": high*high_state, "battery_bridge_v": low*low_state}
