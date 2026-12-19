"""Create one coherent switching, DC-link and loss study for a PCS operating point."""
from __future__ import annotations

import math

from .balance_corners import calculate_balance_corners
from .balance_model import calculate_balance
from .power_losses import calculate_losses
from .power_model import COUPLED_TITLES, calculate_power, finite_values
from .power_options import split_link_design_offset_v
from .waveforms import add_control_step_window, calculate_waveforms


def _waveform_point(topology, values, result, capacitor_loss, balance_loss):
    by_name = {item["label"]: item["value"] for item in result["metrics"]}
    grid_power = values["power_w"] if topology in ("pcs", "single", "heric") else 0.
    inverter_dc = by_name.get("逆变级要求的母线功率", grid_power + by_name.get("交流支路估算损耗", 0.))
    battery_bus = inverter_dc if topology == "pcs" else values["power_w"] if topology == "battery" else 0.
    waveform_point = {
        "grid_power_w": by_name.get("PCS 并网有功功率", grid_power),
        "inverter_dc_power_w": by_name.get("逆变级母线侧有功功率", inverter_dc),
        "battery_bus_power_w": by_name.get("电池母线侧有功功率", battery_bus),
        "battery_terminal_power_w": by_name.get("电池端有功功率", battery_bus / (values.get("dc_eta", 100.) / 100.)),
        "pv_bus_power_w": by_name.get("PV Boost 母线输出功率", values["power_w"] if topology == "pv" else 0.),
        "capacitor_loss_w": capacitor_loss,
        "balance_loss_w": balance_loss,
    }
    if topology in ("pv", "battery"):
        waveform_point.pop("inverter_dc_power_w")
    if "isolated_battery" in result:
        waveform_point["isolated_battery"] = result["isolated_battery"]
    return waveform_point


def calculate_switching_study(topology, values, operating_point=None):
    values = finite_values(topology, values)
    point = calculate_power(topology, values) if operating_point is None else operating_point
    coupled = topology in COUPLED_TITLES
    capacitor_loss = 0.
    balance_loss = 0.
    previous = point
    control_cache = {}

    for iteration in range(1, 9):
        wave_point = _waveform_point(topology, values, point, capacitor_loss, balance_loss)
        waveforms = calculate_waveforms(topology, values, wave_point, control_cache=control_cache)
        estimated = sum(bank["loss_w"] for bank in waveforms["caps"])
        balance = waveforms["balance"]
        balance_estimated = balance["state"]["loss_w"] if balance else 0.
        if not math.isfinite(estimated) or estimated < 0:
            raise ValueError("母线电容损耗超出数值计算范围。")
        converged = abs(estimated - capacitor_loss) <= max(1e-4, 1e-4 * estimated)
        converged &= abs(balance_estimated - balance_loss) <= max(1e-4, 1e-4 * balance_estimated)
        if converged or not coupled or iteration == 8:
            break
        capacitor_loss = estimated
        balance_loss = balance_estimated
        point = calculate_power(topology, values, bus_loss_w=capacitor_loss, balance_loss_w=balance_loss)

    waveforms["allocated_loss_w"] = capacitor_loss
    waveforms["allocated_balance_loss_w"] = balance_loss
    waveforms["loss_iteration_converged"] = converged or not coupled
    if control := waveforms.get("control"):
        add_control_step_window(topology, values, waveforms)
        point = _control_results(point, control)
    if balance:
        summary = waveforms["summary"]
        neutral_mean = summary["neutral_bias_a"]
        bus_bounds = (summary["voltage_min_v"], summary["voltage_max_v"])
        verified = calculate_balance(values, neutral_mean, bus_high_v=bus_bounds[1])
        corners = calculate_balance_corners(values, calculate_balance, neutral_mean_a=neutral_mean,
                                            bus_bounds_v=bus_bounds)
        point = {**point}
        for group in ("metrics", "checks", "components", "derivation"):
            additions = [*verified[group], *corners.get(group, ())]
            point[group] = [*point[group], *({**row, "stage": "balance"} for row in additions)]
    losses = calculate_losses(topology, values, point, bus=waveforms)
    coupling = _bus_results(topology, values, point, previous, waveforms, estimated, capacitor_loss, balance_loss,
                            iteration, converged)
    return {"waveforms": waveforms, "losses": losses, "operating_point": point, "coupling": coupling}


