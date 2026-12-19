"""Independent low-frequency sensor, input filtering and ADC budget calculations."""

from dataclasses import dataclass
from itertools import product
from math import atan, ceil, exp, floor, hypot, isfinite, log, log10, pi, prod, sin, sqrt
from typing import Callable

from .sar import first_sample


KINDS = {"voltage": "电压采样", "current": "电流采样", "temperature": "温度采样"}
UNITS = {"voltage": "V", "current": "A", "temperature": "°C"}
CIRCUIT = "工况与采样电路"
ADC = "ADC 与滤波"
OP = "运放与接收"
ERROR = "器件容差"
PROTECTION = "保护阈值"
BOLTZMANN = 1.380649e-23


def _field(key, label, unit, default, group, minimum, maximum, note=""):
    return dict(key=key, label=label, unit=unit, default=default, group=group,
                min=minimum, max=maximum, note=note)


def _f(key, label, unit, default, minimum, maximum, note=""):
    return _field(key, label, unit, default, CIRCUIT, minimum, maximum, note)


_ADC = [
    _field("supply_v", "模拟供电", "V", 3.3, ADC, .5, 100),
    _field("adc_ref_v", "ADC 参考电压", "V", 3.3, ADC, .1, 100),
    _field("adc_bits", "ADC 位数", "bit", 12, ADC, 4, 24),
    _field("adc_cap_pf", "ADC 采样保持电容", "pF", 12, ADC, .01, 10000),
    _field("adc_cap_tol_pct", "保持电容输入公差", "%", 20, ADC, 0, 95),
    _field("adc_switch_ohm", "ADC 采样开关串阻", "Ω", 500, ADC, 0, 1e6),
    _field("adc_acq_us", "有效采集窗口", "µs", 2, ADC, .0001, 1e7),
    _field("sample_rate_hz", "每通道采样率", "Hz", 10000, ADC, .01, 1e8),
    _field("bandwidth_hz", "目标频率与白噪声积分上界", "Hz", 1000, ADC, .001, 1e8),
    _field("cap_nf", "外部 RC 滤波电容", "nF", 100, ADC, 0, 1e8),
    _field("cap_tol_pct", "外部 RC 电容有效公差", "%", 20, ADC, 0, 95,
           "按偏压、温度、批次叠加后的有效容量输入。"),
    _field("filter_r_ohm", "外部 RC 串联电阻", "Ω", 100, ADC, 0, 1e8),
]
_FEEDBACK_CAP = [
    _f("feedback_cap_nf", "反馈并联电容 CFB", "nF", 1, 0, 1e8,
       "并联在 RF 两端。差分采样的 RL+ 同时并联同值电容，填 0 表示不装。"),
    _f("feedback_cap_tol_pct", "反馈电容有效公差", "%", 10, 0, 95,
       "计入温度、偏压与批次后的有效容量公差。"),
]
_OP = [
    _field("op_offset_uv", "最大输入失调", "µV", 150, OP, 0, 1e6),
    _field("op_noise_nv_sqrt_hz", "白噪声密度", "nV/√Hz", 8.5, OP, 0, 1e7),
    _field("op_gbw_mhz", "增益带宽 GBW", "MHz", 20, OP, .00001, 1e5),
    _field("op_ib_na", "最大输入偏置电流", "nA", .2, OP, 0, 1e9),
    _field("op_slew_v_us", "压摆率", "V/µs", 10, OP, .00001, 1e6),
    _field("op_input_low_v", "保证输入共模下限", "V", 0, OP, -100, 100),
    _field("op_input_high_v", "保证输入共模上限", "V", 3.3, OP, -100, 100),
    _field("op_output_low_v", "保证输出摆幅下限", "V", .05, OP, -100, 100),
    _field("op_output_high_v", "保证输出摆幅上限", "V", 3.25, OP, -100, 100),
]
_ERROR = [
    _field("tolerance_pct", "电阻初始公差", "%", .1, ERROR, 0, 49),
    _field("tempco_ppm", "电阻温度系数上界", "ppm/K", 25, ERROR, 0, 20000),
    _field("temp_delta", "相对标定温度的最大偏差", "K", 40, ERROR, 0, 1000),
    _field("board_temp_c", "计算热噪声的器件温度", "°C", 55, ERROR, -273, 1500),
    _field("adc_ref_tol_pct", "ADC 参考初始与漂移合计", "%", .05, ERROR, 0, 49),
    _field("adc_offset_lsb", "ADC 失调上界", "LSB", .5, ERROR, 0, 1e4),
]
_PROT = [
    _field("threshold_high", "上限动作值", "", 450, PROTECTION, -1e7, 1e7),
    _field("threshold_low", "下限动作值", "", 30, PROTECTION, -1e7, 1e7),
    _field("hysteresis", "上下限各自的恢复回差", "", 5, PROTECTION, 0, 1e7),
    _field("latency_us", "采样后判定和执行分配", "µs", 10, PROTECTION, 0, 1e9),
]
_DIVIDER = [
    _f("series_count", "每个高侧支路电阻串数", "只", 4, 1, 128),
    _f("r_high", "每只高侧电阻", "Ω", 249000, .01, 1e11),
    _f("r_low", "低侧或反馈电阻", "Ω", 4990, .01, 1e11),
    _f("max_resistor_v", "每只高侧允许工作电压", "V", 200, .001, 1e6),
    _f("max_resistor_w", "每只高侧允许功耗", "W", .15, .00001, 1e5),
]
_SENSOR = [
    _f("sensor_gain_error_pct", "敏感器最大比例误差", "%", .2, 0, 49),
    _f("sensor_offset_uv", "敏感器折算至 ADC 的失调", "µV", 500, 0, 1e6),
    _f("sensor_noise_uv_rms", "敏感器折算至 ADC 的带内噪声", "µVrms", 100, 0, 1e6),
]
_SHUNT = [
    _f("r_shunt_ohm", "分流器阻值", "Ω", .001, 1e-8, 1e3),
    _f("shunt_power_w", "分流器允许耗散", "W", 3, 1e-5, 1e5),
    _f("current_rms_a", "允许连续工况的 RMS 电流", "A", 25, 0, 1e6),
]


def _spec(title, description, kind, fields, overrides, use_op=False):
    unit = UNITS[kind]
    limits = [
        _f("input_min", "输入量程下限", unit, 0, -1e7, 1e7),
        _f("input_max", "输入量程上限", unit, 500, -1e7, 1e7),
    ]
    protection = [{**field, "unit": unit} if not field["unit"] else field for field in _PROT]
    grouped = limits + fields + _ADC + (_OP if use_op else []) + _ERROR + protection
    return dict(title=title, description=description, fields=[
        {**field, "default": overrides.get(field["key"], field["default"])} for field in grouped
    ])


METHODS = {
    "voltage": {
        "divider": _spec("电阻分压", "单端电阻串分压，可选低端偏置与抗混叠电容。", "voltage",
                         _DIVIDER + [_f("offset", "分压低端偏置", "V", 0, -100, 100)],
                         {"filter_r_ohm": 0, "adc_acq_us": 3}),
        "differential": _spec("电阻差分采样", "四臂电阻差分放大，独立叠加比值失配与共模误差。", "voltage",
                              _DIVIDER + _FEEDBACK_CAP + [_f("offset", "输出零点参考", "V", 1.65, -100, 100),
                                                          _f("common_mode_v", "端口固定共模", "V", 0, -1e6, 1e6)],
                              {"input_min": -450, "input_max": 450, "threshold_low": -400,
                               "threshold_high": 400, "r_low": 2490, "cap_nf": 10, "feedback_cap_nf": 10}, True),
        "isolated": _spec("隔离电压采样", "前端分压进入隔离器，次级接收增益与偏置独立设置。", "voltage",
                          _DIVIDER + _SENSOR + [
                              _f("offset", "次级接收零点", "V", 1.65, -100, 100),
                              _f("sensor_gain", "隔离放大器增益", "V/V", 2, .000001, 1e4),
                              _f("sensor_max_v", "隔离输入线性范围 ±", "V", 1, .000001, 1000),
                              _f("gain", "次级接收增益", "V/V", .806451613, .000001, 1e4)],
                          {"r_low": 1780, "filter_r_ohm": 0, "cap_nf": 1}, True),
    },
    "current": {
        "shunt": _spec("分流器非反相采样", "分流器 Kelvin 取样，非反相放大后送 ADC。", "current",
                       _SHUNT + [_f("r_gain", "增益电阻 RG", "Ω", 1000, .01, 1e10),
                                 _f("r_feedback", "反馈电阻 RF", "Ω", 47000, .01, 1e10),
                                 _f("offset", "零点偏置", "V", .1, -100, 100)] + _FEEDBACK_CAP,
                       {"input_min": 0, "input_max": 55, "threshold_low": 3, "threshold_high": 45,
                        "hysteresis": 1, "cap_nf": 10}, True),
        "differential": _spec("分流器差分采样", "双向分流器与独立比值误差的差分接收。", "current",
                              _SHUNT + [_f("r_high", "每个输入电阻", "Ω", 2000, .01, 1e10),
                                        _f("r_low", "每个反馈或参考电阻", "Ω", 82000, .01, 1e10),
                                        _f("common_mode_v", "分流器端固定共模", "V", 0, -1e6, 1e6),
                                        _f("offset", "输出零点参考", "V", 1.65, -100, 100)] + _FEEDBACK_CAP,
                              {"input_min": -35, "input_max": 35, "threshold_low": -30,
                               "threshold_high": 30, "hysteresis": 1, "cap_nf": 10}, True),
        "hall": _spec("霍尔电流传感器", "用数据手册的零电流输出、灵敏度、偏置与噪声建立端口模型。", "current",
                      _SENSOR + [_f("offset", "零电流输出", "V", 1.65, -100, 100),
                                 _f("gain_mv_a", "标称灵敏度", "mV/A", 20, .00001, 1e5),
                                 _f("sensor_range_a", "传感器线性范围 ±", "A", 75, .001, 1e7),
                                 _f("sensor_bandwidth_hz", "模拟敏感器带宽", "Hz", 80000, .01, 1e8)],
                      {"input_min": -50, "input_max": 50, "threshold_low": -45,
                       "threshold_high": 45, "hysteresis": 1, "cap_nf": 10}),
    },
    "temperature": {
        "ntc": _spec("NTC 电阻分压", "NTC 下臂分压，按 B 值曲线计算灵敏度、偏差与自热。", "temperature",
                     [_f("r_ntc_25", "NTC 25 °C 阻值", "Ω", 10000, .01, 1e10),
                      _f("beta_k", "热敏电阻 B 值", "K", 3950, 1, 15000),
                      _f("r_pullup", "上拉电阻", "Ω", 10000, .01, 1e10),
                      _f("ntc_tol_pct", "R25 初始公差", "%", 1, 0, 49),
                      _f("beta_tol_pct", "B 值公差", "%", 1, 0, 49),
                      _f("excitation_tol_pct", "激励电压总公差", "%", .1, 0, 49),
                      _f("dissipation_mw_k", "传感器耗散系数", "mW/K", 2, .001, 1e5)],
                     {"input_min": -20, "input_max": 110, "threshold_low": -10,
                      "threshold_high": 90, "hysteresis": 3, "bandwidth_hz": 15,
                      "sample_rate_hz": 100, "adc_acq_us": 5, "filter_r_ohm": 0}),
        "pt100": _spec("Pt100 恒流采样", "恒流铂电阻模型，覆盖二、三、四线接法及剩余引线误差。", "temperature",
                       [_f("rtd_r0", "0 °C 标称阻值", "Ω", 100, .01, 1e6),
                        _f("excitation_ma", "恒流激励", "mA", 1, .0001, 500),
                        _f("excitation_tol_pct", "激励电流总公差", "%", .1, 0, 49),
                        _f("gain", "读出增益", "V/V", 10, .000001, 1e4),
                        _f("offset", "附加输出偏置", "V", 0, -100, 100),
                        _f("wire_count", "引线种类", "线", 4, 2, 4),
                        _f("lead_ohm", "单根引线电阻", "Ω", .2, 0, 1e4),
                        _f("lead_mismatch_ohm", "三线补偿后残余", "Ω", .05, 0, 1e4),
                        _f("rtd_tolerance_c", "传感器温度误差分配", "°C", .5, 0, 200),
                        _f("dissipation_mw_k", "传感器耗散系数", "mW/K", 2, .001, 1e5)],
                       {"input_min": -30, "input_max": 150, "threshold_low": -20,
                        "threshold_high": 125, "hysteresis": 3, "bandwidth_hz": 15,
                        "sample_rate_hz": 100, "adc_acq_us": 5}, True),
        "linear": _spec("线性温度传感器", "根据线性传感器的零点、斜率和原厂温度精度计算。", "temperature",
                        _SENSOR + [_f("offset", "0 °C 输出基值", "V", .5, -100, 100),
                                   _f("gain_mv_c", "标称灵敏度", "mV/°C", 10, -1e5, 1e5),
                                   _f("sensor_error_c", "数据手册温度误差上界", "°C", 1, 0, 200),
                                   _f("sensor_bandwidth_hz", "模拟敏感器带宽", "Hz", 1000, .01, 1e8)],
                        {"input_min": -30, "input_max": 120, "threshold_low": -20,
                         "threshold_high": 100, "hysteresis": 3, "bandwidth_hz": 15,
                         "sample_rate_hz": 100, "adc_acq_us": 5}),
    },
}


