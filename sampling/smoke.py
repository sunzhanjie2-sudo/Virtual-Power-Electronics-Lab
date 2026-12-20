"""Exercise the real desktop routes from the packaged entry point."""
from __future__ import annotations

import json
import math
import sys
from copy import deepcopy
from time import monotonic, sleep
from types import SimpleNamespace
from zipfile import ZipFile

from . import mcu, project, report
from .current_chain import POINT as IINV_POINT, ROUTE as CHAIN_ROUTE
from .devices import with_device
from .model import calculate


def _click(workbench, kind, *, pad=False):
    canvas = workbench.canvas
    canvas.fit()
    workbench.root.update()
    tag = f"pad:{kind}" if pad else f"flow:{kind}"
    candidates = reversed(canvas.find_withtag(tag))
    if kind == "power":
        # Enter from a drawn wire or component, even when the shortcut is present.
        candidates = (item for item in candidates if canvas.type(item) == "line")
    for item in candidates:
        x0, y0, x1, y1 = canvas.bbox(item)
        x, y = (x0 + x1) // 2, (y0 + y1) // 2
        if not (0 < x < canvas.winfo_width() and 0 < y < canvas.winfo_height()):
            continue
        actual = canvas._flow_at(x, y)
        if actual != kind and not (kind == "power" and actual and actual.startswith("power-")):
            continue
        canvas.event_generate("<Motion>", x=x, y=y)
        canvas.event_generate("<ButtonPress-1>", x=x, y=y)
        canvas.event_generate("<ButtonRelease-1>", x=x, y=y)
        workbench.root.update()
        if kind.startswith("power-"):
            if workbench.kind == "power" and workbench.editor.active_stage == kind[6:]:
                return
        elif kind.startswith("mcu-"):
            if workbench.kind == "mcu" and workbench.editor.role == kind[4:]:
                return
        elif workbench.kind == kind:
            return
    raise AssertionError(f"Canvas route did not open: {kind}")


def _snapshot(root, path):
    from PIL import ImageGrab

    root.update()
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        ancestor = ctypes.windll.user32.GetAncestor
        ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
        ancestor.restype = wintypes.HWND
        hwnd = ancestor(root.winfo_id(), 2) or root.winfo_id()
        ImageGrab.grab(window=hwnd).save(path)
    else:
        x, y = root.winfo_rootx(), root.winfo_rooty()
        ImageGrab.grab((x, y, x + root.winfo_width(), y + root.winfo_height())).save(path)


def _sampling_manual(workbench, target, images):
    from .manual import MANUAL_PATH, METHOD_ANCHORS

    root = workbench.root
    pane = workbench.help()
    root.update()
    assert pane.reader is not None
    assert workbench.help() is pane
    document = pane.reader.document
    for anchor in set(METHOD_ANCHORS.values()) | {"contents", "opamp", "adc", "examples", "workflow"}:
        assert document.getElementById(anchor).textContent.strip()
    assert MANUAL_PATH.is_file()
    assert "未校准输入折算误差上界" in pane.reader.get_page_text()
    if images:
        _snapshot(pane.winfo_toplevel(), target.with_name("manual-overview.png"))
    pane.winfo_toplevel().destroy()

    workbench.open_channel("bus_voltage")
    editor = workbench.editor
    editor.tabs.select(editor._method_page)
    root.update()
    editor.manual_button.invoke()
    root.update()
    pane = editor._manual
    assert pane.reader is not None and pane.winfo_ismapped() and not editor.tabs.winfo_ismapped()
    assert pane.anchor == "differential"
    first = pane.reader.html.yview()[0]
    assert first > 0, "Opening the manual should show the current circuit chapter."
    pane._follow_link("#filter")
    root.update()
    assert pane.anchor == "filter"
    assert pane.reader.html.yview()[0] > first
    if images:
        _snapshot(root, target.with_name("manual-embedded.png"))
    _pick(root, editor._method_picker, editor._methods.index("divider"))
    assert pane.anchor == "divider"
    _pick(root, editor._method_picker, editor._methods.index("differential"))
    assert pane.anchor == "differential"
    editor.close_manual()
    root.update()
    assert editor.tabs.select() == str(editor._method_page)
    assert editor._explanation.get("1.0", "end").strip()
    assert workbench.back_to_architecture()
    return {"embedded": True, "method_topics": len(METHOD_ANCHORS), "returns_to_channel": True}


def _switching_study(root, editor, topology):
    views = editor._power_views
    editor.tabs.select(views.wave_page)
    root.update()
    deadline = monotonic() + 12
    while views.study is None and not views.error and monotonic() < deadline:
        sleep(.015)
        root.update()
    assert views.study is not None, views.error or f"Switching study did not finish for {topology}"
    waveforms, losses = views.study["waveforms"], views.study["losses"]
    line, switching = (waveforms["windows"][key] for key in ("line", "switching"))
    assert len(line["time_s"]) > 100 and len(switching["time_s"]) > 100
    assert switching["time_s"][-1] - switching["time_s"][0] < line["time_s"][-1] - line["time_s"][0]
    assert len(waveforms["caps"]) == (2 if topology.endswith("_three") else 1)
    assert ("pv1_a" in switching["series"]) == topology.startswith("dc_")
    assert losses["frequency_rows"] and losses["rows"]
    assert any(item["label"] == "ESR 损耗回代" for item in views.study["coupling"])
    assert any("母线纹波回代后" in item["label"] for item in editor.result["checks"])
    return views


def _observe_switching(root, editor, views, target, images):
    views.select_window("switching")
    views.select_scope("bridge")
    root.update()
    key = "bridge_state"
    original = views._selected.copy()
    assert key in views._signal_vars and key not in original
    views._signal_vars[key].set(True)
    views._toggle_signal(key)
    root.update()
    assert views._selected == original | {key}
    state = views._frames[key]
    first = next(index for index, value in enumerate(state) if value != state[0])
    axis = views._cursor_lines[0].axes
    views._seek_chart(SimpleNamespace(button=1, inaxes=axis, xdata=views._coordinates[first]))
    root.update()
    assert views.playback.index == first
    assert all(cursor.get_xdata()[0] == views._coordinates[first] for cursor in views._cursor_lines)
    overlay = editor.circuit.find_withtag("playback")
    assert overlay
    expected = {1: {"QH1", "QH4"}, -1: {"QH2", "QH3"}, 0: {"QH5", "QH6"}}
    assert editor.circuit._playback.active & {f"QH{i}" for i in range(1, 7)} == expected[state[first]]
    views.playback.step(1)
    assert views.playback.index == first + 1
    assert editor.circuit.find_withtag("playback") == overlay
    views.playback.play()
    deadline = monotonic() + .25
    while views.playback.index == first + 1 and monotonic() < deadline:
        sleep(.012)
        root.update()
    assert views.playback.index != first + 1
    editor.tabs.select(editor._summary)
    root.update()
    assert not views.playback.playing
    editor.tabs.select(views.wave_page)
    root.update()
    if images:
        _snapshot(root, target.with_name("topology-wave-playback.png"))
    return {"selected": sorted(views._selected), "time_s": views._times[first],
            "bridge_state": state[first], "paused_on_tab_switch": True}


def _pick(root, picker, index):
    picker.current(index)
    picker.event_generate("<<ComboboxSelected>>")
    root.update()


def _current_protection(workbench, target, images):
    root = workbench.root
    workbench.chain_entry.invoke()
    root.update()
    assert workbench.kind == CHAIN_ROUTE
    editor = workbench.editor

    def take_solution():
        deadline = monotonic() + 15
        while editor.solution is None and not editor.error and monotonic() < deadline:
            sleep(.014)
            root.update()
        assert editor.solution is not None, editor.error
        return editor.solution

    solution = take_solution()
    base, alternative = (solution[key] for key in ("baseline", "candidate"))
    assert base["timing"]["winner"] == "hardware"
    editor._jump.invoke()
    root.update()
    assert editor.drawing.state["gate"] and editor.drawing.state["hardware"]
    assert editor.playback._time_text.get().startswith("t = 2")
    if images:
        _snapshot(root, target.with_name("current-chain-fault.png"))
    editor.select_view("normal")
    root.update()
    assert not editor.drawing.state["gate"]
    if images:
        _snapshot(root, target.with_name("current-chain-steady.png"))
    editor.select_view("compare")
    root.update()
    assert len(editor._matrix.get_children()) >= 6
    if images:
        _snapshot(root, target.with_name("current-chain-comparison.png"))
    editor._compare_apply.invoke()
    take_solution()
    assert workbench.data["channels"][IINV_POINT]["values"]["feedback_cap_nf"] == 2.2
    editor._compare_apply.invoke()
    take_solution()
    assert workbench.data["channels"][IINV_POINT]["values"]["feedback_cap_nf"] == 1.
    editor._inputs["path"].current(2)
    assert editor.commit()
    changed = take_solution()
    assert changed["baseline"]["timing"]["winner"] == "software"
    editor._inputs["path"].current(0)
    assert editor.commit()
    take_solution()
    editor.select_view("fault")
    root.update()
    editor.playback.play()
    assert editor.playback.playing and workbench.back_to_architecture()
    root.update()
    return {name: {"hardware_us": study["metrics"]["hardware_gate_us"],
                   "software_latest_us": study["metrics"]["software_latest_us"],
                   "ripple_mvpp": study["metrics"]["adc_ripple_mvpp"]}
            for name, study in (("original", base), ("candidate", alternative))}


def _observe_grid_control(workbench, editor, target, images):
    root = workbench.root
    topology = workbench.data["topology"]
    if not editor._control_panel.winfo_manager():
        editor._control_toggle.invoke()
        root.update()
    for key, choice in (("grid_rectifier_control", 2), ("grid_inverter_control", 1)):
        _pick(root, editor._choice_widgets[key][0], choice)
    summary = {}
    for index, direction, algorithm in ((1, "rectifying", 2), (0, "inverting", 1)):
        _pick(root, editor.direction_picker, index)
        views = _switching_study(root, editor, topology)
        wave = views.study["waveforms"]
        control = wave["control"]
        assert control["algorithm"] == algorithm and control["power_ref_w"] == (-6000 if index else 6000)
        assert abs(control["power_measured_w"] - control["power_ref_w"]) < 10
        views.select_window("control_step")
        root.update()
        assert views._shown_window == "control_step" and "grid_ref_a" in views._selected
        assert "bus_v" not in views._frames and "bridge_state" in views._frames
        half = len(views._times) // 2
        views.playback.seek(half)
        assert editor.circuit._playback.frame["grid_ref_a"] == views._frames["grid_ref_a"][half]
        if images and index == 0:
            _snapshot(root, target.with_name("grid-current-control.png"))
        summary[direction] = {k: control[k] for k in ("algorithm", "power_ref_w", "power_measured_w", "tracking_rms_a")}
        views.select_window("switching")
    return summary


