"""First-principles, steady-state screening for the power topology on the canvas."""
from __future__ import annotations

import math

from .balance_corners import CORNER_FIELDS
from .balance_model import BALANCE_FIELDS
from .isolated_battery import ISOLATED_FIELDS, calculate_isolated_battery
from .power_options import (BATTERY_TOPOLOGIES, SWITCH_NAMES, active_grid_control, conduction_loss,
                            grid_branch_power, grid_control_names,
                            split_link_design_offset_v, split_link_offset_v)


def field(key, label, unit, default, note="", minimum=0., maximum=1e9):
    return {"key":key, "label":label, "unit":unit, "default":default, "note":note,
            "minimum":minimum, "maximum":maximum}


P=field("power_w","输出有功","W",6000,"方向见对应算例。",.01)
BUS=field("bus_v","直流母线中心值","V",420,"母线平均平方值的平方根。",.01)
CAP=field("bus_cap_uf","母线有效电容","µF",2720,"按最低有效容量输入或复核。",.01)
BUS_SWITCHING = (
    field("bus_esr_mohm", "母线电容组等效 ESR", "mΩ", 20,
          "按工作温度输入。三相两半母线的 ESR 之和。", 0, 500),
    field("bus_cap_rms_limit_a", "母线电容允许纹波电流", "A RMS", 35,
          "电容组限值。三相按每半母线电容组的限值。", .01),
    field("bus_ripple_limit_v", "全母线峰峰纹波限值", "V p-p", 25,
          "校核时包含电容电压变化与 ESR 电压。", .01),
)
PV_SWITCHING = (
    field("pv_input_cap_uf", "每路 PV 输入有效电容", "µF", 47, "LTspice 阵列端与 Boost 之间的旁路电容，在工作电压下取值。", .01, 100000),
    field("pv_input_esr_mohm", "PV 输入电容 ESR", "mΩ", 20, "LTspice 输入电容在开关频率下的等效串联电阻。", 0, 1000),
    field("pv_voc_ratio", "同工况开路电压 / MPP 电压", "倍", 1.2, "用于拟合 LTspice 阵列静态 I–V 曲线，两路按各自 MPP 缩放。", 1.03, 1.6),
    field("pv_phase_deg", "PV1 开关载波初相", "°", 0, "以分析时刻 t=0 为参考。", 0, 360),
    field("pv_mos_r_mohm", "PV 功率管热态 RDS(on)", "mΩ", 47),
    field("pv_e_uj", "PV 功率管实测 Eon＋Eoff", "µJ", 45, "按下方电压与电流工况给出。"),
    field("pv_e_ref_v", "PV 换流能量测试电压", "V", 400, minimum=.01),
    field("pv_e_ref_a", "PV 换流能量测试电流", "A", 10, minimum=.01),
    field("pv_core_w", "PV 每只电感磁芯损耗", "W", 1, "输入磁芯计算或热量测试值。"),
)
BDC_SWITCHING = (
    field("bdc_interleave", "BDC 交错方式", "—", 0, "均匀交错、同相或自定义相邻载波角。", 0, 2),
    field("bdc_phase_step_deg", "BDC 自定义相邻载波角", "°", 90, "选择自定义交错时使用。", 0, 360),
    field("bdc_phase_deg", "BDC 首相载波初相", "°", 0, "后续各相均匀错开。", 0, 360),
    field("dc_mos_r_mohm", "BDC 功率管热态 RDS(on)", "mΩ", 47),
    field("dc_e_uj", "BDC 单次换流 Eon＋Eoff", "µJ", 110, "一个载波周期的有效换流组。"),
    field("dc_e_ref_v", "BDC 换流能量测试电压", "V", 400, minimum=.01),
    field("dc_e_ref_a", "BDC 换流能量测试电流", "A", 20, minimum=.01),
    field("dc_core_w", "BDC 每只电感磁芯损耗", "W", 1.5, "输入磁芯计算或热量测试值。"),
)
AC_SWITCHING = (
    field("ac_phase_deg", "逆变载波初相", "°", 0, "相对 t=0 的载波角，与工频相角分开。", 0, 360),
    field("ac_core_w", "并网每相 LCL 两只电感磁芯损耗", "W", 1.5,
          "每相 L1 和 L2 的损耗合计。"),
    field("grid_inverter_control", "逆变电流控制", "—", 0, "PCS 交流端送电时使用。", 0, 2),
    field("grid_rectifier_control", "整流电流控制", "—", 0, "PCS 交流端吸收有功时使用。", 0, 2),
    field("grid_control_bw_hz", "电流环目标带宽", "Hz", 0, "PR 和 dq PI 的整定输入。0 表示自动。"),
)
IGBT_FIELDS = (
    field("switch_device", "功率开关器件类型", "—", 0, "本工况统一选择 MOSFET 或 IGBT。", 0, 1),
    field("igbt_vce_v", "IGBT 导通线性截距 VCE0", "V", 1.15, "热态 VCE–IC 曲线的线性截距。"),
    field("igbt_r_mohm", "IGBT 热态斜率电阻", "mΩ", 18),
    field("igbt_diode_v", "反并联二极管热态截距", "V", .9),
    field("igbt_diode_mohm", "反并联二极管热态斜率电阻", "mΩ", 14),
)
GRID=(
    field("grid_v","交流电压有效值","V",230,"以 PCC L/N 电压为参考。",.01),
    field("grid_hz","交流频率","Hz",50,"并网工频。",.01),
    field("pf","位移功率因数","—",1,"感性无功送出为正。",.1,1),
    field("grid_limit_a","交流电流限值","A RMS",30,"外部整定或设计上限。",.01),
    field("ac_fs_khz","单器件 PWM 频率","kHz",24,"一阶纹波采用每个器件周期。",.01),
    field("ac_l1_uh","桥侧电感 L1","µH",600,"用热态偏置下的有效电感。",.01),
    field("ac_l2_uh","电网侧电感 L2","µH",250,"含需要一起评估的外部电网电感。",.01),
    field("ac_cf_uf","LCL 支路电容 C","µF",4.7,"交流额定及耐压需另校核。",.001),
    field("ac_rd_ohm","LCL 支路串联阻尼 R","Ω",2.2,"设置实效的低感阻尼。"),
    field("ac_copper_mohm","L1/L2 总 DCR","mΩ",45,"最坏热态或标称条件。"),
)
DC=(
    field("low_v","低压直流端电压","V",200,"PV 端或浮置电池端。",.01),
    field("dc_eta","升压效率假设","%",96,"只用于反推输入电流。",1,100),
    field("dc_i_limit","低压端电流限值","A",35,"输入或电池侧平均总电流。",.01),
    field("dc_fs_khz","每相切换频率","kHz",40,"每个电感周期。",.01),
    field("dc_l_uh","每相电感","µH",330,"用工作电流和温度下的 L。",.01),
    field("dc_dcr_mohm","每相电感 DCR","mΩ",12,"热态电阻。"),
)
DEVICE=(
    field("mos_v","功率器件额定阻断电压","V",650,"MOSFET 用 VDS，IGBT 用 VCES。",.01),
    field("peak_allow_pct","允许电压占额定比例","%",80,"工程降额目标。",1,100),
    field("overshoot_v","换流尖峰预算","V",70,"由实测或寄生模型回填。"),
    field("mos_r_mohm","热态 RDS(on)","mΩ",47,"按数据表与温度修正。"),
    field("e_uj","Eon＋Eoff 参考能量","µJ",174,"一个有效开关元件、一个完整周期的合计。"),
    field("e_ref_v","能量测试电压","V",400,"以数据手册同一工况为准。",.01),
    field("e_ref_a","能量测试电流","A",33.5,"能量随 V、I 线性缩放作筛查。",.01),
    field("amb_c","散热入口温度","°C",45,"板附近空气温度。",-100,230),
    field("rtheta","等效器件热阻","K/W",2.5,"迭代温升与导通阻抗时更新。"),
    field("tj_max","设计结温上限","°C",125,"项目设计目标。",0,250),
)
REVERSE=field("phases","双向 DC/DC 相数","相",2,"每相按同一电感和均流条件。",1,4)
HERIC=field("aux_vf","旁路二极管导通压降","V",1.25,"给定状态的热态近似。")
PV_P=field("power_w","PV Boost 母线功率","W",3000,"送至高压 DC 母线的功率。",.01)
POWER_FIELDS={
    "pcs":[P,BUS,CAP,*DC,REVERSE,*GRID,*DEVICE],
    "single":[P,BUS,CAP,*GRID,*DEVICE],
    "heric":[P,BUS,CAP,*GRID,HERIC,*DEVICE],
    "pv":[PV_P,BUS,CAP,*DC,field("rectifier_v","整流器导通压降","V",1.3),*DEVICE],
    "battery":[P,BUS,CAP,*DC,REVERSE,*DEVICE],
}
TITLES={"pcs":"储能 PCS 双向功率链","single":"单相全桥并网","heric":"单相 HERIC 并网",
        "pv":"光伏 Boost 升压","battery":"电池双向 DC/DC"}

