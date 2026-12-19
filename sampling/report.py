"""Export the exact solved project state using the desktop tool's Office formats."""
from __future__ import annotations

import math
import os
from collections import Counter
from io import BytesIO
from pathlib import Path
import tempfile

from . import __version__, adc_scan, digital_control, frequency_response as fra, magnetic_fit, mcu
from .current_chain import METHOD_NOTES, NUMERIC_FIELDS, PATHS, PICKOFFS, ROUTE as CHAIN_ROUTE, SUPPORTED, TITLE as CHAIN_TITLE
from .devices import OP_AMPS
from .model import METHODS, calculate
from .operating_review import METHOD as REVIEW_METHOD, ROUTE as REVIEW_ROUTE, STATES as REVIEW_STATES, TITLE as REVIEW_TITLE
from .operating_review import assess, interval, power_spans
from .project import TOPS, sampling_points
from .power_model import POWER_FIELDS, calculate_power, finite_values
from .power_options import BATTERY_NAMES, SWITCH_NAMES, grid_control_names
from .power_study import calculate_switching_study

CHECK_NAMES = {"pass": "满足", "warn": "需复核", "fail": "超限", "info": "说明"}


def display(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:.7g}" if math.isfinite(value) else "未限定"
    return str(value)


def _inputs(record, point):
    fields = POWER_FIELDS[record["method"]] if point is None else METHODS[point.kind][record["method"]]["fields"]
    choices = {"battery_topology": BATTERY_NAMES, "switch_device": SWITCH_NAMES,
               "bdc_interleave": ("均匀交错", "同相", "自定义相差"), "balance_enabled": ("停用", "启用")}
    if point is None:
        names = grid_control_names(record["method"])
        choices.update(grid_inverter_control=names, grid_rectifier_control=names)
    rows = []
    for field in fields:
        key = field["key"]
        value = record["values"][key]
        shown = choices[key][int(value)] if point is None and key in choices else display(value)
        rows.append((field["label"], shown, field.get("unit", ""), field.get("note", "")))
    return rows


def reports(project, kinds=None):
    points = sampling_points(project["topology"])
    routes = ("power", *points) if kinds is None else kinds
    for route in routes:
        if route in ("mcu", CHAIN_ROUTE, REVIEW_ROUTE, adc_scan.ROUTE, digital_control.ROUTE):
            continue
        if route == "power":
            topology=project["topology"]
            settings=finite_values(topology, project["power"][topology])
            solution = calculate_power(topology, settings)
            try:
                study = calculate_switching_study(topology, settings, solution)
            except (ArithmeticError, ValueError) as exc:
                solution["switching_error"] = str(exc)
            else:
                solution = {**study["operating_point"], "switching_study": study}
            yield route, {"method":topology, "values":settings}, solution
            continue
        record = project["channels"][route]
        yield route, record, calculate(points[route].kind, record["method"], record["values"])


def write(project, target, kinds=None):
    target = Path(target)
    render = {".docx": _word, ".xlsx": _excel}.get(target.suffix.lower())
    if render is None:
        raise ValueError("请选择 Word（.docx）或 Excel（.xlsx）。")
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".sampling-report-", suffix=target.suffix,
                                     delete=False) as stream:
        temporarily = Path(stream.name)
    try:
        render(project, temporarily, kinds)
        os.replace(temporarily, target)
    finally:
        temporarily.unlink(missing_ok=True)


STAGE_NAMES = {"pv": "光伏", "battery": "电池 BDC", "grid": "并网级", "balance": "平衡桥", "bus": "母线"}
LOSS_HEADER = ("级别", "器件", "导通 W", "开关 W", "铜耗 W", "磁芯 W", "ESR W", "合计 W")
FREQUENCY_HEADER = ("级别", "器件或支路", "载波 kHz", "有效频次 kHz", "名义周期 µs", "说明")
COUPLING_HEADER = ("计算或校核", "结果", "单位", "说明")
BUDGET_HEADER = ("级别", "运行点预算 W", "逐项估算 W", "预算减估算 W")


def _study_tables(study):
    losses = study["losses"]

    def stage_rows(items, keys):
        return [(STAGE_NAMES.get(x["stage"], x["stage"]), *(x[key] for key in keys)) for x in items]

    yield "母线耦合", COUPLING_HEADER, [tuple(x[k] for k in ("label", "value", "unit", "note"))
                                       for x in study["coupling"]]
    yield "开关频率", FREQUENCY_HEADER, stage_rows(losses["frequency_rows"],
                                                ("ref", "carrier_khz", "effective_khz", "nominal_period_us", "note"))
    yield "损耗分项", LOSS_HEADER, stage_rows(losses["rows"], ("ref", "conduction_w", "switching_w", "copper_w",
                                                            "core_w", "esr_w", "total_w"))
    yield "损耗预算校核", BUDGET_HEADER, stage_rows(losses["budget_rows"], ("allocated_w", "estimate_w", "difference_w"))


def _bus_plot(waveforms):
    from matplotlib import rc_context
    from matplotlib.figure import Figure

    window = waveforms["windows"]["line"]
    time_ms = [t * 1000 for t in window["time_s"]]
    series = window["series"]
    split_bus = "upper_bus_v" in series
    with rc_context({"font.family": ["Microsoft YaHei", "SimHei", "DejaVu Sans"], "axes.unicode_minus": False}):
        figure = Figure(figsize=(7.2, 4.3), layout="constrained")
        voltage, current = figure.subplots(2, 1, sharex=True)
        for key in ("bus_v", "upper_bus_v", "lower_bus_v"):
            if key in series:
                values = series[key]["values"]
                center = sum(values) / len(values) if split_bus else 0.
                voltage.plot(time_ms, [value - center for value in values], label=series[key]["label"], linewidth=1)
        keys = ("upper_cap_a", "lower_cap_a") if "upper_cap_a" in series else ("cap_a",)
        for key in keys:
            if key in series:
                current.plot(time_ms, series[key]["values"], label=series[key]["label"], linewidth=.75)
        voltage_label = "相对平均电压 (V)" if split_bus else "电压 (V)"
        for axis, label in ((voltage, voltage_label), (current, "电流 (A)")):
            axis.set_ylabel(label)
            axis.grid(alpha=.24)
            if axis.lines:
                axis.legend(loc="best", fontsize=8)
        current.set_xlabel("时间 (ms)")
        stream = BytesIO()
        figure.savefig(stream, format="png", dpi=150)
    stream.seek(0)
    return stream


