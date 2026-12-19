"""Steady-state loss allocation for the switching study."""

from __future__ import annotations

import math

from .isolated_battery import battery_switching_waveform
from .power_options import conduction_loss, phase_angles, split_link_offset_v


LOSS_COLUMNS = ("conduction_w", "switching_w", "copper_w", "core_w", "esr_w")
STAGE_NAMES = {"pv": "PV Boost", "battery": "电池 BDC", "grid": "并网级／LCL",
               "balance": "母线平衡桥", "bus": "直流母线电容"}


def _add_loss(rows, v, stage, ref, note, *, conduction=0., switching=0., copper=0., core=0., esr=0.,
              devices=0):
    total = conduction + switching + copper + core + esr
    device_w = total / devices if devices else None
    temperature = v["amb_c"] + v["rtheta"] * device_w if devices else None
    rows.append({
        "stage": stage, "ref": ref, "conduction_w": conduction, "switching_w": switching,
        "copper_w": copper, "core_w": core, "esr_w": esr, "total_w": total, "quantity": devices or 1,
        "device_w": device_w, "temperature_c": temperature, "limit_c": v["tj_max"] if devices else None,
        "note": note,
    })


def _add_frequency(rows, stage, ref, carrier_khz, effective_khz, note):
    rows.append({
        "stage": stage, "ref": ref, "carrier_khz": carrier_khz, "effective_khz": effective_khz,
        "nominal_period_us": 1000/carrier_khz if carrier_khz else None, "note": note,
    })


def _switching_power(v, stage_prefix, frequency_khz, block_v, switch_a):
    energy_uj = v.get(f"{stage_prefix}e_uj", v["e_uj"])
    reference_v = v.get(f"{stage_prefix}e_ref_v", v["e_ref_v"])
    reference_a = v.get(f"{stage_prefix}e_ref_a", v["e_ref_a"])
    return energy_uj * 1e-3 * frequency_khz * (block_v/reference_v) * (switch_a/reference_a)


def _boost_profile(current, vin, bus, inductance_h, fs_khz):
    """Return MOS/diode mean-square, diode mean current, and mean edge current."""
    if not current:
        return 0., 0., 0., 0., False
    duty = 1-vin/bus
    rise_per_period = vin/(inductance_h*fs_khz*1000)
    ripple = rise_per_period*duty
    if current >= ripple/2:
        i2 = current**2 + ripple**2/12
        return duty*i2, (1-duty)*i2, (1-duty)*current, current, False
    slope_ratio = vin/(bus-vin)
    on = math.sqrt(2*current/(rise_per_period*(1+slope_ratio)))
    off = on*slope_ratio
    peak = rise_per_period*on
    return on*peak**2/3, off*peak**2/3, off*peak/2, peak/2, True


def _pv_losses(topology, v, metrics, rows, frequencies):
    legacy = topology == "pv"
    if legacy:
        pv_current = metrics.get("低压端升压输入电流", v["power_w"]/v["low_v"]/(v["dc_eta"]/100))
        branches = [("", v["low_v"], pv_current)]
        fs, inductance, dcr = v["dc_fs_khz"], v["dc_l_uh"], v["dc_dcr_mohm"]
    else:
        first_power = v["pv_power_w"]*v["pv1_share_pct"]/100
        first_v, second_v = v["pv_low_v"], v["pv2_low_v"] or v["pv_low_v"]
        branches = [("1", first_v, first_power/first_v),
                    ("2", second_v, (v["pv_power_w"]-first_power)/second_v)]
        fs, inductance, dcr = v["pv_fs_khz"], v["pv_l_uh"], v["pv_dcr_mohm"]
    resistance = v.get("pv_mos_r_mohm", v["mos_r_mohm"])
    forward_v = v.get("rectifier_v", 1.3) if legacy else v.get("pv_rectifier_v", 1.3)
    for suffix, voltage, current in branches:
        on_i2, off_i2, diode_mean, edge_a, dcm = _boost_profile(current, voltage, v["bus_v"],
                                                               inductance*1e-6, fs)
        route = f"PV{suffix}" if suffix else "Boost"
        note = "断续导通 DCM，按上升／下降斜率和停流区间求电流。" if dcm else "按连续导通的三角纹波求区间均方。"
        if not current:
            note = "支路停机，开关和磁芯交变损耗为零。"
        switch_ref, diode_ref, inductor_ref = (f"QPV{suffix}", f"DPV{suffix}", f"LPV{suffix}") if suffix else (
            "Q1", "D1", "L1")
        _add_loss(rows, v, "pv", switch_ref, note + "按所选通态曲线和测试点换流能量折算。",
                  conduction=conduction_loss(v, max(0., current-diode_mean), on_i2, resistance),
                  switching=_switching_power(v, "pv_", fs, v["bus_v"], edge_a), devices=1)
        _add_loss(rows, v, "pv", diode_ref, "正向压降乘二极管全周期平均电流。结温采用给定的等效器件热阻。",
                  conduction=forward_v*diode_mean, devices=1)
        _add_loss(rows, v, "pv", inductor_ref, note + "铜耗按热态 DCR，磁芯按输入热耗。",
                  copper=(on_i2+off_i2)*dcr*1e-3, core=v.get("pv_core_w", 0.) if current else 0.)
        carrier_phase = (v.get("pv_phase_deg", 0.) + (v.get("pv2_phase_deg", 180.) if suffix == "2" else 0.)) % 360
        _add_frequency(frequencies, "pv", f"{route} · {switch_ref}", fs, fs if current else 0.,
                       f"载波初相 {carrier_phase:.4g}°，整流器随所属开关支路换流。" if current else "本工况支路停机。")