METHODS["voltage"]["insulation"] = {
    "title": "对地绝缘阻抗 · 双状态测试",
    "description": "依次在浮置直流母线的正、负极接入已知 PE 测试支路，测量两状态下同一 DC+ 对 PE 电压。",
    "fields": [
        _f("iso_bus_v", "测试母线电压 DC+ 对 DC−", "V", 420, 1, 2000),
        _f("iso_positive_kohm", "预期 DC+ 对 PE 绝缘阻值", "kΩ", 2000, .001, 1e9, "用于预测两状态读数。"),
        _f("iso_negative_kohm", "预期 DC− 对 PE 绝缘阻值", "kΩ", 1000, .001, 1e9),
        _f("iso_test_plus_kohm", "DC+ 测试电阻 RT+", "kΩ", 1000, 1, 1e7),
        _f("iso_test_minus_kohm", "DC− 测试电阻 RT−", "kΩ", 1000, 1, 1e7),
        _f("iso_cap_nf", "两极对 PE 合计电容上界", "nF", 50, 0, 1e6),
        _f("iso_wait_ms", "每状态稳定时间", "ms", 500, 0, 1e6),
        _f("iso_use_readback", "读数来源 0=预测 / 1=录入", "", 0, 0, 1),
        _f("iso_read_plus_v", "正极支路接入时 DC+ 对 PE", "V", 168, 0, 2000),
        _f("iso_read_minus_v", "负极支路接入时 DC+ 对 PE", "V", 336, 0, 2000),
        _field("iso_read_error_v", "折算到 DC+ 的读数误差上界", "V", .1, ERROR, 0, 100),
        _field("iso_test_tol_pct", "测试电阻有效公差", "%", .5, ERROR, 0, 49),
        _field("iso_sense_gain", "DC+ 对 PE 测量增益", "V/V", .0025, ADC, .0000001, 10,
               "读数以一次侧电压录入。误差上界含测量链增益和失调。"),
        *[field for field in _ADC if field["key"] in ("adc_ref_v", "adc_bits")],
        _field("iso_limit_kohm", "等效绝缘最低设计值", "kΩ", 500, PROTECTION, .001, 1e9,
               "示例工程判据，应用时填写项目门槛。"),
    ],
}
METHODS["voltage"]["pe"] = {
    "title": "交流侧 PE 检测 · 低压注入",
    "description": "用隔离低压源与串联限流电阻观测 PE 回路。独立参考端接安装侧 PE，测量端接设备 PE。",
    "fields": [
        _f("pe_source_v", "隔离测试激励", "V", 3.0, .01, 60),
        _f("pe_test_ohm", "激励串联限流电阻", "Ω", 1000, 1, 1e8),
        _f("pe_path_ohm", "受检 PE 回路阻值", "Ω", 1, 0, 1e9),
        _field("pe_filter_nf", "观测节点等效滤波电容", "nF", 100, ADC, 0, 1e8),
        _field("pe_alert_ohm", "PE 回路预警阻值", "Ω", 50, PROTECTION, .001, 1e8,
               "示例工程判据，包含参考回路和安装阻抗。"),
        _field("pe_exc_tol_pct", "激励电压公差", "%", .5, ERROR, 0, 49),
        _field("pe_res_tol_pct", "限流电阻公差", "%", 1, ERROR, 0, 49),
        _field("pe_read_error_mv", "ADC 端偏置与噪声上界", "mV", 2, ERROR, 0, 1000),
        *[field for field in _ADC if field["key"] in ("adc_ref_v", "adc_bits")],
    ],
}
METHODS["current"]["residual"] = _spec(
    "漏电流采样 · 剩余电流传感器", "全部有源导体共穿同一孔，PE 在孔外。按交流 RMS 和直流分量计算采样及告警。", "current",
    _SENSOR + [_f("offset", "零电流输出", "V", 1.65, -100, 100),
               _f("gain_mv_a", "标称灵敏度", "mV/A", 2000, .00001, 1e5),
               _f("sensor_range_a", "传感器线性范围 ±", "A", .5, .001, 1e7),
               _f("sensor_bandwidth_hz", "传感器有效带宽", "Hz", 1000, .01, 1e8),
               _f("residual_dc_enabled", "直流测量能力 0=无 / 1=有", "", 1, 0, 1),
               _f("residual_line_hz", "交流剩余电流频率", "Hz", 50, .1, 1e6),
               _f("residual_ac_rms_a", "待测交流剩余电流 RMS", "A", .03, 0, 1e5),
               _f("residual_dc_a", "待测直流剩余电流", "A", .005, -1e5, 1e5),
               _field("residual_ac_limit_a", "交流 RMS 告警值", "A", .1, PROTECTION, .00001, 1e5),
               _field("residual_dc_limit_a", "直流幅值告警值", "A", .03, PROTECTION, .00001, 1e5)],
    {"input_min": -.5, "input_max": .5, "threshold_low": -.3,
     "threshold_high": .3, "hysteresis": .015, "cap_nf": 10})

for _kind, _label, _rms, _allowed, _overrides in (
        ("voltage", "逆变电压", 230, 1, {}),
        ("current", "逆变电感电流", 26.1, .3,
         {"input_min": -55, "input_max": 55, "r_low": 47000, "threshold_low": -50, "threshold_high": 50}),
):
    _base = METHODS[_kind]["differential"]
    METHODS[_kind]["dc_component"] = {
        "title": _label + "直流分量 · 同步平均",
        "description": "差分前端按全波形选量程，ADC 样本按标称线频整数周期平均，核对频偏残留与直流误差。",
        "fields": [{**field, "default": _overrides.get(field["key"], field["default"])}
                   for field in _base["fields"]] + [
            _f("dc_line_hz", "标称基波频率", "Hz", 50, .1, 1e6),
            _f("dc_line_tol_hz", "基波频率误差上界", "Hz", .5, 0, 1e6),
            _f("dc_window_cycles", "平均窗口的标称周期数", "周期", 5, 1, 100),
            _f("dc_fundamental_rms", "基波 RMS", UNITS[_kind], _rms, 0, 1e6),
            _field("dc_limit_abs", "允许直流分量的幅值", UNITS[_kind], _allowed, PROTECTION, .00001, 1e6),
        ],
    }


def default_values(kind, method):
    """Return a fresh dictionary suitable for editing or project serialization."""
    return {field["key"]: field["default"] for field in METHODS[kind][method]["fields"]}


def _validated(spec, values, kind):
    parsed = {}
    for field in spec["fields"]:
        key = field["key"]
        try:
            raw = values.get(key, field["default"])
            if isinstance(raw, bool):
                raise ValueError
            number = float(raw)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f'{field["label"]}需要有效数值') from None
        if not isfinite(number) or not field["min"] <= number <= field["max"]:
            raise ValueError(f'{field["label"]}应在 {field["min"]:g} 到 {field["max"]:g} {field["unit"]}内')
        if key == "feedback_cap_nf" and 0 < number < 1e-6:
            raise ValueError("反馈电容最小有效取值为 1 fF，填 0 表示不装。")
        if key in ("series_count", "wire_count", "adc_bits", "iso_use_readback", "residual_dc_enabled", "dc_window_cycles"):
            if not number.is_integer():
                raise ValueError(f'{field["label"]}需要整数')
            number = int(number)
        parsed[key] = number
    if "input_min" not in parsed:
        return parsed
    if parsed["input_min"] >= parsed["input_max"]:
        raise ValueError("输入量程下限应小于上限")
    if parsed["tolerance_pct"] / 100 + parsed["tempco_ppm"] * parsed["temp_delta"] * 1e-6 >= .5:
        raise ValueError("电阻初始公差与温漂的合计应低于 50%")
    if "op_gbw_mhz" in parsed:
        for k in ("input", "output"):
            if parsed[f"op_{k}_low_v"] >= parsed[f"op_{k}_high_v"]:
                raise ValueError("运放输入或输出的下限应小于其上限")
    if kind == "temperature" and not -200 <= parsed["input_min"] < parsed["input_max"] <= 850:
        raise ValueError("温度量程应在 −200 °C 到 850 °C 内")
    return parsed


def _m(matches, label, value, unit="", note="", group="signal"):
    matches.append(dict(label=label, value=value, unit=unit, note=note, group=group))


def _check(checks, label, good, detail, group="signal", state=None):
    checks.append(dict(label=label, state=state or ("pass" if good else "fail"),
                       detail=detail, group=group))


def _component(ref, value, note):
    return dict(ref=ref, value=value, note=note)


def _section(title, text):
    return dict(title=title, text=text)


def _num(value):
    return f"{value:.6g}"


def _pair(lo, hi):
    return f"{_num(lo)} ~ {_num(hi)}"


def _ohm(value):
    if value >= 1e6:
        return f"{_num(value / 1e6)} MΩ"
    if value >= 1e3:
        return f"{_num(value / 1e3)} kΩ"
    if 0 < value < 1:
        return f"{_num(value * 1e3)} mΩ"
    return f"{_num(value)} Ω"


def _cap(value):
    return f"{_num(value)} nF"


def _parallel(a, b):
    return a * b / (a + b)


def _grid(lo, hi, n):
    return [lo + (hi - lo) * i / n for i in range(n + 1)]


def _resistor_tol(v):
    return v["tolerance_pct"] / 100 + v["tempco_ppm"] * v["temp_delta"] * 1e-6


def _op_error(v, ng, r_bias):
    if "op_offset_uv" not in v:
        return 0.0
    return ng * (v["op_offset_uv"] * 1e-6 + v["op_ib_na"] * 1e-9 * r_bias)


