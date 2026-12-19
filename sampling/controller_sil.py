"""Software-in-the-loop experiments with a live compiled ISR and a simulated HERIC power stage."""

from pathlib import Path
from threading import Event
import hashlib
import json
import math
import random

from . import digital_control as dc
from .native_controller import NativeController

ROUTE = "controller_sil"
TITLE = "C 代码闭环仿真"
MODELS = {"switching": "开关桥 · 动态母线", "average": "平均桥 · 恒压母线"}
PRECISIONS = {32: "单精度 float", 64: "双精度 double"}
FIELDS = (
    ("source_mohm", "直流源等效内阻", "mΩ", 250.0, 0.0, 2000.0),
    ("path_mohm", "桥导通路径电阻", "mΩ", 30.0, 0.0, 1000.0),
    ("dead_ns", "每周期等效死区误差", "ns", 250.0, 0.0, 10000.0),
    ("grid_r_mohm", "外部电网电阻", "mΩ", 80.0, 0.0, 5000.0),
    ("grid_l_uh", "外部电网电感", "µH", 100.0, 0.0, 10000.0),
    ("gain_pct", "采样链增益偏差", "%", 0.0, -20.0, 20.0),
    ("offset_lsb", "ADC 码偏置", "LSB", 0.0, -500.0, 500.0),
    ("noise_lsb", "ADC 随机噪声 RMS", "LSB", 0.25, 0.0, 100.0),
    ("jitter_us", "ISR 额外耗时上限", "µs", 0.5, 0.0, 1000.0),
    ("seed", "随机种子", "", 42, 0, 2147483647),
)
METHOD = (
    "每次 IINV 转换就绪时，把本次功率级算出的 ADC 码交给独立 C 进程。C 返回有符号比较计数。"
    "F7 的中断执行预算、过载丢样、寄存器覆盖和 F9 的 ZERO / PERIOD 共同决定该次写入能否及何时影响功率桥。",
    "开关模型按中心对齐载波在 +Vdc、续流和 −Vdc 间切换。有效导通宽度按每周期电流极性修正。"
    "死区输入表示差模伏秒折算的每周期总脉宽误差。每条导通路径使用等效电阻，开关沿瞬时变化。",
    "平均桥用于对照 F9 的离散控制结果。每次装载后按比较值施加一个载波周期的平均桥电压，母线保持标称电压，电网直接接在 LCL 的网侧。",
    "母线电容 C、ESR 和 LCL 取自主功率工程。上游合并为可双向吸收功率的戴维南源。桥从母线吸取 s·iL1，"
    "s 为 +1、0 或 −1。电容与源共同响应开关电流和单相二倍工频功率脉动。源内阻填 0 时端口为理想稳压。",
    "电网基波和可选五次电压经外部 Rg、Lg 接到 PCC。在 PCC 计算有功和第 2 至 25 次电流 THD。"
    "连续 LCL、采样前端和母线在每个开关区间采用线性状态转移。局部开关图保留跳变时刻。",
    "采样动态、增益、模拟摆幅与 ADC 位数来自工程。附加增益偏差作用于电流通道，码偏置和独立高斯噪声"
    "作用于量化前。ISR 另加 0 至所填上限的均匀耗时。两个随机序列独立，固定种子可复现。",
    "现阶段覆盖单相并网 HERIC 逆变和整流。电流给定与基波前馈使用理想同步，内置控制器按标称直流电压换算占空比。起始电感电流与交流滤波电容电压为零，"
    "母线初始为额定值。上游 PV/BDC 调节器、PLL、器件寄生尖峰、共模回路和板级硬件关断需单独建模或实测。"
    "目标 MCU 的中断执行耗时由 F7 预算和附加耗时给定，可回填板上的周期计数或 GPIO 测量值。",
)


