"""Connect editable measurement circuits to the selected power-stage transient."""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil, tau

from . import mcu
from .circuit import Port, compile_power
from .model import METHODS, _adc_code, _make_network, _validated
from .project import sampling_points


def num(value):
    return f"{value:.10g}"


def volts(pos, neg="0"):
    return f"V({pos})" if neg == "0" else f"V({pos},{neg})"


def power_ports(topology, power):
    """Terminals on the common power graph before Kelvin shunts are inserted."""
    return dict(compile_power(topology, power).ports)


def unavailable_reason(route, point):
    if point.kind == "temperature":
        return "需要测点热网络及温度激励"
    if route in ("eps_voltage", "eps_current", "relay_diag_1", "relay_diag_2"):
        return "需要 EPS 负载或独立继电器触点模型"
    return "需要 PE 回路、对地阻抗或漏电注入模型"


def usual_routes(ports):
    return tuple(r for r in ("bus_voltage", "inverter_current", "boost_current_1",
                             "voltage", "current") if r in ports)


@dataclass
class Channel:
    tag: str
    kind: str
    method: str
    port: Port
    values: dict
    adc_source: str
    device: str


def prepare(data, routes):
    topology = data["topology"]
    points = sampling_points(topology)
    ports = power_ports(topology, data["power"][topology])
    bindings = mcu.inspect_bindings(data["mcu"], points)
    channels = []
    for route in dict.fromkeys(routes):
        if route not in ports or route not in points:
            raise ValueError(f"当前功率原理图没有 {points[route].name if route in points else route} 的测量端口。")
        point, record, binding = points[route], data["channels"][route], bindings[route]
        method = record["method"]
        if method not in point.methods:
            raise ValueError(f"{point.name}的采样方法无效。")
        values = _validated(METHODS[point.kind][method], record["values"], point.kind)
        source = "channel ADC"
        if binding["status"] == "ok":
            chip = data["mcu"]["devices"][binding["role"]]
            values.update(adc_bits=chip["adc_bits"], adc_ref_v=chip["adc_ref_v"])
            source = f"{binding['role']} MCU / pin {binding['pin']}"
        if values["adc_acq_us"] >= 1e6 / values["sample_rate_hz"]:
            raise ValueError(f"{point.name}的 ADC 采集窗口须短于采样周期。")
        if "op_output_low_v" in values and max(0., values["op_output_low_v"]) >= min(
                values["supply_v"], values["op_output_high_v"]):
            raise ValueError(f"{point.name}的运放输出摆幅与模拟供电没有有效交集。")
        channels.append(Channel(point.code, point.kind, method, ports[route], values, source,
                                record.get("device", "")))
    if not channels:
        raise ValueError("请选择至少一路采样电路。")
    return channels


def _ascii_label(value):
    return "".join(c if " " <= c <= "~" and c not in "\\;" else " " for c in str(value)).strip()


# Differential input, finite gain-bandwidth and slew, with a single dominant
# pole. The two supply pins are the configured lower/upper output swing limits.
_OP_MODEL = """.subckt PCS_RX P N HI LO OUT params: GBW=1Meg SR=1Meg
Bgm 0 X I=limit(6.283185307e-9*{GBW}*V(P,N),-{SR}*1n,{SR}*1n)
Cdom X 0 1n
Rdom X 0 {1e6/(6.283185307e-9*GBW)}
Bclamp X 0 I=(max(V(X,HI),0)+min(V(X,LO),0))
Bout OUT 0 V=limit(V(X),V(LO),V(HI))
.ends PCS_RX"""