COUPLED_TITLES = {
    "dc_single": "直流耦合 · 单相 HERIC",
    "dc_three": "直流耦合 · 三相 T 型三电平",
    "ac_single": "交流耦合 · 单相 HERIC",
    "ac_three": "交流耦合 · 三相 T 型三电平",
}
PCC_POWER = field("power_w", "PCC 有功功率设定", "W", 6000,
                  "PCC 流向公用电网为正，电网流入为负。", -1e9)
PV_DC = (
    field("pv_power_w", "PV 两路 MPP 总输入功率", "W", 2000, "两路直流输入总和，0 表示光伏停机。"),
    field("pv1_share_pct", "PV1 输入功率占比", "%", 50, "剩余功率分配给 PV2。", 0, 100),
    field("pv_low_v", "PV1 MPP 电压", "V", 300, "按指定工况输入，应低于 PCS 母线。", .01),
    field("pv2_low_v", "PV2 MPP 电压", "V", 0, "输入 0 时取 PV1 的电压。"),
    field("pv_eta", "PV Boost 效率假设", "%", 97, "端口功率平衡及损耗预算。", 1, 100),
    field("pv_fs_khz", "PV Boost 开关频率", "kHz", 45, "一个电感周期。", .01),
    field("pv_l_uh", "PV Boost 每路电感", "µH", 560, "两路采用相同热态有效电感。", .01),
    field("pv_dcr_mohm", "PV 电感热态 DCR", "mΩ", 35, "计算绕组铜耗。"),
    field("pv_peak_i_limit", "PV 电感峰值电流限值", "A", 20, "按热态磁芯饱和和器件限值设定。", .01),
    field("pv_mos_v", "PV Boost 开关耐压", "V", 650, "开关额定击穿电压。", .01),
    field("pv_diode_v", "PV Boost 二极管耐压", "V", 650, "整流器额定反向耐压。", .01),
)
PV_AC = field("pv_power_w", "外部 PV 逆变器交流注入", "W", 2000,
              "交流并网端注入功率，按同相制、单位功率因数和公共耦合点计算。")
BATTERY_COUPLED = (
    *DC, REVERSE,
    field("dc_charge_eta", "电池降压充电效率假设", "%", 96, "由母线流入功率换算电池端接收功率。", 1, 100),
    field("dc_phase_peak_a", "电池电感每相峰值限值", "A", 28, "按热态磁芯饱和及器件限制设定。", .01),
    field("dc_mos_v", "电池 Buck/Boost 开关耐压", "V", 650, "同步半桥器件额定击穿电压。", .01),
)
GRID_COUPLED = (
    *GRID,
    field("grid_pcc_limit_a", "总并网口电流限值", "A RMS", 30, "PCC 总电流限制，含外部 PV 贡献。", .01),
)
HERIC_COUPLED = (
    HERIC,
    field("ac_bypass_v", "HERIC 交流旁路单管耐压", "V", 650, "两只反向串联旁路管的单管额定阻断电压。", .01),
)
T_TYPE = (
    field("ttype_np_imbalance_v", "中点最大偏移预算", "V", 15,
          "两半母线分别用 Vdc/2 ± 此偏移量作调制度及耐压包络。"),
    field("ttype_mid_v", "T 型中点管额定阻断电压", "V", 650, "中点双向开关的单管额定耐压。", .01),
    field("ttype_mid_r_mohm", "T 型中点管热态 RDS(on)", "mΩ", 55, "一只中点管的热态电阻。"),
    field("ttype_mid_e_uj", "中点管 Eon＋Eoff 参考能量", "µJ", 140, "参考电压、电流使用并网级的通用开关能量参考条件。"),
)


def _coupled_fields(coupled_to_dc, three_phase):
    topology_fields = [PCC_POWER, BUS, CAP, *(PV_DC if coupled_to_dc else (PV_AC,)),
                       *BATTERY_COUPLED, *GRID_COUPLED, *(T_TYPE if three_phase else HERIC_COUPLED), *DEVICE]
    definitions = {
        "low_v": {"label": "电池端电压", "note": "双向 Buck/Boost 的低压端。"},
        "dc_eta": {"label": "电池升压放电效率假设", "note": "由母线要求功率反推电池放电功率。"},
        "dc_i_limit": {"label": "电池端双向电流限值", "note": "对电池端平均电流的绝对值判定。"},
        "grid_limit_a": {"label": "PCS 支路电流限值", "note": "并网变换级的交流支路限值。"},
        "pf": {"note": "PCS 并网支路基波位移功率因数幅值。按正无功约定计算。"},
        "mos_v": {"label": "并网级主开关额定阻断电压"},
    }
    if three_phase:
        topology_fields.extend((*BALANCE_FIELDS, *CORNER_FIELDS))
        three_phase_defaults = {
            "bus_v": 800, "bus_cap_uf": 1200, "pv_low_v": 500,
            "low_v": 350, "dc_l_uh": 560, "grid_v": 400, "grid_limit_a": 16,
            "grid_pcc_limit_a": 16, "ac_fs_khz": 40, "dc_mos_v": 1200,
            "pv_mos_v": 1200, "pv_diode_v": 1200, "mos_v": 1200,
        }
        for key, value in three_phase_defaults.items():
            definitions.setdefault(key, {})["default"] = value
        definitions["grid_v"].update(label="三相交流线电压", note="PCC 线间电压 L-L 有效值。")
        definitions["bus_cap_uf"].update(label="全母线串联等效电容", note="两只相同半母线电容串联后的等效容量。")
    return [{**item, **definitions.get(item["key"], {})} for item in topology_fields]


for coupled_topology in COUPLED_TITLES:
    POWER_FIELDS[coupled_topology] = _coupled_fields(coupled_topology.startswith("dc_"),
                                                     coupled_topology.endswith("_three"))
TITLES.update(COUPLED_TITLES)

