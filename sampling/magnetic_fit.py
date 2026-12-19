"""Fit a passive inductor model to measured complex impedance and preserve test conditions."""

from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
import re
import tempfile

import numpy as np

from .frequency_response import _decode, _num, _short, _split

ROUTE = "magnetic_measurements"
TITLE = "磁件阻抗与模型回填"
TARGETS = {
    "pv_l_uh": "PV Boost 每路电感",
    "dc_l_uh": "电池 Buck/Boost 每相电感",
    "dab_leakage_uh": "DAB 高压侧总换流电感",
    "cllc_hv_l_uh": "CLLC 高压侧串联电感",
    "cllc_lv_l_uh": "CLLC 电池侧串联电感",
    "ac_l1_uh": "逆变桥侧 L1",
    "ac_l2_uh": "并网侧 L2（含外部电网等效量）",
}
MODELS = {"rl": "串联 R、L", "rlc": "串联 R、L 并联 Cp"}


def targets(data):
    if data["topology"] not in ("dc_single", "dc_three", "ac_single", "ac_three"):
        return []
    v = data["power"][data["topology"]]
    family = int(v.get("battery_topology", 0))
    enabled = set(v) & TARGETS.keys()
    if family != 0:
        enabled.discard("dc_l_uh")
    if family != 1:
        enabled.discard("dab_leakage_uh")
    if family != 2:
        enabled.difference_update(("cllc_hv_l_uh", "cllc_lv_l_uh"))
    return [key for key in TARGETS if key in enabled]


def replacement(data, key, value_uh):
    from .power_model import finite_values, calculate_power

    if key not in targets(data):
        raise ValueError("当前 PCS 拓扑未启用该磁件。")
    top = data["topology"]
    updated = finite_values(top, {**data["power"][top], key: value_uh})
    calculate_power(top, updated)
    return updated


def points_valid(points):
    if not isinstance(points, (tuple, list)) or not 8 <= len(points) <= 12000:
        raise ValueError("磁件拟合需要 8 至 12000 个复阻抗频点。")
    clean = []
    for row in points:
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            raise ValueError("阻抗频点应包含 Hz、实部 Ω 和虚部 Ω。")
        f = _num(row[0], "频率", 1e-9, 1e12)
        r = _num(row[1], "实部", -1e12, 1e12)
        x = _num(row[2], "虚部", -1e12, 1e12)
        if math.hypot(r, x) < 1e-15:
            raise ValueError("零复阻抗无法计算相对误差。")
        clean.append([f, r, x])
    diff = np.diff([r[0] for r in clean])
    if (diff < 0).all():
        clean.reverse()
    elif not (diff > 0).all():
        raise ValueError("请导入一个频率严格单调、没有重复点的阻抗扫描。")
    return clean


