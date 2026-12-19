"""Initial LTspice trace panes for the actual devices in a PCS power export."""
from __future__ import annotations

from hashlib import sha256


def initial_panes(topology, values, grid_power, battery_kind):
    """Return the visible order, from top to bottom. Keep like units in each pane."""
    panes = []
    has_grid = topology not in ("pv", "battery")
    split = topology.endswith("_three")
    ac_pv = topology.startswith("ac_")
    if topology == "pv":
        panes.append(("PV string output", ("-I(V_PV1)",)))
        panes.append(("Boost and input capacitor", ("I(L_PV1)", "I(C_IN1)")))
    elif topology.startswith("dc_") and values["pv_power_w"] > 0:
        share = values["pv1_share_pct"]
        strings = tuple(f"-I(V_PV{i})" for i, enabled in ((1, share > 0), (2, share < 100)) if enabled)
        panes.append(("PV string output", strings))
    if has_grid:
        phase = "A" if split else "L"
        if ac_pv and values["pv_power_w"] > 0:
            grid = ("PCS and PCC currents" + (" / A" if split else ""),
                    (f"I(L2_{phase})", f"I(V_GRID_{phase})"))
        else:
            grid = ("Grid currents" if split else "Grid current",
                    tuple(f"I(L2_{p})" for p in ("ABC" if split else "L")))
        if grid_power < 0:
            panes.insert(0, grid)
        else:
            panes.append(grid)
    panes.append(("Split DC link", ("V(DC_P,MID)", "V(MID)")) if split else ("DC link", ("V(DC_P)",)))
    if split and values.get("balance_enabled"):
        panes.append(("Midpoint balance", ("I(L_BAL)",)))
    elif topology not in ("pv", "single", "heric"):
        currents = ("-I(V_BAT)",)
        if battery_kind in ("dab", "cllc"):
            winding = "L_LEAK1" if battery_kind == "dab" else "L_R1H"
            currents += (f"I({winding})",)
        elif topology == "battery":
            currents += ("I(L_BDC1)",)
        battery = ("Battery / + discharge", currents)
        if topology == "battery":
            panes.insert(0, battery)
        else:
            panes.append(battery)
    return panes


_STAMP = b"; PCS calculator default plot "


def plot_settings(panes, start, stop):
    """Use the measurement window and let LTspice scale each Y axis from its RAW data."""
    lines = ["[Transient Analysis]", "{", f"   Npanes: {len(panes)}", f"   Active Pane: {len(panes)-1}"]
    color = 0
    # Native PLT stores the bottom pane first. Name the physical trace, never an anonymous node.
    for index, (_, traces) in enumerate(reversed(panes)):
        if index:
            lines[-1] += ","
        entries = []
        for trace in traces:
            trace_type = 524288 if trace.startswith("V(") else 34603008
            entries.append(f'{{{trace_type + color},0,"{trace}"}}')
            color += 1
        lines.extend(("   {", f"      traces: {len(traces)} " + " ".join(entries),
                      f"      X: ('m',1,{start:.10g},{(stop-start)/8:.10g},{stop:.10g})",
                      "      Log: 0 0 0", "   }"))
    raw = ("\n".join([*lines, "}", ""])).encode("ascii")
    return raw + _STAMP + sha256(raw).hexdigest().encode("ascii") + b"\n"


def is_generated_plot(raw):
    """A native Save Plot Settings or any manual edit takes ownership of the file."""
    raw = raw.replace(b"\r\n", b"\n")
    body, mark, digest = raw.rpartition(_STAMP)
    return bool(mark) and digest.rstrip(b"\n") == sha256(body).hexdigest().encode("ascii")
