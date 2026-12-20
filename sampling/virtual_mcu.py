"""Bridge between the F7 scan frame, the F5 C host and the timing inspector."""

import math
import numpy as np
from . import model, native_controller as native

FIELDS = {
    "timer_mhz": ("PWM 计数时钟", "MHz", 120.0, 1.0, 1000.0),
    "irq_delay": ("中断响应延迟", "µs", 0.0, 0.0, 10000.0),
    "tau_i": ("电流调节时间常数", "µs", 450.0, 10.0, 10000.0),
}
COLUMNS = (
    "trigger_us",
    "i_true_a",
    "i_filtered_a",
    "i_code",
    "v_true_v",
    "v_filtered_v",
    "v_code",
    "bus_reference_v",
    "current_reference_a",
    "shadow_cmp",
    "target_us",
    "previous_cmp",
    "status",
    "applied_us",
    "write_us",
)
STATUS = ("封锁", "已装载", "VBUS 停更", "装载前封锁", "窗口结束", "主核 ISR 停顿")


def columns(spec):
    from .dsp import FRAME

    return COLUMNS + (FRAME if spec["mcu"] == 2 else ())


def normalize(raw):
    if not isinstance(raw, dict) or set(raw) - set(FIELDS):
        raise ValueError("虚拟 MCU 参数无效。")
    cfg = {}
    for key, (label, unit, default, lo, hi) in FIELDS.items():
        val = raw.get(key, default)
        if type(val) not in (int, float) or not lo <= val <= hi:
            raise ValueError(f"{label}应在 {lo:g} 到 {hi:g} {unit} 之间。")
        cfg[key] = float(val)
    return cfg


def prepare(data, case, cfg, spec, plant):
    t = cfg["mcu"]
    power = data["power"]["dc_single"]
    ib = next((r for r in case["rows"] if r.code == "IBAT"), None)
    if ib is None or not ib.rank:
        raise ValueError("虚拟 MCU 需要 F7 将 IBAT 编入主 MCU 的扫描帧。")
    if case["groups"]["B"] and case["config"]["b_divider"] != 1:
        raise ValueError("虚拟 MCU 按整帧中断执行，请在 F7 将 ADC B 分频设为 1 或只用 ADC A。")
    period = spec["sample_us"]
    if period < 5 or spec["duration"] * 1000 / period > 500000:
        raise ValueError("虚拟 MCU 支持最高 200 kHz，每次最多 50 万帧。请调整 F7 或缩短时长。")
    budget = cfg["dsp"]["cycles"] / cfg["dsp"]["cpu_mhz"] if "dsp" in cfg else case["config"]["firmware_us"]
    write = case["last_us"] + budget + t["irq_delay"]
    if write >= period - 1e-7:
        raise ValueError(f"中断写回需 {write:g} µs，必须早于下帧 {period:g} µs。请缩短延迟或调整 F7。")
    top = math.floor(t["timer_mhz"] * 1000 / power["dc_fs_khz"] + 0.5)
    if not 2 <= top <= 65535 or top / t["timer_mhz"] > period + 1e-7:
        raise ValueError("PWM 周期计数应为 2 到 65535，且每个采样帧至少有一次电池 PWM 装载。")
    channel = data["channels"][ib.route]
    method, vals = channel["method"], channel["values"]
    net = model._make_network("current", method, vals)
    zero = net.nominal(0.0)
    gain = net.nominal(1.0) - zero
    cutoff = next(
        (
            m["value"]
            for m in model.calculate("current", method, vals)["metrics"]
            if m["label"] == "采样链 -3 dB 截止频率"
        ),
        None,
    )
    hi, lo = vals["threshold_high"], vals["threshold_low"]
    if not (
        gain > 0
        and lo < 0 < hi
        and 0 <= net.nominal(lo) < zero < net.nominal(hi) < case["device"]["adc_ref_v"]
    ):
        raise ValueError("请检查 IBAT 正负门限、采样方向、偏置和 ADC 量程。")
    spec.update(
        i_gain=gain,
        i_zero=zero,
        i_cutoff=cutoff or 1e9,
        i_capture=ib.capture_us,
        i_ready=ib.ready_us,
        end_scan=case["last_us"],
        irq_delay=t["irq_delay"],
        isr_us=budget,
        timer_mhz=t["timer_mhz"],
        top=top,
        tau_i=t["tau_i"],
        inductance=plant["inductance"],
        resistance=plant["resistance"],
        trip_hi=hi,
        trip_lo=lo,
    )
    from .power_options import phase_angles
    # Each phase has its own switching pole and current state. The C control
    # application continues to use the matched total-current L and R.
    legs = int(power["phases"])
    phase = phase_angles(power, legs)
    spec["bdc_legs"] = legs
    for i in range(4):
        spec[f"bdc_phase{i+1}_deg"] = phase[i] if i < legs else 0.
    if spec["inductance"] <= 0 or spec["resistance"] < 0:
        raise ValueError("请核对电池电感和 DCR。")
    return {
        r.code: dict(
            pin=r.pin,
            lane=r.lane,
            rank=r.rank,
            start_us=r.capture_us - r.cycles / case["config"]["clock_mhz"],
        )
        for r in case["rows"]
        if r.code in ("IBAT", "VBUS")
    }


