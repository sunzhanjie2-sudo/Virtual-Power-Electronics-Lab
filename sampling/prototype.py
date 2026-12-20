"""F5 · deterministic cold-start plant, scripted environment and event replay."""

import math
from pathlib import Path
import subprocess
import tempfile

import numpy as np

from . import adc_scan, dsp, model, native_controller as native, virtual_mcu as vm

ROUTE = "prototype"
TITLE = "PCS 虚拟样机"
STATES = (
    "断电",
    "辅助电源建立",
    "MCU 启动",
    "自检与 BMS",
    "电阻预充",
    "主接触器确认",
    "BDC 升压",
    "锁相与同步",
    "并网触点确认",
    "功率软启动",
    "正常运行",
    "降功率停机",
    "待机",
    "故障锁定",
)
FAULTS = (
    "无",
    "预充超时",
    "电池接触器拒合",
    "BMS 通信中断",
    "电网失压",
    "母线过压",
    "母线欠压",
    "外部 Trip",
    "辅助电源欠压",
    "并网继电器拒合",
    "触点反馈异常",
    "母线建立超时",
    "VBUS 数据超时",
    "同步超时",
    "电池断开",
    "电池电流比较器 Trip",
) + dsp.FAULTS
# Order matches the public control and I/O fields in prototype.c.
ACTIONS = dict(
    on="接入电池",
    off="断开电池",
    start="启动",
    stop="正常停机",
    reset="复位请求",
    bms_loss="BMS 中断",
    bms_back="BMS 恢复",
    grid_loss="电网失压",
    grid_back="电网恢复",
    trip="外部 Trip",
    trip_clear="撤除 Trip",
    pre_open="预充拒合",
    pre_ok="预充恢复",
    bat_open="电池接触器拒合",
    bat_ok="电池触点恢复",
    ac_open="并网拒合",
    ac_ok="并网触点恢复",
    weld="并网触点粘连",
    unweld="解除粘连",
    aux_loss="辅助电源丢失",
    aux_back="恢复辅助电源",
    adc_loss="VBUS 停止更新",
    adc_back="恢复 VBUS 采样",
    derate="电池限流至 25%",
    restore="解除电池限流",
    supply_only="只上电，等待启动",
    **dsp.ACTIONS,
    pv_off="光伏模拟器关闭光照",
    pv_on="光伏模拟器恢复光照",
)
# Scenario, stimulus sequence, expected first fault, required terminal state.
SCENARIOS = {
    "cycle": ("冷启动 → 运行 → 停机", [(20, "on"), (2250, "stop")], 0, 12),
    "run": ("冷启动 → 持续运行", [(20, "on")], 0, 10),
    "recovery": (
        "电网失压 → 复位再启动",
        [(20, "on"), (1800, "grid_loss"), (2000, "grid_back"), (2180, "reset"), (2230, "start")],
        4,
        10,
    ),
    "precharge": ("预充支路拒合", [(0, "pre_open"), (20, "on")], 1, 13),
    "battery": ("电池接触器拒合", [(0, "bat_open"), (20, "on")], 2, 13),
    "grid": ("并网继电器拒合", [(0, "ac_open"), (20, "on")], 9, 13),
    "weld": ("停机时并网触点粘连", [(20, "on"), (1800, "weld"), (2100, "stop")], 10, 13),
    "bms": ("运行时 BMS 中断", [(20, "on"), (1800, "bms_loss")], 3, 13),
    "aux": ("运行时辅助电源跌落", [(20, "on"), (1800, "aux_loss")], 8, 13),
    "trip": ("运行时硬件 Trip", [(20, "on"), (1800.3, "trip")], 7, 13),
    "adc": ("母线采样中断", [(20, "on"), (1800, "adc_loss")], 12, 13),
    "undervoltage": ("电池限流 → 母线欠压", [(20, "on"), (1800, "derate")], 6, 13),
    "standby_power": ("只上电 → 等待启动", [(20, "supply_only")], 0, 3),
    **dsp.SCENARIOS,
    "manual": ("自由编排", [], None, None),
}
FIELDS = {
    "duration": ("仿真时长", "ms", 4000, 100, 12000),
    "initial": ("初始母线", "V", 0, 0, 1200),
    "rpre": ("预充电阻", "Ω", 47, 1, 2000),
    "pre_pct": ("转主接触器", "% Vbat", 97, 80, 99.9),
    "pre_ms": ("预充超时", "ms", 950, 5, 10000),
    "relay_ms": ("触点动作时间", "ms", 12, 1, 200),
    "boost_ms": ("升压斜坡", "ms", 250, 10, 4000),
    "ramp_ms": ("有功斜坡", "ms", 300, 10, 5000),
    "aux_ms": ("3.3 V 时间常数", "ms", 6, 0.5, 200),
    "boot_ms": ("MCU 初始化", "ms", 30, 1, 2000),
    "bms_ms": ("BMS 应答等待", "ms", 40, 0, 2000),
    "recovery_ms": ("复位稳定窗", "ms", 80, 1, 2000),
    "grid_shift": ("电网初相", "°", 30, -180, 180),
    "ac_eff": ("交流级等效效率", "%", 98, 60, 100),
    "bleed": ("母线泄放电阻", "Ω", 2000, 100, 1e6),
}
COLUMNS = (
    "ms",
    "state",
    "reason",
    "rail_v",
    "bus_v",
    "adc_v",
    "code",
    "pre_a",
    "energy_j",
    "bat_a",
    "grid_w",
    "pv_w",
    "command",
    "contacts",
    "io",
    "setpoint_w",
    "phase_deg",
    "bus_ref_v",
    "grid_v",
    "bdc_w",
    "stable_ms",
    "pin_v",
    "sample_age_us",
    "dc_request",
    "ac_request",
    "requests",
    "sampled_contacts",
    "active_cmp",
)
S = {k: i for i, k in enumerate(COLUMNS)}
LIMITS = (
    "直流耦合单相 HERIC ＋ 同步 Buck/Boost。0.1 ms 电气步长，1 ms C99 任务。"
    "电池为恒压源。预充含单向通路与泄放，主回路为受控双向功率端。"
    "PV 按功率指令同比投入，交流级采用平均有功和固定效率。"
    "电网提供理想正交量，PLL 用于并网前同步。未模拟 MPPT、开关纹波、接触电弧、实际故障电流与器件应力。"
    "外部 Trip 直接撤销使能。BMS 和电网有效为外部输入，模拟复位及锁定由虚拟监控器保留。"
    "这是设计验证算例，不能代替实机保护验证。"
)


