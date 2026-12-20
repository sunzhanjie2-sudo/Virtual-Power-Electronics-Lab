"""Dual virtual DSP configuration, pin routing, trace schema and engineering checks."""

import math
import numpy as np

from . import model

FIELDS = {
    "cpu_mhz": ("主核时钟", "MHz", 120, 5, 600),
    "cycles": ("主 ISR 周期数", "周期", 360, 1, 200000),
    "wd_us": ("主核看门狗", "µs", 350, 10, 50000),
    "aux_mhz": ("辅核时钟", "MHz", 60, 1, 600),
    "aux_cycles": ("辅 ISR 周期数", "周期", 180, 1, 200000),
    "aux_boot_ms": ("辅核启动等待", "ms", 20, 0, 2000),
    "heartbeat_ms": ("心跳发送周期", "ms", 2, 0.1, 200),
    "latency_us": ("报文单程延迟", "µs", 200, 1, 50000),
    "timeout_ms": ("心跳超时", "ms", 8, 0.2, 500),
    "leak_ma": ("漏电注入幅值", "mA", 360, 0, 1000),
    "debounce": ("漏电连续判定", "帧", 3, 1, 2000),
    "kp": ("L1 电流 Kp", "V/A", 2.2, 0, 150),
    "ki": ("L1 电流 Ki", "V/(A·s)", 300, 0, 50000),
    "mod_limit": ("调制幅值上限", "标幺", 0.96, 0.05, 1),
    "pv_tau_us": ("Boost 电流时间常数", "µs", 420, 10, 20000),
    "mppt_ms": ("MPPT 扰动间隔", "ms", 40, 1, 500),
    "mppt_v": ("MPPT 扰动步长", "V", 1, 0, 20),
    "gate_ns": ("PWM 至驱动延时", "ns", 0, 0, 5000),
    "bdc_dead_ns": ("BDC 死区", "ns", 0, 0, 5000),
    "inv_dead_ns": ("逆变死区", "ns", 0, 0, 5000),
    "bdc_comp": ("BDC 死区补偿系数", "倍", 0, 0, 1.5),
    "inv_comp": ("逆变死区补偿系数", "倍", 0, 0, 4),
    "network_ns": ("电路步长 (0 快速)", "ns", 0, 0, 2000),
    "ron_comp": ("桥臂压降前馈", "倍", 1, 0, 1.5),
}
ACTIONS = dict(
    leak_on="漏电注入",
    leak_off="清除漏电",
    can_loss="心跳链路中断",
    can_ok="恢复心跳链路",
    cpu_halt="主核 ISR 停顿",
    cpu_back="主核 ISR 恢复",
    aux_halt="辅核停顿",
    aux_resume="辅核恢复",
    shade="光照降至 50%",
    sun="光照恢复",
)
SCENARIOS = {
    "dsp_run": ("双 DSP · 并网跟踪", [(20, "on")], 0, 10),
    "dsp_shade": ("双 DSP · 光照阶跃", [(20, "on"), (1800, "shade"), (2650, "sun")], 0, 10),
    "dsp_leak": ("双 DSP · 漏电保护", [(20, "on"), (1800, "leak_on")], 16, 13),
    "dsp_link": ("双 DSP · 心跳丢失", [(20, "on"), (1800, "can_loss")], 17, 13),
    "dsp_watch": ("双 DSP · 主核停顿", [(20, "on"), (1800, "cpu_halt")], 18, 13),
}
FAULTS = ("辅核漏电保护", "辅核心跳超时", "主核看门狗", "逆变电流越限", "Boost 电流越限", "固件联锁")
# Order is the wire contract with dsp_trace and dsp_trace_frame.
CHANNELS = {
    "grid_v": ("电网瞬时电压", "V"),
    "bridge_a": ("L1 逆变电感电流", "A"),
    "bridge_v": ("逆变桥差模端压", "V"),
    "pv1_input_v": ("PV1 端电压", "V"),
    "pv1_a": ("LPV1 电感电流", "A"),
    "pv2_input_v": ("PV2 端电压", "V"),
    "pv2_a": ("LPV2 电感电流", "A"),
    "mppt1": ("PV1 电压目标", "V"),
    "mppt2": ("PV2 电压目标", "V"),
    "inv_cmp": ("并网 CMP", "计数"),
    "pv1_cmp": ("PV1 CMP", "计数"),
    "pv2_cmp": ("PV2 CMP", "计数"),
    "watch0": ("Watch 0", ""),
    "watch1": ("Watch 1", ""),
    "isr_main": ("主 ISR 次数", "次"),
    "aux_frame": ("辅 ADC 帧", "帧"),
    "debug_pin": ("主 GPIO 调试", ""),
    "permit": ("辅 GPIO 许可", ""),
    "tx": ("心跳发送", "帧"),
    "rx": ("心跳接收", "帧"),
    "rx_age": ("心跳年龄", "µs"),
    "link_ok": ("心跳有效", ""),
    "leak_ma": ("漏电 ADC 回读", "mA"),
    "leak_code": ("漏电 ADC", "码"),
    "leak_count": ("连续越限", "帧"),
    "dsp_trip": ("DSP 封锁原因", "码"),
    "dsp_first_us": ("首次封锁", "µs"),
    "sun": ("相对光照", "pu"),
    "inv_dc_w": ("逆变取电功率", "W"),
    "solar_dc_w": ("光伏送入母线", "W"),
    "main_stop": ("主 ISR 停顿", ""),
    "aux_stop": ("辅核停顿", ""),
    "grid_peak": ("并网峰值保持", "A"),
    "pv_peak": ("Boost 峰值保持", "A"),
    "isr_age": ("ISR 写回年龄", "µs"),
    "wd": ("看门狗超时", ""),
    "i_read": ("IINV 回读", "A"),
    "v_read": ("VG 回读", "V"),
    "fw_enable": ("主核许可", ""),
    "can_value": ("心跳许可位", ""),
    **{f"pin_{ch.lower()}":(ch+" 调理输出","V") for ch in ("VG","IINV","VPV1","IB1","VPV2","IB2","IBAT","ILEAK")},
    "leak_input":("漏电流输入","mA"),
    **{f"hold_{ch.lower()}":(ch+" 已发布锁存值","V") for ch in ("VG","IINV","VPV1","IB1","VPV2","IB2","VBUS","IBAT","ILEAK")},
    **{f"adc_{ch.lower()}":(ch+" ADC 原码","码") for ch in ("VG","IINV","VPV1","IB1","VPV2","IB2","IBAT")},
    **{f"read_{ch.lower()}":(ch+" 回读","V" if ch.startswith("V") else "A") for ch in ("VPV1","IB1","VPV2","IB2","IBAT")},
    "bdc_duty": ("BDC 上管占空比","%"),
    "inv_duty": ("并网桥占空比","%"),
    "pv1_duty": ("Boost 1 占空比","%"),
    "pv2_duty": ("Boost 2 占空比","%"),
    "bdc_eff_duty": ("BDC 等效占空比", "%"),
    "inv_eff_duty": ("并网桥等效占空比", "%"),
    "pv1_eff_duty": ("Boost 1 驱动占空比", "%"),
    "pv2_eff_duty": ("Boost 2 驱动占空比", "%"),
    "grid_a": ("L2 并网电流", "A"),
    "cf_a": ("Cf 支路电流", "A"),
    "cf_v": ("Cf 两端电压", "V"),
    "rd_v": ("Rd 两端电压", "V"),
    "lcl_v": ("LCL 中点电压", "V"),
    "inv_out_v": ("滤波后 INV_L1 对 N", "V"),
    "l1_v": ("L1 端电压", "V"),
    "l2_v": ("L2 端电压", "V"),
    "grid_inst_w": ("电网瞬时功率", "W"),
    "bridge_peak": ("L1 峰值保持", "A"),
    "l1_rms": ("L1 周期有效值", "A"),
    "cf_rms": ("Cf 周期有效值", "A"),
    "l2_rms": ("L2 周期有效值", "A"),
    "inv_active": ("HERIC 有功态", ""),
    "inv_bypass": ("HERIC 交流旁路", ""),
    "inv_blank": ("HERIC 死区", ""),
    "pv1_gate": ("QPV1 驱动", ""),
    "pv2_gate": ("QPV2 驱动", ""),
    **{f"bdc{i}_a": (f"Ldc{i} 电感电流", "A") for i in range(1, 5)},
    **{f"bdc{i}_gate": (f"Q{2*i-1} 驱动 · BDC 上管", "") for i in range(1, 5)},
    "i_sample": ("L1 采样保持器", "V"),
    **{f"qh{i}_gate": (f"QH{i} 驱动", "") for i in range(1,7)},
    **{f"bdc{i}_low_gate": (f"Q{2*i} 驱动 · BDC 下管", "") for i in range(1,5)},
}
AUX_FRAME = (
    "trigger_us",
    "capture_us",
    "finish_us",
    "leak_ma",
    "filtered_ma",
    "code",
    "feedback_ma",
    "watch1",
    "permit",
    "tx",
    "scheduled_delivery_us",
    "halted",
    "watch0",
)
FRAME = (
    "VG_code",
    "IINV_code",
    "VPV1_code",
    "IB1_code",
    "VPV2_code",
    "IB2_code",
    "watch0",
    "watch1",
    "inv_shadow",
    "inv_due_us",
    "inv_before",
    "pv1_shadow",
    "pv_due_us",
    "pv1_before",
    "pv2_shadow",
    "pv2_before",
    "mppt1_v",
    "mppt2_v",
    "gpio",
    "main_isr",
    "received",
    "inv_applied_us",
    "pv1_applied_us",
    "pv2_applied_us",
)
PAIRS = {
    "L1 电流环": ("grid_v", "bridge_a", "i_read", "watch0", "watch1"),
    "桥臂与并网": ("bridge_v", "grid_v", "bridge_a", "grid_a", "inv_cmp", "ac_enabled"),
    "光伏与 MPPT": ("pv1_input_v", "mppt1", "pv1_a", "pv2_a", "pv_w"),
    "母线功率平衡": ("bdc_w", "solar_dc_w", "inv_dc_w", "bus_v", "grid_w"),
    "漏电联锁": ("leak_ma", "leak_count", "permit", "dsp_trip", "ac_enabled"),
    "心跳与超时": ("tx", "rx", "rx_age", "link_ok", "ac_enabled"),
    "主核看门狗": ("main_stop", "isr_main", "isr_age", "wd", "ac_enabled"),
}
CASE_GROUP = dict(zip(SCENARIOS, ("L1 电流环", "光伏与 MPPT", "漏电联锁", "心跳与超时", "主核看门狗")))
GROUPS = {
    "DSP · 电网与电流环": ("grid_v", "bridge_a", "bridge_v", "i_read", "v_read", "inv_cmp", "grid_peak"),
    "DSP · LCL 滤波器": ("grid_a", "cf_a", "cf_v", "rd_v", "lcl_v", "inv_out_v", "l1_v", "l2_v", "grid_inst_w", "bridge_peak"),
    "DSP · 周期有效值": ("l1_rms", "cf_rms", "l2_rms"),
    "DSP · 双路光伏": (
        "pv1_input_v",
        "pv1_a",
        "pv2_input_v",
        "pv2_a",
        "mppt1",
        "mppt2",
        "pv1_cmp",
        "pv2_cmp",
        "pv_peak",
        "sun",
    ),
    "DSP · 固件与时序": (
        "watch0",
        "watch1",
        "fw_enable",
        "debug_pin",
        "isr_main",
        "isr_age",
        "wd",
        "main_stop",
        "aux_stop",
        "aux_frame",
    ),
    "DSP · 心跳与保护": (
        "tx",
        "rx",
        "rx_age",
        "link_ok",
        "can_value",
        "leak_ma",
        "leak_code",
        "leak_count",
        "permit",
        "dsp_trip",
        "dsp_first_us",
    ),
    "DSP · 母线端口": ("inv_dc_w", "solar_dc_w"),
    "DSP · 逐开关状态": ("inv_active","inv_bypass","inv_blank","pv1_gate","pv2_gate","i_sample",
                        *(f"qh{i}_gate" for i in range(1,7)),
                        *(f"bdc{i}_{k}" for i in range(1,5) for k in ("a","gate","low_gate"))),
    "DSP · 调理输出":tuple(k for k in CHANNELS if k.startswith("pin_"))+("leak_input",),
    "DSP · 锁存电压":tuple(k for k in CHANNELS if k.startswith("hold_")),
    "DSP · 转换码和反馈":tuple(k for k in CHANNELS if k.startswith(("adc_","read_"))),
    "DSP · PWM 占空比":tuple(k for k in CHANNELS if k.endswith("_duty")),
}


