"""Sweep electrical limits of one fixed balancing-bridge design."""
from __future__ import annotations

import math
from itertools import product


CORNER_FIELDS = (
    {
        "key": "balance_l_tol_pct", "label": "平衡电感有效值容差", "unit": "%",
        "default": 20., "minimum": 0., "maximum": 95.,
        "note": "以输入的有效电感为中心。应包含偏置、温度及器差所需的包络。",
    },
    {
        "key": "balance_r_rise_pct", "label": "平衡电感 DCR 附加上浮", "unit": "%",
        "default": 0., "minimum": 0., "maximum": 500.,
        "note": "从已填 DCR 起算，只扫描上浮。若 DCR 已按最坏热态输入，可填 0。",
    },
)


def _number(value, label):
    if isinstance(value, bool):
        raise ValueError(f"{label}需输入有限数值。")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"{label}需输入有限数值。") from error
    if not math.isfinite(number):
        raise ValueError(f"{label}需输入有限数值。")
    return number


def _tolerance(values, field):
    number = _number(values.get(field["key"], field["default"]), field["label"])
    if not field["minimum"] <= number <= field["maximum"]:
        raise ValueError(f"{field['label']}需在 {field['minimum']:g}～{field['maximum']:g}% 内。")
    return number / 100


def _worst(rows, key, *, magnitude=False):
    if not rows:
        return None, "无有效工况"
    value, case = max(
        ((row[key], case) for row, case in rows),
        key=lambda item: abs(item[0]) if magnitude else item[0],
    )
    return value, case


