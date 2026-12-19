"""Measured frequency responses, loop reconstruction and observed stability margins."""

from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path
import re

import numpy as np

ROUTE = "frequency_response"
TITLE = "环路扫频与补偿"
MAX_POINTS = 12000
PLANES = {"iinv": "IINV 桥侧电流环", "bus": "直流母线电压环", "other": "其他环路"}
MEANINGS = {"loop": "完整环路增益", "plant": "被控对象"}
OLD = {"unknown": "原控制器未知", "pi": "已知 P / PI", "snapshot": "已冻结的 F9 控制器"}
NEW = {"relative": "仅调整整体增益", "pi": "P / PI 补偿", "f9": "使用当前 F9 电流环"}
SIGNS = {"as_read": "原始极性", "negate": "反相（乘 −1）"}
SOURCES = {"auto": "按文件识别", "bench": "台架实测", "simulation": "仿真导入"}
DEFAULTS = dict(
    provenance="auto",
    plane="iinv",
    meaning="loop",
    old_kind="unknown",
    new_kind="relative",
    polarity="as_read",
    old_kp=1.0,
    old_zero_hz=0.0,
    new_kp=1.0,
    new_zero_hz=0.0,
    gain_db=0.0,
    delay_us=0.0,
    target_hz=1000.0,
    condition="",
)


def _num(value, name, low, high):
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name}需要有限数值。") from None
    if not low <= number <= high:
        raise ValueError(f"{name}应在 {low:g} 至 {high:g} 之间。")
    return number


def _short(value, limit, label):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{label}格式无效或过长。")
    return value.strip()


def _validated_points(points):
    if not isinstance(points, (tuple, list)) or not 2 <= len(points) <= MAX_POINTS:
        raise ValueError(f"一条扫频曲线需要 2 至 {MAX_POINTS} 个频点。")
    clean = []
    for idx, row in enumerate(points, 1):
        if not isinstance(row, (tuple, list)) or len(row) != 3:
            raise ValueError(f"第 {idx} 个频点需要频率、增益和相位。")
        clean.append(
            [
                _num(v, name, low, high)
                for v, (name, low, high) in zip(
                    row,
                    (("频率 / Hz", 1e-12, 1e12), ("幅值 / dB", -1000, 1000), ("相位 / °", -36000, 36000)),
                )
            ]
        )
    delta = np.diff([p[0] for p in clean])
    if (delta < 0).all():
        clean.reverse()
    elif not (delta > 0).all():
        raise ValueError("频点需要单调且唯一。请将多次扫描分开导入并核对重复频点。")
    return clean


def _decode(raw):
    encodings = (
        ("utf-16",) if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030", "cp1252")
    )
    for enc in encodings:
        try:
            return raw.decode(enc)
        except UnicodeError:
            continue
    raise ValueError("扫频文本编码无法识别。")


def _split(line, separator):
    if separator:
        return [s.strip() for s in next(csv.reader([line], delimiter=separator))]
    return re.split(r"\s+", line.strip())


def _layout(cells):
    fields = [str(c).strip().lower() for c in cells]
    fc = [i for i, x in enumerate(fields) if "freq" in x or "频率" in x or x in ("hz", "khz", "mhz", "f")]
    mc = [
        i
        for i, x in enumerate(fields)
        if re.search(r"db|mag|amplit|幅值|增益|gain", x) and not re.search(r"phase|real|imag|相位", x)
    ]
    pc = [i for i, x in enumerate(fields) if "phase" in x or "相位" in x or x in ("deg", "rad", "°")]
    if not fc or not mc or not pc:
        return None
    if any(len(x) != 1 for x in (fc, mc, pc)):
        raise ValueError("发现多条幅值或相位轨迹。请导出一条传递函数的幅相数据。")
    fi, mi, pi = fc[0], mc[0], pc[0]
    if len({fi, mi, pi}) != 3:
        raise ValueError("扫频表头的频率、幅值和相位列不明确。")
    fscale = 1e6 if "mhz" in fields[fi] else 1e3 if "khz" in fields[fi] else 1.0
    linear = any(s in fields[mi] for s in ("linear", "ratio", "v/v", "倍率", "线性", "abs"))
    if not linear and "db" not in fields[mi]:
        raise ValueError("请在幅值列标明 dB 或 linear（线性倍率）。")
    return fi, mi, pi, fscale, linear, "rad" in fields[pi]


