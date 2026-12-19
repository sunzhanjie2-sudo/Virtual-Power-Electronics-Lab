"""Power configuration shared by the diagrams and electrical models."""

BATTERY_TOPOLOGIES = ("buck_boost", "dab", "cllc")
BATTERY_NAMES = ("Buck/Boost", "DAB", "CLLC")
SWITCH_DEVICES = ("mosfet", "igbt")
SWITCH_NAMES = ("MOSFET", "IGBT")
INTERLEAVING_MODES = ("uniform", "synchronous", "custom")


def grid_control_names(topology):
    current_loop = "同步 dq 电流 PI" if topology.endswith("_three") else "准 PR 电流控制"
    return ("理想基波参考", current_loop, "预测死拍电流控制")


def grid_branch_power(topology, values):
    """PCS AC export is positive. Independent AC PV injects into the same PCC."""
    return values["power_w"] - (values["pv_power_w"] if topology.startswith("ac_") else 0.)


def active_grid_control(values, power_ac):
    key = "grid_rectifier_control" if power_ac < 0 else "grid_inverter_control"
    return int(values.get(key, 0))


def split_link_offset_v(values):
    """Return V(M) relative to the arithmetic midpoint of the outer rails."""
    if values.get("balance_enabled"):
        return values["balance_offset_v"]
    return -values.get("ttype_np_imbalance_v", 0.)


def split_link_design_offset_v(values):
    return max(values["ttype_np_imbalance_v"], abs(split_link_offset_v(values)))


def phase_angles(values, count):
    mode = int(values.get("bdc_interleave", 0))
    step = (360 / count, 0., values.get("bdc_phase_step_deg", 90.))[mode]
    initial = values.get("bdc_phase_deg", 0.)
    return [(initial + index * step) % 360 for index in range(count)]


def conduction_loss(values, mean_abs, mean_square, mos_mohm, *, diode=False):
    """Apply period-weighted first and second current moments to one conduction path."""
    if values.get("switch_device", 0) != 1:
        return mos_mohm * 1e-3 * mean_square
    if diode:
        return values["igbt_diode_v"] * mean_abs + values["igbt_diode_mohm"] * 1e-3 * mean_square
    return values["igbt_vce_v"] * mean_abs + values["igbt_r_mohm"] * 1e-3 * mean_square
