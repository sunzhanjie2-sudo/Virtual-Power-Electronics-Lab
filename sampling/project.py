"""Versioned sampling project data and atomic project-file persistence."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tempfile

from . import adc_scan, controller_sil, digital_control, frequency_response, joint_sim, magnetic_fit, mcu
from .current_chain import ROUTE as CURRENT_CHAIN, SUPPORTED as CURRENT_CHAIN_TOPOLOGIES, normalize_settings
from .model import KINDS, METHODS, _validated, calculate, default_values
from .points import PCS_POINTS, SPLIT_BUS_POINTS, TEMPERATURE, VOLTAGE, SamplingPoint, pcs_points
from .power_model import calculate_power, default_power, finite_values

COUPLINGS = {"dc": "直流耦合", "ac": "交流耦合"}
GRID_TYPES = {"single": "单相 HERIC", "three": "三相 T 型三电平"}
SYSTEM_TOPS = {f"{coupling}_{grid}": (coupling, grid)
               for coupling in COUPLINGS for grid in GRID_TYPES}
DEFAULT_TOPOLOGY = "dc_single"

TOPS = {
    **{key: (f"{COUPLINGS[coupling]} · {GRID_TYPES[grid]}",
             ("直流母线 DC+／DC−", "PCS 并网 L 线电流" if grid == "single" else "PCS 并网 A 相电流", "并网桥散热器"))
       for key, (coupling, grid) in SYSTEM_TOPS.items()},
    "pcs": ("双向 PCS · 电池＋单相全桥", ("DC+／DC−", "交流端电流", "功率散热器")),
    "single": ("单相 H4 全桥", ("直流母线", "交流相电流", "桥臂散热器")),
    "heric": ("单相 HERIC", ("直流母线", "并网线电流", "旁路／主桥散热器")),
    "pv": ("PV · Boost 直流升压", ("升压母线", "PV 输入电流", "电感及开关热区")),
    "battery": ("电池 · 双向 DC/DC", ("电池端电压", "双向电池电流", "开关及母排热区")),
}
LEGACY_METHODS = {"voltage": VOLTAGE, "current": ("shunt", "differential", "hall"),
                  "temperature": TEMPERATURE}
LEGACY_TARGETS = {"voltage": "bus_voltage", "current": "inverter_current",
                  "temperature": "inverter_switch_temp"}
PROJECT_VERSION = 6


def sampling_points(topology):
    if topology in SYSTEM_TOPS:
        return pcs_points(topology)
    nodes = TOPS[topology][1]
    return {kind: SamplingPoint(kind, name, target, name, LEGACY_METHODS[kind], code)
            for (kind, name), target, code in zip(KINDS.items(), nodes, ("V", "I", "T"))}


# Values are differential peak ranges at the named input, not grid RMS ratings.
VOLTAGE_POINTS = {
    "grid_voltage": ((-430, 430, 4), (-750, 750, 8)),
    "inverter_voltage": ((-430, 430, 4), (-750, 750, 8)),
    "inverter_dc_voltage": ((-430, 430, 4), (-750, 750, 8)),
    "eps_voltage": ((-430, 430, 4), (-750, 750, 8)),
    "battery_voltage": ((0, 400, 4), (0, 700, 8)),
    "bus_voltage": ((-470, 470, 4), (-900, 900, 8)),
    "pv_voltage_1": ((0, 500, 5), (0, 850, 8)),
    "pv_voltage_2": ((0, 500, 5), (0, 850, 8)),
    "relay_diag_1": ((-800, 800, 8), (-1200, 1200, 12)),
    "relay_diag_2": ((-800, 800, 8), (-1200, 1200, 12)),
}


def _point_definition(topology, route):
    if route in PCS_POINTS:
        return PCS_POINTS[route]
    if route in KINDS:
        return sampling_points(topology if topology not in SYSTEM_TOPS else "pcs")[route]
    raise KeyError(route)


def point_defaults(topology, route, method=None):
    """Create editable preset values, with terminal range appropriate to the point."""
    point = _point_definition(topology, route)
    method = point.methods[0] if method is None else method
    if method not in point.methods:
        raise ValueError(f"{point.name}不支持此采样方法。")
    values = default_values(point.kind, method)
    three_phase = topology.endswith("_three")
    if route in SPLIT_BUS_POINTS:
        values.update(input_min=0, input_max=500, series_count=5,
                      threshold_low=350, threshold_high=450)
        if method == "divider":
            values.update(r_low=2490, offset=.1)
    elif route in VOLTAGE_POINTS:
        low, high, series_count = VOLTAGE_POINTS[route][int(three_phase)]
        values.update(input_min=low, input_max=high, series_count=series_count,
                      threshold_low=low * .94 if low else high * .05,
                      threshold_high=high * .94)
        if route == "bus_voltage":
            values.update(threshold_low=-850 if three_phase else -455,
                          threshold_high=850 if three_phase else 455)
        if method == "divider":
            values.update(r_low=2490, offset=1.65 if low < 0 else .1)
    elif route in ("inverter_current", "inverter_dc_current", "eps_current", "bdc_current"):
        current_limit = 25 if three_phase else 50
        rms = 10 if three_phase else 30
        if route == "bdc_current":
            current_limit, rms = (45, 25) if three_phase else (60, 35)
        values.update(input_min=-current_limit, input_max=current_limit,
                      threshold_low=-current_limit * .9, threshold_high=current_limit * .9)
        if method != "hall":
            values["current_rms_a"] = rms
        if method in ("differential", "dc_component"):
            values["r_low"] = min(82000, 3e6 / current_limit)
        if method == "shunt":
            values.update(offset=1.65, r_feedback=min(47000, 1.5e6 / current_limit - 1000))
        if route == "inverter_dc_current" and three_phase:
            values["dc_fundamental_rms"] = 8.66
    elif route in ("boost_current_1", "boost_current_2"):
        values.update(input_min=0, input_max=25, threshold_low=.5, threshold_high=20)
        if method != "hall":
            values["current_rms_a"] = 12
    elif route == "insulation" and three_phase:
        values["iso_bus_v"] = 800
    return values


def default_channels(topology):
    return {route: {"method": point.methods[0], "values": point_defaults(topology, route)}
            for route, point in sampling_points(topology).items()}


def fresh(topology=DEFAULT_TOPOLOGY):
    if topology not in TOPS:
        raise ValueError("请选择支持的功率拓扑。")
    return {
        "format": "power-sampling-project",
        "version": PROJECT_VERSION,
        "title": "PCS 采样设计" if topology in SYSTEM_TOPS or topology == "pcs" else TOPS[topology][0] + "采样设计",
        "topology": topology,
        "power": {key: default_power(key) for key in TOPS},
        "channels": default_channels(topology),
        "mcu": mcu.default_config(),
        "operating_bounds": {},
        adc_scan.ROUTE: {},
        digital_control.ROUTE: {},
        controller_sil.ROUTE: {},
        joint_sim.ROUTE: {},
        frequency_response.ROUTE: {},
        magnetic_fit.ROUTE: {},
        CURRENT_CHAIN: {},
    }


def select_topology(data, topology):
    previous = data["topology"]
    if topology == previous:
        return
    previous_defaults = default_channels(previous)
    next_defaults = default_channels(topology)
    for route, replacement in next_defaults.items():
        record = data["channels"].get(route)
        prior = previous_defaults.get(route)
        matching_default = prior and _matches_preset(record, prior)
        if record and prior is None and route in PCS_POINTS:
            matching_default = any(
                _matches_preset(record, {"method": PCS_POINTS[route].methods[0],
                                         "values": point_defaults(candidate, route)})
                for candidate in SYSTEM_TOPS if route in sampling_points(candidate)
            )
        if record is None or matching_default:
            if record and "device" in record and record["method"] == replacement["method"]:
                replacement["device"] = record["device"]
            data["channels"][route] = replacement
    data["topology"] = topology


def _matches_preset(record, preset):
    return record is not None and record["method"] == preset["method"] and record["values"] == preset["values"]


def channel(kind, method, values, *, defaults=None):
    if kind not in METHODS or not isinstance(method, str) or method not in METHODS[kind] or not isinstance(values, dict):
        raise ValueError("采样方法或参数格式无效。")
    known = default_values(kind, method) if defaults is None else dict(defaults)
    for key, value in values.items():
        if key in known:
            known[key] = value
    parsed = _validated(METHODS[kind][method], known, kind)
    calculate(kind, method, parsed)
    return {"method": method, "values": parsed}


def operating_bound(low, high, source):
    """Normalize one additional operating range in the physical units of its measurement point."""
    try:
        if isinstance(low, bool) or isinstance(high, bool):
            raise ValueError
        low, high = float(low), float(high)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("工况下限和上限应填写有限数值。") from None
    if not math.isfinite(low) or not math.isfinite(high) or low > high:
        raise ValueError("工况上下限必须为有限数值，且下限不得超过上限。")
    if not isinstance(source, str) or not 1 <= len(source.strip()) <= 160:
        raise ValueError("请填写 1–160 字的工况或数据来源。")
    return {"low": low, "high": high, "source": source.strip()}


def checked(data):
    if not isinstance(data, dict) or data.get("format") != "power-sampling-project" or data.get("version") not in (1, 2, 3, 4, 5, PROJECT_VERSION):
        raise ValueError("请选择由虚拟电力电子实验室保存的工程。")
    topology = data.get("topology")
    if not isinstance(topology, str) or topology not in TOPS:
        raise ValueError("工程的功率拓扑无法识别。")
    result = fresh(topology)
    name = data.get("title")
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        raise ValueError("工程名称应为 1–120 个字符。")
    result["title"] = name.strip()
    if "mcu" in data:
        result["mcu"] = mcu.normalize_config(data["mcu"])
    scans = data.get(adc_scan.ROUTE, {})
    if not isinstance(scans, dict) or any(top not in TOPS for top in scans):
        raise ValueError("ADC 扫描配置须按工程的功率拓扑保存。")
    result[adc_scan.ROUTE] = {top: adc_scan.normalize(plan, top, sampling_points(top)) for top, plan in scans.items()}
    controllers = data.get(digital_control.ROUTE, {})
    if not isinstance(controllers, dict) or any(top not in digital_control.SUPPORTED for top in controllers):
        raise ValueError("控制器设置须按支持的单相 HERIC 拓扑保存。")
    result[digital_control.ROUTE] = {top: digital_control.normalize(cfg) for top, cfg in controllers.items()}
    benches = data.get(controller_sil.ROUTE, {})
    if not isinstance(benches, dict) or any(k not in digital_control.SUPPORTED for k in benches):
        raise ValueError("C 闭环环境须按支持的单相 HERIC 拓扑保存。")
    result[controller_sil.ROUTE] = {k: controller_sil.normalize(cfg) for k,cfg in benches.items()}
    labs = data.get(joint_sim.ROUTE, {})
    if not isinstance(labs, dict) or any(k not in digital_control.SUPPORTED for k in labs):
        raise ValueError("联合仿真参数须按单相 HERIC 拓扑保存。")
    result[joint_sim.ROUTE] = {k: joint_sim.normalize(cfg) for k,cfg in labs.items()}
    if "prototype" in data:
        from . import prototype
        result[prototype.ROUTE] = prototype.normalize(data[prototype.ROUTE])
    sweeps = data.get(frequency_response.ROUTE, {})
    if not isinstance(sweeps, dict) or any(k not in TOPS for k in sweeps):
        raise ValueError("扫频记录须按工程拓扑存储。")
    for top, planes in sweeps.items():
        if not isinstance(planes, dict) or any(k not in frequency_response.PLANES for k in planes):
            raise ValueError("扫频记录的测量环路无效。")
        saved = {}
        for key, item in planes.items():
            saved[key] = frequency_response.normalize(item)
            if saved[key]["config"]["plane"] != key:
                raise ValueError("扫频注入环路与保存位置不一致。")
        if saved:
            result[frequency_response.ROUTE][top] = saved
    magnets = data.get(magnetic_fit.ROUTE,{})
    if not isinstance(magnets,dict) or any(k not in SYSTEM_TOPS for k in magnets):
        raise ValueError("磁件阻抗记录须按 PCS 工程拓扑存储。")
    for top, records in magnets.items():
        if not isinstance(records,dict) or any(k not in magnetic_fit.TARGETS for k in records):
            raise ValueError("磁件回填位置无效。")
        result[magnetic_fit.ROUTE][top] = {k:magnetic_fit.normalize(rec) for k,rec in records.items()}
    bounds = data.get("operating_bounds", {})
    if not isinstance(bounds, dict):
        raise ValueError("补充工况应按拓扑和测点保存。")
    for top, records in bounds.items():
        if top not in TOPS or not isinstance(records, dict):
            raise ValueError("补充工况的拓扑或测点集合无效。")
        points = sampling_points(top)
        for route, record in records.items():
            if route not in points or route in ("insulation", "pe_detection") or not isinstance(record, dict):
                raise ValueError("补充工况包含不适用的测点或格式。")
            item = operating_bound(record.get("low"), record.get("high"), record.get("source"))
            result["operating_bounds"].setdefault(top, {})[route] = item
    chain = data.get(CURRENT_CHAIN, {})
    if not isinstance(chain, dict):
        raise ValueError("逆变电流链路配置格式无效。")
    result[CURRENT_CHAIN] = {key: normalize_settings(chain[key]) for key in CURRENT_CHAIN_TOPOLOGIES if key in chain}
    raw = data.get("channels")
    if not isinstance(raw, dict):
        raise ValueError("工程缺少采样通道。")
    if data["version"] == 1:
        for kind, label in KINDS.items():
            if kind not in raw:
                raise ValueError(f"工程缺少{label}配置。")
        if topology in SYSTEM_TOPS:
            raw = {LEGACY_TARGETS.get(route, route): item for route, item in raw.items()}
    for route, item in raw.items():
        if route not in KINDS and route not in PCS_POINTS:
            continue
        point = _point_definition(topology, route)
        if not isinstance(item, dict):
            raise ValueError(f"{point.name}采样配置无效。")
        method = item.get("method")
        if method not in point.methods:
            raise ValueError(f"{point.name}不支持此采样方法。")
        saved = channel(point.kind, method, item.get("values"), defaults=point_defaults(topology, route, method))
        if item.get("device") in ("OPA320", "OPA333"):
            saved["device"] = item["device"]
        result["channels"][route] = saved
    settings = data.get("power", {})
    if not isinstance(settings, dict):
        raise ValueError("功率参数格式无效。")
    for name in TOPS:
        values = finite_values(name, settings.get(name, {}))
        calculate_power(name, values)
        result["power"][name] = values
    return result


def read(path):
    path = Path(path)
    if path.stat().st_size > 50_000_000:
        raise ValueError("工程文件超过 50 MB。")
    return checked(json.loads(path.read_text(encoding="utf-8-sig")))


def write(path, data):
    write_json(path, checked(data))


def write_json(path, data, *, compact=False):
    """Atomically replace a local JSON artifact with a complete, finite document."""
    path = Path(path)
    document = json.dumps(data, ensure_ascii=False, indent=None if compact else 2, allow_nan=False) + "\n"
    if isinstance(data, dict) and data.get("format") == "power-sampling-project" and len(document.encode("utf-8")) > 50_000_000:
        raise ValueError("工程文件超过 50 MB，请减少扫频记录中的点数。")
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".sampling-", suffix=".tmp",
                                     encoding="utf-8", newline="\n", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(document)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