def _export_spice_button(workbench, target):
    from .power_spice import PORTABLE_FORMAT
    from .workbench import filedialog

    editor = workbench.editor
    out = target.with_name(target.stem + "-power.asc")
    portable = target.with_name(target.stem + "-portable.asc")
    joint = target.with_name(target.stem + "-sampling.asc")
    original = filedialog.asksaveasfilename
    def choose_single(**options):
        options["typevariable"].set(PORTABLE_FORMAT)
        return str(portable)
    try:
        filedialog.asksaveasfilename = lambda **_options: str(out)
        assert editor.spice_menu.invoke(0)
        filedialog.asksaveasfilename = choose_single
        assert editor.spice_menu.invoke(0)
        filedialog.asksaveasfilename = lambda **_options: str(joint)
        def select_channels():
            dialog = workbench.root.nametowidget(".sampling_export")
            dialog._select(())
            assert dialog.confirm.instate(["disabled"])
            dialog._toggle("bus_voltage")
            dialog._toggle("inverter_current")
            dialog._toggle("pe_detection")
            assert len(dialog.selected) == 2
            dialog.confirm.invoke()
        workbench.root.after(100, select_channels)
        assert editor.spice_menu.invoke(1)
        workbench.root.after(100, lambda: workbench.root.nametowidget(".sampling_export").destroy())
        assert not int(editor.spice_menu.invoke(1))
    finally:
        filedialog.asksaveasfilename = original
    content = out.read_text(encoding="ascii")
    library = out.with_name(content.split('!.include "', 1)[1].split('"', 1)[0])
    control = library.read_text(encoding="ascii")
    standalone = portable.read_text(encoding="ascii")
    for token in ("PCS POWER  |  DC-coupled HERIC", "SYMATTR InstName L_BDC3", "SYMATTR InstName C_DC",
                  "SYMATTR InstName C_IN1", "!.tran ", ";Key models", "!.model SW_PV ", ";Run / default traces"):
        assert token in content and token in standalone
    for token in (".param P_PCC=5900", ".meas tran IINV_PK_NEG MIN I(L1_L)",
                  ".meas tran IINV_PK_POS MAX I(L1_L)", "I_STR1_PP PP -I(V_PV1)"):
        assert token in control and token in standalone and token not in content
    preset = out.with_suffix(".plt")
    plots = preset.read_text("ascii")
    assert plots == portable.with_suffix(".plt").read_text("ascii")
    assert '"-I(V_PV1)"' in plots and '"I(L2_L)"' in plots
    with_sampling = joint.read_text("ascii")
    assert ";Sampling model index" in with_sampling and "SYMATTR InstName CSH_IINV" in with_sampling
    assert "SYMATTR InstName CSH_IB1" not in with_sampling and "CSH_" not in content
    assert '"V(CODE_VBUS)"' in joint.with_suffix(".plt").read_text("ascii")
    return {"file": str(out), "model": library.name, "portable": str(portable), "plot": preset.name,
            "joint": str(joint), "joint_channels": 2, "bytes": out.stat().st_size}


def _select_system(workbench, key):
    if workbench.data["topology"] == key:
        return
    root = workbench.root
    workbench.open_power()
    root.update()
    coupling, grid = project.SYSTEM_TOPS[key]
    _pick(root, workbench.editor.coupling_picker, list(project.COUPLINGS).index(coupling))
    _pick(root, workbench.editor.grid_picker, list(project.GRID_TYPES).index(grid))
    assert workbench.kind == "power" and workbench.data["topology"] == key
    assert workbench.back_to_architecture()
    root.update()


def _isolated_variants(workbench, editor, target, images):
    root = workbench.root
    checked = {}
    for index, name in ((1, "DAB"), (2, "CLLC")):
        _pick(root, editor.bdc_topology_picker, index)
        _pick(root, editor.switch_picker, 1)
        _pick(root, editor.interleave_picker, 2)
        editor._vars["bdc_phase_step_deg"].set("100")
        assert editor.commit()
        editor.focus_stage("battery")
        editor.tabs.select(editor._circuit_page)
        editor.input_toggle.invoke()
        root.update()
        assert editor._inputs_hidden
        if images:
            _snapshot(root, target.with_name(name.lower() + "-paper.png"))
        editor.input_toggle.invoke()
        root.update()
        assert not editor._inputs_hidden
        if name == "DAB":
            editor.tabs.select(editor._summary)
            root.update()
            deadline = monotonic() + 12
            while not any(r["label"] == "功率迭代收敛" for r in editor.result["checks"]) and monotonic() < deadline:
                sleep(.015)
                root.update()
            assert any(r["label"] == "功率迭代收敛" and r["state"] == "pass" for r in editor.result["checks"])
        study = _switching_study(root, editor, workbench.data["topology"]).study
        assert study["operating_point"]["isolated_battery"]["kind"].upper() == name
        series = study["waveforms"]["windows"]["switching"]["series"]
        assert "bdc1_bus_bridge_v" in series and "bdc1_tank_current_a" in series
        if name == "DAB":
            assert {"dab_hv_kw", "dab_lv_kw"} <= series.keys()
            ports = study["operating_point"]["isolated_battery"]["dab_ports"]
            assert ports["hv"]["ripple_rms_a"] > 0
        assert {row["ref"] for row in study["losses"]["rows"]} >= {"QBL1–QBL4", "QBH1–QBH4"}
        checked[name] = {"mos_or_igbt": "IGBT", "variant": index,
                         "loss_w": study["losses"]["totals"]["total_w"]}
    _pick(root, editor.bdc_topology_picker, 0)
    _pick(root, editor.switch_picker, 0)
    _pick(root, editor.interleave_picker, 0)
    return checked


def _split_bus_balance(workbench, key, target, images):
    root = workbench.root
    for route, nodes in (("upper_bus_voltage", "DC+ − M"), ("lower_bus_voltage", "M − DC−")):
        _click(workbench, route, pad=True)
        assert nodes in project.sampling_points(key)[route].nodes
        assert workbench.editor.result["metrics"]
        if images and key == "dc_three" and route == "upper_bus_voltage":
            _snapshot(root, target.with_name("half-bus-upper.png"))
        assert workbench.back_to_architecture()
        root.update()
    workbench.open_power()
    root.update()
    editor = workbench.editor
    assert editor.balance_picker.current() == 0
    _pick(root, editor.balance_picker, 1)
    editor._vars["balance_offset_v"].set("-5")
    assert editor.commit()
    assert workbench.back_to_architecture()
    root.update()
    if images and key == "dc_three":
        _snapshot(root, target.with_name("split-link-map.png"))
    _click(workbench, "power-balance")
    editor = workbench.editor
    if images and key == "dc_three":
        editor.input_toggle.invoke()
        _snapshot(root, target.with_name("balance-paper.png"))
        editor.input_toggle.invoke()
    views = _switching_study(root, editor, key)
    study = views.study
    waves = study["waveforms"]
    assert waves["balance"]["state"]["active"]
    assert "balance_inductor_a" in waves["windows"]["switching"]["series"]
    assert {row["ref"] for row in study["losses"]["rows"] if row["stage"] == "balance"} == {
        "QBAL_H", "QBAL_L", "Lbal"
    }
    assert any("角点" in row["label"] for row in editor.result["checks"])
    views.scope_picker.set("母线平衡桥")
    views.scope_picker.event_generate("<<ComboboxSelected>>")
    views.window_picker.set("几个开关周期")
    views.window_picker.event_generate("<<ComboboxSelected>>")
    if images and key == "dc_three":
        _snapshot(root, target.with_name("balance-switching.png"))
    assert workbench.back_to_architecture()
    root.update()
    state = waves["balance"]["state"]
    return {name: state[name] for name in ("current_avg_a", "inductor_peak_a", "loss_w", "midpoint_drift_v_s")}


def _mcu_configuration(workbench, target, images):
    root = workbench.root
    _click(workbench, "mcu-main")
    assert workbench.back_to_architecture()
    _click(workbench, "mcu-aux")
    editor = workbench.editor
    editor.part_var.set("MCU IO 演示")
    editor.package_var.set("BGA 示例")
    editor.apply_pin({"id": "AA12", "label": "AIN15", "functions": ["ADC", "GPIO_IN", "TIM3_CH1"], "note": "IO 算例"})
    editor.set_route_binding("bus_voltage", "aux", "AA12")
    assert editor.commit()
    if images:
        _snapshot(root, target.with_name("mcu-io.png"))
    assert workbench.back_to_architecture()
    root.update()
    assert workbench.data["mcu"]["bindings"]["bus_voltage"] == {"role": "aux", "pin": "AA12"}
    assert workbench._mcu_rows["bus_voltage"]["status"] == "ok"
    # The overview deliberately suppresses pin labels below 37% zoom.
    workbench.canvas.focus_region("aux")
    root.update()
    assert any(workbench.canvas.itemcget(item, "text") == "AA12"
               for item in workbench.canvas.find_withtag("flow:mcu-aux")
               if workbench.canvas.type(item) == "text")
    if images:
        _snapshot(root, target.with_name("mcu-architecture.png"))
    workbench.canvas.fit()
    root.update()
    return {"edited_pin": "AA12", "route": "bus_voltage", "role": "aux"}


def _operating_review(workbench, target, images):
    from .operating_review import ROUTE

    root = workbench.root
    original = deepcopy(workbench.data)

    def ready():
        root.update()
        deadline = monotonic() + 15
        view = workbench.editor
        assert workbench.kind == ROUTE
        while not view.rows and monotonic() < deadline:
            sleep(.015)
            root.update()
        assert view.rows, view.heading.get()
        return view

    workbench.review_entry.invoke()
    view = ready()
    view.tree.selection_set(IINV_POINT)
    root.update()
    rated = view.rows[IINV_POINT]
    assert rated.status == "pass" and rated.budget["trip_margin_codes"] > 0
    view.power_button.invoke()
    workbench.editor._vars["power_w"].set("7200")
    workbench.back_button.invoke()
    view = ready()
    overload = view.rows[IINV_POINT]
    assert view.tree.selection() == (IINV_POINT,)
    assert overload.budget["range_margin"] > 0 and overload.budget["trip_margin_codes"] < 0
    view.tree.tk.call(view.tree.heading("trip", "command"))
    ordered = [view.rows[key].budget.get("trip_margin_codes") for key in view.tree.get_children()]
    numeric = [value for value in ordered if value is not None]
    assert ordered == sorted(numeric) + [None] * (len(ordered) - len(numeric))
    if images:
        _snapshot(root, target.with_name("operating-review.png"))
    view.filters["warn"].invoke()
    view.query.set("IINV")
    root.update()
    assert view.tree.get_children() == (IINV_POINT,)
    view.open_button.invoke()
    assert workbench.kind == IINV_POINT
    workbench.editor._vars["threshold_high"].set("无效")
    workbench.back_button.invoke()
    assert workbench.kind == IINV_POINT
    workbench.editor._vars["threshold_high"].set("48")
    workbench.editor._vars["threshold_low"].set("-48")
    workbench.back_button.invoke()
    assert workbench.kind == IINV_POINT
    assert workbench.editor.commit()
    workbench.back_button.invoke()
    view = ready()
    assert view.rows[IINV_POINT].budget["trip_margin_codes"] > 0
    assert view.filter == "warn" and not view.tree.get_children()
    view.filters["all"].invoke()
    root.update()
    view.io_button.invoke()
    assert workbench.kind == "mcu" and workbench.editor.route_tree.selection() == (IINV_POINT,)
    workbench.editor.adc_bits_var.set("14")
    workbench.back_button.invoke()
    view = ready()
    assert view.rows[IINV_POINT].syncable and "trip_margin_codes" not in view.rows[IINV_POINT].budget
    view.sync_button.invoke()
    view = ready()
    assert not view.rows[IINV_POINT].syncable
    assert workbench.data["channels"][IINV_POINT]["values"]["adc_bits"] == 14
    view.query.set("TAIR")
    root.update()
    assert view.rows["inverter_ambient_temp"].status == "missing"
    view.input_button.invoke()
    root.update()
    dialog = root.grab_current()
    box, = dialog.winfo_children()
    entries = [child for child in box.winfo_children() if child.winfo_class() == "TEntry"]
    for entry, value in zip(entries, ("25", "55", "温箱边界算例")):
        entry.insert(0, value)
    actions, = box.grid_slaves(row=6)
    next(button for button in actions.winfo_children() if button.cget("text") == "应用").invoke()
    view = ready()
    assert view.rows["inverter_ambient_temp"].span == (25, 55)
    assert view.rows["inverter_ambient_temp"].status == "pass"
    summary = {"rated_peak_a": rated.span[1], "rated_trip_margin_codes": rated.budget["trip_margin_codes"],
               "overload_peak_a": overload.span[1], "overload_trip_margin_codes": overload.budget["trip_margin_codes"],
               "overload_analog_margin_mv": overload.budget["analog_margin_mv"], "synced_adc_bits": 14,
               "ambient_input_c": list(view.rows["inverter_ambient_temp"].span)}
    workbench._replace(original)
    root.update()
    return summary