@dataclass
class _Network:
    nominal: Callable[[float], float]
    limits: Callable[[float], tuple[float, float]]
    components: list
    derivation: list
    filter_r: float
    adc_source_r: float
    johnson_r: float
    ng: float = 1.0
    input_cm: Callable[[float], float] | None = None
    sensor_white_uv: float = 0.0
    sensor_bandwidth_hz: float = 0.0
    extras: Callable | None = None
    feedback_ohm: float = 0.0
    feedback_input_noise_r: float = 0.0
    noninverting: bool = False


def _divider(v, isolated):
    rs, rl = v["r_high"], v["r_low"]
    n = v["series_count"]
    rh = n * rs
    k = rl / (rh + rl)
    rth = _parallel(rh, rl)
    tol = _resistor_tol(v)
    ref = 0.0 if isolated else v["offset"]
    transfer_gain = v["sensor_gain"] * v["gain"] if isolated else 1.0
    k0 = rl * (1 - tol) / (rh * (1 + tol) + rl * (1 - tol))
    k1 = rl * (1 + tol) / (rh * (1 - tol) + rl * (1 + tol))
    ng = max(v.get("gain", 1.0), 1.0)
    op_error = _op_error(v, ng, v["filter_r_ohm"])
    sensor_error = v.get("sensor_gain_error_pct", 0.0) / 100
    offset_error = v.get("sensor_offset_uv", 0.0) * 1e-6 + op_error

    def nominal(x):
        return v["offset"] + k * (x - ref) * transfer_gain

    def limits(x):
        steps = [(x - ref) * ratio * transfer_gain * gain for ratio, gain in
                 product((k0, k1), (1 - sensor_error, 1 + sensor_error))]
        return v["offset"] + min(steps) - offset_error, v["offset"] + max(steps) + offset_error

    def extras(metrics, checks):
        applied = max(abs(v["input_min"] - ref), abs(v["input_max"] - ref))
        i_peak = applied / ((rh + rl) * (1 - tol))
        high = rs * (1 + tol)
        others = ((n - 1) * rs + rl) * (1 - tol)
        segment_voltage = applied * high / (high + others)
        segment_power = i_peak ** 2 * high
        _m(metrics, "分压系数", k, "V/V", f"标称 R_H={_ohm(rh)}，R_L={_ohm(rl)}")
        _m(metrics, "最大分压链电流", 1000 * i_peak, "mA", "输入与低端参考的最大压差", "components")
        _m(metrics, "单只高侧电阻最大端电压", segment_voltage, "V", "单只高角点，其余低角点", "components")
        _m(metrics, "单只高侧电阻最大耗散上界", segment_power, "W", "最大串流乘单只最大阻值所得保守界", "components")
        _m(metrics, "低侧电阻最大耗散上界", i_peak ** 2 * rl * (1 + tol), "W",
           "低侧电阻额定值随实际器件核对", "components")
        _check(checks, "高侧串联器件应力",
               segment_voltage <= v["max_resistor_v"] and segment_power <= v["max_resistor_w"],
               f"单只 {_num(segment_voltage)} V、{_num(segment_power)} W。允许 "
               f"{_num(v['max_resistor_v'])} V、{_num(v['max_resistor_w'])} W。", group="components")
        if isolated:
            v_peak = applied * k1
            _check(checks, "隔离器输入范围", v_peak <= v["sensor_max_v"],
                   f"最坏线性输入 ±{_num(v_peak)} V，允许幅值 {_num(v['sensor_max_v'])} V。")
            _check(checks, "隔离与共模瞬态", False,
                   "在器件与装配方案中确认工作电压、CMTI、绝缘等级、爬电距离和隔离电源。",
                   group="components", state="info")

    comp = [_component("RH", f"{n} × {_ohm(rs)}", "高压分压串"),
            _component("RL", _ohm(rl), "低侧分压电阻"),
            _component("CF", _cap(v["cap_nf"]), "隔离器前端" if isolated else "ADC 节点并联")]
    if isolated:
        comp += [_component("UISO", f'{v["sensor_gain"]:g} × {v["gain"]:g}', "隔离与接收传递增益")]
    if v["filter_r_ohm"] > 0:
        comp += [_component("RFILT", _ohm(v["filter_r_ohm"]), "输出串联")]
    steps = [_section("分压与负载",
                      "R_H = N × R_H,单只，k = R_L/(R_H + R_L)，R_th = R_H ∥ R_L。"
                      + ("V_ADC = V_offset + A_iso A_rx k V_in。" if isolated else
                         "V_ADC = V_bias + k (V_in − V_bias)。参考点按低阻驱动。")),
             _section("电阻串器件应力",
                      "单只最大电压用该只电阻取大、其他高侧及低侧电阻取小求得。"
                      "耗散上界用串电流的最坏值平方乘单只最大阻值。板级冲击与爬电距离需另测。")]
    if isolated:
        steps.append(_section("隔离器动态边界", "主滤波设在隔离输入端。次级 RC 的采样建立按给定串阻筛查，实际接收器与隔离器带宽需回填。"))
    return _Network(nominal, limits, comp, steps,
                    (rth if isolated else rth + v["filter_r_ohm"]),
                    v["filter_r_ohm"] if isolated else rth + v["filter_r_ohm"],
                    transfer_gain ** 2 * rth + v["filter_r_ohm"], ng,
                    sensor_white_uv=v.get("sensor_noise_uv_rms", 0), extras=extras)


def _differential(v, current):
    n = 1 if current else v["series_count"]
    rh, rl = n * v["r_high"], v["r_low"]
    a = rl / rh
    tol = _resistor_tol(v)
    rth = _parallel(rh, rl)
    cm = v["common_mode_v"]
    ref = v["offset"]
    shunt = v.get("r_shunt_ohm", 1.0)
    factors = (1 - tol, 1 + tol)
    ratios = tuple(a * num / den for num, den in product(factors, repeat=2))
    points = tuple(product(ratios, ratios, factors if current else (1.0,)))
    bias = _op_error(v, 1 + max(ratios), 2 * rth * (1 + tol))

    def nominal(x):
        return ref + a * x * shunt

    def node(x, gain=a, shunt_factor=1.0):
        vp = cm + x * shunt * shunt_factor / 2
        return (gain * vp + ref) / (1 + gain)

    def limits(x):
        def full(kp, km, factor):
            vm = cm - x * shunt * factor / 2
            return (1 + km) * node(x, kp, factor) - km * vm
        corners = [full(kp, km, factor) for kp, km, factor in points]
        return min(corners) - bias, max(corners) + bias

    def extras(metrics, checks):
        _m(metrics, "标称差分增益", a, "V/V")
        _m(metrics, "反馈抵消前固定共模", cm, "V", "随实际网制与位置回填")
        cm_values = [node(x, kp, factor) for x in (v["input_min"], v["input_max"])
                     for kp, _, factor in points]
        _check(checks, "运放输入共模",
               min(cm_values) >= v["op_input_low_v"] and max(cm_values) <= v["op_input_high_v"],
               f"输入节点估计 {_pair(min(cm_values), max(cm_values))} V。"
               f"设定保证范围 {_pair(v['op_input_low_v'], v['op_input_high_v'])} V。")
        if current:
            _shunt_extras(v, metrics, checks)
        else:
            whole = max(abs(cm + sign * x / 2 - node(x, a2))
                        for sign, x, a2 in product((-1, 1), (v["input_min"], v["input_max"]), ratios))
            segment_v = whole * (1 + tol) / ((1 + tol) + (n - 1) * (1 - tol))
            peak_i = whole / (rh * (1 - tol))
            segment_w = peak_i ** 2 * v["r_high"] * (1 + tol)
            _m(metrics, "单只高侧电阻最大端电压", segment_v, "V", "两条差分输入臂均参与计算", "components")
            _m(metrics, "单只高侧电阻最大耗散上界", segment_w, "W", "", "components")
            _check(checks, "高侧串联器件应力",
                   segment_v <= v["max_resistor_v"] and segment_w <= v["max_resistor_w"],
                   f"单只 {_num(segment_v)} V、{_num(segment_w)} W。", group="components")

    high_txt = _ohm(v["r_high"]) if n == 1 else f"{n} × {_ohm(v['r_high'])}"
    comp = [_component("RH+", high_txt, "同相输入串联"),
            _component("RH−", high_txt, "反相输入串联"),
            _component("RL+", _ohm(rl), "同相端到偏置参考"),
            _component("RF", _ohm(rl), "反相反馈")]
    if v["feedback_cap_nf"]:
        comp.extend((_component("CFB", _cap(v["feedback_cap_nf"]), "并联 RF"),
                     _component("CR", _cap(v["feedback_cap_nf"]), "并联 RL+，与 CFB 匹配")))
    if current:
        comp.insert(0, _component("RSH", _ohm(shunt), "Kelvin 取样"))
    comp.extend([_component("CF", _cap(v["cap_nf"]), "ADC 节点"),
                 _component("RFILT", _ohm(v["filter_r_ohm"]), "串联滤波")])
    derivation = [_section("四臂增益与偏置",
                           "k+ = R_L+/R_H+，k− = R_F/R_H−。V+ = (k+ × V端+ + V_ref)/(1+k+)。"
                           "V_ADC = (1+k−) × V+ − k− × V端−。匹配时 V_ADC = V_ref + k (V端+−V端−)。"
                           + ("分流器压差为 I × R_SH。" if current else "")),
                  _section("差分容差", "独立枚举两臂电阻比值和分流器公差。两端同相电压在支路失配时转成输出误差。"
                           "共模按固定工况处理，实际开关节点的全周期共模应另外扫描。")]
    noise_r = 2 * rth * (1 + a) ** 2 + v["filter_r_ohm"]
    return _Network(nominal, limits, comp, derivation, v["filter_r_ohm"], v["filter_r_ohm"],
                    noise_r, 1 + a, extras=extras, feedback_ohm=rl)


def _shunt_extras(v, metrics, checks):
    rs, i_rms = v["r_shunt_ohm"], v["current_rms_a"]
    lim = max(abs(v["input_min"]), abs(v["input_max"]))
    rs_hot = rs * (1 + _resistor_tol(v))
    power = i_rms ** 2 * rs_hot
    _m(metrics, "分流器最坏连续耗散", power, "W", "按 RMS 电流与最大热态阻值", "components")
    _m(metrics, "分流器最大压差幅值", lim * rs_hot, "V", "按量程峰值", "components")
    _check(checks, "分流器连续功耗", power <= v["shunt_power_w"],
           f"上界 {_num(power)} W，允许 {_num(v['shunt_power_w'])} W。短路脉冲另按能量曲线检验。",
           group="components")
    if i_rms > lim:
        _check(checks, "分流器 RMS 工况", False, "填写的 RMS 大于量程峰值。功耗仍按给定 RMS 计算。",
               group="components", state="warn")


