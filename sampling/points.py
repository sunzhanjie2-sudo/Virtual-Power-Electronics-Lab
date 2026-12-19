"""Names, signal references and circuit choices for the PCS measurement points."""

from dataclasses import dataclass, replace


VOLTAGE = ("differential", "isolated", "divider")
CURRENT = ("differential", "hall", "shunt")
TEMPERATURE = ("ntc", "pt100", "linear")
PV_BDC = "PV 与电池"
INVERTER = "逆变与母线"
GRID_EPS = "电网与 EPS"
PROTECTION = "保护检测"
THERMAL = "温度检测"


@dataclass(frozen=True)
class SamplingPoint:
    kind: str
    name: str
    nodes: str
    group: str
    methods: tuple[str, ...]
    code: str


PCS_POINTS = {
    "grid_voltage": SamplingPoint("voltage", "电网电压采样", "Grid_L − Grid_N", GRID_EPS, VOLTAGE, "VG"),
    "bdc_current": SamplingPoint("current", "BDC 电流采样", "BAT+ 汇流至 BDC 的总电流", PV_BDC, CURRENT, "IBAT"),
    "inverter_current": SamplingPoint("current", "逆变电流采样", "逆变桥侧 RSH_INV，串联于 L1", INVERTER, CURRENT, "IINV"),
    "leakage_current": SamplingPoint("current", "漏电流采样", "L1、N 穿过同一 RCD 磁芯，测瞬时电流代数和", PROTECTION, ("residual",), "ILEAK"),
    "boost_current_1": SamplingPoint("current", "Boost 电流采样 · PV1", "LPV1 电流，PV1 至开关节点为正", PV_BDC, CURRENT, "IB1"),
    "boost_current_2": SamplingPoint("current", "Boost 电流采样 · PV2", "LPV2 电流，PV2 至开关节点为正", PV_BDC, CURRENT, "IB2"),
    "inverter_voltage": SamplingPoint("voltage", "逆变 L 对 N 电压采样", "INV_L1 − INV_N", INVERTER, VOLTAGE, "VINV"),
    "battery_voltage": SamplingPoint("voltage", "BDC 电池电压采样", "BAT+ − BAT−", PV_BDC, VOLTAGE, "VBAT"),
    "inverter_dc_voltage": SamplingPoint("voltage", "逆变 L1 对 N 电压直流分量采样", "INV_L1 − INV_N，整周期电压平均", INVERTER, ("dc_component",), "VDC1"),
    "eps_voltage": SamplingPoint("voltage", "离网 L1 对 N 电压采样", "EPS_L（L1）− EPS_N", GRID_EPS, VOLTAGE, "VEPS"),
    "bus_voltage": SamplingPoint("voltage", "全母线电压采样", "DC+ − DC−，跨全母线", INVERTER, VOLTAGE, "VBUS"),
    "upper_bus_voltage": SamplingPoint("voltage", "正半母线电压采样", "DC+ − M，正半电容组两端", INVERTER, VOLTAGE, "VBUS_P"),
    "lower_bus_voltage": SamplingPoint("voltage", "负半母线电压采样", "M − DC−，负半电容组两端，读数按正值", INVERTER, VOLTAGE, "VBUS_N"),
    "pv_voltage_1": SamplingPoint("voltage", "PV 电压采样 · PV1", "PV1+ − PV1−", PV_BDC, VOLTAGE, "VPV1"),
    "pv_voltage_2": SamplingPoint("voltage", "PV 电压采样 · PV2", "PV2+ − PV2−", PV_BDC, VOLTAGE, "VPV2"),
    "insulation": SamplingPoint("voltage", "对地绝缘阻抗检测", "DC+、DC− 分别对机壳 PE", PROTECTION, ("insulation",), "RISO"),
    "pe_detection": SamplingPoint("voltage", "交流侧地线检测", "Grid_PE 对独立接地基准，配合交流端检测", PROTECTION, ("pe",), "PE"),
    "relay_diag_1": SamplingPoint("voltage", "逆变 L1 对电网 L 电压采样（继电器斜采 1）", "INV_L1 − Grid_L，跨并网继电器组", PROTECTION, VOLTAGE, "VR1"),
    "relay_diag_2": SamplingPoint("voltage", "离网 N 对电网 L 电压采样（继电器斜采 2）", "EPS_N − Grid_L，两端按图示取样", PROTECTION, VOLTAGE, "VR2"),
    "bus_cap_temp": SamplingPoint("temperature", "母线电容环温检测", "母线电容 Cdc 周边空气", THERMAL, TEMPERATURE, "TCAP"),
    "inverter_switch_temp": SamplingPoint("temperature", "逆变功率管温度检测", "逆变功率管邻近测温点", THERMAL, TEMPERATURE, "TINV"),
    "eps_current": SamplingPoint("current", "EPS_L1 电流采样", "EPS_L（L1）流向离网负载为正", GRID_EPS, CURRENT, "IEPS"),
    "inverter_dc_current": SamplingPoint("current", "逆变电感 L1 电流直流分量采样", "逆变电感 L1，整周期电流平均", INVERTER, ("dc_component",), "IL1DC"),
    "bdc_switch_temp": SamplingPoint("temperature", "BDC 功率管温度检测", "BDC 功率管邻近测温点", THERMAL, TEMPERATURE, "TBDC"),
    "inverter_ambient_temp": SamplingPoint("temperature", "逆变侧内环温度检测", "逆变舱内空气", THERMAL, TEMPERATURE, "TAIR"),
}


THREE_PHASE_OMISSIONS = {"inverter_dc_voltage", "eps_voltage", "relay_diag_2", "eps_current"}
SPLIT_BUS_POINTS = {"upper_bus_voltage", "lower_bus_voltage"}
THREE_PHASE_NODES = {
    "grid_voltage": "Grid_A − Grid_B，交流线间电压",
    "inverter_voltage": "INV_A − INV_B，逆变线间电压",
    "inverter_current": "逆变 A 相，L2A 后的分流器 RSHA",
    "leakage_current": "A、B、C 穿过同一 RCD 磁芯，测瞬时电流代数和",
    "relay_diag_1": "INV_A − Grid_A，跨并网 A 相继电器组",
    "inverter_dc_current": "逆变 A 相电感 L1A，整周期电流平均",
    "bus_cap_temp": "分裂母线电容组周边空气",
}
THREE_PHASE_NAMES = {
    "grid_voltage": "电网 A 对 B 线电压采样",
    "inverter_voltage": "逆变 A 对 B 线电压采样",
    "relay_diag_1": "逆变 A 对电网 A 电压采样（继电器斜采 1）",
    "inverter_dc_current": "逆变电感 L1A 电流直流分量采样",
}
INTERNAL_PV = {"boost_current_1", "boost_current_2", "pv_voltage_1", "pv_voltage_2"}


def pcs_points(topology):
    ac_coupled = topology.startswith("ac_")
    three_phase = topology.endswith("_three")
    return {
        route: replace(point, nodes=THREE_PHASE_NODES[route], name=THREE_PHASE_NAMES.get(route, point.name))
        if three_phase and route in THREE_PHASE_NODES else point
        for route, point in PCS_POINTS.items()
        if (not ac_coupled or route not in INTERNAL_PV) and (not three_phase or route not in THREE_PHASE_OMISSIONS)
        and (three_phase or route not in SPLIT_BUS_POINTS)
    }
