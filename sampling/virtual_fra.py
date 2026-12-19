"""Coherent small-signal injection for the sampled HERIC current loop.

At each tone the complex source is two real quadrature perturbations. Solve for
the periodic steady state of the whole ADC-to-PWM sequence, including each
different delay, instead of pretending a non-integral clock ratio is synchronous.
"""

from fractions import Fraction
import math

import numpy as np

from . import digital_control as dc, frequency_response as fra
from .current_chain import _front_end, state_transition


def _delays(data, run):
    i, cfg = run["info"], run["config"]
    rate, pwm = i["sample_hz"], i["pwm_hz"]
    ratio = Fraction(pwm / rate).limit_denominator(64)
    if not math.isclose(float(ratio), pwm / rate, rel_tol=1e-10):
        raise ValueError("两个时钟在 64 个采样周期内不重复，保留时域结果，请同步时钟后再扫频。")
    n = ratio.denominator
    v = data["power"][i["topology"]]
    case = dc.adc_scan.analyze(data, _points(i["topology"]))[i["role"]]
    key = {"grid": "ac_phase_deg", "pv": "pv_phase_deg", "battery": "bdc_phase_deg"}.get(i["trigger"])
    origin = ((-v.get(key, 0.0) / 360) % 1) / case["trigger_hz"]
    load = (((0.5 if cfg["load_edge"] == "period" else 0.0) - v["ac_phase_deg"] / 360) % 1) / pwm
    events, _ = dc._schedule(
        rate, pwm, origin, load, i["capture_us"], i["ready_us"], i["wcet_us"], (2 * n + 4) / rate + origin
    )
    if len(events) < n or any(e.load is None or e.load - e.capture > dc.PS / rate + 1 for e in events[:n]):
        raise ValueError("存在丢样、覆盖或跨采样拍装载，先检查 F7 与 F9 时序。")
    return [min(1 / rate, (e.load - e.capture) / dc.PS) for e in events[:n]]


def _points(top):
    from .project import sampling_points

    return sampling_points(top)


def _steps(data, run, delays):
    """Return (A_k, b_k) maps and feedback row for x[k+1]=A_k x[k]+b_k r[k]."""
    info = run["info"]
    env = run["native"]["environment"]
    v = data["power"][info["topology"]].copy()
    v.update(run["probe"]["hardware"])
    rec = data["channels"][dc.POINT]
    vals = dict(rec["values"], adc_bits=info["bits"], adc_ref_v=info["ref_v"])
    front = _front_end(
        rec["method"], vals, max(abs(vals[k]) for k in ("input_min", "input_max")), require_trip=False
    )
    switching = env["model"] == "switching"
    if switching:
        v["ac_l2_uh"] += env["grid_l_uh"]
    plant = dc._Plant(v, front)
    ids = [0, 1, 2, 3, *range(6, len(plant.state))]
    a = plant.system[np.ix_(ids, ids)]
    if switching:
        a[0, 0] -= env["path_mohm"] * 1000 / v["ac_l1_uh"]
        a[2, 2] -= env["grid_r_mohm"] * 1000 / v["ac_l2_uh"]
    n = len(ids)
    sections = info["pr_sections"]
    # The previous held voltage occupies state 3. PR memory is e1,e2,y1,y2,...
    single = run["probe"]["single"] and run["probe"]["fraction"] > 0.0
    size = n + (2 + 2 * len(sections) if sections else 0) + int(single)
    basis = np.eye(size + 1)
    sense = plant.pickoff[ids] @ basis[:n] * (1 + env["gain_pct"] / 100)
    sense *= 1 - run["probe"]["fraction"]
    if single:
        sense += run["probe"]["fraction"] * basis[size - 1]
    error = basis[-1] - sense
    real = np.float32 if env["precision"] == 32 else float
    command = float(real(info["kp"])) * error
    update = basis[:-1].copy()
    if single:
        update[-1] = sense
    if sections:
        update[n : n + 2] = error, basis[n]
        for j, branch in enumerate(sections):
            idx = n + 2 + 2 * j
            b0, a1, a2 = [float(real(branch[k])) for k in ("b0", "a1", "a2")]
            update[idx] = b0 * (error - basis[n + 1]) - a1 * basis[idx] - a2 * basis[idx + 1]
            update[idx + 1] = basis[idx]
            command += update[idx]
    steps = []
    for delay in delays:
        first = state_transition(a, delay) @ basis[:n]
        first[3] = command * v["bus_v"] / info["bus_v"]
        update[:n] = state_transition(a, 1 / info["sample_hz"] - delay) @ first
        steps.append((update[:, :-1].copy(), update[:, -1].copy()))
    return steps, sense[:-1]


