"""Active neutral-point balancer for a split DC link."""

from __future__ import annotations

import math

import numpy as np

from .power_options import conduction_loss


def _field(key, label, unit, default, note, minimum=0., maximum=1e6):
    return {"key": key, "label": label, "unit": unit, "default": default,
            "note": note, "minimum": minimum, "maximum": maximum}


BALANCE_FIELDS = (
    _field("balance_enabled", "启用有源平衡桥", "—", 0, "三相 T 型分裂母线可选，1 为启用。", 0, 1),
    _field("balance_fs_khz", "平衡桥 PWM 频率", "kHz", 40, "上下管互补，一个电感周期。", .01),
    _field("balance_l_uh", "平衡电感有效 L", "µH", 330, "用热态、直流偏置下的有效值。", .01),
    _field("balance_r_mohm", "平衡电感热态 DCR", "mΩ", 50, "计算绕组直流铜耗及占空比偏移。"),
    _field("balance_core_w", "平衡电感磁芯损耗", "W", 0, "输入对应波形的磁芯计算值或实测值。"),
    _field("balance_limit_a", "平衡桥平均双向电流限值", "A", 8, "限制中点电压环给出的电感平均电流。", .01),
    _field("balance_peak_limit_a", "平衡电感允许峰值电流", "A", 20, "按热态磁芯饱和与功率管暂态能力取小值。", .01),
    _field("balance_kp_a_v", "中点电压环比例增益", "A/V", .5, "按快速内电流环跟踪的低频模型估算。"),
    _field("balance_offset_v", "中点初始偏移", "V", 0, "δ = V(M) − [V(P)+V(N)]/2，正值表示下半母线较高。", -1e6),
    _field("balance_phase_deg", "平衡桥载波初相", "°", 0, "相对分析时刻 t=0。", 0, 360),
    _field("balance_v_rating", "平衡桥单管额定阻断电压", "V", 1200, "上下管均需阻断全母线。", .01),
    _field("balance_rds_mohm", "平衡桥单管热态 RDS(on)", "mΩ", 47, "MOSFET 导通路径模型。"),
    _field("balance_e_uj", "平衡桥 Eon＋Eoff 参考能量", "µJ", 174, "一个器件的一组硬开通和硬关断。"),
    _field("balance_e_ref_v", "平衡桥能量测试电压", "V", 400, "实测或数据手册参考工况。", .01),
    _field("balance_e_ref_a", "平衡桥能量测试电流", "A", 33.5, "实测或数据手册参考工况。", .01),
)

_DEFAULTS = {item["key"]: item["default"] for item in BALANCE_FIELDS}
_IGBT_DEFAULTS = {"igbt_vce_v": 1.15, "igbt_r_mohm": 18., "igbt_diode_v": .9, "igbt_diode_mohm": 14.}
_NODES, _WEIGHTS = np.polynomial.legendre.leggauss(32)
_NODES, _WEIGHTS = (_NODES + 1) / 2, _WEIGHTS / 2


def _piece(initial_a, slope_per_cycle, damping, cycles):
    if damping == 0:
        return initial_a + slope_per_cycle * cycles
    factor = np.expm1(-damping * cycles)
    return initial_a + (initial_a - slope_per_cycle / damping) * factor


def _profile(bus, frequency, inductance, resistance, duty, average):
    """Solve the periodic two-state RL current centered on its exact DC value."""
    voltage_scale = bus / (frequency * inductance)
    rise_slope, fall_slope = voltage_scale * (1 - duty), -voltage_scale * duty
    damping = resistance / (frequency * inductance)
    if damping < 1e-5:
        damping = 0.
        low = -rise_slope * duty / 2
    else:
        on_increment = _piece(0., rise_slope, damping, duty)
        off_increment = _piece(0., fall_slope, damping, 1 - duty)
        low = (on_increment * math.exp(-damping * (1 - duty)) + off_increment) / -math.expm1(-damping)
    high = _piece(low, rise_slope, damping, duty)
    return {"current_avg_a": average, "damping": damping, "rise_slope": rise_slope,
            "fall_slope": fall_slope, "current_min_a": float(low + average),
            "current_max_a": float(high + average)}