def _shunt(v):
    rg, rf, rs = v["r_gain"], v["r_feedback"], v["r_shunt_ohm"]
    gain = 1 + rf / rg
    ref = v["offset"]
    tol = _resistor_tol(v)
    lower = (1 + rf * (1 - tol) / (rg * (1 + tol))) * rs * (1 - tol)
    upper = (1 + rf * (1 + tol) / (rg * (1 - tol))) * rs * (1 + tol)
    bias = _op_error(v, upper / (rs * (1 - tol)), (rs + _parallel(rg, rf)) * (1 + tol))

    def nominal(i):
        return ref + i * gain * rs

    def limits(i):
        return ref + min(i * lower, i * upper) - bias, ref + max(i * lower, i * upper) + bias

    def extras(metrics, checks):
        _m(metrics, "非反相增益", gain, "V/V")
        _shunt_extras(v, metrics, checks)
        if v["input_min"] < 0:
            _check(checks, "双向非反相输入", False,
                   "该方案以低阻偏置为分流器测量参考。若分流器实际接 0 V，需真实电平移位或采用差分输入。",
                   state="warn")

    comp = [_component("RSH", _ohm(rs), "分流器 Kelvin 节点"),
            _component("RG", _ohm(rg), "负输入到参考点"),
            _component("RF", _ohm(rf), "输出反馈"),
            _component("RFILT", _ohm(v["filter_r_ohm"]), "输出隔离"),
            _component("CF", _cap(v["cap_nf"]), "ADC 端")]
    if v["feedback_cap_nf"]:
        comp.insert(3, _component("CFB", _cap(v["feedback_cap_nf"]), "并联 RF"))
    steps = [_section("非反相读出", "V_ADC = V_ref + (1+R_F/R_G) I R_SH。参考源视为低阻，非反相输入和分流器参考须能实现给定偏置。"),
             _section("分流器功率", "P_SH = I_RMS² R_SH,max。用实际持续 RMS 估算热耗，用量程峰值检查压差，短路另核脉冲能量和跨幅。")]
    return _Network(nominal, limits, comp, steps, v["filter_r_ohm"], v["filter_r_ohm"],
                    (rs + _parallel(rg, rf)) * gain ** 2 + v["filter_r_ohm"], gain,
                    input_cm=lambda x: ref + x * rs, extras=extras, feedback_ohm=rf,
                    feedback_input_noise_r=rs, noninverting=True)


def _linear(v, current):
    gain = v["gain_mv_a" if current else "gain_mv_c"] * .001
    if not gain:
        raise ValueError("传感器灵敏度不可为零")
    v0 = v["offset"]
    g_error = v["sensor_gain_error_pct"] / 100
    offset_error = v["sensor_offset_uv"] * 1e-6 + abs(gain) * v.get("sensor_error_c", 0)

    def nominal(x):
        return v0 + gain * x

    def limits(x):
        delta = abs(x * gain) * g_error + offset_error
        return nominal(x) - delta, nominal(x) + delta

    def extras(metrics, checks):
        _m(metrics, "传感器标称零点", v0, "V")
        if current:
            expected = max(abs(v["input_min"]), abs(v["input_max"]))
            _check(checks, "霍尔磁路线性量程", expected <= v["sensor_range_a"],
                   f"需求幅值 {_num(expected)} A，允许 {_num(v['sensor_range_a'])} A。")

    return _Network(nominal, limits,
                    [_component("UHALL" if current else "UTEMP", f"{gain * 1000:g} mV/{'A' if current else '°C'}",
                                "标称有源输出"),
                     _component("RFILT", _ohm(v["filter_r_ohm"]), "外接 RC"),
                     _component("CF", _cap(v["cap_nf"]), "ADC 端")],
                    [_section("有源传感器传递", "V_ADC = V_zero + S × x。按给定增益公差、输出失调及传感器精度求未校准包络。"
                              "传感器带宽按一阶近似，原厂比例供电型零点与斜率变化应计入参数。")],
                    v["filter_r_ohm"], v["filter_r_ohm"], v["filter_r_ohm"],
                    sensor_white_uv=v["sensor_noise_uv_rms"], sensor_bandwidth_hz=v["sensor_bandwidth_hz"],
                    extras=extras)


def _residual(v):
    net = _linear(v, True)
    dc_supported = bool(v["residual_dc_enabled"])
    frequency = v["residual_line_hz"]
    measured_ac = v["residual_ac_rms_a"]
    measured_dc = v["residual_dc_a"]
    input_peak = sqrt(2) * measured_ac
    sensor_range = v["sensor_range_a"]
    loss_factor = 1 / hypot(1, frequency / net.sensor_bandwidth_hz)
    if v["filter_r_ohm"] and v["cap_nf"]:
        loss_factor /= hypot(1, 2 * pi * frequency * v["filter_r_ohm"] * v["cap_nf"] * 1e-9)

    def extras(metrics, checks):
        _m(metrics, "剩余电流传感器零点", v["offset"], "V")
        _m(metrics, "交流剩余电流 RMS", measured_ac, "A")
        _m(metrics, "直流剩余电流", measured_dc, "A", "给定被测工况")
        _m(metrics, "交流分量合成幅值响应", 100 * loss_factor, "%", "传感器带宽与外接 RC 的单极点串联。")
        _m(metrics, "ADC 端交流分量 RMS", 1e-3 * v["gain_mv_a"] * measured_ac * loss_factor, "V")
        _m(metrics, "ADC 端相对零点的直流分量",
           measured_dc * v["gain_mv_a"] * 1e-3 if dc_supported else "传感器无法测量", "V")
        _check(checks, "所选传感器的直流测量能力", dc_supported,
               "选择具有平滑直流响应的剩余电流传感器，供电和输出范围按器件资料核对。")
        _check(checks, "正负峰值与剩余电流量程",
               max(-sensor_range, v["input_min"]) <= measured_dc - input_peak
               and measured_dc + input_peak <= min(sensor_range, v["input_max"]),
               f"测量工况峰值区间 {_pair(measured_dc-input_peak, measured_dc+input_peak)} A，磁路线性幅值 {sensor_range:g} A。")
        _check(checks, "剩余电流频率低于 Nyquist", frequency < v["sample_rate_hz"] / 2,
               f"测试频率 {frequency:g} Hz，每通道采样率 {v['sample_rate_hz']:g} Hz。")
        _check(checks, "交流 RMS 告警", measured_ac < v["residual_ac_limit_a"],
               f"给定 {measured_ac:g} A RMS，达到 {v['residual_ac_limit_a']:g} A RMS 时告警。", group="protection")
        _check(checks, "直流分量告警", abs(measured_dc) < v["residual_dc_limit_a"],
               f"直流幅值 {abs(measured_dc):g} A，达到 {v['residual_dc_limit_a']:g} A 时告警。"
               + ("" if dc_supported else "当前传感器缺少直流测量能力。"),
               group="protection", state=None if dc_supported else "warn")

    net.components[0] = _component("RCM1", f"{v['gain_mv_a']:g} mV/A",
                                  "剩余电流传感器，有源导体共孔，PE 在孔外。")
    net.derivation.extend([
        _section("剩余电流与读数", "有源导体在同一参考方向求和 IΣ=ΣI_k。PE 从孔外走线。"
                 "V_ADC=V_zero+S·IΣ。单一正弦分量峰值为 √2·I_AC,rms，叠加给定平滑直流分量得到正负峰值。"
                 "带内传递使用给定灵敏度，有效 AC+DC 响应由所选传感器声明。"
                 "参考 https://www.bender-in.com/fileadmin/content/Products/m/e/MRCDB300-series_D00343_M_XXEN.pdf"),
        _section("两种告警的判据", "先按标称零点和灵敏度换算样本。直流由窗口均值得到，交流 RMS 在扣除均值后计算。"
                 "两类告警值是项目输入，输入工况分别同告警值比较。故障阶跃、切断路径与动作时间需联调。"),
    ])
    net.extras = extras
    return net


def ntc_resistance(temp_c, r_25, beta):
    return r_25 * exp(beta * (1 / (temp_c + 273.15) - 1 / 298.15))


def _ntc(v):
    rp = v["r_pullup"]
    supply = v["supply_v"]
    r25, beta = v["r_ntc_25"], v["beta_k"]
    tol = _resistor_tol(v)
    fsys = v["excitation_tol_pct"] / 100
    nd = v["ntc_tol_pct"] / 100
    bd = v["beta_tol_pct"] / 100
    corners = tuple(product((1 - nd, 1 + nd), (1 - bd, 1 + bd),
                            (1 - tol, 1 + tol), (1 - fsys, 1 + fsys)))

    def nominal(t):
        r = ntc_resistance(t, r25, beta)
        return supply * r / (r + rp)

    def limits(t):
        out = []
        for tr, tb, tp, ts in corners:
            r = ntc_resistance(t, r25 * tr, beta * tb)
            out.append(supply * ts * r / (r + rp * tp))
        return min(out), max(out)

    def extras(metrics, checks):
        rs = sorted(ntc_resistance(t, r25, beta) for t in (v["input_min"], v["input_max"]))
        hot_r = min(max(rp, rs[0]), rs[1])
        p = (supply / (rp + hot_r)) ** 2 * hot_r
        _m(metrics, "传感器范围内最大名义耗散", p * 1000, "mW",
           "功率极值在 R_NTC = R_PU 或量程端点", "components")
        _m(metrics, "名义自热上升筛查", p * 1000 / v["dissipation_mw_k"], "°C",
           "与接触方式、介质和位置有关，单独加到应用误差表", "tolerance")
        _m(metrics, "NTC 量程电阻", _pair(*rs), "Ω", "", "components")

    rth = _parallel(rp, ntc_resistance(v["input_min"], r25, beta))
    return _Network(nominal, limits,
                    [_component("RPU", _ohm(rp), "上拉到激励"),
                     _component("RNTC", f"{_ohm(r25)} @ 25 °C", f"B={beta:g} K"),
                     _component("RFILT", _ohm(v["filter_r_ohm"]), "ADC 串阻"),
                     _component("CF", _cap(v["cap_nf"]), "ADC 端")],
                    [_section("NTC 阻温关系", "R(T) = R25 exp[B (1/T_K − 1/298.15)]。T_K = T_°C + 273.15。ADC 节点 V = V_exc R/(R_PU+R)。"),
                     _section("容差与自热", "独立枚举 R25、B、上拉电阻和激励边界。"
                              "耗散筛查采用 I²R/耗散系数，温漂及接触热阻要在真实安装状态确认。"
                              "若激励与 ADC 使用同一参考，表内独立误差属于保守估算。")],
                    rth + v["filter_r_ohm"], rth + v["filter_r_ohm"], rth + v["filter_r_ohm"], extras=extras)


def platinum_resistance(temp_c, r0=100.0):
    """Callendar–Van Dusen, IEC 60751 nominal platinum coefficients."""
    t = temp_c
    negative = -4.183e-12 * t ** 3 * (t - 100) if t < 0 else 0.0
    return r0 * (1 + 3.9083e-3 * t - 5.775e-7 * t ** 2 + negative)


