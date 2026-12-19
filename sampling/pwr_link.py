"""Optional out-of-process bridge to the user's separately installed PWR_SIM_YS."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from . import frequency_response as fra, lab_scope

DEMOS = {
    "buck": "Buck · 48 V → 12 V",
    "boost": "Boost · 12 V → 24 V",
    "llc": "LLC · 半桥",
    "dab": "DAB · 双有源桥",
    "tune": "Buck · 扫频和自动整定",
    "pv1": "本工程 · PV1 → IB1",
    "pv2": "本工程 · PV2 → IB2",
}
HIDE = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def locate():
    app = (
        Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    )
    for root in (app.parent / "PWR_SIM_YS", app / "PWR_SIM_YS"):
        if (root / "Windows-v0.3.2/bin/buck_vmc_sim.exe").is_file():
            return root.resolve()
    return None


def installation(root):
    if root is None:
        raise ValueError("请选择本机 PWR_SIM_YS 的安装目录。")
    root = Path(root).resolve()
    package = root / "Windows-v0.3.2" if (root / "Windows-v0.3.2").is_dir() else root
    if not (package / "bin/buck_vmc_sim.exe").is_file():
        raise ValueError("目录内未找到 Windows-v0.3.2 或 bin/buck_vmc_sim.exe。")
    py = next(
        (
            f
            for f in (root / ".venv/Scripts/python.exe", package.parent / ".venv/Scripts/python.exe")
            if f.is_file()
        ),
        None,
    )
    return package, py


def _env(package):
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(str(p) for p in (package / "scope", package / "python", package)),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "PYINSTALLER_RESET_ENVIRONMENT": "1",
    }


def open_scope(root, files):
    package, py = installation(root)
    if not py or not (package / "scope/waveform_scope").is_dir():
        raise ValueError("原版示波器需安装目录中的 .venv 和 scope。可直接在本窗口读 WFS。")
    return subprocess.Popen(
        [
            str(py),
            "-B",
            "-m",
            "waveform_scope",
            "--cpu",
            "--new-window",
            *[str(Path(f).resolve()) for f in files],
        ],
        cwd=package / "scope",
        env=_env(package),
        creationflags=HIDE,
    )


def run(root, mode, folder, cancel, progress, target_hz=7000.0, pm_deg=55.0, points=240, *, data=None):
    """All commands are fixed. No executable paths, plugins or scripts from project files."""
    package, py = installation(root)
    if (
        mode not in DEMOS
        or not 100 <= target_hz < 45000
        or not 10 <= pm_deg <= 85
        or points not in (48, 120, 240)
    ):
        raise ValueError("请选择示例。Buck 目标交越为 100–44999 Hz，相位裕度为 10–85°。")
    pv = None
    if mode in ("pv1", "pv2"):
        from . import pv_sim

        if not data:
            raise ValueError("请从已打开的直流耦合工程运行 PV。")
        model, pv = pv_sim.netlist(data, int(mode[-1]))
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="PWR_" + mode + "_", dir=folder))
    files, curves, messages = [], [], []

    def call(cmd, label, timeout=90):
        if cancel.is_set():
            raise ValueError("已停止。")
        progress(label)
        with tempfile.TemporaryFile() as log:
            with subprocess.Popen(
                [str(x) for x in cmd],
                cwd=dest,
                env=_env(package),
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=HIDE,
            ) as proc:
                deadline = time.monotonic() + timeout
                while proc.poll() is None:
                    if cancel.wait(0.08) or time.monotonic() > deadline:
                        proc.kill()
                        raise ValueError("计算已停止或超时，未采用未完成的结果。")
                log.seek(0)
                output = log.read().decode("utf8", errors="replace").strip()
                if proc.returncode:
                    raise ValueError(f"{label}失败（{proc.returncode}） {output[-280:]}")
                messages.append(output)

    buck = package / "bin/buck_vmc_sim.exe"

    def simulate(name, ctrl=None):
        command = (
            [buck, "--mode", "closed-loop"]
            if mode in ("buck", "tune")
            else [
                package / "bin/mna_netlist_runner.exe",
                "--netlist",
                package / f"configs/{mode}_mna_netlist.json",
            ]
        )
        if ctrl:
            command.extend(["--ctrl-json", ctrl])
        call([*command, "--wfs-out", name + ".wfs"], "计算 " + name)
        files.append(dest / (name + ".wfs"))

    if pv:

        def solve(name, label):
            (dest / (name + ".json")).write_text(
                json.dumps(model, ensure_ascii=True, indent=2, allow_nan=False), encoding="ascii"
            )
            call(
                [
                    package / "bin/mna_netlist_runner.exe",
                    "--netlist",
                    name + ".json",
                    "--wfs-out",
                    name + ".wfs",
                ],
                label,
            )
            return lab_scope.read_wfs(dest / (name + ".wfs"))

        baseline = solve("initial", "工程 PV 开关网表")
        calibrated = pv_sim.recalibrate(model, pv, baseline)
        model["dsp_bindings"]["modulators"][0].update(init_pcmd=calibrated, init_duty_cmd=calibrated)
        revised = solve("corrected", "校核伏秒残差并重算")

        def mean(record):
            a = record["il_a"]
            return lab_scope.measure(a, a.t[-1] - 8 / pv["fs_hz"], a.t[-1])["mean"]

        adopt = abs(mean(revised) - pv["current_a"]) < abs(mean(baseline) - pv["current_a"])
        pv.update(
            initial_duty=pv["duty"],
            initial_mean_a=mean(baseline),
            corrected_duty=calibrated,
            corrected_mean_a=mean(revised),
            used_correction=adopt,
        )
        if adopt:
            pv["duty"] = calibrated
        files.append(dest / ("corrected.wfs" if adopt else "initial.wfs"))
    else:
        simulate("buck" if mode == "tune" else mode)
    details = None
    if mode == "tune":
        if not py:
            raise ValueError("自动整定需要 PWR_SIM_YS 独立安装的 .venv 环境。")
        with tempfile.TemporaryDirectory(prefix="pcs-fra-") as tmp:
            stage = Path(tmp)
            for name, text in (
                ("before", "基线环路"),
                ("plant", "对象辨识与 3P3Z 设计"),
                ("after", "候选闭环复扫"),
            ):
                command = [
                    py,
                    "-B",
                    package / "tools/fra_sweep.py",
                    "--runner",
                    buck,
                    "--points",
                    points,
                    "--workers",
                    4,
                    "--out-csv",
                    stage / (name + ".csv"),
                ]
                if name == "plant":
                    command += [
                        "--mode",
                        "plant",
                        "--auto-design",
                        "--target-fc",
                        target_hz,
                        "--target-pm",
                        pm_deg,
                        "--out-ctrl-json",
                        stage / "controller.json",
                        "--out-ctrl-h",
                        stage / "controller.h",
                    ]
                if name == "after":
                    command += ["--ctrl-json", stage / "controller.json"]
                call(command, f"{text} · {points} 点", 600)
                meta = json.loads((stage / (name + ".json")).read_text(encoding="utf8"))
                for suffix in (".csv", ".json"):
                    file = name + suffix
                    (dest / file).write_bytes((stage / file).read_bytes())
                if name == "plant":
                    details = json.loads(messages[-1])["auto_design_summary"]
                    for file in ("controller.h", "controller.json"):
                        if not (stage / file).is_file():
                            raise ValueError("未生成有效补偿器。可检查已保存的对象扫频。")
                        (dest / file).write_bytes((stage / file).read_bytes())
                    simulate("tuned", "controller.json")
                else:
                    m = fra.read_sweep(dest / (name + ".csv"))
                    curve = fra.analyze(dict(measurement=m, config={}))["baseline"]
                    curve["saturated"] = len(meta.get("saturated_points", []))
                    curves.append(curve)
    (dest / "run.log").write_text("\n".join(messages), encoding="utf8")
    traces = [lab_scope.read_wfs(f) for f in files]
    if pv:
        progress("回放工程前端与 F7 扫描")
        traces[0] = pv_sim.capture(data, pv, traces[0], dest)
        files[0] = dest / "pcs-pv.wfs"
        lab_scope.write_wfs(files[0], traces[0], DEMOS[mode])
    return dict(
        pv=pv,
        folder=dest,
        files=files,
        signals=traces,
        curves=curves,
        details=details,
        title=DEMOS[mode],
        mode=mode,
    )