def read(path, spec):
    raw = np.fromfile(path, dtype=np.float64)
    count = len(columns(spec))
    if len(raw) < 2 or (len(raw) - 2) % count or not np.isfinite(raw).all():
        raise ValueError("MCU 逐帧数据不完整。")
    frames = raw[:-2].reshape((-1, count))
    loaded = frames[frames[:, 12] == 1]
    times = loaded[:, 13] - loaded[:, 0]
    t = spec["top"] / spec["timer_mhz"]
    at = spec["end_scan"] + spec["irq_delay"] + spec["isr_us"]
    stats = dict(
        frame_count=len(frames),
        loads=len(loaded),
        period_us=t,
        write_us=at,
        first_edge_us=(math.floor((at + 1e-7) / t) + 1) * t,
        peak_current_a=float(raw[-2]),
        comparator_us=float(raw[-1]) if raw[-1] >= 0 else None,
        missing_frames=int(np.sum(frames[:, 12] == 2)),
        min_apply_us=float(times.min()) if len(times) else None,
        max_apply_us=float(times.max()) if len(times) else None,
    )
    return frames, stats


def notes(r):
    if "mcu" not in r:
        return []
    p, s = r["inputs"], r["mcu"]
    return [
        "五　虚拟 MCU 与电池桥",
        f"F7 每帧 {p['sample_us']:.3f} µs。IBAT 在 {p['i_capture']:.3f} µs 锁存，{p['i_ready']:.3f} µs 完成。VBUS 在 {p['capture_us']:.3f} µs 锁存，{p['ready_us']:.3f} µs 完成。两路均经等效一阶调理、采样和量化。",
        f"末通道就绪 {p['end_scan']:.3f} µs，响应延迟 {p['irq_delay']:g} µs，固件预算 {p['isr_us']:g} µs，写回 {s['write_us']:.3f} µs。ADC 和 PWM 从 MCU 初始化结束共同起算。只在写回之后的第一个计数归零点装载，恰好同刻则推迟一个周期。",
        f"共 {s['frame_count']} 帧，实际装载 {s['loads']} 次。PWM 周期 {s['period_us']:.4f} µs，上管占空比为比较值除以 {p['top']:.0f}。时间常数 {p['tau_i']:g} µs。电流正方向为电池放电。",
        f"电池支路共 {p['bdc_legs']} 相。同步开关和电感绕组按工程元件参数求解，各相电流相加进入 IBAT。给定限幅，实际电流可过冲。"
        if "network" in r else
        f"电池支路共 {p['bdc_legs']} 相。每相 L = {p['inductance'] * p['bdc_legs'] * 1e6:g} µH，R = {p['resistance'] * p['bdc_legs'] * 1e3:g} mΩ。每相按 L·di/dt = Vbat − s·Vbus − R·i 积分，接上轨时 s = 1，接下轨时 s = 0。各相电流相加后进入 IBAT。给定限幅，实际电流可过冲。按上轨通路电流与母线电压结算能量，效率不含电感铜耗。",
        f"IBAT 理想比较器直接检查总电感电流，门限 {p['trip_lo']:g} / {p['trip_hi']:g} A。首次越限立即阻断电池桥，整机信号以 0.1 ms 记录，1 ms 任务锁定。关断后保留二极管续流，Kbat 断开按理想隔离处理。未模拟比较器传播与中断抢占。",
        "VBUS 缺样时暂停新占空比并封锁电池桥。电池限流改变电流指令上限。双 DSP 配置还逐开关求解逆变与光伏支路。固件为本机编译的 C99，时长按工程输入，未测目标板执行时间。",
    ]


def verify_source(cfg, source):
    key = cfg.get("firmware_sha256")
    if source is not None and (not isinstance(source, bytes) or not 0 < len(source) <= 512000):
        raise ValueError("请提供不超过 500 KiB 的 C99 固件头文件。")
    if key is not None and (source is None or key != native.plant_digest(source)):
        raise ValueError("本试验使用自编固件。请在「虚拟 MCU」中手动载入同版可信源码，或切回内置固件。")
