"""Export the selected PCS power path and its initial native LTspice view."""
from __future__ import annotations

import math
import os
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import tempfile
import time

from .ltspice_plots import initial_panes, is_generated_plot, plot_settings
from .ltspice_sampling import SamplingBench, prepare
from .ltspice_schematic import Sheet
from . import circuit, wiring
from .power_model import COUPLED_TITLES, calculate_power, finite_values
from .power_options import phase_angles, split_link_offset_v
from .power_study import _waveform_point

TOP_NAMES = {
    "dc_single": "DC-coupled HERIC",
    "dc_three": "DC-coupled three-phase T-type",
    "ac_single": "AC-coupled HERIC",
    "ac_three": "AC-coupled three-phase T-type",
    "pcs": "Battery PCS / H4",
    "single": "Single-phase H4",
    "heric": "Single-phase HERIC",
    "pv": "PV Boost",
    "battery": "Bidirectional Buck / Boost",
}
DRAWING_FORMAT = "画布式原理图（ASC 与同目录 INC）"
PORTABLE_FORMAT = "单文件原理图（模型内嵌 ASC）"


def _number(value):
    """Use scientific SI notation, with no suffix that LTspice can reinterpret."""
    return f"{value:.10g}"


def _reference(value, resistance=0.):
    return f"{_number(value)} Rser={_number(max(1e-4, resistance))}"


def _initial(current):
    return f"IC={_number(current)}"


def pv_shape(voc_ratio):
    """Fit I/Imp = 1 + (1-exp(k*(V/Vmp-1)))/k to Voc and dP/dV at MPP."""
    low, high = 0., 512.
    for _ in range(56):
        k = (low + high) / 2
        if math.log1p(k) / k > voc_ratio - 1:
            low = k
        else:
            high = k
    return (low + high) / 2


