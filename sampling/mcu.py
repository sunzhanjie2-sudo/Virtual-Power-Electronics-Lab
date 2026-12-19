"""Virtual MCU pin inventories and topology-aware sampling IO assignments."""

from collections import Counter
from math import isfinite
import re

from .points import PCS_POINTS


ROLES = {"main": "主 MCU", "aux": "辅 MCU"}
_AUX_ROUTES = {"leakage_current", "insulation", "pe_detection"}
_ADC_FUNCTIONS = {"ADC", "AIN", "AN", "ADC_IN", "ADC_INPUT", "ANALOG", "ANALOG_IN", "ANALOG_INPUT"}
_ADC_CHANNEL = re.compile(r"(?:ADC(?:[A-Z]|[0-9][0-9/]*)?_?(?:INP?[A-Z]?|CH|A)?_?[0-9]+|(?:AIN|AN)_?[0-9]+)")
_CORE_CAPABILITY = re.compile(r"ADC_?([AB])(?:_?(?:INP?|CH)?[0-9]+)?")


def _text(value, label, *, required=False, limit=200):
    if not isinstance(value, str):
        raise ValueError(f"{label}应为文本。")
    value = value.strip()
    if len(value) > limit or (required and not value):
        lower = "1–" if required else "不超过 "
        raise ValueError(f"{label}应包含 {lower}{limit} 个字符。")
    return value


def _number(value, label, lo, hi):
    if isinstance(value, bool):
        raise ValueError(f"{label}应为数值。")
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError) as error:
        raise ValueError(f"{label}应为数值。") from error
    if not isfinite(result) or not lo <= result <= hi:
        raise ValueError(f"{label}应在 {lo:g}–{hi:g} 之间。")
    return result


def normalize_device(data):
    """Validate one reusable chip template, without changing its pin identities."""
    if not isinstance(data, dict):
        raise ValueError("MCU 器件配置应为对象。")
    name = _text(data.get("name", ""), "MCU 名称", required=True, limit=100)
    package = _text(data.get("package", ""), "MCU 封装", limit=80)
    adc_bits = _number(data.get("adc_bits", 12), "ADC 位数", 0, 32)
    if adc_bits != int(adc_bits):
        raise ValueError("ADC 位数应为整数。")
    adc_ref_v = _number(data.get("adc_ref_v", 3.3), "ADC 参考电压", 0, 100)
    io_voltage_v = _number(data.get("io_voltage_v", 3.3), "IO 标称电压", 0, 100)
    rows = data.get("pins", [])
    if not isinstance(rows, list):
        raise ValueError("MCU 引脚表应为列表。")

    pins, identities = [], set()
    for index, raw in enumerate(rows, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"引脚表第 {index} 项应为对象。")
        identity = _text(raw.get("id", ""), f"引脚表第 {index} 项的封装脚号", required=True, limit=64)
        if identity in identities:
            raise ValueError(f"{name} 的封装脚号 {identity} 重复。")
        identities.add(identity)
        label = _text(raw.get("label", ""), f"引脚 {identity} 名称", limit=80)
        note = _text(raw.get("note", ""), f"引脚 {identity} 备注", limit=300)
        functions = raw.get("functions", [])
        if isinstance(functions, str):
            functions = [word for word in re.split(r"[,，|;；]", functions) if word.strip()]
        if not isinstance(functions, list):
            raise ValueError(f"引脚 {identity} 的复用功能应为列表。")
        functions = list(dict.fromkeys(_text(item, f"引脚 {identity} 的复用功能", required=True, limit=64)
                                       for item in functions))
        pins.append({"id": identity, "label": label, "functions": functions, "note": note})

    return {"name": name, "package": package, "adc_bits": int(adc_bits),
            "adc_ref_v": adc_ref_v, "io_voltage_v": io_voltage_v, "pins": pins}


def normalize_config(data):
    """Normalize the saved structure while retaining incomplete and conflicting assignments."""
    if not isinstance(data, dict) or not isinstance(data.get("devices"), dict):
        raise ValueError("请提供主、辅 MCU 的器件配置。")
    devices = {role: normalize_device(data["devices"].get(role)) for role in ROLES}
    routes = data.get("bindings", {})
    if not isinstance(routes, dict):
        raise ValueError("采样流 IO 分配应为对象。")

    bindings = {}
    for route, binding in routes.items():
        route = _text(route, "采样流标识", required=True, limit=100)
        if binding is None:
            bindings[route] = None
            continue
        if not isinstance(binding, dict):
            raise ValueError(f"采样流 {route} 的 IO 分配无效。")
        role = binding.get("role")
        if not isinstance(role, str) or role not in ROLES:
            raise ValueError(f"采样流 {route} 应分配到主 MCU 或辅 MCU。")
        identity = _text(binding.get("pin", ""), f"采样流 {route} 的封装脚号", limit=64)
        bindings[route] = {"role": role, "pin": identity} if identity else None
    return {"devices": devices, "bindings": bindings}


