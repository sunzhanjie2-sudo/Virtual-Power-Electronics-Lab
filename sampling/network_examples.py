"""Adapters translate drawing parts and operating points, never the solver equations."""

from __future__ import annotations

import math
import cmath
from . import circuit, project, network
from .power_options import phase_angles, split_link_offset_v
from .power_model import calculate_power
from .power_study import _waveform_point

EXAMPLES = {
    "buck": "Buck 降压 · 24 → 12 V",
    "boost": "Boost 升压 · 24 → 48 V",
    "feedback": "Buck 闭环 · 参考阶跃",
    "bdc": "双相 BDC · 330 / 363 µH",
    "charge": "双相 BDC · 电池充电",
    "single": "H4 全桥 · 单相并网",
    "heric": "HERIC · 单相并网",
    "dc_three": "T 型三电平 · 三相平衡桥",
    "dab": "DAB · 单移相",
    "cllc": "CLLC · 谐振腔",
}


def converter(mode):
    boost = mode == "boost"
    feedback = mode == "feedback"
    out = 48 if boost else 12
    i = 4 if boost else 2
    parts = [
        dict(ref="V1", kind="voltage", nodes=["IN", "0"], value=24),
        dict(
            ref="Q1",
            kind="nmos",
            nodes=["SW", "G_Q", "0"] if boost else ["IN", "G_Q", "SW"],
            value=0.004,
        ),
        dict(
            ref="D1",
            kind="diode",
            nodes=["SW", "OUT"] if boost else ["0", "SW"],
            value=0.35,
            rd=0.01,
        ),
        dict(
            ref="L1",
            kind="ind",
            nodes=["IN", "SW"] if boost else ["SW", "OUT"],
            value=100e-6,
            series_ohm=0.015,
            ic=i,
        ),
        dict(
            ref="C1",
            kind="cap",
            nodes=["OUT", "0"],
            value=100e-6,
            series_ohm=0.02,
            ic=out,
        ),
        dict(ref="R1", kind="res", nodes=["OUT", "0"], value=out / 2),
    ]
    drive = dict(high="G_Q", hz=100000, duty=0.5)
    if feedback:
        drive["feedback"] = dict(
            probe="V(OUT)",
            target=12,
            after=14,
            step_us=1200,
            kp=0.008,
            ki=45,
            min=0.08,
            max=0.9,
        )
    return dict(
        format=network.FORMAT,
        title=EXAMPLES[mode],
        duration_us=6000 if feedback else 150,
        max_step_ns=100 if feedback else 50,
        parts=parts,
        drivers=[drive],
        probes=["V(OUT)", "I(L1)", "M(G_Q)", "G(G_Q)"]
        if feedback
        else ["V(SW)", "I(L1)", "V(OUT)", "G(G_Q)"],
        layout=dict(template="boost" if boost else "buck"),
    )


def from_project(data):
    return from_graph(
        circuit.from_project(data), data.get("prototype", {}).get("dsp", {})
    )