def normalize(raw):
    if not isinstance(raw, dict) or set(raw) - FIELDS.keys():
        raise ValueError("双 DSP 配置仅接受已知的数值参数。")
    cfg = {}
    for k, (name, unit, default, lo, hi) in FIELDS.items():
        x = raw.get(k, default)
        if type(x) not in (int, float) or not lo <= x <= hi:
            raise ValueError(f"{name} 应在 {lo:g} 至 {hi:g} {unit} 之间。")
        if k == "network_ns" and 0 < x < 250:
            raise ValueError("网络闭环的最大步长为 250 至 2000 ns。填 0 选用原逐开关模型。")
        if k in ("cycles", "aux_cycles", "debounce") and x != int(x):
            raise ValueError(f"{name} 须为整数。")
        cfg[k] = float(x)
    return cfg


def prepare(data, cfg, scans, spec, pins, plant):
    p = data["power"]["dc_single"]
    c = cfg["dsp"]
    main, aux = scans["main"], scans["aux"]
    period = spec["sample_us"]
    aux_period = aux["period_us"]
    if not aux["last_us"] or aux_period < 5 or spec["duration"] * 1000 / aux_period > 500000:
        raise ValueError("请在 F7 核对辅核扫描表，每次最多 50 万帧，最高 200 kHz。")
    if aux["groups"]["B"] and aux["config"]["b_divider"] != 1:
        raise ValueError("双 DSP 需要辅核 ADC B 每帧运行或只使用 ADC A。")
    aux_irq = aux["last_us"] + c["aux_cycles"] / c["aux_mhz"]
    if aux_irq >= aux_period - 1e-7:
        raise ValueError(f"辅核完成需 {aux_irq:g} µs，已越过下一帧 {aux_period:g} µs。")
    if c["wd_us"] <= period:
        raise ValueError("主核看门狗必须大于主核采样周期。")
    packet = 1000 * c["heartbeat_ms"]
    if c["latency_us"] >= packet or 1000 * c["timeout_ms"] <= max(packet, aux_period) + c["latency_us"]:
        raise ValueError("请使报文延迟短于发送周期，超时窗大于发送周期和辅核帧周期的较大值加延迟。")

    def top(name):
        value = math.floor(spec["timer_mhz"] * 1000 / p[name] + 0.5)
        if not 2 <= value <= 65535 or value / spec["timer_mhz"] > period + 1e-7:
            raise ValueError("每个主 ADC 帧至少需要一次并网、Boost 和 BDC 装载，计数上限 65535。")
        return value

    def limit(route):
        v = data["channels"][route]["values"]
        return min(v["threshold_high"], -v["threshold_low"])

    pv1, pv2 = plant["vin1"], plant["vin2"]
    share = p["pv1_share_pct"] * 0.01
    if (
        p["pv_voc_ratio"] <= 1
        or min(pv1, pv2, p["pv_input_cap_uf"], p["pv_l_uh"], p["ac_l1_uh"] + p["ac_l2_uh"]) <= 0
    ):
        raise ValueError("请检查光伏电压、开路倍率、输入电容和电感。")
    if not 20 <= p["grid_hz"] <= 100:
        raise ValueError("双 DSP 的电网频率范围为 20 至 100 Hz。")
    if min(p["ac_l1_uh"],p["ac_l2_uh"],p["ac_cf_uf"]) <= 0 or min(p["ac_rd_ohm"],p["ac_copper_mohm"]) < 0:
        raise ValueError("LCL 的 L1、L2、Cf 必须为正，Rd 和绕组总电阻不能为负。")
    if c["aux_boot_ms"] * 10 != round(c["aux_boot_ms"] * 10):
        raise ValueError("辅核启动等待须对齐 0.1 ms。")
    spec["mcu"] = 2
    spec.update(
        ac_l=plant["ac_l"],
        ac_r=plant["ac_r"],
        line_limit=p["grid_limit_a"],
        ac_kp=c["kp"],
        ac_ki=c["ki"],
        mod_limit=c["mod_limit"],
        vin1=pv1,
        vin2=pv2,
        pmax1=p["pv_power_w"] * share,
        pmax2=p["pv_power_w"] * (1 - share),
        voc_ratio=p["pv_voc_ratio"],
        pv_l=plant["pv_l"],
        pv_r=plant["pv_r"],
        pv_c=plant["pv_c"],
        pv_limit=p["pv_peak_i_limit"],
        pv_tau=c["pv_tau_us"] * 1e-6,
        mppt_v=c["mppt_v"],
        mppt_us=c["mppt_ms"] * 1000,
        ac_trip=limit("inverter_current"),
        pv_trip=min(data["channels"][f"boost_current_{i}"]["values"]["threshold_high"] for i in (1, 2)),
        inv_top=top("ac_fs_khz"),
        pv_top=top("pv_fs_khz"),
        aux_boot=c["aux_boot_ms"] * 1000,
        aux_period=aux_period,
        aux_irq=aux_irq,
        aux_lsb=aux["lsb"],
        aux_max=2 ** aux["device"]["adc_bits"] - 1,
        heartbeat_us=packet,
        latency_us=c["latency_us"],
        timeout_us=c["timeout_ms"] * 1000,
        wd_us=c["wd_us"],
        leak_a=c["leak_ma"] * 0.001,
        leak_limit=limit("leakage_current"),
        leak_count=c["debounce"],
        gate_delay_us=c["gate_ns"]*1e-3,
        bdc_dead_us=c["bdc_dead_ns"]*1e-3,
        inv_dead_us=c["inv_dead_ns"]*1e-3,
        bdc_comp=c["bdc_comp"],
        inv_comp=c["inv_comp"],
        # The built-in firmware retains total L for voltage feed-forward only.
        lcl_l1=plant["lcl_l1"],
        lcl_l2=plant["lcl_l2"],
        lcl_cf=plant["lcl_cf"],
        lcl_rd=plant["lcl_rd"],
        ac_phase_deg=p["ac_phase_deg"],
        pv1_phase_deg=p["pv_phase_deg"],
        pv2_phase_deg=p["pv2_phase_deg"],
    )
    periods=[spec[k]/spec["timer_mhz"] for k in ("top","inv_top","pv_top")]
    if spec["gate_delay_us"] >= min(periods):
        raise ValueError("驱动传播延时必须小于最短的 PWM 周期。")
    if 2*spec["bdc_dead_us"] >= periods[0] or 2*spec["inv_dead_us"] >= periods[1]:
        raise ValueError("死区必须小于对应桥臂 PWM 周期的一半。")
    if min(spec["leak_limit"], spec["ac_trip"], spec["pv_trip"]) <= 0:
        raise ValueError("请检查 ILEAK、IINV 与两路 Boost 的保护门限和极性。")
    for code in ("VG", "IINV", "VPV1", "IB1", "VPV2", "IB2", "ILEAK"):
        case = aux if code == "ILEAK" else main
        r = next((r for r in case["rows"] if r.code == code and r.rank), None)
        if not r or not r.ready_us or r.ready_us > case["last_us"] + 1e-7:
            raise ValueError(f"请在 F7 将 {code} 编入{'辅' if case is aux else '主'}核有效扫描帧。")
        ch = data["channels"][r.route]
        kind = "voltage" if code.startswith("V") else "current"
        v = ch["values"]
        net = model._make_network(kind, ch["method"], v)
        offset = net.nominal(0.0)
        gain = net.nominal(1.0) - offset
        if gain <= 0 or not 0 <= offset < case["device"]["adc_ref_v"]:
            raise ValueError(f"{code} 需要正向线性增益和有效零点。")
        cutoff = next(
            (
                m["value"]
                for m in model.calculate(kind, ch["method"], v)["metrics"]
                if m["label"] == "采样链 -3 dB 截止频率"
            ),
            None,
        )
        for key, val in zip(
            ("gain", "offset", "cutoff", "capture"), (gain, offset, cutoff or 1e9, r.capture_us)
        ):
            spec[code + "_" + key] = val
        if pins is not None:
            pins[code] = dict(
                pin=r.pin,
                lane=r.lane,
                rank=r.rank,
                start_us=r.capture_us - r.cycles / case["config"]["clock_mhz"],
                capture_us=r.capture_us,
                ready_us=r.ready_us,
                role="aux" if case is aux else "main",
            )


