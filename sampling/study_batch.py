"""Replay a finite set of engineering cases using the same kernels as the desktop."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

from . import digital_control as dc, frequency_response as fra, magnetic_fit as mag, project
from .power_model import finite_values
from .power_study import calculate_switching_study


def _settings(raw, permitted, label):
    if not isinstance(raw, dict) or set(raw) - set(permitted):
        raise ValueError(f"{label}包含未知字段或格式错误。")
    return raw


def _path(value, folder):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("输入文件路径应为非空字符串。")
    return (folder / value).resolve()


def _case(data, case, folder):
    top = data["topology"]
    kind = case["kind"]
    accepted = {
        "controller": {"control"},
        "joint": {"mode", "settings"},
        "prototype": {"settings"},
        "power": set(),
        "fra": {"plane", "source", "file", "config", "tune"},
        "magnetic": {"component", "file", "config"},
    }
    if not isinstance(kind, str) or kind not in accepted:
        raise ValueError("工况类型无效。")
    _settings(case, accepted[kind] | {"kind", "name", "power"}, "工况")
    overrides = _settings(case.get("power", {}), data["power"][top], "主功率参数")
    v = finite_values(top, {**data["power"][top], **overrides})
    data = {**data, "power": {**data["power"], top: v}}
    if kind == "prototype":
        from . import prototype
        return prototype.simulate(data, case.get("settings"))[1]
    if kind == "joint":
        from . import joint_sim
        if overrides:
            raise ValueError("联合试验锁定硬件。请用 matrix 工况扫描母线及 L1。")
        result = joint_sim.execute(data,case.get("mode", "run"),case.get("settings"))
        return joint_sim.summary(result)
    if kind == "controller":
        cfg = dict(data.get(dc.ROUTE, {}).get(top, {}))
        edits = _settings(
            case.get("control", {}),
            set(dc.CHOICES) | {f[0] for f in dc.FIELDS} | {"pr_branches"},
            "控制器参数",
        )
        if "pr_branches" in edits:
            branches = dict(cfg.get("pr_branches", {}))
            for order, values in _settings(
                edits["pr_branches"], map(str, dc.PR_DEFAULTS), "准 PR 支路"
            ).items():
                fields = _settings(values, ("ratio", "width_hz"), f"{order} 次准 PR 参数")
                branches[order] = {**branches.get(order, {}), **fields}
            edits = {**edits, "pr_branches": branches}
        cfg.update(edits)
        run = dc.simulate(data, cfg)
        return {key: run[key] for key in ("config", "info", "metrics", "quality", "notes")}
    if kind == "power":
        study = calculate_switching_study(top, v)
        point = study["operating_point"]
        return dict(
            metrics=point["metrics"],
            checks=point["checks"],
            capacitors=study["waveforms"]["caps"],
            coupling=study["coupling"],
            losses=study["losses"]["totals"],
            isolated=point.get("isolated_battery"),
        )
    if kind == "fra":
        plane = case.get("plane", "iinv")
        if not isinstance(plane, str) or plane not in fra.PLANES:
            raise ValueError("扫频环路无效。")
        record = data.get(fra.ROUTE, {}).get(top, {}).get(plane, {})
        source = case.get("source", "file" if "file" in case else "project")
        run = None
        if source == "lcl":
            if plane != "iinv":
                raise ValueError("LCL 参考采用 IINV 环路。")
            run = dc.simulate(data)
            record = dict(
                measurement=fra.lcl_reference(data, run),
                config=dict(plane=plane, meaning="plant", new_kind="f9"),
            )
        elif source == "file":
            record = dict(
                measurement=fra.read_sweep(_path(case.get("file"), folder)), config=dict(plane=plane)
            )
        elif source != "project":
            raise ValueError("扫频来源应为 project、lcl 或 file。")
        if ("file" in case) != (source == "file"):
            raise ValueError("扫频文件与所选来源不一致。")
        if not record:
            raise ValueError("工程中没有所选环路的扫频。")
        settings = _settings(
            case.get("config", {}), (set(fra.DEFAULTS) - {"plane"}) | {"old_snapshot"}, "扫频参数"
        )
        record = dict(measurement=record["measurement"], config={**record["config"], **settings})
        result = fra.project_result(data, record, run)
        if not isinstance(case.get("tune", False), bool):
            raise ValueError("tune 应使用布尔值。")
        if case.get("tune"):
            record["config"]["gain_db"] = fra.tune_gain(result)
            result = fra.project_result(data, record, run)
        return result
    key = case.get("component")
    if key not in mag.targets(data):
        raise ValueError("所选磁件在当前主功率工况下未启用。")
    record = data.get(mag.ROUTE, {}).get(top, {}).get(key, {})
    if "file" in case:
        record = {"measurement": mag.read_impedance(_path(case["file"], folder))}
    cfg = _settings(
        case.get("config", {}),
        {"model", "min_hz", "max_hz", "temperature_c", "bias_a", "fixture"},
        "磁件拟合参数",
    )
    record = mag.normalize({**record, **cfg})
    return dict(
        component=key,
        project_l_uh=v[key],
        conditions={k: v for k, v in record.items() if k != "measurement"},
        fit=mag.fit(record),
    )


def execute(plan_path, output):
    plan_path, output = Path(plan_path).resolve(), Path(output).resolve()
    if plan_path.stat().st_size > 2_000_000:
        raise ValueError("批处理清单超过 2 MB。")
    raw = plan_path.read_bytes()
    plan = json.loads(raw.decode("utf-8-sig"))
    _settings(plan, {"format", "project", "cases"}, "清单")
    if plan.get("format") != "pcs-engineering-study-v1":
        raise ValueError("工程试验清单格式无效。")
    src = _path(plan.get("project"), plan_path.parent)
    cases = plan.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 48:
        raise ValueError("一份清单应有 1 至 48 个工况。")
    inputs = [src, plan_path]
    names = set()
    for case in cases:
        if (
            not isinstance(case, dict)
            or not isinstance(case.get("name"), str)
            or not case["name"].strip()
            or "kind" not in case
        ):
            raise ValueError("每个工况应包含独立名称和类型。")
        if case["name"] in names:
            raise ValueError("同一清单中的工况名称必须唯一。")
        names.add(case["name"])
        if "file" in case:
            inputs.append(_path(case["file"], plan_path.parent))
    if any(output == p or (output.exists() and p.exists() and p.samefile(output)) for p in inputs):
        raise ValueError("结果文件须与清单、工程和测量数据使用不同路径。")
    if src.stat().st_size > 50_000_000:
        raise ValueError("工程文件超过 50 MB。")
    body = src.read_bytes()
    data = project.checked(json.loads(body.decode("utf-8-sig")))
    rows = []
    for case in cases:
        try:
            result = _case(data, case, plan_path.parent)
        except (ValueError, ArithmeticError, OSError, TypeError) as exc:
            rows.append(
                dict(name=case["name"], kind=case["kind"], status="error", reason=str(exc), inputs=case)
            )
        else:
            rows.append(dict(name=case["name"], kind=case["kind"], status="ok", result=result, inputs=case))
    ok = all(r["status"] == "ok" for r in rows)
    payload = dict(
        format="pcs-engineering-results-v1",
        status="ok" if ok else "partial",
        topology=data["topology"],
        project_sha256=hashlib.sha256(body).hexdigest(),
        plan_sha256=hashlib.sha256(raw).hexdigest(),
        cases=rows,
    )
    try:
        project.write_json(output, payload, compact=True)
    except OSError as exc:
        if sys.stderr is not None:
            print(str(exc), file=sys.stderr)
        return 3
    return 0 if ok else 2
