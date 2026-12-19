"""Sampled current loops for a stiff sinusoidal grid and a series R-L filter.

Controller phasors are peak values. A positive current leaves the PCS. The
complex state in three-phase mode is amplitude-invariant Clarke α+jβ, with
the d axis aligned to the positive-sequence phase-A grid voltage.
"""
from __future__ import annotations

import math
import numpy as np

from .power_options import split_link_offset_v


def _phase_values(vector, phases):
    """Project a Clarke vector onto the physical phase axes."""
    if phases == 1:
        return (vector.real,)
    real, imag = vector.real, vector.imag
    return (real, -.5 * real + math.sqrt(3) / 2 * imag,
            -.5 * real - math.sqrt(3) / 2 * imag)


def _bandwidth(values, sample_hz, algorithm):
    if algorithm == 2:
        return 0.
    l1, l2 = values["ac_l1_uh"] * 1e-6, values["ac_l2_uh"] * 1e-6
    cap = values["ac_cf_uf"] * 1e-6
    resonance = math.sqrt((l1 + l2) / (l1 * l2 * cap)) / (2 * math.pi)
    limit = min(sample_hz / 8, resonance / 3)
    requested = values.get("grid_control_bw_hz", 0.)
    if not 0 <= requested <= limit:
        raise ValueError(f"电流环带宽应为 0（自动）至 {limit:.2f} Hz，受采样率及 LCL 谐振频率约束。")
    return requested or min(1000., sample_hz / 12, resonance / 4)


def _resonator(ts, omega, kp):
    return resonator_coefficients(ts, omega, 12 * kp, omega * .1)


def resonator_coefficients(ts, omega, kr, wc):
    """Tustin discretization of 2 Kr wc s / (s² + 2 wc s + w0²)."""
    w2 = (omega * ts) ** 2
    denominator = 4 + 4 * wc * ts + w2
    return (4 * kr * wc * ts / denominator, (2 * w2 - 8) / denominator,
            (4 - 4 * wc * ts + w2) / denominator)