for topology, fields in POWER_FIELDS.items():
    if topology in ("pcs", "single", "heric"):
        fields[0] = PCC_POWER
    if topology == "pcs":
        fields.extend(item for item in BATTERY_COUPLED if item["key"] in ("dc_charge_eta", "dc_phase_peak_a"))
    fields[3:3] = BUS_SWITCHING
    fields.extend(IGBT_FIELDS)
    if topology in COUPLED_TITLES:
        fields.append(field("battery_topology", "电池变换级拓扑", "—", 0,
                            "同步 Buck/Boost、DAB 或 CLLC。", 0, 2))
        fields.extend(ISOLATED_FIELDS)
        fields.extend((
            field("cllc_cr_hv_esr_mohm", "CLLC 高压侧谐振电容热态 ESR", "mΩ", 10),
            field("cllc_cr_lv_esr_mohm", "CLLC 电池侧谐振电容热态 ESR", "mΩ", 6),
        ))
    if topology == "pv" or topology.startswith("dc_"):
        fields.extend(PV_SWITCHING)
    if topology.startswith("dc_"):
        fields.extend((
            field("pv2_phase_deg", "PV2 相对 PV1 载波角", "°", 180,
                  "两路共用频率输入，调整相位可检查母线纹波。", 0, 360),
            field("pv_rectifier_v", "PV 整流二极管热态压降", "V", 1.3),
        ))
    if topology not in ("pv", "single", "heric"):
        fields.extend(BDC_SWITCHING)
    if topology not in ("pv", "battery"):
        fields.extend(AC_SWITCHING)
    if topology == "heric" or topology.endswith("_single"):
        fields.append(field("ac_bypass_r_mohm", "HERIC 旁路管热态 RDS(on)", "mΩ", 47))


def power_field_stage(key):
    if key.startswith("balance_"):
        return "balance"
    if key == "power_w" or key.startswith("bus_"):
        return "system"
    if key.startswith(("pv_", "pv1_", "pv2_")):
        return "pv"
    if key.startswith(("low_", "dc_", "bdc_", "iso_", "dab_", "cllc_")) or key in ("phases", "rectifier_v", "battery_topology"):
        return "battery"
    if key.startswith(("grid_", "ac_", "ttype_")) or key in ("pf", "aux_vf"):
        return "grid"
    return "device"


def default_power(topology):
    return {x["key"]:x["default"] for x in POWER_FIELDS[topology]}


def finite_values(topology, values):
    if topology not in POWER_FIELDS:
        raise ValueError("功率拓扑无法识别。")
    if not isinstance(values,dict):
        raise ValueError("参数应为键和值。")
    result={}
    for item in POWER_FIELDS[topology]:
        raw=values.get(item["key"],item["default"])
        if isinstance(raw,bool):
            raise ValueError(item["label"]+"请输入数值。")
        try:
            n=float(raw)
        except (ValueError,TypeError,OverflowError) as error:
            raise ValueError(item["label"]+"请输入数值。") from error
        if not math.isfinite(n) or not item["minimum"]<=n<=item["maximum"]:
            raise ValueError(f"{item['label']}应在 {item['minimum']:g}–{item['maximum']:g} {item['unit']}内。")
        if item["key"]=="phases" and n!=int(n):
            raise ValueError("双向 DC/DC 相数请输入整数 1–4。")
        if item["key"] in ("battery_topology", "switch_device", "bdc_interleave", "balance_enabled",
                            "grid_inverter_control", "grid_rectifier_control") and n != int(n):
            raise ValueError(f"{item['label']}请选择有效选项。")
        result[item["key"]]=n
    return result


class Result:
    def __init__(self, title):
        self.stage = None
        self.data={"title":title,"metrics":[],"checks":[],"components":[],"derivation":[],
                   "transfer":[],"frequency":[],"x_label":"负载占比 (%)","y_label":"电流 (A)"}

    def _append(self, group, row):
        if self.stage:
            row["stage"] = self.stage
        self.data[group].append(row)

    def metric(self,label,value,unit,note):
        self._append("metrics", {"label":label,"value":value,"unit":unit,"note":note})

    def check(self,label,ok,detail,state=None):
        self._append("checks", {"label":label,"state":state or ("pass" if ok else "fail"),"detail":detail})

    def component(self,ref,value,note):
        self._append("components", {"ref":ref,"value":value,"note":note})

    def explain(self,title,text):
        self._append("derivation", {"title":title,"text":text})


def ac_stage(v,r,heric,first_switch=1):
    power,vg,pf,fgrid = (v[k] for k in ("power_w","grid_v","pf","grid_hz"))
    bus=v["bus_v"]
    l1,l2,c = v["ac_l1_uh"]*1e-6,v["ac_l2_uh"]*1e-6,v["ac_cf_uf"]*1e-6
    fs,w=v["ac_fs_khz"]*1000,2*math.pi*fgrid
    apparent=abs(power)/pf
    imag=apparent*math.sqrt(max(0,1-pf**2))
    i=complex(power,-imag)/vg
    rms=abs(i)
    vbr=abs(vg+complex(v["ac_copper_mohm"]*1e-3,w*(l1+l2))*i)
    mod=math.sqrt(2)*vbr/bus
    ripple=bus/(4*l1*fs) if power else 0.
    bridge_peak=math.sqrt(2)*rms+ripple/2
    fr=math.sqrt((l1+l2)/(l1*l2*c))/(2*math.pi)
    vc=apparent/(w*v["bus_cap_uf"]*1e-6)
    cap_rms=apparent/(math.sqrt(2)*bus)
    hi=math.sqrt(bus**2+vc)
    lo=math.sqrt(max(0.,bus**2-vc))
    mean_current = 2*math.sqrt(2)*rms/math.pi
    mean_square = rms**2+ripple**2/12
    bridge_cond = 2 * conduction_loss(v, mean_current, mean_square, v["mos_r_mohm"], diode=power < 0)
    auxiliary=0.
    if heric:
        # In the ideal zero-vector model, |m sin θ| is the active fraction.
        # A diode in each bypass direction conducts during the zero interval.
        bypass_mean=math.sqrt(2)*rms*max(0,2/math.pi-min(mod,1.)/2)
        auxiliary = (conduction_loss(v, bypass_mean, rms*bypass_mean, 0., diode=True)
                     if v["switch_device"] == 1 else bypass_mean*v["aux_vf"])
        r.metric("HERIC 旁路平均整流电流",bypass_mean,"A","PF≈1 的零矢量占用筛查。超前／滞后角工况需开关时域验证。")
        r.metric("HERIC 旁路二极管功耗分配",auxiliary,"W","近似正向压降乘平均整流电流。")
        if v["switch_device"] == 1:
            auxiliary += conduction_loss(v, bypass_mean, rms * bypass_mean, v.get("ac_bypass_r_mohm", 0))
        r.component("QH5/QH6" if r.stage == "grid" else "Q5/Q6",
                    f"{v['ac_bypass_v']:g} V" if r.stage == "grid" else "双向交流旁路",
                    "零矢量自由续流，核实驱动互锁与反向状态。")
    sw=2*v["e_uj"]*1e-6*fs*bus/v["e_ref_v"]*(2*math.sqrt(2)*rms/math.pi)/v["e_ref_a"]
    copper=rms**2*v["ac_copper_mohm"]*1e-3
    loss=bridge_cond+sw+copper+auxiliary
    r.metric("交流视在功率",apparent,"VA","P/PF，忽略电流谐波。")
    r.metric("交流电流有效值",rms,"A RMS","并网点基波。")
    r.metric("桥臂峰值电流",bridge_peak,"A","基波峰值加半个桥侧纹波。")
    r.metric("调制度",mod,"—","合成工频阻抗压降后求峰值。")
    r.metric("桥侧电感峰峰纹波",ripple,"A p-p","桥差模 0/Vdc 局部最大波形，按器件周期保守计算。")
    r.metric("LCL 无阻尼谐振频率",fr,"Hz","有效 L、C 与站点电感联合影响。")
    r.metric("滤波电容 50/60 Hz 电流",w*c*vg,"A RMS","按 PCC 电压近似。")
    r.metric("母线 2f 纹波",hi-lo,"V p-p","输入功率近似恒定且只计工频脉动。")
    r.metric("母线最高电压",hi,"V","稳态 2f 正峰，负载突卸需独立验收。")
    r.metric("母线电容 2f 电流",cap_rms,"A RMS","忽略开关频谱与分支分流。")
    r.metric("交流支路估算损耗",loss,"W","半导体导通、开关、铜耗和可选旁路部分。")
    r.metric("桥器件结温筛查",v["amb_c"]+v["rtheta"]*(bridge_cond+sw)/2,"°C",
             "用桥总通态与开关损耗的一半作为单器件保守分配。")
    r.check("基波调制度",mod<=.95,f"m={mod:.4f}，工程目标≤0.95。")
    r.check("PCS 并网支路电流" if r.stage == "grid" else "PCC 电流",rms<=v["grid_limit_a"],
            f"{rms:.3f} A RMS，限值 {v['grid_limit_a']:g} A RMS。")
    r.check("LCL 谐振位置",10*fgrid<fr<.5*fs,f"{fr:.1f} Hz，筛查窗 {10*fgrid:g}–{.5*fs:g} Hz；闭环稳定性待验证。")
    r.check("母线平方电压包络",bus**2>vc,"2f 能量包络最低项需大于零。")
    r.check("桥器件结温",v["amb_c"]+v["rtheta"]*(bridge_cond+sw)/2<=v["tj_max"],"按实测 Rθ、热态 RDS 与开关能量回填。")
    r.component("QH1–QH4" if r.stage == "grid" else f"Q{first_switch}–Q{first_switch+3}",
                f"{v['mos_v']:g} V 功率管",
                "校核栅驱、换流、过冲和反向导通。")
    r.component("L1 / L2",f"{v['ac_l1_uh']:g} / {v['ac_l2_uh']:g} µH","按饱和、热态 DCR、额定电流和工差选型。")
    r.component("Cf / Rd",f"{v['ac_cf_uf']:g} µF / {v['ac_rd_ohm']:g} Ω","串联阻尼。需要实物频响和功耗。")
    r.explain("并网电流与调制度",f"S=|P|/PF={apparent:.3f} VA，I=(P−jQ)/V_grid，V_bridge=V_grid+(R+jω(L1+L2))I。m=√2·|V_bridge|/V_dc。")
    r.explain("母线能量与 LCL","单相瞬时功率的二倍频振幅为 S。电容能量积分给出 V²=Vdc²±S/(ωC)。LCL 无阻尼谐振为 √[(L1+L2)/(L1L2Cf)]/(2π)。")
    r.explain("损耗及口径","桥导通用选定器件的通态曲线，开关以两个有效换流组、正弦整流平均电流和测试能量作筛查。"
              "分项页按导通状态细分各器件。死区、ZVS、交叉导通、磁芯损耗和结温需结合实测或器件模型。")
    r.data["transfer"]=[[x,rms*x/100] for x in range(0,101,5)]
    r.data["y_label"]="并网电流有效值 (A)"
    _lcl_response(v,r,l1,l2,c)
    return hi,loss