def _adc_scan(workbench, target, images):
    from unittest.mock import patch
    from . import adc_scan
    root = workbench.root
    original = deepcopy(workbench.data)
    workbench.scan_entry.invoke()
    root.update()
    pane = workbench.editor
    assert workbench.kind == adc_scan.ROUTE and pane.result["main"]["scheduled"] == 16
    assert pane.tune.winfo_height() >= pane.tune.winfo_reqheight() - 2
    pane.pick(IINV_POINT)
    before = pane.selected().full_lsb
    dialog = pane.edit_slot()
    dialog.vars["adc_acq_us"].set("无效")
    assert dialog.apply.instate(("disabled",))
    dialog.vars["adc_acq_us"].set("3")
    assert "0.2483" in dialog.preview.cget("text")
    dialog.destroy()
    assert workbench.data == original
    dialog = pane.edit_slot()
    dialog.vars["adc_acq_us"].set("3")
    dialog.apply.invoke()
    after = pane.selected().full_lsb
    assert before > .5 > after and pane.result["main"]["margin_us"] == 54
    if images:
        _snapshot(root, target.with_name("adc-scan.png"))
    with patch("tkinter.filedialog.asksaveasfilename", return_value=str(target.with_name("scan-test.cir"))):
        assert pane.export_bench()
    assert "ERR_FULL_LAST" in target.with_name("scan-test.cir").read_text("ascii")
    pane.earlier.invoke()
    assert pane.selected().rank == 2
    pane.circuit.invoke()
    root.update()
    assert workbench.kind == IINV_POINT and workbench.editor._query.get() == "adc_acq_us"
    workbench.back_button.invoke()
    assert workbench.kind == adc_scan.ROUTE and workbench.editor.selected().route == IINV_POINT
    pane = workbench.editor
    config = pane.edit_device()
    config.vars["trigger"].set(adc_scan.TRIGGERS["grid"])
    config.apply.invoke()
    assert pane.result["main"]["margin_us"] < 0
    pane.select_role("aux")
    pane.pick("insulation")
    assert pane.tune.instate(("disabled",)) and pane.bench.instate(("disabled",))
    pane.io.invoke()
    assert workbench.kind == "mcu" and workbench.editor.route_tree.selection() == ("insulation",)
    workbench.back_button.invoke()
    assert workbench.editor.role == "aux" and workbench.editor.selected().route == "insulation"
    for ext in (".docx", ".xlsx"):
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(target.with_name("scan-report"+ext))):
            workbench.export(ext)
    with ZipFile(target.with_name("scan-report.xlsx")) as archive:
        assert "主 MCU 换路建立" in archive.read("xl/workbook.xml").decode()
    saved = target.with_name("scan-project.json")
    project.write(saved, workbench.data)
    assert project.read(saved) == workbench.data
    manual = workbench.help()
    root.update()
    assert manual.anchor == "adc-scan" and manual.reader.document.getElementById("adc-scan").node
    workbench._manual_window.destroy()
    workbench._replace(original)
    root.update()
    return {"before_lsb": before, "after_lsb": after, "round_trip": True, "bench_export": True}


def _digital_controller(workbench, target, images):
    from . import digital_control
    from unittest.mock import patch

    original = deepcopy(workbench.data)
    root = workbench.root
    workbench.digital_entry.invoke()
    root.update()
    assert workbench.kind == digital_control.ROUTE
    editor = workbench.editor
    assert editor.result["metrics"]["samples"] > 0 and editor.canvas.find_all()
    editor.baseline_button.invoke()
    assert editor.baseline
    editor.vars["extra_us"].set("invalid")
    assert not editor.commit()
    editor.vars["extra_us"].set("51")
    editor.run_button.invoke()
    assert editor.result["info"]["wcet_us"] == 54
    assert "阶跃误差" in editor.delta.cget("text")
    assert not editor.ready() and editor.applied["extra_us"] != 51
    editor.apply_button.invoke()
    assert editor.applied["extra_us"] == 51 and editor.ready()
    package = target.with_name("gui-c99.zip")
    with patch("tkinter.filedialog.asksaveasfilename", return_value=str(package)):
        editor.export_button.invoke()
    with ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["config"]["extra_us"] == 51 and manifest["vector_count"] > 0
    editor.window.set("阶跃附近")
    editor.draw()
    editor.fold.invoke()
    root.update()
    assert not editor.left.winfo_ismapped()
    editor.fold.invoke()
    editor.tabs.select(1)
    assert editor.tree.get_children()
    workbench.help()
    assert editor.tabs.index("current") == 2
    workbench._edit_from_digital("scan")
    assert workbench.kind == "adc_scan"
    assert workbench.go_back() and workbench.kind == digital_control.ROUTE
    assert workbench.editor.result["info"]["wcet_us"] == 54
    if images:
        root.update()
        _snapshot(root, target.with_name("digital-controller.png"))
    workbench._replace(original)
    return {"waveform": True, "event_log": True, "settings_round_trip": True, "c99_export": True}


def _frequency_labs(workbench, target, images):
    from unittest.mock import patch
    from . import digital_control as dc, frequency_response as fra, magnetic_fit as mag
    original=deepcopy(workbench.data)
    workbench.open_digital()
    editor=workbench.editor
    editor.vars["algorithm"].set(dc.ALGORITHMS["multi_pr"])
    editor.vars["grid_h5_pct"].set("4")
    assert editor.run() and len(editor.harmonics.get_children())==25
    editor.apply_button.invoke()
    main=workbench.root
    window=workbench.open_fra()
    window.use_model()
    main.update()
    assert window.result and window.tree.get_children()
    before=editor.result["info"]["bandwidth_hz"]
    window.vars["gain_db"].set("-3")
    editor.vars["extra_us"].set("5")
    window.apply_control()
    assert "撤销" in window.notice.get() and editor.vars["extra_us"].get()=="5"
    assert workbench.data[dc.ROUTE][workbench.data["topology"]]["bandwidth_hz"]==editor.applied["bandwidth_hz"]
    editor.discard_candidate()
    window.apply_control()
    assert abs(editor.result["info"]["bandwidth_hz"] / before - 10**(-3/20)) < 1e-9
    window.freeze()
    path=target.with_name("gui-fra.csv")
    path.write_text("Frequency_Hz,Gain_dB,Phase_deg\n100,20,-110\n1000,0,-130\n10000,-20,-200\n",encoding="utf-8")
    window.vars["meaning"].set(fra.MEANINGS["loop"])
    window.vars["new_kind"].set(fra.NEW["relative"])
    window.import_file(path)
    assert window.vars["condition"].get()=="" and fra.provenance(window.result)=="导入数据"
    assert abs(window.result["candidate"]["worst_pm_deg"]-50)<1e-8
    with patch("tkinter.filedialog.asksaveasfilename",return_value=str(target.with_name("gui-fra-analysis.json"))):
        window.export()
    if images: _snapshot(window,target.with_name("frequency-sweep.png"))
    window.destroy()
    workbench.open_power("grid")
    window=workbench.open_magnetics()
    window.vars["target"].set(mag.TARGETS["ac_l1_uh"])
    window.load_target()
    path=target.with_name("gui-magnet.csv")
    path.write_text("Frequency_Hz,Re_Ohm,Im_Ohm\n"+"".join(
        f"{f},0.08,{math.tau*f*.00045}\n" for f in range(100,2100,100)),encoding="utf-8")
    window.import_file(path)
    window.apply()
    assert abs(workbench.data["power"][workbench.data["topology"]]["ac_l1_uh"]-450)<1e-8
    with patch("tkinter.filedialog.asksaveasfilename",return_value=str(target.with_name("gui-magnet.lib"))):
        window.export()
    assert ".subckt PCS_MEASURED_L" in target.with_name("gui-magnet.lib").read_text(encoding="ascii")
    saved=target.with_name("gui-lab-project.json")
    project.write(saved,workbench.data)
    assert mag.ROUTE in project.read(saved) and project.read(saved)[fra.ROUTE]
    if images: _snapshot(window,target.with_name("magnetic-fit.png"))
    window.destroy()
    workbench._replace(original)
    return {"power_quality":True,"f9_gain_applied":True,"instrument_import":True,
            "inductance_applied":True,"spice_library":True,"project_reopened":True}