def _positive_moments(mean, ripple):
    if ripple == 0:
        peak = max(0., mean)
        return peak, peak**2
    high = max(0., mean+ripple/2)
    low = max(0., mean-ripple/2)
    return (high**2-low**2)/(2*ripple), (high**3-low**3)/(3*ripple)


def _add_battery_repeat(frequencies, v, count, fs, active):
    if count <= 1:
        return
    uniform = v.get("bdc_interleave", 0) == 0
    note = ("均匀交错且均流时，合成载波纹波重复频率为相数乘单相频率。" if uniform else
            "相位按所选设置。合成以单相载波为基本重复周期。")
    _add_frequency(frequencies, "battery", "BDC 母线合成", fs, fs*(count if uniform else 1) if active else 0., note)


def _battery_losses(v, metrics, rows, frequencies):
    avg = metrics.get("电池端平均电流", metrics.get("低压端升压输入电流", 0.))
    count = int(v["phases"])
    fs = v["dc_fs_khz"]
    high_duty = v["low_v"]/v["bus_v"]
    ripple = (v["low_v"]*(1-high_duty)/(v["dc_l_uh"]*1e-6*fs*1000)) if avg else 0.
    phase_avg = avg/count
    phase_i2 = phase_avg**2 + ripple**2/12
    edge_current = (abs(phase_avg-ripple/2)+abs(phase_avg+ripple/2))/2
    edge_loss = _switching_power(v, "dc_", fs, v["bus_v"], edge_current)
    resistance = v.get("dc_mos_r_mohm", v["mos_r_mohm"])
    positive = _positive_moments(phase_avg, ripple)
    negative = _positive_moments(-phase_avg, ripple)
    upper_loss = conduction_loss(v, *negative, resistance) + conduction_loss(v, *positive, resistance, diode=True)
    lower_loss = conduction_loss(v, *positive, resistance) + conduction_loss(v, *negative, resistance, diode=True)
    active_side = "高侧" if avg < 0 else "低侧"
    if abs(phase_avg) < ripple/2:
        mode = "相电流跨零。按允许电流反向的强制同步 PWM 估算。"
    else:
        mode = "充电 Buck。" if avg < 0 else "放电 Boost。" if avg > 0 else "本工况停机。"
    for phase, carrier_phase in enumerate(phase_angles(v, count), 1):
        upper_ref, lower_ref = f"Q{phase*2-1}", f"Q{phase*2}"
        for side, duty, cond, ref in (("高侧", high_duty, upper_loss, upper_ref),
                                       ("低侧", 1-high_duty, lower_loss, lower_ref)):
            _add_loss(rows, v, "battery", ref, mode + f"{side}导通。换流能量分配至{active_side}。",
                      conduction=cond*duty, switching=edge_loss if side == active_side else 0.,
                      devices=1)
        _add_loss(rows, v, "battery", f"Ldc{phase}", mode + "每相均流。铜耗按热态 DCR，磁芯按输入热耗。",
                  copper=phase_i2*v["dc_dcr_mohm"]*1e-3, core=v.get("dc_core_w", 0.) if avg else 0.)
        _add_frequency(frequencies, "battery", f"{upper_ref}/{lower_ref} · 第 {phase} 相",
                       fs, fs if avg else 0., f"载波初相 {carrier_phase:.4g}°，同相上下管互补。")
    _add_battery_repeat(frequencies, v, count, fs, bool(avg))