def _pt100(v):
    gain, exc, r0 = v["gain"], v["excitation_ma"] / 1000, v["rtd_r0"]
    temp_err = v["rtd_tolerance_c"]
    if v["input_min"] - temp_err < -200 or v["input_max"] + temp_err > 850:
        raise ValueError("Pt100 量程叠加器件误差后应处于 −200 °C 到 850 °C")
    lead, residual = v["lead_ohm"], v["lead_mismatch_ohm"]
    nominal_lead = 2 * lead if v["wire_count"] == 2 else 0.0
    drift = v["excitation_tol_pct"] / 100
    tol = _resistor_tol(v)
    gain_factors = ((1 - tol) / (1 + tol), (1 + tol) / (1 - tol))
    lead_err = residual if v["wire_count"] == 3 else 0.0
    buff_error = _op_error(v, max(1.0, gain) * gain_factors[1],
                          platinum_resistance(v["input_max"], r0) + 2 * lead)

    def nominal(t):
        return v["offset"] + gain * exc * (platinum_resistance(t, r0) + nominal_lead)

    def limits(t):
        vals = [gain * gf * exc * ef * (platinum_resistance(t + tf, r0) + nominal_lead + lf)
                for gf, ef, tf, lf in product(gain_factors, (1 - drift, 1 + drift),
                                              (-temp_err, temp_err), (-lead_err, lead_err))]
        return v["offset"] + min(vals) - buff_error, v["offset"] + max(vals) + buff_error

    def extras(metrics, checks):
        rmax = platinum_resistance(v["input_max"] + temp_err, r0)
        p = 1000 * ((1 + drift) * exc) ** 2 * rmax
        _m(metrics, "Pt100 激励热耗上界", p, "mW", "", "components")
        _m(metrics, "Pt100 自热分配", p / v["dissipation_mw_k"], "°C",
           "动态与温度准确度另结合安装条件确认", "tolerance")
        _m(metrics, "引线误差引入电阻", nominal_lead if v["wire_count"] == 2 else lead_err, "Ω",
           "两线为固定总阻值，三线为剩余不匹配，四线理想消除", "tolerance")
        _check(checks, "恒流源余量与引线补偿", False,
               "校核恒流源压差、线电阻、共模、近端引线配对及滤波。", group="components", state="info")

    return _Network(nominal, limits,
                    [_component("RRTD", f"{_ohm(r0)} @ 0 °C", "IEC 60751 名义铂电阻"),
                     _component("IEXC", f'{v["excitation_ma"]:g} mA', "恒流激励"),
                     _component("RLEAD", _ohm(lead), f'{v["wire_count"]} 线'),
                     _component("RFILT", _ohm(v["filter_r_ohm"]), "缓冲器后外接 RC"),
                     _component("CF", _cap(v["cap_nf"]), "ADC 端")],
                    [_section("Callendar–Van Dusen",
                              "R(T) = R0 (1 + A T + B T² + C T³(T−100))。"
                              "T ≥ 0 °C 时 C 项置零。A=3.9083×10⁻³，B=−5.775×10⁻⁷，C=−4.183×10⁻¹²。"
                              "原理参考 https://www.ti.com/lit/an/sbaa275a/sbaa275a.pdf"),
                     _section("激励与引线", "V_ADC = V_offset + G I_exc (R(T)+R_lead,残差)。"
                              "两线加两段引线阻值，三线按剩余不匹配建模，四线按理想高阻 Kelvin 读出。")],
                    v["filter_r_ohm"], v["filter_r_ohm"],
                    platinum_resistance(v["input_max"], r0) * gain ** 2 + v["filter_r_ohm"],
                    max(1, gain), input_cm=lambda t: exc * (platinum_resistance(t, r0) + nominal_lead),
                    extras=extras)


def _make_network(kind, method, v):
    makers = {"divider": lambda p: _divider(p, False),
              "isolated": lambda p: _divider(p, True),
              "differential": lambda p: _differential(p, kind == "current"),
              "dc_component": lambda p: _differential(p, kind == "current"),
              "shunt": _shunt, "hall": lambda p: _linear(p, True),
              "residual": _residual,
              "ntc": _ntc, "pt100": _pt100, "linear": lambda p: _linear(p, False)}
    return makers[method](v)


def _mean_response(frequency, sample_rate, samples):
    alias = abs(frequency / sample_rate - round(frequency / sample_rate))
    if alias == 0:
        return 1.0
    return min(1.0, abs(sin(pi * samples * alias)) / (samples * sin(pi * alias)))


def _dc_window(v, kind, frontend_error, metrics, checks):
    freq, uncertainty = v["dc_line_hz"], v["dc_line_tol_hz"]
    fs, cycles = v["sample_rate_hz"], v["dc_window_cycles"]
    count = max(1, round(cycles * fs / freq))
    fundamental_peak = sqrt(2) * v["dc_fundamental_rms"]
    actual_min, actual_max = freq - uncertainty, freq + uncertainty
    valid = 0 < actual_min <= actual_max < fs / 2 and count >= 3
    if valid:
        phase_deviation = pi * max(abs(count * actual_min / fs - cycles), abs(count * actual_max / fs - cycles))
        numerator_bound = sin(min(phase_deviation, pi / 2))
        max_fraction = min(1.0, numerator_bound / (count * sin(pi * actual_min / fs)))
    else:
        max_fraction = 1.0
    window_ms = count / fs * 1000
    dc_limit = v["dc_limit_abs"]
    ac_residual = fundamental_peak * max_fraction
    error_bound = frontend_error + ac_residual
    unit = UNITS[kind]
    _m(metrics, "平均窗口样本数", count, "点")
    _m(metrics, "完整窗口刷新时间", window_ms, "ms", "保持原速采样，阶跃填满窗口所需时间。")
    _m(metrics, "基波标称残留", fundamental_peak * _mean_response(freq, fs, count), unit,
       "理想标称频率下同步平均后的幅值上界。", "tolerance")
    _m(metrics, "频差导致的基波残留上界", ac_residual, unit,
       "频差带内用有限均值响应用于保守估计。", "tolerance")
    _m(metrics, "直流判据使用的未标定误差上界", error_bound, unit,
       "整个前端的输入折算误差与平均后基波残留相加。", "tolerance")
    _m(metrics, "直流分量告警幅值", dc_limit, unit, "在均值换算后比较绝对值。", "protection")
    _m(metrics, "直流估算最小完整窗延时", window_ms + v["latency_us"] / 1000, "ms",
       "每次使用完整新窗口并加上配置的判定执行时间。", "protection")
    _check(checks, "平均窗口的频带与采样率", valid,
           f"输入基波 [{actual_min:g}, {actual_max:g}] Hz，采样率 {fs:g} Hz，窗口 {count} 点。")
    _check(checks, "叠加直流分量的全波量程",
           v["input_min"] <= -(fundamental_peak + dc_limit) and v["input_max"] >= fundamental_peak + dc_limit,
           f"基波峰值 {fundamental_peak:.4g} {unit}，需留 ±{dc_limit:g} {unit} 的直流幅值裕量。")
    _check(checks, "直流判据误差裕量", error_bound < dc_limit,
           f"未标定误差上界 {error_bound:.4g} {unit}，直流门槛 {dc_limit:g} {unit}。"
           "误差上界与门槛接近时需实测同步和零偏。", group="protection",
           state="warn" if error_bound >= dc_limit else None)
    return count


def _diagnostic_result(method, metrics, checks, components, sections, curve, tau, x_label, y_label, notes):
    frequency = [[10 ** x, -20 * log10(hypot(1, 2 * pi * tau * 10 ** x))]
                 for x in _grid(-3., 5., 149)]
    return dict(kind="voltage", method=method, title=METHODS["voltage"][method]["title"],
                metrics=metrics, checks=checks, components=components, transfer=curve, frequency=frequency,
                derivation=sections, x_label=x_label, y_label=y_label, frequency_notes=notes)


def _insulation(v):
    bus = v["iso_bus_v"]
    rp, rn = v["iso_positive_kohm"], v["iso_negative_kohm"]
    tp, tn = v["iso_test_plus_kohm"], v["iso_test_minus_kohm"]
    tol = v["iso_test_tol_pct"] / 100
    cap = v["iso_cap_nf"] * 1e-9
    gain = v["iso_sense_gain"]
    adc_reference = v["adc_ref_v"]
    counts = 1 << v["adc_bits"]
    adc_lsb = adc_reference / counts
    threshold = v["iso_limit_kohm"]

    def predicted(rplus):
        gplus, gminus, gtplus, gtminus = 1 / rplus, 1 / rn, 1 / tp, 1 / tn
        return (bus * gminus / (gplus + gminus + gtplus),
                bus * (gminus + gtminus) / (gplus + gminus + gtminus))

    def inferred(up, un, rtplus, rtminus):
        if not 0 <= up < un <= bus:
            return None
        p, n = up / bus, un / bus
        total = ((1 - n) / rtminus + p / rtplus) / (n - p)
        gminus = p * (total + 1 / rtplus)
        gplus = total - gminus
        if not min(gplus, gminus, total) > 0:
            return None
        return 1 / gplus, 1 / gminus, 1 / total

    reference_plus, reference_minus = predicted(rp)
    up, un = (v["iso_read_plus_v"], v["iso_read_minus_v"]) if v["iso_use_readback"] else (reference_plus, reference_minus)
    tau = max(tp, tn) * 1000 * (1 + tol) * cap
    settling = bus * exp(-(v["iso_wait_ms"] / 1000) / tau) if tau else 0.
    read_error = v["iso_read_error_v"] + .5 * adc_lsb / gain
    bound = settling + read_error
    nominal = inferred(up, un, tp, tn)
    corners = [inferred(up + a, un + b, tp * c, tn * d) for a, b, c, d in
               product((-bound, bound), (-bound, bound), (1 - tol, 1 + tol), (1 - tol, 1 + tol))]
    finite_corners = [point[2] for point in corners if point is not None]
    resolved = nominal is not None and len(finite_corners) == len(corners)

    metrics, checks = [], []
    _m(metrics, "正极测试状态的 DC+ 对 PE", up, "V", "正极测试开关闭合。")
    _m(metrics, "负极测试状态的 DC+ 对 PE", un, "V", "负极测试开关闭合。")
    _m(metrics, "两状态测量差", un - up, "V")
    _m(metrics, "正极绝缘阻值估算", nominal[0] if nominal else "不可判定", "kΩ")
    _m(metrics, "负极绝缘阻值估算", nominal[1] if nominal else "不可判定", "kΩ")
    _m(metrics, "等效绝缘阻值估算", nominal[2] if nominal else "不可判定", "kΩ", "两极对 PE 绝缘的并联值。")
    _m(metrics, "等效绝缘角点范围", _pair(min(finite_corners), max(finite_corners)) if resolved else "无法给出完整角点范围",
       "kΩ", "独立读数误差及测试电阻公差。", "tolerance")
    _m(metrics, "两状态读数的误差上界", bound, "V", "上游测量误差、半 ADC 码及等待不足的残余。", "tolerance")
    _m(metrics, "共模稳定时间常数上界", tau * 1000, "ms", "取较大的测试支路电阻乘总对地电容。")
    _m(metrics, "配置等待后的残余上界", settling, "V", "以母线全摆幅作切换前初始误差。", "tolerance")
    _m(metrics, "浮置母线绝缘判据", threshold, "kΩ", "以角点最小并联值比较。", "protection")
    _m(metrics, "测试支路最大稳态电流上界", bus / (min(tp, tn) * (1 - tol)), "mA", "以母线全电压除最小测试电阻。")
    _m(metrics, "测试电阻连续耗散上界", bus**2 / (min(tp, tn) * (1 - tol)), "mW", "按单个测试支路承受全母线。")
    _check(checks, "两状态导纳可辨识", resolved,
           "两状态共用母线电压与参考点。读数扰动后须保留物理上有效的正、负极导纳。")
    _check(checks, "绝缘阈值的最坏角点", resolved and min(finite_corners) >= threshold,
           "仅当全部角点可解且最小等效绝缘达到输入门槛时判为通过。", group="protection")
    _check(checks, "母线全摆幅 ADC 余量", bus * gain <= adc_reference - adc_lsb,
           f"全摆幅折算 {bus*gain:g} V，ADC 参考 {adc_reference:g} V。")
    _check(checks, "对地回路状态", False,
           "采样须使用浮置母线、两个测试开关互斥且均已稳定的状态。持续连接的测量输入导纳应先折算或校准。",
           state="info")
    components = [_component("RISO+", f"{rp:g} kΩ", "DC+ 对 PE 的被测绝缘。"),
                  _component("RISO−", f"{rn:g} kΩ", "DC− 对 PE 的被测绝缘。"),
                  _component("RT+", f"{tp:g} kΩ", "与 SW+ 串联。"),
                  _component("RT−", f"{tn:g} kΩ", "与 SW− 串联。"),
                  _component("SW+ / SW−", "互斥接入", "耐压和关断泄漏由实际隔离器件校核。"),
                  _component("UISO", f"{gain:g} V/V", "同一 DC+ 对 PE 的高阻读出。")]
    sections = [_section("同一参考点的两次读数", "DC+ 相对 PE 测得 U_P 或 U_N。只接正极支路称状态 P，只接负极支路称状态 N。"
                         "母线保持 V_B。置 p=U_P/V_B，n=U_N/V_B。预期绝缘参数用于预测读数，测量模式可直接输入实际读数。"
                         "电路设计参考 TI TIDA-010232 https://www.ti.com/tool/TIDA-010232"),
                _section("解两极绝缘导纳", "令 G_T+=1/RT+，G_T−=1/RT−。按 KCL，p=G_−/(GΣ+G_T+)，"
                         "n=(G_−+G_T−)/(GΣ+G_T−)。由此 GΣ=[(1−n)G_T−+pG_T+]/(n−p)，"
                         "G_−=p(GΣ+G_T+)，G_+=GΣ−G_−。R_eq=1/GΣ。G_+、G_−均必须为正。"),
                _section("等待和量化", "共模等效为对地总电容 C_PE 与当前导纳和。稳态前残余绝对上界按 V_B exp(−t/τ_max) 估计。"
                         "将它与输入误差、ADC 半码合成确定性边界，再独立枚举读数和 RT 的公差角点。")]
    series = _grid(0.001, max(2 * rp, 3 * threshold), 120)
    curve = [[r, predicted(r)[1] - predicted(r)[0]] for r in series]
    return _diagnostic_result("insulation", metrics, checks, components, sections, curve, tau,
                              "DC+ 对 PE 的绝缘电阻 (kΩ)", "两状态 DC+ 对 PE 压差 (V)",
                              "静态曲线保持 DC− 对 PE 阻值不变。频响为共模稳定时间上界对应的单极点。")