def read_sweep(path):
    path = Path(path)
    if path.stat().st_size > 5_000_000:
        raise ValueError("单次扫频文件超过 5 MB。")
    raw = path.read_bytes()
    points, layout, separator = [], None, None
    format_name = "三列幅相数据"
    for lineno, line in enumerate(_decode(raw).splitlines(), 1):
        line = line.strip()
        if not line or line.startswith(("#", "*", "//")):
            continue
        if layout is None:
            separator = next((s for s in ("\t", ";", ",") if s in line), None)
            head = line if separator else re.sub(r"\s+([(\[])", r"\1", line)
            fields = _split(head, separator)
            layout = _layout(fields)
            if layout:
                format_name = (
                    "Bode 100 CSV" if any("trace" in x.lower() for x in fields) else "带列名的幅相数据"
                )
                continue
            if not re.match(r"^[+.\d-]", fields[0]):
                if re.search(r"freq|频率", line, re.I):
                    raise ValueError("无法识别扫频表头。请使用 Frequency_Hz、Gain_dB、Phase_deg。")
                continue
            if len(fields) != 3:
                raise ValueError("无表头的数据需要三列，依次为 Hz、dB 和 °。")
            layout = 0, 1, 2, 1.0, False, False
        cells = _split(line, separator)
        fi, mi, pi, fscale, linear, radians = layout

        def number(i):
            value = cells[i]
            return float(value.replace(",", ".") if separator != "," else value)

        try:
            f, mag, phase = number(fi) * fscale, number(mi), number(pi)
            points.append(
                [f, 20 * math.log10(mag) if linear else mag, math.degrees(phase) if radians else phase]
            )
        except (ValueError, IndexError, ArithmeticError):
            raise ValueError(f"第 {lineno} 行的扫频数据无效。") from None
        if len(points) > MAX_POINTS:
            raise ValueError(f"一次导入最多 {MAX_POINTS} 点。")
    return dict(
        name=path.name,
        format=format_name,
        sha256=hashlib.sha256(raw).hexdigest(),
        points=_validated_points(points),
    )


def validate_snapshot(s):
    if not isinstance(s, dict) or s.get("algorithm") not in ("p", "pr", "multi_pr"):
        raise ValueError("扫频补偿器快照只支持 F9 的 P 或准 PR 电流环。")
    parts = s.get("sections", [])
    if not isinstance(parts, list) or len(parts) > 4:
        raise ValueError("离散控制器支路数量无效。")
    sections = []
    for part in parts:
        if not isinstance(part, dict):
            raise ValueError("离散支路数据格式无效。")
        b, a1, a2 = [_num(part.get(k), k, -1e12, 1e12) for k in ("b0", "a1", "a2")]
        if not (abs(a2) < 1 and 1 + a1 + a2 > 0 and 1 - a1 + a2 > 0):
            raise ValueError("离散支路的极点不在单位圆内。")
        sections.append(dict(b0=b, a1=a1, a2=a2))
    return dict(
        algorithm=s["algorithm"],
        fs_hz=_num(s.get("fs_hz"), "采样率", 1e-6, 1e12),
        kp=_num(s.get("kp"), "Kp", 1e-12, 1e12),
        sections=sections,
    )


def snapshot(result):
    info = result["info"]
    return validate_snapshot(
        dict(
            algorithm=info["algorithm"],
            fs_hz=info["sample_hz"],
            kp=info["kp"],
            sections=info["pr_sections"],
        )
    )