def normalize(raw=None):
    raw = {} if raw is None else raw
    if not isinstance(raw, dict) or set(raw) - set(FIELDS) - {
        "scenario",
        "events",
        "mcu",
        "dsp",
        "firmware_sha256",
    }:
        raise ValueError("虚拟样机配置字段无效。")
    key = raw.get("scenario", "cycle")
    if not isinstance(key, str) or key not in SCENARIOS:
        raise ValueError("请选择样机试验。")
    cfg = {"scenario": key}
    if "dsp" in raw or key in dsp.SCENARIOS:
        cfg["dsp"] = dsp.normalize(raw.get("dsp", {}))
        cfg["mcu"] = vm.normalize({})
    if "mcu" in raw:
        cfg["mcu"] = vm.normalize(raw["mcu"])
    if "firmware_sha256" in raw:
        code = raw["firmware_sha256"]
        if (
            "mcu" not in cfg
            or "mcu" not in raw
            or not isinstance(code, str)
            or len(code) != 64
            or any(c not in "0123456789abcdef" for c in code)
        ):
            raise ValueError("固件指纹无效。")
        cfg["firmware_sha256"] = code
    for k, (label, unit, default, lo, hi) in FIELDS.items():
        x = raw.get(k, default)
        if type(x) not in (float, int) or not lo <= x <= hi or not math.isfinite(x):
            raise ValueError(f"{label} 请输入 {lo:g} 到 {hi:g} {unit}。")
        cfg[k] = float(x)
    for key_ms in ("boot_ms", "bms_ms", "recovery_ms", "pre_ms", "relay_ms", "boost_ms", "ramp_ms"):
        if not cfg[key_ms].is_integer():
            raise ValueError(f"{FIELDS[key_ms][0]} 需按 1 ms 整机任务周期设置。")
    extra = raw.get("events", [])
    if not isinstance(extra, list) or len(extra) > 80:
        raise ValueError("附加事件最多 80 条。")
    cfg["events"] = []
    for e in extra:
        if (
            not isinstance(e, dict)
            or set(e) != {"ms", "action"}
            or not isinstance(e["action"], str)
            or e["action"] not in ACTIONS
        ):
            raise ValueError("只接受已知的样机动作。")
        if e["action"] in dsp.ACTIONS and "dsp" not in cfg:
            raise ValueError("此操作依赖双 DSP。请先在仿真台启用双 DSP。")
        ms = e["ms"]
        if (
            type(ms) not in (int, float)
            or not 0 <= ms <= cfg["duration"]
            or abs(ms * 10 - round(ms * 10)) > 1e-7
        ):
            raise ValueError("事件须位于仿真窗口内且对齐 0.1 ms。")
        cfg["events"].append(dict(ms=float(ms), action=e["action"]))
    if abs(cfg["duration"] * 10 - round(cfg["duration"] * 10)) > 1e-7:
        raise ValueError("时长请对齐 0.1 ms。")
    return cfg