def simulate_grid_current(topology, values, power_ac, algorithm, time, *, step_demo=False):
    """Simulate at the device carrier clock; evaluate output at requested times.

    algorithm=1 selects single-phase quasi-PR or three-phase dq PI; 2 uses
    one-step model inversion. Source phase, frequency and plant are known.
    Commands are held until the next carrier boundary. The sampled RL plant
    exactly integrates the held bridge voltage and continuous grid voltage.
    The optional one-off half-to-full reference step occurs half a line cycle
    after t=0; only the next control update can react to it.
    """
    if algorithm not in (1, 2) or topology in ("pv", "battery"):
        raise ValueError("并网电流环需要交流桥及有效的闭环算法。")
    time = np.asarray(time, dtype=float)
    if (time.ndim != 1 or not time.size or not np.all(np.isfinite(time))
            or time[0] < 0 or np.any(np.diff(time) < 0)):
        raise ValueError("电流环观测时刻必须为非负、递增的一维数组。")
    phases = 3 if topology.endswith("_three") else 1
    fs, line_hz = values["ac_fs_khz"] * 1000., values["grid_hz"]
    if line_hz <= 0 or fs < 16 * line_hz:
        raise ValueError("采样电流环要求器件开关频率至少为工频的 16 倍。")
    ts, omega = 1 / fs, 2 * math.pi * line_hz
    step_time = .5 / line_hz if step_demo else None
    bandwidth = _bandwidth(values, fs, algorithm)
    resistance = values["ac_copper_mohm"] * 1e-3
    inductance = (values["ac_l1_uh"] + values["ac_l2_uh"]) * 1e-6
    offset = split_link_offset_v(values) if phases == 3 else 0.
    rail = values["bus_v"] / (2 if phases == 3 else 1)
    hi, lo = rail - offset, -rail - offset
    if not lo < 0 < hi:
        raise ValueError("控制电压限幅要求母线正负轨跨越零电平。")
    zeros = np.zeros((phases, time.size)) if power_ac == 0 else None
    if zeros is not None:
        return dict(reference_a=zeros, current_a=zeros.copy(), voltage_cmd_v=zeros.copy(),
                    tracking_rms_a=0., clipped=False, sample_hz=fs, bandwidth_hz=bandwidth,
                    step_time_s=step_time)

    vg = math.sqrt(2 / phases) * values["grid_v"]
    reactive = abs(power_ac) * math.sqrt(max(0., 1 / values["pf"] ** 2 - 1))
    full_ref = 2 * complex(power_ac, -reactive) / (phases * vg)
    i_star = full_ref * .5 if step_demo else full_ref
    # i[k+1] = a i[k] + b u[k] - Re{g exp(j w t[k])}; no Euler pole.
    decay = resistance / inductance
    one_minus_a = -math.expm1(-decay * ts)
    a = math.exp(-decay * ts)
    b = one_minus_a / resistance if resistance else ts / inductance
    z = complex(np.exp(1j * omega * ts))
    impedance = complex(resistance, omega * inductance)
    g = vg * (np.expm1(1j * omega * ts) + one_minus_a) / impedance
    discrete_impedance = (np.expm1(1j * omega * ts) + one_minus_a) / b
    required = discrete_impedance * i_star + g / b
    kp = 2 * math.pi * bandwidth * inductance
    ki = 2 * math.pi * bandwidth * resistance
    steady_i = i_star
    integral = 0j
    if algorithm == 1 and phases == 1:
        gain, b1, b2 = _resonator(ts, omega, kp)
        h_res = gain * (1 - z ** -2) / (1 + b1 / z + b2 / z**2)
        steady_i = (vg - g / b + (kp + h_res) * i_star) / (kp + h_res + discrete_impedance)
    elif algorithm == 1:
        # Initialize in periodic equilibrium, including the voltage hold.
        if ki:
            integral = required - vg - 1j * omega * inductance * i_star
        else:
            steady_i = (vg - g / b + kp * i_star) / (kp + discrete_impedance - 1j * omega * inductance)

    phase_offset = (values.get("ac_phase_deg", 0.) / 360.) % 1.
    ticks = time * fs + phase_offset
    nearest = np.rint(ticks)
    ticks = np.where(abs(ticks - nearest) <= 8 * np.finfo(float).eps * np.maximum(1., ticks),
                     nearest, ticks)
    # In the linear region the initial state already satisfies the periodic
    # equations. For saturation, pre-run four line cycles from that estimate.
    # If a caller observes only the tail after the step, also solve through
    # the event from the preceding equilibrium.
    step_tick = step_time * fs + phase_offset if step_demo else None
    start_tick = min(ticks[0], step_tick) if step_demo else ticks[0]
    if float(ticks[-1] - start_tick) > 60_000:
        raise ValueError("电流环观测范围超过 60000 个控制周期。")
    warm = min(50_000, math.ceil(4 * fs / line_hz)) if abs(required) >= min(hi, -lo) else 0
    first = math.floor(start_tick) - warm
    indices = np.floor(ticks).astype(np.int64) - first
    n = int(indices[-1]) + 1
    tick_t = (np.arange(n) + first - phase_offset) * ts
    rotors = np.exp(1j * omega * tick_t)
    i_state = steady_i * rotors[0]
    if phases == 1:
        i_state = i_state.real
    if algorithm == 1 and phases == 1:
        error = (i_star - steady_i) * rotors[0]
        e1, e2 = (error / z).real, (error / z**2).real
        y1, y2 = (h_res * error / z).real, (h_res * error / z**2).real

    currents = np.empty(n, dtype=complex)
    differential = np.empty(n, dtype=complex)
    commands = np.empty((phases, n))
    clipped = False
    for k, rotor in enumerate(rotors):
        currents[k] = i_state
        if step_demo and first + k >= step_tick:
            i_star = full_ref
        if algorithm == 2:
            # Predict the known next reference and remove the known grid forcing.
            wanted = ((i_star * z + g) * rotor - a * i_state) / b
        elif phases == 1:
            error = (i_star * rotor).real - i_state
            resonant = gain * (error - e2) - b1 * y1 - b2 * y2
            wanted = (vg * rotor).real + kp * error + resonant
            e2, e1, y2, y1 = e1, error, y1, resonant
        else:
            measured = i_state * rotor.conjugate()
            error = i_star - measured
            wanted = (vg + kp * error + integral + 1j * omega * inductance * measured) * rotor
        phase_commands = _phase_values(wanted, phases)
        limited = tuple(min(hi, max(lo, x)) for x in phase_commands)
        saturated = phase_commands != limited
        clipped |= saturated and k >= indices[0]
        commands[:, k] = limited
        if phases == 3:
            va, vb, vc = limited
            applied = complex((2 * va - vb - vc) / 3, (vb - vc) / math.sqrt(3))
            forcing = g * rotor
            if algorithm == 1:
                # Conditional integration: allow error corrections directed out
                # of saturation even when one of the three phase poles clips.
                push = ((wanted - applied) * (error * rotor).conjugate()).real
                if not saturated or push <= 0:
                    integral += ki * ts * error
        else:
            applied = limited[0]
            forcing = (g * rotor).real
        differential[k] = applied
        i_state = a * i_state + b * applied - forcing

    # Evaluate the actual intersample RL response under each held command.
    delta = (ticks - np.floor(ticks)) * ts
    one_minus_decay = -np.expm1(-decay * delta)
    gain_u = one_minus_decay / resistance if resistance else delta / inductance
    grid_term = vg * rotors[indices] * (np.expm1(1j * omega * delta) + one_minus_decay) / impedance
    if phases == 1:
        grid_term = grid_term.real
    observed = (np.exp(-decay * delta) * currents[indices] + gain_u * differential[indices] - grid_term)
    ref = full_ref * np.where(time < step_time, .5, 1.) if step_demo else full_ref
    reference = np.asarray(_phase_values(ref * np.exp(1j * omega * time), phases))
    measured = np.asarray(_phase_values(observed, phases))
    return dict(reference_a=reference, current_a=measured, voltage_cmd_v=commands[:, indices],
                tracking_rms_a=float(np.sqrt(np.mean((measured - reference)**2))),
                clipped=bool(clipped), sample_hz=fs, bandwidth_hz=bandwidth, step_time_s=step_time)