def config(raw=None):
    if raw is not None and not isinstance(raw, dict):
        raise ValueError("扫频设置需要参数对象。")
    c = dict(DEFAULTS, **(raw or {}))
    for k, choices in (
        ("plane", PLANES),
        ("meaning", MEANINGS),
        ("polarity", SIGNS),
        ("old_kind", OLD),
        ("new_kind", NEW),
        ("provenance", SOURCES),
    ):
        if not isinstance(c[k], str) or c[k] not in choices:
            raise ValueError("环路对象、极性或补偿器类型无效。")
    for k, lo, hi in (
        ("old_kp", 1e-12, 1e12),
        ("new_kp", 1e-12, 1e12),
        ("old_zero_hz", 0.0, 1e9),
        ("new_zero_hz", 0.0, 1e9),
        ("gain_db", -200.0, 200.0),
        ("delay_us", 0.0, 1e6),
        ("target_hz", 1e-12, 1e12),
    ):
        c[k] = _num(c[k], k, lo, hi)
    clean = {k: c[k] for k in DEFAULTS}
    clean["condition"] = _short(c["condition"], 320, "注入点与工况")
    if c.get("old_snapshot") is not None:
        clean["old_snapshot"] = validate_snapshot(c["old_snapshot"])
    return clean


def normalize(record):
    if not isinstance(record, dict) or not isinstance(record.get("measurement"), dict):
        raise ValueError("工程中缺少扫频数据。")
    m = record["measurement"]
    digest = m.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("扫频来源的 SHA-256 格式无效。")
    return dict(
        config=config(record.get("config")),
        measurement=dict(
            name=_short(m.get("name"), 255, "来源文件"),
            format=_short(m.get("format"), 80, "文件格式"),
            sha256=digest,
            points=_validated_points(m.get("points")),
        ),
    )


def _crossings(x, y, levels):
    hits = set()
    for level in levels:
        for i in np.flatnonzero(y == level):
            hits.add((float(x[i]), float(level)))
        idx = np.flatnonzero(((y[:-1] < level) & (y[1:] > level)) | ((y[:-1] > level) & (y[1:] < level)))
        for i in idx:
            fraction = (level - y[i]) / (y[i + 1] - y[i])
            hits.add((float(x[i] + fraction * (x[i + 1] - x[i])), float(level)))
    return sorted(hits)


def _curve(f, db, phase, *, margins=True):
    x = np.log(f)
    out = dict(frequency_hz=f.tolist(), magnitude_db=db.tolist(), phase_deg=phase.tolist())
    if not margins:
        return out
    # Use the signed distance to the nearest negative-real-axis phase branch.
    zeros = []
    for at, _ in _crossings(x, db, [0.0]):
        angle = float(np.interp(at, x, phase))
        pm = (angle % 360.0) - 180.0
        zeros.append(dict(hz=math.exp(at), margin=180.0 if pm == -180.0 else pm, phase_deg=angle))
    low = math.ceil((float(min(phase)) - 180) / 360)
    high = math.floor((float(max(phase)) - 180) / 360)
    rotations = [
        dict(hz=math.exp(at), margin=-float(np.interp(at, x, db)), phase_deg=level)
        for at, level in _crossings(x, phase, [180 + 360 * k for k in range(low, high + 1)])
    ]
    loop = 10 ** (db / 20) * np.exp(1j * np.deg2rad(phase))
    distance = np.abs(1 + loop)
    singular = bool(np.any(distance <= 1e-12))
    out.update(
        gain_crossings=zeros,
        phase_crossings=rotations,
        worst_pm_deg=min((p["margin"] for p in zeros), default=None),
        worst_gm_db=min((p["margin"] for p in rotations), default=None),
        ms_grid=None if singular else float(np.max(1 / distance)),
        singular=singular,
    )
    return out


def _controller(f, kind, c, side, coeff):
    if kind == "pi":
        return c[f"{side}_kp"] * (1 + c[f"{side}_zero_hz"] / (1j * f))
    z = np.exp(-2j * np.pi * f / coeff["fs_hz"])
    h = np.full(len(f), coeff["kp"], dtype=complex)
    for part in coeff["sections"]:
        h += part["b0"] * (1 - z * z) / (1 + part["a1"] * z + part["a2"] * z * z)
    return h