def timeline(config):
    stream = list(SCENARIOS[config["scenario"]][1]) + [(e["ms"], e["action"]) for e in config["events"]]
    return sorted([(round(t * 10), a) for t, a in stream if t <= config["duration"]], key=lambda x: x[0])


def prepare(data, cfg, *, pins=None, network=None):
    from .circuit import from_project
    from .project import sampling_points

    if data["topology"] != "dc_single" or data["power"]["dc_single"]["battery_topology"] != 0:
        raise ValueError(
            "F5 当前支持直流耦合、单相 HERIC、同步 Buck/Boost。请在主功率计算中选择，或打开额定单相副本。"
        )
    if network is None:
        network = from_project(data)
    elif network.topology != data["topology"] or network.values != data["power"][network.topology]:
        raise ValueError("电路模型与当前工程参数不一致，请重新生成模型。")
    plant = network.plant()
    p = network.values
    if not 0 < p["low_v"] < p["bus_v"] or cfg["initial"] > 1.3 * p["bus_v"]:
        raise ValueError("电池电压应低于目标母线，初始电压不得高于目标的 130%。")
    v = data["channels"]["bus_voltage"]
    vals = v["values"]
    scans = adc_scan.analyze(data, sampling_points("dc_single"))
    case = scans["main"]
    row = next((r for r in case["rows"] if r.code == "VBUS"), None)
    if (
        row is None
        or not row.rank
        or not row.rate_hz
        or not row.ready_us
        or case["margin_us"] is None
        or (case["margin_us"] < 0 and "dsp" not in cfg)
    ):
        raise ValueError("请在 F7 将 VBUS 安排到主 MCU 的有效 ADC 扫描帧并检查帧余量。")
    net = model._make_network("voltage", v["method"], vals)
    offset = net.nominal(0.0)
    gain = (net.nominal(100.0) - offset) / 100
    metrics = model.calculate("voltage", v["method"], vals)["metrics"]
    cutoff = next((m["value"] for m in metrics if m["label"] == "采样链 -3 dB 截止频率"), None)
    ref = case["device"]["adc_ref_v"]
    top = 2 ** case["device"]["adc_bits"]
    ov = vals["threshold_high"]
    if not (gain > 0 and 0 <= offset < ref and 0 < ov <= vals["input_max"] and net.nominal(ov) < ref):
        raise ValueError("请核对 VBUS 的传递方向、ADC 参考和上限动作值。")
    spec = dict(
        battery=plant["battery"],
        target=p["bus_v"],
        power=p["power_w"],
        capacitance=plant["capacitance"],
        rpre=cfg["rpre"],
        pre_pct=cfg["pre_pct"],
        pre_ms=cfg["pre_ms"],
        relay_ms=cfg["relay_ms"],
        ramp_ms=cfg["ramp_ms"],
        boost_ms=cfg["boost_ms"],
        aux_ms=cfg["aux_ms"],
        bms_ms=cfg["bms_ms"],
        boot_ms=cfg["boot_ms"],
        bleed=cfg["bleed"],
        pv=p["pv_power_w"],
        eta_pv=p["pv_eta"] * 0.01,
        eta_dc=p["dc_eta"] * 0.01,
        eta_chg=p["dc_charge_eta"] * 0.01,
        current_limit=p["dc_i_limit"],
        grid_rms=plant["grid_rms"],
        grid_hz=p["grid_hz"],
        gain=gain,
        offset=offset,
        lsb=ref / top,
        maxcode=top - 1,
        overvolt=ov,
        sample_us=1e6 / row.rate_hz,
        capture_us=row.capture_us,
        ready_us=row.ready_us,
        initial=cfg["initial"],
        grid_shift=cfg["grid_shift"],
        ac_eff=cfg["ac_eff"] * 0.01,
        recovery_ms=cfg["recovery_ms"],
        duration=cfg["duration"],
        cutoff=cutoff or 1e9,
        mcu=int("mcu" in cfg),
    )
    if "mcu" in cfg:
        slots = vm.prepare(data, case, cfg, spec, plant)
        if pins is not None:
            pins.update(slots)
        if "dsp" in cfg:
            dsp.prepare(data, cfg, scans, spec, pins, plant)
            if cfg["dsp"]["network_ns"]:
                from .network_bridge import document
                spec["closed_graph"] = document(network, spec, cfg["dsp"]["network_ns"])
                spec["ron_comp"] = cfg["dsp"]["ron_comp"]
    if min(spec[k] for k in ("eta_dc", "eta_chg", "capacitance", "current_limit", "lsb", "grid_rms")) <= 0:
        raise ValueError("请核对主功率的电容、效率、限流和电网电压。")
    return spec