def _balance_plot(waveforms):
    from matplotlib import rc_context
    from matplotlib.figure import Figure

    window = waveforms["windows"]["switching"]
    time = [1e6 * (t - window["time_s"][0]) for t in window["time_s"]]
    series = window["series"]
    with rc_context({"font.family": ["Microsoft YaHei", "SimHei", "DejaVu Sans"], "axes.unicode_minus": False}):
        figure = Figure(figsize=(7.2, 3.5), layout="constrained")
        axes = figure.subplots(2, 1, sharex=True)
        for axis, key in zip(axes, ("balance_switch_v", "balance_inductor_a")):
            trace = series[key]
            axis.plot(time, trace["values"], label=trace["label"],
                      drawstyle="steps-post" if key.endswith("_v") else "default")
            axis.set_ylabel(trace["unit"])
            axis.grid(alpha=.24)
            axis.legend(loc="best", fontsize=8)
        axes[-1].set_xlabel("局部时间 (µs)")
        stream = BytesIO()
        figure.savefig(stream, format="png", dpi=150)
    stream.seek(0)
    return stream


def _control_plot(window):
    from matplotlib import rc_context
    from matplotlib.figure import Figure

    series = window["series"]
    time = [t*1000 for t in window["time_s"]]
    with rc_context({"font.family": ["Microsoft YaHei", "SimHei", "DejaVu Sans"], "axes.unicode_minus": False}):
        figure = Figure(figsize=(7.2, 3.8), layout="constrained")
        current, error = figure.subplots(2, 1, sharex=True, gridspec_kw={"height_ratios": (2, 1)})
        current.plot(time, series["grid_a"]["values"], color="#174f80", label="网侧反馈", lw=1.6)
        current.plot(time, series["grid_ref_a"]["values"], color="#ae591f", label="电流给定", lw=1, ls="--")
        current.set_ylabel("相电流 (A)")
        current.legend(fontsize=8, ncols=2)
        error.plot(time, series["grid_error_a"]["values"], color="#087b6a", lw=1)
        error.set(xlabel="时间 (ms)", ylabel="跟踪误差 (A)")
        for axis in (current, error):
            axis.grid(alpha=.25)
        stream = BytesIO()
        figure.savefig(stream, format="png", dpi=150)
    stream.seek(0)
    return stream


def _digital_for_export(project, kinds):
    if kinds is not None and digital_control.ROUTE not in kinds:
        return None, None
    if kinds is None and project["topology"] not in digital_control.SUPPORTED:
        return None, None
    try:
        return digital_control.simulate(project), None
    except (ArithmeticError, ValueError) as exc:
        return None, str(exc)


def _digital_plot(result):
    from matplotlib import rc_context
    from matplotlib.figure import Figure
    wave = result["wave"]
    with rc_context({"font.family": ["Microsoft YaHei", "DejaVu Sans"], "axes.unicode_minus": False}):
        fig = Figure(figsize=(7, 3.2), layout="constrained")
        current, duty = fig.subplots(2, 1, sharex=True, gridspec_kw={"height_ratios": (2, 1)})
        for key, label, color, style in (("bridge_a", "桥侧电流", "#087b70", "-"),
                                         ("reference_a", "给定电流", "#ae591f", "--")):
            current.plot(wave["time_ms"], wave[key], style, color=color, label=label, lw=1.25)
        current.set_ylabel("桥侧电流 / A")
        current.legend(fontsize=8, ncols=2)
        duty.plot(wave["time_ms"], wave["duty_pct"], color="#365f9d", lw=1)
        duty.set(ylabel="占空比 / %", xlabel="时间 / ms")
        for axis in (current, duty):
            axis.grid(alpha=.22)
            if result["info"]["step_ms"] is not None:
                axis.axvline(result["info"]["step_ms"], color="#806b52", linestyle=":", lw=.8)
        stream = BytesIO()
        fig.savefig(stream, format="png", dpi=150)
    stream.seek(0)
    return stream


def _frequency_reports(data,kinds,digital):
    if kinds is not None and "power" not in kinds and digital_control.ROUTE not in kinds:
        return
    for key,record in data.get(fra.ROUTE,{}).get(data["topology"],{}).items():
        try:
            result = fra.project_result(data,record,digital)
        except (ArithmeticError,ValueError) as exc:
            yield fra.PLANES[key],record,None,str(exc)
        else:
            yield fra.PLANES[key],record,result,None


def _magnetic_rows(data,kinds):
    if kinds is not None and "power" not in kinds: return
    for key,record in data.get(magnetic_fit.ROUTE,{}).get(data["topology"],{}).items():
        try:
            fit=magnetic_fit.fit(record)
        except (ValueError,ArithmeticError) as exc:
            yield magnetic_fit.TARGETS[key], record["measurement"]["name"], None,None,None,None,str(exc)
        else:
            condition=f"{record.get('fixture') or '未录接线'}，温度 {record.get('temperature_c') if record.get('temperature_c') is not None else '待录'} °C，偏置 {record.get('bias_a') if record.get('bias_a') is not None else '待录'} A"
            yield (magnetic_fit.TARGETS[key],record["measurement"]["name"],fit["l_uh"],fit["r_ohm"]*1000,
                   fit["cp_pf"],fit["validation_rms_pct"],condition)


MAGNET_HEADER=("磁件","来源","L / µH","Rs / mΩ","Cp / pF","留出 RMS / %","测量条件")