def _pe_detection(v):
    excitation, rt, path = v["pe_source_v"], v["pe_test_ohm"], v["pe_path_ohm"]
    threshold = v["pe_alert_ohm"]
    tolerance = v["pe_res_tol_pct"] / 100
    exc_tolerance = v["pe_exc_tol_pct"] / 100
    ex_min, ex_max = excitation * (1 - exc_tolerance), excitation * (1 + exc_tolerance)
    rt_min, rt_max = rt * (1 - tolerance), rt * (1 + tolerance)
    reference, counts = v["adc_ref_v"], 1 << v["adc_bits"]
    lsb = reference / counts
    error = v["pe_read_error_mv"] * 1e-3 + lsb / 2
    nominal = excitation * path / (rt + path)
    low = max(0., ex_min * path / (rt_max + path) - error)
    high = ex_max * path / (rt_min + path) + error
    limit_v = excitation * threshold / (rt + threshold)
    alert_code = min(counts - 1, max(0, round(limit_v / lsb)))
    alarm_v = alert_code * lsb
    alarm_reachable = 0 < alarm_v < min(reference, ex_min)
    tau = _parallel(rt, path) * v["pe_filter_nf"] * 1e-9

    metrics, checks = [], []
    _m(metrics, "受检 PE 回路电压", nominal, "V", "测量节点相对独立安装侧 PE 参考。")
    _m(metrics, "受检 PE 回路电压角点", _pair(low, high), "V", "含测试源、限流电阻及 ADC 读数包络。", "tolerance")
    _m(metrics, "受检 PE 回路注入电流", excitation / (rt + path) * 1000, "mA")
    _m(metrics, "PE 回路脱开时的名义读数", excitation, "V", "参考回路有效且高阻读出。")
    _m(metrics, "PE 回路预警电压", limit_v, "V", "以设定阻值换算为名义电压。", "protection")
    _m(metrics, "PE 回路预警 ADC 码", alert_code, "码", "达到或超过此码时告警。", "protection")
    _m(metrics, "阈值附近阻值量化分辨率", lsb * (rt + threshold)**2 / (excitation * rt), "Ω/LSB",
       "以静态传递斜率换算。", "tolerance")
    _m(metrics, "观测节点一阶时间常数", tau * 1e6, "µs", "限流电阻与受检路径并联后乘 CPE。")
    _check(checks, "PE 预警阈值可分辨", alarm_reachable and ex_min - error >= alarm_v,
           "阈值须可量化且脱开时的最低读数仍达到预警值。", group="protection")
    _check(checks, "PE 回路预警状态", alarm_reachable and high < alarm_v,
           f"角点最高读数 {high:.4g} V，预警码折算 {alarm_v:.4g} V。",
           group="protection", state="warn" if alarm_reachable and low < alarm_v <= high else None)
    _check(checks, "脱开状态的 ADC 量程", ex_max + error <= reference,
           "以激励电压最高角点与检测误差核对脱开时 ADC 裕量。")
    _check(checks, "独立 PE 参考与旁路复核", False,
           "诊断依赖独立安装侧 PE 参考。并联接地、屏蔽或中性线接地通路可能影响接线故障辨识。"
           "保护接地连续性试验的电流、引线补偿和判据按项目验收条件设置。", state="info")
    components = [_component("VTEST", f"{excitation:g} V", "隔离低压试验源。"),
                  _component("RTEST", _ohm(rt), "限流串阻。"),
                  _component("PE_PATH", _ohm(path), "设备 PE 返回独立安装侧参考点的整段路径。"),
                  _component("CPE", _cap(v["pe_filter_nf"]), "观测节点等效滤波电容。")]
    sections = [_section("注入回路与参考", "隔离源的返回接独立安装侧 PE，V_TEST 经 R_TEST 加到设备 PE。"
                         "高阻采样读取设备 PE 相对参考端的电压。V_ADC=V_TEST R_PE/(R_TEST+R_PE)。"
                         "开路趋于 V_TEST，短路趋于 0。若回路导通，电压也反映参考线和安装路径。"),
                _section("预警边界", "先由输入的允许路径阻值计算名义阈值，再量化为 ADC 码。"
                         "把激励和限流电阻的公差与半码误差加入预测电压包络，对比预警码。"
                         "保护导体电阻试验参考 https://www.schleich.com/en/test-method/protective-conductor-resistance/"),
                _section("一阶建立", "观测节点的小信号时间常数 τ=(R_TEST∥R_PE)C_PE，开路时趋于 R_TEST·C_PE。"
                         "实际注入换挡和接线状态应由应用时序控制。")]
    series = _grid(0., max(10 * threshold, 3 * path), 120)
    curve = [[r, excitation * r / (rt + r)] for r in series]
    return _diagnostic_result("pe", metrics, checks, components, sections, curve, tau,
                              "受检 PE 路径 (Ω)", "ADC 端电压 (V)",
                              "频响为当前路径下观测节点相对其直流增益的单极点。")


def _crossing(target, func, lo, hi, rising):
    """Inverse monotonic curve clipped to the declared sensor range."""
    sign = 1 if rising else -1
    if sign * (target - func(lo)) <= 0:
        return lo
    if sign * (target - func(hi)) >= 0:
        return hi
    for _ in range(40):
        mid = (lo + hi) / 2
        if sign * (func(mid) - target) < 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _feedback_poles(tau, unity_hz, dc_noise_gain):
    """Closed-loop poles of the feedback network and a single-integrator op amp."""
    unity_tau = 1 / (2 * pi * unity_hz)
    gain = dc_noise_gain
    delta = hypot(tau - unity_tau, sqrt((gain - 1) * unity_tau * (2 * tau + (gain + 1) * unity_tau)))
    slow = (tau + gain * unity_tau + delta) / 2
    fast = unity_tau * (tau / slow)
    return 1 / (2 * pi * slow), 1 / (2 * pi * fast)


def _white_bandwidth(limit, poles, zero=None):
    """Integrate the normalized power gain with Simpson quadrature on log frequency."""
    if not poles:
        return limit
    if len(poles) == 1 and not zero:
        return poles[0] * atan(limit / poles[0])
    stop = min(poles) / 1000
    if limit <= stop:
        return limit
    span = log(limit / stop)
    count = 2 * ceil(12 * span)
    step = span / count

    def integrand(index):
        frequency = stop * exp(index * step)
        numerator = 1 + (frequency / zero) ** 2 if zero else 1
        return frequency * numerator * prod(1 / (1 + (frequency / pole) ** 2) for pole in poles)

    odd = sum(integrand(i) for i in range(1, count, 2))
    even = sum(integrand(i) for i in range(2, count, 2))
    return stop + (integrand(0) + 4 * odd + 2 * even + integrand(count)) * step / 3


def feedback_for_cutoff(kind, method, values, target_hz):
    """Solve the half-power equation at a requested signal frequency. Return nF."""
    v = _validated(METHODS[kind][method], values, kind)
    if "feedback_cap_nf" not in v:
        raise ValueError("这个采样方法没有可调的反馈电容。")
    if not isfinite(target_hz) or target_hz <= 0:
        raise ValueError("整链截止频率必须为正数。")
    net = _make_network(kind, method, v)
    # Let u = w RF CFB, y = f / GBW. The normalized magnitude squared is
    # (1 + k u²) / [(1 + x²) ((1 - u y)² + (u + NG y)²)].
    omega = 2 * pi * target_hz
    x = omega * net.filter_r * v["cap_nf"] * 1e-9
    y = target_hz / (v["op_gbw_mhz"] * 1e6)
    g = net.ng
    k = 1 / g**2 if net.noninverting else 0.
    a = (1 + x*x) * (1 + y*y) - 2*k
    b = 2 * (1 + x*x) * (g - 1) * y
    c = (1 + x*x) * (1 + (g*y)**2) - 2
    if c > 1e-12:
        raise ValueError("不装 CFB 时整链带宽已低于目标。请降低目标，或复核外部 RC 和运放 GBW。")
    if abs(c) <= 1e-12:
        return 0.
    disc = b*b - 4*a*c
    if disc < 0 or (disc == 0 and not b):
        raise ValueError("当前增益下仅调 CFB 无法达到该截止频率。请复核非反相增益和外部 RC。")
    # Rationalized expression also covers a=0 and chooses the smaller positive root.
    cap_nf = -2*c / (b + sqrt(disc)) / (omega * net.feedback_ohm) * 1e9
    _validated(METHODS[kind][method], {**v, "feedback_cap_nf": cap_nf}, kind)
    return cap_nf