def signal_map(a, *, vbus_code=None):
    begin = a.shape[1] - len(CHANNELS)
    result = {}
    for i, (k, (label, u)) in enumerate(CHANNELS.items()):
        y = a[:, begin + i]
        if k in ("dsp_first_us", "isr_age", "rx_age","leak_code") or k.startswith("adc_") or k.endswith(("_cmp","_duty")):
            y = np.where(y < 0, np.nan, y)
        if k == "i_sample":
            y = np.where(y < -1.e29, np.nan, y)
        result[k] = (label, u, y)
    # ADC registers retain their last value on ISR stalls. Before a first
    # conversion (including after reset), there is no valid held voltage.
    for code in ("vg","iinv","vpv1","ib1","vpv2","ib2","ibat","ileak","vbus"):
        if code=="vbus":
            from .prototype import S
            valid=(a[:,S["code"]] if vbus_code is None else vbus_code)>=0
            keys=["hold_vbus"]
        else:
            raw="leak_code" if code=="ileak" else "adc_"+code
            valid=np.isfinite(result[raw][2])
            keys=["hold_"+code,{"vg":"v_read","iinv":"i_read","ileak":"leak_ma"}.get(code,"read_"+code)]
        for k in keys:
            label,unit,values=result[k]
            result[k]=(label,unit,np.where(valid,values,np.nan))
    return result