def normalize(raw=None):
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise ValueError("C 闭环环境应为参数对象。")
    unknown = raw.keys() - {"model", "precision", *(field[0] for field in FIELDS)}
    if unknown:
        raise ValueError("未识别的 C 闭环环境参数：" + "、".join(map(str, unknown)))
    cfg = {"model": raw.get("model", "switching"), "precision": raw.get("precision", 32)}
    if cfg["model"] not in tuple(MODELS) or cfg["precision"] not in tuple(PRECISIONS):
        raise ValueError("请选择有效的功率级模型和 C 运算精度。")
    cfg["precision"] = int(cfg["precision"])
    for key, label, unit, default, lo, hi in FIELDS:
        value = raw.get(key, default)
        try:
            if isinstance(value, bool):
                raise ValueError
            n = float(value)
            if not math.isfinite(n) or not lo <= n <= hi or key == "seed" and not n.is_integer():
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise ValueError(
                f"{label}须在 {lo:g}–{hi:g} {unit} 范围内。" + ("种子须为整数。" if key == "seed" else "")
            ) from None
        cfg[key] = int(n) if key == "seed" else n
    return cfg


class Bench:
    def __init__(self, env, source, compiler, cancel):
        self.env = env
        self.switching = env["model"] == "switching"
        self.controller = NativeController(env["precision"], source, compiler, cancel)
        self.timing_rng = random.Random(env["seed"])
        self.adc_rng = random.Random(env["seed"] ^ 0x55A1)
        self.gain_factor = 1 + env["gain_pct"] * 0.01
        self.bus_wave = []

    def isr_jitter(self):
        return self.env["jitter_us"] * self.timing_rng.random()

    def adc_error_lsb(self):
        return self.env["offset_lsb"] + self.env["noise_lsb"] * self.adc_rng.gauss(0.0, 1.0)

    def outcome(self, plant, density):
        out = dict(
            environment=self.env,
            controller=self.controller.identity,
            isr_calls=self.controller.calls,
            samples_per_final_cycle=density,
            method=METHOD,
            bus_wave_v=self.bus_wave,
        )
        if self.switching:
            out.update(
                switch_wave=plant.local,
                switch_start_ms=plant.trace_start / 1e9,
                bus_min_v=plant.bus_min,
                bus_max_v=plant.bus_max,
                bus_pp_v=plant.bus_max - plant.bus_min,
                peak_l1_a=plant.peak_a,
            )
        return out


def run(data, environment=None, *, source=None, compiler=None, cancel=None, probe=None):
    top = data["topology"]
    env = normalize(data.get(ROUTE, {}).get(top) if environment is None else environment)
    if (
        env["model"] == "switching"
        and top in dc.SUPPORTED
        and env["dead_ns"] * 1e-9 >= 0.5 / (data["power"][top]["ac_fs_khz"] * 1000)
    ):
        raise ValueError("有效死区已达到半个载波周期，超出脉宽误差模型的适用范围。")
    bench = Bench(env, None if source is None else Path(source), compiler, cancel or Event())
    bench.probe = probe
    try:
        result = dc.simulate(data, bench=bench)
    finally:
        bench.controller.close()
    stored = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    native = result["native"]
    native["project_sha256"] = hashlib.sha256(stored.encode("utf8")).hexdigest()
    if bench.switching:
        native["dc_link"] = {
            key: data["power"][top][key] for key in ("bus_v", "bus_cap_uf", "bus_esr_mohm")
        }
        if probe and "bus_v" in probe.hardware:
            native["dc_link"]["bus_v"] = probe.hardware["bus_v"]
    elapsed = [(e.finish - e.ready) / dc.PS_PER_US for e in result["events"] if e.finish is not None]
    native["isr_elapsed_us"] = [min(elapsed), max(elapsed)] if elapsed else None
    return result


def payload(result):
    return {
        "format": "pcs-c-controller-sil",
        "version": 1,
        "status": "ok",
        **result,
        "event_columns": dc.EVENT_COLUMNS,
        "events": [dc.event_row(e) for e in result["events"]],
    }