def _lcl_response(v,r,l1,l2,c):
    fgrid,fs=v["grid_hz"],v["ac_fs_khz"]*1000
    rd=v["ac_rd_ohm"]
    for n in range(121):
        f=fgrid*(max(fs*4,fgrid*10)/fgrid)**(n/120)
        s=2j*math.pi*f
        numerator=1+s*rd*c
        denominator=s*(l1+l2)*numerator+s**3*l1*l2*c
        gain=abs(numerator/denominator) if abs(denominator)>1e-20 else 1e20
        r.data["frequency"].append([f,20*math.log10(max(gain,1e-25))])
    r.explain("频响单位","功率页频响表示 LCL 差模输入电压至网侧电流的转导，以 dB re 1 A/V 表示。用于观察谐振，不包含控制器、PWM 和采样延时。")


def dc_stage(v,r,topology):
    bus,low,power=v["bus_v"],v["low_v"],v["power_w"]
    if low>=bus:
        raise ValueError("低压直流端必须小于高压母线，才适用此升压/同步双向模式。")
    n=v.get("phases",1)
    eta=v["dc_eta"]/100
    fs=v["dc_fs_khz"]*1e3
    l=v["dc_l_uh"]*1e-6
    boost=1-low/bus
    ripple=low*boost/(l*fs)
    av=power/(eta*low)/n
    current_pk=av+ripple/2
    rms=math.sqrt(av**2+ripple**2/12)
    copper=n*rms**2*v["dc_dcr_mohm"]*1e-3
    device_cond = conduction_loss(v, av, rms**2, v["mos_r_mohm"])
    freewheel = conduction_loss(v, av, rms**2, v["mos_r_mohm"], diode=True)
    cond = n * (device_cond*boost + (freewheel*(1-boost) if topology != "pv" else 0.))
    diode=power/bus*v.get("rectifier_v",0.)
    switching=n*v["e_uj"]*1e-6*fs*(bus/v["e_ref_v"])*(av/v["e_ref_a"])
    loss=cond+diode+switching+copper
    hot=v["amb_c"]+v["rtheta"]*(switching/n+max(device_cond, freewheel))
    r.metric("升压占空比",boost*100,"%","低侧开关导通占空。")
    if topology!="pv":
        charge_avg=v.get("charge_power_w",power)/low/n
        charge_rms=math.sqrt(charge_avg**2+ripple**2/12)
        charge_pk=charge_avg+ripple/2
        r.metric("降压占空比",(1-boost)*100,"%","高侧开关导通占空。")
        r.metric("电池充电电流",charge_avg*n,"A","按电池端给定充电功率独立筛查。")
        r.metric("降压每相电感有效值",charge_rms,"A RMS","电池端平均电流按各相均分，含三角纹波。")
        r.metric("降压每相电感峰值",charge_pk,"A","充电方向，平均值与半纹波叠加。")
        r.metric("降压电感铜耗",n*charge_rms**2*v["dc_dcr_mohm"]*1e-3,"W","各相采用给定热态 DCR。")
        r.check("电池充电电流",charge_avg*n<=v["dc_i_limit"],
                f"{charge_avg*n:.3f} A，限制 {v['dc_i_limit']:g} A。")
        r.check("充电连续导通假设",charge_avg>=ripple/2,
                f"每相平均 {charge_avg:.3f} A，半纹波 {ripple/2:.3f} A。")
    r.metric("低压端升压输入电流",av*n,"A","以所填的升压效率反推。")
    r.metric("升压每相电感峰峰纹波",ripple,"A p-p","理想伏秒平衡，不含相位不一致。")
    r.metric("升压每相电感有效值",rms,"A RMS","三角纹波均方叠加。")
    r.metric("升压每相电感峰值",current_pk,"A","均流条件。")
    r.metric("峰值储能",.5*l*current_pk**2,"J","磁芯需检查饱和、损耗及温度。")
    r.metric("直流支路估算总损耗",loss,"W","升压方向，含导通、开关、电感铜耗和可选整流压降。")
    r.metric("直流开关结温筛查",hot,"°C","把一相全部开关损耗和最大导通分配给一只管。")
    r.check("低压端电流",av*n<=v["dc_i_limit"],f"{av*n:.3f} A，限制 {v['dc_i_limit']:g} A。")
    r.check("连续导通假设",av>=ripple/2,f"每相平均 {av:.3f} A，半纹波 {ripple/2:.3f} A。")
    r.check("直流开关结温",hot<=v["tj_max"],f"{hot:.1f} °C，目标≤{v['tj_max']:g} °C。")
    inductors="L1" if topology=="pv" else ("Ldc1" if n==1 else f"Ldc1–Ldc{int(n)}")
    switches="Q1" if topology=="pv" else f"Q1–Q{2*int(n)}"
    r.component(inductors,f"{v['dc_l_uh']:g} µH / 相",f"热态峰值能力覆盖 {current_pk:.3f} A。")
    r.component(switches,f"{v['mos_v']:g} V", "开关耐压按母线、尖峰与降额检查。")
    if topology=="pv":
        r.component("D1",f"VF {v['rectifier_v']:g} V","检查反向耐压、整流尖峰及热态正向压降。")
    r.explain("升降压伏秒","升压 D=1−Vin/Vdc，降压高侧 D=Vin/Vdc。连续电感电流下 ΔIL=Vin·D/(Lfs)，IL,rms=√(IL,avg²+ΔIL²/12)。")
    r.explain("输入功率与器件损耗","升压 Iin=Pout/(ηVin)。计算总损耗时分别计导通、开关能量和 DCR。η 是独立假设，低负载 DCM 和双向换向需波形验证。")
    if topology!="pcs":
        r.data["transfer"]=[[x,av*n*x/100] for x in range(0,101,5)]
        r.data["y_label"]="低压端平均电流 (A)"
    return loss