def calculate_balance_corners(values, evaluator, *, neutral_mean_a=0., bus_bounds_v=None):
    """Evaluate nominal and independent endpoints with a consistent bridge model.

    `evaluator(values, neutral_mean_a=...)` supplies the bridge result and its
    numeric state. `bus_bounds_v=(minimum, maximum)` may be taken from the
    full-bus waveform. The two rating cases command the signed current limit
    at the original offset instead of interpreting the command as a load case.
    """
    result = {"metrics": [], "checks": [], "derivation": []}
    if not values.get("balance_enabled"):
        return result

    bus = _number(values["bus_v"], "母线中心值")
    inductance = _number(values["balance_l_uh"], "平衡电感")
    resistance = _number(values["balance_r_mohm"], "平衡电感 DCR")
    tolerance_l, rise_r = (_tolerance(values, field) for field in CORNER_FIELDS)
    bus_ends = (bus,)
    if bus_bounds_v is not None:
        low, high = (_number(bound, "全母线波形边界") for bound in bus_bounds_v)
        if low > high:
            raise ValueError("全母线波形谷值不得高于峰值。")
        bus_ends = tuple(dict.fromkeys((low, high)))

    nominal = (bus, inductance, resistance)
    l_ends = tuple(dict.fromkeys((inductance * (1 - tolerance_l), inductance * (1 + tolerance_l))))
    r_ends = tuple(dict.fromkeys((resistance, resistance * (1 + rise_r))))
    corners = list(dict.fromkeys((nominal, *product(bus_ends, l_ends, r_ends))))

    command_limit = values["balance_limit_a"]
    feedback_term = values["balance_kp_a_v"] * values["balance_offset_v"]
    commands = (
        ("运行指令", neutral_mean_a),
        ("正向限流", command_limit + feedback_term),
        ("反向限流", -command_limit + feedback_term),
    )
    state_keys = ("current_avg_a", "inductor_peak_a", "switch_voltage_v", "loss_w", "midpoint_drift_v_s")
    samples = {}
    invalid = []
    for mode, neutral in commands:
        samples[mode] = []
        for voltage, l_uh, r_mohm in corners:
            case = f"{mode}，Vdc={voltage:.6g} V，L={l_uh:.6g} µH，DCR={r_mohm:.6g} mΩ"
            corner_values = dict(values, bus_v=voltage, balance_l_uh=l_uh, balance_r_mohm=r_mohm)
            try:
                state = evaluator(corner_values, neutral_mean_a=neutral)["state"]
                if not state["active"]:
                    raise ValueError("平衡桥处于停用状态。")
                reading = {key: _number(state[key], key) for key in state_keys}
            except (ValueError, ArithmeticError, KeyError) as error:
                invalid.append(f"{case}。{error}")
            else:
                samples[mode].append((reading, case))

    def metric(label, value, unit, note):
        result["metrics"].append({"label": label, "value": value, "unit": unit, "note": note})

    def check(label, state, detail):
        result["checks"].append({"label": label, "state": state, "detail": detail})

    operating = samples["运行指令"]
    all_valid = [item for mode, _ in commands for item in samples[mode]]
    planned = len(corners) * len(commands)
    metric("平衡桥容差覆盖", f"{len(all_valid)}/{planned}", "工况",
           f"每组指令 {len(corners)} 个不同母线电压、L 与 DCR 组合，含标称组合。")
    drift, drift_case = _worst(operating, "midpoint_drift_v_s", magnitude=True)
    metric("运行指令最不利中点初始变化率", drift, "V/s",
           f"{drift_case}。保留符号，按变化率绝对值选取。")

    for mode in samples:
        loss, loss_case = _worst(samples[mode], "loss_w")
        metric(f"{mode}角点最高平衡桥损耗", loss, "W", loss_case)

    for mode, direction in (("正向限流", 1), ("反向限流", -1)):
        actual, case = min(
            ((direction * row["current_avg_a"], case) for row, case in samples[mode]),
            default=(None, "无有效工况"),
            key=lambda item: item[0],
        )
        detail = (f"{case}。要求 {command_limit:.6g} A。"
                  if actual is None else
                  f"{case}。最小可用幅值 {actual:.6g} A，要求 {command_limit:.6g} A。")
        meets = actual is not None and actual >= command_limit - 1e-9 * max(1., command_limit)
        full = len(samples[mode]) == len(corners)
        check(f"{mode}角点电流能力", "pass" if meets and full else "warn", detail)

    limits = (
        ("角点平衡电感峰值电流", "inductor_peak_a", values["balance_peak_limit_a"], "A"),
        ("角点平衡桥功率管阻断应力", "switch_voltage_v",
         values["balance_v_rating"] * values["peak_allow_pct"] / 100, "V"),
    )
    for label, key, limit, unit in limits:
        value, case = _worst(all_valid, key)
        metric(label, value, unit, case)
        if value is None:
            check(label, "warn", f"无有效工况，设计上限 {limit:.6g} {unit}。")
        else:
            state = "fail" if value > limit else "warn" if invalid else "pass"
            check(label, state, f"{case}。计算 {value:.6g} {unit}，设计上限 {limit:.6g} {unit}。")

    detail = (f"{planned} 个计划工况均完成。" if not invalid else
              f"{len(invalid)}/{planned} 个工况无法计算，见计算方法中的角点诊断。")
    check("平衡桥容差工况覆盖", "warn" if invalid else "pass", detail)
    result["derivation"].append({
        "title": "固定硬件容差复算",
        "text": "热态有效电感 L 取 L₀(1±容差)，DCR 取 R₀ 和 R₀(1+上浮率)。"
                "如果已提供全母线波形边界，Vdc 取波形谷值与峰值，再与 L、DCR 边界独立组合。"
                "每组保留标称组合。沿用同一器件、频率、控制增益和中点偏移，按各指标独立报出最坏来源。"
                "运行指令使用系统中点平均扰动。正向和反向限流工况仅用于额定电流下的应力与损耗筛查。"
                "方法参照开关电源设计工具 tolerance_analysis.py 中的硬件冻结与极值追踪。",
    })
    if invalid:
        result["derivation"].append({"title": "平衡桥角点诊断", "text": "\n".join(invalid)})
    return result