def results(a, spec, frames, checks, events):
    lanes = signal_map(a)

    def y(k):
        return lanes[k][2]

    first = float(y("dsp_first_us")[-1])
    for k, title in (
        ("permit", "辅核许可"),
        ("link_ok", "心跳有效"),
        ("wd", "主核看门狗"),
        ("dsp_trip", "DSP 封锁"),
    ):
        for i in np.flatnonzero(np.diff(y(k))) + 1:
            v = int(y(k)[i])
            caption = (
                FAULTS[v - 16]
                if k == "dsp_trip" and 16 <= v < 16 + len(FAULTS)
                else ("有效" if v else "解除")
            )
            events.append(dict(kind="外设", tick=int(i), ms=float(a[i, 0]), text=title + " · " + caption))
    events.sort(key=lambda e: e["ms"])
    active = (a[:, 1] == 10) & ((a[:, 14].astype(int) & 128) != 0)
    # Use the last full line period wholly within uninterrupted RUN.
    n = round(10000 / spec["grid_hz"])
    edges = np.flatnonzero(np.diff(np.r_[False, active, False]))
    ends = [end for start, end in zip(edges[::2], edges[1::2]) if end - start > n + 200]
    metrics = dict(
        main_calls=int(y("isr_main")[-1]),
        aux_frames=int(y("aux_frame")[-1]),
        sent=int(y("tx")[-1]),
        received=int(y("rx")[-1]),
        first_block_us=first if math.isfinite(first) else None,
        peak_line_a=float(y("grid_peak")[-1]),
        peak_bridge_a=float(y("bridge_peak")[-1]),
        peak_boost_a=float(y("pv_peak")[-1]),
        adc_frames=len(frames),
        frozen_frames=int(np.sum(frames[:, 12] == 5)),
        period_us=spec["sample_us"],
        isr_write_us=spec["end_scan"] + spec["isr_us"] + spec["irq_delay"],
        aux_write_us=spec["aux_irq"],
    )
    if ends:
        sl = slice(ends[-1] - n, ends[-1])
        v = y("grid_v")[sl]
        i = y("grid_a")[sl]
        # The last C meter reading covers the preceding n intervals, whereas
        # scope samples are instantaneous values at their right endpoints.
        from .prototype import S
        last = ends[-1] - 1
        rms = float(y("l2_rms")[last])
        real = float(a[last, S["grid_w"]])
        omega = 2 * math.pi * spec["grid_hz"]
        angle = omega * a[last,0] * 0.001 + math.radians(spec["grid_shift"])
        span = n * omega * 1e-4
        v_rms = spec["grid_rms"]*math.sqrt(1 - math.cos(2*angle-span)*math.sin(span)/span)
        va = v_rms * rms
        metrics.update(
            window_start_ms=float(a[sl, 0][0]),
            window_end_ms=float(a[sl, 0][-1]),
            line_rms_a=rms,
            bridge_rms_a=float(y("l1_rms")[last]),
            cf_rms_a=float(y("cf_rms")[last]),
            scope_line_rms_a=float(np.sqrt(np.mean(i*i))),
            scope_w=float(np.mean(v*i)),
            bus_mean_v=float(np.mean(a[sl, 4])),
            line_frequency_hz=spec["grid_hz"],
            measured_w=real,
            pf=real / va if va > 1e-6 else 0.0,
            bus_pp_v=float(np.ptp(a[sl, 4])),
            pv_w=float(np.mean(a[sl, 11])),
            bat_a=float(np.mean(a[sl, 9])),
        )
    checks["DSP 封锁后无使能"] = not np.any((y("dsp_trip") > 0) & ((a[:, 14].astype(int) & 192) != 0))
    checks["心跳接收数不超过发送数"] = bool(np.all(y("rx") <= y("tx")))
    return metrics