def _control_results(point, control):
    def metric(label, key, unit, note):
        return {"stage": "grid", "label": label, "value": control[key], "unit": unit, "note": note}

    rows = [
        metric("电流环采样频率", "sample_hz", "Hz", "每个器件 PWM 周期更新一次电压指令。"),
        metric("网侧电流跟踪误差", "tracking_rms_a", "A RMS", "周期内基带反馈电流相对于给定的均方根误差。"),
        metric("电流环有功给定", "power_ref_w", "W", "PCS 交流端有功给定，送出为正。"),
        metric("电流环实现有功", "power_measured_w", "W", "时域网侧瞬时总功率在一个工频周期内的平均值。"),
    ]
    if control.get("bandwidth_hz"):
        rows.append(metric("电流环整定带宽", "bandwidth_hz", "Hz", "用于设置控制参数的目标频率。"))
    clipped = control["clipped"]
    check = {"stage": "grid", "label": "电流环桥压限幅", "state": "warn" if clipped else "pass",
             "detail": "电压指令达到母线限幅，结合实际有功与电流误差复核。" if clipped
             else "本工况下电压指令均在名义母线提供的范围内。"}
    return {**point, "metrics": [*point["metrics"], *rows], "checks": [*point["checks"], check]}


def _bus_results(topology, values, point, previous, waveforms, estimated, capacitor_loss, balance_loss,
                 iterations, converged):
    rows = []

    def add(label, value, unit, note):
        rows.append({"label": label, "value": value, "unit": unit, "note": note})

    def check(label, actual, limit, unit, relation="upper"):
        passed = actual <= limit if relation == "upper" else actual > limit
        verb = "上限" if relation == "upper" else "需高于"
        add(label, "满足" if passed else "超限", "", f"计算 {actual:.4g} {unit}，{verb} {limit:.4g} {unit}。")

    banks = waveforms["caps"]
    summary = waveforms["summary"]
    for bank in banks:
        ref = bank["ref"]
        add(f"{ref} 纹波电流", bank["rms_a"], "A RMS", "按各支路脉冲逐点合成。")
        add(f"{ref} 电容 ESR 损耗", bank["loss_w"], "W", "I_rms² × ESR，按对应电容组核算。")
        add(f"{ref} 电压范围", f"{bank['v_min']:.4f} ～ {bank['v_max']:.4f}", "V", "包含电荷积分与 ESR 压降。")
        check(f"{ref} 纹波电流校核", bank["rms_a"], values["bus_cap_rms_limit_a"], "A RMS")
        check(f"{ref} 最低极间电压", bank["v_min"], 0., "V", "lower")

    minimum = summary["voltage_min_v"]
    maximum = summary["voltage_max_v"]
    add("全母线端电压峰峰纹波", summary["voltage_pp_v"], "V p-p", "按同一时刻各极端电压差。")
    check("全母线纹波校核", summary["voltage_pp_v"], values["bus_ripple_limit_v"], "V p-p")
    add("母线电容总 ESR 损耗", estimated, "W", "全母线各电容组损耗相加。")
    add("母线最低端电压", minimum, "V", "用来筛查升压与并网调制余量。")
    add("母线最高端电压", maximum, "V", "叠加已输入的过冲后筛查功率管阻断应力。")
    add("波形样本步长", 1e6 / summary["sample_rate_hz"], "µs",
        f"全精度计算 {int(summary['sample_count'])} 点，图表采用抽取样本。")
    add("端口平均电流闭合差", summary["mean_current_residual_a"], "A",
        "有符号平均差额。启用平衡桥时按各半母线名义电压加权，口径为端口功率差除以全母线电压。")

    if topology in COUPLED_TITLES:
        before = {metric["label"]: metric["value"] for metric in previous["metrics"]}
        after = {metric["label"]: metric["value"] for metric in point["metrics"]}
        add("ESR 损耗回代", capacitor_loss, "W", "进入 BDC 母线侧有符号功率需求。")
        add("电池母线侧平均功率", after["电池母线侧有功功率"], "W", "放电为正，充电为负。")
        add("回代后电池端平均电流", after["电池端平均电流"], "A", "按充放电方向的设定效率。")
        add("损耗回代引起的电池电流偏移", after["电池端平均电流"] - before["电池端平均电流"], "A",
            "相对未回代的工况。")
        if balance := waveforms["balance"]:
            add("平衡桥损耗回代", balance_loss, "W", "平衡桥各器件损耗合计进入 BDC 母线侧功率平衡。")
        add("功率迭代收敛", "满足" if converged else "待复核", "",
            f"{iterations} 次波形计算，电容实算与回代差 {estimated - capacitor_loss:.5g} W。"
            + (f"平衡桥实算与回代差 {balance['state']['loss_w'] - balance_loss:.5g} W。" if balance else ""))

        active_inputs = [values["low_v"]] if after["电池母线侧有功功率"] != 0 and values["battery_topology"] == 0 else []
        if topology.startswith("dc_") and values["pv_power_w"]:
            if values["pv1_share_pct"] > 0:
                active_inputs.append(values["pv_low_v"])
            if values["pv1_share_pct"] < 100:
                active_inputs.append(values["pv2_low_v"] or values["pv_low_v"])
        if active_inputs:
            check("母线谷值与直流端电压", minimum, max(active_inputs), "V", "lower")

    peak_stress = maximum + values["overshoot_v"]
    check("母线纹波回代后的主开关耐压", peak_stress, values["mos_v"] * values["peak_allow_pct"] / 100, "V")
    if topology.endswith("_three"):
        wave_half_high = max(bank["v_max"] for bank in banks)
        half_high = max(wave_half_high, values["bus_v"]/2 + split_link_design_offset_v(values))
        add("T 型中点电流有效值", summary["neutral_rms_a"], "A RMS", "按三相开关状态投影到中点支路。")
        add("T 型中点平均电流", summary["neutral_bias_a"], "A", "逆变桥从中点 M 流出为正。")
        if waveforms["balance"]:
            net = summary["midpoint_residual_a"]
            drift = -net / (4 * values["bus_cap_uf"] * 1e-6)
            add("平衡后净中点平均电流（时域）", net, "A", "逆变中点抽取减去 Lbal 注入，流出 M 为正。")
            add("中点工作偏移斜率（时域）", drift, "V/s",
                "在给定偏移及平均电流下的局部斜率，正值表示 M 电压升高。")
        add("T 型中点电压峰峰波动", summary["neutral_voltage_pp_v"], "V p-p", "中点相对母线算术中点。")
        add("T 型中点管阻断电压包络", half_high + values["overshoot_v"], "V", "取较高半母线实际峰值与偏移预算的较大值。")
        check("T 型中点管动态耐压校核", half_high + values["overshoot_v"],
              values["ttype_mid_v"] * values["peak_allow_pct"] / 100, "V")
    nominal_modulation = next((row["value"] for row in point["metrics"] if row["label"] == "调制度"), None)
    if nominal_modulation is not None:
        nominal_rail = values["bus_v"]
        if len(banks) == 2:
            nominal_rail = nominal_rail/2 - split_link_design_offset_v(values)
        actual_valley = min(bank["v_min"] for bank in banks)
        if actual_valley > 0:
            bound = nominal_modulation * nominal_rail / actual_valley
            add("母线谷值调制度上界", bound, "—", "桥臂所需基波峰值除以电容端电压最低值。")
            check("母线谷值调制度校核", bound, .95, "—")
    if topology in COUPLED_TITLES:
        check("BDC 功率管动态耐压校核", peak_stress, values["dc_mos_v"] * values["peak_allow_pct"] / 100, "V")
        if topology.startswith("dc_"):
            check("PV 功率管动态耐压校核", peak_stress, values["pv_mos_v"] * values["peak_allow_pct"] / 100, "V")
            check("PV 整流器动态耐压校核", peak_stress, values["pv_diode_v"] * values["peak_allow_pct"] / 100, "V")
    return rows