def _digital_gain_equation(paragraph):
    from docx.oxml import OxmlElement

    def token(value):
        run = OxmlElement("m:r")
        text = OxmlElement("m:t")
        text.text = value
        run.append(text)
        return run

    def subscript(symbol, index):
        sub = OxmlElement("m:sSub")
        base, suffix = OxmlElement("m:e"), OxmlElement("m:sub")
        base.append(token(symbol))
        suffix.append(token(index))
        sub.extend((base, suffix))
        return sub

    formula = OxmlElement("m:oMath")
    formula.extend((subscript("K", "p"), token("=2π"), subscript("f", "b"), token("("),
                    subscript("L", "1"), token("+"), subscript("L", "2"), token(")")))
    paragraph._p.append(formula)
    paragraph.add_run("。其中比例增益以 V/A 计，目标带宽以 Hz 计，两侧电感以 H 计。")


def _current_chain(project, kinds):
    if kinds is not None and CHAIN_ROUTE not in kinds:
        return None, None
    if project["topology"] not in SUPPORTED:
        return None, "逆变电流链路适用于单相 HERIC。" if kinds is not None else None
    from .current_chain import solve
    try:
        return solve(project), None
    except (ArithmeticError, ValueError) as error:
        return None, str(error)


def _current_chain_tables(chain):
    from .current_chain_plot import COMPARISON, EVENTS, time_text

    timing = chain["baseline"]["timing"]
    metrics = chain["baseline"]["metrics"]
    cfg = chain["settings"]
    io = chain["mcu"]
    steps = chain["channel"]["adc_bits"]
    latest = timing["selected_latest_us"]
    yield "输入工况与限值", ("项目", "设置", "单位或说明"), [
        ("PCS 支路有功", chain["power_w"], "W，向电网为正"),
        ("工况稳态有功模型值", metrics["measured_w"], "W"),
        ("母线 / 电网", f"{chain['bus_v']:g} / {chain['grid_v']:g}", "V DC / V RMS"),
        ("电流环", chain["algorithm"], f"每个 {chain['pwm_hz']/1000:g} kHz 载波更新"),
        ("ADC", f"{steps} bit / {chain['channel']['adc_ref_v']:g} V",
         f"{io['chip']} / {io['pin']}" if io["status"] == "ok" else io["detail"]),
        ("采集 / 软件处理", f"{chain['channel']['adc_acq_us']:g} / {chain['channel']['latency_us']:g}", "µs"),
        ("比较器取样", PICKOFFS[cfg["pickoff"]], ""),
        ("关断执行", PATHS[cfg["path"]],
         "软件命令后直接封锁" if cfg["software_dispatch"] == "immediate" else "软件命令等待载波边界"),
        *[(label, cfg[key], unit) for key, label, unit, *_ in NUMERIC_FIELDS
          if key != "candidate_cap_nf" or chain["candidate"] is not None],
    ]
    yield "关断与角点校核", ("路径", "名义关断 µs", "最早扫点 µs", "最晚扫点 µs", "动作覆盖", "正常越限"), [
        (label, metrics[f"{path}_gate_us"] if metrics[f"{path}_gate_us"] is not None else "窗内未触发",
         row["earliest_us"] if row["earliest_us"] is not None else "—",
         row["latest_us"] if row["latest_us"] is not None else "含未触发",
         f"{row['observed']}/{row['total']}", row["healthy_trips"])
        for path, label in (("hardware", "硬件比较器"), ("software", "软件 ADC"))
        for row in (timing["bounds"][path],)
    ]
    earliest, highest = timing["software_range_a"]
    hardware = timing["hardware_range_a"]
    status = ("待机，门极已封锁" if chain["power_w"] == 0 else
              "正常工况存在越限" if timing["normal_trip"] or timing["corner_normal_trip"] else
              "含未触发扫点" if latest is None else
              f"{'满足' if cfg['budget_us'] >= latest else '超出'}预算，余量 {cfg['budget_us']-latest:+.1f} µs")
    yield "保护时序", ("事件或校核", "结果"), [
        ("所选执行路径", status),
        ("软件比较码 低 / 高", " / ".join(str(x) for x in timing["software_codes"])),
        ("软件阈值输入折算包络", f"{earliest[0]:.2f}～{earliest[1]:.2f} A / {highest[0]:.2f}～{highest[1]:.2f} A"),
        ("硬件阈值幅值端点", f"{hardware[0]:.2f}～{hardware[1]:.2f} A"),
        *[(label, time_text(timing[key])) for key, label in EVENTS],
    ]
    if candidate := chain["candidate"]:
        yield "反馈电容对比", ("指标", f"{chain['cap_nf']:g} nF", f"{cfg['candidate_cap_nf']:g} nF", "变化", "单位"), [
            (label if key != "phase_loop_deg" else f"模拟相位 @ {metrics['phase_frequency_hz']:g} Hz",
             old if old is not None else "—", new if new is not None else "—",
             new - old if new is not None and old is not None else "—", unit)
            for key, label, unit, _ in COMPARISON for old, new in ((metrics[key], candidate["metrics"][key]),)
        ]


def _current_chain_plot(chain, mode):
    from matplotlib.figure import Figure
    from .current_chain_plot import draw

    fig = Figure(figsize=(7.15, 3.55 if mode == "fault" else 2.6), facecolor="#ffffff")
    draw(fig, chain, mode, report=True)
    image = BytesIO()
    fig.savefig(image, format="png", dpi=150)
    image.seek(0)
    return image