def _withstand(v, r, label, stress, rated):
    margin = rated * v["peak_allow_pct"] / 100 - stress
    r.metric(label, stress, "V", "稳态阻断电压加换流过冲预算。")
    r.metric(label + "裕量", margin, "V", "允许降额电压减计算应力。")
    r.check(label, margin >= 0, f"额定 {rated:g} V，降额后裕量 {margin:.2f} V。")


def _ttype_losses(v, bus_half, imbalance, bridge_voltage, bridge_current, ripple):
    # Average steady-state PWM occupancy over one electrical period.
    outer_sum = midpoint_sum = 0.
    offset = split_link_offset_v(v)
    points = 180
    for step in range(points):
        angle = 2*math.pi*(step + .5)/points
        rotating = complex(math.cos(angle), math.sin(angle))
        instant_v = math.sqrt(2) * (bridge_voltage * rotating).real
        instant_i = math.sqrt(2) * (bridge_current * rotating).real
        rail = bus_half - offset * math.copysign(1., instant_v)
        active = min(1., abs(instant_v) / rail)
        mean_square = instant_i**2 + ripple**2/12
        current_abs = abs(instant_i)
        outer_sum += active * conduction_loss(v, current_abs, mean_square, v["mos_r_mohm"],
                                               diode=instant_i * instant_v < 0.)
        mid_device = conduction_loss(v, current_abs, mean_square, v["ttype_mid_r_mohm"])
        mid_return = conduction_loss(v, current_abs, mean_square, v["ttype_mid_r_mohm"], diode=True)
        midpoint_sum += (1-active) * (mid_device + mid_return)
    outer_conduction = 3 * outer_sum / points
    mid_conduction = 3 * midpoint_sum / points
    average_absolute_current = 2*math.sqrt(2)*abs(bridge_current)/math.pi
    energy_factor = 3 * v["ac_fs_khz"] * 1e3 * 1e-6 * (bus_half+imbalance) / v["e_ref_v"]
    energy_factor *= average_absolute_current / v["e_ref_a"]
    return outer_conduction + v["e_uj"] * energy_factor, mid_conduction + v["ttype_mid_e_uj"] * energy_factor


def _ttype_stage(v, r, power_ac, current):
    bus, half_bus = v["bus_v"], v["bus_v"] / 2
    imbalance = split_link_design_offset_v(v)
    if imbalance >= half_bus:
        raise ValueError("中点最大偏移必须小于直流母线电压的一半。")
    phase_voltage = v["grid_v"] / math.sqrt(3)
    f_grid, fs = v["grid_hz"], v["ac_fs_khz"] * 1000
    l1, l2, cap = v["ac_l1_uh"]*1e-6, v["ac_l2_uh"]*1e-6, v["ac_cf_uf"]*1e-6
    winding_r, damping = v["ac_copper_mohm"]*1e-3/2, v["ac_rd_ohm"]
    angular = 2j * math.pi * f_grid
    filter_node = phase_voltage + (winding_r + angular*l2)*current
    cap_current = filter_node / (damping + 1/(angular*cap)) if power_ac else 0.
    bridge_current = current + cap_current
    bridge_voltage = filter_node + (winding_r + angular*l1)*bridge_current
    modulation = math.sqrt(2)*abs(bridge_voltage)/(half_bus-imbalance)
    ripple = (half_bus+imbalance)/(4*l1*fs) if power_ac else 0.
    peak_current = math.sqrt(2)*abs(bridge_current) + ripple/2
    resonance = math.sqrt((l1+l2)/(l1*l2*cap))/(2*math.pi)
    outer_loss, mid_loss = _ttype_losses(v, half_bus, imbalance, bridge_voltage, bridge_current, ripple)
    filter_loss = 3*(winding_r*(abs(current)**2+abs(bridge_current)**2+ripple**2/12) + damping*abs(cap_current)**2)
    loss = outer_loss + mid_loss + filter_loss
    hot = v["amb_c"] + v["rtheta"]*max(outer_loss, mid_loss)/3

    r.metric("调制度", modulation, "—", "中心 SPWM。相桥臂基波峰值除以较低一侧半母线电压。")
    r.metric("桥侧电感峰峰纹波", ripple, "A p-p", "相邻电平最大间距为较高一侧半母线电压，按 D(1−D)≤1/4。")
    r.metric("桥臂峰值电流", peak_current, "A", "桥侧基波峰值加半个峰峰开关纹波。")
    r.metric("桥侧基波电流有效值", abs(bridge_current), "A RMS", "每相并网电流与滤波电容支路电流的相量和。")
    r.metric("滤波电容基波电流", abs(cap_current), "A RMS", "每相 Wye 接法滤波支路。")
    r.metric("LCL 无阻尼谐振频率", resonance, "Hz", "每相 LCL 元件，假定三相平衡。")
    r.metric("母线 2f 纹波", 0., "V p-p", "三相平衡正弦稳态的总瞬时功率恒定。")
    r.metric("母线最高电压", bus, "V", "仅按三相平衡稳态基波功率，暂态与开关包络由其他工况给定。")
    r.metric("母线电容 2f 电流", 0., "A RMS", "仅计三相平衡基波功率的二倍频分量。")
    r.metric("较高侧半母线电压", half_bus+imbalance, "V", "按偏移预算与已启用平衡桥的工作偏移绝对值取较大值。")
    r.metric("T 型外管估算总损耗", outer_loss, "W", "三相六只外管的导通及开关损耗。")
    r.metric("T 型中点管估算总损耗", mid_loss, "W", "三相六只中点管的导通及开关损耗。")
    r.metric("三相 LCL 铜耗及阻尼损耗", filter_loss, "W", "三相电感 DCR 和阻尼电阻预算。")
    r.metric("交流支路估算损耗", loss, "W", "外管、中点管及 LCL 支路的估算合计。")
    r.metric("桥器件结温筛查", hot, "°C", "较大的单相外管组或中点管组损耗分配给一只管。")
    r.check("基波调制度", modulation <= .95, f"m={modulation:.4f}，工程目标≤0.95。")
    r.check("LCL 谐振位置", 10*f_grid < resonance < .5*fs,
            f"{resonance:.1f} Hz，筛查窗 {10*f_grid:g}–{.5*fs:g} Hz。")
    r.check("桥器件结温", hot <= v["tj_max"], f"估算 {hot:.1f} °C，限值 {v['tj_max']:g} °C。")
    r.check("中点平衡与不平衡工况", False,
            "静态应力包含中点偏移包络。实际母线纹波和平衡支路见开关波形，负序与瞬态另行复核。", state="info")
    _withstand(v, r, "T 型外管耐压应力", bus+v["overshoot_v"], v["mos_v"])
    _withstand(v, r, "T 型中点管耐压应力", half_bus+imbalance+v["overshoot_v"], v["ttype_mid_v"])
    r.component("QA1/QA2、QB1/QB2、QC1/QC2", f"{v['mos_v']:g} V", "外管按全母线阻断。")
    r.component("QA3/QA4、QB3/QB4、QC3/QC4", f"{v['ttype_mid_v']:g} V", "反向串联中点管按较高侧半母线阻断。")
    r.component("Cdc+/Cdc−", f"{2*v['bus_cap_uf']:g} µF / 只", "按两个相同有效容量串联换算。")
    r.component("L1A/L2A、L1B/L2B、L1C/L2C", f"{v['ac_l1_uh']:g} / {v['ac_l2_uh']:g} µH",
                "桥侧及网侧电感，每相一组。")
    r.component("CfA/RdA、CfB/RdB、CfC/RdC", f"{v['ac_cf_uf']:g} µF / {damping:g} Ω", "每相串联阻尼支路。")
    r.explain("三相电流与调制", "V_phase=V_LL/√3，I_phase=(P−jQ)/(3V_phase)。逐相解 LCL 基波相量。"
              "中心 SPWM 指标 m=√2·|V_bridge,phase|/(Vdc/2−ΔV_mid)。零功率工况按并网变换级停机。")
    r.explain("三电平电感纹波与母线", "ΔI_pp,max=(Vdc/2+ΔV_mid)/(4L1fs)。三相平衡基波二倍频相加为零。"
              "中点偏移、谐波及瞬态需用实际开关状态和电容模型求解。")
    r.explain("三电平损耗筛查", "按中心 SPWM 电平占用积分导通损耗，零态计两只中点管通路。"
              "换流能量按每相一组外管与中点管、较高半母线电压和整流平均电流线性估算。"
              "参考 TI TIDA-01606 系统设计指南第 2.3.1 节 https://www.ti.com/lit/ug/tidue53j/tidue53j.pdf")
    _lcl_response(v, r, l1, l2, cap)
    return loss