def quick(cfg):
    if any(e["action"] in ACTIONS for e in cfg["events"]):
        raise ValueError("当前编排包含双 DSP 事件。请先删除这些事件或改选普通工况，再切换快速模式。")
    result = {k: v for k, v in cfg.items() if k not in ("mcu", "dsp", "firmware_sha256")}
    if result["scenario"] in SCENARIOS:
        result["scenario"] = "run"
    return result


def describe(r):
    d = r["dsp"]
    rows = [
        f"主核中断执行 {d['main_calls']} 次，停顿 {d['frozen_frames']} 帧。辅核采样 {d['aux_frames']} 帧，心跳发送 {d['sent']} 帧、收到 {d['received']} 帧。"
    ]
    if "network" in r:
        n = r["network"]
        rows.append(
            f"双 DSP 网络闭环，最大步长 {n['max_step_ns']:g} ns，共 {n['steps']:,} 步，"
            f"网络迭代 {n['iterations']:,} 次，节点电流最大残差 {n['kcl_peak_a']:.4g} A。"
        )
    if "measured_w" in d:
        rows.extend(
            [
                f"末次连续运行的约一个工频周期（积分区间 {d['window_start_ms']-0.1:.1f} 至 {d['window_end_ms']:.1f} ms）。并网有功 {d['measured_w']:+.2f} W，电流 {d['line_rms_a']:.3f} A RMS，有符号功率因数 {d['pf']:+.5f}。",
                f"同期有效值　逆变侧 L1 {d['bridge_rms_a']:.4f} A，滤波支路 Cf {d['cf_rms_a']:.4f} A，并网侧 L2 {d['line_rms_a']:.4f} A。电流关系只对同一时刻的带符号瞬时值成立。",
                f"周期表在 C 积分步上累计。10 kS/s 示波器以各记录点重算为 {d['scope_w']:+.2f} W、{d['scope_line_rms_a']:.4f} A，短时振荡可能漏采。",
                f"母线均值 {d['bus_mean_v']:.2f} V，峰峰值 {d['bus_pp_v']:.2f} V。光伏功率 {d['pv_w']:.1f} W，电池电流 {d['bat_a']:+.3f} A。",
            ]
        )
    else:
        rows.append("没有满足统计时长的连续运行区间，工频周期指标留空。")
    if d["first_block_us"] is not None:
        rows.append(
            f"双 DSP 首次封锁 {d['first_block_us'] / 1000:.6f} ms。封锁、整机故障锁定和触点断开分别记录。"
        )
    return rows