def _current_chain_methods(chain):
    return (
        ("LCL 电流与状态", "Vnode 为滤波支路接点电压，VCf 为滤波电容两端电压，Vbridge 和 Vgrid 分别为桥与电网电压。"
         "电压以同一差模参考面表示，单位 V。IL1、IL2 以向网侧为正，单位 A。R1、R2 为热态电感绕组电阻，"
         "Rd 为阻尼电阻，单位 Ω。L1、L2 用 H，Cf 用 F，t 用 s。",
         ("Vnode = VCf + Rd·(IL1 − IL2)", "Cf·dVCf/dt = IL1 − IL2",
          "L1·dIL1/dt = Vbridge − R1·IL1 − Vnode", "L2·dIL2/dt = Vnode − R2·IL2 − Vgrid")),
        ("模拟增益与 ADC", f"V0 为零电流电压 {chain['adc_zero_v']:g} V，G 为灵敏度 {chain['adc_gain_v_a']:.5g} V/A。"
         "Code 为转换码，N 为 ADC 位数，VREF 为 ADC 参考电压，单位 V。"
         "Rsrc、Ron 分别为源阻和采样开关导通电阻，CH 为保持电容。RF 与 CFB 设置反馈极点 f，单位 Hz。",
         ("I = (Code·VREF/2ᴺ − V0)/G", "τSH = (Rsrc + Ron)·CH", "f = 1/(2π·RF·CFB)")),
        ("事件时序与模型边界", "所有延时以注入起始时刻 t=0 为基准。各路径的时间含阻容响应、比较或采样判定、"
         "门极封锁和驱动。展示两个独立路径及选择执行后的实际门极许可。", ()),
        ("建模条件", "\n".join(METHOD_NOTES), ()),
    )


def _mcu_tables(project, points):
    config = project["mcu"]
    devices = config["devices"]
    yield "主辅 MCU 配置", ("角色", "器件", "封装", "ADC", "IO 电压", "引脚数"), [
        (title, device["name"], device["package"], f"{device['adc_bits']} bit / {device['adc_ref_v']:g} V",
         f"{device['io_voltage_v']:g} V", len(device["pins"]))
        for role, title in mcu.ROLES.items() if (device := devices.get(role))
    ]
    bindings = mcu.inspect_bindings(config, points)
    yield "采样保护 IO 分配", ("信号", "测点", "所需能力", "MCU", "引脚", "配置校核"), [
        (point.code, point.name, row["signal"], mcu.ROLES.get(row["role"], "待分配"),
         " · ".join(value for value in (row["pin"], row["pin_label"]) if value), row["detail"])
        for route, point in points.items() if (row := bindings.get(route))
    ]


def _scan_tables(project, cases):
    for role, case in cases.items():
        name, cfg = mcu.ROLES[role], case["config"]
        device = case["device"]
        yield name + " 扫描配置", ("项目", "当前工况"), [
            ("绑定器件", f"{device['name']}，{device['adc_bits']} bit，{device['adc_ref_v']:g} V"),
            ("触发源及分频", f"{adc_scan.TRIGGERS[cfg['trigger']]} {case['trigger_hz']:g} Hz ÷ {cfg['divider']}"),
            ("基准帧触发率 / Hz", case["rate_hz"]), ("ADC B 每隔几帧触发", cfg["b_divider"]),
            ("ADC 时钟及转换占用", f"{cfg['clock_mhz']:g} MHz，{cfg['conversion_cycles']:g} 个时钟"),
            ("保持电容初态", adc_scan.MEMORY[cfg["memory"]]),
            ("触发偏移 / µs", cfg["offset_us"]), ("固件处理预算 / µs", cfg["firmware_us"]),
            ("帧长 / µs", case["period_us"]), ("最后结果就绪 / µs", case["last_us"]),
            ("处理后帧余量 / µs", case["margin_us"]),
            ("帧截止判定", "无参与通道" if case["margin_us"] is None else
             "处理越过帧截止" if case["margin_us"] < 0 else "满足当前帧截止"),
        ], (6.3, 11.1)
        rows = case["rows"]
        yield name + " 转换序列", ("编号 / 引脚", "核序", "实际 Sa/s", "采集时钟", "虚采",
                                "触发 / µs", "锁存 / µs", "就绪 / µs"), [
            (f"{r.code} / {r.pin or '—'}", f"{r.lane}{r.rank}" if r.rank else "—",
             r.rate_hz if r.rank else None, r.cycles if r.rank else None,
             ("一次" if r.slot["dummy"] else "无") if r.rank else "—", r.start_us if r.rank else None,
             r.capture_us if r.rank else None, r.ready_us if r.rank else None) for r in rows
        ], (3.0, 1.3, 2.5, 2.1, 1.3, 2.4, 2.4, 2.4)
        yield name + " 换路建立", ("通道", "前一通道", "阶跃 V", "相邻 LSB", "满阶跃 LSB", "判定及条件"), [
            (r.code, r.previous or "—", r.step_v, r.adjacent_lsb, r.full_lsb,
             adc_scan.STATES[r.state] + "   " + " ".join(r.notes)) for r in rows
        ], (2.3, 2.5, 1.8, 2.2, 2.5, 6.1)
        yield name + " 输入网络", ("通道与引脚", "源阻合计 Ω", "附加 Ω", "引脚电容 nF", "保持 pF", "开关 Ω"), [
            (f"{r.code} / {r.pin}", r.source, r.slot["extra_ohm"], r.cap_nf,
             project["channels"][r.route]["values"]["adc_cap_pf"],
             project["channels"][r.route]["values"]["adc_switch_ohm"]) for r in rows if r.rank
        ], (3.4, 3.1, 2.5, 3.4, 2.5, 2.5)


def _review_for_export(project, kinds, sections):
    if kinds is not None and REVIEW_ROUTE not in kinds:
        return None
    topology = project["topology"]
    solutions = {route: solve for route, _, solve in sections}
    power = solutions.get("power", {})
    evidence = power_spans(topology, project["power"][topology],
                           study=power.get("switching_study"), error=power.get("switching_error", ""))
    return assess(project, evidence, solutions=solutions)