def from_graph(net, dsp=None):
    dsp = dsp or {}
    top = net.topology
    v = dict(net.values)
    bus = v["bus_v"]
    operating = _waveform_point(top, v, calculate_power(top, v), 0.0, 0.0)
    drv = []
    parts = {}
    for p in net.parts.values():
        kind = p.kind
        part = parts[p.ref] = dict(
            ref=p.ref, kind=kind, nodes=list(p.nodes), value=p.value
        )
        if p.series_ohm is not None:
            part["series_ohm"] = p.series_ohm
        if kind == "nigbt":
            part.update(
                vf=v["igbt_diode_v"],
                rd=v["igbt_diode_mohm"] * 0.001,
                vce=v["igbt_vce_v"],
            )
        if p.ref.startswith("C_DC"):
            ic = bus
            if net.split:
                offset = split_link_offset_v(v)
                ic = bus * 0.5 + (offset if p.ref == "C_DC_N" else -offset)
            part["ic"] = ic
    for i, coil in enumerate(net.pv, 1):
        standalone = top == "pv"
        w = (
            v["power_w"] * 100 / v["dc_eta"]
            if standalone
            else v["pv_power_w"]
            * (v["pv1_share_pct"] * 0.01 if i == 1 else 1.0 - v["pv1_share_pct"] * 0.01)
        )
        pv = parts[f"B_STR{i}"]
        vin = pv["value"]
        current = max(0, w / vin)
        pv.update(kind="pv", imp=current, voc=vin * v["pv_voc_ratio"])
        parts[f"C_IN{i}"]["ic"] = vin if current else 0.0
        parts[coil.ref]["ic"] = current
        vf = parts[f"D_PV{i}"]["value"]
        duty = 1.0 - (vin - coil.series_ohm * current) / (bus + vf)
        freq = 1000 * v["dc_fs_khz" if standalone else "pv_fs_khz"]
        duty = min(
            duty, math.sqrt(2 * coil.value * freq * current * max(0, duty) / vin)
        )
        drv.append(
            dict(
                high=f"G_PV{i}",
                hz=freq,
                duty=min(0.98, max(0.0, duty)),
                carrier_deg=v["pv_phase_deg"]
                + (v.get("pv2_phase_deg", 0) if i == 2 else 0.0),
            )
        )
    dead = dsp.get("bdc_dead_ns", 0)
    if net.modules:
        iso = operating.get("isolated_battery")
        for j, angle in enumerate(phase_angles(v, net.modules), 1):
            if iso:
                for side in ("L", "H"):
                    name = f"G_{side}B{j}"
                    active = bool(iso["bus_power_w"])
                    if iso["kind"] == "cllc":
                        active = active and (iso["cllc_discharging"] == (side == "L"))
                    freq = iso["frequency_hz"]
                    phase = (
                        angle
                        + 180
                        + (360 * iso.get("phase_cycles", 0) if side == "L" else 0)
                    )
                    if active:
                        drv.append(
                            dict(
                                high=name + "P",
                                low=name + "N",
                                hz=freq,
                                duty=0.5,
                                carrier_deg=phase,
                                dead_ns=dead,
                            )
                        )
                    else:
                        for k in "PN":
                            drv.append(dict(high=name + k, hz=freq, duty=0))
            else:
                ref = f"L_BDC{j}"
                target = (
                    operating["battery_terminal_power_w"] / v["low_v"] / net.modules
                )
                parts[ref]["ic"] = target
                drop = parts[ref]["series_ohm"] + parts[f"Q_BDC{j}H"]["value"]
                duty = min(0.98, max(0.02, (v["low_v"] - drop * target) / bus))
                drv.append(
                    dict(
                        high=f"G_BDC{j}H",
                        low=f"G_BDC{j}L",
                        hz=v["dc_fs_khz"] * 1e3,
                        duty=duty,
                        carrier_deg=angle,
                        dead_ns=dead,
                    )
                )
    if net.phases:
        grid_sources(
            net, v, parts, drv, operating["grid_power_w"], dsp.get("inv_dead_ns", 0)
        )
    if "L_BAL" in parts:
        drv.append(
            dict(high="G_BALH", low="G_BALL", hz=v["balance_fs_khz"] * 1e3, duty=0.5)
        )
    if net.phases:
        ph = net.phases[0]
        probes = [
            f"V(SW_{ph}," + ("MID)" if net.split else "GRID_N)"),
            f"I(L1_{ph})",
            f"I(L2_{ph})",
            "V(DC_P)",
        ]
    elif net.bdc:
        probes = [f"I({p.ref})" for p in net.bdc] + ["V(DC_P)", "I(C_DC)", "G(G_BDC1H)"]
    else:
        probes = ["I(L_PV1)", "V(PV1_P)", "I(D_PV1)", "G(G_PV1)"]
    fastest = max(d["hz"] for d in drv)
    return dict(
        format=network.FORMAT,
        title=project.TOPS[top][0] + " · " + net.battery
        if net.modules
        else project.TOPS[top][0],
        parts=list(parts.values()),
        coupling=[list(v) for v in net.coupling],
        drivers=drv,
        duration_us=500,
        max_step_ns=min(200, round(1e9 / (fastest * 80), 4)),
        probes=probes,
        layout=dict(topology=top, power=v),
    )