def _sar_budget(v, net, method, metrics, checks):
    source = net.adc_source_r
    hold = v["adc_cap_pf"] * 1e-12
    pin = 0. if method == "isolated" else v["cap_nf"] * 1e-9
    switch, bits = v["adc_switch_ohm"], v["adc_bits"]
    window = v["adc_acq_us"] * 1e-6
    rt = _resistor_tol(v)
    ht, ct = v["adc_cap_tol_pct"] / 100, v["cap_tol_pct"] / 100
    # Retain the no-reservoir RC benchmark for historical reports.
    scale = (bits + 1) * log(2) * hold * 1e6
    settle = (source + switch) * scale
    worst = (source * (1 + rt) + switch) * scale * (1 + ht)
    _m(metrics, "满量程跳变到 ½ LSB 的 RC 建立时间", settle, "µs", "不计引脚电容的单 RC 对照值")
    _m(metrics, "RC 建立时间角点", worst, "µs", "单 RC 对照，含源阻和保持电容公差", "tolerance")
    nominal, time = first_sample(source, switch, pin, hold, window, bits)
    # Larger source impedance slows replenishment. Sample Cpin at the centre too:
    # a larger reservoir both reduces initial droop and lengthens its recovery.
    trials = [first_sample(source * (1 + rt), switch, cf, hold * (1 + ht), window, bits)
              for cf in {pin * (1 - ct), pin, pin * (1 + ct)}]
    residual = max(nominal, *(r for r, _ in trials))
    required = max(time, *(t for _, t in trials)) * 1e6
    _m(metrics, "SAR 首次采集残差", nominal, "LSB", "引脚已稳，保持电容与目标相差满幅。")
    _m(metrics, "SAR 首次采集残差筛查", residual, "LSB", "源阻和保持电容取上限，引脚电容取低、标称、高三点。", "tolerance")
    _m(metrics, "SAR 半码所需窗口", required, "µs", "上述离散工况的最大值。未含运放恢复与重复采样。")
    fits = window <= 1 / v["sample_rate_hz"] * (1 + 1e-12)
    ok = residual <= .5 * (1 + 1e-12)
    _check(checks, "SAR 采集窗口", fits and ok,
           f"给定 {_num(v['adc_acq_us'])} µs，半码需 {_num(required)} µs，首次满幅残差 {_num(residual)} LSB。"
           + ("采集窗口超过通道周期。" if not fits else "按 F7 复核实际相邻跳变、回充和转换时间。"),
           state="warn" if fits and not ok and pin else None)


def _adc_window(v):
    reference_min = v["adc_ref_v"] * (1 - v["adc_ref_tol_pct"] / 100)
    return (max(0., v.get("op_output_low_v", 0.)),
            min(v["supply_v"], reference_min, v.get("op_output_high_v", v["supply_v"])))


def _adc_code(voltage, lsb, steps):
    return min(steps - 1, max(0, round(voltage / lsb)))


def adc_scan_port(kind, method, values):
    """Return the physical ADC-side network and declared input envelope for a scan."""
    net = _make_network(kind, method, values)
    ends = (*net.limits(values["input_min"]), *net.limits(values["input_max"]))
    # CF on the isolated voltage stage is on the primary side of the barrier.
    return (min(ends), max(ends)), net.adc_source_r, 0. if method == "isolated" else values["cap_nf"]


def operating_window(kind, method, values, low, high):
    """Evaluate a normal operating interval at the terminals of a monotonic front end."""
    if not isfinite(low) or not isfinite(high) or low > high:
        raise ValueError("工况输入需要有限且有序的上下限。")
    v = _validated(METHODS[kind][method], values, kind)
    lower, upper = v["input_min"], v["input_max"]
    margin = min(low - lower, upper - high)
    result = {"range_margin": margin}
    if margin < 0:
        return result  # Front-end models are specified over the declared input range.
    net = _make_network(kind, method, v)
    corners = (*net.limits(low), *net.limits(high))
    physical = min(corners), max(corners)
    rails = _adc_window(v)
    result.update(pin_range=physical, rails=rails,
                  analog_margin_mv=1000 * min(physical[0] - rails[0], rails[1] - physical[1]))
    trip_low, trip_high = v["threshold_low"], v["threshold_high"]
    if not (lower <= trip_low < trip_high <= upper and trip_low + v["hysteresis"] < trip_high - v["hysteresis"]):
        result["threshold_issue"] = "动作或恢复值越过声明量程，或两个恢复窗口重叠。"
        return result
    steps = 1 << v["adc_bits"]
    lsb = v["adc_ref_v"] / steps
    thresholds = net.nominal(trip_low), net.nominal(trip_high)
    trip_codes = tuple(_adc_code(voltage, lsb, steps) for voltage in thresholds)
    result["trip_codes"] = trip_codes  # Ordered by the physical input, including falling sensors.
    if min(thresholds) < rails[0] or max(thresholds) > rails[1] or trip_codes[0] == trip_codes[1]:
        result["threshold_issue"] = "动作点超出保证输出窗口，或上下动作值映射到同一码。请复核门限可达性。"
    if result["analog_margin_mv"] < 0:
        return result
    ref_tol = v["adc_ref_tol_pct"] / 100
    seen = [voltage / factor for voltage, factor in product(physical, (1 - ref_tol, 1 + ref_tol))]
    offset = lsb * v["adc_offset_lsb"]
    # At an exact half-LSB transition either adjacent output is possible.
    codes = (max(0, min(steps - 1, ceil((min(seen) - offset) / lsb - .5))),
             max(0, min(steps - 1, floor((max(seen) + offset) / lsb + .5))))
    result.update(code_range=codes, trip_margin_codes=min(codes[0] - min(trip_codes), max(trip_codes) - codes[1]))
    return result


def _protect(v, net, kind, lsb, steps, noise, metrics, checks, effective, poles):
    lo, hi = v["input_min"], v["input_max"]
    threshold_lo, threshold_hi, h = v["threshold_low"], v["threshold_high"], v["hysteresis"]
    in_range = lo <= threshold_lo < threshold_hi <= hi
    separation = threshold_lo + h < threshold_hi - h
    _check(checks, "保护动作与恢复边界", in_range and separation,
           f"下限 {_num(threshold_lo)}，上限 {_num(threshold_hi)}，回差 {_num(h)} {UNITS[kind]}。"
           "两端恢复值应处于量程内并保留中间许可窗口。", group="protection")
    period_us = 1e6 / v["sample_rate_hz"]
    t90_us = sum(1 / (2 * pi * f) for f in poles) * log(10 * max(1, len(poles))) * 1e6
    _m(metrics, "滤波阶跃到 90% 的保守时间", t90_us, "µs",
       "按一阶分段上界，具体越阈延迟随输入过驱量变化", "protection")
    _m(metrics, "采样链延迟分配", period_us + v["adc_acq_us"] + v["latency_us"], "µs",
       "含一个采样间隔、有效采集窗和外部判定分配", "protection")
    if not in_range:
        return
    rising = net.nominal(hi) > net.nominal(lo)
    for name, trip, reset in (("下限", threshold_lo, threshold_lo + h),
                              ("上限", threshold_hi, threshold_hi - h)):
        trip_code = _adc_code(net.nominal(trip), lsb, steps)
        reset_code = _adc_code(net.nominal(reset), lsb, steps)
        target = trip_code * lsb
        lower_x, upper_x = sorted(_crossing(target, lambda x: effective(x)[i], lo, hi, rising)
                                  for i in (0, 1))
        if reset_code != trip_code:
            operator = "≥" if (name == "上限") == rising else "≤"
        else:
            operator = "重合"
        _m(metrics, f"{name}动作 / 恢复 ADC 码", f"{trip_code} / {reset_code}", "",
           f"动作比较方向 {operator}。ADC 使用无符号全码范围。", "protection")
        _m(metrics, f"{name}最坏动作输入范围", _pair(lower_x, upper_x), UNITS[kind],
           "未标定确定性容差与量化，量程之外折到端点。噪声另记。", "protection")
        span = abs(trip_code - reset_code) * lsb
        _check(checks, f"{name}数字回差", separation and span >= max(lsb, 6 * noise),
               f"回差 {_num(span * 1000)} mV，六倍估算输出 RMS 噪声 {_num(6000 * noise)} mV。"
               "需按实测干扰与故障响应核对误触发。",
               group="protection")