def _word(project, target, kinds):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.top_margin, sec.bottom_margin = Cm(1.8), Cm(1.8)
    sec.left_margin, sec.right_margin = Cm(1.8), Cm(1.8)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Cambria", Pt(10.5)
    normal.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "宋体")
    for key in ("Title", "Heading 1", "Heading 2"):
        style = doc.styles[key]
        style.font.name = "Microsoft YaHei UI"
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "微软雅黑")
    focused_review = kinds == (REVIEW_ROUTE,)
    focused_scan = kinds == (adc_scan.ROUTE,)
    focused_control = kinds == (digital_control.ROUTE,)
    title = ("工况与采样联检报告" if focused_review else "ADC 扫描与时序报告"
             if focused_scan else "数字电流闭环仿真报告" if focused_control else "主功率和采样保护设计报告")
    doc.core_properties.title = project["title"] + " " + title
    if focused_review or focused_scan or focused_control:
        for name in ("Title", "Heading 1", "Heading 2"):
            style = doc.styles[name]
            style.font.color.rgb = RGBColor.from_string("142A43")
            props = style.element.get_or_add_pPr()
            border = props.find(qn("w:pBdr"))
            if border is not None:
                props.remove(border)
        footer = sec.footer.paragraphs[0]
        footer.alignment = 2
        number = OxmlElement("w:fldSimple")
        number.set(qn("w:instr"), "PAGE")
        footer._p.append(number)
    doc.add_heading(title, 0)
    doc.add_paragraph(f"{project['title']}  ·  {TOPS[project['topology']][0]}  ·  软件 v{__version__}")
    if not (focused_review or focused_scan or focused_control):
        doc.add_paragraph("结果为给定输入、器件参数及模型假设下的工程筛查。布局、保护动作和实际测量结果按对应工况复核。")

    def add_table(head, rows, widths=None):
        t = doc.add_table(rows=1, cols=len(head))
        t.style = "Table Grid"
        if widths:
            t.autofit = False
            for column, cell, width in zip(t.columns, t.rows[0].cells, widths):
                column.width = cell.width = Cm(width)
        for cell, value in zip(t.rows[0].cells, head):
            cell.text = str(value)
            shd = OxmlElement("w:shd")
            shd.set(qn("w:fill"), "DFECF7")
            cell._tc.get_or_add_tcPr().append(shd)
            cell.paragraphs[0].runs[0].bold = True
        repeat = OxmlElement("w:tblHeader")
        t.rows[0]._tr.get_or_add_trPr().append(repeat)
        for row in rows:
            added = t.add_row()
            if widths:
                added._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
            for cell, value in zip(added.cells, row):
                cell.text = display(value)
        if not widths:
            doc.add_paragraph()

    points = sampling_points(project["topology"])
    sections = list(reports(project, kinds))
    digital, problem = _digital_for_export(project, kinds)
    if digital or problem:
        if not focused_control:
            doc.add_heading("数字电流闭环仿真", 1)
        if problem:
            doc.add_paragraph("当前工况无法运行闭环。" + problem)
        else:
            m = digital["metrics"]
            doc.add_paragraph(f"末周波并网有功 {m['grid_w']:.2f} W，桥侧跟踪误差 {m['tracking_rms_a']:.4f} A RMS。"
                              f"六个工频周期内错过首个装载沿 {m['late']} 次，忙丢样 {m['dropped']} 次。")
            add_table(("配置或观测量", "本次结果"), digital_control.summary_rows(digital), widths=(6.4, 11))
            first = next((e for e in digital["events"] if e.load is not None), None)
            if first:
                doc.add_heading("首笔生效的控制更新", 2)
                hold, ready, finish, load = digital_control.event_row(first)[:4]
                doc.add_paragraph(f"自观察窗起点计，{hold:.3f} µs 采样，{ready:.3f} µs 转换完成，"
                                  f"{finish:.3f} µs 写入影子寄存器，{load:.3f} µs 装载至 PWM。"
                                  f"本次 ADC 码为 {first.code}，有符号比较计数为 {first.compare}。")
            if digital["info"]["algorithm"] != "deadbeat":
                _digital_gain_equation(doc.add_paragraph("比例整定式为 "))
            if focused_control:
                doc.add_page_break()
            doc.add_heading("桥侧电流与调制指令", 2)
            doc.add_picture(_digital_plot(digital), width=Cm(17))
            doc.add_paragraph("上图为桥侧实际电流与电流给定，下图为有符号调制指令。竖虚线标记给定阶跃。"
                              if digital["info"]["step_ms"] is not None else
                              "上图为桥侧实际电流与恒定幅值的正弦给定，下图为有符号调制指令。")
            doc.add_heading("模型、口径与待复核项", 2)
            for note in (*digital_control.METHOD, *digital["notes"]):
                doc.add_paragraph(note)
    for name,record,measured,issue in _frequency_reports(project,kinds,digital):
        doc.add_heading(name+" · 扫频与补偿",2)
        doc.add_paragraph(f"{record['measurement']['name']}  ·  {record['config']['condition'] or '注入点与工况待录入'}")
        if issue:
            doc.add_paragraph(issue)
            continue
        doc.add_paragraph(f"曲线含义为{fra.MEANINGS[record['config']['meaning']]}，参考极性为{fra.SIGNS[record['config']['polarity']]}。")
        from matplotlib.figure import Figure
        fig=Figure(figsize=(7,3.9))
        fra.draw_bode(fig,measured)
        picture=BytesIO()
        fig.savefig(picture,format="png",dpi=145)
        picture.seek(0)
        doc.add_picture(picture,width=Cm(17))
        add_table(("曲线","交越","频率 Hz","相位 °","裕量","单位"),fra.crossing_rows(measured))
        for note in measured["notes"]: doc.add_paragraph(note)
    magnetic=list(_magnetic_rows(project,kinds))
    if magnetic:
        doc.add_heading("磁件复阻抗拟合",2)
        add_table(MAGNET_HEADER,magnetic)
    review = _review_for_export(project, kinds, sections)
    if review is not None:
        counts = Counter(row.status for row in review)
        if not focused_review:
            doc.add_heading(REVIEW_TITLE, 1)
        power = project["power"][project["topology"]]
        doc.add_paragraph(f"有功设定 {power['power_w']/1000:+g} kW，母线中心电压 {power['bus_v']:g} V。")
        doc.add_paragraph("　".join(f"{name} {counts[key]} 项" for key, name in REVIEW_STATES.items()))
        doc.add_paragraph(REVIEW_METHOD)
        risks = [row for row in review if row.first_risk]
        if risks:
            worst = max(risks, key=lambda row:row.first_lsb)
            doc.add_paragraph(f"另有 {len(risks)} 路满幅首样筛查超过半码，可能与上述工况分类重叠。"
                              f"最大残差为 {worst.code} 的 {worst.first_lsb:.5g} LSB，"
                              f"该通道半码窗口约 {worst.aperture_us:.5g} µs。请结合扫描顺序复核。")
        add_table(("测点", "结论", "工况输入", "量程裕量", "模拟裕量 / mV", "门限码距"),
                  [(row.code, REVIEW_STATES[row.status], interval(row.span, row.unit) if row.limits else "专项判据",
                    f"{row.budget['range_margin']:.5g} {row.unit}" if "range_margin" in row.budget else "—",
                    f"{row.budget['analog_margin_mv']:.5g}" if "analog_margin_mv" in row.budget else "—",
                    row.budget.get("trip_margin_codes", "—")) for row in review], widths=(2, 2.2, 4.5, 3, 3.3, 2.4))
        detail_title = doc.add_heading("测量位置、工况来源与待复核项", 2)
        if focused_review and len(review) > 10:
            detail_title.paragraph_format.page_break_before = True
        add_table(("测点与参考端", "输入边界和来源", "判定说明"),
                  [(f"{row.code}　{row.nodes}",
                    "\n".join(([f"量程 {interval(row.limits, row.unit)}　动作值 {interval(row.trips, row.unit)}"]
                               if row.limits else []) + [
                                   f"{interval((s.low, s.high), row.unit)}　{s.source}" for s in row.evidence]) or "专项注入",
                    "\n".join(row.reasons) or "给定工况和通道判据均满足。") for row in review],
                  widths=(4.6, 6.5, 6.3))
    if kinds is None or "mcu" in kinds:
        for title, columns, rows in _mcu_tables(project, points):
            doc.add_heading(title, 1)
            add_table(columns, rows)
    if kinds is None or adc_scan.ROUTE in kinds:
        cases = adc_scan.analyze(project, points)
        if not focused_scan:
            doc.add_heading(adc_scan.TITLE, 1)
        for role, case in cases.items():
            margin = case["margin_us"]
            verdict = ("无参与通道" if margin is None else f"超过帧截止 {-margin:.4g} µs" if margin < 0
                       else f"距帧截止余 {margin:.4g} µs")
            issues = sum(r.state in ("fail", "warn", "unbound") for r in case["rows"])
            doc.add_paragraph(f"{mcu.ROLES[role]}共有 {case['scheduled']} 路参与扫描，{verdict}。"
                              f"{issues} 个测点有超限或待复核项。")
        doc.add_paragraph(adc_scan.METHOD_NOTE)
        for label, columns, rows, widths in _scan_tables(project, cases):
            if rows:
                doc.add_heading(label, 2)
                add_table(columns, [tuple("—" if v is None else f"{v:.5g}" if isinstance(v, float) else v
                                          for v in row) for row in rows], widths=widths)
    for index, (route, record, solve) in enumerate(sections, 1):
        if index > 1 or kinds is None or "mcu" in kinds:
            doc.add_page_break()
        point = points.get(route)
        heading = f"{point.code} {point.name}" if point else solve["title"]
        doc.add_heading(f"{index} {heading}", 1)
        if point:
            doc.add_paragraph(f"测量位置　{point.nodes}")
            doc.add_paragraph(f"采样方法　{solve['title']}")
        if name := record.get("device"):
            part = OP_AMPS[name]
            doc.add_paragraph(f"运放预设来源 {name} {part['source']}")
            doc.add_paragraph(part["note"])
        doc.add_heading("额定参数与工况", 2)
        add_table(("参数", "设置值", "单位", "说明"), _inputs(record, point))
        doc.add_heading("计算结果与余量", 2)
        add_table(("指标", "结果", "单位", "说明"),
                  [(x["label"], x["value"], x["unit"], x["note"]) for x in solve["metrics"]])
        doc.add_heading("校核判定", 2)
        add_table(("项目", "判定", "说明"),
                  [(x["label"], CHECK_NAMES.get(x["state"], x["state"]), x["detail"]) for x in solve["checks"]])
        doc.add_heading("器件与节点", 2)
        add_table(("件号或节点", "参数", "说明"), [(x["ref"], x["value"], x["note"]) for x in solve["components"]])
        if study := solve.get("switching_study"):
            if study["waveforms"].get("control"):
                doc.add_heading("并网电流跟踪与给定阶跃", 2)
                doc.add_paragraph("独立教学工况在半个工频周期处，将电流给定幅值从额定工况的 50% 切换至 100%。"
                                  "上图比较给定和反馈，下图显示跟踪误差。三相显示 A 相。系统损耗和母线纹波采用稳态工况。")
                doc.add_picture(_control_plot(study["waveforms"]["windows"]["control_step"]), width=Cm(17))
            for title, header, rows in _study_tables(study):
                if rows:
                    doc.add_heading(title, 2)
                    add_table(header, rows)
            doc.add_heading("母线时域波形", 2)
            doc.add_picture(_bus_plot(study["waveforms"]), width=Cm(17))
            if study["waveforms"]["balance"]:
                doc.add_heading("平衡桥开关波形", 2)
                doc.add_picture(_balance_plot(study["waveforms"]), width=Cm(17))
            for note in (*study["waveforms"]["notes"], *study["losses"]["notes"]):
                doc.add_paragraph(note)
        if error := solve.get("switching_error"):
            doc.add_paragraph(f"开关波形工况待复核　{error}")
        doc.add_heading("计算方法与假设", 2)
        for item in solve["derivation"]:
            doc.add_heading(item["title"], 3)
            doc.add_paragraph(item["text"])
    chain, issue = _current_chain(project, kinds)
    if chain or issue:
        if kinds is None or kinds != (CHAIN_ROUTE,):
            doc.add_page_break()
        doc.add_heading(CHAIN_TITLE, 1)
        if issue:
            doc.add_paragraph(issue)
        else:
            from .current_chain_plot import time_text
            events = chain["baseline"]["timing"]
            first = {"hardware": "硬件比较器先动", "software": "软件过流先动"}.get(events["winner"], "观察窗内未动作")
            conclusion = f"{first}。所选路径的名义栅极撤销为 {time_text(events['gate_off_s'])}。"
            doc.add_paragraph(conclusion if chain["power_w"] else "工况为待机，仿真门极保持封锁。")
            if kinds == (CHAIN_ROUTE,):
                footer = sec.footer.paragraphs[0]
                footer.alignment = 2
                page = OxmlElement("w:fldSimple")
                page.set(qn("w:instr"), "PAGE")
                footer._p.append(page)
            for title, columns, rows in _current_chain_tables(chain):
                doc.add_heading(title, 2)
                add_table(columns, rows)
            doc.add_heading("同轴故障与关断波形", 2)
            doc.add_picture(_current_chain_plot(chain, "fault"), width=Cm(17))
            if chain["candidate"]:
                doc.add_heading("反馈电容与模拟响应", 2)
                doc.add_picture(_current_chain_plot(chain, "compare"), width=Cm(17))
            for title, paragraph, formulas in _current_chain_methods(chain):
                doc.add_heading(title, 3)
                doc.add_paragraph(paragraph)
                for formula in formulas:
                    block = OxmlElement("m:oMathPara")
                    equation = OxmlElement("m:oMath")
                    run = OxmlElement("m:r")
                    literal = OxmlElement("m:t")
                    literal.text = formula
                    run.append(literal)
                    equation.append(run)
                    block.append(equation)
                    doc.add_paragraph()._p.append(block)
    doc.save(target)