def _isolated_losses(v, state, rows, frequencies):
    import numpy as np

    count, fs = state["total_modules"], state["frequency_hz"] / 1000
    active = bool(state["bus_power_w"])
    clock = (np.arange(512) + .5) / (512 * state["frequency_hz"])
    waveform = battery_switching_waveform(state, clock)
    resistance = v["dc_mos_r_mohm"]
    model = state["kind"].upper()
    for high, ref, voltage, wave_prefix, side in (
            (True, "QBH1–QBH4", v["bus_v"], "bus", "high"),
            (False, "QBL1–QBL4", v["low_v"], "battery", "low")):
        current = waveform[f"{wave_prefix}_current_a"]
        forward = np.where(current < 0 if high else current > 0, np.abs(current), 0.)
        reverse = np.abs(current) - forward
        on_loss = conduction_loss(v, float(np.mean(forward)), float(np.mean(forward**2)), resistance)
        freewheel_loss = conduction_loss(v, float(np.mean(reverse)), float(np.mean(reverse**2)),
                                         resistance, diode=True)
        edge_current = state[f"{side}_switch_commutation_a"]
        switching = _switching_power(v, "dc_", fs, voltage, edge_current)
        _add_loss(rows, v, "battery", ref, f"{model} 每模块四只桥臂开关，每时刻两只通流。"
                  "开关项按模型换流边沿电流与输入能量折算。器件电容和死区相关能量需按实际工况估算。",
                  conduction=2*count*(on_loss+freewheel_loss), switching=4*count*switching,
                  devices=count*4)
    label = "T/Lσ" if model == "DAB" else "T/LrH/LrB"
    copper = count*1e-3*(state["high_bridge_rms_a"]**2*v["iso_hv_dcr_mohm"]
                       + state["low_bridge_rms_a"]**2*v["iso_lv_dcr_mohm"])
    _add_loss(rows, v, "battery", label, "每模块两侧绕组和串联磁件各用实际热态 DCR。磁芯损耗采用设定值。",
              copper=copper, core=v["iso_core_w"]*count if active else 0.)
    if model == "CLLC":
        for prefix, ref, key in (("high", "CrH", "cllc_cr_hv_esr_mohm"), ("low", "CrB", "cllc_cr_lv_esr_mohm")):
            _add_loss(rows, v, "battery", ref, "该侧串联谐振电容按基波电流有效值和热态 ESR 计算。",
                      esr=count*state[f"{prefix}_bridge_rms_a"]**2*v[key]*1e-3)
    for index, angle in enumerate(phase_angles(v, count), 1):
        _add_frequency(frequencies, "battery", f"{model} 模块 {index} · 两侧全桥", fs, fs if active else 0.,
                       f"模块载波初相 {angle:g}°。每侧全桥各自按载波周期换流。")
    _add_battery_repeat(frequencies, v, count, fs, active)


def _grid_loss_terms(topology, v, real_power):
    three_phase = topology.endswith("_three")
    phase_voltage = v["grid_v"]/math.sqrt(3) if three_phase else v["grid_v"]
    phases = 3 if three_phase else 1
    reactive = abs(real_power)*math.sqrt(max(0., 1/v["pf"]**2-1))
    grid_i = complex(real_power, -reactive)/(phases*phase_voltage)
    angular = 2j*math.pi*v["grid_hz"]
    inductance1 = v["ac_l1_uh"]*1e-6
    inductance2 = v["ac_l2_uh"]*1e-6
    copper_r = v["ac_copper_mohm"]*1e-3/2
    tap_v = phase_voltage + (copper_r + angular*inductance2)*grid_i
    cap_i = tap_v/(v["ac_rd_ohm"] + 1/(angular*v["ac_cf_uf"]*1e-6)) if real_power else 0.
    bridge_i = grid_i + cap_i
    if three_phase:
        reference_v = tap_v + (copper_r + angular*inductance1)*bridge_i
    else:
        reference_v = phase_voltage + (2*copper_r + angular*(inductance1+inductance2))*grid_i
    return phases, grid_i, cap_i, bridge_i, reference_v


