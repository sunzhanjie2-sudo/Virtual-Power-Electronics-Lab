"""Independent switched-RC LTspice bench for one rank in an ADC scan."""
import math
import os
from pathlib import Path
import tempfile


def netlist(case, row, values):
    if row.full_lsb is None:
        raise ValueError("请选择已绑定且具有可重复扫描时序的通道。")
    cfg = case["config"]
    period = 1 / row.rate_hz
    acq = row.cycles / cfg["clock_mhz"] * 1e-6
    conv = cfg["conversion_cycles"] / cfg["clock_mhz"] * 1e-6
    dummy = row.slot["dummy"]
    span = acq * (2 if dummy else 1) + (conv if dummy else 0)
    off = period - span
    reset = min(off * .45, conv * .45, 2e-6)
    edge = min(reset * .002, acq * .001, 1e-9)
    lead = reset * 2
    capture = lead + span + 2 * edge
    # During each open interval, any initial pin error contracts by exp(-off/RC).
    # Closed intervals in this passive network cannot amplify that error.
    warmth = math.log(2**case["device"]["adc_bits"] / .001) * row.source * (row.cap_nf * 1e-9) / off
    needed = max(32, 1 + math.ceil(warmth))
    frames = min(512, needed)
    last = (frames-1) * period + capture
    ref = case["device"]["adc_ref_v"]
    lines = [
        f"SAR multiplexed acquisition - {row.code}, ADC {row.lane}, rank {row.rank}",
        "* Isolated test of this ADC pin: constant Thevenin drive and a shared hold capacitor.",
        "* ADJ uses the magnitude of the estimated preceding-voltage step; FULL uses one Vref.",
        "* All steps are translated to a 0 V previous sample. Input span and op-amp clipping are checked in the application.",
        f"* Run and open View > SPICE Error Log. PREV and LAST are frames {frames-1} and {frames}.",
        f"* The pin starts at its target. Warm-up estimate for <0.001 LSB initial-state error: {needed} frames.",
        "* The bench is capped at 512 frames; compare PREV and LAST and extend the transient for longer recovery.",
        f"* App periodic prediction (LSB): ADJ={row.adjacent_lsb:.9g} FULL={row.full_lsb:.9g}",
        f".param QLSB={case['lsb']:.14g} VADJ={row.step_v:.14g} VFULL={ref:.14g}",
        f".model MTRACK SW(Ron={max(values['adc_switch_ohm'], .001):.14g} Roff=1e15 Vt=0.5 Vh=0)",
        ".model MPRE SW(Ron=1m Roff=1e15 Vt=0.5 Vh=0)",
    ]
    def clock(name, start, duration):
        return (f"V{name} {name} 0 PULSE(0 1 {start-edge/2:.14g} {edge:.14g} {edge:.14g}"
                f" {duration-edge:.14g} {period:.14g})")
    # Reset during the available gap before the first aperture. A charge-retaining
    # converter remains floating during the conversion between the two apertures.
    lines.extend([clock("RESET", lead-reset-3*edge, reset), clock("TRACK", lead, acq)])
    if dummy:
        lines.append(clock("AGAIN", lead+acq+conv, acq))
        if cfg["memory"] != "hold":
            lines.append(clock("REZERO", lead+acq+conv-reset-3*edge, reset))
    for k in ("ADJ", "FULL"):
        pin = f"PIN_{k}"
        hold = f"HOLD_{k}"
        source = f"SOURCE_{k}" if row.source else pin
        lines.append(f"VDRIVE_{k} {source} 0 {{V{k}}}")
        if row.source:
            lines.append(f"RS_{k} {source} {pin} {row.source:.14g}")
        if row.cap_nf > 0:
            lines.append(f"CPIN_{k} {pin} 0 {row.cap_nf:.14g}n")
        lines.append(f".ic V({hold})=0" + (f" V({pin})={{V{k}}}" if row.cap_nf and row.source else ""))
        lines.extend([f"CH_{k} {hold} 0 {values['adc_cap_pf']:.14g}p",
                      f"SMUX_{k} {pin} {hold} TRACK 0 MTRACK", f"SPRE_{k} {hold} 0 RESET 0 MPRE"])
        if dummy:
            lines.append(f"SSECOND_{k} {pin} {hold} AGAIN 0 MTRACK")
            if cfg["memory"] != "hold":
                lines.append(f"SCLEAR_{k} {hold} 0 REZERO 0 MPRE")
        for suffix, t in (("PREV", last-period), ("LAST", last)):
            voltage = f"PINREAD_{k}_{suffix}"
            lines.extend([f".meas TRAN {voltage} FIND V({hold}) AT={t:.14g}",
                          f".meas TRAN ERR_{k}_{suffix} PARAM abs(V{k}-{voltage})/QLSB"])
    lines += [".options plotwinsize=0 numdgt=15 trtol=1 reltol=1e-8 vntol=1e-11 abstol=1e-16 chgtol=1e-20",
              f".tran 0 {last+min(conv, off)*.25:.14g} 0 {period/150:.14g}", ".end", ""]
    return "\n".join(lines)


def write(path, case, row, values):
    path = Path(path)
    content = netlist(case, row, values)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_text(content, encoding="ascii")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
