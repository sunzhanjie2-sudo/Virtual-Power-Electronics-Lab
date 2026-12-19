"""Routes from the physical PCS channels to ADC slots, firmware and actuators."""

from . import signal_catalog as signals
from .project import sampling_points

POINTS = {p.code: (route, p) for route, p in sampling_points("dc_single").items()}
BANKS = {
    "dc": ("电池与母线", ("IBAT", "VBUS", "VBAT")),
    "ac": ("逆变与电网", ("IINV", "VG", "VINV", "VDC1", "IL1DC")),
    "pvbank": ("光伏与升压", ("VPV1", "IB1", "VPV2", "IB2")),
    "safe": ("漏电与接地", ("ILEAK", "RISO", "PE")),
    "eps": ("离网与继电器", ("VEPS", "IEPS", "VR1", "VR2")),
    "temp": ("温度监测", ("TCAP", "TINV", "TBDC", "TAIR")),
}
DRIVES = {
    "bdc": ("BDC", "电池桥", "IBAT", "active_cmp", "dc_enabled", "branch_a"),
    "inv": ("INV", "并网桥", "IINV", "inv_cmp", "ac_enabled", "bridge_a"),
    "pv1": ("PV1", "升压一路", "IB1", "pv1_cmp", "ac_enabled", "pv1_a"),
    "pv2": ("PV2", "升压二路", "IB2", "pv2_cmp", "ac_enabled", "pv2_a"),
}
RELAYS = {"kpre": "预充", "bat_relay": "电池", "grid_relay": "并网"}
LOOPS = {
    "IBAT": "bdc",
    "VBUS": "bdc",
    "IINV": "inv",
    "VG": "inv",
    "VPV1": "pv1",
    "IB1": "pv1",
    "VPV2": "pv2",
    "IB2": "pv2",
    "ILEAK": "protect",
}
OUTPUTS = {"bdc": "BDC", "inv": "HERIC", "pv1": "PV1", "pv2": "PV2", "protect": "联锁", "relay": "线圈"}
TITLES = {
    "home": "闭环总图",
    "power": "主功率",
    "battery": "电池与预充",
    "pv": "光伏",
    "grid": "逆变与并网",
    "lcl": "LCL 测点",
    "sense": "采样与保护",
    "control": "双 DSP",
    "main": "主 DSP",
    "aux": "辅 DSP",
    "link": "核间通信",
    "driver": "驱动",
    "protect": "保护联锁",
    "relay": "继电器",
    "pwm": "PWM 寄存器",
}
PARENT = {k: "home" for k in TITLES if k != "home"}
for k in ("main", "aux", "link", "pwm"):
    PARENT[k] = "control"
for key in ("battery", "pv", "grid"):
    PARENT[key] = "power"
PARENT["lcl"] = "grid"
PARENT["relay"] = "driver"
PARENT["protect"] = "sense"
for group, (name, codes) in BANKS.items():
    TITLES[group] = name
    PARENT[group] = "sense"
    for code in codes:
        PARENT[code] = group
        TITLES[code] = code
for leg, (name, title, *_) in DRIVES.items():
    TITLES[leg] = name
    PARENT[leg] = "driver"


def trail(page):
    seq = [page]
    while seq[-1] in PARENT:
        seq.append(PARENT[seq[-1]])
    return list(reversed(seq))


def route(key):
    if key in ("cap_a","cap_rms","bus_ripple_v"):
        return "VBUS"
    if key in signals.DRIVE_PINS.values() or key.endswith("_diode_a"):
        if key.startswith("pv"):
            return "IB"+key[2]
        return "IINV" if key.startswith("qh") else "IBAT"
    if key.startswith("bdc") and key.endswith("_a"):
        return "IBAT"
    if key == "trip":
        return "trip"
    if key in signals.PATH_OF:
        return signals.PATH_OF[key]
    if (
        key in signals.LCL_PROBES
        or key in signals.LCL_VOLTAGES
        or key in signals.LCL_METERS
        or key in ("grid_peak", "bridge_peak")
    ):
        return "lcl"
    for leg, (_, _, code, cmp, enable, _) in DRIVES.items():
        if key in (cmp, leg + "_duty", leg + "_eff_duty", enable):
            return code
    if key.removesuffix("_cmd") in RELAYS:
        return "relay"
    if key in (
        "permit",
        "leak_count",
        "link_ok",
        "tx",
        "rx",
        "can_value",
        "dsp_trip",
        "rx_age",
        "aux_frame",
        "trip",
        "wd",
        "fw_enable",
    ):
        return "ILEAK"
    if key in ("bat_relay", "ibat_total", "dc_request", "bdc_w", "battery_input", "pre_a", "bus_ref"):
        return "IBAT"
    if key in ("grid_rms", "ac_request", "grid_good", "watch0", "watch1", "setpoint"):
        return "IINV"
    if key in ("sun", "pv_w", "mppt1", "solar_dc_w"):
        return "VPV1"
    if key == "mppt2":
        return "VPV2"
    return None


def tracked(code):
    if code == "lcl":
        return signals.LCL_PROBES
    if code == "trip":
        return (
            "trip",
            "dc_request",
            "dc_enabled",
            "ac_request",
            "ac_enabled",
            "grid_relay_cmd",
            "grid_relay",
        )
    if code == "relay":
        return ("grid_relay_cmd", "grid_relay", "ac_request", "ac_enabled", "trip")
    if code not in signals.PATHS:
        return ()
    keys = signals.PATHS[code][1:]
    leg = LOOPS[code]
    if leg == "protect":
        return (*keys, "leak_count", "permit", "ac_enabled")
    return (*keys, leg + "_duty", leg + "_eff_duty", DRIVES[leg][4])


def connection(tr, code):
    route_key = POINTS[code][0]
    bind = tr.inputs["mcu"]["bindings"].get(route_key, {})
    pin = tr.r.get("mcu", {}).get("pins", {}).get(code, {})
    return {**bind, **pin}


def caption(tr, code):
    if code == "lcl":
        return "iL1 = iCf + iL2    ·    EPS 断开"
    if code == "trip":
        return "Trip  →  驱动封锁  →  继电器释放"
    if code == "relay":
        return "Kgrid   ·   命令  →  触点  →  使能"
    if code not in signals.PATHS:
        return "选测点追踪其路径"
    info = connection(tr, code)
    who = "辅" if info.get("role") == "aux" else "主"
    pin = info.get("pin") or "未分配"
    return f"{code}  →  {who}核 {pin}  →  {OUTPUTS[LOOPS[code]]}"


def driver_keys(leg):
    _, _, code, cmp, enable, quantity = DRIVES[leg]
    return (signals.PATHS[code][-1], cmp, leg + "_duty", leg + "_eff_duty", quantity, enable)
