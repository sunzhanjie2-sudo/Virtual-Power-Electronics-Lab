"""Map one active PCS MPPT branch to a public MNA input and replay its F7 channel."""

import numpy as np
from . import adc_scan, current_chain as chain, lab_scope as scope, project


def netlist(data, branch):
    top = data["topology"]
    if top not in ("dc_single", "dc_three") or branch not in (1, 2):
        raise ValueError("工程 PV 联合仿真需要直流耦合的 PCS。")
    from .circuit import from_project
    network = from_project(data)
    v = network.values
    coil = network.parts[f"L_PV{branch}"]
    switch = network.parts[f"Q_PV{branch}"]
    diode = network.parts[f"D_PV{branch}"]
    vin = network.parts[f"B_STR{branch}"].value
    names = {coil.nodes[0]: "mppt", coil.nodes[1]: "switch", "DC_P": "link", "0": "0"}
    share = v["pv1_share_pct"] / 100
    pin = v["pv_power_w"] * (share if branch == 1 else 1 - share)
    bus = v["bus_v"]
    if not pin > 0 or not 0 < vin < bus:
        raise ValueError(f"请先启用 PV{branch} 并将 MPP 电压设在 0 与母线电压之间。")
    if v["switch_device"]:
        raise ValueError("当前单路工程网表使用 MOSFET，请先在主功率选择 MOSFET。")
    fs, inductance = v["pv_fs_khz"] * 1000, coil.value
    dc, ron = coil.series_ohm, switch.value
    vf, rs, rd = diode.value, 0.001, 0.01
    link = network.parts["C_DC_P" if network.split else "C_DC"]
    sections = 2 if network.split else 1
    current = pin / vin
    # Voltage balance including the known hot conduction path at the requested MPP.
    denom = bus + vf + current * (rd - ron)
    duty = (bus + vf - vin + current * (rs + dc + rd)) / denom if denom > 0 else 0
    ripple = (vin - current * (rs + dc + ron)) * duty / (inductance * fs)
    if not 1000 <= fs <= 1e6 or ron <= 0 or not 0 < duty < 0.98 or ripple <= 0 or current <= ripple * 0.5:
        raise ValueError(
            "本试验要求 1–1000 kHz、正导通电阻、0 至 98% 占空比及连续电流。请检查本路功率与电感。"
        )
    ticks = min(10000, int(1e9 / fs))
    clock = round(fs * ticks * 2)
    f_actual = clock / (2 * ticks)
    period = 1 / f_actual

    def element(kind, name, **args):
        return dict(type=kind, name=name, **args)

    elements = [
        element("vdc", "PV", p="mppt", n="0", v=vin, r_ser=rs),
        element("inductor", "LPV", p=names[coil.nodes[0]], n=names[coil.nodes[1]], l=inductance, r_ser=dc, i_init=current),
        element("mosfet", "QPV", d=names[switch.nodes[0]], s=names[switch.nodes[2]], mod_ch=0, pin="A_H", g_on=1 / ron),
        element("diode", "DPV", a=names[diode.nodes[0]], k=names[diode.nodes[1]], vf=vf, g_on=1 / rd),
        element(
            "capacitor",
            "CBUS",
            p="link",
            n="0",
            c=link.value / sections,
            r_esr=link.series_ohm * sections,
            v_init=bus,
        ),
        element("resistor", "Req", p="link", n="0", r=bus / (current * (1 - duty))),
    ]
    mod = dict(
        kind="pwm",
        count_mode="up_down",
        mod_ch=0,
        max_pwm_count=ticks,
        init_pcmd=duty,
        init_duty_cmd=duty,
        max_duty=0.99,
        red_counts=0,
        fed_counts=0,
    )
    probes = [
        dict(id="il_a", label="LPV", kind="elem_i", elem="LPV", unit="A"),
        dict(id="vout_v", label="Vbus", kind="node_v", p="link", n="0", unit="V"),
        dict(id="vsw_v", label="Vds", kind="node_v", p="switch", n="0", unit="V"),
        dict(id="pwm_h", label="QPV", kind="gate", mod_ch=0, pin="A_H"),
    ]
    model = dict(
        schema="sim_ys.mna_netlist.v1",
        name=f"PCS PV{branch} MPP",
        elements=elements,
        probes=probes,
        dsp_bindings=dict(clock_hz=clock, modulators=[mod]),
        simulation=dict(t_stop_s=period * 192, sample_period_s=period / 128),
    )
    params = dict(
        branch=branch,
        input_v=vin,
        input_w=pin,
        bus_v=bus,
        fs_hz=f_actual,
        current_a=current,
        duty=duty,
        ideal_pp_a=vin * (1 - vin / bus) / (inductance * fs),
        corrected_pp_a=ripple,
        source_ohm=rs,
        diode_ohm=rd,
    )
    return model, params


