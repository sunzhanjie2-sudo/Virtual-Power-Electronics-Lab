"""Power-network compiler. Pins are ordered and identified by net name, never by pixels.

The power graph describes the closed-contact switching bench, before optional
Kelvin shunts. Contacts and precharge are explicit boundary substitutions of
the time-domain plant. Gate pins are driven by the selected controller.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import math
from types import MappingProxyType

from .power_options import BATTERY_TOPOLOGIES, INTERLEAVING_MODES, SWITCH_DEVICES


@dataclass(frozen=True)
class Port:
    pos: str = ""
    neg: str = "0"
    branch: str = ""
    reverse: bool = False
    condition: str = ""

    @property
    def trace(self):
        if self.branch:
            return ("-" if self.reverse else "") + f"I({self.branch})"
        return f"V({self.pos})" if self.neg == "0" else f"V({self.pos},{self.neg})"


@dataclass(frozen=True)
class Part:
    ref: str
    kind: str
    stage: str
    label: str
    nodes: tuple[str, ...]
    value: float | None = None
    unit: str = ""
    series_ohm: float | None = None
    fields: tuple[str, ...] = ()
    signal: str = ""

    @property
    def pins(self):
        if self.kind == "nmos":
            return ("D", "G", "S")
        if self.kind == "nigbt":
            return ("C", "G", "E")
        if self.kind == "diode":
            return ("A", "K")
        return ("1", "2")

    def display(self):
        if self.value is None:
            return self.label
        scale = {"H": 1e6, "F": 1e6, "Ω": 1e3 if self.value < 0.1 and self.value != 0 else 1}.get(
            self.unit, 1
        )
        prefix = {1: "", 1e3: "m", 1e6: "µ"}[scale]
        return f"{self.value * scale:.6g} {prefix}{self.unit}"


@dataclass(frozen=True)
class Filter:
    l1: float
    l2: float
    cf: float
    rd: float
    copper: float

    @classmethod
    def from_values(cls, v):
        return cls(
            v["ac_l1_uh"] * 1e-6,
            v["ac_l2_uh"] * 1e-6,
            v["ac_cf_uf"] * 1e-6,
            v["ac_rd_ohm"],
            v["ac_copper_mohm"] * 0.001,
        )

    def state_matrix(self):
        # State (i1, vC, i2), inputs (Vbridge, Vgrid), iC = i1 - i2.
        r, rd = self.copper * 0.5, self.rd
        return (
            (-(r + rd) / self.l1, -1 / self.l1, rd / self.l1, 1 / self.l1, 0.0),
            (1 / self.cf, 0.0, -1 / self.cf, 0.0, 0.0),
            (rd / self.l2, 1 / self.l2, -(r + rd) / self.l2, 0.0, -1 / self.l2),
        )


def ports(topology, power):
    three = topology.endswith("_three")
    grid = Port("GRID_A", "GRID_B") if three else Port("GRID_L", "GRID_N")
    closed = Port(grid.pos, grid.neg, condition="并网触点理想闭合，取滤波后端口")
    battery = Port("BAT_P", "BAT_N" if int(power.get("battery_topology", 0)) else "0")
    bat_current = Port(branch="V_BAT", reverse=True)
    if topology in ("pcs", "single", "heric", "pv", "battery"):
        return {
            "voltage": battery if topology == "battery" else Port("DC_P"),
            "current": bat_current
            if topology == "battery"
            else Port(branch="L_PV1" if topology == "pv" else "L2_L"),
        }
    result = {
        "bus_voltage": Port("DC_P"),
        "battery_voltage": battery,
        "bdc_current": bat_current,
        "grid_voltage": grid,
        "inverter_voltage": closed,
        "inverter_current": Port(branch="L2_A" if three else "L1_L"),
        "inverter_dc_current": Port(branch="L1_A" if three else "L1_L"),
    }
    if three:
        result.update(upper_bus_voltage=Port("DC_P", "MID"), lower_bus_voltage=Port("MID"))
    else:
        result["inverter_dc_voltage"] = closed
    if topology.startswith("dc_"):
        for i in (1, 2):
            result[f"boost_current_{i}"] = Port(branch=f"L_PV{i}")
            result[f"pv_voltage_{i}"] = Port(f"PV{i}_P")
    return result


class Circuit:
    """Validated, immutable parts and adjacency, recreated from the project's design inputs."""

    def __init__(self, topology, v, components, coupling=()):
        self.topology = topology
        self.values = MappingProxyType(dict(v))
        self.coupling = tuple(coupling)
        ids, parts, nets = set(), {}, {}
        for part in components:
            ref = part.ref
            if not ref or ref.upper() in ids:
                raise ValueError(f"器件位号重复或为空　{ref}")
            ids.add(ref.upper())
            parts[ref] = part
            if (
                len(part.nodes) != len(part.pins)
                or not all(part.nodes)
                or len(set(part.nodes)) != len(part.nodes)
            ):
                raise ValueError(f"{ref} 引脚悬空或短接　{part.nodes}")
            if part.kind in ("cap", "ind") and (part.value is None or part.value <= 0):
                raise ValueError(f"{ref} 储能元件必须为正值。")
            if any(x is not None and not math.isfinite(x) for x in (part.value, part.series_ohm)):
                raise ValueError(f"{ref} 的器件参数必须是有限数值。")
            for name, net in zip(part.pins, part.nodes):
                if (name == "G") != net.startswith("G_"):
                    raise ValueError(f"{ref}.{name} 的控制与功率网络混接　{net}")
                nets.setdefault(net, []).append((ref, name))
        for name, pins in nets.items():
            if len(pins) == 1 and not name.startswith("G_"):
                raise ValueError(f"{name} 只有一个端子　{pins[0][0]}.{pins[0][1]}")
        if not {"DC_P", "0"}.issubset(nets):
            raise ValueError("母线端子缺失。")
        self.parts = MappingProxyType(parts)
        self.nets = MappingProxyType({n: tuple(p) for n, p in nets.items()})
        self.ports = MappingProxyType(ports(topology, v))
        for route, tap in self.ports.items():
            if tap.branch:
                ok = tap.branch in parts
            else:
                ok = tap.pos in nets and tap.neg in nets and tap.pos != tap.neg
            if not ok:
                raise ValueError(f"{route} 测量端口未连接　{tap.trace}")
        for high, low, k in self.coupling:
            if not 0 < k <= 1 or any(
                name not in parts or parts[name].kind != "ind" for name in (high, low)
            ):
                raise ValueError(f"变压器耦合绕组缺失　{high} / {low}")
        self.split = "MID" in nets
        self.phases = tuple(p for p in ("L", "A", "B", "C") if "V_GRID_" + p in parts)
        for phase in self.phases:
            self.filter(phase)

    @property
    def bdc(self):
        return tuple(p for p in self.parts.values() if p.ref.startswith("L_BDC"))

    @property
    def modules(self):
        return len(self.bdc) + len(self.coupling)

    @property
    def pv(self):
        return tuple(p for p in self.parts.values() if p.ref.startswith("L_PV"))

    @property
    def battery(self):
        return "cllc" if "L_R1H" in self.parts else "dab" if self.coupling else "buck_boost"

    @property
    def switch(self):
        return "igbt" if any(p.kind == "nigbt" for p in self.parts.values()) else "mosfet"

    @property
    def net_id(self):
        # Keep the ID independent of display language, reference order and sheet layout.
        items = sorted((p.ref, p.kind, p.nodes, p.value, p.unit, p.series_ohm) for p in self.parts.values())
        payload = [
            self.topology,
            items,
            self.coupling,
            sorted(self.values.items()),
            sorted((k, p.trace) for k, p in self.ports.items()),
        ]
        return sha256(json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()).hexdigest()

    def expect(self, ref, *nets):
        part = self.parts.get(ref)
        if not part or part.nodes != nets:
            raise ValueError(f"{ref} 接线不匹配，应依次连接 {' / '.join(nets)}。")
        return part

    def filter(self, phase="L"):
        n = "AC_STAR" if self.split else "GRID_N"
        x, rc = "X_" + phase, "RC_" + phase
        l1 = self.expect("L1_" + phase, "SW_" + phase, x)
        l2 = self.expect("L2_" + phase, x, "GRID_" + phase)
        c = self.expect("C_F_" + phase, x, rc)
        r = self.expect("R_D_" + phase, rc, n)
        self.expect("V_GRID_" + phase, "GRID_" + phase, n)
        if [p.kind for p in (l1, l2, c, r)] != [
            "ind",
            "ind",
            "cap",
            "res",
        ] or l1.series_ohm != l2.series_ohm:
            raise ValueError(f"{phase} 相需要 L1、L2 同绕组电阻和 Cf、Rd 串联支路。")
        return Filter(l1.value, l2.value, c.value, r.value, l1.series_ohm + l2.series_ohm)

    def plant(self):
        """Reduce the supported connected power network to the C host's SI interface."""
        if self.topology != "dc_single" or self.battery != "buck_boost" or not self.bdc:
            raise ValueError("整机 C 模型仅支持直流耦合、单相 HERIC、同步 Buck/Boost。")
        # Disallow silently ignoring a new device, a miswired gate or an unsupported branch.
        expected = _assemble(self.topology, self.values)
        if self.parts.keys() != expected.parts.keys():
            raise ValueError(
                "整机 C 模型无法识别器件　" + ", ".join(sorted(self.parts.keys() ^ expected.parts.keys()))
            )
        for ref, p in expected.parts.items():
            if self.expect(ref, *p.nodes).kind != p.kind:
                raise ValueError(f"{ref} 器件类型与 C 模型不符。")
        ac = self.filter()
        bat = self.expect("V_BAT", "BAT_P", "0")
        line = self.expect("V_GRID_L", "GRID_L", "GRID_N")
        link = self.expect("C_DC", "DC_P", "0")
        # Only matched, synchronous legs admit the total-current reduction in virtual_mcu.h.
        legs = [self.parts[r] for r, _ in self.nets["BAT_P"] if self.parts[r].kind == "ind"]
        if not legs or len({(p.value, p.series_ohm) for p in legs}) != 1:
            raise ValueError("整机模型要求电池各相电感和绕组电阻一致。")
        pv1, pv2 = self.pv
        c1, c2 = self.parts["C_IN1"], self.parts["C_IN2"]
        if (pv1.value, pv1.series_ohm, c1.value) != (pv2.value, pv2.series_ohm, c2.value):
            raise ValueError("整机模型要求两路 Boost 使用相同 L、DCR 和输入电容。")
        return dict(
            battery=bat.value,
            capacitance=link.value,
            grid_rms=line.value,
            inductance=legs[0].value / len(legs),
            resistance=legs[0].series_ohm / len(legs),
            pv_l=pv1.value,
            pv_r=pv1.series_ohm,
            pv_c=c1.value,
            vin1=self.parts["B_STR1"].value,
            vin2=self.parts["B_STR2"].value,
            ac_l=ac.l1 + ac.l2,
            ac_r=ac.copper,
            lcl_l1=ac.l1,
            lcl_l2=ac.l2,
            lcl_cf=ac.cf,
            lcl_rd=ac.rd,
        )

    @property
    def voltage_probes(self):
        # An AC differential probe never uses the negative DC rail as its reference.
        if self.topology != "dc_single" or not self.bdc:
            return {}
        return {
            "DC_P": ("0", "bus_v"),
            "PV1_P": ("0", "pv1_input_v"),
            "PV2_P": ("0", "pv2_input_v"),
            "SW_L": ("INV_N", "bridge_v"),
            "X_L": ("INV_N", "lcl_v"),
            "RC_L": ("INV_N", "rd_v"),
            "GRID_L": ("GRID_N", "grid_v"),
        }

    def snapshot(self):
        data = dict(
            format="pcs-power-network",
            version=1,
            topology=self.topology,
            sha256=self.net_id,
            power=dict(self.values),
            parts=[{**asdict(p), "pins": p.pins} for p in self.parts.values()],
            nets={n: [r + "." + pin for r, pin in pins] for n, pins in self.nets.items()},
            coupling=self.coupling,
            ports={k: {**asdict(p), "trace": p.trace} for k, p in self.ports.items()},
            boundary="主功率开关台架，电池及并网触点闭合，EPS 断开。采样端口在插入分流器之前定义。",
        )
        if self.topology == "dc_single" and self.bdc:
            data["plant_si"] = self.plant()
            data["node_probes"] = {
                pos: dict(
                    signal=signal, reference=ref, trace=Port(pos, "GRID_N" if ref == "INV_N" else ref).trace
                )
                for pos, (ref, signal) in self.voltage_probes.items()
            }
        return data

    def channel_bindings(self, data):
        """Resolve probes in this topology without changing the electrical network ID."""
        from . import mcu, project

        if self.topology != data["topology"]:
            raise ValueError("采样配置与导出拓扑不一致。")
        points = project.sampling_points(self.topology)
        bindings = mcu.inspect_bindings(data["mcu"], points)
        return {
            route: dict(
                code=points[route].code,
                method=data["channels"][route]["method"],
                trace=tap.trace,
                binding=bindings[route],
            )
            for route, tap in self.ports.items()
        }