def _coupled_pv(v, r, dc_coupled, bus_high, grid_voltage_factor):
    pv_power = v["pv_power_w"]
    if not dc_coupled:
        r.metric("外部 PV 逆变器出口有功", pv_power, "W", "交流耦合点注入。")
        r.metric("外部 PV 并网电流有效值", pv_power/grid_voltage_factor, "A RMS", "外部 PV 按单位功率因数。")
        r.explain("交流耦合边界", "PV 功率从独立逆变器的交流输出端计入。PCS 损耗边界从电池端到 PCS 并网端。")
        return pv_power

    bus, pv1_voltage = v["bus_v"], v["pv_low_v"]
    pv1_power = pv_power * v["pv1_share_pct"] / 100
    inputs = ((pv1_power, pv1_voltage), (pv_power-pv1_power, v["pv2_low_v"] or pv1_voltage))
    branches = []
    for index, (power, voltage) in enumerate(inputs, 1):
        if power and not .01 <= voltage < bus:
            raise ValueError(f"PV{index} 的 MPP 电压必须至少为 0.01 V，且低于 PCS 直流母线。")
        duty = max(0., 1-voltage/bus) if power else 0.
        current = power/voltage
        ripple = voltage*duty/(v["pv_l_uh"]*1e-6*v["pv_fs_khz"]*1e3)
        peak = current+ripple/2
        rms = math.sqrt(current**2+ripple**2/12)
        branches.append((duty, current, ripple, peak, rms))
        r.metric(f"PV{index} 输入功率", power, "W", "阵列侧 DC 功率。")
        r.metric(f"PV{index} Boost 占空比", duty*100, "%", "按该路 MPP 电压和名义母线算伏秒。")
        r.metric(f"PV{index} 输入平均电流", current, "A", f"RPV{index} 测点，按该路输入功率计算。")
        r.metric(f"PV{index} 电感峰峰纹波", ripple, "A p-p", "连续导通近似。")
        r.metric(f"PV{index} 电感峰值电流", peak, "A", "输入平均电流加半个峰峰纹波。")
        r.check(f"PV{index} 电感峰值", peak <= v["pv_peak_i_limit"], f"{peak:.3f} A，限值 {v['pv_peak_i_limit']:g} A。")
        r.check(f"PV{index} 连续导通", current >= ripple/2, f"平均 {current:.3f} A，半纹波 {ripple/2:.3f} A。")
        r.component(f"LPV{index}", f"{v['pv_l_uh']:g} µH", f"按输入工况的 {peak:.3f} A 峰值筛查。")
    output = pv_power * v["pv_eta"]/100
    loss = pv_power-output
    copper = sum(branch[4]**2 for branch in branches)*v["pv_dcr_mohm"]*1e-3
    r.metric("PV 阵列 MPP 输入功率", pv_power, "W", "两路阵列侧 DC 功率之和。")
    r.metric("PV Boost 母线输出功率", output, "W", "送入公共直流母线。")
    r.metric("PV Boost 估算损耗", loss, "W", "采用输入的效率做总损耗预算。")
    r.metric("PV Boost 升压占空比", max(branch[0] for branch in branches)*100, "%", "两路运行值取最大。")
    r.metric("PV 阵列平均电流", sum(branch[1] for branch in branches), "A", "PV1、PV2 平均电流之和。")
    r.metric("PV Boost 电感峰峰纹波", max(branch[2] for branch in branches), "A p-p", "两路电感纹波取最大。")
    r.metric("PV Boost 电感峰值", max(branch[3] for branch in branches), "A", "两路电感峰值取最大。")
    r.metric("PV Boost 电感有效值", max(branch[4] for branch in branches), "A RMS", "两路电感有效值取最大。")
    r.metric("PV Boost 电感铜耗", copper, "W", "两只电感的铜耗之和。")
    r.check("PV Boost 铜耗与效率预算", copper <= loss, f"铜耗 {copper:.3f} W，总预算 {loss:.3f} W。")
    _withstand(v, r, "PV Boost 功率管耐压应力", bus_high+v["overshoot_v"], v["pv_mos_v"])
    _withstand(v, r, "PV Boost 二极管反向耐压应力", bus_high+v["overshoot_v"], v["pv_diode_v"])
    r.component("QPV1/QPV2、DPV1/DPV2", f"{v['pv_mos_v']:g} / {v['pv_diode_v']:g} V",
                "分别核对开关尖峰和整流器反向应力。")
    r.explain("PV Boost 伏秒与功率", "两路按各自的 MPP 电压及分配功率计算，沿用相同电感、频率及效率。"
              "每路 D=1−V_PV/V_dc，ΔI_L=V_PV·D/(Lfs)，P_PV,dc=η_PV·P_PV,in。")
    return output