def inject(steps, sense, omega):
    """Solve x[q]=exp(jωq)x[0], then measure the synchronous response at ω."""
    z = np.exp(1j * omega)
    size, q = len(sense), len(steps)
    transfer = np.eye(size)
    drive = np.zeros((len(z), size), dtype=complex)
    for k, (a, b) in enumerate(steps):
        transfer = a @ transfer
        drive = drive @ a.T + z[:, None] ** k * b
    radius = float(np.max(np.abs(np.linalg.eigvals(transfer))) ** (1 / q))
    lhs = z[:, None, None] ** q * np.eye(size) - transfer
    x = np.linalg.solve(lhs, drive[:, :, None])[:, :, 0]
    feedback = np.zeros(len(z), dtype=complex)
    for k, (a, b) in enumerate(steps):
        carrier = z**k
        feedback += (x @ sense) / carrier / q
        x = x @ a.T + carrier[:, None] * b
    if np.min(np.abs(1 - feedback)) < 1e-12:
        raise ValueError("误差信号接近零，当前频点无法辨识环路增益。")
    return feedback / (1 - feedback), radius


def sweep(data, run):
    info = run["info"]
    if info["algorithm"] not in ("p", "pr", "multi_pr"):
        raise ValueError("预测死拍使用下一拍给定，当前电流环扫频和自动整定支持 P、准 PR 与多谐波准 PR。")
    delays = _delays(data, run)
    fs = info["sample_hz"]
    # Refine the sweep near every resonator, especially narrow harmonic PR branches.
    freq = np.geomspace(min(2, fs / 1000), 0.49 * fs, 481)
    for part in info["pr_sections"]:
        center = info["line_hz"] * part["order"]
        offsets = np.geomspace(0.002, 0.2 * center, 32)
        freq = np.r_[freq, center, center - offsets, center + offsets]
    f = np.unique(freq[(freq > 0) & (freq < 0.5 * fs)])
    response, radius = inject(*_steps(data, run, delays), math.tau * f / fs)
    if not np.all(np.isfinite(response)) or not math.isfinite(radius):
        raise ValueError("扫频未收敛，请检查电路参数与增益。")
    curve = fra._curve(
        f, 20 * np.log10(np.maximum(1e-30, abs(response))), np.rad2deg(np.unwrap(np.angle(response)))
    )
    curve.update(radius=radius, delays_us=[t * 1e6 for t in delays])
    return curve


def crossing(curve):
    hits = curve.get("gain_crossings", [])
    return hits[-1]["hz"] if hits else None


def suggest(run, curve, cfg):
    """Rank bandwidth proposals only. Each proposed gain must be remeasured."""
    i = run["info"]
    f = np.asarray(curve["frequency_hz"])
    if not f[0] <= cfg["target_hz"] <= f[-1]:
        raise ValueError("交越目标超过本工程扫频范围。")
    l1, l2, c = i["l1_uh"] * 1e-6, i["l2_uh"] * 1e-6, i["cf_uf"] * 1e-6
    ceiling = min(i["sample_hz"] / 8, math.sqrt((l1 + l2) / (l1 * l2 * c)) / math.tau / 3)
    db = np.asarray(curve["magnitude_db"])
    phase = np.asarray(curve["phase_deg"])
    base = i["bandwidth_hz"]
    direct = base * 10 ** (-np.interp(np.log(cfg["target_hz"]), np.log(f), db) / 20)
    proposals = np.unique(np.r_[np.geomspace(min(base, ceiling) * 0.15, ceiling, 60), min(ceiling, direct)])
    ranked = []
    for bw in proposals:
        if abs(bw / base - 1) < 0.005:
            continue
        estimate = fra._curve(f, db + 20 * math.log10(bw / base), phase)
        fc = crossing(estimate)
        if fc and margins_ok(estimate, cfg, check_poles=False):
            ranked.append((abs(math.log(fc / cfg["target_hz"])), float(bw)))
    return [bw for _, bw in sorted(ranked)]


def margins_ok(curve, cfg, check_poles=True):
    pm, gm = curve.get("worst_pm_deg"), curve.get("worst_gm_db")
    return (
        pm is not None
        and pm >= cfg["pm_deg"]
        and gm is not None
        and gm >= cfg["gm_db"]
        and not curve["singular"]
        and (not check_poles or curve["radius"] < 1)
    )
