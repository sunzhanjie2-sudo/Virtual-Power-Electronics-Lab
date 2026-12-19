"""Cross-check normal operating signals against the configured measurement circuits."""
from __future__ import annotations

from dataclasses import dataclass, field
import math

from . import adc_scan, mcu
from .model import METHODS, UNITS, calculate, operating_window
from .power_study import calculate_switching_study
from .project import sampling_points


ROUTE = "operating_review"
TITLE = "工况与采样联检"
STATES = {"fail": "超限", "warn": "需复核", "missing": "待补工况", "pass": "满足"}
SPECIAL = {"insulation", "pe"}
MISSING = {
    "eps_voltage": "请补充离网电压的正、负峰值。",
    "eps_current": "请补充 EPS 负载工况下的正、负电流峰值。",
    "relay_diag_1": "请补充指定继电器状态下两触点之间的实际差压范围。",
    "relay_diag_2": "请补充 EPS_N 与 Grid_L 在指定继电器状态下的差压范围。",
}
METHOD = ("量程裕量取工况到输入量程两端的较小距离。模拟裕量取考虑前端容差后的引脚电压"
          "到 ADC 与输出摆幅边界的较小距离。码距为正常最坏码与最近动作码的距离，"
             "零或负值表示静态包络触及门限。滤波与连续确认会影响实际动作时间。"
             "首次满幅跳变单独筛查，超过半码时核对前态。工况结论计入已配置扫描帧的换路和时序。")


@dataclass(frozen=True)
class Span:
    low: float
    high: float
    source: str


@dataclass
class PointReview:
    route: str
    code: str
    name: str
    unit: str
    nodes: str
    binding: dict
    status: str = "pass"
    reasons: list = field(default_factory=list)
    evidence: list = field(default_factory=list)
    limits: tuple | None = None
    trips: tuple | None = None
    budget: dict = field(default_factory=dict)
    syncable: bool = False
    first_lsb: float | None = None
    aperture_us: float | None = None

    @property
    def first_risk(self):
        return self.first_lsb is not None and self.first_lsb > .5 * (1 + 1e-12)

    @property
    def span(self):
        if self.evidence:
            return min(x.low for x in self.evidence), max(x.high for x in self.evidence)
        return None

    def flag(self, state, message):
        if tuple(STATES).index(state) < tuple(STATES).index(self.status):
            self.status = state
        self.reasons.append(message)