def grid_sources(net, v, parts, drivers, power, dead):
    """Initialize the LCL from the fundamental phasor and command sinusoidal carrier PWM."""
    n = len(net.phases)
    rms = v["grid_v"] / math.sqrt(n)
    omega = 2j * math.pi * v["grid_hz"]
    i2 = complex(power, -abs(power) * math.sqrt(max(0.0, 1 / v["pf"] ** 2 - 1))) / (
        n * rms
    )
    lcl = net.filter(net.phases[0])
    vn = rms + (lcl.copper / 2 + omega * lcl.l2) * i2
    ic = vn / (lcl.rd + 1 / (omega * lcl.cf))
    i1 = i2 + ic
    out = vn + (lcl.copper / 2 + omega * lcl.l1) * i1
    depth = abs(out) * math.sqrt(2) * (2 if net.split else 1) / v["bus_v"]
    params = dict(
        hz=1000 * v["ac_fs_khz"],
        carrier_deg=v["ac_phase_deg"],
        dead_ns=dead,
        sine_hz=v["grid_hz"],
    )
    for index, ph in enumerate(net.phases):
        angle = -120 * index
        rot = math.sqrt(2) * cmath.exp(1j * math.radians(angle))
        parts["V_GRID_" + ph].update(
            value=0.0, amp=rms * math.sqrt(2), hz=v["grid_hz"], angle_deg=90 + angle
        )
        if "B_PV_" + ph in parts:
            p = parts["B_PV_" + ph]
            p.update(
                kind="current",
                value=0.0,
                amp=p["value"] * math.sqrt(2) / rms,
                hz=v["grid_hz"],
                angle_deg=90 + angle,
            )
        parts["L1_" + ph]["ic"] = (i1 * rot).real
        parts["L2_" + ph]["ic"] = (i2 * rot).real
        parts["C_F_" + ph]["ic"] = (ic * rot / (omega * lcl.cf)).real
        phase = angle + 90 + math.degrees(cmath.phase(out))
        if not power:
            for name in sorted(net.nets):
                if name.startswith("G_" + ph) or (
                    not net.split and name.startswith("G_H")
                ):
                    if name in (
                        "G_HAH",
                        "G_HAL",
                        "G_HBH",
                        "G_HBL",
                        "G_" + ph + "P",
                        "G_" + ph + "N",
                        "G_" + ph + "Z",
                    ):
                        drivers.append(dict(high=name, hz=params["hz"], duty=0))
        elif "G_HAH" in net.nets:
            for side, sign in (("A", 1), ("B", -1)):
                drivers.append(
                    dict(
                        high="G_H" + side + "H",
                        low="G_H" + side + "L",
                        duty=0.5,
                        depth=sign * 0.5 * depth,
                        angle_deg=phase,
                        **params,
                    )
                )
        else:
            drivers.append(
                dict(
                    high=f"G_{ph}P",
                    low=f"G_{ph}N",
                    zero=f"G_{ph}Z",
                    depth=depth,
                    angle_deg=phase,
                    **params,
                )
            )


def example(mode):
    if mode in ("buck", "boost", "feedback"):
        return converter(mode)
    top = {
        "bdc": "battery",
        "charge": "battery",
        "dab": "dc_single",
        "cllc": "dc_single",
    }.get(mode, mode)
    data = project.fresh(top)
    p = data["power"][top]
    if mode in ("dab", "cllc"):
        p.update(battery_topology=1 if mode == "dab" else 2, phases=1)
    if top == "dc_three":
        p["balance_enabled"] = 1
    doc = from_project(data)
    if mode == "charge":
        for item in doc["parts"]:
            if item["ref"].startswith("L_BDC"):
                item["ic"] = -10.0
        for pwm in doc["drivers"]:
            pwm["duty"] = (
                p["low_v"] + 0.001 * (p["dc_dcr_mohm"] + p["dc_mos_r_mohm"]) * 10.0
            ) / p["bus_v"]
    if mode == "bdc":
        next(p for p in doc["parts"] if p["ref"] == "L_BDC2")["value"] = 363e-6
        doc["probes"] = [
            "I(L_BDC1)",
            "I(L_BDC2)",
            "I(C_DC)",
            "G(G_BDC1H)",
            "G(G_BDC2H)",
            "V(DC_P)",
        ]
    if mode == "dc_three":
        doc["probes"] = ["V(SW_A,MID)", "I(L1_A)", "I(L1_B)", "I(L1_C)", "I(L_BAL)"]
    if mode in ("dab", "cllc"):
        doc["probes"] = [
            "I(L_LEAK1)" if mode == "dab" else "I(L_R1H)",
            "I(L_TR1_L)",
            "V(DC_P)",
            "G(G_LB1P)",
            "G(G_HB1P)",
        ]
    doc["title"] = EXAMPLES[mode]
    return doc