def calculate(kind, method, values=None):
    """Return the editable report and graph data for one sampling circuit."""
    spec = METHODS[kind][method]
    v = _validated(spec, {} if values is None else values, kind)
    if method == "insulation":
        return _insulation(v)
    if method == "pe":
        return _pe_detection(v)
    net = _make_network(kind, method, v)
    lo, hi = v["input_min"], v["input_max"]
    inputs = _grid(lo, hi, 120)
    curve = [[x, net.nominal(x)] for x in inputs]
    ref = v["adc_ref_v"]
    steps = 1 << v["adc_bits"]
    lsb = ref / steps
    ref_err = v["adc_ref_tol_pct"] / 100
    quant_err = (v["adc_offset_lsb"] + .5) * lsb
    physical = [net.limits(x) for x in inputs]
    lowest, highest = min(p[0] for p in physical), max(p[1] for p in physical)
    min_out, max_out = _adc_window(v)
    metrics, checks = [], []

    def effective(x):
        phys = net.limits(x)
        seen = [a / b for a, b in product(phys, (1 - ref_err, 1 + ref_err))]
        return min(seen) - quant_err, max(seen) + quant_err

    _m(metrics, "ADC 引脚标称电压", _pair(min(y for _, y in curve), max(y for _, y in curve)), "V")
    _m(metrics, "ADC 引脚最坏电压", _pair(lowest, highest), "V", "输入量程内 121 个取值", "tolerance")
    _m(metrics, "ADC 可用窗口", _pair(min_out, max_out), "V", "含参考容差及给定摆幅")
    _check(checks, "ADC 量程与输出摆幅", min_out <= lowest <= highest <= max_out,
           f"最坏 {_pair(lowest, highest)} V，可用 {_pair(min_out, max_out)} V。")
    _m(metrics, "上下电压裕量最小值", min(lowest - min_out, max_out - highest) * 1000, "mV",
       "负数为欠裕", "tolerance")
    if net.input_cm:
        op_cm = [net.input_cm(lo), net.input_cm(hi)]
        _check(checks, "运放输入共模", min(op_cm) >= v["op_input_low_v"] and max(op_cm) <= v["op_input_high_v"],
               f"名义输入域 {_pair(min(op_cm), max(op_cm))} V。")
    sensitivity = [(y1-y0)/(x1-x0) for (x0,y0),(x1,y1) in zip(curve, curve[1:])]
    min_slope = min(abs(s) for s in sensitivity)
    mid_slope = abs(sensitivity[len(sensitivity) // 2])
    if min_slope <= 1e-15:
        raise ValueError("量程内存在不可分辨的响应，检查偏置、增益与输入区间")
    _m(metrics, "ADC 码宽", lsb * 1000, "mV/LSB")
    _m(metrics, "最差输入分辨率", lsb / min_slope, f"{UNITS[kind]}/LSB",
       "按量程内最小离散斜率折算")
    analog_error = max(max(abs(b - y) for b in p) for (_, y), p in zip(curve, physical))
    reference_error = max(abs(lowest), abs(highest)) * ref_err / (1 - ref_err)
    _m(metrics, "前端静态电压误差上界", analog_error * 1000, "mV",
       "传感支路、增益误差与运放偏置组合", "tolerance")
    _m(metrics, "参考电压比例误差上界", reference_error * 1000, "mV",
       "最高 ADC 引脚幅值与参考低角点", "tolerance")
    _m(metrics, "ADC 失调与半码量化", quant_err * 1000, "mV",
       "以设定参考与位数换算", "tolerance")
    max_deterministic = max(max(abs(b - y) for b in effective(x)) for x, y in curve)
    _m(metrics, "未校准 ADC 等效误差上界", max_deterministic * 1000, "mV",
       "含传感支路、运放、参考、ADC 失调及半码量化，121 点筛查", "tolerance")
    _m(metrics, "未校准输入折算误差上界", max_deterministic / min_slope, UNITS[kind],
       "最坏电压误差除以最小斜率，换算为保守范围", "tolerance")

    poles = []
    worst_poles = []
    fc = None
    feedback_fc = None
    feedback_zero = None
    rt = _resistor_tol(v)
    if net.filter_r and v["cap_nf"]:
        fc = 1 / (2 * pi * net.filter_r * v["cap_nf"] * 1e-9)
        poles.append(fc)
        ct = v["cap_tol_pct"] / 100
        bounds = fc / ((1 + rt) * (1 + ct)), fc / ((1 - rt) * (1 - ct))
        worst_poles.append(bounds[0])
        _m(metrics, "名义外部 RC 截止频率", fc, "Hz")
        _m(metrics, "RC 截止频率容差窗口", _pair(*bounds), "Hz",
           "叠加有效电容和电阻端点", "tolerance")
    if "op_gbw_mhz" in v:
        unity_hz = v["op_gbw_mhz"] * 1e6
        if net.feedback_ohm:
            target_cap = 1e9 / (2 * pi * net.feedback_ohm * v["bandwidth_hz"])
            _m(metrics, "按目标频率反算反馈电容", target_cap, "nF", "仅设置反馈 RC 极点，整链截止还受 GBW 和外部 RC 影响。")
        if net.feedback_ohm and v["feedback_cap_nf"]:
            tau = net.feedback_ohm * v["feedback_cap_nf"] * 1e-9
            feedback_fc = 1 / (2 * pi * tau)
            ct = v["feedback_cap_tol_pct"] / 100
            max_tau = tau * (1 + rt) * (1 + ct)
            bounds = 1 / (2 * pi * max_tau), feedback_fc / ((1 - rt) * (1 - ct))
            poles.extend(_feedback_poles(tau, unity_hz, net.ng))
            worst_ng = 1 + (net.ng - 1) * (1 + rt) / (1 - rt)
            slowest, _ = _feedback_poles(max_tau, unity_hz, worst_ng)
            worst_poles.extend((slowest, unity_hz))
            feedback_zero = feedback_fc * net.ng
            _m(metrics, "反馈 RC 极点", feedback_fc, "Hz", "按 RF 与 CFB 的有效值。")
            _m(metrics, "反馈 RC 极点容差窗口", _pair(*bounds), "Hz",
               "按 RF 初始公差和温漂、CFB 有效公差取端点。", "tolerance")
            if net.noninverting:
                _m(metrics, "非反相反馈零点", feedback_zero, "Hz", "反馈电容在运放带宽之前使增益向 1 V/V 过渡。")
        else:
            op_fc = unity_hz / net.ng
            poles.append(op_fc)
            worst_poles.append(op_fc)
        slew_us = abs(curve[-1][1] - curve[0][1]) / v["op_slew_v_us"]
        _m(metrics, "满量程压摆下界", slew_us, "µs", "仅压摆率限制，实际还含带宽与恢复")
    if net.sensor_bandwidth_hz:
        poles.append(net.sensor_bandwidth_hz)
        worst_poles.append(net.sensor_bandwidth_hz)

    def attenuation(f):
        lead = 20 * log10(hypot(1, f / feedback_zero)) if feedback_zero and net.noninverting else 0.
        return lead - sum(20 * log10(hypot(1, f / p)) for p in poles)

    target_frequency = v["bandwidth_hz"]
    cutoff = None
    if poles:
        # Geometric bisection covers designs whose two time constants have a wide ratio.
        half_power_db = -10 * log10(2)
        low, high = min(poles) / 10, max(poles) * 10
        for _ in range(64):
            mid = sqrt(low * high)
            if attenuation(mid) > half_power_db:
                low = mid
            else:
                high = mid
        cutoff = sqrt(low * high)
        _m(metrics, "采样链 -3 dB 截止频率", cutoff, "Hz", "ADC 前模拟链相对直流增益。")
    _m(metrics, "目标频率的幅度衰减", attenuation(target_frequency), "dB")
    terms = [(1, p) for p in poles]
    if feedback_zero and net.noninverting:
        terms.append((-1, feedback_zero))
    phase = -sum(s * atan(target_frequency / p) for s, p in terms)
    delay = sum(s / (2*pi*p) / (1 + (target_frequency / p)**2) for s, p in terms)
    _m(metrics, "目标频率的相位", phase * 180/pi, "°", "相对直流传递，滞后为负，含非反相反馈零点。")
    _m(metrics, "目标频率的群延迟", delay * 1e6, "µs", "局部 −dφ/dω，仅模拟链，另计采样、运算和 PWM 更新。")
    _m(metrics, "Nyquist 处的名义幅度衰减", attenuation(v["sample_rate_hz"] * .5), "dB")
    _check(checks, "目标频率与采样率", target_frequency < v["sample_rate_hz"] * .5,
           "给定目标应低于 Nyquist。开关纹波的折叠仍须对照实际采样相位和频谱。")
    _sar_budget(v, net, method, metrics, checks)

    temp_k = 273.15 + v["board_temp_c"]
    post_r = v["filter_r_ohm"]
    post_bw = (fc * atan(target_frequency / fc)) if fc and method != "isolated" else target_frequency
    input_r = net.feedback_input_noise_r * net.ng ** 2
    enbw = _white_bandwidth(target_frequency, poles)
    op_bw = _white_bandwidth(target_frequency, poles, feedback_zero) if feedback_zero else enbw
    bandwidth_note = "前端全极点通道积分至目标频率。运放按噪声增益零点、输出串阻按其本地 RC 分别计算。"
    johnson = sqrt(4 * BOLTZMANN * temp_k * (
        max(0.0, net.johnson_r - post_r - input_r) * enbw + post_r * post_bw + input_r * op_bw))
    op_noise = net.ng * v.get("op_noise_nv_sqrt_hz", 0) * 1e-9 * sqrt(op_bw)
    quantization = lsb / sqrt(12)
    sensor_noise = net.sensor_white_uv * 1e-6
    total_noise = sqrt(johnson ** 2 + op_noise ** 2 + quantization ** 2 + sensor_noise ** 2)
    _m(metrics, "等效白噪声积分带宽", enbw, "Hz", bandwidth_note, "noise")
    for label, item in (("电阻 Johnson 噪声", johnson), ("运放白噪声", op_noise),
                        ("传感器带内噪声", sensor_noise), ("量化 RMS", quantization),
                        ("ADC 输入参考合成 RMS", total_noise)):
        _m(metrics, label, item * 1e6, "µVrms", "按独立项的方和根合成", "noise")
    _m(metrics, "中点输入折算 RMS", total_noise / mid_slope, UNITS[kind],
       "以中点附近斜率折算。低频 1/f、EMC 串扰和 ADC ENOB 需测定。", "noise")
    _check(checks, "模型待补实际噪声", False,
           "噪声预算包括白噪声和理想量化。低频噪声、供电、参考和 ADC ENOB 可由实测回填。",
           group="noise", state="info")
    if net.extras:
        net.extras(metrics, checks)
    _protect(v, net, kind, lsb, steps, total_noise, metrics, checks, effective, worst_poles)

    fmax = max(10.0, target_frequency * 10, v["sample_rate_hz"] * 2, *poles)
    fmin = min(1.0, target_frequency / 30, cutoff / 10) if cutoff else max(.00001, min(1.0, target_frequency / 30))
    frequency_notes = "一阶 RC、运放有效 GBW及给定敏感器带宽预算。"
    if feedback_fc:
        frequency_notes = "含反馈电容、运放单极点 GBW、ADC 外部 RC 的模拟幅频响应。"
        description = ("非反相级的理想信号增益 G(s)=1+(R_F/R_G)/(1+sR_F C_FB)。"
                       "反馈电容将增益压向 1 V/V，随后受运放 GBW 衰减。" if net.noninverting else
                       "差分级在 RF 和 RL+ 两端分别并联同值的 CFB 和 CR，"
                       "两臂的 R·C 匹配时差分增益为 (R_F/R_H)/(1+sR_F C_FB)。"
                       "共模抑制还取决于两臂电阻与电容的实际跟踪误差。")
        net.derivation.append(_section(
            "反馈电容与模拟截止频率",
            "在小信号模型中令 τ=R_F·C_FB，则 Z_F=R_F/(1+sτ)，反馈 RC 极点 f_p=1/(2π τ)。"
            + description +
            "有限 GBW 按运放开环单积分模型计算。整链 −3 dB 还包含 ADC 端 RC。"
            "保护的阶跃上界按最慢闭环极点估算，忽略非反相零点带来的提前响应。时域建立与相位裕量需核对实际器件及负载。",
        ))
    if method == "dc_component":
        count = _dc_window(v, kind, max_deterministic / min_slope, metrics, checks)
        fmax = v["sample_rate_hz"] / 2
        fmin = min(fmin, fmax / 100)

        def chart_gain(frequency):
            average = _mean_response(frequency, v["sample_rate_hz"], count)
            return attenuation(frequency) + 20 * log10(max(1e-15, average))

        frequency_notes = "ADC 之前的模拟极点与取 N 点滑动均值的离散响应相乘，绘制到 Nyquist。"
        net.derivation.append(_section(
            "直流提取与基波泄漏", "N=round(标称周期数 × f_s/f_0)。直流估计等于全窗口均值。"
            "平均器的幅值 |sin(π N f/f_s)/(N sin(π f/f_s))|，整周期基波名义为零。"
            "对输入频差范围取分子上界和最小分母，乘输入基波峰值 √2·X_RMS。"
            "直流识别受参考、运放失调、同步和固定量化偏差影响。原波形峰值保护独立检查。",
        ))
    else:
        chart_gain = attenuation
    frequency = [[10 ** logarithm, chart_gain(10 ** logarithm)]
                 for logarithm in _grid(log10(fmin), log10(fmax), 149)]
    methods = net.derivation + [
        _section("余量与误差",
                 "将工况量程与供电、输出摆幅、ADC 参考下界比较。R_tol = 初始公差 + |温差| × TCR，符号未知时按独立端点。"
                 "ADC 参考和失调另作用在读数。显示的输入折算是工程包络，量程内 121 点采样。"),
        _section("滤波、带宽与 SAR 建立",
                 "外部单极点 f_c = 1/(2π R_th C)。无反馈电容时，有放大器的电路采用 GBW/直流噪声增益单极点估算。"
                 "单 RC 对照 t = (N+1) ln(2) (R_src+R_switch) C_ADC。首次采集按引脚电容已回充，"
                 "保持电容满幅跳变求双电容网络的瞬态残差和半码时间。隔离分压的原边电容不参与次级回灌。"
                 "设实际输出阻抗、采样窗口和驱动负载后，用相邻通道全幅交替复测。"
                 "原理参考 https://www.ti.com/document-viewer/lit/html/SBAA531/GUID-C628EB31-82F2-49EE-9BCE-BC451204DC7F"),
        _section("噪声与保护码",
                 "电阻按 √(4 k_B T R B)，运放按输入电压噪声密度乘噪声增益及 √B，量化按 LSB/√12。"
                 "阈值与恢复值分别换算 ADC 码。按电压包络求反函数给出有效量程内的实际动作边界，"
                 "再检查回差是否可分辨。硬件隔离、滞回、失效、比较器及实际响应需按适用电路验证。"),
    ]
    return dict(kind=kind, method=method, title=spec["title"], metrics=metrics, checks=checks,
                components=net.components, transfer=curve, frequency=frequency,
                derivation=methods, x_label=f"{KINDS[kind]}输入 ({UNITS[kind]})",
                y_label="ADC 引脚电压 (V)", frequency_notes=frequency_notes,
                envelope=[[x, p[0], p[1]] for x, p in zip(inputs, physical)])