def power_spans(topology, values, *, study=None, error=""):
    """Get extrema from the solver grid, or reuse the exact power study in an export."""
    if study is None and not error:
        try:
            study = calculate_switching_study(topology, values)
        except (ValueError, ArithmeticError) as exc:
            error = str(exc) or "当前工况的开关波形无法求解。"
    waves = study["waveforms"] if study is not None else {}
    ext = waves.get("input_extrema", {})
    cautions = []
    if waves.get("modulation_clipped"):
        cautions.append("桥压指令达到调制限幅，请核对当前功率是否可实现。")
    if any(cap["v_min"] <= 0 for cap in waves.get("caps", ())):
        cautions.append("母线电容端电压越过零，工作点超出稳态纹波模型适用域。")
    if not waves.get("loss_iteration_converged", True):
        cautions.append("母线损耗回代未收敛。")
    spans = {}
    wave_issues = {}

    def wave(route, key, source):
        if key in ext:
            spans[route] = Span(*ext[key], source)
            if cautions:
                wave_issues[route] = "".join(cautions)
        else:
            wave_issues[route] = "主功率波形未算出。" + (error or "该工作点没有对应的波形。")

    full_bus = "全母线两端同一时刻的电压差，含电容充放电和 ESR。"
    battery = "RSH_B 电池侧各支路瞬时电流同刻求和，放电为正。模型采用理想电池端口。"
    grid_base = "网侧电流基带模型，功率按 PCS 支路计算。"
    legacy = not topology.startswith(("ac_", "dc_"))
    if legacy:
        if topology == "battery":
            spans["voltage"] = Span(values["low_v"], values["low_v"], "当前电池端口电压设定。")
            wave("current", "battery_terminal_a", battery)
        else:
            wave("voltage", "bus_v", full_bus)
            if topology == "pv":
                wave("current", "pv1_inductor_a", "PV 输入电感全分辨率电流。")
            else:
                wave("current", "grid_a", grid_base)
        return spans, wave_issues

    three = topology.endswith("_three")
    peak = math.sqrt(2) * values["grid_v"]
    reference = "A−B 线电压" if three else "L−N 电压"
    spans["grid_voltage"] = Span(-peak, peak, f"电网 {reference}，峰值取 √2 × {values['grid_v']:g} V RMS。")
    grid_connected = Span(-peak, peak, f"并网触点闭合，滤波器输出侧 {reference} 取理想电网端电压。")
    spans["inverter_voltage"] = grid_connected
    spans["battery_voltage"] = Span(values["low_v"], values["low_v"], "当前工况的电池端口电压设定。")
    wave("bus_voltage", "bus_v", full_bus)
    wave("bdc_current", "battery_terminal_a", battery)
    wave("inverter_dc_current", "bridge_a", "直流提取前的 L1 原波形，包含载波纹波。")
    if three:
        wave("inverter_current", "grid_a", "A 相分流器位于 L2 后。" + grid_base)
        wave("upper_bus_voltage", "upper_bus_v", "DC+ 对 M 的半母线电压，含本电容组 ESR。")
        wave("lower_bus_voltage", "lower_bus_v", "M 对 DC− 的半母线电压，含本电容组 ESR。")
    else:
        wave("inverter_current", "bridge_a", "桥侧 RSH_INV 与 L1 串联，包含载波纹波。")
        spans["inverter_dc_voltage"] = grid_connected
    if topology.startswith("dc_"):
        for i, voltage in enumerate((values["pv_low_v"], values["pv2_low_v"] or values["pv_low_v"]), 1):
            spans[f"pv_voltage_{i}"] = Span(voltage, voltage, f"PV{i} 当前 MPP 电压。开路及冷态边界可在补充工况中录入。")
            wave(f"boost_current_{i}", f"pv{i}_inductor_a", f"LPV{i} 电流，含本路占空比和载波纹波。")
    return spans, wave_issues


def _check_binding(row, config, record):
    binding = row.binding
    if binding["status"] != "ok":
        row.flag("warn", binding["detail"])
        return False
    device = config["devices"][binding["role"]]
    controls = record["values"]
    if (controls["adc_bits"], controls["adc_ref_v"]) == (device["adc_bits"], device["adc_ref_v"]):
        return True
    row.flag("warn", f"通道 ADC 为 {controls['adc_bits']:g} bit / {controls['adc_ref_v']:g} V，"
             f"{mcu.ROLES[binding['role']]} 为 {device['adc_bits']} bit / {device['adc_ref_v']:g} V。")
    return False