def default_config():
    """Create a sample virtual pin map covering all built-in topology variants."""
    devices = {
        role: {"name": f"虚拟{label}", "package": "自定义引脚表", "adc_bits": 12,
               "adc_ref_v": 3.3, "io_voltage_v": 3.3, "pins": []}
        for role, label in ROLES.items()
    }
    bindings = {}
    route_kinds = {route: point.kind for route, point in PCS_POINTS.items()}
    route_kinds.update({kind: kind for kind in ("voltage", "current", "temperature")})
    for route, kind in route_kinds.items():
        role = "aux" if route in _AUX_ROUTES or kind == "temperature" else "main"
        pins = devices[role]["pins"]
        channel = len(pins)
        identity = f"P{channel + 1:02d}"
        pins.append({"id": identity, "label": f"ADC_IN{channel}", "functions": ["ADC", "GPIO_IN", "GPIO_OUT"],
                     "note": "虚拟引脚，按目标器件引脚表替换。"})
        bindings[route] = {"role": role, "pin": identity}

    for device in devices.values():
        for label, functions in (
            ("GPIO", ["GPIO_IN", "GPIO_OUT", "PWM"]),
            ("SCL", ["GPIO_IN", "GPIO_OUT", "I2C_SCL"]),
            ("SDA", ["GPIO_IN", "GPIO_OUT", "I2C_SDA"]),
        ):
            identity = f"P{len(device['pins']) + 1:02d}"
            device["pins"].append({"id": identity, "label": label, "functions": functions,
                                   "note": "虚拟未分配引脚，可修改复用功能。"})
    return {"devices": devices, "bindings": bindings}


def pin_supports(pin, signal):
    """Recognize standard and common vendor ADC names and preserve other mux labels."""
    signal = signal.upper()
    for function in pin["functions"]:
        key = re.sub(r"[-\s]+", "_", function.upper())
        if signal == key:
            return True
        if signal == "ADC" and (key in _ADC_FUNCTIONS or _ADC_CHANNEL.fullmatch(key) or _CORE_CAPABILITY.fullmatch(key)):
            return True
        if signal in ("GPIO_IN", "GPIO_OUT") and key in ("GPIO", "DIGITAL_IO"):
            return True
    return False


def adc_lanes(pin):
    """Explicit per-core mux labels on this physical pin; generic ADC leaves it unspecified."""
    cores = set()
    for function in pin["functions"]:
        key = function.upper().strip().replace("-", "_")
        if match := _CORE_CAPABILITY.fullmatch(key):
            cores.add(match[1])
    return cores


def inspect_bindings(config, points):
    """Evaluate assignments for active measurement routes without changing the pin map."""
    # All current schematics expose analog readings, including residual-current,
    # insulation impedance and protective-earth results. Physical test contact
    # command logic is independent of their measurement outputs.
    devices, bindings = config["devices"], config["bindings"]
    pin_maps = {role: {pin["id"]: pin for pin in device["pins"]} for role, device in devices.items()}
    active = {
        route: (binding["role"], binding["pin"])
        for route in points if (binding := bindings.get(route)) is not None
    }
    use_count = Counter(active.values())
    rows = {}
    for route in points:
        role, identity = active.get(route, ("", ""))
        device = devices.get(role, {})
        pin = pin_maps.get(role, {}).get(identity)
        signal = "ADC"
        issue = ""
        if pin is not None and not pin_supports(pin, signal):
            issue = "该引脚缺少 ADC 复用功能。"
        elif pin is not None and (device["adc_bits"] == 0 or device["adc_ref_v"] == 0):
            issue = "该 MCU 的 ADC 位数或参考电压未配置。"
        if not role:
            status, detail = "unassigned", "尚未分配 MCU 引脚。"
        elif pin is None:
            status, detail = "missing_pin", f"{ROLES[role]}的引脚表未列出 {identity}。"
        elif use_count[(role, identity)] > 1:
            status = "conflict"
            detail = f"{ROLES[role]}的 {identity} 分配给 {use_count[(role, identity)]} 路采样流。" + issue
        elif issue:
            status, detail = "incompatible", issue
        else:
            status, detail = "ok", "已分配 ADC 输入。"
        rows[route] = {"route": route, "role": role, "pin": identity, "signal": signal,
                       "pin_label": pin["label"] if pin is not None else "",
                       "chip": device.get("name", ""), "status": status, "detail": detail}
    return rows
