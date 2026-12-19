"""Package one F9 run with its controller, exact interrupt inputs and desktop replay."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from . import digital_control as dc

ASSETS = Path(__file__).parent / "assets" / "controller_c99"
VECTOR_COLUMNS = ("isr", "adc_code", "reference_a", "next_reference_a", "grid_feedforward_v",
                  "expected_compare", "capture_ps", "ready_ps", "finish_ps", "load_ps")
MODES = {"p": 1, "pr": 2, "multi_pr": 2, "deadbeat": 3}


def _json(obj):
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def settings_header(algorithm, sections, unsafe32, coefficients, vector_count=0):
    lines = ["#ifndef PCS_SETTINGS_H", "#define PCS_SETTINGS_H", "",
             '#include "pcs_current.h"', "", "#define PCS_P 1", "#define PCS_PR 2", "#define PCS_DEADBEAT 3",
             f"#define PCS_CONTROL_MODE {MODES[algorithm]}",
             f"#define PCS_VECTOR_COUNT {vector_count}",
             f'#define PCS_VECTOR_HEADER "{",".join(VECTOR_COLUMNS)}"']
    if unsafe32:
        lines.extend(("#ifdef PCS_REAL32", "#error Selected PR poles are unstable at binary32 precision", "#endif"))
    lines.append(f"#define PCS_PR_COUNT {len(sections)}")
    orders = ", ".join(str(s["order"]) for s in sections) or "0"
    lines.append(f"#define PCS_PR_ORDERS {{{orders}}}")
    for key in ("b0", "a1", "a2"):
        literals = ", ".join(f"((pcs_real_t){s[key]:.17g})" for s in sections) or "0"
        lines.append(f"#define PCS_{key.upper()}_VALUES {{{literals}}}")
    for key, value in coefficients.items():
        literal = str(value) if isinstance(value, int) else f"((pcs_real_t){float(value):.17g})"
        lines.append(f"#define PCS_{key.upper()} {literal}")
    return ("\n".join([*lines, "", "#endif", ""])).encode("ascii")


def _guide(result):
    info = result["info"]
    return f"""# 单相 HERIC 电流控制器逐拍核对

本次工程采用{dc.ALGORITHMS[info['algorithm']]}，IINV 的 ADC 为 {info['bits']} bit，采样率为 {info['sample_hz']:g} Sa/s，PWM 频率为 {info['pwm_hz']:g} Hz。打开 project.json 可在工作台 F9 重现工况。manifest.json 记录有效参数、调度统计和包内各项的 SHA-256。

## 编译并复核

在解压目录执行以下命令。Windows 上运行 .\\replay.exe，Linux 和 macOS 上运行 ./replay。编译器需支持 C99，示例命令使用 GCC。

```sh
gcc -std=c99 -O2 -ffp-contract=off pcs_current.c replay.c -lm -o replay
./replay vectors.csv
gcc -std=c99 -O2 -ffp-contract=off -DPCS_REAL32 pcs_current.c replay.c -lm -o replay32
./replay32 vectors.csv
```

默认双精度，以每次 PWM 比较计数完全相等为验收条件。单精度使用同一批 ADC 和给定，可观察舍入经谐振器累积后的偏差。回放输出执行拍数、不同拍数、最大及 RMS 计数误差。可用第二个整数参数指定本次验收的最大允许误差，单位为计数。退出码 0 表示达到指定容差，1 表示偏差超限，2 表示输入文件或调用无效。

## 接入控制任务

一个控制实例持有一份 pcs_current_state，初始化时调用 pcs_current_reset。每次接受 IINV 中断调用 pcs_current_step，输入原始 ADC 码、当前桥侧给定电流、下一拍给定和同步的电网电压前馈。电流以桥侧向电网流动为正，单位为 A，电压单位为 V。只有死拍算法使用下一拍给定。算法按配置文件中的标称周期更新状态。跳过的中断不调用。

成功时输出有符号桥压比较计数。驱动层需按 HERIC 的正负桥压、载波与续流状态映射至各路 PWM，配置影子装载边沿、死区和硬件关断。函数返回 false 时输出零计数（输出指针有效时），由调用方决定故障处置。PLL、ADC 和定时器寄存器、硬件联锁及故障恢复由目标板实现。

## 向量与时序

vectors.csv 逐行保存每次被接受的中断，包括后来被覆盖的写入。capture_ps、ready_ps、finish_ps 和 load_ps 分别为采样、转换就绪、ISR 预计完成和实际装载时间，单位为 ps。load_ps 为 −1 表示在记录窗内没有装载。expected_compare 是该拍写入的比较值。SIL 提供理想并网相位、前馈和给定，独立编译的 C 程序在同一输入下复核控制运算。目标 MCU 的实测执行时间及其自身闭环响应需要另测。
""".encode("utf-8")


def write_bundle(path, data, result):
    path = Path(path)
    if path.suffix.lower() != ".zip":
        raise ValueError("控制器回放包需要使用 .zip 扩展名。")
    if not result.get("replay", {}).get("vectors"):
        raise ValueError("当前工况没有可回放的控制器中断。")
    top = data["topology"]
    if top != result["info"]["topology"]:
        raise ValueError("工程拓扑与本次仿真记录不一致。")
    snapshot = {**data, dc.ROUTE: {**data.get(dc.ROUTE, {}), top: result["config"]}}
    members = {name: (ASSETS / name).read_text(encoding="ascii").encode("ascii")
               for name in ("pcs_current.c", "pcs_current.h", "replay.c")}
    info, replay = result["info"], result["replay"]
    members["pcs_settings.h"] = settings_header(info["algorithm"], info["pr_sections"],
        info["unstable_float32_orders"], replay["coefficients"], len(replay["vectors"]))
    stream = io.StringIO(newline="")
    rows = csv.writer(stream, lineterminator="\n")
    rows.writerow(VECTOR_COLUMNS)
    rows.writerows(result["replay"]["vectors"])
    members["vectors.csv"] = stream.getvalue().encode("ascii")
    members["project.json"] = _json(snapshot)
    members["使用说明.md"] = _guide(result)
    members["manifest.json"] = _json({
        "format": "pcs-current-controller-c99", "version": 1, "config": result["config"],
        "operating_point": result["info"], "metrics": result["metrics"], "quality": result["quality"], "notes": result["notes"],
        "coefficients": result["replay"]["coefficients"], "vector_count": len(result["replay"]["vectors"]),
        "reference_precision": "binary64", "reference_rounding": "nearest, ties to even",
        "sha256": {name: hashlib.sha256(body).hexdigest() for name, body in members.items()},
    })
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pcs-c99-", suffix=".tmp", delete=False) as temp:
        staging = Path(temp.name)
    try:
        with ZipFile(staging, "w") as bundle:
            for name, body in members.items():
                item = ZipInfo(name)  # Fixed timestamps keep repeated exports byte-identical.
                item.create_system = 3
                item.external_attr = 0o100644 << 16
                bundle.writestr(item, body, compress_type=ZIP_DEFLATED)
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)