def compile_power(topology, values):
    from .power_model import finite_values

    return _assemble(topology, finite_values(topology, values))


def from_project(data):
    key = data["topology"]
    return compile_power(key, data["power"][key])


def apply_canvas(canvas, net):
    canvas.network = net
    canvas.set_phase_count(max(1, net.modules))
    canvas.set_interleaving(INTERLEAVING_MODES[int(net.values.get("bdc_interleave", 0))])
    canvas.set_battery_topology(net.battery)
    canvas.set_switch_device(net.switch)
    canvas.set_balance_bridge("L_BAL" in net.parts)


def _assemble(top, v):
    """Stamp component terminals in physical order; gate nodes are external drivers."""
    split = top.endswith("_three")
    single = top in ("single", "heric")
    standalone = single or top in ("pv", "battery")
    switch = SWITCH_DEVICES[int(v["switch_device"])]
    family = BATTERY_TOPOLOGIES[int(v.get("battery_topology", 0))]
    isolated = family != "buck_boost"
    devices, coupled = [], []

    def add(ref, kind, label, nodes, value=None, unit="", fields=(), signal="", series=None):
        devices.append(
            Part(ref, kind, stage, label, tuple(nodes), value, unit, series, tuple(fields), signal)
        )

    def q(ref, d, g, s, ron, signal=""):
        rkey = "igbt_r_mohm" if switch == "igbt" else ron
        add(
            ref,
            "nigbt" if switch == "igbt" else "nmos",
            switch.upper(),
            (d, g, s),
            v[rkey] * 0.001,
            "Ω",
            (rkey,),
            signal,
        )

    def bridge(prefix, high, low, a, b, drive, key):
        for i, (d, s) in enumerate(((high, a), (a, low), (high, b), (b, low))):
            q(prefix + str(i + 1), d, drive[i], s, key)

    stage = "母线"
    cap, esr = v["bus_cap_uf"] * 1e-6, v["bus_esr_mohm"] * 0.001
    link = ("bus_cap_uf", "bus_esr_mohm", "bus_v")
    if split:
        for side, a, b in [("P", "DC_P", "MID"), ("N", "MID", "0")]:
            add("C_DC_" + side, "cap", "半母线电容", (a, b), cap * 2, "F", link, series=esr / 2)
            add("R_C_DC_" + side, "res", "均压电阻", (a, b), 1e6, "Ω")
    else:
        add("C_DC", "cap", "母线电容", ("DC_P", "0"), cap, "F", link, "bus_v", esr)
        if standalone:
            add("R_FIXTURE", "res", "台架内阻", ("DC_P", "FIX"), 0.05, "Ω")
            add("V_FIXTURE", "voltage", "台架电源", ("FIX", "0"), v["bus_v"], "V", ("bus_v",))
        else:
            add("R_BLEED", "res", "台架泄放电阻", ("DC_P", "0"), 1e6, "Ω")

    if top.startswith("dc_") or top == "pv":
        legacy = top == "pv"
        prefix = "dc" if legacy else "pv"
        vf = "rectifier_v" if legacy else "pv_rectifier_v"
        lk, rk = prefix + "_l_uh", prefix + "_dcr_mohm"
        for i in range(1, 2 if legacy else 3):
            stage = f"PV{i}"
            vin = "low_v" if legacy else "pv_low_v" if i == 1 else "pv2_low_v"
            port = stage + "_P"
            mid = stage + "_SW"
            add(
                f"B_STR{i}",
                "bi",
                "光伏组件 MPP",
                ("0", stage + "_RAW"),
                v[vin] or v["pv_low_v"],
                "V",
                (vin, "pv_voc_ratio"),
                f"pv{i}_input_v",
            )
            add("V_" + stage, "voltage", "组件电流计", (port, stage + "_RAW"), 0.0, "V")
            add(
                f"C_IN{i}",
                "cap",
                "输入电容",
                (port, "0"),
                v["pv_input_cap_uf"] * 1e-6,
                "F",
                ("pv_input_cap_uf", "pv_input_esr_mohm"),
                series=v["pv_input_esr_mohm"] * 0.001,
            )
            add(
                "L_" + stage,
                "ind",
                "升压电感",
                (port, mid),
                v[lk] * 1e-6,
                "H",
                (lk, rk, prefix + "_fs_khz"),
                f"pv{i}_a",
                v[rk] * 0.001,
            )
            add("D_" + stage, "diode", "升压二极管", (mid, "DC_P"), v[vf], "V", (vf,))
            q("Q_" + stage, mid, "G_" + stage, "0", "pv_mos_r_mohm", f"pv{i}_duty")

    if not single and top != "pv":
        stage = "电池"
        ret = "BAT_N" if isolated else "0"
        add("V_BAT", "voltage", "电池端口", ("BAT_P", ret), v["low_v"], "V", ("low_v",), "ibat_total")
        if isolated:
            add("R_BATREF", "res", "隔离侧仿真参考", (ret, "0"), 1e4, "Ω")
        for i in range(1, int(v["phases"]) + 1):
            stage = f"BDC{i}"
            if not isolated:
                mid = stage + "_SW"
                add(
                    "L_" + stage,
                    "ind",
                    "电池相电感",
                    ("BAT_P", mid),
                    v["dc_l_uh"] * 1e-6,
                    "H",
                    ("dc_l_uh", "dc_dcr_mohm", "dc_fs_khz"),
                    series=v["dc_dcr_mohm"] * 0.001,
                )
                q("Q_" + stage + "H", "DC_P", "G_" + stage + "H", mid, "dc_mos_r_mohm", "bdc_duty")
                q("Q_" + stage + "L", mid, "G_" + stage + "L", "0", "dc_mos_r_mohm")
                continue
            n = v["dc_turns_ratio"] or v["bus_v"] / v["low_v"]
            tank = family == "cllc"
            lm = v["cllc_lm_uh"] * 1e-6 if tank else 0.005
            for side, hi, lo in (("L", "BAT_P", ret), ("H", "DC_P", "0")):
                label = f"{side}B{i}"
                rail, ground, winding = label + "_P", label + "_N", label + "_W"
                gp, gn = "G_" + label + "P", "G_" + label + "N"
                bridge("Q_" + label + "_", hi, lo, rail, ground, (gp, gn, gn, gp), "dc_mos_r_mohm")
                add(
                    f"L_TR{i}_{side}",
                    "ind",
                    "变压器绕组",
                    (winding, ground),
                    lm if side == "H" else lm / n**2,
                    "H",
                    ("dc_turns_ratio", "cllc_lm_uh") if tank else ("dc_turns_ratio",),
                )
                pfx = "hv" if side == "H" else "lv"
                rk = "iso_" + pfx + "_dcr_mohm"
                if tank:
                    lk, ck, ek = (
                        "cllc_" + pfx + "_l_uh",
                        "cllc_" + pfx + "_c_nf",
                        "cllc_cr_" + pfx + "_esr_mohm",
                    )
                    l = (v[lk] or v["cllc_hv_l_uh"] / n**2) * 1e-6
                    c = (v[ck] or v["cllc_hv_c_nf"] * n**2) * 1e-9
                    add(
                        f"L_R{i}{side}",
                        "ind",
                        "谐振电感",
                        (rail, label + "_R"),
                        l,
                        "H",
                        (lk, rk),
                        series=v[rk] * 0.001,
                    )
                    add(
                        f"C_R{i}{side}",
                        "cap",
                        "谐振电容",
                        (label + "_R", winding),
                        c,
                        "F",
                        (ck, ek),
                        series=v[ek] * 0.001,
                    )
                elif side == "H":
                    add(
                        f"L_LEAK{i}",
                        "ind",
                        "高压侧漏感",
                        (rail, winding),
                        v["dab_leakage_uh"] * 1e-6,
                        "H",
                        ("dab_leakage_uh", rk),
                        series=v[rk] * 0.001,
                    )
                else:
                    add(f"R_LV{i}", "res", "电池侧绕组电阻", (rail, winding), v[rk] * 0.001, "Ω", (rk,))
            coupled.append((f"L_TR{i}_H", f"L_TR{i}_L", 0.99999))

    if top not in ("pv", "battery"):
        f = Filter.from_values(v)
        neutral = "AC_STAR" if split else "GRID_N"
        for phase in "ABC" if split else "L":
            stage = "逆变" + phase
            out, x, rc, grid = "SW_" + phase, "X_" + phase, "RC_" + phase, "GRID_" + phase
            gp, gn, gz = ("G_" + phase + k for k in "PNZ")
            if split:
                mid = phase + "_CLAMP"
                q(f"Q_{phase}1", "DC_P", gp, out, "mos_r_mohm")
                q(f"Q_{phase}2", out, gn, "0", "mos_r_mohm")
                q(f"Q_{phase}3", out, gz, mid, "ttype_mid_r_mohm")
                q(f"Q_{phase}4", "MID", gz, mid, "ttype_mid_r_mohm")
            else:
                heric = top in ("heric", "ac_single", "dc_single")
                gates = (gp, gn, gn, gp) if heric else ("G_HAH", "G_HAL", "G_HBH", "G_HBL")
                bridge("Q_H", "DC_P", "0", out, neutral, gates, "mos_r_mohm")
                if heric:
                    q("Q_H5", out, gz, "BYPASS", "ac_bypass_r_mohm")
                    q("Q_H6", neutral, gz, "BYPASS", "ac_bypass_r_mohm")
            stage = "LCL " + phase
            suffix = "_" + phase.lower() if phase in ("B", "C") else ""
            add(
                "L1_" + phase,
                "ind",
                "逆变侧电感",
                (out, x),
                f.l1,
                "H",
                ("ac_l1_uh", "ac_copper_mohm"),
                "bridge_a" + suffix,
                f.copper * 0.5,
            )
            add(
                "L2_" + phase,
                "ind",
                "网侧电感",
                (x, grid),
                f.l2,
                "H",
                ("ac_l2_uh", "ac_copper_mohm"),
                "grid_a" + suffix,
                f.copper * 0.5,
            )
            add("C_F_" + phase, "cap", "滤波电容", (x, rc), f.cf, "F", ("ac_cf_uf",), "cf_a" + suffix)
            add(
                "R_D_" + phase, "res", "串联阻尼", (rc, neutral), f.rd, "Ω", ("ac_rd_ohm",), "rd_v" + suffix
            )
            add(
                "V_GRID_" + phase,
                "voltage",
                "电网相电压",
                (grid, neutral),
                v["grid_v"] / math.sqrt(3 if split else 1),
                "V",
                ("grid_v", "grid_hz"),
                "grid_v" + suffix,
            )
            if top.startswith("ac_"):
                add(
                    "B_PV_" + phase,
                    "bi",
                    "交流侧光伏",
                    (neutral, grid),
                    v["pv_power_w"] / (3 if split else 1),
                    "W",
                    ("pv_power_w",),
                )
    if split and v.get("balance_enabled"):
        stage = "平衡桥"
        q("Q_BALH", "DC_P", "G_BALH", "BAL_SW", "balance_rds_mohm")
        q("Q_BALL", "BAL_SW", "G_BALL", "0", "balance_rds_mohm")
        add(
            "L_BAL",
            "ind",
            "平衡电感",
            ("BAL_SW", "MID"),
            v["balance_l_uh"] * 1e-6,
            "H",
            ("balance_l_uh", "balance_r_mohm", "balance_fs_khz"),
            series=v["balance_r_mohm"] * 0.001,
        )
    return Circuit(top, v, devices, coupled)