def _segment_current(state, upper, cycles):
    average = state["current_avg_a"]
    if upper:
        initial, slope = state["current_min_a"], state["rise_slope"]
    else:
        initial, slope = state["current_max_a"], state["fall_slope"]
    return average + _piece(initial - average, slope, state["damping"], cycles)


def _moments(state, upper):
    length = state["duty"] if upper else 1 - state["duty"]
    current = _segment_current(state, upper, _NODES * length)
    weights = _WEIGHTS * length
    forward = np.maximum(current if upper else -current, 0.)
    diode = np.maximum(-current if upper else current, 0.)
    return (float(weights @ forward), float(weights @ forward**2),
            float(weights @ diode), float(weights @ diode**2))


def _losses(values, settings, state, resistance, bridge_switches):
    upper = _moments(state, True)
    lower = _moments(state, False)
    shared = {**_IGBT_DEFAULTS, **values}
    mos_r = settings["balance_rds_mohm"]
    conductor = {}
    for position, (forward, forward2, reverse, reverse2) in (("upper", upper), ("lower", lower)):
        conduction = conduction_loss(shared, forward, forward2, mos_r)
        conduction += conduction_loss(shared, reverse, reverse2, mos_r, diode=True)
        conductor[position] = conduction, forward2 + reverse2

    energy = settings["balance_e_uj"] * 1e-6
    energy *= state["bus_v"] / settings["balance_e_ref_v"] / settings["balance_e_ref_a"]
    edge_factor = energy * state["frequency_hz"] / 2 if bridge_switches else 0.
    edge_currents = (state["current_min_a"], state["current_max_a"])
    upper_switching = edge_factor * sum(max(0., edge) for edge in edge_currents)
    lower_switching = edge_factor * sum(max(0., -edge) for edge in edge_currents)
    upper_conduction, upper_i2 = conductor["upper"]
    lower_conduction, lower_i2 = conductor["lower"]
    copper = resistance * (upper_i2 + lower_i2)
    core = settings["balance_core_w"] if bridge_switches else 0.
    total_conduction = upper_conduction + lower_conduction
    total_switching = upper_switching + lower_switching
    return {"inductor_rms_a": math.sqrt(upper_i2 + lower_i2),
            "upper_switch_rms_a": math.sqrt(upper_i2), "lower_switch_rms_a": math.sqrt(lower_i2),
            "upper_conduction_loss_w": upper_conduction, "lower_conduction_loss_w": lower_conduction,
            "upper_switching_loss_w": upper_switching, "lower_switching_loss_w": lower_switching,
            "conduction_loss_w": total_conduction, "switching_loss_w": total_switching,
            "copper_loss_w": copper, "core_loss_w": core, "inductor_loss_w": copper + core,
            "loss_w": total_conduction + total_switching + copper + core}


def _settings(values):
    settings = {**_DEFAULTS, **values}
    for name in ("e_uj", "e_ref_v", "e_ref_a"):
        key = f"balance_{name}"
        if key not in values and name in values:
            settings[key] = values[name]
    return settings