def _grid_losses(topology, v, metrics, rows, frequencies):
    phases, grid_i, cap_i, bridge_i, reference_v = _grid_loss_terms(
        topology, v, metrics.get("PCS 并网有功功率", v["power_w"]))
    active = abs(bridge_i) > 0
    is_heric = topology in ("heric", "dc_single", "ac_single")
    fs, bus = v["ac_fs_khz"], v["bus_v"]
    inductance = v["ac_l1_uh"]*1e-6
    bridge_ripple_factor = 2 if topology in ("pcs", "single") else 1
    step_denominator = inductance*fs*1000*bridge_ripple_factor
    hot_resistance = v["mos_r_mohm"]
    mid_resistance = v.get("ttype_mid_r_mohm", 0.)
    bypass_resistance = v.get("ac_bypass_r_mohm", v["mos_r_mohm"])
    damping_loss = phases*v["ac_rd_ohm"]*abs(cap_i)**2
    cycles = 720
    active_cond = [0., 0.]
    bypass_i2, bypass_i = [0., 0.], [0., 0.]
    commutation_va = [0., 0.]
    commutation_fraction = [0., 0.]
    ripple_i2 = 0.
    upper_offset = -split_link_offset_v(v)
    for sample in range(cycles) if active else ():
        angle = math.tau*(sample+.5)/cycles
        rotating = complex(math.cos(angle), math.sin(angle))
        voltage = math.sqrt(2)*(reference_v*rotating).real
        current = math.sqrt(2)*(bridge_i*rotating).real
        sector = int(voltage < 0)
        direction = int(current < 0)
        if phases == 3:
            rail = bus/2 + (1 if sector == 0 else -1)*upper_offset
        else:
            rail = bus
        duty = min(1., abs(voltage)/rail)
        ripple = rail*duty*(1-duty)/step_denominator
        ripple_i2 += ripple**2/12/cycles
        i2 = (current**2+ripple**2/12)/cycles
        active_cond[sector] += duty * conduction_loss(v, abs(current)/cycles, i2,
                                                       hot_resistance, diode=sector != direction)
        bypass_i2[direction] += (1-duty)*i2
        bypass_i[direction] += (1-duty)*abs(current)/cycles
        if 0 < duty < 1:
            commutation_va[sector] += rail*abs(current)/cycles
            commutation_fraction[sector] += 1/cycles
    joule_multiplier = 1e-3*fs/(v["e_ref_v"]*v["e_ref_a"])
    if phases == 3:
        for sector, suffix in enumerate((1, 2)):
            outer = "/".join(f"Q{phase}{suffix}" for phase in "ABC")
            middle = "/".join(f"Q{phase}{suffix+2}" for phase in "ABC")
            _add_loss(rows, v, "grid", outer, "三相同类外管。导通按正或负电平占用。换流按对应半母线。",
                      conduction=phases*active_cond[sector],
                      switching=phases*v["e_uj"]*joule_multiplier*commutation_va[sector], devices=phases)
            _add_loss(rows, v, "grid", middle, "零电平两只中点管串联导通。换流能量按对应正负电平分配。",
                      conduction=phases*(conduction_loss(v, bypass_i[sector], bypass_i2[sector], mid_resistance)
                                         + conduction_loss(v, bypass_i[1-sector], bypass_i2[1-sector],
                                                           mid_resistance, diode=True)),
                      switching=phases*v["ttype_mid_e_uj"]*joule_multiplier*commutation_va[sector],
                      devices=phases)
            _add_frequency(frequencies, "grid", f"T 型 Q{suffix}/Q{suffix+2} · 各相", fs,
                           fs*commutation_fraction[sector],
                           "单位工频周期按各器件有 PWM 脉冲区间折算换流频次。")
    else:
        first = 2*int(v["phases"])+1 if topology == "pcs" else 1
        switch_names = [f"QH{x}" if topology in ("dc_single", "ac_single") else f"Q{first+x-1}"
                        for x in (1, 2, 3, 4, 5, 6)]
        for sector, pair in enumerate(((0, 3), (1, 2))):
            zero_cond = 0. if is_heric else .5 * (
                conduction_loss(v, sum(bypass_i), sum(bypass_i2), hot_resistance)
                + conduction_loss(v, sum(bypass_i), sum(bypass_i2), hot_resistance, diode=True))
            reference = "/".join(switch_names[index] for index in pair)
            if is_heric:
                switch_va = 2*commutation_va[sector]
                gate_fraction = commutation_fraction[sector]
                note = "单管换流按其极性有效 PWM 区间折算。桥差模脉冲周期为载波周期。"
                allocation = "主桥对应电压极性的两只开关。导通及换流功率按该极性时间积分。"
            else:
                switch_va = sum(commutation_va)
                gate_fraction = sum(commutation_fraction)
                note = "H4 单极性调制。桥臂门极按载波重复，桥差模脉冲重复频率为两倍载波。"
                allocation = "对角开关导通含零态均分，每载波两个有效硬换流组的总功耗由四只主桥管均分。"
            _add_loss(rows, v, "grid", reference, allocation,
                      conduction=2*active_cond[sector] + zero_cond,
                      switching=v["e_uj"]*joule_multiplier*switch_va, devices=2)
            _add_frequency(frequencies, "grid", reference, fs, fs*gate_fraction, note)
        if not is_heric:
            _add_frequency(frequencies, "grid", "H4 桥差模输出", fs, 2*fs if active else 0.,
                           f"单极性调制差模重复周期 {500/fs:.4g} µs。")
        if is_heric:
            for direction, ref in enumerate(switch_names[4:]):
                diode_power = (conduction_loss(v, bypass_i[1-direction], bypass_i2[1-direction],
                                               bypass_resistance, diode=True) if v["switch_device"] == 1
                               else v["aux_vf"]*bypass_i[1-direction])
                _add_loss(rows, v, "grid", ref, "零电平由一只开关与另一只反向串联开关的二极管续流。",
                          conduction=conduction_loss(v, bypass_i[direction], bypass_i2[direction],
                                                     bypass_resistance) + diode_power,
                          devices=1)
            _add_frequency(frequencies, "grid", "/".join(switch_names[4:]), None, None if active else 0.,
                           "理想零态按电流方向切换续流路径。旁路实际门极频次取决于固件调制。")
    phase_labels = "A/B/C" if phases == 3 else ""
    copper_r = v["ac_copper_mohm"]*1e-3/2
    _add_loss(rows, v, "grid", "L1"+phase_labels, "热态总 DCR 均分至 L1 和 L2，桥侧计入 PWM 纹波。",
              copper=phases*copper_r*(abs(bridge_i)**2+ripple_i2))
    _add_loss(rows, v, "grid", "L2"+phase_labels, "热态总 DCR 均分至 L1 和 L2，网侧按基波电流。",
              copper=phases*copper_r*abs(grid_i)**2)
    _add_loss(rows, v, "grid", "L1/L2 磁芯"+phase_labels, "LCL 电感组每相总磁芯损耗由输入给定。",
              core=phases*v.get("ac_core_w", 0.) if active else 0.)
    _add_loss(rows, v, "grid", "Rd"+phase_labels, "串联阻尼电阻按滤波电容基波有效值。",
              conduction=damping_loss)