def _excel(project, target, kinds):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    workbook.remove(workbook.active)

    def table(title, header, rows, widths):
        ws = workbook.create_sheet(title)
        ws.append(header)
        for row in rows:
            ws.append([v if v is None or isinstance(v, (int, float)) and math.isfinite(v) else display(v) for v in row])
        for col in ws.iter_cols():
            for cell in col:
                if isinstance(cell.value, str) and cell.data_type == "f":
                    cell.data_type = "s"
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                cell.font = Font(name="Microsoft YaHei UI", size=10)
        for cell in ws[1]:
            cell.fill = PatternFill("solid", fgColor="1B4267")
            cell.font = Font(name="Microsoft YaHei UI", color="FFFFFF", bold=True, size=10)
        for i, width in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = width
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = ws.dimensions
        ws.sheet_view.showGridLines = False
        return ws

    points = sampling_points(project["topology"])
    sections = list(reports(project, kinds))
    title_data = [("工程", project["title"]), ("功率拓扑", TOPS[project["topology"]][0]),
                  ("数据范围", "输入与模型假设为当前工程的计算快照。"), ("软件版本", f"v{__version__}")]
    table("工程", ["项目","内容"], title_data, [23, 75])
    digital, problem = _digital_for_export(project, kinds)
    if digital:
        table("数字控制工况", ("项目", "值和单位"), digital_control.summary_rows(digital), (38, 72))
        table("数字控制方法", ("依据",), [(s,) for s in (*digital_control.METHOD, *digital["notes"])], (100,))
        table("并网电能质量",("阶次","频率 Hz","电压 V RMS","电流 A RMS"),
              [(h["order"],digital["info"]["line_hz"]*h["order"],h["v_rms"],h["i_rms"]) for h in digital["quality"]["harmonics"]],
              (12,22,23,23))
        table("数字闭环波形", digital_control.WAVE_COLUMNS, zip(*digital["wave"].values()), (18, 21, 21, 21, 21, 24, 21))
        table("中断与装载记录", digital_control.EVENT_COLUMNS,
              (digital_control.event_row(event) for event in digital["events"]), (20, 20, 20, 20, 16, 16, 18, 15))
    elif problem:
        table("数字控制工况", ("状态", "说明"), [("当前工况无法运行闭环", problem)], (28, 72))
    for name,record,measured,issue in _frequency_reports(project,kinds,digital):
        tag=name[:8]
        if issue:
            table(tag+"扫频",("来源","状态"),[(record["measurement"]["name"],issue)],(42,74))
            continue
        config=measured["config"]
        table(tag+"测量条件",("项目","值"),[("来源",measured["source"]["name"]),("SHA-256",measured["source"]["sha256"]),
              ("工况",config["condition"]),("测量",fra.MEANINGS[config["meaning"]]),("极性",fra.SIGNS[config["polarity"]]),
              ("候选",fra.NEW[config["new_kind"]]),("附加时延 µs",config["delay_us"]),("增益修正 dB",config["gain_db"]),
              *[("说明",n) for n in measured["notes"]]],(25,78))
        table(tag+"交越",("曲线","交越","频率 Hz","相位 °","裕量","单位"),fra.crossing_rows(measured),(19,18,23,20,20,12))
        curve=measured["candidate"]
        table(tag+"候选曲线",("Hz","dB","相位 °"),zip(curve["frequency_hz"],curve["magnitude_db"],curve["phase_deg"]),(22,22,22))
    magnetic=list(_magnetic_rows(project,kinds))
    if magnetic: table("磁件阻抗拟合",MAGNET_HEADER,magnetic,(30,36,20,20,20,22,56))
    if kinds is None or adc_scan.ROUTE in kinds:
        table("扫描计算方法", ("主题", "条件与判据"), [(adc_scan.TITLE, adc_scan.METHOD_NOTE)], (22, 96))
        for label, columns, rows, widths in _scan_tables(project, adc_scan.analyze(project, points)):
            table(label, columns, rows, [max(14, width * 6) for width in widths])
    review = _review_for_export(project, kinds, sections)
    if review is not None:
        rows = []
        for row in review:
            low, high = row.span or (None, None)
            declared_lo, declared_hi = row.limits or (None, None)
            trip_lo, trip_hi = row.trips or (None, None)
            rows.append((row.code, row.name, row.nodes, REVIEW_STATES[row.status], row.unit if row.limits else "",
                         low, high, declared_lo, declared_hi, row.budget.get("range_margin"),
                         row.budget.get("analog_margin_mv"), row.budget.get("trip_margin_codes"), trip_lo, trip_hi,
                         " / ".join(filter(None, (mcu.ROLES.get(row.binding["role"]), row.binding["pin"]))),
                         "\n".join(f"{interval((s.low, s.high), row.unit)}　{s.source}" for s in row.evidence),
                         "\n".join(row.reasons), row.first_lsb, row.aperture_us))
        table(REVIEW_TITLE, ("编号", "测点", "测量位置", "结论", "单位", "工况下限", "工况上限", "量程下限", "量程上限",
              "量程裕量", "模拟裕量 / mV", "门限码距", "下限动作值", "上限动作值", "MCU / 脚号", "工况来源", "判定说明",
              "满幅首样筛查 / LSB", "半码所需窗口 / µs"),
              rows, (13, 32, 46, 13, 10, 16, 16, 16, 16, 16, 18, 15, 16, 16, 21, 63, 71, 23, 22))
        table("联检判据", ("主题", "条件与方法"), [
            ("静态包络", REVIEW_METHOD), ("当前拓扑", TOPS[project["topology"]][0]),
            ("母线中心电压 / V", project["power"][project["topology"]]["bus_v"]),
            ("当前有功设定 / W", project["power"][project["topology"]]["power_w"]),
        ], (26, 96))
    inventory = [(p.code, p.name, p.nodes, p.code + "结果") for route, _, _ in sections if (p := points.get(route))]
    if inventory:
        index = table("测点索引", ["编号", "采样测点", "测量位置", "计算结果"], inventory, [12, 37, 55, 16])
        from openpyxl.worksheet.hyperlink import Hyperlink
        for row in index.iter_rows(min_row=2, min_col=4, max_col=4):
            cell = row[0]
            cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'{cell.value}'!A1", display=cell.value)
            cell.style = "Hyperlink"
    if kinds is None or "mcu" in kinds:
        for title, columns, rows in _mcu_tables(project, points):
            widths = [18, 33, 14, 26, 25, 48]
            table(title, columns, rows, widths)
        config = project["mcu"]
        table("MCU 引脚定义", ("MCU", "物理引脚", "名称", "复用能力", "备注"),
              [(mcu.ROLES[role], pin["id"], pin["label"], " / ".join(pin["functions"]), pin["note"])
               for role, device in config["devices"].items() for pin in device["pins"]],
              [16, 19, 26, 38, 48])
    for route, record, solve in sections:
        point = points.get(route)
        cn = point.code if point else "主功率"
        table(cn+"参数", ["参数","设定","单位","说明"], _inputs(record, point), [28,17,13,59])
        table(cn+"结果", ["指标或校核","值","单位或状态","说明"],
              [(m["label"],m["value"],m["unit"],m["note"]) for m in solve["metrics"]]
              +[(i["label"],"",CHECK_NAMES.get(i["state"],i["state"]),i["detail"]) for i in solve["checks"]],
              [33,18,13,75])
        source = [(x["title"], x["text"]) for x in solve["derivation"]]
        if error := solve.get("switching_error"):
            source.insert(0, ("开关波形工况待复核", error))
        if name := record.get("device"):
            source.insert(0,(name,OP_AMPS[name]["source"]))
        table(cn+"计算方法", ["项目","推导与假设"], source, [30,100])
        if solve["transfer"]:
            table(cn+"传递曲线",[solve["x_label"],solve["y_label"]],solve["transfer"],[26,26])
        if solve["frequency"]:
            table(cn+"频率响应",["频率 Hz","增益 dB"],solve["frequency"],[24,24])
        if study := solve.get("switching_study"):
            for title, header, rows in _study_tables(study):
                if rows:
                    widths = [23] + [18] * (len(header) - 1)
                    if header[-1] == "说明":
                        widths[-1] = 62
                    table(title, header, rows, widths)
            for key, title in (("line", "母线工频波形"), ("switching", "开关窗口波形"), ("control_step", "电流给定阶跃")):
                if key not in study["waveforms"]["windows"]:
                    continue
                window = study["waveforms"]["windows"][key]
                series = list(window["series"].values())
                header = ["时间 s"] + [f"{item['label']} ({item['unit']})" for item in series]
                rows = zip(window["time_s"], *(item["values"] for item in series))
                table(title, header, rows, [24] * len(header))
            notes = (*study["waveforms"]["notes"], *study["losses"]["notes"])
            table("开关模型说明", ["模型与边界"], [(note,) for note in notes], [120])
    chain, issue = _current_chain(project, kinds)
    if issue:
        table("IINV 链路计算", ("项目", "说明"), [(CHAIN_TITLE, issue)], [32, 94])
    elif chain:
        for title, columns, rows in _current_chain_tables(chain):
            table("IINV " + title, columns, rows, [29] + [23] * (len(columns) - 1))
        baseline = chain["baseline"]
        samples = baseline["adc"]
        records = zip(*(samples[key].tolist() for key in ("soc_s", "capture_s", "ready_s", "code", "hold_v", "current_a")))
        table("IINV ADC 同步", ("触发 s", "采集闭窗 s", "结果可用 s", "ADC 码", "保持 V", "折算 A"), records, [23] * 6)
        for name, case in (("当前", baseline), ("对比", chain["candidate"])):
            if case is None:
                continue
            wave = case["fault"]
            records = zip(*(wave[key].tolist() for key in ("time_s", "phase_current_a", "adc_v", "analog_a",
                                                          "feedback_a", "hardware_a", "bridge_state", "gate_enabled")))
            table("IINV 时序 " + name, ("时刻 s", "IINV 输入 A", "ADC 引脚 V", "引脚折算 A", "反馈 A", "比较器等效 A",
                                    "桥臂状态", "栅极许可"), records, [20] * 8)
        table("IINV 公式说明", ("项目", "公式与条件"),
              [(title, "\n".join((paragraph, *formulas))) for title, paragraph, formulas in _current_chain_methods(chain)],
              [28, 100])
    workbook.save(target)