def calculate_balance(values, neutral_mean_a=0., *, bus_high_v=None):
    """Evaluate the bridge at the observed midpoint and average inverter burden."""
    v = _settings(values)
    enabled = v["balance_enabled"]
    if enabled not in (0, 1):
        raise ValueError("启用有源平衡桥请选择有效选项。")
    bus, cap = v["bus_v"], 4e-6 * v["bus_cap_uf"]
    gain, offset = v["balance_kp_a_v"], v["balance_offset_v"] if enabled else 0.
    upper, lower = bus / 2 - offset, bus / 2 + offset
    if min(upper, lower) <= 0:
        raise ValueError("中点初始偏移绝对值必须小于半母线标称电压。")
    request = neutral_mean_a - gain * offset if enabled else 0.
    limit = v["balance_limit_a"] if enabled else 0.
    resistance = v["balance_r_mohm"] * 1e-3 if enabled else 0.
    negative, positive = -limit, limit
    if resistance:
        negative, positive = max(negative, -lower / resistance), min(positive, upper / resistance)
    average = min(max(request, negative), positive)
    frequency = v["balance_fs_khz"] * 1000
    inductance = v["balance_l_uh"] * 1e-6
    duty = min(max((lower + resistance * average) / bus, 0.), 1.) if enabled else 0.
    residual = neutral_mean_a - average
    nominal_authority = min(limit, bus / (2 * resistance)) if resistance else limit
    can_settle = gain > 0 and abs(neutral_mean_a) < nominal_authority
    switch_v = max(bus, bus_high_v if bus_high_v is not None else bus) + v.get("overshoot_v", 0.)
    state = {"active": bool(enabled), "bus_v": bus, "neutral_mean_a": neutral_mean_a,
             "requested_a": request, "residual_a": residual, "offset_v": offset,
             "upper_v": upper, "lower_v": lower, "authority_min_a": negative, "authority_max_a": positive,
             "duty": duty, "frequency_hz": frequency, "phase_deg": v["balance_phase_deg"],
             "switch_voltage_v": switch_v if enabled else 0., "midpoint_drift_v_s": -residual / cap,
             "settled_offset_v": 0. if can_settle else None, "midpoint_tau_s": cap / gain if can_settle else None}
    if enabled:
        state.update(_profile(bus, frequency, inductance, resistance, duty, average))
    else:
        state.update(current_avg_a=0., current_min_a=0., current_max_a=0.,
                     damping=0., rise_slope=0., fall_slope=0.)
    state.update(inductor_pp_a=state["current_max_a"] - state["current_min_a"],
                 inductor_peak_a=max(abs(state["current_min_a"]), abs(state["current_max_a"])))
    state.update(_losses(values, v, state, resistance, enabled and 0. < duty < 1.))
    return _results(v, state)


