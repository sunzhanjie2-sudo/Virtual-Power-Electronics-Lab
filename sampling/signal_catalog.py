"""Signal source, units and measurement paths for the PCS trace browser."""
from dataclasses import dataclass
import csv
import math
import re

MAX_LANES = 8
# Each row follows a physical input, a continuous analog pin, a held
# conversion, its register code, and the calibrated controller value.
PATHS = {
    "VG": ("电网电压", "grid_v","pin_vg","hold_vg","adc_vg","v_read"),
    "IINV": ("L1 逆变电感电流","bridge_a","pin_iinv","hold_iinv","adc_iinv","i_read"),
    "VBUS": ("直流母线电压","bus_v","pin_v","hold_vbus","code","vbus_feedback"),
    "IBAT": ("电池桥电流","branch_a","pin_ibat","hold_ibat","adc_ibat","read_ibat"),
    "VPV1": ("PV1 端电压","pv1_input_v","pin_vpv1","hold_vpv1","adc_vpv1","read_vpv1"),
    "IB1": ("Boost 1 电流","pv1_a","pin_ib1","hold_ib1","adc_ib1","read_ib1"),
    "VPV2": ("PV2 端电压","pv2_input_v","pin_vpv2","hold_vpv2","adc_vpv2","read_vpv2"),
    "IB2": ("Boost 2 电流","pv2_a","pin_ib2","hold_ib2","adc_ib2","read_ib2"),
    "ILEAK": ("漏电流","leak_input","pin_ileak","hold_ileak","leak_code","leak_ma"),
}
PATH_OF={k:ch for ch,(_, *keys) in PATHS.items() for k in keys}
CATEGORY = {
 "功率大信号":{
   "电网与逆变":("grid_v","grid_rms","grid_w","grid_inst_w","bridge_v","bridge_peak","grid_peak"),
   "LCL 电流":("bridge_a","cf_a","grid_a"),
   "LCL 周期表":("l1_rms","cf_rms","l2_rms"),
   "LCL 电压":("lcl_v","cf_v","rd_v","l1_v","l2_v","inv_out_v"),
   "直流母线":("bus_v","bus_ripple_v","cap_a","cap_rms","bdc_w","solar_dc_w","inv_dc_w"),
   "电池与预充":("ibat_total","branch_a","pre_a"),
   "电池分相电流":tuple(f"bdc{i}_a" for i in range(1,5)),
   "光伏与升压":("pv1_input_v","pv1_a","pv2_input_v","pv2_a","pv1_diode_a","pv2_diode_a","pv_w","pv_peak","sun"),
   "辅源与漏电":("aux_v","leak_input")},
 "采样小信号":{
   "调理输出":tuple(v[2] for v in PATHS.values()),
   "采样保持器":("i_sample",),
   "锁存电压":tuple(v[3] for v in PATHS.values())},
 "ADC 原码":{"转换寄存器":tuple(v[4] for v in PATHS.values())},
 "采样回读":{"工程量":tuple(v[5] for v in PATHS.values())},
 "给定与控制":{
   "功率与同步":("setpoint","phase","bus_ref"),
   "光伏跟踪":("mppt1","mppt2"),
   "固件变量":("watch0","watch1")},
 "PWM 输出":{
   "开关状态":("inv_active","inv_bypass","inv_blank"),
   "HERIC 驱动":tuple(f"qh{i}_gate" for i in range(1,7)),
   "Boost 驱动":("pv1_gate","pv2_gate"),
   "BDC 驱动":tuple(f"bdc{i}_{s}" for i in range(1,5) for s in ("gate","low_gate")),
   "生效占空比":("inv_duty","bdc_duty","pv1_duty","pv2_duty"),
   "驱动后等效占空比":("inv_eff_duty","bdc_eff_duty","pv1_eff_duty","pv2_eff_duty"),
   "生效比较值":("inv_cmp","active_cmp","pv1_cmp","pv2_cmp")},
 "数字 IO 输出":{
   "继电器命令":("kpre_cmd","bat_relay_cmd","grid_relay_cmd"),
   "使能请求":("dc_request","ac_request"),
   "实际使能":("dc_enabled","ac_enabled"),
   "DSP 引脚":("fw_enable","permit","debug_pin")},
 "数字 IO 输入":{
   "触点反馈":("kpre","bat_relay","grid_relay"),
   "状态输入":("battery_input","reset_n","bms","grid_good","trip","limited"),
   "操作请求":("start","stop","reset")},
 "状态与保护":{
   "整机状态":("state","reason","stable"),
   "保护联锁":("leak_count","dsp_trip","dsp_first_us","wd"),
   "控制器停顿":("main_stop","aux_stop")},
 "通信与时序":{
   "心跳链路":("tx","rx","rx_age","link_ok","can_value"),
   "转换与中断":("fresh","age","isr_main","aux_frame","isr_age")},
}
HINTS={
 "grid_v":"电网 L 对 N 的瞬时电压，与有效值分开记录。",
 "grid_rms":"电网源有效值。失压时为零。",
 "net_bdc_a":"从电池桥高侧注入 DC+ 为正，包括关断后的反并联二极管电流。",
 "net_inv_a":"从 DC+ 进入 HERIC 桥为正，整流回灌为负。",
 "storage_v":"电容介质两端的电压，不含 ESR 压降。母线端电压与它的差值等于支路电流乘以 ESR。",
 "net_kcl_a":"预充与 BDC、PV 注入之和减去逆变取流、电容电流与泄放电流。只反映数值平衡。",
 "cap_a":"流入 Cdc 正端为正。网络闭环直接取电容支路，快速模型按 C·ΔV/Δt 计算。总览保留峰谷带。有效值请选 Cdc 周期有效值。",
 "cap_rms":"母线电容电流按各步时长累积平方，取最近一个电网周期的有效值，包含净充放电。启动未满一周期按已有区间计算。",
 "bus_ripple_v":"母线瞬时电压减去最近一个电网周期的均值。均值由 100 µs 记录梯形积分，启动斜坡也会产生偏差。",
 **{f"pv{i}_diode_a":f"DPV{i} 向直流母线为正。升压开关导通时为零，关断续流时等于电感电流。" for i in (1,2)},
 **{f"bdc{i}_a":f"Ldc{i} 从电池正端流向半桥中点为正。放电为正，充电为负。" for i in range(1,5)},
 "i_sample":"逆变电流采样保持器。采集结束即锁存，原码与工程量需等主核发布。",
 "bridge_a":"RSH_INV 与逆变电感 L1 串联，流向 LCL 中点为正。IINV 取这里的电流。",
 "grid_a":"L2 流向电网为正。整机未带 EPS 负载，L2 与并网端电流相同。此处没有独立 ADC。",
 "cf_a":"从 LCL 中点经 Cf、Rd 流向 INV_N 为正。瞬时值 iCf = iL1 − iL2。",
 "lcl_v":"L1、L2 与 Cf 交点对 INV_N。等于 Cf 与 Rd 两端电压之和。",
 "cf_v":"仅 Cf 上端对下端的电压，不含串联阻尼压降。",
 "rd_v":"Rd 上端对 INV_N，等于 Rd × iCf。",
 "l1_v":"从桥侧到滤波中点的压降，含一半绕组总电阻的压降。",
 "l2_v":"从滤波中点到 INV_L1 的压降，含一半绕组总电阻的压降。",
 "inv_out_v":"并网触点前 INV_L1 对 INV_N。触点断开时与电网源分离。",
 "bridge_v":"逆变桥瞬时差模端压。封锁时电感由二极管续流至零。放大到 20 µs/div 可分辨有功和旁路区间。",
 "grid_inst_w":"电网电压瞬时值 × L2 电流，向电网送电为正。与工频周期有功分开记录。",
 "grid_peak":"L2 并网电流的全程绝对峰值，含合闸时滤波支路的充放电。",
 "bridge_peak":"RSH_INV 处 L1 电流的全程绝对峰值，用于复核逆变过流。",
 "grid_w":"并网送电为正，整流充电为负。双 DSP 模式下取一个工频周期的滑动有功。",
 "branch_a":"电池桥电流，已扣除预充支路。IBAT 测量该支路，放电为正。",
 "ibat_total":"电池总电流含预充和电池桥两部分，正值表示放电。",
 "leak_input":"注入的漏电流，调理与量化之前的输入。",
 "fresh":"VBUS 数据有效标志。失效期间寄存器可能保留旧值。",
 "permit":"辅核 GPIO 许可，可与漏电 ADC 读数和连续越限帧数对照。",
 "debug_pin":"主核写入的 GPIO 状态。整机每 0.1 ms 读取一次，短脉冲请查逐帧记录。",
 "fw_enable":"主核写入的固件许可，最终使能还受硬件和整机联锁限制。",
 "watch0":"由 C 固件的 Watch(io, 0, …) 定义。内置程序记录 L1 电流参考值，单位 A。",
 "watch1":"由 C 固件的 Watch(io, 1, …) 定义。内置程序记录 L1 电流参考值与 IINV 回读之差，单位 A。",
 "dsp_first_us":"首次封锁的绝对微秒时刻。未发生时留空。",
 "dsp_trip":"当前双 DSP 封锁原因。0 表示没有封锁。",
 "sun":"两路光伏相对光照，1 为标称工况。",
 "inv_duty":"调制量 m = 2D − 1，有功脉宽占比为 |m|。此处 D 以百分比显示，封锁时留空。",
 "tx":"辅核发出的心跳总帧数。链路故障时仍可发送。",
 "rx":"主核实际收到的心跳总帧数，包含设定的单程传输延迟。",
}
HINT_BY_KIND={
 "LCL 周期表":"按 C 求解子步累计电流平方，再对约一个工频周期取平均并开方。窗口取最接近一个周期的整记录点数。",
 "开关状态":"1 表示对应通路导通或处于该状态。放大到 500 µs/div 或更细可见实际 PWM 边沿。",
 "驱动后等效占空比":"传播延时后的占空比估算，桥臂按总电流方向近似修正死区。实际通断由逐相开关状态决定。封锁时留空，不代表栅极电压。",
 "调理输出":"按调理增益、偏置与等效低通得到 ADC 引脚电压，取整机记录时刻。",
 "锁存电压":"最近一次已发布转换在采样结束时锁存的电压，量化前保留。与当下引脚电压可能不同。",
 "转换寄存器":"ADC 量化后的无符号整数。以最近一次已发布的转换为准，首帧之前留空。",
 "工程量":"由 ADC 原码、参考电压、传递增益和零点换算，固件停顿时可能保持上次值。",
 "生效占空比":"计数归零并装载后按 CMP / TOP 换算。封锁或未投入时留空，不表示逐开关脉冲。",
 "生效比较值":"计数器中实际装载的 CMP。待装载的影子值可在逐帧调试中查看。",
 "继电器命令":"线圈驱动命令。与相同继电器的触点反馈配对可测机械延迟。",
 "触点反馈":"机械触点状态，按继电器延迟和故障模型更新。",
 "实际使能":"经过硬件联锁后的使能状态，可与使能请求比较。",
 "使能请求":"整机任务发出的命令，实际使能单独记录。",
 "操作请求":"整机任务收到的操作请求，按状态机周期消费。",
}
LCL_CURRENTS = ("bridge_a","cf_a","grid_a")
LCL_METERS = ("l1_rms","cf_rms","l2_rms","grid_w")
LCL_VOLTAGES = ("bridge_v","l1_v","lcl_v","cf_v","rd_v","l2_v","inv_out_v","grid_v")
LCL_PROBES = LCL_CURRENTS + ("lcl_v","cf_v","bridge_v","grid_v","grid_inst_w")
QUICK = {
 "LCL 三支路电流": LCL_CURRENTS,
 "LCL 三路有效值": LCL_METERS,
 "LCL 电压与压降": LCL_VOLTAGES,
 "电网电压与电流": ("grid_v","grid_a","grid_inst_w","grid_w"),
 "电网电压与 L1 采样": ("grid_v","pin_vg","bridge_a","pin_iinv"),
 "L1 电流到 PWM": ("bridge_a","pin_iinv","adc_iinv","i_read","inv_duty"),
 "电流控制与 PWM": ("bridge_a","i_read","watch0","watch1","inv_duty"),
 "主辅 GPIO 与使能": ("debug_pin","fw_enable","permit","dc_enabled","ac_enabled"),
 "比较四路占空比": ("bdc_duty","inv_duty","pv1_duty","pv2_duty"),
 "并网命令与反馈": ("grid_relay_cmd","grid_relay","ac_request","ac_enabled"),
}
ALIASES={
 "IINV":"逆变电流 逆变电感电流 桥侧电流 L1 iL1 Iac RSH_INV",
 "grid_a":"电网电流 并网电流 网侧电感电流 网侧电流 Igrid iL2 Grid_L",
 "cf_a":"滤波电容电流 电容支路电流 iCf Rd电流",
 "cf_v":"电容电压 uCf",
 "rd_v":"阻尼电压 uRd",
 "inv_out_v":"逆变输出电压 INV_L1 继电器前电压",
 "lcl_v":"滤波中点电压 uX",
 "l1_v":"L1电压 uL1",
 "l2_v":"L2电压 uL2",
 "VG":"Vac Vgrid 电网电压 电网L对N",
 "VBUS":"直流母线电压 母线 Vdc",
 "ILEAK":"漏电流 RCD 残余电流",
 "IBAT":"电池电流 BDC",
 "IB1":"PV1电流 光伏1",
 "IB2":"PV2电流 光伏2",
 "VPV1":"光伏1电压",
 "VPV2":"光伏2电压",
}
# Device designators on the live single-phase schematic only.
DRIVE_PINS = {
    **{f"QPV{i}":f"pv{i}_gate" for i in (1,2)},
    **{f"Q{i}": f"bdc{(i+1)//2}_" + ("gate" if i%2 else "low_gate") for i in range(1,9)},
    **{f"QH{i}":f"qh{i}_gate" for i in range(1,7)},
}