def read_impedance(path):
    path = Path(path)
    if path.stat().st_size > 5_000_000:
        raise ValueError("单次阻抗扫描超过 5 MB。")
    raw = path.read_bytes()
    points, columns, sep = [], None, None
    for idx, line in enumerate(_decode(raw).splitlines(), 1):
        line = line.strip()
        if not line or line.startswith(("#", "*", "//")):
            continue
        if columns is None:
            sep = next((s for s in ("\t", ";", ",") if s in line), None)
            head = [s.lower() for s in _split(line, sep)]
            if not any("freq" in s or "频率" in s or s == "hz" for s in head):
                if re.match(r"^[+.\d-]", head[0]):
                    raise ValueError("阻抗文件需要列名，例如 Frequency_Hz, Re_Ohm, Im_Ohm。")
                continue

            def find(matches):
                cols = [i for i, h in enumerate(head) if matches(h)]
                return cols[0] if len(cols) == 1 else None

            f = find(lambda h: "freq" in h or "频率" in h or h == "hz")
            r = find(lambda h: bool(re.search(r"\bre(?:_|[\s(]|$)|real|实部", h)))
            x = find(lambda h: bool(re.search(r"\bim(?:_|[\s(]|$)|imag|虚部", h)))
            polar = r is None or x is None
            if polar:
                r = find(lambda h: any(s in h for s in ("|z|", "mag", "幅值")))
                x = find(lambda h: "phase" in h or "相位" in h)
            if None in (f, r, x):
                raise ValueError("请导出一组阻抗实部与虚部，或阻抗幅值 Ω 与相位 °。")
            if any("db" in head[c] for c in (r, x)):
                raise ValueError("阻抗幅值需要以 Ω 表示。")
            if any(
                "mohm" in head[c]
                or "mω" in head[c]
                or "kω" in head[c]
                or "kohm" in head[c]
                or "毫欧" in head[c]
                for c in (r, x)
            ):
                raise ValueError("请将阻抗列统一换算为 Ω。")
            columns = f, r, x
            fscale = 1e6 if "mhz" in head[f] else 1e3 if "khz" in head[f] else 1.0
            radians = "rad" in head[x]
            continue
        try:
            cells = _split(line, sep)
            f, a, b = [float(cells[c].replace(",", ".")) for c in columns]
            if polar:
                if a <= 0:
                    raise ValueError
                angle = b if radians else math.radians(b)
                a, b = a * math.cos(angle), a * math.sin(angle)
            points.append([f * fscale, a, b])
        except (ValueError, IndexError, OverflowError):
            raise ValueError(f"第 {idx} 行的复阻抗数据无效。") from None
        if len(points) > 12000:
            raise ValueError("一次阻抗拟合最多 12000 点。")
    return dict(name=path.name, sha256=hashlib.sha256(raw).hexdigest(), points=points_valid(points))