def _results(values, state):
    s = state
    result = {"metrics": [], "checks": [], "components": [], "derivation": [], "state": state}
    if not s["active"]:
        return result

    metrics = (
        ("平衡桥 PWM 频率", s["frequency_hz"] / 1000, "kHz", "上下管互补，边沿型 PWM。"),
        ("平衡桥上管占空比", s["duty"] * 100, "%", "由两半母线电压与电感 DCR 求解。"),
        ("中点平均电流指令", s["requested_a"], "A", "电感正向为桥臂开关节点流入 M。"),
        ("平衡桥实际平均电流", s["current_avg_a"], "A", "计入平均电流限幅与占空比可行区间。"),
        ("中点剩余平均电流", s["residual_a"], "A", "流出中点为正，包含反馈修正初始偏移所需的净电流。"),
        ("该工况中点电压变化速率", s["midpoint_drift_v_s"], "V/s", "母线两端固定时由中点净电流计算。"),
        ("平衡电感纹波", s["inductor_pp_a"], "A p-p", "由一个周期内的两段电感电流求得。"),
        ("平衡电感有效值", s["inductor_rms_a"], "A RMS", "含平均分量与载波纹波。"),
        ("平衡电感峰值", s["inductor_peak_a"], "A", "取两个端点绝对值的最大值。"),
        ("平衡桥单管阻断应力", s["switch_voltage_v"], "V", "最高全母线电压加换流尖峰预算。"),
        ("平衡电感损耗", s["inductor_loss_w"], "W", "绕组 DCR 铜耗与用户输入磁芯损耗。"),
        ("平衡桥导通损耗", s["conduction_loss_w"], "W", "MOSFET 热态电阻或 IGBT、反并联二极管分段正向模型。"),
        ("平衡桥开关损耗", s["switching_loss_w"], "W", "按全母线电压与换流边沿电流缩放参考能量。"),
        ("平衡功能总损耗", s["loss_w"], "W", "器件与电感损耗之和。"),
    )
    if s["midpoint_tau_s"] is not None:
        metrics += (("中点回正时间常数", s["midpoint_tau_s"] * 1000, "ms",
                     "未限幅、内电流环理想跟踪时的小信号近似。"),)
    result["metrics"] = [{"label": label, "value": value, "unit": unit, "note": note, "stage": "balance"}
                         for label, value, unit, note in metrics]

    allowed_v = values["balance_v_rating"] * values.get("peak_allow_pct", 80.) / 100
    inside = s["authority_min_a"] <= s["requested_a"] <= s["authority_max_a"]
    checks = (
        ("平衡电流指令限幅", "pass" if inside else "warn",
         f"指令 {s['requested_a']:.3g} A，可用区间 {s['authority_min_a']:.3g}～{s['authority_max_a']:.3g} A。"),
        ("平均中点扰动补偿", "pass" if s["settled_offset_v"] is not None else "warn",
         "理想平均值模型可回正中点。" if s["settled_offset_v"] is not None
         else "比例增益为零，或标称中点处的双向平均电流余量不足。"),
        ("平衡电感峰值电流", "pass" if s["inductor_peak_a"] <= values["balance_peak_limit_a"] else "fail",
         f"{s['inductor_peak_a']:.3g} A / 限值 {values['balance_peak_limit_a']:.3g} A。"),
        ("平衡桥功率管阻断电压", "pass" if s["switch_voltage_v"] <= allowed_v else "fail",
         f"{s['switch_voltage_v']:.3g} V / 允许 {allowed_v:.3g} V。"),
    )
    result["checks"] = [{"label": label, "state": status, "detail": text, "stage": "balance"}
                        for label, status, text in checks]
    switch = "IGBT" if values.get("switch_device", 0) == 1 else "MOSFET"
    result["components"] = [
        {"ref": "QBAL_H / QBAL_L", "value": f"{values['balance_v_rating']:g} V {switch} × 2",
         "note": "跨接全母线的互补半桥，需按实测尖峰和门极死区校核。", "stage": "balance"},
        {"ref": "LBAL", "value": f"{values['balance_l_uh']:g} µH / {values['balance_peak_limit_a']:g} A 峰值",
         "note": "连接桥臂开关节点和分裂母线中点 M。", "stage": "balance"},
    ]
    result["derivation"] = [
        {"title": "中点电压与平均环", "stage": "balance",
         "text": "定义 V+ = V(P) − V(M)、V− = V(M) − V(N)，δ = (V− − V+)/2。令 I_N 为逆变器从中点抽出的平均电流，电感从开关节点流入 M 为 I_B 正向。理想快速电流环给定 I_B* = I_N − Kp·δ，经限幅后用于本工况。固定 P、N 时 dδ/dt = (I_B − I_N)/(C+ + C−)，对称电容时 C+ + C− = 4Ceq。I_N 的理想前馈、固定电压环给定与独立电流环需要在控制实现复核。"},
        {"title": "周期纹波与母线耦合", "stage": "balance",
         "text": "上管导通时 L·di/dt = V+ − R·i，下管导通时 L·di/dt = −V− − R·i。积分可得 D = (V− + R·I_B)/Vbus，再求两段周期边界和电流有效值。上轨流出 iP = g·i，下轨流入 iN = −(1−g)·i，中点注入为 iP − iN。使用理想互补 PWM，零平均指令仍有开关纹波。"},
        {"title": "损耗边界与参考拓扑", "stage": "balance",
         "text": "功率管导通按正、反向路径的电流矩计算，硬开通和硬关断各取参考 Eon＋Eoff 的一半并按边沿电流缩放。电感计算 I_RMS²·DCR 和外部磁芯损耗输入。模型采用两管一电感有源平衡支路。拓扑参考 Sosa 等，IEEE ROPEC，DOI 10.1109/ROPEC62734.2024.10877134。死区、驱动功耗、电压环带宽及器件反向恢复需按实际器件和调制复核。"},
    ]
    return result


def balance_switching_waveform(state, time_s):
    """Return periodic branch currents with signs matching the PCS rail convention."""
    time = np.asarray(time_s, dtype=float)
    if not state["active"]:
        zero = np.zeros_like(time)
        return {"upper_rail_draw_a": zero, "lower_rail_return_a": zero, "midpoint_injection_a": zero,
                "inductor_a": zero, "switch_v": zero, "upper_gate": zero, "lower_gate": zero}
    cycle = (time * state["frequency_hz"] + state["phase_deg"] / 360) % 1
    duty = state["duty"]
    upper = cycle < duty
    current = np.where(upper, _segment_current(state, True, np.minimum(cycle, duty)),
                       _segment_current(state, False, np.maximum(cycle - duty, 0.)))
    return {"upper_rail_draw_a": np.where(upper, current, 0.),
            "lower_rail_return_a": np.where(upper, 0., -current), "midpoint_injection_a": current,
            "inductor_a": current, "switch_v": np.where(upper, state["upper_v"], -state["lower_v"]),
            "upper_gate": upper.astype(float), "lower_gate": (~upper).astype(float)}