def _coupled_battery(v, r, bus_power, bus_high):
    bus, low = v["bus_v"], v["low_v"]
    topology = BATTERY_TOPOLOGIES[int(v["battery_topology"])]
    power = bus_power/(v["dc_eta"]/100) if bus_power >= 0 else bus_power*v["dc_charge_eta"]/100
    current = power/low
    if topology != "buck_boost":
        r.metric("电池运行方向", "放电" if power > 0 else "充电" if power < 0 else "待机",
                 "—", f"{topology.upper()} 工作点，放电为正。")
        r.metric("电池母线侧有功功率", bus_power, "W", "隔离模块高压侧，放电为正。")
        r.metric("电池端有功功率", power, "W", "按方向使用设定的放电或充电效率。")
        r.metric("电池端平均电流", current, "A", "电池直流端口平均值，放电为正。")
        r.metric("电池变换级估算损耗", power-bus_power, "W", "方向效率预算。逐项损耗见频率与损耗页。")
        r.check("电池端双向电流", abs(current) <= v["dc_i_limit"],
                f"{current:.3f} A，幅值限值 {v['dc_i_limit']:g} A。")
        isolated = calculate_isolated_battery(topology, v, bus_power, power, bus_high_v=bus_high)
        for section in ("metrics", "checks", "components", "derivation"):
            r.data[section].extend(isolated[section])
        r.data["isolated_battery"] = isolated["state"]
        peak = isolated["state"]["low_switch_peak_a"]
        r.check("隔离模块电池侧峰值电流", peak <= v["dc_phase_peak_a"],
                f"{peak:.3f} A，设定峰值限值 {v['dc_phase_peak_a']:g} A。")
        return power
    if low >= bus:
        raise ValueError("电池端电压必须低于直流母线，才适用双向同步 Buck/Boost。")
    phases = int(v["phases"])
    loss = power-bus_power
    avg = abs(current)/phases
    duty_buck = low/bus
    ripple = low*(1-duty_buck)/(v["dc_l_uh"]*1e-6*v["dc_fs_khz"]*1e3) if power else 0.
    rms = math.sqrt(avg**2+ripple**2/12)
    peak = avg+ripple/2
    copper = phases*rms**2*v["dc_dcr_mohm"]*1e-3
    direction = "放电 / Boost" if power > 0 else "充电 / Buck" if power < 0 else "待机"
    r.metric("电池运行方向", direction, "—", "电池端及母线侧均按放电为正。")
    r.metric("电池母线侧有功功率", bus_power, "W", "PCS 母线功率按电池放电为正。")
    r.metric("电池端有功功率", power, "W", "按方向使用放电或充电效率。")
    r.metric("电池端平均电流", current, "A", "电池放电为正。")
    r.metric("电池升压占空比", (1-duty_buck)*100, "%", "低侧开关导通时间比，放电方向。")
    r.metric("电池降压占空比", duty_buck*100, "%", "高侧开关导通时间比，充电方向。")
    r.metric("电池每相电感峰峰纹波", ripple, "A p-p", "同一电压点的双向理想伏秒。")
    r.metric("电池每相电感有效值", rms, "A RMS", "三角波用均方叠加。")
    r.metric("电池每相电感峰值", peak, "A", "电池支路各相电流均分。")
    r.metric("电池 Buck/Boost 估算损耗", loss, "W", "采用方向对应的效率做总损耗预算。")
    r.metric("电池各相电感铜耗合计", copper, "W", "电池变换级损耗预算中的一项。")
    r.check("电池端双向电流", abs(current) <= v["dc_i_limit"], f"{current:.3f} A，幅值限值 {v['dc_i_limit']:g} A。")
    r.check("电池电感每相峰值", peak <= v["dc_phase_peak_a"], f"{peak:.3f} A，限值 {v['dc_phase_peak_a']:g} A。")
    r.check("电池变换级连续导通", avg >= ripple/2, f"每相平均幅值 {avg:.3f} A，半纹波 {ripple/2:.3f} A。")
    r.check("电池变换级铜耗与效率预算", copper <= loss, f"铜耗 {copper:.3f} W，总预算 {loss:.3f} W。")
    _withstand(v, r, "电池 Buck/Boost 功率管耐压应力", bus_high+v["overshoot_v"], v["dc_mos_v"])
    r.component("Ldc1" if phases==1 else f"Ldc1–Ldc{phases}", f"{v['dc_l_uh']:g} µH / 相", f"每相峰值 {peak:.3f} A。")
    r.component(f"Q1–Q{2*phases}", f"{v['dc_mos_v']:g} V", "每相同步半桥。")
    r.explain("电池双向功率与伏秒", "P_bat=P_bus/η_dis（放电）或 P_bus·η_chg（充电）。"
              "Buck 的高侧占空为 V_bat/V_dc，Boost 的低侧占空为 1−V_bat/V_dc。")
    return power


def _coupled_power(v, r, topology, bus_loss_w, balance_loss_w):
    dc_coupled = topology.startswith("dc_")
    three_phase = topology.endswith("_three")
    power, pv_power, grid = v["power_w"], v["pv_power_w"], v["grid_v"]
    grid_ac = grid_branch_power(topology, v)
    denominator = math.sqrt(3)*grid if three_phase else grid
    reactive = abs(grid_ac)*math.sqrt(max(0., 1/v["pf"]**2-1))
    branch_current = complex(grid_ac, -reactive)/denominator
    pcc_current = math.hypot(power, reactive)/denominator

    r.stage = "system"
    r.metric("PCC 有功功率", power, "W", "公用电网出口为正。")
    r.metric("PCC 电流有效值", pcc_current, "A RMS", "三相为每线电流。外部 PV 视为单位功率因数。")
    r.check("PCC 电流", pcc_current <= v["grid_pcc_limit_a"],
            f"{pcc_current:.3f} A RMS，限值 {v['grid_pcc_limit_a']:g} A RMS。")

    r.stage = "grid"
    r.metric("PCS 并网有功功率", grid_ac, "W", "PCS 交流端输出为正。")
    r.metric("PCS 并网电流有效值", abs(branch_current), "A RMS", "PCS 支路基波，相电流幅值。")
    if three_phase:
        bus_high = v["bus_v"]
        grid_loss = _ttype_stage(v, r, grid_ac, branch_current)
        r.check("PCS 并网支路电流", abs(branch_current)<=v["grid_limit_a"],
                f"{abs(branch_current):.3f} A RMS，限值 {v['grid_limit_a']:g} A RMS。")
    else:
        bus_high, grid_loss = ac_stage({**v,"power_w":grid_ac}, r, True)
        _withstand(v, r, "HERIC 主桥耐压应力", bus_high+v["overshoot_v"], v["mos_v"])
        _withstand(v, r, "HERIC 旁路单管耐压应力", bus_high+v["overshoot_v"], v["ac_bypass_v"])
        r.component("Cdc", f"{v['bus_cap_uf']:g} µF", "计入单相并网变换级产生的二倍频功率。")
        if grid_ac<0 or reactive>0:
            r.check("HERIC 双向 PWM", False,
                    "整流及无功工况采用有源双向续流调制。按对应电流极性复核死区、续流路径及开关损耗。", state="info")
        r.explain("HERIC 并网结构参考", "零功率工况按并网变换级停机。TI SLLA498A 第 2 节给出双向 HERIC 及储能功率路径。"
                  "https://www.ti.com/lit/an/slla498a/slla498a.pdf")
    inverter_dc = grid_ac+grid_loss
    r.metric("逆变级母线侧有功功率", inverter_dc, "W", "PCS 从母线取电为正。单向损耗加到有符号交流输出。")

    r.stage = "pv"
    pv_output = _coupled_pv(v, r, dc_coupled, bus_high, denominator)
    if three_phase:
        r.stage = "balance"
        enabled = bool(v["balance_enabled"])
        r.metric("有源平衡桥", "启用" if enabled else "停用", "—",
                 "独立半桥经 Lbal 向电容中点 M 注入双向电流。")
    r.stage = "battery"
    battery_bus = inverter_dc + bus_loss_w + balance_loss_w - (pv_output if dc_coupled else 0.)
    battery_power = _coupled_battery(v, r, battery_bus, bus_high)

    r.stage = "system"
    loss = grid_loss + (battery_power - battery_bus) + bus_loss_w + balance_loss_w
    if bus_loss_w:
        r.metric("母线电容损耗回代", bus_loss_w, "W", "回代到电池端功率平衡的电容 ESR 损耗。")
    if balance_loss_w:
        r.metric("平衡桥损耗回代", balance_loss_w, "W", "回代到电池端功率平衡的有源平衡桥损耗。")
    if dc_coupled:
        loss += pv_power-pv_output
        r.explain("直流耦合功率平衡", "并网级母线取电 P_inv,dc=P_PCC+P_inv,loss。"
                  "电池母线侧功率 P_bat,dc=P_inv,dc+P_Cdc+P_bal−P_PV,boost，负值代表电池吸收母线剩余功率。"
                  "P_Cdc 由电容电流 RMS 和 ESR 得到，P_bal 为启用时的平衡桥损耗。")
    else:
        r.explain("交流耦合功率平衡", "外部 PV 输出与储能 PCS 支路于 PCC 汇合。"
                  "P_PCS,ac=P_PCC−P_PV,ac，P_bat,dc=P_PCS,ac+P_inv,loss+P_Cdc+P_bal。"
                  "P_bal 为启用时的平衡桥损耗。")
    r.metric("纳入模型的损耗合计", loss, "W", "计入设计边界内各级的估算损耗。")
    residual = pv_power+battery_power-power-loss
    r.metric("端口能量守恒余量", residual, "W", "稳态边界内输入减输出及损耗。")
    r.check("端口能量闭合", abs(residual)<=1e-8*max(1.,abs(power),pv_power,abs(battery_power)),
            f"计算余量 {residual:.6g} W。")
    r.data["transfer"] = [[x, abs(branch_current)*x/100] for x in range(0,101,5)]
    r.data["x_label"] = "PCS 支路功率占比 (%)"
    r.data["y_label"] = "PCS 并网支路电流 (A RMS)"
    return r.data