def normalize(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("measurement"), dict):
        raise ValueError("缺少阻抗测量。")
    m = raw["measurement"]
    if not isinstance(m.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", m["sha256"]):
        raise ValueError("阻抗来源指纹无效。")
    model = raw.get("model", "rl")
    if not isinstance(model, str) or model not in MODELS:
        raise ValueError("阻抗等效电路无效。")
    rec = dict(
        model=model,
        measurement=dict(
            name=_short(m.get("name"), 255, "文件名"),
            sha256=m["sha256"],
            points=points_valid(m.get("points")),
        ),
    )
    for k, lo, hi in (
        ("min_hz", 0, 1e12),
        ("max_hz", 0, 1e12),
        ("temperature_c", -273.15, 1000),
        ("bias_a", -1e6, 1e6),
    ):
        val = raw.get(k)
        rec[k] = None if val in (None, "") else _num(val, k, lo, hi)
    rec["fixture"] = _short(raw.get("fixture", ""), 240, "样品与接线")
    return rec


def impedance(f, r, l, c=0.0):
    w = 2j * np.pi * np.asarray(f)
    branch = r + w * l
    return branch / (1 + w * c * branch)


def fit(record):
    rec = normalize(record)
    f, r, x = np.asarray(rec["measurement"]["points"]).T
    mask = (f >= (rec["min_hz"] or 0)) & (f <= (rec["max_hz"] or math.inf))
    f, measured = f[mask], (r + 1j * x)[mask]
    if len(f) < 8:
        raise ValueError("所选拟合区间内至少需要 8 个频点。")
    validation = np.arange(len(f)) % 5 == 2
    t, z = f[~validation], measured[~validation]
    w = 2j * np.pi * t
    positive = z.imag > 0
    if not positive.any():
        raise ValueError("拟合区间没有感性频点，请核对接线和频段。")
    rlc = rec["model"] == "rlc"
    if rlc and not np.any((z.imag[1:] < 0) & (np.maximum.accumulate(z.imag[:-1]) > 0)):
        raise ValueError("拟合 Cp 需要覆盖感性到容性的自谐振两侧。可改用低频段串联 RL。")
    weights = 1 / abs(z)
    if not rlc:
        resistance = float(np.average(z.real, weights=weights**2))
        inductance = float(np.sum(w.imag * z.imag * weights**2) / np.sum((w.imag * weights) ** 2))
        if resistance <= 0 or inductance <= 0:
            raise ValueError("当前频段无法得到正的串联 R、L。")
        capacitor = 0.0
    else:
        idx = np.flatnonzero(positive)[: max(2, len(t) // 8)]
        inductance = float(np.median(z.imag[idx] / w.imag[idx]))
        resistance = max(float(np.median(z.real[idx])), float(abs(z[0])) * 1e-5)
        idx = np.flatnonzero(z.imag < 0)
        estimates = ((1 / z - 1 / (resistance + w * inductance)).imag / w.imag)[idx]
        estimates = estimates[estimates > 0]
        capacitor = (
            float(np.median(estimates))
            if estimates.size
            else 1 / (w.imag[int(np.argmax(abs(z)))] ** 2 * inductance)
        )
        theta = np.log([resistance, inductance, capacitor])
        damping = 0.001
        for _ in range(100):
            rs, ls, cp = np.exp(theta)
            branch = rs + w * ls
            den = 1 + w * cp * branch
            residual = (branch / den - z) * weights
            jac = (
                np.stack([rs / den**2, w * ls / den**2, -w * cp * (branch / den) ** 2], axis=1)
                * weights[:, None]
            )
            matrix = np.vstack([jac.real, jac.imag])
            target = -np.r_[residual.real, residual.imag]
            correction = np.linalg.lstsq(
                np.vstack([matrix, math.sqrt(damping) * np.eye(3)]), np.r_[target, [0.0] * 3], rcond=None
            )[0]
            trial = np.clip(theta + np.clip(correction, -2.0, 2.0), -55.0, 35.0)
            new_res = (impedance(t, *np.exp(trial)) - z) * weights
            if np.linalg.norm(new_res) <= np.linalg.norm(residual):
                theta = trial
                if np.max(abs(correction)) < 1e-10:
                    break
                damping = max(damping / 3, 1e-12)
            else:
                damping *= 5
                if damping > 1e12:
                    break
        resistance, inductance, capacitor = map(float, np.exp(theta))
    predicted = impedance(f, resistance, inductance, capacitor)
    err = 100 * abs(predicted - measured) / abs(measured)

    def rms(sel):
        return float(np.sqrt(np.mean(err[sel] ** 2)))

    return dict(
        model=rec["model"],
        r_ohm=resistance,
        l_uh=inductance * 1e6,
        cp_pf=capacitor * 1e12,
        lc_hz=1 / (2 * np.pi * np.sqrt(inductance * capacitor)) if capacitor else None,
        fit_rms_pct=rms(~validation),
        validation_rms_pct=rms(validation),
        max_error_pct=float(max(err)),
        fit_count=int((~validation).sum()),
        validation_count=int(validation.sum()),
        frequency_hz=f.tolist(),
        measured_ohm=abs(measured).tolist(),
        predicted_ohm=abs(predicted).tolist(),
        measured_phase_deg=np.angle(measured, deg=True).tolist(),
        predicted_phase_deg=np.angle(predicted, deg=True).tolist(),
        source_sha256=rec["measurement"]["sha256"],
    )


def write_spice(path, result):
    path = Path(path)
    if path.suffix.lower() not in (".lib", ".cir"):
        raise ValueError("磁件子电路文件应使用 .lib 或 .cir。")
    lines = [
        "* PCS fitted impedance, SI units; small signal at the recorded operating point",
        "* Measurement SHA256 " + result["source_sha256"],
        ".subckt PCS_MEASURED_L P N",
        f"Rs P winding {result['r_ohm']:.16g}",
        f"Ls winding N {result['l_uh'] * 1e-6:.16g} Rser=0",
    ]
    if result["cp_pf"]:
        lines.append(f"Cp P N {result['cp_pf'] * 1e-12:.16g}")
    lines.append(".ends PCS_MEASURED_L")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staging = Path(temp.name)
    try:
        staging.write_text("\n".join(lines) + "\n", encoding="ascii")
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)
