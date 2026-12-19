"""Editable device presets. Datasheet conditions remain separate from design bounds."""

OP_AMPS = {
    "OPA320": {
        "source": "https://www.ti.com/product/OPA320",
        "note": "TI。25 °C 失调上限 150 µV。1 kHz 典型电压噪声 8.5 nV/√Hz。GBW 与压摆率为典型值。",
        "values": {"op_offset_uv": 150.0, "op_noise_nv_sqrt_hz": 8.5, "op_gbw_mhz": 20.0,
                   "op_ib_na": .0009, "op_slew_v_us": 10.0},
    },
    "OPA333": {
        "source": "https://www.ti.com/product/OPA333",
        "note": "TI。25 °C 失调上限 10 µV。1 kHz 典型电压噪声 55 nV/√Hz。GBW 与压摆率为典型值。",
        "values": {"op_offset_uv": 10.0, "op_noise_nv_sqrt_hz": 55.0, "op_gbw_mhz": .35,
                   "op_ib_na": .2, "op_slew_v_us": .16},
    },
}


def with_device(values, name):
    selected = OP_AMPS[name]["values"]
    changes = {key: value for key, value in selected.items() if key in values}
    if not changes:
        raise ValueError("该采样方法使用传感器自带前端。请在参数区设置器件的实测或数据手册参数。")
    return {**values, **changes}
