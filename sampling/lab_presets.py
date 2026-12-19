"""Transparent examples. Numeric limits are demonstration targets only."""

from .lab_batch import FORMAT


def steady():
    return dict(
        name="并网稳态",
        scenario="dsp_run",
        duration_ms=2100,
        windows=dict(
            bus=dict(
                ms=[1983.3, 2003.3],
                probes=[
                    "bus_v",
                    "bus_ripple_v",
                    "cap_a",
                    "cap_rms",
                    "bridge_a",
                    "grid_a",
                ],
            ),
            legs=dict(ms=[1983.3, 2003.3], probes=["@phases"]),
            drive=dict(ms=[2003.2, 2003.4], probes=["@gates"]),
        ),
        limits={
            "dsp.measured_w": [5820, 6180],
            "bus.bus_v.mean": [411.6, 428.4],
            "bus.bus_ripple_v.pp": [0, 20],
            "bus.cap_a.rms": [0, 20],
            "drive.overlap_us": [0, 0],
        },
    )


def leak():
    return dict(
        name="漏电封锁",
        scenario="dsp_leak",
        duration_ms=2100,
        windows=dict(
            protect=dict(
                ms=[1799.9, 1801.2],
                probes=[
                    "leak_ma",
                    "leak_count",
                    "permit",
                    "dsp_trip",
                    "dc_enabled",
                    "ac_enabled",
                ],
            ),
            off=dict(ms=[1800.65, 1801.2], probes=["@gates"]),
        ),
        limits={
            "timing.leak_to_block_us": [0, 1000],
            "timing.leak_to_lock_us": [0, 2000],
            "off.any_drive_us": [0, 0],
        },
    )


def example(kind):
    if kind == "check":
        cases = [steady(), leak()]
    elif kind == "stress":
        cases = [
            steady(),
            leak(),
            dict(
                name="附加死区及延时",
                scenario="dsp_run",
                duration_ms=2100,
                set={
                    "dsp.bdc_dead_ns": 220,
                    "dsp.inv_dead_ns": 250,
                    "dsp.gate_ns": 120,
                },
                windows=dict(
                    link=dict(
                        ms=[1500, 1540],
                        probes=[
                            "bus_v",
                            "branch_a",
                            "dc_enabled",
                            "ac_enabled",
                            "grid_relay",
                        ],
                    ),
                    trip=dict(ms=[1524.8, 1525.4], probes=["@gates"]),
                ),
            ),
        ]
        for c in cases:
            c.setdefault("set", {})["power.phases"] = 4
    elif kind == "sweep":
        case = steady()
        case.update(
            name="母线容量扫描",
            sweep={"power.bus_cap_uf": [2200, 2720, 3300]},
            minimize="bus.bus_ripple_v.pp",
        )
        cases = [case]
    elif kind == "tune":
        case = steady()
        case.update(
            name="电流环比例增益扫描",
            sweep={"dsp.kp": [1.6, 2.2, 2.8]},
            minimize="dsp.peak_bridge_a",
            verify=leak(),
        )
        cases = [case]
    else:
        raise ValueError("未知的试验模板。")
    return dict(format=FORMAT, cases=cases)