def calculate_power(topology,values,*,bus_loss_w=0.,balance_loss_w=0.):
    v=finite_values(topology,values)
    r=Result(TITLES[topology])
    switch_name = SWITCH_NAMES[int(v["switch_device"])]
    r.metric("功率开关器件类型", switch_name, "—", "各级使用所选通态模型。换流能量按器件测试条件填写。")
    if topology not in ("pv", "battery"):
        p_ac = grid_branch_power(topology, v)
        algorithm = active_grid_control(v, p_ac)
        name = grid_control_names(topology)[algorithm]
        direction = "逆变" if p_ac > 0 else "整流" if p_ac < 0 else "待机"
        r.stage = "grid"
        r.metric("PCS 交流端运行方向", direction, "—", f"PCS 支路有功设定 {p_ac:g} W，向电网送出为正。")
        r.metric("当前并网电流控制", name if p_ac else "停机", "—", "功率换向后使用该方向保存的控制选择。")
        r.explain("并网电流指令与功率方向", "以从 PCS 流向电网为电流正方向。令 n 为相数、V 为相电压有效值。"
                  "给定电流相量 I*=(P−jQ)/(nV)，Q=|P|√(1/PF²−1)。交流耦合时 P=P_PCC−P_PV,ac。"
                  "稳态工作点和器件损耗按输入设定筛查，闭环的实际跟踪见拓扑与波形。")
        if p_ac and algorithm:
            r.explain("电流环仿真边界", "按器件载波频率采样，理想电网给出同步角。网侧控制对象采用 "
                      "L=L1+L2 和两只电感的总 DCR，波形显示预运行后的一个工频周期。"
                      "母线为调制器提供名义可用电压，两半母线采用各自工作偏移。LCL 谐振、PLL 动态、"
                      "直流电压外环和实际采样延时需另行验证。")
            if algorithm == 2:
                r.explain("一步预测死拍", "用当前电流和电网电压预测下一采样点的电流，反解所需桥压。"
                          "理想对象中，电压充足时可在下一采样点跟踪给定；母线限幅和模型参数偏差会产生误差。")
            elif topology.endswith("_three"):
                r.explain("同步 dq 电流 PI", "把三相电流投影到随电网旋转的 d、q 轴，分别积分电流误差。"
                          "在电压指令中加入电网电压前馈及 −ωLi_q、+ωLi_d 解耦项，再反变换得到三相 PWM 指令。"
                          "参考 Imperix TN106 https://imperix.com/doc/implementation/vector-current-control")
            else:
                r.explain("单相准 PR 电流控制", "在静止坐标系内，将比例项与调谐到电网基频的有限带宽谐振项相加。"
                          "谐振项在工频附近提高环路增益，以减小正弦电流的幅值和相位误差。"
                          "参考 Imperix TN110 https://imperix.com/doc/implementation/proportional-resonant-controller")
        r.stage = None
    if v["switch_device"] == 1:
        r.explain("IGBT 通态模型", "正向 IGBT 与反并联二极管分别用 V0+rI。导通功耗由区间电流一阶和二阶矩得出。"
                  "参考英飞凌 SPWM 损耗说明 https://community.infineon.com/t5/Knowledge-Base-Articles/Calculate-IGBT-losses-for-a-SPWM-voltage-source-converter/ta-p/381757")
    if topology in COUPLED_TITLES:
        if not math.isfinite(bus_loss_w) or bus_loss_w<0.:
            raise ValueError("母线电容损耗应为有限非负数。")
        if not math.isfinite(balance_loss_w) or balance_loss_w < 0:
            raise ValueError("平衡桥损耗应为有限非负数。")
        if balance_loss_w and not v.get("balance_enabled"):
            raise ValueError("只有启用平衡桥时才能回代其损耗。")
        return _coupled_power(v, r, topology, bus_loss_w, balance_loss_w)
    high=v["bus_v"]
    loss=0.
    if topology in ("pcs","single","heric"):
        first_switch=2*int(v["phases"])+1 if topology=="pcs" else 1
        high,ac=ac_stage(v,r,topology=="heric",first_switch)
        loss+=ac
    if topology=="pcs":
        dc_output=v["power_w"]+loss
        r.metric("逆变级要求的母线功率",dc_output,"W","PCC 有功功率与逆变级模型损耗之和。")
        if v["power_w"] <= 0:
            # Reuse the bidirectional synchronous battery stage for charging and standby.
            battery_power = _coupled_battery({**v, "battery_topology": 0, "dc_mos_v": v["mos_v"]},
                                             r, dc_output, high)
            loss += battery_power - dc_output
        else:
            loss+=dc_stage({**v,"power_w":dc_output,"charge_power_w":v["power_w"]},r,topology)
        r.explain("PCS 两级功率口径","母线侧需求等于有符号 PCC 有功与交流损耗之和。放电时以升压效率反推电池输入，"
                  "充电时以降压效率折算电池接收功率。")
    elif topology in ("pv","battery"):
        loss+=dc_stage(v,r,topology)
    stress=high+v["overshoot_v"]
    v_allow=v["mos_v"]*v["peak_allow_pct"]/100
    r.metric("开关耐压应力包络",stress,"V","母线最高＋输入的尖峰预算。")
    r.metric("降额后电压裕量",v_allow-stress,"V","正裕量表示低于工程上限。")
    r.metric("纳入模型的损耗合计",loss,"W","未计所有系统损耗，依结果说明补齐。")
    p = v["power_w"]
    efficiency = (100*p/(p+loss) if p > 0 else 100*(abs(p)-loss)/abs(p) if p < 0 else "待机")
    r.metric("功率级效率筛查", efficiency, "%" if p else "—",
             "按当前传能方向取输出与输入有功之比。负值表示模型损耗已超过输入有功。")
    r.component("Cdc",f"{v['bus_cap_uf']:g} µF",f"按有效容量，计算稳态最高母线 {high:.2f} V。")
    r.check("功率管降额电压",stress<=v_allow,f"应力 {stress:.2f} V，工程上限 {v_allow:.2f} V。")
    r.check("实际开关与故障应力",False,"补测开关过冲、保护关断时序及温度。",state="info")
    r.explain("器件应力与验收","Vpk=Vdc,max+ΔVover，与给定降额后耐压比较。开关尖峰、关断 SOA、杂散、谐振和布局需使用对应实物参数。")
    return r.data