def notes(r):
    if "dsp" not in r:
        return []
    p = r["inputs"]
    return [
        "六　双 DSP 与共用直流母线",
        "整机记录间隔 0.1 ms。pin 为当前调理电压，hold 为最近已发布转换的量化前锁存电压。原始记录中 ADC 码为 −1 时，锁存和回读无效。比较值或占空比为 −1 时表示未装载或已封锁。信号库导出的波形 CSV 将这些无效数据留空。",
        f"主核的中断预算按周期数除以主频计算，替代 F7 的固件时间。辅核每 {p['aux_period']:g} µs 一帧，漏电锁存于 {p['ILEAK_capture']:g} µs，中断写回于 {p['aux_irq']:g} µs。时间从各自帧起点算起。",
        f"并网与 Boost 计数上限分别为 {p['inv_top']:.0f}、{p['pv_top']:.0f}。装载占空比 D 生成调制量 m = 2D − 1。HERIC 按 |m| 给出有功脉宽，极性由 m 决定，其余时间旁路。死区内按电流方向判定续流。内置控制器用 L1 + L2 做前馈，IINV 和过流保护取 RSH_INV 处的 L1 电流。",
        f"L1 {p['lcl_l1']*1e6:g} µH，L2 {p['lcl_l2']*1e6:g} µH，Cf {p['lcl_cf']*1e6:g} µF，Rd {p['lcl_rd']:g} Ω。绕组总电阻各分一半。两电感电流以从桥到电网为正，iCf = iL1 − iL2 指向 INV_N。中点电压为 uCf + Rd × iCf。EPS 断开，电网有功取电网电压与 iL2 乘积的工频周期均值。",
        f"网络闭环由主辅核和保护事件决定开关状态。每次换相重算节点电位，步长上限 {p['closed_graph']['max_step_ns']:g} ns。内置主核按 {p['ron_comp']:g} 倍补偿桥臂压降。MOSFET 取 2 × Ron，IGBT 按有功和旁路区间估算管压降与反并联二极管压降。器件参数保持不变。"
        if "network" in r else
        "按 PWM 边沿、采样和控制事件分段积分，正常开关时子步不超过 2 µs。封锁后 L1 沿理想二极管续流至零。触点闭合且电网在线时保留 L2 对 Cf 的充放电。电池、两路光伏与逆变桥共用直流母线。未计算开关管寄生、反向恢复、接触电弧和尖峰。",
        *([
            "DC+ 电流残差 = 预充 + 电池桥注入 + 两路升压二极管电流 − 逆变级取流 − 电容充电电流 − 泄放电流。端电压 = 内部电压 + ESR × 电容充电电流。残差仅用于检查数值求解。",
            "光伏在交流使能前隔离，有光照时输入电容初值为开路电压。封锁后保留半导体续流，机械触点断开按理想隔离、串联电感电流归零处理。漏电为外部注入，未模拟电弧、开关瞬态或寄生耦合。",
        ] if "network" in r else []),
        "示波器总览记录的是 100 µs 间隔的瞬时值。默认直连通道的峰谷带来自子步极值。示波器在 500 µs/div 及以下自动切换到逐开关记录。可对照单个载波周期与 IINV 采样时刻，导出的原始点为非均匀时间序列。驱动后等效占空比仅供估算，实际功率按逐段开关状态积分。",
        f"辅核有独立许可线。心跳采用单报文延时模型，单程延迟 {p['latency_us']:g} µs，超时 {p['timeout_us']:g} µs。未模拟总线仲裁和芯片指令。Watch 由固件定义，内置主核分别记录 L1 电流给定和误差，辅核记录漏电绝对值与连续越限帧数。",
        "固件与宿主源码 SHA-256　" + r["firmware"],
    ]