CACHE_STRIDE = 500  # one built-in firmware restart point every 50 ms


def _host(spec, actions, source=None, compiler=None, trace=None, *, window=None, restart=None):
    frames = stats = None
    closed = spec.get("closed_graph")
    payload = " ".join(str(v) for k,v in spec.items() if k not in ("closed_graph","ron_comp")) + "\n" + str(len(actions)) + "\n"
    payload += "".join(f"{tick} {list(ACTIONS).index(name)}\n" for tick, name in actions)
    if closed:
        from . import network_bridge
        payload += f"1 {spec['ron_comp']}\n" + network_bridge.protocol(closed).payload.decode("ascii")
    try:
        with tempfile.TemporaryDirectory(prefix="pcs-vp-") as tmp:
            exe = native.plant_host() if source is None else None
            if exe is None:
                exe = Path(tmp) / native.PLANT_HOST
                native.build_plant(exe, source, compiler)
            first = 0
            args = [str(exe)]
            if window is not None:
                args.extend(map(str, window))
                if restart is not None and source is None:
                    first, block = restart
                    (Path(tmp)/"resume.bin").write_bytes(block)
                    args.append(str(first))
            elif trace is not None and spec["mcu"] == 2 and source is None:
                args.append(str(CACHE_STRIDE))
            proc = subprocess.run(
                args,
                input=payload.encode("ascii"),
                capture_output=True,
                timeout=240 if closed else 20,
                cwd=tmp,
                creationflags=native.HIDDEN,
            )
            if not proc.returncode and window is not None:
                trace["raw"] = np.fromfile(Path(tmp) / "switch.bin", dtype=np.float64)
            elif not proc.returncode and spec["mcu"]:
                frames, stats = vm.read(Path(tmp) / "mcu.bin", spec)
                if spec["mcu"] == 2:
                    raw = np.fromfile(Path(tmp) / "aux.bin", dtype=np.float64)
                    if len(raw) % len(dsp.AUX_FRAME) or not np.isfinite(raw).all():
                        raise ValueError("辅核逐帧记录不完整。")
                    aux = raw.reshape(-1, len(dsp.AUX_FRAME))
                    stats["aux_count"] = len(aux)
                    from .switch_record import PEAKS, read_peaks

                    peaks = read_peaks(Path(tmp) / "peaks.bin", round(spec["duration"] * 10))
                    stats["peak_bus_v"] = float(peaks[:, 1, PEAKS.index("bus_v")].max())
                    if trace is not None:
                        trace["aux"] = aux
                        trace["peaks"] = peaks
                        if source is None:
                            cache = (Path(tmp)/"cache.bin").read_bytes()
                            count = len(peaks)//CACHE_STRIDE + 1
                            if not cache or len(cache) % count:
                                raise ValueError("仿真状态记录不完整。")
                            trace["checkpoints"] = (len(cache)//count, cache)
            if closed and not proc.returncode:
                network_bridge.read(tmp,trace,stats,window)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("虚拟样机运行超时。") from exc
    n = (window[1] if window is not None else round(spec["duration"] * 10)) + 1 - first
    width = len(S) + (len(dsp.CHANNELS) if spec["mcu"] == 2 else 0)
    if proc.returncode in (15,16):
        raise ValueError("网络闭环未完成，请检查初值和功率节点。"+proc.stderr.decode(errors="replace")[-160:])
    if proc.returncode == 13:
        raise ValueError("旧固件没有双 DSP 回调，请在新版模板中移植修改。")
    if proc.returncode == 11:
        raise ValueError("DSP 寄存器写入或积分异常，请检查 C 输出是否有限、PWM 周期及功率参数。")
    if proc.returncode or len(proc.stdout) != n * width * 8:
        raise ValueError(f"虚拟样机运行失败，返回值 {proc.returncode}。")
    a = np.frombuffer(proc.stdout, dtype=np.float64).reshape((n, width))
    if not np.isfinite(a).all():
        raise ValueError("出现非有限状态，请检查电气输入。")
    return a, frames, stats


def _events(a, actions):
    log = []

    def put(idx, kind, text):
        log.append(dict(ms=round(int(idx) / 10, 1), kind=kind, text=text, tick=int(idx)))

    put(0, "状态", STATES[0])
    for k, action in actions:
        put(k, "操作", ACTIONS[action])
        if action == "reset":
            at = ((k + 9) // 10) * 10
            if at < len(a) and at and a[at - 1, 1] == 13 and a[at, 1] == 13:
                put(at, "联锁", "复位被拒，检查故障源、反馈与稳定窗")
    for col, labels, group in [
        (12, ("Kpre", "Kbat", "Kgrid"), "命令"),
        (13, ("Kpre", "Kbat", "Kgrid"), "触点"),
        (
            14,
            ("电池", "复位释放", "BMS", "电网", "Trip", "VBUS 数据", "BDC 使能", "并网使能", "电池限流"),
            "信号",
        ),
    ]:
        v = a[:, col].astype(int)
        for k in np.flatnonzero(np.diff(v)) + 1:
            for bit, label in enumerate(labels):
                if (v[k] ^ v[k - 1]) & (1 << bit):
                    val = (
                        ("合" if v[k] & (1 << bit) else "分")
                        if col != 14
                        else ("有效" if v[k] & (1 << bit) else "无效")
                    )
                    put(k, group, label + " · " + val)
    for k in np.flatnonzero(np.diff(a[:, 1])) + 1:
        reason = int(a[k, 2])
        put(
            k, "故障" if reason else "状态", STATES[int(a[k, 1])] + (" · " + FAULTS[reason] if reason else "")
        )
    return sorted(log, key=lambda e: e["tick"])


def simulate(data, settings=None, *, trace=None, source=None, compiler=None):
    saved = data.get(ROUTE, {})
    if settings is not None and not isinstance(settings, dict):
        raise ValueError("样机试验设置须为对象。")
    cfg = normalize(saved if settings is None else settings)
    vm.verify_source(cfg, source)
    if source is not None:
        if "mcu" not in cfg:
            raise ValueError("自编固件需要开启虚拟 MCU。")
        cfg["firmware_sha256"] = native.plant_digest(source)
    pins = {}
    from .circuit import from_project
    network = from_project(data)
    spec = prepare(data, cfg, pins=pins, network=network)
    actions = timeline(cfg)
    a, frames, stats = _host(spec, actions, source, compiler, trace)
    log = _events(a, actions)
    if stats is not None and stats["comparator_us"] is not None:
        ms = stats["comparator_us"] / 1000
        log.append(dict(ms=ms, kind="故障", text=f"IBAT 比较器 · {ms:.6f} ms", tick=round(ms * 10)))
        log.sort(key=lambda e: e["ms"])
    state = a[:, 1].astype(int)
    contact = a[:, 13].astype(int)
    io_bits = a[:, 14].astype(int)
    reached = np.flatnonzero(state == 10)
    failures = np.flatnonzero((state == 13) & (np.r_[0, state[:-1]] != 13))
    observed = [int(a[k, 2]) for k in failures]
    fault = observed[0] if observed else 0
    final = int(state[-1])
    goal = SCENARIOS[cfg["scenario"]]
    run_required = cfg["scenario"] in {
        "cycle",
        "run",
        "recovery",
        "bms",
        "aux",
        "weld",
        "adc",
        "trip",
        "undervoltage",
    }
    checks = {
        "使能时两接触器均已闭合": not bool(np.any(((io_bits & 128) != 0) & ((contact & 6) != 6))),
        "故障锁定时两级均已封锁": not bool(np.any((state == 13) & ((io_bits & 192) != 0))),
        "Trip 时无并网使能": not bool(np.any(((io_bits & 16) != 0) & ((io_bits & 128) != 0))),
    }
    if goal[2] is not None:
        checks["故障顺序与预期一致"] = observed == ([goal[2]] if goal[2] else [])
        checks["终态符合试验"] = final == goal[3]
    if run_required or cfg["scenario"] in dsp.SCENARIOS:
        checks["到达运行"] = bool(len(reached))
    # Hardware gate inhibition can precede the next supervisory task. Keep the
    # transition in the log but evaluate tracking only while actually enabled.
    active = (state == 10) & ((io_bits & 128) != 0)
    if len(reached):
        steady = active.copy()
        for start in np.flatnonzero(np.diff(np.r_[False, active].astype(int)) > 0):
            steady[start : start + 200] = False
        checks["运行稳定 20 ms 后功率偏差 ≤ 3%（最小容差 50 W）"] = bool(
            np.any(steady)
            and np.max(abs(a[steady, 10] - spec["power"])) <= max(50.0, 0.03 * abs(spec["power"]))
        )
    if cfg["scenario"] == "cycle":
        checks["停机后触点全开"] = bool(contact[-1] == 0)
    if cfg["scenario"] == "standby_power":
        checks["自检与采样就绪"] = (int(io_bits[-1]) & 39) == 39
        checks["未启动时触点全开且两桥封锁"] = not bool(np.any(contact) or np.any(io_bits & 192))
    if cfg["scenario"] == "recovery":
        checks["故障前后均有运行段"] = bool(
            len(failures) and len(reached) and reached[0] < failures[0] < reached[-1]
        )
    # A custom script is observational unless explicit assertions are provided by a batch case.
    metrics = dict(
        run_ms=round(float(a[reached[0], 0]), 1) if len(reached) else None,
        first_fault_ms=round(float(a[failures[0], 0]), 1) if len(failures) else None,
        reason=FAULTS[fault],
        terminal=STATES[final],
        peak_bus_v=float(a[:, 4].max()),
        peak_pre_a=float(a[:, 7].max()),
        energy_j=float(a[-1, 8]),
        end_v=float(a[-1, 4]),
        end_w=float(a[-1, 10]),
        peak_bat_a=float(np.abs(a[:, 9]).max()),
        peak_grid_w=float(np.abs(a[:, 10]).max()),
    )
    if stats is not None:
        metrics["peak_bus_v"] = max(metrics["peak_bus_v"], stats.get("peak_bus_v", 0.))
        metrics["peak_bat_a"] = max(metrics["peak_bat_a"], stats["peak_current_a"])
    for label, col, bit in (("gate_off_ms", io_bits, 128), ("relay_open_ms", contact, 4)):
        falls = np.flatnonzero(np.diff(((col & bit) != 0).astype(int)) < 0) + 1
        metrics[label] = float(falls[0]) / 10 if len(falls) else None
    dual = dsp.results(a, spec, frames, checks, log) if "dsp" in cfg else None
    summary = dict(
        format="pcs-virtual-v1",
        settings=cfg,
        power_network_sha256=network.net_id,
        inputs=spec,
        firmware=native.plant_digest(source),
        events=log,
        metrics=metrics,
        checks=checks,
        accepted=all(checks.values()) if goal[2] is not None else None,
    )
    if dual is not None:
        dual["aux_frames"] = stats["aux_count"]
        summary["dsp"] = dual
    if stats is not None:
        if "network" in stats:
            from .network_bridge import protocol
            summary["network"] = stats.pop("network")
            summary["network"]["id"] = protocol(spec["closed_graph"]).digest
        stats["pins"] = pins
        summary["mcu"] = stats
        if trace is not None:
            trace["frames"] = frames
    return a, summary