def analyze(record, current=None):
    record = normalize(record)
    c, m = record["config"], record["measurement"]
    f, db, original = np.asarray(m["points"]).T
    raw_phase = (
        original if (min(original) < -180 or max(original) > 360) else np.unwrap(original, period=360.0)
    )
    phase = raw_phase - (180.0 if c["polarity"] == "negate" else 0.0)
    is_loop = c["meaning"] == "loop"
    baseline = _curve(f, db, phase, margins=is_loop)
    notes = []
    if len(f) < 8 or np.max(np.diff(np.log10(f))) > 0.25:
        notes.append("扫频间距较大，交越之间的峰谷可能漏测。")
    use_old = is_loop and c["new_kind"] != "relative"
    if use_old and c["old_kind"] == "unknown":
        raise ValueError("替换原环路控制器需要给出旧 P / PI 或冻结的 F9 系数。只调总增益可直接使用原测量。")
    old = c.get("old_snapshot")
    new = validate_snapshot(current) if c["new_kind"] == "f9" else None
    if (new or (use_old and c["old_kind"] == "snapshot")) and c["plane"] != "iinv":
        raise ValueError("F9 系数对应 IINV 电流环，请核对注入对象。")
    upper = math.inf
    if use_old and c["old_kind"] == "snapshot":
        if not old:
            raise ValueError("请先冻结测量时使用的 F9 系数。")
        upper = old["fs_hz"] / 2
    if new:
        upper = min(upper, new["fs_hz"] / 2)
    valid = f < upper
    if valid.sum() < 2:
        raise ValueError("数字控制器奈奎斯特频率以内至少需要两个扫频点。")
    if not valid.all():
        notes.append(f"数字候选曲线仅使用低于 {upper:g} Hz 的原始频点。")
    f, phase, db = f[valid], phase[valid], db[valid]
    ratio = np.ones(len(f), dtype=complex)
    if use_old:
        ratio /= _controller(f, c["old_kind"], c, "old", old)
    if c["new_kind"] != "relative":
        ratio *= _controller(f, c["new_kind"], c, "new", new)
    delta_phase = np.rad2deg(np.unwrap(np.angle(ratio)))
    delay_phase = 360.0 * f * c["delay_us"] * 1e-6
    if np.any(np.diff(delay_phase) > 180):
        raise ValueError("附加时延在相邻频点间引入超过 180° 相移。请加密扫频或复核时延单位。")
    has_loop = is_loop or c["new_kind"] != "relative"
    candidate = _curve(f, db + 20 * np.log10(abs(ratio)) + c["gain_db"], phase + delta_phase - delay_phase, margins=has_loop)
    if not has_loop:
        notes.append("曲线为带量纲的被控对象。选择控制器并合成开环后可计算稳定裕量。")
    elif not candidate["gain_crossings"]:
        notes.append("测量范围内未观测到候选环路 0 dB 交越。")
    if has_loop and not candidate["phase_crossings"]:
        notes.append("测量范围内未观测到候选环路负实轴交越，增益裕量待测。")
    return dict(
        config=c,
        source={k: v for k, v in m.items() if k != "points"},
        baseline=baseline,
        candidate=candidate,
        f9_controller=new,
        notes=notes,
    )


def tune_gain(result):
    if "gain_crossings" not in result["candidate"]:
        raise ValueError("请先选择候选控制器，形成开环后再设置目标交越频率。")
    c, curve = result["config"], result["candidate"]
    f, db = curve["frequency_hz"], curve["magnitude_db"]
    target = c["target_hz"]
    if not f[0] <= target <= f[-1]:
        raise ValueError("目标交越频率在有效测量范围之外。")
    offset = float(np.interp(math.log(target), np.log(f), db))
    return _num(c["gain_db"] - offset, "候选增益 / dB", -200.0, 200.0)


def project_result(data, record, run=None):
    current = None
    if record.get("config", {}).get("new_kind") == "f9":
        from . import digital_control

        current = snapshot(run if run is not None else digital_control.simulate(data))
    return analyze(record, current)