def drive_pod(signals):
    """Physical gates first. Fill unused digital inputs with interlocks."""
    keys=(*DRIVE_PINS.values(),"trip","dc_enabled","ac_enabled","grid_relay","fw_enable","permit")
    return [k for k in keys if k in signals][:16]

def path_keys(code,signals):
    return tuple(k for k in PATHS[code][1:] if k in signals)

def show_unit(key,unit):
    if unit:return unit
    if key.startswith("watch"):return "变量"
    return "0 / 1"

def compact(s):
    return re.sub(r"[\s_·/.-]+","",s.casefold())

@dataclass(frozen=True)
class Signal:
    key:str
    name:str
    unit:str
    group:str
    kind:str
    channel:str
    source:str
    tip:str
    terms:str

    def matches(self,query):
        return all(compact(x) in self.terms for x in query.split())

def entries(tr):
    pins=tr.r.get("mcu",{}).get("pins",{})
    result={}
    for group,subgroups in CATEGORY.items():
        if group == "功率大信号" and "storage_v" in tr.signals:
            from .network_bridge import LABELS
            subgroups = {**subgroups, "网络闭环": tuple(LABELS)}
        for kind,keys in subgroups.items():
            for k in keys:
                if k not in tr.signals:continue
                label,u,_=tr.signals[k]
                code=PATH_OF.get(k,"")
                pin=pins.get(code)
                source=kind
                if code and group!="功率大信号":
                    source=code
                    if pin:
                        core="辅" if pin.get("role")=="aux" else "主"
                        source+=f" · {core} {pin['pin']} / {pin['lane']}{pin['rank']}"
                tip=HINTS.get(k,HINT_BY_KIND.get(kind,f"{kind} · {label}，以整机记录时刻为准。"))
                if kind=="工程量" and "dsp" not in tr.cfg:
                    tip="由最近一次转换反算的物理值。失效时请同时检查采样有效标志。"
                alias=ALIASES.get(code or k,"")
                if code:alias+=" "+PATHS[code][0]
                if group=="采样小信号":alias+=" ADC 模拟量 引脚 运放 小信号"
                if group.startswith("数字 IO"):alias+=" GPIO 开关量 数字量 逻辑 数字"+group[-2:]
                if k.endswith("_gate"):
                    alias+=" 栅极 PWM 驱动 门极 逻辑"
                    tip="1 表示驱动有效，0 表示关闭。已计入模型的驱动延时、死区和封锁。二极管续流不代表驱动有效。"
                elif group=="PWM 输出":alias+=" 比较 CMP 占空比"
                if k.startswith("bdc") and k.endswith("_a"):alias+=" 电池电感电流 BDC相电流"
                if k in ("pv1_a","pv2_a"):alias+=" PV电感电流 Boost电流"
                if k in ("bus_ripple_v","cap_a","cap_rms"):alias+=" 母线电容纹波 Cdc" 
                if k in ("grid_relay_cmd","grid_relay"):alias+=" 并网继电器"
                if k in ("bat_relay_cmd","bat_relay"):alias+=" 电池继电器"
                name=label
                if code and group not in ("功率大信号",):
                    name=PATHS[code][0]+" · "+{"调理输出":"调理输出","锁存电压":"锁存","转换寄存器":"原码","工程量":"回读"}[kind]
                terms=compact(" ".join([k,label,name,code,group,source,kind,u,alias]))
                result[k]=Signal(k,name,show_unit(k,u),group,kind,code,source,tip,terms)
    return result

def export_csv(file,tr,keys,window=None,stride=1):
    """Export raw numeric scope data including missing conversions as blank cells."""
    import numpy as np
    if not keys or any(k not in tr.signals for k in keys):
        raise ValueError("请先选择有效的观测信号。")
    with open(file,"w",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["时间 / ms"]+[tr.signals[k][0]+(" / "+tr.signals[k][1] if tr.signals[k][1] else "")+f" [{k}]" for k in keys])
        lo,hi=window or (0,tr.stop)
        samples=slice(lo+(-lo)%stride,hi+1,stride)
        data=np.column_stack([tr.a[samples,0]]+[tr.signals[k][2][samples] for k in keys])
        for row in data:
            writer.writerow([f"{x:.12g}" if math.isfinite(x) else "" for x in row])
