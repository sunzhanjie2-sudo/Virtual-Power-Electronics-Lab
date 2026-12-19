"""Operating corners at a requested battery terminal power using the coupled PCS solver."""

import math
import re

from .power_model import calculate_power, COUPLED_TITLES, finite_values
from .power_study import calculate_switching_study


METRICS = {
    "ripple": ("母线电容纹波", "A RMS"),
    "device": ("最大单只器件损耗", "W"),
    "charge": ("最小桥臂换流电荷余量", "nC"),
}


def axis_values(text, *, voltage=False):
    try:
        values = [float(x) for x in re.split(r"[,，;；\s]+", text.strip()) if x]
    except ValueError:
        raise ValueError("各轴填写以逗号或空格分隔的数值。") from None
    if not 1 <= len(values) <= 7 or len(set(values)) != len(values):
        raise ValueError("每轴可填 1 至 7 个不同的数值。")
    if any(not math.isfinite(x) or abs(x) > 1e9 or (voltage and x <= 0) for x in values):
        raise ValueError("坐标须为有限工程值，电池电压须大于零。")
    return sorted(values)


def _terminal(point):
    return next(row["value"] for row in point["metrics"] if row["label"] == "电池端有功功率")


def solve(top, base, voltage, target):
    if top not in COUPLED_TITLES:
        raise ValueError("电池工况图需要带电池端口的 PCS。")
    if isinstance(target, bool) or not isinstance(target, (int, float)) or not math.isfinite(target):
        raise ValueError("电池端功率须为有限数值。")
    v = finite_values(top, {**base, "low_v": voltage})
    pv = v["pv_power_w"]
    pcc = target + (pv * v["pv_eta"] / 100 if top.startswith("dc_") else pv)
    tolerance = max(0.1, abs(target) * 1e-5)
    # Seed with the static port balance. Then close the same residual with capacitor
    # and balancing losses returned by the full switching study.
    for coupled in (False, True):
        previous = None
        for _ in range(9):
            v = {**v, "power_w": pcc}
            if coupled:
                study = calculate_switching_study(top, v)
                point = study["operating_point"]
            else:
                point = calculate_power(top, v)
            actual = _terminal(point)
            error = actual - target
            if abs(error) <= tolerance:
                break
            slope = 1.0
            if previous and pcc != previous[0]:
                observed = (actual - previous[1]) / (pcc - previous[0])
                if 0.2 <= observed <= 5:
                    slope = observed
            previous = pcc, actual
            pcc -= error / slope
        else:
            raise ValueError(f"电池端功率未收敛，目标 {target:g} W，最后得到 {actual:.4g} W。")
    if any(row["label"] == "功率迭代收敛" and row["value"] != "满足" for row in study["coupling"]):
        raise ValueError("该点的母线损耗回代尚未收敛。")
    battery = point.get("isolated_battery", {})
    if battery.get("feasible") is False:
        raise ValueError("该隔离变换级在所选电压、调制和开关频率范围内无法传输目标功率。")
    caps = study["waveforms"]["caps"]
    bank = max(caps, key=lambda item: item["rms_a"])
    devices = [r for r in study["losses"]["rows"] if r["device_w"] is not None]
    device = max(devices, key=lambda item: item["device_w"], default=None)
    ports = battery.get("dab_ports", {})
    margins = [p.get("charge_margin_nc") for p in ports.values()]
    # Both bridges must have a known margin to report a worst-bridge result.
    charge = min(margins) if len(margins) == 2 and all(n is not None for n in margins) else None
    if v["battery_topology"] != 1 or v["switch_device"] != 0:
        charge_status = "不适用"
    elif target == 0 or (ports and all(p.get("aiding_a") is None for p in ports.values())):
        charge, charge_status = None, "无换流"
    elif any(p.get("aiding_a") is not None and p["aiding_a"] <= 0 for p in ports.values()):
        charge_status = "方向不符"
    else:
        charge_status = "已计算" if charge is not None else "待补参数"
    reasons = [r["label"] for r in point["checks"] if r["state"] == "fail"]
    reasons += [r["label"] for r in study["coupling"] if r["value"] == "超限"]
    waves = study["waveforms"]["windows"]["switching"]
    series = {**waves["series"], **waves.get("animation", {})}
    times = waves["time_s"]
    bank_trace = {"Cdc+": "upper_cap_a", "Cdc−": "lower_cap_a"}.get(bank["ref"], "cap_a")
    first_trace = [bank_trace]
    if bank_trace != "cap_a":
        first_trace.append("lower_cap_a" if bank_trace == "upper_cap_a" else "upper_cap_a")
    traces = [
        key
        for key in (*first_trace, "bdc1_tank_current_a", "bdc1_inductor_a")
        if key in series and len(series[key]["values"]) == len(times)
    ]
    # Retain the full local current traces, but only one topology animation frame per cell.
    peak = max(range(len(times)), key=lambda i: abs(series[traces[0]]["values"][i])) if traces else 0
    return dict(
        voltage=voltage,
        target_w=target,
        actual_w=actual,
        pcc_w=pcc,
        ripple=bank["rms_a"],
        capacitor=bank["ref"],
        device=device["device_w"] if device else None,
        ref=device["ref"] if device else "",
        charge=charge,
        charge_status=charge_status,
        violations=list(dict.fromkeys(reasons)),
        time_us=[(t - times[0]) * 1e6 for t in times],
        traces=[(series[k]["label"], series[k]["values"]) for k in traces],
        frame={k: s["values"][peak] for k, s in series.items() if len(s["values"]) == len(times)},
        peak=peak,
    )