def lcl_reference(data, run):
    """Continuous bridge-voltage to measured bridge-current plant at the project operating point."""
    from .current_chain import POINT, _front_end, lcl_matrix

    p = data["power"][data["topology"]]
    net = lcl_matrix(p)
    rec = data["channels"][POINT]
    info = run["info"]
    values = dict(rec["values"], adc_bits=info["bits"], adc_ref_v=info["ref_v"])
    front = _front_end(
        rec["method"], values, max(abs(values["input_min"]), abs(values["input_max"])), require_trip=False
    )
    fs = info["sample_hz"]
    f = np.geomspace(min(5.0, fs / 1000), 0.49 * fs, 401)
    s = 2j * np.pi * f
    response = np.linalg.solve(
        s[:, None, None] * np.eye(3) - net[:, :3], np.broadcast_to(net[:, 3, None], (len(f), 3, 1))
    )[:, 0, 0]
    response *= 1 + s * front.zero_tau
    for tau in (front.slow_tau, front.fast_tau, front.rc_tau):
        response /= 1 + s * tau
    points = np.column_stack(
        [f, 20 * np.log10(abs(response)), np.rad2deg(np.unwrap(np.angle(response)))]
    ).tolist()
    digest = hashlib.sha256(json.dumps(points, separators=(",", ":")).encode("ascii")).hexdigest()
    return dict(name="本工程 LCL 与 IINV 前端", format="连续小信号模型 · A/V", sha256=digest, points=points)


def crossing_rows(result):
    for label, curve in zip(curve_labels(result), (result["baseline"], result["candidate"])):
        for key, kind, unit in (("gain_crossings", "0 dB", "°"), ("phase_crossings", "负实轴", "dB")):
            for hit in curve.get(key, ()):
                yield label, kind, hit["hz"], hit["phase_deg"], hit["margin"], unit


def provenance(result):
    fmt = result["source"]["format"]
    if fmt.startswith("连续小信号模型"):
        return "工程模型"
    choice = result["config"].get("provenance", "auto")
    if choice != "auto":
        return SOURCES[choice]
    return "仪器记录" if fmt == "Bode 100 CSV" else "导入数据"


def curve_labels(result):
    c = result["config"]
    plant = c["meaning"] == "plant"
    base = provenance(result) + ("对象" if plant else "开环")
    if plant and c["plane"] == "iinv":
        base += " · 桥压→反馈电流 (A/V)"
    if c["new_kind"] == "relative":
        return base, "调整后对象" if plant else "候选开环 · 增益调整"
    return base, "候选开环 · " + ("F9 数字控制器" if c["new_kind"] == "f9" else "P / PI")


def clear_axes(figure):
    # Remove shared log axes together without resetting a sibling's range to zero.
    for axis in tuple(figure.axes):
        figure.delaxes(axis)


def draw_bode(figure, result):
    clear_axes(figure)
    magnitude, phase = figure.subplots(2, 1, sharex=True)
    labels = curve_labels(result)
    for key, label, color in (("baseline", labels[0], "#697d90"), ("candidate", labels[1], "#18746e")):
        curve = result[key]
        magnitude.semilogx(curve["frequency_hz"], curve["magnitude_db"], color=color, label=label, lw=1.6)
        phase.semilogx(curve["frequency_hz"], curve["phase_deg"], color=color, lw=1.6)
        hits = curve.get("gain_crossings", [])
        if hits:
            magnitude.scatter([h["hz"] for h in hits], [0.0] * len(hits), s=15, color=color)
    for ax in (magnitude, phase):
        ax.grid(True, which="both", color="#dce5e8", linewidth=0.55)
        ax.margins(x=0.015)
    magnitude.axhline(0, color="#ad6a3c", lw=0.8, ls="--")
    phase.axhline(-180, color="#ad6a3c", lw=0.8, ls="--")
    from matplotlib.font_manager import FontProperties
    font = FontProperties(family=["Microsoft YaHei", "SimHei", "DejaVu Sans"], size=8)
    magnitude.set_ylabel("幅值 (dB)", fontproperties=font)
    phase.set_ylabel("相位 (°)", fontproperties=font)
    phase.set_xlabel("频率 (Hz)", fontproperties=font)
    magnitude.legend(loc="best", prop=font)
    figure.subplots_adjust(left=0.13, right=0.97, bottom=0.13, top=0.94, hspace=0.18)