def _interactive_ui(workbench, target, images):
    from . import digital_control as dc, frequency_response as fra
    from .devices import OP_AMPS

    original = deepcopy(workbench.data)
    root = workbench.root

    def observe(condition):
        deadline = monotonic() + 40
        while not condition() and monotonic() < deadline:
            root.update()
            sleep(0.015)
        assert condition(), "Timed out waiting for desktop calculations"

    topology = original["topology"]
    route = "bus_voltage"
    workbench.point_tree.selection_set(route)
    root.update()
    assert workbench.canvas._selected_route == route and "MCU" in workbench.point_detail.cget("text")
    workbench.open_channel(route)
    editor = workbench.editor
    root.update()
    saved = deepcopy(workbench.data["channels"][route])
    cap_label = next(i for i in editor.circuit.find_withtag("part:CFB") if editor.circuit.type(i) == "text")
    x0, y0, x1, y1 = editor.circuit.bbox(cap_label)
    for event in ("<Motion>", "<ButtonPress-1>", "<ButtonRelease-1>"):
        editor.circuit.event_generate(event, x=(x0 + x1) // 2, y=(y0 + y1) // 2)
    root.update()
    assert editor.circuit._selected_key == "feedback_cap_nf" and "feedback_cap_nf" in editor._fields
    assert any(
        editor.circuit.itemcget(i, "fill") == "#6b62a8"
        for i in editor.circuit.find_withtag("part:RF")
        if editor.circuit.type(i) == "text"
    )
    editor._vars["feedback_cap_nf"].set("20")
    assert editor.preview() and workbench.data["channels"][route] == saved and not editor.ready()
    assert "反馈 RC 极点" in editor.circuit_readout.cget("text")
    if images:
        _snapshot(root, target.with_name("feedback-edit.png"))
    assert editor.preview_device("OPA333")
    assert len(editor.comparison_page.tree.get_children()) > 5
    assert workbench.data["channels"][route] == saved
    editor.discard_candidate()
    assert editor.ready() and workbench.data["channels"][route] == saved
    editor._vars["feedback_cap_nf"].set("20")
    assert editor.preview_device("OPA320") and editor.commit()
    previous = deepcopy(workbench.data["channels"][route]["values"])
    a = {m["label"]: m["value"] for m in editor.result["metrics"]}
    assert editor.preview_device("OPA333")
    b = {m["label"]: m["value"] for m in editor.result["metrics"]}
    changed = {k for k, v in editor._last_calc_values.items() if previous[k] != v}
    assert changed and changed <= OP_AMPS["OPA333"]["values"].keys() and previous["feedback_cap_nf"] == 20
    readback = {
        k: {"opa320": a[k], "opa333": b[k], "delta": b[k] - a[k]}
        for k in ("未校准输入折算误差上界", "中点输入折算 RMS", "采样链 -3 dB 截止频率")
    }
    if images:
        _snapshot(root, target.with_name("candidate-compare.png"))
    assert (
        editor.commit()
        and workbench.data["channels"][route]["values"]["op_offset_uv"]
        == OP_AMPS["OPA333"]["values"]["op_offset_uv"]
    )
    workbench.open_digital()
    view = workbench.editor
    event = next(e for e in view.result["events"] if e.load is not None)
    view.tree.selection_set(str(event.capture))
    view.inspect_event()
    root.update()
    assert (
        view.cursors.a == event.capture
        and view.cursors.b == event.load
        and "同拍延迟" in view.cursors.readout.get()
    )
    assert view.canvas.find_withtag("ab")
    delay = (event.load - event.capture) / 1e6
    if images:
        _snapshot(root, target.with_name("adc-pwm-cursors.png"))
    base = deepcopy(workbench.data[dc.ROUTE])
    view.vars["grid_h5_pct"].set("4")
    assert view.run() and not view.ready() and workbench.data[dc.ROUTE] == base
    view.discard_candidate()
    assert view.ready()
    window = workbench.open_fra()
    window.use_model()
    assert "工程模型" in window.source.cget("text") and "附加时延" in window.source.cget("text")
    assert "A/V" in fra.curve_labels(window.result)[0]
    window.destroy()
    workbench.back_to_architecture()
    trial = deepcopy(original)
    trial["power"][topology].update(
        battery_topology=1,
        pv_power_w=0,
        bus_v=400,
        low_v=200,
        dc_fs_khz=50,
        dc_turns_ratio=2,
        dab_leakage_uh=50,
        dab_hv_leg_nc=80,
        dab_lv_leg_nc=80,
        dab_hv_dead_ns=100,
        dab_lv_dead_ns=100,
    )
    workbench._replace(trial)
    workbench.open_power("battery")
    power = workbench.editor
    pv = power._power_views
    observe(lambda: pv.study is not None)
    pv.select_window("switching")
    pv.select_scope("battery")
    root.update()
    pv.next_edge(0)
    pv.next_edge(1)
    assert pv._ab[0] in pv._edges[0] and pv._ab[1] in pv._edges[1]
    assert "高压桥差模电压" in pv.ab_readout.cget("text") and "Δt" in pv.ab_readout.cget("text")
    pv.playback.play()
    root.update()
    pv._show_frame(pv.playback.index)
    assert pv._mode.get() == "播放"
    pv.playback.pause()
    power.tabs.select(power.corner_view)
    cv = power.corner_view
    observe(lambda: len(cv.cells) == 9)
    cv.worst()
    assert cv.point["ripple"] == max(cv._known().values()) and cv.point["traces"]
    assert abs(cv.point["target_w"] - cv.point["actual_w"]) < 0.1
    cv.metric.set("最小桥臂换流电荷余量")
    cv.worst()
    assert cv.point["charge"] == min(cv._known().values())
    min_margin = cv.point["charge"]
    if images:
        if not power._inputs_hidden:
            power._toggle_inputs()
        _snapshot(root, target.with_name("battery-operating-map.png"))
    n = len(cv.cells)
    voltage, power_w = cv.selected
    cv.voltage.set("200")
    assert not cv.cells and cv.point is None and not cv.scope.find_all()
    workbench._replace(original)
    return {
        "candidate_apply_cancel": True,
        "linked_cfb": True,
        "signal_inspector": True,
        "physical_bode_labels": True,
        "op_amp_comparison": readback,
        "adc_to_pwm_us": delay,
        "dab_edge_pair": True,
        "map_points": n,
        "lowest_margin_cell": [voltage, power_w],
        "lowest_known_margin_nc": min_margin,
    }


def _native_controller(workbench, target, images):
    from unittest.mock import patch
    from . import controller_sil as sil

    original = deepcopy(workbench.data)
    root = workbench.root
    workbench.open_digital()
    tool = workbench._edit_from_digital("c_sil")
    assert tool is workbench.open_c_sil() and tool.result is None
    tool.run_button.invoke()
    deadline = monotonic() + 50
    while tool.future is not None and monotonic() < deadline:
        root.update()
        sleep(0.02)
    assert tool.result, tool.note.get()
    r = tool.result
    count = r["native"]["isr_calls"]
    assert count > 100 and r["native"]["bus_pp_v"] > 0 and r["native"]["controller"]["precision_bits"] == 32
    tool.tabs.select(1)
    root.update()
    assert (
        tool.plots[1].find_all() and tool.tree.get_children() and len(tool.harmonics.get_children()) == 25
    )
    if images:
        _snapshot(tool, target.with_name("c-sil-switching.png"))
    path = target.with_name("c-sil-gui-output.json")
    with patch("tkinter.filedialog.asksaveasfilename", return_value=str(path)):
        tool.export_button.invoke()
    recorded = json.loads(path.read_bytes())
    assert recorded["native"]["isr_calls"] == count and len(recorded["events"]) == r["metrics"]["samples"]
    tool.vars["noise_lsb"].set("1")
    assert tool.result is None and tool.export_button.instate(["disabled"])
    assert workbench.data[sil.ROUTE][workbench.data["topology"]]["noise_lsb"] == 0.25
    workbench._replace(original)
    assert not tool.winfo_exists()
    return {"executed_c_interrupts": count, "switching_view": True, "exported": True}


def _point_click(root,canvas,key,state=0):
    root.update()
    point=next(s for s in canvas.probes.sites if s.key==key and s.marker)
    x,y=map(round,canvas._px((point.x,point.y)))
    assert canvas._flow_at(x,y)=="probe:"+key,(key,canvas._flow_at(x,y))
    for event in ("<Motion>", "<ButtonPress-1>", "<ButtonRelease-1>"):
        canvas.event_generate(event,x=x,y=y,state=state)
    root.update()


def _network_lab(app,target,images):
    root=app.root
    before=deepcopy(app.data)
    end=monotonic()+30
    root.update()
    while app.editor.calculating and monotonic()<end:
        root.update()
        sleep(.01)
    app.editor.lab_menu.invoke("双 DSP 网络闭环…")
    closed = app.editor.closed_panel
    root.update()
    assert closed.step.get() == "2000"
    if images:
        _snapshot(closed, target.with_name("closed-config.png"))
    closed.destroy()
    app.editor.lab_menu.invoke("通用开关网络…")
    panel=app.network_lab
    def finish():
        end=monotonic()+20
        root.update()
        while panel.future is not None and monotonic()<end:
            root.update()
            sleep(.01)
        root.update()
        assert panel.future is None and panel.record is not None,panel.status.get()
    try:
        finish()
        first=panel.record
        pp=first.measure("I(L_BDC1)",475)["pp"]
        assert 7.95<pp<7.97
        panel.fit(True)
        if images:_snapshot(panel,target.with_name("network.png"))
        x,y=panel.canvas.positions["Q_BDC1H"]
        for event in ("<ButtonPress-1>","<ButtonRelease-1>"):
            panel.canvas.event_generate(event,x=x,y=y)
        root.update()
        assert panel.ref=="Q_BDC1H" and "I(Q_BDC1H)" in panel.keys,panel.keys
        panel.defaults()
        panel.choose("L_BDC1")
        field=panel.fields["value"][0]
        field.delete(0,"end")
        field.insert(0,"363")
        panel.run()
        finish()
        panel.fit(True)
        assert panel.scope.previous is first
        new_pp=panel.record.measure("I(L_BDC1)",475)["pp"]
        assert 7.22<new_pp<7.25
        panel.refine()
        finish()
        assert panel.record.checked
        if images:_snapshot(panel,target.with_name("network-overlay.png"))
        panel.load("current")
        finish()
        assert app.data==before and panel.current=="current"
        return dict(bdc_pp_a=pp,modified_pp_a=new_pp,project_rows=panel.record.meta["rows"])
    finally:
        panel.close()
        root.update()


def _logic_bench(app, target, images):
    from . import prototype as vp
    root = app.root
    original = deepcopy(app.data)
    b = app.editor
    def settle():
        root.update()
        end = monotonic() + 30
        while b.calculating and monotonic() < end:
            root.update()
            sleep(.01)
        root.update()
        assert not b.calculating
    settle()
    assert app.kind == "bench" and original == app.saved and b.trial.matches(app.data)
    assert b.trial.r["accepted"] and b.trial.reading("state") == "正常运行"
    if images:
        _snapshot(root, target.with_name("logic-home.png"))
    from . import display
    import tempfile
    from pathlib import Path
    b.lab_menu.invoke("AI 自动化试验…")
    root.update()
    panel=b.auto_panel
    panel.choice.current(1)
    panel.choose()
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        panel.run(Path(tmp)/"lab")
        end=monotonic()+65
        while panel.future is not None and monotonic()<end:
            root.update()
            sleep(.02)
        root.update()
        assert [row["verdict"] for row in panel.rows]==["pass","pass","fail"]
        assert (panel.out/"report.html").is_file()
        assert panel.rows[1]["timing"]["leak_to_block_us"]==528.125
        if images:_snapshot(panel,target.with_name("ai-acceptance.png"))
        panel.debug.invoke()
        root.update()
        debug=b.debug_panel
        assert debug.selected and debug.mode.current()==0
        panel.close()
        root.update()
        debug.run(Path(tmp)/"debug")
        end=monotonic()+130
        while debug.future is not None and monotonic()<end:
            root.update()
            sleep(.02)
        root.update()
        diag=debug.result
        assert diag and diag["outcome"]=="repaired" and len(diag["checks"])==6,diag and diag["notes"]
        assert diag["steps"][0]["fault_ms"]==1525 and diag["steps"][diag["selected"]-1]["end_w"]>5900
        assert (debug.out/"recommended.json").is_file()
        if images:_snapshot(debug,target.with_name("ai-debug.png"))
        debug.close()
        root.update()
    assert app.data==original and b.trial.matches(original)
    record, tick, keys = b.trial, b.trial.tick, b.keys[:]
    original_size = app.font_size
    assert app.font_path is None and original_size == display.DEFAULT
    for size in (*display.SIZES, original_size):
        b.font_picker.set(str(size))
        b.font_picker.event_generate("<<ComboboxSelected>>")
        root.update()
        assert app.font_picker.get() == str(size) and app.font_size == size
        assert b.trial is record and b.trial.tick == tick and b.keys == keys
        assert app.data == original and len(b.scope.lanes) == len(keys)
        assert b.clock.winfo_width() >= b.clock.winfo_reqwidth() - 2
        if images and size == 22:
            _snapshot(root, target.with_name("font-large.png"))
    assert b.circuit.winfo_rootx() < b.scope.winfo_rootx()
    assert len(b.lab.btns) == 8 and "dsp" in b.cfg
    def wire(n,x,y):
        port = b.lab.btns[n]
        port.event_generate("<ButtonPress-1>", x=16, y=18)
        root.update()
        for event in ("<B1-Motion>", "<ButtonRelease-1>"):
            port.event_generate(event, x=x-port.winfo_rootx(), y=y-port.winfo_rooty())
        root.update()
    node = next(s for s in b.circuit.probes.sites if s.key=="bus_v" and s.marker)
    x,y=map(round,b.circuit._px((node.x,node.y)))
    wire(6,x+b.circuit.winfo_rootx(),y+b.circuit.winfo_rooty())
    assert b.rack.slots[6].key=="bus_v"
    jack = b.jacks.jacks["pin_iinv"][0]
    wire(7,jack.winfo_rootx()+4,jack.winfo_rooty()+5)
    assert b.rack.slots[7].key=="pin_iinv"
    from . import loop_routes
    nav=b.diagram
    def open_box(page):
        root.update_idletasks()
        canvas=b.circuit
        canvas._finish_frame()
        for item in canvas.find_withtag("nav:go/"+page):
            if canvas.type(item)!="text":continue
            left,top,right,bottom=canvas.bbox(item)
            x,y=round((left+right)/2),round((top+bottom)/2)
            if canvas._flow_at(x,y)!="lab:go/"+page:continue
            for event in ("<Motion>","<ButtonPress-1>","<ButtonRelease-1>"):
                canvas.event_generate(event,x=x,y=y)
            settle()
            assert nav.page==page
            return
        raise AssertionError("missing box "+page)
    b.scope.freeze()
    b.scope.b_tick=14500
    leads=b.rack.slots[:]
    for page in ("sense","dc","IBAT"):
        open_box(page)
        assert b.scope.b_tick==14500 and b.scope.tick==tick and leads==b.rack.slots
    b.circuit._finish_frame()
    pin=next(s for s in b.circuit.probes.sites if s.key=="pin_ibat")
    x,y=map(round,b.circuit._px((pin.x,pin.y)))
    wire(5,x+b.circuit.winfo_rootx(),y+b.circuit.winfo_rooty())
    assert b.rack.slots[5].key=="pin_ibat"
    nav.trace()
    settle()
    assert b.keys==list(loop_routes.tracked("IBAT"))
    if images:_snapshot(root,target.with_name("closed-loop-ibat.png"))
    # Undo and redo a real part change while the user is several levels deep.
    previous_ids = [str(v) for v in (*nav.layers.values(),b.virtual,b.lab.wires,b.lab.tool_var)]
    prior = b.rack.slots[:]
    adjusted = deepcopy(app.data["channels"])
    adjusted["bdc_current"]["values"]["feedback_cap_nf"] = 2.
    assert b.simulate(b.cfg,channels=adjusted,tick=b.trial.tick,force=True)
    settle()
    for redo, nf in ((False,1.),(True,2.),(False,1.)):
        old_canvas=b.circuit
        app.restore_project(redo=redo)
        b=app.editor
        settle()
        assert not old_canvas.winfo_exists() and old_canvas._grid_image is None
        del old_canvas
        nav=b.diagram
        assert nav.page=="IBAT" and b.trial.tick==tick and b.rack.slots==prior
        assert app.data["channels"]["bdc_current"]["values"]["feedback_cap_nf"]==nf
        assert not any(root.tk.call("info","exists",vid) for vid in previous_ids)
    nav.back()
    assert nav.page=="dc"
    for p in loop_routes.TITLES:
        nav.go(p)
        root.update_idletasks()
        b.circuit._finish_frame()
        if p in loop_routes.POINTS:
            assert {site.key for site in b.circuit.probes.sites}==set(loop_routes.signals.PATHS.get(p,())[1:])
    nav.go("home")
    settle()
    open_box("lcl")
    b.lab_menu.invoke("LCL 三支路同测")
    settle()
    assert nav.page=="lcl" and b.trial.tick==b.scope.tick==12798
    assert b.keys==list(loop_routes.signals.LCL_PROBES)
    if images:_snapshot(root,target.with_name("lcl-probes.png"))
    for mode,keys in (("volts",loop_routes.signals.LCL_VOLTAGES),
                      ("rms",loop_routes.signals.LCL_METERS),("amps",loop_routes.signals.LCL_CURRENTS)):
        b.lcl_view(mode)
        settle()
        assert b.keys==list(keys) and b.scope.tick==12798
    if images:_snapshot(root,target.with_name("lcl-currents.png"))
    nav.go("home")
    settle()
    b.circuit._finish_frame()
    if images:_snapshot(root,target.with_name("lcl-overview.png"))
    from .instruments import DIVS, Trigger

    s = b.scope

    def scope_idle():
        settle()
        end = monotonic() + 25
        while (s.job is not None or s.pending is not None) and monotonic() < end:
            root.update()
            sleep(0.01)
        assert s.job is None and s.bounds, s.load_error

    prev, slots, trigger = b.zoom.current(), b.rack.slots[:], s.trigger
    b.zoom.current(DIVS.index(0.2))
    b.zoom.event_generate("<<ComboboxSelected>>")
    scope_idle()
    assert s.native and s.tick == 12798 and s.bounds == (12797, 12799)
    assert s.buffer.marks.size >= 100 and b.rack.slots == slots
    assert all(s.buffer.ticks[0] <= t <= s.buffer.end for t in s.bounds)
    if images:
        _snapshot(root, target.with_name("pwm-lcl.png"))
    s.step(1)
    anchor = s.tick
    assert 12798 < anchor < 12798.1
    s.b_tick = anchor + 0.063
    s.event_generate("<MouseWheel>", delta=120, x=s.left + 80, y=40)
    scope_idle()
    assert b.zoom.current() == DIVS.index(0.1) and s.tick == anchor and s.b_tick == anchor + 0.063
    s.window_export(target.with_name("scope-events.csv"))
    b.lab.reference()
    scope_idle()
    assert s.native_ref
    b.lab.reference(True)
    scope_idle()
    meter = b.lab.measure()
    root.update()
    assert s.hold and s.tick == anchor and s.b_tick == anchor + 0.063
    meter.destroy()
    s.trigger = Trigger("inv_active")
    s.single()
    scope_idle()
    assert s.hit is not None and s.hit == s.tick and s.hit != round(s.hit)
    hit = s.hit
    b.set_zoom(5)
    scope_idle()
    assert not s.native and s.hit == hit
    b.set_zoom(DIVS.index(0.01))
    scope_idle()
    assert s.native and s.tick == hit and s.hit == hit and b.rack.slots == slots
    s.trigger = trigger
    s.follow()
    b.set_zoom(prev)
    b.seek(12798)
    scope_idle()
    assert b.trial.tick==12798 and not s.native
    from .signal_catalog import DRIVE_PINS

    devices = [k for k in DRIVE_PINS.values() if k in b.trial.signals]
    digital = s.inputs[:]
    for key in (
        *devices,
        "pv1_a",
        "pv2_a",
        "pv1_diode_a",
        "pv2_diode_a",
        "bdc1_a",
        "bdc2_a",
        "cap_a",
        "bus_ripple_v",
        "cap_rms",
    ):
        _point_click(root, b.circuit, key)
        scope_idle()
        assert b.keys == [key] and s.samples[0][1].key == key
    b.device_menu.invoke(0)
    scope_idle()
    assert s.native and s.logic and s.inputs[: len(devices)] == devices and len(s.samples) == 16
    if images:
        _snapshot(root, target.with_name("device-drives.png"))
    b.lab.logic()
    s.inputs = digital
    b.cap_overview()
    scope_idle()
    assert not s.native and "cap_a" in b.keys
    meter = b.lab.measure()
    root.update()
    meter.destroy()
    s.follow()
    b.lcl_view("amps")
    b.set_zoom(prev)
    scope_idle()
    assert b.trial.tick==12798
    w=app.open_network("bridge_a")
    root.update()
    assert w.ref=="L1_L" and w.node=="X_L" and w.net.net_id==b.trial.r["power_network_sha256"]
    x,y=w.canvas.positions["C_F_L"]
    for seq in ("<ButtonPress-1>", "<ButtonRelease-1>"):
        w.canvas.event_generate(seq, x=x, y=y)
    root.update()
    assert w.ref=="C_F_L" and w.node=="X_L" and w.connections.size()==3
    if images:_snapshot(w,target.with_name("network-lcl.png"))
    w.canvas.fit("全图")
    root.update()
    if images:_snapshot(w,target.with_name("network-full.png"))
    w.change["phases"].current(2)
    assert w.preview() and w.draft
    w.choose("L_BDC3",True)
    root.update()
    assert abs(w.net.plant()["inductance"]-110e-6)<1e-12
    if images:_snapshot(w,target.with_name("network-bdc.png"))
    w.reset()
    assert not w.draft and w.net.modules==b.diagram.paper.network.modules==2
    w.choose("X_L")
    root.update()
    assert w.voltage.winfo_ismapped()
    w.voltage.invoke()
    settle()
    assert b.trial.tick==12798 and b.trial.matches(app.data) and b.keys==["lcl_v"]
    for key in ("bridge_a","cf_a","grid_a","lcl_v","inv_out_v"):
        b.circuit._finish_frame()
        _point_click(root,b.circuit,key)
        assert b.keys==[key],b.keys
    b.experiment("grid")
    settle()
    assert "grid_a" in b.keys and "bridge_a" not in b.keys
    b.lab_menu.invoke("BDC 采样与驱动")
    settle()
    assert nav.page=="home" and b.trial.tick==8159 and b.scope.tick==8159
    assert b.keys==list(loop_routes.tracked("IBAT"))
    if images:_snapshot(root,target.with_name("closed-loop.png"))
    nav.visibility(False)
    settle()
    assert all(not b.circuit.find_withtag("link:"+k) for k in nav.layers)
    nav.visibility(True)
    nav.go("driver")
    settle()
    if images:_snapshot(root,target.with_name("closed-loop-driver.png"))
    nav.go("home")
    settle()
    b.experiment("loop")
    settle()
    assert len(b.scope.lanes)==8
    if images:_snapshot(root,target.with_name("eight-channel.png"))
    b.experiment("relay")
    settle()
    assert b.scope.hit==10810 and b.scope.tick==10810
    b.seek(16000)
    assert b.trial.tick==16000 and b.scope.tick==10810
    b.scope.b_tick=10930
    root.update()
    b.scope.refresh()
    if images:_snapshot(root,target.with_name("single-shot.png"))
    b.lab.logic()
    root.update()
    assert len(b.scope.lanes)==16
    if images:_snapshot(root,target.with_name("digital-pod.png"))
    b.lab.logic()
    b.lab.hold()
    b.lab.detach()
    root.update()
    assert b.lab.popped
    b.lab.detach()
    root.update()
    assert not b.lab.popped and len(b.pane.panes())==2
    b.experiment("trip")
    settle()
    assert b.scope.hit==18003
    b.sources.empty()
    settle()
    for source in ("bat","pv","grid"):
        b.sources.toggle(source)
        settle()
    b.sources.actions["start"].invoke()
    settle()
    assert b.trial.r["metrics"]["run_ms"] is not None
    bench_run_ms=b.trial.r["metrics"]["run_ms"]
    b.pause()
    b.seek(16000)
    b.set_zoom(5)
    b.scope.trigger = Trigger("trip")
    b.toggle()
    b.scope.single()
    assert b.scope.waiting and b.scope.waiting[1] is None
    b.sources.actions["trip"].invoke()
    settle()
    b.seek(b.trial.stop)
    b.pause()
    root.update()
    assert b.scope.hit == b.scope.tick == 16000
    assert b.trial.tick == b.trial.stop
    # Continue the original quick-mode suite on the original quick example.
    from . import project
    original=project.fresh()
    app._replace(original)
    b=app.open_bench()
    settle()
    _point_click(root, b.circuit, "grid_relay")
    assert b.keys == ["grid_relay_cmd","grid_relay"]
    b.seek(10800)
    b.set_zoom(2)
    root.update()
    assert b.trial.reading("grid_relay")=="分" and b.trial.reading("grid_relay_cmd")=="合"
    if images:
        _snapshot(root,target.with_name("logic-relay.png"))
    b.stop_button.invoke()
    assert b.trial.tick==0
    b.run_button.invoke()
    assert b.timer
    b.play_button.invoke()
    assert b.timer is None
    def choose(key):
        b.scene.current(list(vp.SCENARIOS).index(key))
        b.scene.event_generate("<<ComboboxSelected>>")
        settle()
    choose("standby_power")
    assert b.trial.reading("state")=="自检与 BMS" and b.trial.r["accepted"]
    b.inject("start")
    assert b.trial.r["metrics"]["terminal"]=="正常运行"
    choose("recovery")
    b.seek(20400)
    b.inject("reset")
    assert "41 / 80" in b.why.cget("text") and b.trial.a[20400,1]==13
    assert b.trial.a[21800,1]==12
    if images:
        _snapshot(root,target.with_name("logic-recovery.png"))
    b.trial.export(target.with_name("logic-recovery.zip"),app.data)
    app.restore_project()
    root.update()
    b=app.editor
    assert b.cfg["scenario"]=="recovery" and b.trial.tick==20400
    choose("cycle")
    assert b.apply_settings({"rpre":200})
    b.first_fault()
    assert b.trial.tick==10570
    assert "1057 ms（限时 950 ms）" in b.why.cget("text")
    assert "154.69 V" in b.trial.explain() and "194.0 V" in b.trial.explain()
    b.select(["bus_v","vbus_feedback","pre_a","kpre","bat_relay"])
    if images:
        _snapshot(root,target.with_name("logic-precharge.png"))
    pre_v=float(b.trial.a[10570,5])
    assert b.apply_settings({"rpre":47})
    choose("trip")
    b.set_zoom(3)
    b.seek(18003)
    assert b.state.cget("text")=="驱动已封锁"
    assert b.trial.reading("ac_request")=="1" and b.trial.reading("ac_enabled")=="0"
    root.update()
    if images:
        _snapshot(root,target.with_name("logic-trip.png"))
    b.virtual.set(True)
    b.change_mcu()
    settle()
    assert b.trial.frames is not None
    w=app.open_prototype()
    root.update()
    assert w.tick==18003 and b.trial.a is w.a and b.trial.frames is w.mcu.frames
    w.seek(18010)
    w.destroy()
    root.update()
    assert b.trial.tick==18010
    choose("dsp_run")
    assert b.trial.r["accepted"] and b.trial.frames.shape[1]==39 and len(b.trial.aux)>30000
    _point_click(root,b.circuit,"pv1_a")
    _point_click(root,b.circuit,"bridge_a",1)
    assert b.keys==["pv1_a","bridge_a"]
    s=b.scope
    scope_idle()
    assert s.native
    b.set_zoom(5)
    scope_idle()
    library = b.library()
    root.update()
    nsignals = len(library.items)
    assert nsignals == len(b.trial.signals)
    if images:
        _snapshot(library, target.with_name("signal-library.png"))
    library.search.set("电网电流")
    root.update()
    assert library.visible == ["grid_a"]
    library.search.set("IINV")
    root.update()
    assert library.visible == ["bridge_a","pin_iinv","hold_iinv","adc_iinv","i_read"]
    library.chain()
    root.update()
    assert b.keys == library.visible
    if images:
        _snapshot(root, target.with_name("signal-chain.png"))
    first = b.scope.photo
    b.seek(b.trial.tick + 1)
    root.update()
    assert b.scope.photo is first and first is not None
    meter=b.trial.r["dsp"]["measured_w"]
    assert abs(meter-6000)<30
    studio=b.studio()
    root.update()
    assert len(studio.scan.get_children())==9 and len(studio.pwm.get_children())==4
    if images:_snapshot(studio,target.with_name("dual-dsp.png"))
    studio.vars["cycles"].set("960")
    studio.run_button.invoke()
    end=monotonic()+30
    while studio.busy and monotonic()<end:
        root.update()
        sleep(.02)
    assert not studio.busy and b.trial.r["mcu"]["min_apply_us"]==75
    studio.tabs.select(2)
    studio.first_load()
    root.update()
    if images:_snapshot(studio,target.with_name("dual-frames.png"))
    studio.close()
    choose("dsp_leak")
    assert b.trial.r["accepted"] and b.trial.r["dsp"]["first_block_us"]==1800528.125
    if images:_snapshot(root,target.with_name("dual-leak.png"))
    b.fast()
    assert "mcu" not in b.cfg and "dsp" not in b.cfg
    app._replace(original)
    app.open_switching()
    root.update()
    return dict(ai_debug=dict(steps=len(diag["steps"]),outcome=diag["outcome"],rebuild=diag["rebuild"]["state"],checks=len(diag["checks"])),ai_lab=["pass","pass","fail"],shared_mcu=True,pwm_substeps=True,device_gates=len(devices),cap_probes=True,scope_auto_timebase=True,scope_event_trigger=True,scope_zoom_us=1,precharge_feedback_v=pre_v,early_reset_count=41,trip_ms=1800.3,
                font_sizes=display.SIZES, font_preserves_trial=True,dual_dsp_w=meter,
                delayed_load_us=75,dual_leak_us=1800528.125,
                signal_count=nsignals, chain_stages=len(library.visible), cursor_reused_plot=True,
                probe_drag=True,channels=8,digital=16,trigger_ms=1081,trip_trigger_ms=1800.3,
                dock_restore=True,manual_start_ms=bench_run_ms,armed_trip_ms=1600.0,
                nested_pages=len(loop_routes.TITLES), channel_schematics=len(loop_routes.POINTS),
                lcl_tick_ms=1279.8, lcl_branch_probes=True, power_network=True, network_preview_undo=True,
                ibat_closed_loop=True, nested_probe_drag=True, held_scope_preserved=True,
                nested_undo_redo=True, panel_variables_released=True)


def _probe_test(app,target,images):
    root=app.root
    def wait_for_view():
        end=monotonic()+22
        view=app.editor._power_views
        while not view._times and monotonic()<end:
            root.update()
            sleep(.03)
        assert view._times
        root.update()
        return view
    assert app.kind=="power" and app.editor._inputs_hidden
    v=wait_for_view()
    c=app.editor.circuit
    assert c.probes.enabled and app.data==app.saved
    _point_click(root,c,"pv1_switch_v")
    _point_click(root,c,"pv1_inductor_a",1)
    assert v._selected=={"pv1_switch_v","pv1_inductor_a"}
    v._mode.set("A")
    v._cursor_mode()
    root.update()
    assert v.probes.position()==v._ab[0]==v.playback.index
    if images:_snapshot(root,target.with_name("bench-probes.png"))
    _point_click(root,c,"gate:QH1")
    assert v._selected=={"gate:QH1"}
    _point_click(root,c,"bus_v",4)
    _point_click(root,c,"grid_v",4)
    assert c.probes.positive=="bus_v"
    _point_click(root,c,"bdc2_switch_v")
    key="diff:bus_v:bdc2_switch_v"
    assert v._selected=={key}
    assert all(d==a-b for d,a,b in zip(v._frames[key],v._frames["bus_v"],v._frames["bdc2_switch_v"]))
    n=len(v._times)
    v.probes.clear_button.invoke()
    root.update()
    assert not v._selected and not c.probes.selected
    assert app.back_to_architecture()
    root.update()
    app.probe_check.invoke()
    _point_click(root,app.canvas,"bus_v")
    assert wait_for_view()._selected=={"bus_v"}
    assert app.back_to_architecture()
    app.probe_check.invoke()
    root.update()
    assert app.data==app.saved
    return dict(samples=n,overlay=True,difference=key,gate="QH1",architecture=True)


def _prototype_bench(app, target, images):
    from . import prototype as vp, prototype_report
    original = deepcopy(app.data)
    app._replace(project.fresh())
    app.root.update()
    app.prototype_entry.invoke()
    w = app.open_prototype()
    app.root.update()
    results = {}
    try:
        for name in ("cycle", "undervoltage", "recovery"):
            w.scene.current(list(vp.SCENARIOS).index(name))
            w.choose()
            assert w.r["accepted"] and w.cfg["scenario"] == name
            w.zoom.current(1 if name == "undervoltage" else 0)
            w.redraw()
            app.root.update()
            if images:
                _snapshot(w, target.with_name("prototype-" + name + ".png"))
            prototype_report.write(target.with_name("prototype-" + name + ".zip"), app.data, w.a, w.r)
            results[name] = w.r["metrics"]
        w.pause()
        w.canvas.event_generate("<Button-1>",x=round(w.canvas.winfo_width()*6.5/8),y=28)
        app.root.update()
        assert w.book.index("current")==5
        _point_click(app.root,w.trial.c,"bus_v")
        _point_click(app.root,w.trial.c,"ibat_total",1)
        assert w.trial.keys==["bus_v","ibat_total"]
        _point_click(app.root,w.trial.c,"grid_relay")
        assert w.trial.keys==["grid_relay_cmd","grid_relay"]
        cmd=w.trial.data["grid_relay_cmd"][2]
        feedback=w.trial.data["grid_relay"][2]
        w.seek(next(i for i,v in enumerate(cmd) if v!=feedback[i]))
        w.trial.zoom.current(2)
        w.trial.draw()
        app.root.update()
        assert w.trial.pairs and w.trial.pairs[0][1]-w.trial.pairs[0][0]==120
        if images:_snapshot(w,target.with_name("prototype-probes.png"))
        w.book.select(0)
        w.scene.current(1)
        w.choose()
        w.book.select(w.mcu.page)
        w.mcu.enable.invoke()
        app.root.update()
        assert w.r["mcu"]["write_us"] == 45 and w.r["mcu"]["min_apply_us"] == 50
        results["mcu"] = w.r["mcu"]
        if images:
            _snapshot(w, target.with_name("virtual-mcu.png"))
        prototype_report.write(target.with_name("virtual-mcu.zip"),app.data,w.a,w.r,frames=w.mcu.frames)
        w.mcu.vars["irq_delay"].set(6)
        w.mcu.enable.invoke()
        app.root.update()
        assert w.r["mcu"]["min_apply_us"] == 75
        if images:
            _snapshot(w, target.with_name("virtual-delay.png"))
        w.mcu.locate(False)
        index = w.mcu.index
        w.mcu.step(1)
        assert w.mcu.index == index+1
        w.mcu.simple.invoke()
        assert "mcu" not in w.cfg
        w.book.select(0)
        w.seek(18456)
        w.inject_btn.invoke()
        w.pause()
        w.commit()
        assert app.data["prototype"]["events"][-1] == {"action": "trip", "ms": 1845.6}
        assert w.r["metrics"]["gate_off_ms"] == 1845.6
    finally:
        w.destroy()
        app._replace(original)
        app.root.update()
    return results


def _joint_lab(app, target, images, pwr=False):
    import gc
    from . import joint_export, lab_scope
    original = deepcopy(app.data)
    app._replace(project.fresh())
    app.root.update()
    # Finalize Tk variables from the previously closed dialogs on the UI thread.
    gc.collect()
    app.joint_entry.invoke()
    window = app.open_joint()
    def wait():
        deadline = monotonic()+40
        while (window.timer or window.future) and monotonic()<deadline:
            app.root.update()
            sleep(.02)
        app.root.update()
        assert window.output and not window.future, window.note.get()
    wait()
    assert len(window.scope.signals)==21 and window.events.get_children()
    window.scope.view.current(2)
    window.scope.select_view()
    window.scope.phase.set(40)
    window.scope.draw()
    app.root.update()
    if images:
        _snapshot(window,target.with_name("joint-scope.png"))
    for idx,mode in ((1,"fault"),(3,"matrix"),(2,"tune")):
        window.mode.current(idx)
        window.update_fields()
        window.action.invoke()
        wait()
        assert window.output["mode"]==mode, window.note.get()
        if images:
            _snapshot(window,target.with_name("joint-"+mode+".png"))
        if mode=="fault":
            assert window.output["trials"][1]["run"]["probe"]["hits_us"]
            window.jump()
        elif mode=="matrix":
            assert len(window.compare.get_children())==5
    assert window.output["selected"] and window.adopt.instate(["!disabled"]), window.note.get()
    out = target.with_name("joint-record.zip")
    joint_export.write(out,window.snapshot,window.output)
    with ZipFile(out) as bundle:
        import io
        signals = lab_scope.read_wfs(io.BytesIO(bundle.read("1/capture.wfs")))
        assert len(signals["code"].t) == len(window.events.get_children())
    window.adopt.invoke()
    assert app.data["digital_control"]["dc_single"]["bandwidth_hz"]>0
    window.to_fra.invoke()
    assert app.data["frequency_response"]["dc_single"]["iinv"]["config"]["provenance"]=="simulation"
    external={}
    if pwr:
        from .pwr_link import DEMOS
        window.destination=target.parent/"pwr"
        window.engine.current(1)
        window.show_engine()
        for key in ("pv1","pv2","boost","llc","dab","buck","tune"):
            window.demo.current(list(DEMOS).index(key))
            window.update_demo()
            window.action.invoke()
            deadline=monotonic()+240
            while window.future and monotonic()<deadline:
                app.root.update()
                sleep(.04)
            app.root.update()
            assert window.external and window.external["mode"]==key,window.note.get()
            if key=="buck":
                window.scope.view.current(2)
                window.scope.select_view()
                window.scope.phase.set(40)
                window.scope.draw()
                assert "2038" in window.scope.metrics.cget("text")
            if key=="tune":
                assert len(window.external["curves"])==2
                assert len(window.bode_plot[0].axes)==2 and not window.bode_plot[0].texts
            if key=="pv1":
                assert len(window.events.get_children())>20 and window.external["pv"]["used_correction"]
            if images and key in ("buck","pv1","tune"):
                _snapshot(window,target.with_name("pwr-"+key+".png"))
            external[key] = {"channels":len(window.scope.signals),"project":window.external.get("pv")}
    window.destroy()
    app._replace(original)
    app.root.update()
    return {"channels":len(signals),"sample_count":len(signals["code"].t),"modes":4,"external":external}


def _release_history(workbench, target, images):
    from . import __version__, release_history
    import webbrowser
    from pathlib import Path

    root = workbench.root
    menu = root.nametowidget(root.cget("menu"))
    help_menu = root.nametowidget(menu.entrycget("帮助", "menu"))
    # Exercise the real menu and bundled file without launching a browser in automated runs.
    urls = []
    original_open = webbrowser.open
    try:
        webbrowser.open = lambda url: urls.append(url) or True
        help_menu.invoke("工程手册 · 结构、功能与计算方法")
    finally:
        webbrowser.open = original_open
    handbook = Path(__file__).resolve().with_name("assets") / "help" / "handbook.html"
    assert urls == [handbook.as_uri()] and 'id="eventlab"' in handbook.read_text(encoding="utf-8")
    help_menu.invoke("版本与更新记录")
    root.update()
    window = workbench._release_window
    entries = release_history()
    assert window is workbench.open_release_history()
    assert f"v{__version__}" in root.title() and window.versions.selection() == (__version__,)
    assert len(window.versions.get_children()) == len(entries)
    for entry in (entries[-1], entries[0]):
        window.versions.selection_set(entry["version"])
        root.update()
        assert entry["version"] in window.heading.cget("text")
        content = window.body.get("1.0", "end")
        assert all(note in content for note in entry["notes"])
        assert all(path in content for group in entry["files"].values() for path in group)
    if images:
        _snapshot(window, target.with_name("software-releases.png"))
    window.destroy()
    return {"current": __version__, "versions": len(entries)}


def _architecture_diagrams(app, target, images):
    """Exercise menu, chart hit testing, help links and live point routing in the installed app."""
    root = app.root
    initial = deepcopy(app.data)
    menu = root.nametowidget(root.cget("menu"))
    root.nametowidget(menu.entrycget("帮助","menu")).invoke("软件架构图")
    root.update()
    window = app._map_window
    assert window.view == "flow" and window is app.show_map()
    counts = {}
    for view, key in (("flow","review"),("tree","voltage")):
        window.buttons[view].invoke()
        root.update()
        counts[view] = len(window.boxes)
        box = window.boxes[key]
        x = round(window.dx + window.scale*box.x)
        y = round(window.dy + window.scale*box.y)
        window.canvas.event_generate("<ButtonPress-1>", x=x, y=y)
        window.canvas.event_generate("<ButtonRelease-1>", x=x, y=y)
        root.update()
        assert window.selected == key
        if images:
            _snapshot(window, target.with_name(f"architecture-{view}.png"))
    window.read.invoke()
    root.update()
    guide = app._guide_window
    assert guide.pane.reader and guide.pane.anchor == "analog"
    guide.pane._follow_link(guide.pane.file_url + "#show-flow")
    assert window.view == "flow"
    guide.go("show-tree")
    guide.destroy()
    assert window.view == "tree"
    window.select("voltage")
    assert window.choice.get().startswith("VBUS")
    window.launch.invoke()
    root.update()
    assert app.kind == "bus_voltage"
    assert app.back_to_architecture()
    assert app.data == initial
    return counts


def _workflow_upgrade(app, target, images):
    from .workspace import EXAMPLES, example_path

    root = app.root
    original = deepcopy(app.data)
    def wait_for(test):
        deadline = monotonic()+25
        while not test() and monotonic()<deadline:
            root.update()
            sleep(.01)
        assert test(), "Timed out waiting for project review"
        root.update()

    menu = root.nametowidget(root.cget("menu"))
    help_menu = root.nametowidget(menu.entrycget("帮助", "menu"))
    chapters = {}
    for title, anchor in (("使用教程","sample"),("软件功能架构","paths")):
        help_menu.invoke(title)
        root.update()
        guide = app._guide_window
        reader = guide.pane.reader
        assert reader and len(guide.chapters)==9
        for chapter in guide.chapters:
            assert reader.document.getElementById(chapter).node
        guide.filter.set("VBUS")
        assert len(guide.contents.get_children()) < 9 and guide.contents.get_children() != ("empty",)
        guide.filter.set("")
        guide.go(anchor)
        wait_for(lambda: reader.html.yview()[0]>0)
        chapters[title] = len(guide.chapters)-1
        if images:
            _snapshot(guide,target.with_name(guide.key+".png"))
    guide.destroy()
    for i in range(len(EXAMPLES)):
        assert project.read(example_path(i))["topology"]=="dc_single"
    assert app.load_example(0) and app.path is None
    root.update()
    assert app.back_to_architecture()
    root.update()
    for region in ("main","aux","ports","input","output"):
        app.canvas.focus_region(region)
        root.update()
    if images:
        _snapshot(root,target.with_name("zoom-region.png"))
    app.canvas.fit()
    picker = app.finder()
    picker.query.set("VBUS")
    root.update()
    if images:
        _snapshot(picker,target.with_name("finder.png"))
    picker.choose()
    root.update()
    assert app.kind=="bus_voltage"
    editor=app.editor
    editor._vars["r_high"].set("249 kΩ")
    editor._vars["feedback_cap_nf"].set("10000pF")
    editor._enter_calculate(None)
    assert editor._vars["feedback_cap_nf"].get()=="10.0" and app.data==app.saved
    dialog=editor.design_filter()
    dialog.target.set("2 kHz")
    assert dialog.use.instate(["disabled"])
    dialog.solve()
    root.update()
    cap=dialog.capacitance
    assert abs(cap-31.953769267)<1e-8
    if images:
        _snapshot(dialog,target.with_name("feedback-design.png"))
    dialog.use.invoke()
    assert not app._ready() and app.data==app.saved
    assert editor.commit() and app.data!=app.saved
    app.restore_project()
    assert app.data==app.saved
    app.restore_project(redo=True)
    assert app.data["channels"]["bus_voltage"]["values"]["feedback_cap_nf"]==cap
    app.restore_project()
    assert app.back_to_architecture()
    wait_for(lambda:app.review_strip._timer is None)
    app.review_strip.buttons["first"].invoke()
    view=app.editor
    wait_for(lambda:bool(view.rows))
    view.query.set("VBUS")
    root.update()
    assert view.tree.get_children()==("bus_voltage",)
    before=view.rows["bus_voltage"].first_lsb
    view.aperture_button.invoke()
    root.update()
    assert app.kind=="bus_voltage" and app.editor.commit()
    assert app.data["channels"]["bus_voltage"]["values"]["adc_acq_us"]==2.8
    app.go_back()
    wait_for(lambda:bool(app.editor.rows))
    after=app.editor.rows["bus_voltage"].first_lsb
    assert not app.editor.tree.get_children() and before>.5>after
    app._replace(original)
    root.update()
    return {"chapters":chapters,"examples":len(EXAMPLES),"feedback_nf":cap,
            "history":True,"sar_first_lsb":[before,after]}


def execute(workbench, target, images=False, *, pwr=False):
    root = workbench.root
    target.parent.mkdir(parents=True, exist_ok=True)
    errors = []
    root.report_callback_exception = lambda _t, exc, _tb: errors.append(str(exc))
    summary = {
        "routes": {},
        "topology_routes": {},
        "stage_routes": {},
        "switching_studies": {},
        "split_bus_balance": {},
        "exports": {},
    }
    try:
        root.update()
        initial_topology = workbench.data["topology"]
        assert initial_topology == project.DEFAULT_TOPOLOGY
        summary["release_history"] = _release_history(workbench, target, images)
        summary["network_lab"] = _network_lab(workbench, target, images)
        summary["logic_bench"] = _logic_bench(workbench, target, images)
        summary["probes"] = _probe_test(workbench, target, images)
        summary["architecture_maps"] = _architecture_diagrams(workbench, target, images)
        summary["workflow_upgrade"] = _workflow_upgrade(workbench, target, images)
        summary["interactive_ui"] = _interactive_ui(workbench, target, images)
        summary["digital_controller"] = _digital_controller(workbench, target, images)
        summary["frequency_labs"] = _frequency_labs(workbench,target,images)
        summary["native_closed_loop"] = _native_controller(workbench,target,images)
        summary["prototype"] = _prototype_bench(workbench, target, images)
        summary["joint_lab"] = _joint_lab(workbench,target,images,pwr)
        summary["sampling_manual"] = _sampling_manual(workbench, target, images)
        summary["adc_scan"] = _adc_scan(workbench, target, images)
        summary["operating_review"] = _operating_review(workbench, target, images)
        summary["mcu"] = _mcu_configuration(workbench, target, images)
        summary["current_protection"] = _current_protection(workbench, target, images)
        workbench.canvas.fit()
        if images:
            _snapshot(root, target.with_name("architecture.png"))
        initial_points = project.sampling_points(initial_topology)
        assert len(initial_points) == 23
        workbench.guide_check.invoke()
        root.update()
        assert workbench.show_guides.get()
        if images:
            _snapshot(root, target.with_name("architecture-wiring.png"))
        workbench.guide_check.invoke()
        workbench.point_query.set("PV2")
        root.update()
        assert workbench.point_tree.exists("pv_voltage_2")
        assert not workbench.point_tree.exists("pv_voltage_1")
        workbench.point_tree.selection_set("pv_voltage_2")
        root.update()
        workbench.point_open.invoke()
        root.update()
        assert workbench.kind == "pv_voltage_2" and workbench.back_to_architecture()
        workbench.point_query.set("")
        pv2 = dict(workbench.data["channels"]["pv_voltage_2"]["values"])
        schematic_markers = {"leakage_current": "RCM1", "insulation": "RISO+", "pe_detection": "RTEST",
                             "inverter_dc_voltage": "整周期平均", "inverter_dc_current": "整周期平均"}

        for route in ("power", *initial_points):
            _click(workbench, route, pad=route in {"leakage_current", "insulation", "relay_diag_1", "relay_diag_2"})
            editor = workbench.editor
            assert editor.result["metrics"] and editor.result["checks"], route
            tab_ids = editor.tabs.tabs()
            assert len(tab_ids) >= 5, route
            if route in schematic_markers:
                labels = (editor.circuit.itemcget(item, "text") for item in editor.circuit.find_all()
                          if editor.circuit.type(item) == "text")
                assert any(schematic_markers[route] in label for label in labels), route
            if route in ("power", "bus_voltage", "leakage_current", "insulation", "pe_detection", "relay_diag_1"):
                if images:
                    _snapshot(root, target.with_name(route + "-circuit.png"))
                for tab in tab_ids:
                    editor.tabs.select(tab)
                    root.update()
            summary["routes"][route] = {"metrics": len(editor.result["metrics"]), "tabs": len(tab_ids)}
            if route == "power":
                views = _switching_study(root, editor, initial_topology)
                assert len(tab_ids) == 7 and tab_ids[-1]==str(editor.corner_view) and views.wave_page is editor._circuit_page
                summary["topology_playback"] = _observe_switching(root, editor, views, target, images)
                if images:
                    views.select_scope("bus")
                    views.select_window("line")
                    _snapshot(root, target.with_name("bus-line.png"))
                    views.select_window("switching")
                    _snapshot(root, target.with_name("bus-switching.png"))
                    editor.tabs.select(views.loss_page)
                    _snapshot(root, target.with_name("stage-losses.png"))
                summary["grid_current_control"] = _observe_grid_control(workbench, editor, target, images)
                original_study = views.study
                editor._vars["power_w"].set("5900")
                _pick(root, editor.phase_picker, 2)
                assert editor.commit()
                assert workbench.data["power"][initial_topology]["power_w"] == 5900
                assert editor.circuit._phase_count == 3
                summary["ltspice_export"] = _export_spice_button(workbench, target)
                views = _switching_study(root, editor, initial_topology)
                assert views.study is not original_study
                summary["switching_studies"][initial_topology] = views.study["waveforms"]["summary"]
                summary["isolated_variants"] = _isolated_variants(workbench, editor, target, images)
            elif route == "bus_voltage":
                record = workbench.data["channels"][route]
                adc_cap = record["values"]["cap_nf"]
                before = next(row["value"] for row in editor.result["metrics"] if row["label"] == "反馈 RC 极点")
                editor._vars["feedback_cap_nf"].set("20")
                assert editor.commit()
                record = workbench.data["channels"][route]
                assert record["values"]["feedback_cap_nf"] == 20 and record["values"]["cap_nf"] == adc_cap
                updated = {row["label"]: row["value"] for row in editor.result["metrics"]}
                assert math.isclose(before, 2 * updated["反馈 RC 极点"])
                assert updated["采样链 -3 dB 截止频率"] < updated["反馈 RC 极点"]
                assert {"CFB", "CR", "CF"} <= {item["ref"] for item in editor.result["components"]}
                summary["feedback_filter"] = {
                    "original_pole_hz": before, "updated_pole_hz": updated["反馈 RC 极点"],
                    "chain_cutoff_hz": updated["采样链 -3 dB 截止频率"],
                }
                if images:
                    editor.tabs.select(editor._circuit_page)
                    _snapshot(root, target.with_name("feedback-circuit.png"))
                summary["device_comparison"] = {
                    name: calculate("voltage", record["method"], with_device(record["values"], name))["metrics"]
                    for name in ("OPA320", "OPA333")
                }
                workbench.apply_device("OPA333")
                root.update()
                record = workbench.data["channels"][route]
                assert record["device"] == "OPA333" and record["values"]["op_offset_uv"] == 10
            elif route == "pv_voltage_1":
                editor._vars["cap_nf"].set("22")
                assert editor.commit()
                assert workbench.data["channels"][route]["values"]["cap_nf"] == 22
                assert workbench.data["channels"]["pv_voltage_2"]["values"] == pv2
            assert workbench.back_to_architecture()
            root.update()
            if route == "power":
                assert workbench.canvas._phase_count == 3
                workbench.canvas.focus_region("input")
                root.update()
                assert any(workbench.canvas.itemcget(item, "text") == "Ldc3"
                           for item in workbench.canvas.find_all() if workbench.canvas.type(item) == "text")
                workbench.canvas.fit()
                root.update()

        summary["topology_routes"][initial_topology] = list(summary["routes"])
        for key in project.SYSTEM_TOPS:
            _select_system(workbench, key)
            assert workbench.data["topology"] == key
            workbench.canvas.fit()
            root.update()
            expected = set(project.sampling_points(key))
            drawn = {tag[5:] for item in workbench.canvas.find_all() for tag in workbench.canvas.gettags(item)
                     if tag.startswith("flow:") and not tag.startswith(("flow:power", "flow:mcu-"))}
            assert drawn == expected, (key, expected - drawn, drawn - expected)
            routed = {tag.removeprefix("mcu-guide:") for item in workbench.canvas.find_all()
                      for tag in workbench.canvas.gettags(item) if tag.startswith("mcu-guide:")}
            assert routed == expected
            io_rows = mcu.inspect_bindings(workbench.data["mcu"], project.sampling_points(key))
            assert all(row["status"] == "ok" for row in io_rows.values())
            if images and key != initial_topology:
                _snapshot(root, target.with_name(key + ".png"))
            routes = ("power-pv", "power-battery", "power-grid")
            if key != initial_topology:
                routes += ("grid_voltage", "insulation", "leakage_current", "relay_diag_1")
            for route in routes:
                _click(workbench, route)
                assert workbench.editor.result["metrics"]
                if route == "power-grid" and key != initial_topology:
                    editor = workbench.editor
                    views = _switching_study(root, editor, key)
                    summary["switching_studies"][key] = views.study["waveforms"]["summary"]
                    if images and key == "dc_three":
                        views.scope_picker.set("分裂母线")
                        views.scope_picker.event_generate("<<ComboboxSelected>>")
                        _snapshot(root, target.with_name("split-dc-link.png"))
                assert workbench.back_to_architecture()
                root.update()
            summary["stage_routes"][key] = list(routes[:3])
            summary["topology_routes"].setdefault(key, list(routes[3:]))
            if key.endswith("_three"):
                summary["split_bus_balance"][key] = _split_bus_balance(workbench, key, target, images)
                if key == "dc_three":
                    balance_report = target.with_name(target.stem + "-split-bus-report.docx")
                    report.write(workbench.data, balance_report, ("power", "upper_bus_voltage", "lower_bus_voltage"))
                    with ZipFile(balance_report) as archive:
                        body = archive.read("word/document.xml").decode("utf-8")
                        assert archive.testzip() is None
                        assert all(marker in body for marker in ("VBUS_P", "VBUS_N", "QBAL_H", "角点"))
                    summary["exports"]["split_bus.docx"] = balance_report.stat().st_size
        _select_system(workbench, initial_topology)
        assert workbench.data["topology"] == initial_topology
        assert workbench.data["power"][initial_topology]["power_w"] == 5900
        assert workbench.data["channels"]["bus_voltage"]["values"]["feedback_cap_nf"] == 20
        assert workbench.data["channels"]["pv_voltage_1"]["values"]["cap_nf"] == 22
        assert workbench.data["channels"]["pv_voltage_2"]["values"] == pv2

        project_path = target.with_name(target.stem + "-project.json")
        project.write(project_path, workbench.data)
        saved = project.read(project_path)
        assert saved == workbench.data
        summary["project_round_trip"] = True
        for suffix, entry in ((".docx", "word/document.xml"), (".xlsx", "xl/workbook.xml")):
            output = target.with_name(target.stem + "-report" + suffix)
            report.write(saved, output)
            with ZipFile(output) as archive:
                assert archive.testzip() is None and entry in archive.namelist(), suffix
                if suffix == ".docx":
                    body = archive.read(entry).decode("utf-8")
                    assert all(marker in body for marker in ("反馈 RC 极点", "CFB", "采样链 -3 dB 截止频率",
                                                              "采样保护 IO 分配", "AA12", "并网电流跟踪与给定阶跃",
                                                              "同轴故障与关断波形", "<m:oMath>"))
                else:
                    assert all(marker in archive.read(entry).decode("utf-8")
                               for marker in ("MCU 引脚定义", "电流给定阶跃", "IINV ADC 同步"))
            summary["exports"][suffix] = output.stat().st_size
        assert not errors, errors
        summary["callback_errors"] = errors
        for metrics in summary["device_comparison"].values():
            for metric in metrics:
                value = metric["value"]
                if isinstance(value, float) and not math.isfinite(value):
                    metric["value"] = str(value)
        target.write_text(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        return 0
    finally:
        root.destroy()
