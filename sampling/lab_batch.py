"""Reproducible PCS experiments shared by desktop, CLI and local MCP."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import sys
from pathlib import Path
import re
import numpy as np

from . import __version__, project, prototype, signal_catalog
from .lab import Lab, number

FORMAT = "pcs-lab-v1"
CODES = {"pass": 0, "fail": 4, "unrated": 5, "error": 2, "cancelled": 6}
LABEL = {
    "pass": "通过",
    "fail": "未通过",
    "unrated": "未判定",
    "error": "执行错误",
    "cancelled": "已停止",
}
CASE = {
    "name",
    "scenario",
    "duration_ms",
    "set",
    "events",
    "windows",
    "limits",
    "sweep",
    "minimize",
    "verify",
}


def ripple(row):
    """Return window ripple when explicitly measured, else mark the overview statistic."""
    bus = row.get("windows", {}).get("bus", {}).get("signals", {})
    if "bus_ripple_v" in bus:
        return bus["bus_ripple_v"].get("pp"), ""
    v = row.get("dsp", {}).get("bus_pp_v")
    return v, "*" if v is not None else ""


def title(key):
    known = {
        "dsp.measured_w": "周期有功 / W",
        "dsp.peak_bridge_a": "L1 电流峰值 / A",
        "bus.bus_v.mean": "母线均压 / V",
        "bus.cap_a.rms": "电容电流有效值 / A",
        "bus.bus_ripple_v.pp": "母线纹波 / Vpp",
        "timing.leak_to_block_us": "漏电至 DSP 封锁 / µs",
        "timing.leak_to_lock_us": "漏电至故障锁定 / µs",
        "timing.leak_to_disable_us": "漏电至使能撤销 / µs",
        "timing.leak_to_relay_us": "漏电至并网触点打开 / µs",
    }
    suffix = {
        "overlap_us": "桥臂驱动重叠 / µs",
        "any_drive_us": "任一管驱动有效 / µs",
        "max_imbalance_pct": "最大均流偏差 / %",
    }
    return known.get(key, suffix.get(key.split(".")[-1], key))


def digest(path):
    with path.open("rb") as f:
        h = sha256()
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def require(raw, fields, name):
    if not isinstance(raw, dict) or set(raw) - fields:
        raise ValueError(f"{name} 格式或字段无效。支持 {', '.join(sorted(fields))}。")
    return raw


def parse(path):
    path = Path(path)
    if path.stat().st_size > 2_000_000:
        raise ValueError("清单过大。")
    return loads(path.read_text(encoding="utf-8-sig"))


def loads(text):
    def pairs(seq):
        result = dict(seq)
        if len(result) != len(seq):
            raise ValueError("清单中有重复字段。")
        return result

    data = json.loads(text, object_pairs_hook=pairs)
    json.dumps(data, allow_nan=False)
    return data


def read_plan(path):
    raw = parse(path)
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("project"), str)
        or not raw["project"]
    ):
        raise ValueError("清单须指定 project 工程路径。")
    return project.read(Path(path).parent / raw["project"]), raw


def expand(plan):
    require(plan, {"format", "project", "cases"}, "清单")
    cases = plan.get("cases")
    if (
        plan.get("format") != FORMAT
        or not isinstance(cases, list)
        or not 1 <= len(cases) <= 48
    ):
        raise ValueError("需要 pcs-lab-v1 清单，包含 1 至 48 个工况。")
    rows = []
    for group, item in enumerate(cases):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ValueError("请填写试验名称。")
        require(item, CASE, "工况")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 100:
            raise ValueError("工况名称须为 1 至 100 个字符。")
        if not isinstance(item.get("set", {}), dict):
            raise ValueError("set 需要参数与数值的映射。")
        if "verify" in item:
            verify = require(
                item["verify"],
                {"name", "scenario", "duration_ms", "events", "windows", "limits"},
                "复验",
            )
            if (
                not isinstance(verify.get("name"), str)
                or not verify["name"].strip()
                or "scenario" not in verify
                or "minimize" not in item
            ):
                raise ValueError("复验须给出名称、工况和扫描的最小化目标。")
        if "sweep" not in item:
            if "minimize" in item:
                raise ValueError("minimize 需要指定扫描参数。")
            rows.append((group, item))
        else:
            sweep = item["sweep"]
            if not isinstance(sweep, dict) or len(sweep) != 1:
                raise ValueError("每组扫描请选择一个参数。")
            key, values = next(iter(sweep.items()))
            if (
                key in item.get("set", {})
                or not isinstance(values, list)
                or not 1 <= len(values) <= 48
            ):
                raise ValueError("扫描值须为 1 至 48 个数值，不能与 set 重复。")
            for value in values:
                number(value, key)
                row = {
                    **item,
                    "name": f"{name} · {key}={value}",
                    "set": {**item.get("set", {}), key: value},
                }
                del row["sweep"]
                row.pop("verify", None)
                rows.append((group, row))
                if "verify" in item:
                    rows.append(
                        (
                            group,
                            {
                                **verify,
                                "name": row["name"] + " · " + verify["name"],
                                "set": dict(row["set"]),
                            },
                        )
                    )
        if len(rows) > 48:
            raise ValueError("扫描展开后每批最多 48 项。")
    if len({r["name"] for _, r in rows}) != len(rows):
        raise ValueError("工况名称或扫描值重复。")
    return rows


def windows(case):
    wins = case.get("windows", {})
    if not isinstance(wins, dict) or len(wins) > 8:
        raise ValueError("windows 须为最多八个具名窗口。")
    for tag, w in wins.items():
        if not re.fullmatch("[a-zA-Z][a-zA-Z0-9_]{0,31}", tag) or tag in (
            "metrics",
            "dsp",
            "timing",
            "network",
        ):
            raise ValueError(
                "窗口名请用英文字母开头的简短标识，避开 metrics、dsp、timing、network。"
            )
        require(w, {"ms", "probes", "mode"}, "测量窗口")
        span = w.get("ms")
        if not isinstance(span, list) or len(span) != 2:
            raise ValueError("ms 应为 [起点, 终点]。")
        if not isinstance(w.get("probes"), list) or not 1 <= len(w["probes"]) <= 32:
            raise ValueError("probes 应为 1 至 32 项列表。")
    return wins


def limits(case):
    result = case.get("limits", {})
    if not isinstance(result, dict) or len(result) > 128:
        raise ValueError("limits 须为不多于 128 项的闭区间映射。")
    for key, pair in result.items():
        if not isinstance(pair, list) or len(pair) != 2 or pair == [None, None]:
            raise ValueError(f"{key} 界限应为 [下限, 上限]。单侧不限请填 null。")
        a, b = pair
        for v in pair:
            if v is not None:
                number(v, key)
        if None not in pair and a > b:
            raise ValueError(f"{key} 下限不能大于上限。")
    return result


def derived(cap):
    if cap.mode != "native":
        return {}
    tr = cap.trial
    y = {p.key: v for _, p, v in cap.traces}
    legs = int(tr.r["inputs"]["bdc_legs"])
    pairs = [(f"bdc{i}_gate", f"bdc{i}_low_gate") for i in range(1, legs + 1)]
    pairs.extend([("qh1_gate", "qh2_gate"), ("qh3_gate", "qh4_gate")])
    extra = {}
    if all(k in y for k in signal_catalog.DRIVE_PINS.values() if k in tr.signals):
        mask = np.logical_or.reduce(
            [v > 0.5 for k, v in y.items() if k.endswith("_gate")]
        )
        extra["any_drive_us"] = float(np.diff(cap.ticks)[mask[:-1]].sum() * 100)
    if all(a in y and b in y for a, b in pairs):
        mask = np.logical_or.reduce([(y[a] > 0.5) & (y[b] > 0.5) for a, b in pairs])
        extra["overlap_us"] = float(np.diff(cap.ticks)[mask[:-1]].sum() * 100)
    amps = [f"bdc{i}_a" for i in range(1, legs + 1)]
    if all(k in cap.values and "mean" in cap.values[k] for k in amps):
        means = np.array([cap.values[k]["mean"] for k in amps])
        center = means.mean()
        extra["max_imbalance_pct"] = (
            float(abs(means - center).max() * 100 / abs(center))
            if abs(center) > 1e-6
            else None
        )
    return extra


def timings(tr):
    metrics = tr.r["metrics"]
    block = tr.r["dsp"]["first_block_us"]
    start = next(
        (tick * 100 for tick, a in prototype.timeline(tr.cfg) if a == "leak_on"), None
    )
    t = {"block": block, "disable": None, "lock": None, "relay": None}
    for key, field in (
        ("disable", "gate_off_ms"),
        ("lock", "first_fault_ms"),
        ("relay", "relay_open_ms"),
    ):
        if metrics[field] is not None:
            t[key] = metrics[field] * 1000
    # A pre-existing or unrelated trip is not a successful leak response.
    if (
        start is None
        or block is None
        or block < start
        or metrics["reason"] != "辅核漏电保护"
    ):
        return {}
    return {
        "leak_to_" + k + "_us": round(v - start, 6)
        if v is not None and v >= start
        else None
        for k, v in t.items()
    }


def assess(case, tr, captures):
    r = tr.r
    available = {
        f"{group}.{k}": v
        for group, items in (
            ("metrics", r["metrics"]),
            ("dsp", r["dsp"]),
            ("timing", timings(tr)),
            ("network", r.get("network", {})),
        )
        for k, v in items.items()
    }
    for tag, c in captures.items():
        available.update({f"{tag}.{k}": v for k, v in c["derived"].items()})
        for key, m in c["signals"].items():
            for stat in ("high", "low", "rms", "mean", "pp", "hz", "on_us", "rises"):
                available[f"{tag}.{key}.{stat}"] = m.get(stat)
    for k in ("block", "lock", "disable", "relay"):
        available.setdefault(f"timing.leak_to_{k}_us", None)
    for k in (
        "measured_w",
        "bus_pp_v",
        "bus_mean_v",
        "line_rms_a",
        "bridge_rms_a",
        "cf_rms_a",
        "pf",
    ):
        available.setdefault("dsp." + k, None)

    def get(key):
        if not isinstance(key, str) or key not in available:
            raise ValueError(f"未知判据 {key}。窗口判据须使用已接入信号的标准键。")
        value = available[key]
        if value is not None:
            number(value, key)
        return value

    rules = []
    for key, (a, b) in limits(case).items():
        v = get(key)
        ok = v is not None and (a is None or v >= a) and (b is None or v <= b)
        rules.append(dict(key=key, low=a, high=b, value=v, passed=bool(ok)))
    score = None
    if "minimize" in case:
        score = get(case["minimize"])
        if score is None and r["accepted"] is True:
            raise ValueError("优化目标没有有效读数。")
    failures = [k for k, v in r["checks"].items() if not v]
    failures.extend(
        x["key"] + (" 无完整读数" if x["value"] is None else " 越界")
        for x in rules
        if not x["passed"]
    )
    verdict = (
        "fail"
        if failures or r["accepted"] is False
        else "pass"
        if r["accepted"] is True or rules
        else "unrated"
    )
    return dict(
        verdict=verdict, checks=r["checks"], rules=rules, failures=failures, score=score
    )


def experiment(data, case, folder, *, source=None, compiler=None):
    from .lab_report import preview

    wins = windows(case)
    limits(case)
    lab = Lab(data)
    for k, v in case.get("set", {}).items():
        if k == "trial.duration" and "duration_ms" in case:
            raise ValueError("时长重复设置。")
        lab.set(k, v)
    # An explicit scenario starts a fresh stimulus program unless events are supplied.
    scenario = case.get("scenario")
    for key in ("scenario", "duration_ms", "events"):
        if key in case and case[key] is None:
            raise ValueError(f"{key} 不能为 null。")
    events = case.get("events", [] if scenario is not None else None)
    lab.run(
        scenario,
        duration_ms=case.get("duration_ms"),
        events=events,
        source=source,
        compiler=compiler,
    )
    tr = lab.trial
    r = tr.r
    project.write(folder / "project.json", lab.data)
    project.write_json(folder / "run.json", r)
    project.write_json(folder / "catalog.json", lab.catalog(), compact=True)
    captures = {}
    charts = {}
    for n, (name, w) in enumerate(wins.items(), 1):
        keys = w["probes"]
        if keys == ["@gates"]:
            keys = [k for k in signal_catalog.DRIVE_PINS.values() if k in tr.signals]
        if keys == ["@phases"]:
            keys = [f"bdc{i}_a" for i in range(1, int(r["inputs"]["bdc_legs"]) + 1)]
        cap = lab.probe(*keys).capture(*w["ms"], mode=w.get("mode", "native"))
        fn = f"trace-{n:02}.csv"
        cap.export(folder / fn)
        captures[name] = dict(
            ms=w["ms"],
            mode=cap.mode,
            signals=cap.values,
            derived=derived(cap),
            file=fn,
            rows=len(cap.ticks),
        )
        charts[name] = preview(cap)
    outcome = assess(case, tr, captures)
    return dict(
        **outcome,
        windows=captures,
        metrics=r["metrics"],
        dsp=r["dsp"],
        **({"network_solver": r["network"]} if "network" in r else {}),
        timing=timings(tr),
        firmware=r["firmware"],
        network=r["power_network_sha256"],
        files={p.name: digest(p) for p in folder.iterdir() if p.is_file()},
    ), charts


def execute(data, plan, out, *, notify=None, stop=None, source=None, compiler=None):
    """Create a new evidence directory. User filenames and labels never form output paths."""
    from .lab_report import render

    rows = expand(plan)
    data = project.checked(deepcopy(data))
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    project.write(out / "base.json", data)
    replay = {**plan, "project": "base.json"}
    project.write_json(out / "plan.json", replay)
    if source is not None:
        if not isinstance(source, bytes) or not 0 < len(source) <= 512000:
            raise ValueError("固件须为至多 500 KiB 的可信 C 头文件。")
        (out / "pcs_sequence.h").write_bytes(source)
    summary = dict(
        format="pcs-lab-result-v1",
        version=__version__,
        project_sha256=digest(out / "base.json"),
        plan_sha256=digest(out / "plan.json"),
        custom_source=source is not None,
        total=len(rows),
        cases=[],
        best=[],
    )
    charts = []
    cancelled = False
    for index, (group, case) in enumerate(rows, 1):
        if stop and stop():
            cancelled = True
            break
        directory = f"case-{index:02}"
        folder = out / directory
        folder.mkdir()
        result = dict(name=case["name"], group=group, folder=directory, inputs=case)
        try:
            row, plots = experiment(
                data, case, folder, source=source, compiler=compiler
            )
            result.update(status="ok", **row)
        except (
            ValueError,
            ArithmeticError,
            TypeError,
            RuntimeError,
            TimeoutError,
        ) as exc:
            result.update(status="error", verdict="error", failures=[str(exc)])
            plots = {}
        summary["cases"].append(result)
        charts.append(plots)
        if notify:
            notify(result)
    for i, c in enumerate(plan["cases"]):
        if "minimize" in c:
            candidates = [r for r in summary["cases"] if r["group"] == i]
            if "verify" in c:
                candidates = [
                    trial
                    for trial, verify in zip(candidates[::2], candidates[1::2])
                    if verify["verdict"] == "pass"
                ]
            good = [
                r
                for r in candidates
                if r["verdict"] == "pass" and r["score"] is not None
            ]
            if (
                good
                and not cancelled
                and not any(
                    r["verdict"] == "error" for r in summary["cases"] if r["group"] == i
                )
            ):
                best = min(good, key=lambda r: r["score"])
                summary["best"].append(
                    dict(
                        name=best["name"],
                        folder=best["folder"],
                        objective=c["minimize"],
                        value=best["score"],
                        verified_by=c.get("verify", {}).get("name"),
                    )
                )
    summary["verdict"] = (
        "cancelled"
        if cancelled
        else next(
            k
            for k in ("error", "fail", "unrated", "pass")
            if any(r["verdict"] == k for r in summary["cases"])
        )
    )
    project.write_json(out / "result.json", summary)
    (out / "report.html").write_text(render(summary, charts), encoding="utf-8")
    return summary


def cli(plan, catalog, out, source=None, compiler=None):
    try:
        if out.exists():
            raise FileExistsError("输出目标已存在，请选择新路径。")
        if catalog:
            result = Lab.open(catalog).run().catalog()
            with out.open("x", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2, allow_nan=False)
            return 0
        data, raw = read_plan(plan)
        if source and source.stat().st_size > 512000:
            raise ValueError("自编固件超过 500 KiB。")
        summary = execute(
            data,
            raw,
            out,
            source=source.read_bytes() if source else None,
            compiler=compiler,
        )
        return CODES[summary["verdict"]]
    except (ArithmeticError, TypeError, ValueError, RuntimeError, OSError) as exc:
        if sys.stderr is not None:
            print(str(exc), file=sys.stderr)
        code = 3 if isinstance(exc, OSError) else 2
        if not catalog and not out.exists():
            try:
                out.mkdir(parents=True)
                project.write_json(
                    out / "result.json",
                    dict(format="pcs-lab-result-v1", verdict="error", reason=str(exc)),
                )
            except OSError:
                return 3
        return code