class _PowerCircuit:
    def __init__(self, topology, values, channels=(), *, network=None):
        self.network = network or circuit.compile_power(topology, values)
        if self.network.topology != topology or self.network.values != values:
            raise ValueError("图纸参数已变化，请重新生成电路模型。")
        self.topology = topology
        self.sampling = SamplingBench(channels) if channels else None
        self.v = values
        result = calculate_power(topology, values)
        self.op = _waveform_point(topology, values, result, 0., 0.)
        self.has_grid = bool(self.network.phases)
        self.has_pv = bool(self.network.pv)
        self.has_battery = bool(self.network.modules)
        self.split = self.network.split
        self.offset = split_link_offset_v(values) if self.split else 0.
        self.igbt = self.network.switch == "igbt"
        self.sheet = Sheet(left_margin=816)
        self.parameters = []
        self.models = []
        self.controls = []
        self.measurements = []
        self.frequencies = []
        self.model_names = {}
        self.front_models = {}
        self.library_name = ""
        self.library = ""
        self.grid_rails = {"DC_P": [], "0": [], "MID": []}
        self.star_ports = []
        self.add_param("VBUS", values["bus_v"])

    def sensed_span(self, symbol, name, value, start, end, terminal_net, *, first=False, **options):
        if self.sampling:
            self.sampling.series_span(self.sheet, symbol, name, value, start, end, terminal_net, first=first, **options)
        else:
            self.sheet.span(symbol, name, value, start, end, **options)

    def add_param(self, name, value):
        text = value if isinstance(value, str) else _number(value)
        self.parameters.append(f".param {name}={text}")
        return "{" + name + "}"

    def behavior(self, name, expression, *, edge_hz=0.):
        # Reject steps across a PV gate edge. A uniform maximum timestep alone
        # produces spurious cycle-to-cycle volt-seconds in a current-fed Boost.
        edge = f" tripdv=.15 tripdt={_number(1/(1500*edge_hz))}" if edge_hz else ""
        self.controls.append(f"B_{name} {name} 0 V={expression}{edge}")
        return f"V({name})"

    def lowpass(self, name, expression, frequency, initial):
        source = name + "_RAW"
        self.behavior(source, expression)
        capacitance = 1 / (math.tau * 1000 * frequency)
        self.controls += [f"R_{name} {source} {name} 1k",
                          f"C_{name} {name} 0 {_number(capacitance)} IC={initial}"]
        return f"V({name})"

    def carrier(self, name, frequency, angle):
        self.frequencies.append(frequency)
        clock = self.add_param(f"FS_{name}", frequency)
        phase = self.add_param(f"PH_{name}", angle / 360.)
        return self.behavior(f"C_{name}", f"tri(time*{clock}+{phase})")

    def current_correction(self, name, measured, target, loop_hz, inductance):
        """Finite DC gain gives practical tracking without an unbounded integrator."""
        error = self.behavior(f"ERR_{name}", f"{measured}-{target}")
        slow = self.lowpass(f"IE_{name}", error, loop_hz / 128, "0")
        kp = _number(math.tau * loop_hz * inductance)
        return f"{kp}*({error}+16*{slow})"

    def device(self, family, resistance, *, body_drop=None):
        if family in self.model_names:
            return self.model_names[family]
        v = self.v
        cell = ("IGBT_" if self.igbt else "MOS_") + family
        channel_r = v["igbt_r_mohm"] * .001 if self.igbt else resistance
        rd = v["igbt_diode_mohm"] * .001 if self.igbt else .015
        vf = body_drop if body_drop is not None else v["igbt_diode_v"] if self.igbt else .85
        # LTspice negative Vh interpolates conductance during the gate transition.
        # The IGBT series junction keeps its forward drop and finite on-resistance.
        # The differential line-voltage arms give the floating AC bridge a real
        # common-mode return. A discontinuous gate conductance can chatter at
        # commutation with that load. Use a finite transition on those legs.
        loaded_grid = self.sampling and self.sampling.grid_common_mode and family in ("AC", "AUX", "MID")
        transition = "-.08" if self.igbt or loaded_grid else ".05"
        self.front_models[family] = (
            f".model SW_{family} SW(Ron={_number(max(channel_r, 1e-4))} Roff=100Meg Vt=.5 Vh={transition})")
        self.models.extend((
            f".model DR_{family} D(Ron={_number(max(rd, 1e-4))} Roff=100Meg Vfwd={_number(vf)} Epsilon=.04)",
            f".subckt {cell} D G S",
        ))
        if self.igbt:
            self.models.extend((f"S_CH D HI G 0 SW_{family}", "D_FWD HI S D_IGBT"))
        else:
            self.models.append(f"S_CH D S G 0 SW_{family}")
        self.models.extend((f"D_REV S D DR_{family}", f".ends {cell}"))
        self.model_names[family] = cell
        return cell

    def switch(self, name, cell, start, end, command, rotation="R0"):
        x, y = start
        ex, ey = end
        if rotation == "R0":
            origin = (x, y + ((ey - y - 96) // 32) * 16)
            dx, dy = -32, 0
        else:
            sign = 1 if rotation == "R270" else -1
            origin = (x + sign * ((abs(ex - x) - 96) // 32) * 16, y)
            dx, dy = 0, 32 * sign
        symbol = "nigbt" if self.igbt else "nmos"
        drain, gate, source = self.sheet.part(symbol, name, cell, origin, rotation, prefix="X", hide_value=True)
        self.sheet.wire(start, drain)
        self.sheet.wire(source, end)
        self.sheet.link(gate, command, dx=dx, dy=dy)

    def pwm_pair(self, name, duty, carrier, enable="1"):
        high, low = f"G_{name}H", f"G_{name}L"
        self.behavior(high, f"({enable})*pwm({duty}-{carrier}-{{DB}})")
        self.behavior(low, f"({enable})*pwm({carrier}-{duty}-{{DB}})")
        return high, low

    def bus(self, x, y):
        s = self.sheet
        s.section(x, y, 400, "DC link", f"{self.v['bus_cap_uf']:g} uF equivalent   /   {self.v['bus_esr_mohm']:g} mOhm")
        xp, xr = x + 96, x + 288
        top, bottom = y + 112, y + 592
        s.flag((xp, top), "DC_P")
        s.flag((xp, bottom), "0")
        link = self.network.parts["C_DC_P" if self.split else "C_DC"]
        c = link.value / (2 if self.split else 1)
        esr = link.series_ohm * (2 if self.split else 1)
        if self.split:
            self.add_param("VMID0", self.v["bus_v"] / 2 + self.offset)
            mid = y + 352
            for name, a, b, initial in (("C_DC_P", top, mid, "{VBUS-VMID0}"), ("C_DC_N", mid, bottom, "{VMID0}")):
                s.span("cap", name, _reference(2 * c, esr / 2), (xp, a), (xp, b), options=f"IC={initial}")
                s.span("res", "R_" + name, "1Meg", (xr, a), (xr, b))
            s.wire((xp, top), (xr, top))
            s.wire((xp, mid), (xr, mid))
            s.wire((xp, bottom), (xr, bottom))
            s.flag((xp, mid), "MID")
            self.measurements += ["MID_MIN MIN V(MID)", "MID_MAX MAX V(MID)",
                                  "VP_AVG AVG V(DC_P,MID)", "VN_AVG AVG V(MID)"]
        else:
            s.span("cap", "C_DC", _reference(c, esr), (xp, top), (xp, bottom), options="IC={VBUS}")
            # Standalone circuits use an explicit source/load boundary.
            if self.topology in COUPLED_TITLES or self.topology == "pcs":
                s.span("res", "R_BLEED", "1Meg", (xr, top), (xr, bottom))
            else:
                fixture = y + 352
                s.span("res", "R_FIXTURE", "50m", (xr, top), (xr, fixture))
                s.span("voltage", "V_FIXTURE", "{VBUS}", (xr, fixture), (xr, bottom))
                s.text(x + 214, y + 653, "Bench DC source / sink", size=1)
            s.wire((xp, top), (xr, top))
            s.wire((xp, bottom), (xr, bottom))
        self.measurements += ["VBUS_AVG AVG V(DC_P)", "VBUS_PP PP V(DC_P)"]
        self.bus_sense = self.lowpass("VB_SENSE", "V(DC_P)", 2000., "{VBUS}")
        if self.split:
            self.mid_sense = self.lowpass("VM_SENSE", "V(MID)", 2000., "{VMID0}")
        return (xp, top), (xp, bottom)

    def boost(self, x, y, index, voltage, power, phase):
        v, s = self.v, self.sheet
        legacy = self.topology == "pv"
        freq = (v["dc_fs_khz"] if legacy else v["pv_fs_khz"]) * 1e3
        coil = self.network.parts[f"L_PV{index}"]
        inductance, dcr = coil.value, coil.series_ohm
        resistance = v.get("pv_mos_r_mohm", v["mos_r_mohm"]) * 1e-3
        family = self.device("PV", resistance)
        vf = self.network.parts[f"D_PV{index}"].value
        if index == 1:
            self.add_param("PV_VF", vf)
            self.add_param("PV_K", pv_shape(v["pv_voc_ratio"]))
            self.add_param("PV_CIN", self.network.parts["C_IN1"].value)
            self.add_param("PV_ESR", self.network.parts["C_IN1"].series_ohm)
            self.front_models["DBOOST"] = ".model DBOOST D(Ron=.012 Roff=100Meg Vfwd={PV_VF} Epsilon=.04)"
        name = f"PV{index}"
        vp = self.add_param(f"V_{name}", voltage)
        ref = self.add_param(f"A_{name}", power / voltage)
        s.section(x, y, 944, f"{name}  |  PV string and Boost",
                  f"MPP {voltage:g} V / {power / voltage:.3g} A    |    {freq/1000:g} kHz    |    {phase:g} deg")
        s.text(x, y+80, f"Cin {v['pv_input_cap_uf']:g} uF / {v['pv_input_esr_mohm']:g} mOhm    |    L {inductance*1e6:g} uH", size=1)
        top, bottom = y + 144, y + 352
        source, cin, bx, out = x + 64, x + 416, x + 704, x + 928
        port = f"{name}_P"
        # Positive array delivery is -I(V_PVn), as in earlier exports. The
        # zero-volt ammeter is on the array side of the actual input capacitor.
        iv = f"I={ref}*(1+(1-exp(limit({{PV_K}}*(V({port})/{vp}-1),-80,12)))/{{PV_K}})"
        s.span("bi", f"B_STR{index}", iv, (source, bottom), (source, top), hide_value=True)
        s.span("voltage", f"V_{name}", "0", (cin, top), (source, top), hide_value=True)
        s.flag((cin, top), port)
        s.span("cap", f"C_IN{index}", "{PV_CIN} Rser={PV_ESR}", (cin, top), (cin, bottom),
               options=f"IC={vp if power else '0'}", hide_value=True)
        self.sensed_span("ind", f"L_{name}", _reference(inductance, dcr), (cin, top), (bx, top),
                         port, first=True, options=_initial(power / voltage), hide_value=True)
        s.span("diode", f"D_{name}", "DBOOST", (bx, top), (out, top))
        s.wire((source, bottom), (bx, bottom))
        gate = f"G_{name}"
        self.switch(f"Q_{name}", family, (bx, top), (bx, bottom), gate)
        tick = self.carrier(name, freq, phase)
        sense = self.lowpass(f"IL_{name}", f"I(L_{name})", freq / 8, ref)
        inner = min(900., freq / 30)
        kv = _number(math.tau * (inner / 12) * v["pv_input_cap_uf"] * 1e-6)
        vin = self.lowpass(f"VIN_{name}", f"V({port})", min(freq/8, 4*inner), vp if power else '0')
        target = self.behavior(f"REF_{name}", f"limit({ref}+{kv}*({vin}-{vp}),0,2*{ref})")
        correction = self.current_correction(name, sense, target, inner, inductance)
        drop = v["igbt_vce_v"] + v["igbt_r_mohm"]*1e-3*power/voltage if self.igbt else resistance*power/voltage
        rail = f"max({self.bus_sense}+{{PV_VF}}-{_number(drop)},1)"
        ccm = self.behavior(f"DCCM_{name}", f"limit(1-({vin}-{_number(dcr)}*{target}-{_number(drop)})/{rail},0,.98)")
        dcm = f"sqrt({_number(2*inductance*freq)}*{target}*{ccm}/max({vin},1))"
        duty = self.behavior(f"D_{name}", f"limit(min({ccm},{dcm})-({correction})/{rail},0,.98)")
        self.behavior(gate, f"if({ref}>0,pwm({duty}-{tick}),0)", edge_hz=freq)
        self.measurements.extend((f"I_{name}_AVG AVG I(L_{name})", f"I_LPV{index}_PP PP I(L_{name})",
                                  f"I_STR{index}_AVG AVG -I(V_{name})", f"I_STR{index}_PP PP -I(V_{name})",
                                  f"V_{name}_AVG AVG V({port})", f"I_CIN{index}_RMS RMS I(C_IN{index})"))
        return (out, top), (source, bottom)

    def battery_supply(self, x, y, isolated):
        s = self.sheet
        s.section(x, y, 288, "Battery", f"{self.v['low_v']:g} V   /   +I discharges")
        self.add_param("VBAT", self.v["low_v"])
        terminal = "BAT_N" if isolated else "0"
        hi, lo = (x + 80, y + 400), (x + 80, y + 592)
        self.sensed_span("voltage", "V_BAT", "{VBAT}", hi, lo, "BAT_P", first=True)
        s.flag(hi, "BAT_P")
        if isolated:
            s.flag(lo, terminal)
            ref = (lo[0], lo[1]+192)
            s.span("res", "R_BATREF", "10k", lo, ref)
            s.text(ref[0]+56, ref[1]-40, "SPICE reference", size=1)
        self.measurements.append("PBAT_AVG AVG -V(BAT_P" + (",BAT_N)" if isolated else ")") + "*I(V_BAT)")
        return hi, lo

    def buck_boost(self, x, y, index, phase):
        v, s = self.v, self.sheet
        label = f"BDC{index}"
        coil = self.network.parts["L_" + label]
        r, l = coil.series_ohm, coil.value
        frequency = v["dc_fs_khz"] * 1e3
        s.section(x, y, 416, f"{label}  |  Buck / Boost",
                  f"{frequency/1000:g} kHz   /   {phase:g} deg   /   L {v['dc_l_uh']:g} uH")
        leg, terminal = x + 352, x + 48
        top, mid, bottom = y + 112, y + 352, y + 592
        family = self.device("BDC", v.get("dc_mos_r_mohm", v["mos_r_mohm"]) * 1e-3)
        mean = self.op["battery_terminal_power_w"] / v["low_v"] / v["phases"]
        ref = self.add_param(f"A_{label}", mean)
        s.span("ind", f"L_{label}", _reference(l, r), (terminal, mid), (leg, mid), options=_initial(mean), hide_value=True)
        carrier = self.carrier(label, frequency, phase)
        supervisor = self.topology in COUPLED_TITLES or self.topology == "pcs"
        current = f"I(L_{label})"
        target = ref
        if supervisor:
            gain = self.add_param("KBUS", 2.0 / v["phases"]) if index == 1 else "{KBUS}"
            limit = _number(v["dc_i_limit"] / v["phases"])
            target = f"limit({ref}+{gain}*({{VBUS}}-{self.bus_sense}),-{limit},{limit})"
        target_node = self.behavior(f"REF_{label}", target)
        sense = self.lowpass(f"IL_{label}", current, frequency / 8, ref)
        correction = self.current_correction(label, sense, target_node, min(900., frequency / 24), l)
        command = f"limit(({{VBAT}}-{_number(r)}*{target_node}+{correction})/max({self.bus_sense},1),.02,.98)"
        duty = self.behavior(f"D_{label}", command)
        enable = "1" if supervisor or mean else "0"
        gates = self.pwm_pair(label, duty, carrier, enable)
        self.switch(f"Q_{label}H", family, (leg, top), (leg, mid), gates[0])
        self.switch(f"Q_{label}L", family, (leg, mid), (leg, bottom), gates[1])
        self.measurements.append(f"I_{label}_AVG AVG {current}")
        s.wire((terminal, mid), (terminal, y+400))
        return (leg, top), (leg, bottom), (terminal, y+400)

    def bridge(self, x, y, width, title, prefix, gates, model, *, bypass=None, outputs_right=True):
        s = self.sheet
        s.section(x, y, width, title)
        left, right = x + 112, x + width - 112
        a, b = (right, left) if outputs_right else (left, right)
        hi, mid, lo = y + 112, y + 352, y + 592
        for line in (hi, lo):
            s.wire((a, line), (b, line))
        for leg, first in ((a, 1), (b, 3)):
            self.switch(f"{prefix}{first}", model, (leg, hi), (leg, mid), gates[first - 1])
            self.switch(f"{prefix}{first + 1}", model, (leg, mid), (leg, lo), gates[first])
        if bypass:
            center = ((a + b) // 32) * 16
            cell, gate = bypass
            self.switch(f"{prefix}5", cell, (a, mid), (center, mid), gate, "R90" if a > center else "R270")
            self.switch(f"{prefix}6", cell, (b, mid), (center, mid), gate, "R90" if b > center else "R270")
        side = 1 if outputs_right else -1
        out, takeoff = a + side*64, b + side*32
        s.wire((a, mid), (out, mid))
        s.wire((b, mid), (takeoff, mid), (takeoff, lo-32), (out, lo-32))
        return (b, hi), (b, lo), (out, mid), (out, lo-32)

    def split_leg(self, x, y, phase, gates, model, middle):
        s = self.sheet
        s.section(x, y, 720, f"Phase {phase}  |  T-type bridge")
        leg, junction, neutral = x + 592, x + 352, x + 112
        hi, mid, lo = y + 112, y + 352, y + 592
        for net, port in (("DC_P", (leg, hi)), ("0", (leg, lo)), ("MID", (neutral, mid))):
            self.grid_rails[net].append(port)
        self.switch(f"Q_{phase}1", model, (leg, hi), (leg, mid), gates[0])
        self.switch(f"Q_{phase}2", model, (leg, mid), (leg, lo), gates[1])
        self.switch(f"Q_{phase}3", middle, (leg, mid), (junction, mid), gates[2], "R90")
        self.switch(f"Q_{phase}4", middle, (neutral, mid), (junction, mid), gates[2], "R270")
        return (leg, mid)

    def lcl(self, x, y, phase, neutral, hot, return_port, initial, angle):
        v, s = self.v, self.sheet
        external = self.topology.startswith("ac_")
        note = "L1 bridge-side   /   L2 PCC-side"
        if external:
            note += "   /   external PV current at PCC"
        s.section(x, y, 960 if external else 704, f"{phase}  |  LCL and grid", note)
        s.text(x, y+80, f"L1 {v['ac_l1_uh']:g} uH   /   L2 {v['ac_l2_uh']:g} uH   /   Cf {v['ac_cf_uf']:g} uF   /   Rd {v['ac_rd_ohm']:g} ohm", size=1)
        start, tap, pcc, source = x + 32, x + 240, x + 464, x + 608
        top, middle, bottom = y + 352, y + 464, y + 560
        key = f"L1_{phase}"
        self.sensed_span("ind", key, "{LAC1} Rser={RAC/2+100u}", (start, top), (tap, top),
                         f"SW_{phase}", first=True, options=_initial(initial[0]))
        self.sensed_span("ind", f"L2_{phase}", "{LAC2} Rser={RAC/2+100u}", (tap, top), (pcc, top),
                         f"GRID_{phase}", options=_initial(initial[1]))
        s.span("cap", f"C_F_{phase}", "{CF} Rser=1m", (tap, top), (tap, middle),
               options=_initial(initial[2]))
        s.span("res", f"R_D_{phase}", "{max(RD,100u)}", (tap, middle), (tap, bottom), hide_value=True)
        s.flag((tap, top), f"X_{phase}")
        s.flag((tap, middle), f"RC_{phase}")
        s.wire(hot, (start, top))
        s.flag((start, top), f"SW_{phase}")
        s.flag((pcc, top), f"GRID_{phase}")
        if return_port is not None:
            s.wire(return_port, (tap, bottom))
        s.wire((tap, bottom), (source, bottom))
        s.wire((pcc, top), (source, top))
        source_name = f"V_GRID_{phase}"
        sine = f"SINE(0 {{sqrt(2)*VPH}} {{FGRID}} 0 0 {_number(90 + angle)})"
        s.span("voltage", source_name, sine, (source, top), (source, bottom), hide_value=True)
        if phase in ("A", "L"):
            s.flag((source, bottom), neutral)
        s.text(source-112, bottom+64, f"{v['grid_v']/math.sqrt(3 if self.split else 1):g} Vrms / {v['grid_hz']:g} Hz", size=1)
        if external:
            shift = self.add_param(f"EXT_ANGLE_{phase}", math.radians(angle))
            xp = x + 816
            s.wire((source, top), (xp, top))
            s.wire((source, bottom), (xp, bottom))
            s.span("bi", f"B_PV_{phase}", f"I={{EXT_PK}}*cos({{WG}}*time+{shift})",
                   (xp, bottom), (xp, top), hide_value=True)
        if self.split:
            self.star_ports.append((xp if external else source, bottom))
        self.measurements += [f"I_GRID_{phase}_RMS RMS I(L2_{phase})",
                              f"P_PCS_{phase} AVG V(GRID_{phase},{neutral})*I(L2_{phase})",
                              f"P_PCC_{phase} AVG V(GRID_{phase},{neutral})*I({source_name})"]
        if phase in ("L", "A"):
            # The single-phase PCS shunt is before L1. Three-phase and standalone
            # AC-current measurements are on the grid side of the LCL filter.
            sense = self.network.ports.get("inverter_current", self.network.ports.get("current")).branch
            self.measurements.extend((f"IINV_PK_NEG MIN I({sense})", f"IINV_PK_POS MAX I({sense})"))

    def grid(self, x, y):
        v = self.v
        phases = len(self.network.phases)
        has_heric = "Q_H5" in self.network.parts
        power = self.op["grid_power_w"]
        fs, line = v["ac_fs_khz"] * 1e3, v["grid_hz"]
        phase_v = self.network.parts["V_GRID_" + self.network.phases[0]].value
        f = self.network.filter(self.network.phases[0])
        l1, l2, cap, rd, copper = f.l1, f.l2, f.cf, f.rd, f.copper
        for name, setting in (("P_PCC", v["power_w"]), ("P_PV", v.get("pv_power_w", 0.)),
                              ("P_PCS", "{P_PCC-P_PV}" if self.topology.startswith("ac_") else "{P_PCC}"),
                              ("VPH", phase_v), ("FGRID", line), ("NPH", phases), ("PF", v["pf"]),
                              ("LAC1", l1), ("LAC2", l2), ("CF", cap), ("RD", rd), ("RAC", copper)):
            self.add_param(name, setting)
        if self.igbt:
            on_r = v["igbt_r_mohm"] if power >= 0 else v["igbt_diode_mohm"]
            on_v = v["igbt_vce_v"] if power >= 0 else v["igbt_diode_v"]
        else:
            on_r, on_v = v["mos_r_mohm"], 0.
        path_count = 1.5 if self.split else 2.
        self.add_param("RAC_SW", path_count * on_r * 1e-3)
        self.add_param("VAC_SW", path_count * on_v)
        references = (
            ("WG", "{2*pi*FGRID}"), ("IR", "{P_PCS/(NPH*VPH)}"),
            ("II", "{-abs(IR)*sqrt(max(0,1/(PF*PF)-1))}"), ("ZCI", "{-1/(WG*CF)}"),
            ("VNR", "{VPH+RAC/2*IR-WG*LAC2*II}"), ("VNI", "{RAC/2*II+WG*LAC2*IR}"),
            ("ICR", "{(VNR*RD+VNI*ZCI)/(RD*RD+ZCI*ZCI)}"),
            ("ICI", "{(VNI*RD-VNR*ZCI)/(RD*RD+ZCI*ZCI)}"),
            ("VR", "{VNR+(RAC/2+RAC_SW)*(IR+ICR)-WG*LAC1*(II+ICI)}"),
            ("VI", "{VNI+(RAC/2+RAC_SW)*(II+ICI)+WG*LAC1*(IR+ICR)}"),
        )
        for name, expression in references:
            self.add_param(name, expression)
        if self.topology.startswith("ac_"):
            self.add_param("EXT_PK", "{sqrt(2)*P_PV/(NPH*VPH)}")
        carrier = self.carrier("AC", fs, v["ac_phase_deg"])
        enable = "if(abs({P_PCS})>1u,1,0)"
        model = self.device("AC", v["mos_r_mohm"] * .001)
        neutral = "AC_STAR" if self.split else "GRID_N"
        if self.split:
            self.controls.append("R_ACREF AC_STAR MID 100k")
            middle = self.device("MID", v["ttype_mid_r_mohm"] * .001)
        elif has_heric:
            bypass = self.device("AUX", v.get("ac_bypass_r_mohm", v["mos_r_mohm"]) * .001, body_drop=v["aux_vf"])
        reference_r = complex(power, -abs(power)*math.sqrt(max(0., 1/v["pf"]**2 - 1))) / (phases * phase_v)
        w = math.tau * line
        node = phase_v + complex(copper / 2, w*l2) * reference_r
        shunt_i = node / complex(rd, -1 / (w * cap)) if power else 0j
        bridge_i = reference_r + shunt_i
        kp = _number(math.tau * min(530., fs / 32) * (l1 + l2))
        for index, phase in enumerate(self.network.phases):
            angle = -120 * index
            rad = math.radians(angle)
            cos = f"cos({{WG}}*time+({_number(rad)}))"
            sin = f"sin({{WG}}*time+({_number(rad)}))"
            rotation = complex(math.cos(rad), math.sin(rad))
            scale = math.sqrt(2)
            initial = (scale * (bridge_i*rotation).real, scale * (reference_r*rotation).real,
                       scale * (shunt_i*rotation / (1j * w * cap)).real)
            sense = self.lowpass(f"IL2_{phase}", f"I(L2_{phase})", min(2500., fs / 8), _number(initial[1]))
            iref = self.behavior(f"IRE_{phase}", f"sqrt(2)*({{IR}}*{cos}-{{II}}*{sin})")
            cmd = self.behavior(f"REF_{phase}", f"sqrt(2)*({{VR}}*{cos}-{{VI}}*{sin})"
                                f"+{{VAC_SW}}*limit({iref},-1,1)+{kp}*({iref}-{sense})")
            if self.split or has_heric:
                rail_p = f"({self.bus_sense}-{self.mid_sense})" if self.split else self.bus_sense
                rail_n = self.mid_sense if self.split else self.bus_sense
                pos_f = f"limit({cmd}/max({rail_p},1),0,1)"
                neg_f = f"limit(-{cmd}/max({rail_n},1),0,1)"
                gp, gn, gz = (f"G_{phase}{name}" for name in ("P", "N", "Z"))
                self.behavior(gp, f"({enable})*pwm({pos_f}-{carrier}-{{DB}})")
                self.behavior(gn, f"({enable})*pwm({neg_f}-{carrier}-{{DB}})")
                self.behavior(gz, f"({enable})*pwm({carrier}-max({pos_f},{neg_f})-{{DB}})")
                if self.split:
                    hot = self.split_leg(x, y, phase, (gp, gn, gz), model, middle)
                    return_port = None
                else:
                    hi, lo, hot, return_port = self.bridge(x, y, 768, "HERIC  |  Grid bridge",
                                                           "Q_H", (gp, gn, gn, gp), model, bypass=(bypass, gz))
            else:
                command = f"limit({cmd}/max({self.bus_sense},1),-.99,.99)"
                gates = []
                for side, sign in (("A", "+"), ("B", "-")):
                    gates.extend(self.pwm_pair("H" + side, f"(.5{sign}.5*{command})", carrier, enable))
                hi, lo, hot, return_port = self.bridge(x, y, 768, "H4  |  Unipolar grid bridge", "Q_H", gates, model)
            if not self.split:
                self.grid_rails["DC_P"].append(hi)
                self.grid_rails["0"].append(lo)
            self.lcl(x + 848, y, phase, neutral, hot, return_port, initial, angle)
            y += 704
        period = 1 / line
        return y, 3 * period, 2 * period

    def balance(self, x, y):
        v, s = self.v, self.sheet
        inductance = v["balance_l_uh"] * 1e-6
        resistance = v["balance_r_mohm"] * 1e-3
        frequency = v["balance_fs_khz"] * 1e3
        s.section(x, y, 480, "Active midpoint balance", "Positive L_BAL current injects into MID")
        left, right = x + 448, x + 80
        hi, mid, lo = y + 112, y + 352, y + 592
        for net, port in (("DC_P", (left, hi)), ("0", (left, lo)), ("MID", (right, mid))):
            self.grid_rails[net].append(port)
        family = self.device("BAL", v["balance_rds_mohm"] * .001)
        s.span("ind", "L_BAL", _reference(inductance, resistance), (left, mid), (right, mid))
        carrier = self.carrier("BAL", frequency, v["balance_phase_deg"])
        kp = self.add_param("KBAL", v["balance_kp_a_v"])
        limit = self.add_param("IBAL_MAX", v["balance_limit_a"])
        mid_error = f"({self.mid_sense}-.5*{self.bus_sense})"
        target = self.behavior("REF_BAL", f"limit(-{kp}*{mid_error},-{limit},{limit})")
        track = _number(math.tau * min(1300., frequency / 20) * inductance)
        sense = self.lowpass("IL_BAL", "I(L_BAL)", frequency / 8, "0")
        duty = self.behavior("D_BAL", f"limit(({self.mid_sense}+{_number(resistance)}*{target}"
                             f"+{track}*({target}-{sense}))/max({self.bus_sense},1),.02,.98)")
        gates = self.pwm_pair("BAL", duty, carrier)
        self.switch("Q_BALH", family, (left, hi), (left, mid), gates[0])
        self.switch("Q_BALL", family, (left, mid), (left, lo), gates[1])
        self.measurements.append("I_BAL_RMS RMS I(L_BAL)")

    def isolated_module(self, x, y, index, phase, state):
        v, s = self.v, self.sheet
        kind = state["kind"]
        suffix = str(index)
        f = state["frequency_hz"]
        self.frequencies.append(f)
        if index == 1:
            self.add_param("FS_ISO", f)
            self.add_param("NTR", state["turns_ratio"])
            if kind == "dab":
                self.add_param("SHIFT", state["phase_cycles"])
        clock = f"time*{{FS_ISO}}+({_number(phase/360)})"
        active = bool(state["bus_power_w"])
        high = f"HB{suffix}"
        low = f"LB{suffix}"
        if kind == "dab":
            correction = f"+.001*({{VBUS}}-{self.bus_sense})" if self.topology in COUPLED_TITLES else ""
            low_phase = f"{clock}+limit({{SHIFT}}{correction},-.245,.245)"
            high_phase = clock
            high_active = low_active = active
        else:
            high_phase = low_phase = clock
            # The source bridge excites the resonant tank. The opposite bridge
            # rectifies with the anti-parallel diodes in this open-loop bench.
            low_active = active and state["cllc_discharging"]
            high_active = active and not state["cllc_discharging"]
        model = self.device("ISO", v["dc_mos_r_mohm"] * 1e-3)
        bridges = {}
        for side, label, bridge_x, phase_expr, enable in (
                ("L", low, x, low_phase, low_active), ("H", high, x+1776, high_phase, high_active)):
            wave = f"cos(2*pi*({phase_expr}))"
            p, n = f"G_{label}P", f"G_{label}N"
            self.behavior(p, f"{int(enable)}*pwm({wave}-{{DB}})")
            self.behavior(n, f"{int(enable)}*pwm(-{wave}-{{DB}})")
            bridges[side] = self.bridge(bridge_x, y, 544, f"{kind.upper()} {index}  |  " + ("Bus bridge" if side == "H" else "Battery bridge"),
                                        f"Q_{label}_", (p, n, n, p), model, outputs_right=side == "L")
        xx = x + 608
        s.section(xx, y, 1088, f"{kind.upper()} {index}  |  Transformer and tank",
                  f"Turns {state['turns_ratio']:.3g}:1   /   carrier phase {phase:g} deg")
        ya, yb = y + 352, y + 560
        wind_l, wind_h = xx + 432, xx + 672
        for side, at, terminal in (("H", wind_h, high), ("L", wind_l, low)):
            if kind == "cllc":
                lm = self.add_param("LMH", v["cllc_lm_uh"] * 1e-6) if index == 1 and side == "H" else "{LMH}"
            else:
                lm = self.add_param("LMH", .005) if index == 1 and side == "H" else "{LMH}"
            value = lm if side == "H" else "{LMH/(NTR*NTR)}"
            s.span("ind", f"L_TR{suffix}_{side}", value, (at, ya), (at, yb), hide_value=True)
            hot, cold = bridges[side][2:]
            s.wire(cold, (at, yb))
            s.flag(cold, f"{terminal}_N")
            s.flag(hot, f"{terminal}_P")
        self.controls.append(f"K_TR{suffix} L_TR{suffix}_H L_TR{suffix}_L .99999")
        rh, rl = v["iso_hv_dcr_mohm"] * .001, v["iso_lv_dcr_mohm"] * .001
        low_port, high_port = xx + 16, xx + 1072
        s.wire(bridges["L"][2], (low_port, ya))
        s.wire(bridges["H"][2], (high_port, ya))
        if kind == "dab":
            s.span("ind", f"L_LEAK{suffix}", _reference(v["dab_leakage_uh"]*1e-6, rh),
                   (high_port, ya), (wind_h, ya))
            s.span("res", f"R_LV{suffix}", _number(max(.0001, rl)), (low_port, ya), (wind_l, ya))
        else:
            n = state["turns_ratio"]
            l_h, c_h = v["cllc_hv_l_uh"] * 1e-6, v["cllc_hv_c_nf"] * 1e-9
            l_l = v["cllc_lv_l_uh"] * 1e-6 or l_h / n**2
            c_l = v["cllc_lv_c_nf"] * 1e-9 or c_h * n**2
            for side, port, wind, mid, inductance, capacitor, rs, esr in (
                    ("H", high_port, wind_h, xx+864, l_h, c_h, rh, v["cllc_cr_hv_esr_mohm"]),
                    ("L", low_port, wind_l, xx+224, l_l, c_l, rl, v["cllc_cr_lv_esr_mohm"])):
                tail = suffix + side
                s.span("ind", f"L_R{tail}", _reference(inductance, rs), (port, ya), (mid, ya))
                s.span("cap", f"C_R{tail}", _reference(capacitor, esr*.001), (mid, ya), (wind, ya))
        return bridges["L"][:2], bridges["H"][:2]

    def power_path(self):
        s, v = self.sheet, self.v
        state = self.op.get("isolated_battery")
        count = self.network.modules
        front_width = max(1088 if self.has_pv else 0, 384+480*count if count else 0)
        spine = 2976 if state else front_width+96
        bus_x = spine+96 if front_width else 48
        grid_y = 320 if self.has_pv and self.has_grid else 144
        bus_hi, bus_lo = self.bus(bus_x, grid_y)
        grid_x = bus_x + (688 if self.split else 464)
        y = 144
        positive, negative, isolated_returns = [], [], []
        if self.has_pv:
            if self.topology == "pv":
                inputs = [(v["low_v"], v["power_w"]/(v["dc_eta"]/100.), v["pv_phase_deg"])]
            else:
                first = v["pv_power_w"]*v["pv1_share_pct"]/100
                inputs = [(v["pv_low_v"], first, v["pv_phase_deg"]),
                          (v["pv2_low_v"] or v["pv_low_v"], v["pv_power_w"]-first, v["pv_phase_deg"]+v["pv2_phase_deg"])]
            for index, (voltage, power, phase) in enumerate(inputs, 1):
                hi, lo = self.boost(144, y, index, voltage, power, phase)
                positive.append(hi)
                negative.append(lo)
                y += 432
        if self.has_battery:
            bat_hi, bat_lo = self.battery_supply(144, y, bool(state))
            angles = phase_angles(v, count)
            if state:
                bat_highs, bat_lows = [bat_hi], [bat_lo]
                negative.append((bat_lo[0], bat_lo[1]+192))  # SPICE reference resistor
                for index, angle in enumerate(angles, 1):
                    lv, hv = self.isolated_module(480, y, index, angle, state)
                    bat_highs.append(lv[0])
                    bat_lows.append(lv[1])
                    positive.append(hv[0])
                    isolated_returns.append(hv[1])
                    y += 784
                s.spine(384, bat_highs)
                s.spine(320, bat_lows)
            else:
                for index, angle in enumerate(angles):
                    hi, lo, tap = self.buck_boost(464+480*index, y, index+1, angle)
                    positive.append(hi)
                    s.wire(bat_hi, tap)
                    s.wire(bat_lo, lo)
                negative.append(bat_lo)
                y += 688
        if positive:
            s.spine(spine, [bus_hi, *positive])
            # A non-isolated battery already supplies a sheet-wide negative rail.
            # The isolated case needs a separate return below the floating bridges.
            return_y = max(p[1] for p in [bus_lo, *negative, *isolated_returns]) + (64 if state else 0)
            s.spine(64, [*negative, (64, return_y)])
            if isolated_returns:
                s.spine(spine-96, [*isolated_returns, (spine-96, return_y)])
            s.wire((64, return_y), (bus_lo[0], return_y), bus_lo)
            y = max(y, return_y+48)
        floor = max(y, bus_lo[1]+112)
        notes = (48, floor+32)
        if self.has_grid:
            grid_floor, stop, measure = self.grid(grid_x, grid_y)
            if "L_BAL" in self.network.parts:
                self.balance(grid_x, grid_floor)
                grid_floor += 704
            for net, anchor, lane in (("DC_P", bus_hi, 432), ("0", bus_lo, 560),
                                      ("MID", (bus_hi[0],grid_y+352), 496)):
                ports = self.grid_rails[net]
                if len(ports) == 1:
                    s.wire(anchor, ports[0])
                elif ports:
                    s.spine(bus_x+lane, [anchor, *ports])
            if self.star_ports:
                s.spine(max(p[0] for p in self.star_ports)+128, self.star_ports)
            floor = max(floor, grid_floor)
            notes = ((bus_x+160, grid_floor+80) if floor-grid_floor >= 480
                     else (48, floor+32))
        else:
            stop = 320 / min(self.frequencies)
            measure = 240 / min(self.frequencies)
        return floor, stop, measure, notes

    def draw_model_index(self, panes):
        s, v = self.sheet, self.v
        x = 48 - s.left_margin
        width = s.left_margin - 96
        s.section(x, 36, width, "Key models", "Right-click a .model directive to edit.")
        groups = []
        if self.has_pv:
            pv_title = "PV array / Boost" if v.get("pv_power_w", v["power_w"]) else "PV array / Boost (idle)"
            groups.append((pv_title, f"B_STR1  |  Q_PV1 = {self.model_names['PV']}  |  D_PV1 = DBOOST",
                           ("PV", "DBOOST")))
        elif self.topology.startswith("ac_"):
            phase = "A" if self.split else "L"
            groups.append(("AC-coupled PV", f"B_PV_{phase}   |   PCC current source, {v['pv_power_w']:g} W", ()))
        if self.has_battery:
            isolated = self.op.get("isolated_battery")
            if isolated:
                kind = isolated["kind"]
                tank = "L_LEAK1" if kind == "dab" else "L_R1H / C_R1H"
                groups.append((f"Battery / {kind.upper()}", f"Q_HB1_1 = {self.model_names['ISO']}  |  K_TR1 / {tank}", ("ISO",)))
            else:
                groups.append(("Battery / Buck-Boost", f"Q_BDC1H = {self.model_names['BDC']}  |  L_BDC1", ("BDC",)))
        caps = "C_DC_P / C_DC_N" if self.split else "C_DC"
        groups.append(("Split DC link" if self.split else "DC link",
                       f"{caps}   |   {v['bus_v']:g} V, {v['bus_cap_uf']:g} uF equivalent", ()))
        if self.has_grid:
            power = self.op["grid_power_w"]
            mode = "rectifying" if power < 0 else "inverting" if power > 0 else "standby"
            if self.split:
                groups.append((f"T-type / {mode}", f"Q_A1 = {self.model_names['AC']}  |  Q_A4 = {self.model_names['MID']}", ("AC", "MID")))
            elif "AUX" in self.model_names:
                groups.append((f"HERIC / {mode}", f"Q_H1 = {self.model_names['AC']}  |  Q_H5 = {self.model_names['AUX']}", ("AC", "AUX")))
            else:
                groups.append((f"H4 / {mode}", f"Q_H1 = {self.model_names['AC']}   |   L1_L / L2_L", ("AC",)))
        if "BAL" in self.model_names:
            groups.append(("Midpoint balance", f"Q_BALH = {self.model_names['BAL']}  |  L_BAL", ("BAL",)))
        if self.igbt:
            groups.append(("IGBT forward junction", "D_FWD inside each IGBT cell", ("D_IGBT",)))
        y = 160
        for title, parts, keys in groups:
            s.text(x, y, title, size=3)
            s.text(x, y + 42, parts, size=2)
            y += 84
            for key in keys:
                definition = self.front_models[key]
                if len(definition) > 58:
                    definition = definition.replace(" Roff=", "\n+ Roff=", 1)
                s.text(x, y, definition, size=2, directive=True)
                y += 36 * (1 + definition.count("\n"))
            y += 34
        s.section(x, y + 16, width, "Run / default traces")
        y += 84
        for name, traces in panes:
            s.text(x, y, name, size=2)
            s.text(x, y + 34, "    ".join(traces), size=2)
            y += 80
        if self.sampling:
            s.section(x, y+16, width, "Sampling model index", "Nominal front ends / finite acquisition / held codes")
            y += 120
            for ch in self.sampling.channels:
                s.text(x, y, f"{ch.tag}   {ch.port.trace}   ->   ADC_{ch.tag}", size=2)
                s.text(x, y+32, f"{ch.method}   /   {ch.values['adc_bits']} bit   /   {ch.values['sample_rate_hz']:g} Sa/s", size=1)
                y += 78
            s.text(x, y+4, "ALARM = code comparator; gate controls run independently.", size=1)
            if self.sampling.grid_common_mode:
                s.text(x, y+40, "Grid gate conductance uses a continuous transition.", size=1)

    def build(self, *, external=False):
        s, v = self.sheet, self.v
        title = "PCS POWER + SAMPLING" if self.sampling else "PCS POWER"
        s.text(48, 36, title + "  |  " + TOP_NAMES[self.topology], size=4)
        s.text(48, 92, f"{v['power_w']/1000:g} kW   /   DC link {v['bus_v']:g} V   /   "
               + ("IGBT" if self.igbt else "MOSFET") + "   /   Switching schematic", size=1)
        floor, stop, measure, notes = self.power_path()
        self.wire_nets = wiring.verify(s, self.network, self.sampling)
        self.analysis = (stop, measure)
        s.text(48, 124, "Power network  " + self.network.net_id[:16], size=1)
        kind = self.op.get("isolated_battery", {}).get("kind")
        panes = initial_panes(self.topology, v, self.op.get("grid_power_w", 0.), kind)
        dt = 1 / (40 * max(self.frequencies))
        nx, ny = notes
        model_floor = max(floor+64, ny+448)
        if self.sampling:
            self.controls.append("V_SENSE_ONE SENSE_ONE 0 1")
            model_floor, stop = self.sampling.draw(self, model_floor, measure, stop)
            preferred = self.sampling.panes()
            # The power input, pin and ADC code stay together. Retain one
            # complementary power-stage trace without ever duplicating a pane.
            occupied = {trace for _, traces in preferred for trace in traces}
            other = next((p for p in panes if not occupied.intersection(p[1])), None)
            panes = preferred + ([other] if other else [])
        self.plot = plot_settings(panes, measure, stop)
        s.section(nx, ny, 1120, "Transient analysis",
                  f"Measurement window  {measure*1000:g} - {stop*1000:g} ms")
        s.text(nx, ny+96, f".tran 0 {_number(stop)} 0 {_number(dt)} uic", directive=True)
        s.text(nx, ny+136, ".options method=gear reltol=.003", size=1, directive=True)
        if self.has_pv:
            s.text(nx, ny+228, "PV current probes", size=2)
            s.text(nx, ny+272, "-I(V_PV1)    String output, positive into the converter", size=1)
            s.text(nx, ny+304, " I(L_PV1)    Boost inductor, including switching ripple", size=1)
            s.text(nx, ny+336, " I(C_IN1)    Input capacitor ripple current", size=1)
        if self.op.get("isolated_battery", {}).get("kind") == "cllc":
            s.text(nx, ny+380, "CLLC operates at the selected frequency with receiving-side diode rectification.", size=1)
        self.parameters[:0] = [".param DB=.001", ".func tri(x) {abs(2*(x-floor(x))-1)}",
                               ".func pwm(x) {limit(.5+125*x,0,1)}"]
        if self.igbt:
            self.front_models["D_IGBT"] = f".model D_IGBT D(Ron=.0001 Roff=100Meg Vfwd={_number(v['igbt_vce_v'])} Epsilon=.04)"
        self.draw_model_index(panes)
        measurements = [f".meas tran {row} FROM {_number(measure)} TO {_number(stop)}" for row in self.measurements]
        if self.sampling:
            measurements.extend(self.sampling.extra_measures)
        if self.split:
            for port in ("PCS", "PCC"):
                measurements.append(f".meas tran P_{port}_TOTAL PARAM P_{port}_A+P_{port}_B+P_{port}_C")
        if external:
            self.library = "\n".join(("* PCS switching bench. Source from the matching .asc schematic.",
                                      *self.parameters, *self.controls, *self.models, *measurements, ""))
            digest = sha256(self.library.encode("ascii")).hexdigest()[:16]
            self.library_name = f"pcs_bench_{digest}.inc"
            s.text(nx, ny+176, f'.include "{self.library_name}"', size=1, directive=True)
            return s.render()
        y = model_floor
        for x, title, lines in ((48, "Operating parameters", self.parameters), (736, "PWM and feedback", self.controls),
                                 (2240, "Device models and measurements", [*self.models, *measurements])):
            s.text(x, y, title)
            # Short blocks remain individually editable in the schematic.
            yy = y + 44
            for index in range(0, len(lines), 12):
                block = lines[index:index+12]
                s.text(x, yy, "\n".join(block), size=0, directive=True)
                yy += sum(1+line.count("\n") for line in block)*16 + 18
        return s.render()


def compiled_network(network):
    """Verified drawing geometry and operating point for a power graph."""
    bench = _PowerCircuit(network.topology, dict(network.values), network=network)
    bench.build(external=True)
    return bench


def netlist(bench):
    """A self-contained LTspice switching bench, wired directly from named pins."""
    if bench.sampling:
        raise ValueError("独立 CIR 只支持主功率。联合仿真请导出功率与采样 ASC。")
    lines = ["* PCS power network " + bench.network.net_id,
             "* " + TOP_NAMES[bench.topology] + " | closed contacts / EPS open"]
    for part in bench.network.parts.values():
        placed = bench.sheet.symbols[part.ref]
        name = (placed.prefix or "") + part.ref
        lines.append(" ".join((name, *part.nodes, placed.value, placed.options)).strip())
    stop, _ = bench.analysis
    dt = 1 / (40 * max(bench.frequencies))
    lines.extend([*bench.front_models.values(), bench.library.rstrip(),
                  f".tran 0 {_number(stop)} 0 {_number(dt)} uic",
                  ".options method=gear reltol=.003", ".end", ""])
    return "\n".join(lines)


def export_network(bench, target, *, data=None):
    from . import project
    target = Path(target)
    if bench.sampling:
        raise ValueError("联合仿真请使用功率与采样 ASC。")
    wiring.verify(bench.sheet, bench.network)
    if target.suffix.lower() == ".json":
        record = bench.network.snapshot()
        record["verified_drawing"] = True
        if data is not None:
            record["sampling"] = bench.network.channel_bindings(data)
        record["spice"] = {name: dict(value=s.value, options=s.options, prefix=s.prefix or "")
                           for name, s in bench.sheet.symbols.items()}
        project.write_json(target, record)
    elif target.suffix.lower() == ".cir":
        content = netlist(bench).encode("ascii")
        with _staged_file(target, content) as pending:
            _replace_file(pending, target)
    else:
        raise ValueError("请选择 .json 或 .cir 文件。")
    return target


def schematic(topology, values):
    """Return an ASCII .asc for the specified power settings (including old projects)."""
    return _PowerCircuit(topology, finite_values(topology, values)).build()


@contextmanager
def _staged_file(target, raw):
    stream = tempfile.NamedTemporaryFile(dir=target.parent, prefix=".pcs-ltspice-", suffix=".tmp", delete=False)
    pending = Path(stream.name)
    try:
        with stream:
            stream.write(raw)
        yield pending
    finally:
        pending.unlink(missing_ok=True)


def _publish_new(pending, target):
    if os.name == "nt":
        os.rename(pending, target)  # Windows rename fails if the destination already exists.
    else:
        os.link(pending, target)


def _publish_library(target, content):
    """Publish the complete library first. Preserve any user-edited model with the same name."""
    raw = content.encode("ascii")
    with _staged_file(target, raw) as pending:
        candidate = target
        index = 1
        while True:
            try:
                _publish_new(pending, candidate)
                return candidate
            except FileExistsError:
                if candidate.is_file() and candidate.read_bytes() == raw:
                    return candidate
                index += 1
                candidate = target.with_name(f"{target.stem}_{index}{target.suffix}")


@contextmanager
def _drawing_lock(target):
    """Two calculator windows can publish an ASC/PLT pair to the same destination."""
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        # Resolving the file itself can briefly open it while another process replaces it.
        key = sha256(os.fsencode(os.path.normcase(target.parent.resolve() / target.name))).hexdigest()
        mutex = ctypes.c_void_p(kernel.CreateMutexW(None, False, ctypes.c_wchar_p("Local\\PCS-plot-" + key)))
        if not mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            # An abandoned mutex also transfers ownership to this caller.
            if kernel.WaitForSingleObject(mutex, ctypes.c_ulong(0xFFFFFFFF)) not in (0, 0x80):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                yield
            finally:
                kernel.ReleaseMutex(mutex)
        finally:
            kernel.CloseHandle(mutex)
    else:
        import fcntl
        folder = os.open(target.parent, os.O_RDONLY)
        try:
            fcntl.flock(folder, fcntl.LOCK_EX)
            yield
        finally:
            os.close(folder)


def _replace_file(source, destination):
    # Windows readers (including the shell preview) may hold a short non-delete-sharing handle.
    for delay in (0.015, 0.035, 0.08, 0.16):
        try:
            os.replace(source, destination)
            return
        except PermissionError as error:
            if getattr(error, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)
    os.replace(source, destination)


def _publish_drawing(target, content, plot):
    """Keep a user's PLT, or install the matching preset and roll it back if ASC replacement fails."""
    plot_path = target.with_suffix(".plt")
    with _staged_file(target, content.encode("ascii")) as drawing, _drawing_lock(target):
        try:
            previous = plot_path.read_bytes()
        except FileNotFoundError:
            previous = None
        if previous is not None and (previous == plot or not is_generated_plot(previous)):
            _replace_file(drawing, target)
            return
        with _staged_file(plot_path, plot) as preset:
            if previous is None:
                try:
                    _publish_new(preset, plot_path)
                except FileExistsError:
                    # A custom plot created since the read takes precedence.
                    _replace_file(drawing, target)
                    return
            else:
                _replace_file(preset, plot_path)
            try:
                _replace_file(drawing, target)
            except OSError:
                if plot_path.read_bytes() == plot:
                    if previous is None:
                        plot_path.unlink()
                    else:
                        with _staged_file(plot_path, previous) as restore:
                            _replace_file(restore, plot_path)
                raise


def write_project(data, target, *, routes=None, external=False):
    """Export the open project. None selects pure power; explicit routes select joint analysis."""
    topology = data["topology"]
    channels = prepare(data, routes) if routes is not None else ()
    return write(topology, data["power"][topology], target, external=external, channels=channels)


def write(topology, values, target, *, external=False, channels=()):
    """Build before saving, and publish a complete file atomically."""
    target = Path(target)
    if target.suffix.lower() != ".asc":
        raise ValueError("LTspice 原理图文件须使用 .asc 扩展名。")
    circuit = _PowerCircuit(topology, finite_values(topology, values), channels)
    content = circuit.build(external=external)
    if external:
        model = _publish_library(target.with_name(circuit.library_name), circuit.library)
        content = content.replace(f'.include "{circuit.library_name}"', f'.include "{model.name}"')
    _publish_drawing(target, content, circuit.plot)
    return target