def recalibrate(model, params, baseline):
    """Use integral volt-second error over complete periods as a one-step duty estimate."""
    d, fs, i0 = params["duty"], params["fs_hz"], params["current_a"]
    current, link = baseline["il_a"], baseline["vout_v"]
    start, stop = 4 / fs, 192 / fs
    parts = {item["name"]: item for item in model["elements"]}
    resistance = (
        params["source_ohm"]
        + parts["LPV"]["r_ser"]
        + d / parts["QPV"]["g_on"]
        + (1 - d) * params["diode_ohm"]
    )
    average = scope.measure(current, start, stop)["mean"]
    drift = parts["LPV"]["l"] * (current.at(stop) - current.at(start)) / (stop - start)
    residual = (
        drift
        + (scope.measure(link, start, stop)["mean"] - params["bus_v"]) * (1 - d)
        + resistance * (average - i0)
    )
    slope = params["bus_v"] + parts["DPV"]["vf"] + i0 * (params["diode_ohm"] - 1 / parts["QPV"]["g_on"])
    correction = float(np.clip(residual / slope, -0.005, 0.005))
    return float(np.clip(d - correction, 0.0001, 0.9799))


def capture(data, params, raw, folder):
    branch = params["branch"]
    key = f"boost_current_{branch}"
    top = data["topology"]
    values = data["power"][top]
    case, row = next(
        (case, row)
        for case in adc_scan.analyze(data, project.sampling_points(top)).values()
        for row in case["rows"]
        if row.route == key
    )
    if not row.rank or case["groups"][row.lane][-1].ready_us > 1e6 / row.rate_hz:
        raise ValueError(f"请核对 F7 的 IB{branch} 扫描序位和周期。")
    device = case["device"]
    rec = data["channels"][key]
    v = dict(rec["values"], adc_bits=device["adc_bits"], adc_ref_v=device["adc_ref_v"])
    front = chain._front_end(
        rec["method"], v, max(abs(v["input_min"]), abs(v["input_max"])), require_trip=False
    )
    a = raw["il_a"]
    start, stop = a.t[0], a.t[-1]
    # Local origin is the branch's PWM valley. F7 may be tied to another PWM.
    cfg = case["config"]
    trigger = {"grid": "ac_phase_deg", "pv": "pv_phase_deg", "battery": "bdc_phase_deg"}.get(cfg["trigger"])
    base = (-values.get(trigger, 0.0) / 360 % 1) / case["trigger_hz"]
    local = (-values["pv_phase_deg" if branch == 1 else "pv2_phase_deg"] / 360 % 1) / params["fs_hz"]
    first = (row.capture_us * 1e-6 + base - local) % (1 / row.rate_hz)
    if stop * row.rate_hz > 500000:
        raise ValueError("ADC 帧数超出回放范围。")
    ts = np.arange(first, stop, 1 / row.rate_hz)
    ts = ts[ts >= start]
    if len(ts) < 2:
        raise ValueError("192 个 PWM 周期内 ADC 样本不足，请提高本路实际采样率。")
    uniform = np.linspace(start, stop, 192 * 256 + 1)
    amps = a.at(uniform)
    path = front.path(float(uniform[1] - uniform[0]), float(amps[0]))
    pin = np.array([path.advance(float(i)) for i in amps])
    raw_pin = np.interp(ts, uniform, pin)
    codes = np.array([front.code(x) for x in raw_pin], dtype=float)
    out = {
        **raw,
        "pin_v": scope.Trace(f"IB{branch} 引脚", "V", uniform, pin),
        "sensor_a": scope.Trace("前端折算", "A", uniform, (pin - front.zero) / front.gain),
        "adc_a": scope.Trace("ADC 折算", "A", ts, (codes * front.lsb - front.zero) / front.gain, True),
        "code": scope.Trace("ADC 码", "码", ts, codes, True),
    }
    stats = scope.measure(a, stop - 8 / params["fs_hz"], stop)
    params.update(
        measured_pp_a=stats["pp"],
        measured_mean_a=stats["mean"],
        adc_rate_hz=row.rate_hz,
        adc_samples=len(ts),
        adc_bits=device["adc_bits"],
        capture_us=row.capture_us,
        gain_v_a=front.gain,
        zero_v=front.zero,
        limits="单路等效负载、开环固定占空比、母线预充。F7 后处理不含前路残余电荷及闭环 MPPT。",
    )
    params["mean_error_pct"] = 100 * (stats["mean"] / params["current_a"] - 1)
    project.write_json(folder / "operating-point.json", params)
    (folder / "adc.csv").write_text(
        scope.csv_text(
            ("time_s", "actual_A", "pin_V", "adc_A", "code"),
            zip(ts, a.at(ts), raw_pin, out["adc_a"].y, codes),
        ),
        encoding="utf8",
    )
    return out