class SamplingBench:
    def __init__(self, channels):
        self.channels = tuple(channels)
        self.shunts = {}
        self.kelvin = {}
        self.clocks = {}
        self.extra_measures = []
        self.grid_common_mode = any(ch.port.pos.startswith("GRID_") and ch.method in
                                    ("differential", "dc_component") for ch in self.channels)
        for ch in self.channels:
            if ch.port.branch and ch.method != "hall":
                group = self.shunts.setdefault(ch.port.branch, {})
                group.setdefault(ch.values["r_shunt_ohm"], ch.tag)

    def series_span(self, sheet, symbol, name, value, start, end, terminal_net, *, first=False, **options):
        """Put the real shunt and its Kelvin taps in series with the power element."""
        group = self.shunts.get(name)
        if not group:
            sheet.span(symbol, name, value, start, end, **options)
            return
        if first:
            start, end = end, start
        dx = (end[0] > start[0]) - (end[0] < start[0])
        dy = (end[1] > start[1]) - (end[1] < start[1])
        joint = (end[0] - 112 * dx, end[1] - 112 * dy)
        a, b = (joint, start) if first else (start, joint)
        sheet.span(symbol, name, value, a, b, **options)
        # The full-band and DC channels may share L1. Equal shunts represent
        # one physical part. Two distinct requested shunts have separate taps.
        left, right = joint, end
        if len(group) == 2:
            left = (joint[0] + 128*abs(dy), joint[1] - 128*abs(dx))
            right = (end[0] + 128*abs(dy), end[1] - 128*abs(dx))
            sheet.wire(left, right)
        segments = ((joint, end),) if len(group) == 1 else ((joint, left), (right, end))
        for i, ((resistance, tag), (a, b)) in enumerate(zip(group.items(), segments)):
            hi = f"K_{name}_{i}"
            lo = terminal_net if i == len(group)-1 else f"K_{name}_{i+1}"
            pins = (b, a) if first else (a, b)
            sheet.span("res", "RSH_" + tag, num(resistance), *pins)
            sheet.flag(a, hi)
            sheet.flag(b, lo)
            self.kelvin[name, resistance] = (lo, hi) if first else (hi, lo)

    def draw(self, c, floor, measure, stop):
        if any("op_gbw_mhz" in ch.values for ch in self.channels):
            c.models.append(_OP_MODEL)
        if any(ch.values["adc_bits"] > 24 for ch in self.channels):
            c.parameters.append(".options numdgt=15")
        c.parameters.append(".func adc_even(x) {if(x-floor(x)==.5,2*floor(x/2+.5),floor(x+.5))}")
        base_window = stop - measure
        y = (floor + 15) // 16 * 16
        c.sheet.section(48, y, 3072, "Sampling front ends  |  Power and acquisition in one transient",
                        "PIN = analog input, ADC = pin voltage relative to ADC return, CODE = held count, READ = input units.")
        for i, ch in enumerate(self.channels):
            x = 48 + (i % 2)*1680
            row = y + 112 + (i//2)*704
            self._channel(c, ch, x, row)
            if ch.method == "dc_component":
                v = ch.values
                fs = v["sample_rate_hz"]
                n = max(1, round(v["dc_window_cycles"] * fs / v["dc_line_hz"]))
                acq = v["adc_acq_us"]*1e-6
                edge = min(10e-9, acq/20, (1/fs-acq)/20)
                capture = acq + edge/2
                start = ceil((measure-capture)*fs)/fs + capture
                end = start + n/fs
                self.extra_measures.extend((
                    f".meas tran DC_{ch.tag} AVG V(READ_{ch.tag}) FROM {num(start)} TO {num(end)}",
                    f".meas tran DC_ALARM_{ch.tag} PARAM if(abs(DC_{ch.tag})>={num(v['dc_limit_abs'])},1,0)"))
                c.sheet.text(x+24, row+614, f"DC estimate: {n} held samples, {start*1000:.3f} - {end*1000:.3f} ms.", size=1)
                stop = max(stop, end + 1/fs)
            else:
                # Even a slow channel must capture at least one fresh code in the result window.
                stop = max(stop, measure + 1/ch.values["sample_rate_hz"] + ch.values["adc_acq_us"]*1e-6)
        windows = ceil((stop-measure)/base_window - 1e-12)
        return y+112+((len(self.channels)+1)//2)*704, measure + windows*base_window

    def _channel(self, c, ch, x, y):
        s, t, v = c.sheet, ch.tag, ch.values
        method = {"dc_component": "Differential / DC average", "differential": "Differential",
                  "divider": "Resistor divider", "isolated": "Isolated voltage",
                  "shunt": "Non-inverting shunt", "hall": "Hall sensor"}[ch.method]
        s.section(x, y, 1584, f"{t}  |  {method}    {ch.port.trace}",
                  f"{_ascii_label(ch.adc_source)}    {v['adc_bits']} bit / {v['adc_ref_v']:g} V    "
                  f"{v['sample_rate_hz']:g} Sa/s    acquisition {v['adc_acq_us']:g} us")
        ref = "0"
        if ch.method in ("shunt", "differential", "dc_component"):
            self._amplifier(c, ch, x, y)
        elif ch.method in ("divider", "isolated"):
            ref = self._divider(c, ch, x, y)
        else:
            self._hall(c, ch, x, y)
        self._adc(c, ch, x, y, ref)
        if ch.port.branch:
            c.controls.append(f"B_IN_{t} IN_{t} 0 V={ch.port.trace}")
        s.text(x+24, y+574, f"Add traces: V(ADC_{t})    V(CODE_{t})    V(READ_{t})    V(ALARM_{t})", size=1)
        c.measurements.extend((f"SRC_{t}_AVG AVG {ch.port.trace}", f"ADC_{t}_AVG AVG V(ADC_{t})",
                               f"CODE_{t}_MIN MIN V(CODE_{t})", f"CODE_{t}_MAX MAX V(CODE_{t})",
                               f"READ_{t}_AVG AVG V(READ_{t})", f"ALARM_{t}_MAX MAX V(ALARM_{t})"))

    @staticmethod
    def _arm(s, ch, name, a, b):
        # Equal series resistors have the same two-terminal impedance as their sum.
        v = ch.values
        n = v.get("series_count", 1)
        s.span("res", f"R_{name}_{ch.tag}", f"{{{n}*{num(v['r_high'])}}}" if n > 1 else num(v["r_high"]), a, b)

    @staticmethod
    def _bias(c, tag, ref, value):
        if value == 0:
            return ref
        node = "BIAS_" + tag
        c.controls.append(f"V_{node} {node} {ref} {num(value)}")
        return node

    def _opamp(self, c, ch, plus_at, noise_gain=1.):
        v, t, s = ch.values, ch.tag, c.sheet
        poles = f"GBW={num(v['op_gbw_mhz']*1e6/noise_gain)} SR={num(v['op_slew_v_us']*1e6)}"
        pos, neg, vhi, vlo, out = s.part(r"OpAmps\opamp2", "U_"+t, "PCS_RX", plus_at,
                                          options=poles, hide_value=True)
        for pin, suffix, rail, dy in ((vhi, "HI", min(v["supply_v"], v["op_output_high_v"]), -48),
                                      (vlo, "LO", max(0., v["op_output_low_v"]), 48)):
            net = self._bias(c, suffix+"_"+t, "0", rail)
            s.link(pin, net, dy=dy)
        return pos, neg, out

    def _amplifier(self, c, ch, x, y):
        s, t, v = c.sheet, ch.tag, ch.values
        bias = self._bias(c, t, "0", v["offset"])
        plus, minus = ch.port.pos, ch.port.neg
        noninv = ch.method == "shunt"
        if ch.port.branch:
            hi, lo = self.kelvin[ch.port.branch, v["r_shunt_ohm"]]
            if ch.port.reverse:
                hi, lo = lo, hi
            sense = volts(hi, lo)
            plus, minus = f"KP_{t}", f"KN_{t}"
            if noninv:
                c.controls.append(f"B_{plus} {plus} {bias} V={sense}")
                minus = bias
            else:
                cm = num(v["common_mode_v"])
                c.controls.extend((f"B_{plus} {plus} 0 V={cm}+0.5*{sense}",
                                   f"B_{minus} {minus} 0 V={cm}-0.5*{sense}"))
            s.text(x+24, y+90, f"Kelvin {hi} - {lo}   |   ideal common-mode translation", size=1)
        else:
            s.text(x+24, y+90, f"Each input arm: {v['series_count']} x {v['r_high']:g} ohm", size=1)
        pos, neg, out = self._opamp(c, ch, (x+720,y+320))
        end = (x+944, out[1])
        s.wire(out, end)
        upper, lower = (x+96,y+240), (x+96,y+416)
        upper_tap, lower_tap = (x+464,upper[1]), (x+464,lower[1])
        s.flag(upper, minus)
        s.flag(lower, plus)
        if noninv:
            s.span("res", "RG_"+t, num(v["r_gain"]), upper, upper_tap)
            s.wire(lower, lower_tap)
        else:
            self._arm(s, ch, "RM", upper, upper_tap)
            self._arm(s, ch, "RP", lower, lower_tap)
        s.wire(upper_tap, (upper_tap[0],neg[1]), neg)
        s.wire(lower_tap, (lower_tap[0],pos[1]), pos)
        rf = v["r_feedback"] if noninv else v["r_low"]
        spine = x+896
        for symbol, name, value, height in (("res", "RF_", rf, y+192),
                                             ("cap", "CFB_", v["feedback_cap_nf"]*1e-9, y+112)):
            if value:
                a, b = (x+544,height), (spine,height)
                s.wire((a[0],neg[1]), a)
                s.span(symbol, name+t, num(value), a, b)
                s.wire(b, (b[0],out[1]))
        if not noninv:
            for symbol, name, value, px in (("res","RL_",rf,x+496),
                                              ("cap","CR_",v["feedback_cap_nf"]*1e-9,x+624)):
                if value:
                    s.span(symbol, name+t, num(value), (px,pos[1]), (px,y+496))
                    s.flag((px,y+496), bias)
        device = _ascii_label(ch.device)
        s.text(x+744, y+456, f"{device+' / ' if device else ''}GBW {v['op_gbw_mhz']:g} MHz", size=1)

    def _divider(self, c, ch, x, y):
        s, t, v, port = c.sheet, ch.tag, ch.values, ch.port
        iso = ch.method == "isolated"
        ref = port.neg
        bias = ref if iso else self._bias(c, t, ref, v["offset"])
        a, tap, b = (x+96,y+304), (x+464,y+304), (x+464,y+480)
        s.flag(a, port.pos)
        self._arm(s, ch, "RH", a, tap)
        s.span("res", "RL_"+t, num(v["r_low"]), tap, b)
        s.flag(b, bias)
        s.text(x+32, y+168, f"High arm: {v['series_count']} x {v['r_high']:g} ohm  |  primary return: {ref}", size=1)
        end = (x+944,y+304)
        if not iso:
            s.wire(tap, end)
            return ref
        div = "DIV_"+t
        s.flag(tap, div)
        if v["cap_nf"]:
            cf = (x+624,tap[1])
            s.wire(tap, cf)
            s.span("cap", "CF_"+t, num(v["cap_nf"]*1e-9), cf, (cf[0],b[1]))
            s.flag((cf[0],b[1]), ref)
        clipped = f"limit({volts(div,ref)},-{num(v['sensor_max_v'])},{num(v['sensor_max_v'])})"
        level = f"{num(v['offset'])}+{num(v['sensor_gain']*v['gain'])}*{clipped}"
        src, ret = s.part("bv", "B_ISO_"+t, f"V={level}", (x+688,y+320), hide_value=True)
        s.flag(ret, "0")
        # Receiver gain is included in the target; use the corresponding
        # closed-loop bandwidth, slew and low-impedance secondary output.
        pos, neg, out = self._opamp(c, ch, (x+800,y+320), noise_gain=max(1.,v["gain"]))
        s.wire(src, pos)
        s.wire(out, end)
        s.wire(neg, (x+752,neg[1]), (x+752,y+208), (x+912,y+208), (x+912,out[1]))
        return "0"

    @staticmethod
    def _hall(c, ch, x, y):
        s, t, v = c.sheet, ch.tag, ch.values
        signal = f"{num(v['offset'])}+{num(v['gain_mv_a']*.001)}*({ch.port.trace})"
        src, ret = s.part("bv", "B_HALL_"+t, f"V=limit({signal},0,{num(v['supply_v'])})",
                          (x+144,y+304), hide_value=True)
        s.flag(ret, "0")
        pole = (x+560,y+304)
        s.span("res", "R_HALL_"+t, "1k", src, pole)
        s.flag(pole, "HALL_"+t)
        s.span("cap", "C_HALL_"+t, num(1/(tau*1000*v["sensor_bandwidth_hz"])), pole, (pole[0],y+480))
        s.flag((pole[0],y+480), "0")
        buf, ret = s.part("bv", "B_BUF_"+t, f"V=V(HALL_{t})", (x+784,y+304), hide_value=True)
        s.wire(buf, (x+944,y+304))
        s.flag(ret, "0")
        s.text(x+48, y+160, f"{v['gain_mv_a']:g} mV/A   |   zero {v['offset']:g} V   |   sensor pole {v['sensor_bandwidth_hz']:g} Hz", size=1)

    def _adc(self, c, ch, x, y, ref):
        s, t, v = c.sheet, ch.tag, ch.values
        start, pin = (x+944,y+304), (x+1168,y+304)
        if v["filter_r_ohm"]:
            s.span("res", "RFLT_"+t, num(v["filter_r_ohm"]), start, pin)
        else:
            s.wire(start, pin)
        s.flag(pin, "PIN_"+t)
        if v["cap_nf"] and ch.method != "isolated":
            s.span("cap", "CF_"+t, num(v["cap_nf"]*1e-9), pin, (pin[0],y+480))
            s.flag((pin[0],y+480), ref)
        acq, period = v["adc_acq_us"]*1e-6, 1/v["sample_rate_hz"]
        timing = (acq, period)
        if timing not in self.clocks:
            clk = "TRACK_"+t
            self.clocks[timing] = clk
            edge = min(10e-9, acq/20, (period-acq)/20)
            # The closing and opening threshold crossings are acq seconds apart.
            c.controls.extend((f"V_{clk} {clk} 0 PULSE(0 1 0 {num(edge)} {num(edge)} {num(acq-edge)} {num(period)})",
                               f"B_END_{clk} END_{clk} 0 V=1-V({clk})"))
        clk = self.clocks[timing]
        model = "SADC_"+t
        c.models.append(f".model {model} SW(Ron={num(max(1e-6,v['adc_switch_ohm']))} Roff=1e16 Vt=.5)")
        a, b, pos, neg = s.part("sw", "S_ADC_"+t, model, (x+1280,y+304), "R270", hide_value=True)
        s.wire(pin, a)
        s.link(pos, clk, dy=80)
        s.link(neg, "0", dy=48)
        held = (x+1504,b[1])
        s.wire(b, held)
        s.flag(held, "HOLD_"+t)
        s.span("cap", "CSH_"+t, num(v["adc_cap_pf"]*1e-12), held, (held[0],y+480))
        s.flag((held[0],y+480), ref)
        steps = 1 << v["adc_bits"]
        lsb = v["adc_ref_v"]/steps
        net = _make_network(ch.kind, ch.method, v)
        zero = net.nominal(0)
        if ch.method in ("divider", "isolated"):
            gain = v["r_low"]/(v["series_count"]*v["r_high"]+v["r_low"]) * v.get("sensor_gain",1.) * v.get("gain",1.)
        elif ch.method == "hall":
            gain = v["gain_mv_a"]*.001
        elif ch.method == "shunt":
            gain = (1+v["r_feedback"]/v["r_gain"])*v["r_shunt_ohm"]
        else:
            gain = v["r_low"]/(v.get("series_count",1)*v["r_high"]) * v.get("r_shunt_ohm",1.)
        c.controls.extend((f"B_ADC_{t} ADC_{t} 0 V={volts('PIN_'+t,ref)}",
                           f"A_LATCH_{t} HOLD_{t} {ref} END_{clk} 0 0 0 SAMPLE_{t} 0 SAMPLEHOLD",
                           f"B_CODE_{t} CODE_{t} 0 V=limit(adc_even(V(SAMPLE_{t})/{num(lsb)}),0,{steps-1})",
                           f"B_READ_{t} READ_{t} 0 V=(V(CODE_{t})*{num(lsb)}-({num(zero)}))/{num(gain)}"))
        self._alarm(c, ch, net, lsb, steps)
        s.text(x+1040, y+152, f"ADC return: {ref}   |   switch {v['adc_switch_ohm']:g} ohm", size=1)

    @staticmethod
    def _alarm(c, ch, net, lsb, steps):
        """Two code comparators with independent release thresholds and no gate action."""
        v, t = ch.values, ch.tag
        flags = []
        for high, field, sign in ((True, "threshold_high", 1), (False, "threshold_low", -1)):
            trip = _adc_code(net.nominal(v[field]), lsb, steps)
            reset = _adc_code(net.nominal(v[field] - sign*v["hysteresis"]), lsb, steps)
            label = ("OH_" if high else "UL_")+t
            cmp = ">" if high else "<"
            if abs(trip-reset) <= 1:
                c.controls.append(f"B_{label} {label} 0 V=if(V(CODE_{t}){cmp}{num(trip-sign*.5)},1,0)")
            else:
                center, width = sign*(trip+reset)/2, (abs(trip-reset)-1)/2
                model = "TH_"+label
                c.models.append(f".model {model} SW(Ron=1 Roff=1e12 Vt={num(center)} Vh={num(width)})")
                control = f"CODE_{t} 0" if high else f"0 CODE_{t}"
                c.controls.extend((f"S_{label} SENSE_ONE {label} {control} {model}", f"R_{label} {label} 0 100k"))
            flags.append(f"V({label})")
        c.controls.append(f"B_ALARM_{t} ALARM_{t} 0 V=if(max({','.join(flags)})>.5,1,0)")

    def panes(self):
        # Show the first chosen channel end-to-end and a short analog overview.
        # Every other channel remains selectable with Add Trace.
        ch = self.channels[0]
        traces = tuple(f"V(ADC_{x.tag})" for x in self.channels[:3])
        # A current image (1 V/A) lets the native viewer place the current and
        # its reconstructed value on the very same axis.
        physical = f"V(IN_{ch.tag})" if ch.port.branch else ch.port.trace
        unit = "A (1 V/A)" if ch.port.branch else "V"
        return [(f"{ch.tag} / actual and readback, {unit}", (physical, f"V(READ_{ch.tag})")), ("ADC pins / volts", traces),
                (f"{ch.tag} / held ADC counts", (f"V(CODE_{ch.tag})",))]