def _allocated_budget(topology, v, metrics, bus):
    budgets = {}
    if topology == "pv":
        current = metrics.get("低压端升压输入电流", 0.)
        budgets["pv"] = current*v["low_v"]-v["power_w"]
    if topology in ("dc_single", "dc_three"):
        budgets["pv"] = metrics["PV Boost 估算损耗"]
    if topology in ("pcs", "battery"):
        stage_output = metrics.get("逆变级要求的母线功率", v["power_w"])
        budgets["battery"] = metrics.get("低压端升压输入电流", 0.)*v["low_v"]-stage_output
    if "电池 Buck/Boost 估算损耗" in metrics:
        budgets["battery"] = metrics["电池 Buck/Boost 估算损耗"]
    if "电池变换级估算损耗" in metrics:
        budgets["battery"] = metrics["电池变换级估算损耗"]
    if "交流支路估算损耗" in metrics:
        budgets["grid"] = metrics["交流支路估算损耗"]
    if "caps" in bus:
        budgets["bus"] = bus.get("allocated_loss_w", 0.)
    if bus.get("balance"):
        budgets["balance"] = bus.get("allocated_balance_loss_w", 0.)
    return budgets


def calculate_losses(topology, values, operating, bus=None):
    """Summarize semiconductor, magnetics and ESR losses using a solved operating point."""
    bus = {} if bus is None else bus
    metrics = {item["label"]: item["value"] for item in operating["metrics"]}
    rows, frequencies = [], []
    if topology in ("pv", "dc_single", "dc_three"):
        _pv_losses(topology, values, metrics, rows, frequencies)
    if topology in ("pcs", "battery", "dc_single", "dc_three", "ac_single", "ac_three"):
        if isolated := operating.get("isolated_battery"):
            _isolated_losses(values, isolated, rows, frequencies)
        else:
            _battery_losses(values, metrics, rows, frequencies)
    if topology not in ("pv", "battery"):
        _grid_losses(topology, values, metrics, rows, frequencies)
    if balance := bus.get("balance"):
        state = balance["state"]
        frequency = state["frequency_hz"] / 1000
        pulsing = 0 < state["duty"] < 1
        for side, ref in (("upper", "QBAL_H"), ("lower", "QBAL_L")):
            _add_loss(rows, values, "balance", ref,
                      f"导通区间 {state[f'{side}_switch_rms_a']:.4g} A RMS，按该管换流边沿计算开关损耗。",
                      conduction=state[f"{side}_conduction_loss_w"],
                      switching=state[f"{side}_switching_loss_w"], devices=1)
            _add_frequency(frequencies, "balance", ref, frequency, frequency if pulsing else 0.,
                           "每周期一次导通脉冲。" if pulsing else "占空比达到边界，器件保持静态。")
        _add_loss(rows, values, "balance", "Lbal", f"{state['inductor_rms_a']:.4g} A RMS，按整周期计算。",
                  copper=state["copper_loss_w"], core=state["core_loss_w"])
    for cap in bus.get("caps", ()):
        _add_loss(rows, values, "bus", cap["ref"],
                  f"合成电流 {cap['rms_a']:.4g} A RMS，等效 ESR {cap['esr_mohm']:.4g} mΩ。",
                  esr=cap["loss_w"])

    allocations = _allocated_budget(topology, values, metrics, bus)
    budgets = []
    for stage, name in STAGE_NAMES.items():
        if stage in allocations:
            allocated = allocations[stage]
            estimated = math.fsum(row["total_w"] for row in rows if row["stage"] == stage)
            budgets.append({
                "stage": stage, "ref": name, "allocated_w": allocated, "estimate_w": estimated,
                "difference_w": allocated-estimated,
                "note": "端口平衡分配减器件估算。负值表示器件估算高于分配。",
            })
    totals = {column: math.fsum(row[column] for row in rows) for column in (*LOSS_COLUMNS, "total_w")}
    totals["allocated_w"] = math.fsum(row["allocated_w"] for row in budgets)
    totals["difference_w"] = totals["allocated_w"]-totals["total_w"]
    notes = [
        "器件估算由各行加总。端口效率和原始功率平衡采用的损耗在预算表列示，各自与器件估算比较。",
        "开关能量按给定 Eon＋Eoff 测试点随阻断电压、电流线性折算。高频门极供电、死区及过零换流按实测工况校核。",
        "单管稳态结温以环境温度和等效热阻估算。板级共享热路径及磁芯损耗随频率的变化由工作点参数表征。",
    ]
    if values.get("switch_device", 0) == 1:
        notes.append("IGBT 与反并联二极管各采用 V0+rI，分别按通流方向积分。换流能量应填所选 IGBT 的实测工况。")
    if topology in ("pcs", "single", "heric", "dc_single", "ac_single"):
        notes.append("单相器件损耗按网侧与滤波电容基波电流的相量和估算。桥臂调制使用 L1/L2 串联合成参考电压。")
    if topology.startswith("ac_"):
        notes.append("外部 PV 从交流出口计入 PCC，因此其内部功率器件位于 PCS 损耗边界之外。")
    return {"rows": rows, "frequency_rows": frequencies, "budget_rows": budgets, "totals": totals, "notes": notes}
