"""Power graph for the live dual-DSP scheduler. No synthetic PWM or predefined operating point."""

import math
from pathlib import Path
import numpy as np
from . import network

# Binary body in controller_sil/network_bridge.h. Ordered by native solver events.
MEASURED = (
    "cap_a",
    "storage_v",
    "pv1_diode_a",
    "pv2_diode_a",
    "pre_a",
    "net_bdc_a",
    "net_inv_a",
    "net_kcl_a",
)
LABELS = {
    "storage_v": ("Cdc 内部电压", "V"),
    "net_bdc_a": ("BDC 注入母线电流", "A"),
    "net_inv_a": ("逆变级母线取流", "A"),
    "net_kcl_a": ("DC+ 电流残差", "A"),
}
STATS = ("steps", "iterations", "commutations", "retries", "kcl_peak_a", "max_step_ns")


def document(net, spec, step):
    if net.topology != "dc_single" or net.battery != "buck_boost":
        raise ValueError(
            "整机网络闭环支持直流耦合单相 HERIC、双路光伏和同步 Buck/Boost。"
        )
    values = net.values
    parts = []
    for e in net.parts.values():
        p = dict(kind=e.kind, ref=e.ref, nodes=list(e.nodes), value=e.value)
        if e.series_ohm is not None:
            p["series_ohm"] = e.series_ohm
        if e.kind == "nigbt":
            p.update(
                vf=values["igbt_diode_v"],
                rd=values["igbt_diode_mohm"] * 0.001,
                vce=values["igbt_vce_v"],
            )
        if e.ref == "V_GRID_L":
            p.update(
                value=0,
                amp=math.sqrt(2) * spec["grid_rms"],
                hz=spec["grid_hz"],
                angle_deg=spec["grid_shift"],
            )
        elif e.ref == "C_DC":
            p["ic"] = spec["initial"]
        elif e.ref == "R_BLEED":
            p["value"] = spec["bleed"]
        elif e.ref in ("B_STR1", "B_STR2"):
            p.update(
                kind="pv",
                imp=spec["pmax" + e.ref[-1]] / e.value,
                voc=e.value * spec["voc_ratio"],
            )
        elif e.ref in ("C_IN1", "C_IN2"):
            n = e.ref[-1]
            p["ic"] = spec["vin" + n] * spec["voc_ratio"] if spec["pmax" + n] else 0.0
        parts.append(p)
    parts.append(
        dict(
            ref="D_PRE",
            kind="diode",
            nodes=["BAT_P", "DC_P"],
            value=0.0,
            rd=spec["rpre"],
        )
    )
    # One supervisor interval defines the native protocol header. The DSP scheduler
    # owns both total duration and gate events and never calls the open-loop carrier.
    return dict(
        format=network.FORMAT,
        title="双 DSP · 外部门极",
        duration_us=100,
        max_step_ns=step,
        parts=parts,
        probes=["V(DC_P)", "I(L1_L)", "I(L2_L)", "I(C_DC)"],
    )


def protocol(doc):
    return network.Model(doc, external_gates=True)


def read(tmp, trace, stats, window):
    if trace is not None:
        raw = np.fromfile(Path(tmp) / "ports.bin", dtype=np.float64)
        if not raw.size or raw.size % len(MEASURED) or not np.isfinite(raw).all():
            raise ValueError("网络支路记录不完整。")
        trace["ports"] = raw.reshape(-1, len(MEASURED))
    if window is None:
        raw = np.fromfile(Path(tmp) / "balance.bin", dtype=np.float64)
        if raw.size != len(STATS) or not np.isfinite(raw).all():
            raise ValueError("网络残差记录不完整。")
        stats["network"] = {
            k: float(v)
            if k == "kcl_peak_a"
            else round(float(v), 9)
            if k == "max_step_ns"
            else int(v)
            for k, v in zip(STATS, raw)
        }
