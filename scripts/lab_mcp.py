"""Optional local stdio adapter. Fixed project, fixed installed EXE, no source execution."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime
from itertools import islice
import json
from pathlib import Path
import subprocess
import tempfile

from mcp.server.fastmcp import FastMCP

ROOT = Path(__file__).resolve().parents[1]


def make_server(app, project, output):
    server = FastMCP("PCS Lab")
    app, project, output = map(lambda p: Path(p).resolve(), (app, project, output))
    if not app.is_file() or not project.is_file():
        raise ValueError("找不到实验室或工程。")
    output.mkdir(parents=True, exist_ok=True)
    runs = {}
    catalog_cache = {}

    def invoke(*args):
        return subprocess.run(
            [str(app), *map(str, args)],
            cwd=app.parent,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=900,
        ).returncode

    def read(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def entry(run, case):
        if run not in runs or case < 1 or case > len(runs[run][1]["cases"]):
            raise ValueError("无此试验或工况。")
        return runs[run][1]["cases"][case - 1]

    @server.tool()
    def lab_catalog(query: str = "", offset: int = 0, limit: int = 25) -> dict:
        """Search actual PCS probes by name, key, alias or unit. Includes writable parameters, units, actions and scenarios."""
        stamp = project.stat().st_mtime_ns
        if stamp not in catalog_cache:
            with tempfile.TemporaryDirectory(dir=output) as tmp:
                path = Path(tmp) / "catalog.json"
                if invoke("--lab-catalog", project, "--lab-output", path) != 0:
                    raise ValueError(
                        "无法读取双 DSP 测点。请检查工程、拓扑和内置固件。"
                    )
                catalog_cache.clear()
                catalog_cache[stamp] = read(path)
        catalog = catalog_cache[stamp]

        def matches(k, v):
            return (
                query.casefold()
                in (k + " " + json.dumps(v, ensure_ascii=False)).casefold()
            )

        hits = [(k, v) for k, v in catalog["signals"].items() if matches(k, v)]
        offset = max(0, offset)
        return dict(
            project=project.name,
            total=len(hits),
            signals=dict(hits[offset : offset + max(1, min(60, limit))]),
            parameters={
                k: v for k, v in catalog["parameters"].items() if matches(k, v)
            },
            scenarios=catalog["scenarios"],
            actions=catalog["actions"],
        )

    @server.tool()
    def lab_run(cases: list[dict]) -> dict:
        """Run up to 48 isolated cases. Example [{"name":"grid","scenario":"dsp_run","duration_ms":2100,"set":{"dsp.kp":2.2},"windows":{"bus":{"ms":[1983.3,2003.3],"probes":["cap_a","bus_v"]}},"limits":{"bus.cap_a.rms":[0,20]}}]. Optional events [{ms,action}], sweep {parameter:[values]}, minimize metric key. Always inspect verdict separately from status."""
        payload = json.dumps(
            dict(format="pcs-lab-v1", project=str(project), cases=cases),
            ensure_ascii=False,
            allow_nan=False,
        )
        if len(payload.encode("utf8")) > 2_000_000:
            raise ValueError("清单过大。")
        folder = Path(
            tempfile.mkdtemp(
                prefix=datetime.now().strftime("%Y%m%d-%H%M%S-"), dir=output
            )
        )
        request = folder / "request.json"
        request.write_text(payload, encoding="utf8")
        result = folder / "lab"
        code = invoke("--lab-plan", request, "--lab-output", result)
        if not (result / "result.json").exists():
            raise ValueError(f"无法执行清单，退出码 {code}。")
        data = read(result / "result.json")
        if "cases" not in data:
            raise ValueError(data.get("reason", "无试验数据。"))
        runs[folder.name] = (result, data)
        return dict(
            run=folder.name,
            report=str(result / "report.html"),
            code=code,
            verdict=data["verdict"],
            best=data["best"],
            cases=[
                dict(
                    case=i,
                    name=r["name"],
                    verdict=r["verdict"],
                    failures=r["failures"],
                    score=r.get("score"),
                    timing=r.get("timing"),
                )
                for i, r in enumerate(data["cases"], 1)
            ],
        )

    @server.tool()
    def lab_result(run: str, case: int = 1) -> dict:
        """Get limits, failures, measurements, DSP metrics and timing for one case (one-based)."""
        return entry(run, case)

    @server.tool()
    def lab_trace(
        run: str, window: str, case: int = 1, offset: int = 0, count: int = 32
    ) -> dict:
        """Read a page of original simultaneous CSV values, up to 200 rows, zero-based offset. First column in ms."""
        row = entry(run, case)
        win = row.get("windows", {}).get(window)
        if not win:
            raise ValueError("窗口名无效。")
        folder = runs[run][0]
        path = (folder / row["folder"] / win["file"]).resolve()
        if not path.is_relative_to(folder):
            raise ValueError("测量记录不在当前批次。")
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            cols = next(reader)
            start = max(0, min(win["rows"], offset))
            rows = list(islice(reader, start, start + max(1, min(count, 200))))
        return dict(total=win["rows"], columns=cols, offset=start, rows=rows)

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--project", type=Path, default=ROOT / "示例/双DSP/01-6kW并网.json"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "output/AI试验")
    args = parser.parse_args()
    make_server(ROOT / "虚拟电力电子实验室.exe", args.project, args.output).run(
        transport="stdio"
    )