def assess(data, evidence, *, solutions=None):
    topology = data["topology"]
    points = sampling_points(topology)
    bindings = mcu.inspect_bindings(data["mcu"], points)
    spans, wave_issues = evidence
    added = data.get("operating_bounds", {}).get(topology, {})
    scans = {}
    if topology in data.get(adc_scan.ROUTE, {}):
        for case in adc_scan.analyze(data, points).values():
            scans.update({r.route: (r, case["margin_us"]) for r in case["rows"]})
    rows = []
    for route, point in points.items():
        binding = bindings[route]
        row = PointReview(route, point.code, point.name, UNITS[point.kind], point.nodes, binding)
        rows.append(row)
        record = data["channels"][route]
        method, values = record["method"], record["values"]
        result = solutions.get(route) if solutions is not None else None
        if result is None:
            result = calculate(point.kind, method, values)
        metrics = {item["label"]: item["value"] for item in result["metrics"]}
        row.first_lsb = metrics.get("SAR 首次采集残差筛查")
        row.aperture_us = metrics.get("SAR 半码所需窗口")
        for check in result["checks"]:
            # A hypothetical first full-scale transition is a distinct test from
            # the configured scan sequence. Never hide a real timing failure.
            if check["label"] == "SAR 采集窗口" and check["state"] == "warn":
                row.reasons.append("首样满幅需复核 · " + check["detail"])
                continue
            if check["state"] in ("warn", "fail"):
                row.flag(check["state"], f"通道校核 · {check['label']}。{check['detail']}")
        adc_matches = _check_binding(row, data["mcu"], record)
        if route in scans:
            sample, margin = scans[route]
            if sample.state in ("fail", "warn"):
                row.flag(sample.state, "ADC 扫描 · " + " ".join(sample.notes))
            elif sample.state == "skip" and method not in SPECIAL:
                row.flag("warn", "本测点在已配置的扫描帧中停用，请确认有独立的采集任务。")
            if sample.rank and margin is not None and margin < 0:
                row.flag("fail", f"ADC 扫描 · 此 MCU 的末路就绪加固件处理超过帧截止 {-margin:.3g} µs。")
            if sample.full_lsb is not None:
                row.reasons.append(f"扫描核 {sample.lane} · 序号 {sample.rank}，实际 {sample.rate_hz:g} Sa/s。"
                                   f"声明量程的换路估算 {sample.adjacent_lsb:.3g} LSB，满阶跃 {sample.full_lsb:.3g} LSB。")
        if not adc_matches and binding["status"] == "ok":
            device = data["mcu"]["devices"][binding["role"]]
            fields = METHODS[point.kind][method]["fields"]
            row.syncable = all(f["min"] <= device[f["key"]] <= f["max"] for f in fields
                               if f["key"] in ("adc_bits", "adc_ref_v"))
            if not row.syncable:
                row.reasons.append("该 MCU 的 ADC 规格超出通道模型支持范围。")
        if method in SPECIAL:
            row.reasons.append("按本通道的注入工况和专项判据计算。详情见采样电路的容差与保护页。")
            continue
        row.limits = values["input_min"], values["input_max"]
        row.trips = values["threshold_low"], values["threshold_high"]
        if route in spans:
            row.evidence.append(spans[route])
        if method == "residual":
            peak = math.sqrt(2) * values["residual_ac_rms_a"]
            dc = values["residual_dc_a"]
            row.evidence.append(Span(dc - peak, dc + peak, "通道设定的剩余电流，取直流分量 ± √2 × 交流 RMS。"))
        if route in added:
            extra = added[route]
            row.evidence.append(Span(extra["low"], extra["high"], "补充工况 · " + extra["source"]))
        if route in wave_issues:
            row.flag("warn", wave_issues[route])
        if row.span is None:
            if route not in wave_issues:
                row.flag("missing", MISSING.get(route, "请补充此测温位置在规定负载及环境下的温度范围。"))
            continue
        row.budget = operating_window(point.kind, method, values, *row.span)
        if row.budget["range_margin"] < 0:
            row.flag("fail", "工况超出采样电路的声明输入量程。")
        if not adc_matches:
            row.budget = {"range_margin": row.budget["range_margin"]}
            continue
        if row.budget.get("analog_margin_mv", 0) < 0:
            row.flag("fail", "前端容差包络越过 ADC 或保证输出摆幅。")
        if issue := row.budget.get("threshold_issue"):
            row.flag("warn", issue)
        if row.budget.get("trip_margin_codes", 1) <= 0:
            row.flag("warn", "正常输入的最坏静态码已触及保护门限，需结合滤波与确认时序复核。")
        if method == "dc_component":
            row.reasons.append("此处校核平均前原波形。直流分量限值与基波泄漏见采样电路。")
        elif method == "residual":
            row.reasons.append("此处比较瞬时输入门限。交流 RMS 及直流告警另见漏电流专项计算。")
    return sorted(rows, key=lambda row: tuple(STATES).index(row.status))


def interval(bounds, unit=""):
    if bounds is None:
        return "—"
    low, high = bounds
    numbers = f"{low:.5g}" if low == high else f"{low:.5g} ～ {high:.5g}"
    return f"{numbers} {unit}".strip()
