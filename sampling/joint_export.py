"""Reproducible, independent result packages for local review and batch replay."""

import hashlib
from base64 import b64encode
from html import escape
import io
import json
from pathlib import Path
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

from . import (
    controller_c99 as c99,
    digital_control as dc,
    frequency_response as fra,
    joint_sim as joint,
    lab_scope as scope,
)
from . import __version__


def measurement(trial):
    c = trial["curve"]
    points = [list(row) for row in zip(c["frequency_hz"], c["magnitude_db"], c["phase_deg"])]
    source = scope.fra_text(c).encode("utf8")
    cfg = dict(
        plane="iinv",
        provenance="simulation",
        meaning="loop",
        old_kind="snapshot",
        old_snapshot=fra.snapshot(trial["run"]),
        new_kind="relative",
        condition="F6 标称平均桥 · " + trial["label"],
    )
    return fra.normalize(
        dict(
            config=cfg,
            measurement=dict(
                name="F6 · " + trial["label"],
                format="闭环正交注入",
                points=points,
                sha256=hashlib.sha256(source).hexdigest(),
            ),
        )
    )


def fmt(number):
    return "待复核" if number is None else f"{number:.5g}"


def _chart(output):
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.font_manager import FontProperties

    trials = output["trials"]
    target = output["selected"] or (1 if output["mode"] == "fault" else 0)
    selected = trials[target]
    run = selected["run"]
    fig = Figure(figsize=(10, 3), dpi=135)
    FigureCanvasAgg(fig)
    font = FontProperties(family=["Microsoft YaHei", "SimHei", "DejaVu Sans"], size=9)
    left, right = fig.subplots(1, 2)
    wave = run["wave"]
    left.plot(wave["time_ms"], wave["bridge_a"], color="#1469bd", lw=1, label="桥侧电流")
    left.plot(wave["time_ms"], wave["reference_a"], color="#bb5615", lw=1, ls="--", label="给定")
    if selected["fault"]:
        start = output["settings"]["start_ms"]
        length = output["settings"]["length_us"] / 1000
        left.axvspan(start, start + length, color="#ffd4ab", alpha=0.55)
        left.set_xlim(max(0, start - 2), min(wave["time_ms"][-1], start + length + 3))
    left.set_ylabel("A", fontproperties=font)
    left.set_xlabel("时间 / ms", fontproperties=font)
    if selected["curve"]:
        for n in sorted({0, target}):
            curve = trials[n]["curve"]
            if curve:
                right.semilogx(
                    curve["frequency_hz"],
                    curve["magnitude_db"],
                    label=trials[n]["label"],
                    lw=1.5,
                    color="#00796b" if n else "#576c8a",
                )
        right.axhline(0, color="#bb5615", ls="--", lw=0.8)
        right.set_xlabel("频率 / Hz", fontproperties=font)
        right.set_ylabel("dB", fontproperties=font)
    else:
        right.plot(wave["time_ms"], wave["grid_a"], color="#00796b", lw=1, label="并网电流")
        right.set_xlabel("时间 / ms", fontproperties=font)
        right.set_ylabel("A", fontproperties=font)
    for ax in (left, right):
        ax.grid(color="#d4e1ec", lw=0.6)
        ax.tick_params(labelsize=8)
        ax.legend(loc="upper right", prop=font, ncol=2)
        ax.margins(x=0.02, y=0.20)
    fig.subplots_adjust(left=0.065, right=0.987, bottom=0.21, top=0.96, wspace=0.22)
    content = io.BytesIO()
    fig.canvas.print_png(content)
    image = b64encode(content.getvalue()).decode("ascii")
    caption = "小信号环路增益" if selected["curve"] else "并网电流"
    return f'<figure><img style="width:100%" alt="给定和反馈仿真对照" src="data:image/png;base64,{image}"><figcaption>图 1　{escape(selected["label"])}的桥侧电流与{caption}</figcaption></figure>'


def report(output, data):
    rows = []
    sections = []
    for n, t in enumerate(output["trials"], 1):
        name = escape(t["label"])
        if "error" in t:
            rows.append(f'<tr><td>{name}</td><td colspan="7">{escape(t["error"])}</td></tr>')
            continue
        r, c = t["run"], t["curve"]
        m, q = r["metrics"], r["quality"]
        status = "推荐" if n - 1 == output["selected"] else "满足" if t["accepted"] else "需复核"
        fc = joint.vf.crossing(c)
        vals = [
            m["grid_w"],
            r["probe"]["peak_a"],
            q["i_thd_pct"],
            fc,
            c.get("worst_pm_deg"),
            c.get("worst_gm_db"),
        ]
        rows.append(
            f'<tr><td><a href="#t{n}">{name}</a></td>'
            + "".join(f"<td>{fmt(x)}</td>" for x in vals)
            + f"<td>{status}</td></tr>"
        )
        checks = "".join(
            f"<li>{a['label']}　{fmt(a['value'])} {a['unit']}　要求 {a['op']} {fmt(a['limit'])} {a['unit']}</li>"
            for a in t["checks"]
            if not a["ok"]
        )
        notes = "".join(f"<li>{escape(x)}</li>" for x in r["notes"])
        i = r["info"]
        link = f' · <a href="{n}/loop.csv">扫频</a>' if c else ""
        sections.append(f"""<h2 id="t{n}">{n}　{name}</h2>
        <p>采样 {i["sample_hz"]:g} Sa/s　PWM {i["pwm_hz"]:g} Hz　{dc.ALGORITHMS[i["algorithm"]]}　带宽 {fmt(i["bandwidth_hz"])} Hz</p>
        <p>{m["samples"]} 次采样，{m["applied"]} 次装载，{m["late"]} 次错过首沿，{m["dropped"]} 次忙丢样，{m["limited"]} 次限幅。
        注入命中 {len(r["probe"]["hits_us"])} 次。跟踪误差 {fmt(m["tracking_rms_a"])} A RMS。</p>
        <ul>{checks}{notes}</ul><p><a href="{n}/capture.wfs">WFS 波形</a> · <a href="{n}/events.csv">时序</a> · <a href="{n}/adc.csv">采样</a>{link}</p>""")
    settings = output["settings"]
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>PCS 联合仿真记录</title>
    <style>body{{max-width:1000px;margin:3em auto;padding:0 4%;font:16px/1.8 SimSun,serif;color:#182f49}}
    h1,h2,th,b{{font-family:'Microsoft YaHei',sans-serif}}h1{{border-top:5px solid #155693;padding-top:18px}}
    h2{{border-bottom:1px solid #c7d9e9;font-size:21px;margin-top:1.8em}}a{{color:#135eaa}}table{{width:100%;border-collapse:collapse}}
    th,td{{padding:7px;border:1px solid #cadbe7;text-align:right}}th{{background:#e8f1fa}}td:first-child{{text-align:left}}
    p{{overflow-wrap:anywhere}}li{{color:#88421a}}figure{{margin:20px 0;text-align:center}}figcaption{{font-size:14px;color:#41566d}}@media print{{table,li,figure{{break-inside:avoid}}}}</style>
    <h1>PCS 联合仿真记录</h1><p>{escape(data["title"])}　/　v{__version__}　/　{joint.MODES[output["mode"]]}</p>
    <b>{escape(output["message"] or "按下表复核各工况。")}</b>
    <p>目标交越 {settings["target_hz"]:g} Hz。相位裕度至少 {settings["pm_deg"]:g}°，增益裕度至少 {settings["gm_db"]:g} dB。
    交流有功以向电网送电为正。故障时的裕度仍对应无故障小信号模型。</p>
    <table><tr><th>试验</th><th>P / W</th><th>L1 峰值 / A</th><th>THD / %</th><th>交越 / Hz</th><th>PM / °</th><th>GM / dB</th><th>试验约束</th></tr>
    {"".join(rows)}</table>{_chart(output)}{"".join(sections)}<h2>方法与复现</h2>{"".join("<p>" + s + "</p>" for s in joint.METHOD)}
    <p>解压后以 --run-study plan.json --study-output repeat.json 复验。<a href="summary.json">完整指标与参数</a></p>
    <p>规范化工程数据 SHA-256　{output["project_sha256"]}</p></html>"""


def write(path, data, output):
    from .project import checked

    data = checked(data)
    if joint.fingerprint(data) != output["project_sha256"]:
        raise ValueError("输入快照与运行记录不一致。")

    def body(obj):
        return json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2)

    mode = output["mode"]
    plan = dict(
        format="pcs-engineering-study-v1",
        project="project.json",
        cases=[dict(name=joint.MODES[mode], kind="joint", mode=mode, settings=output["settings"])],
    )
    path = Path(path)
    if path.suffix.lower() != ".zip":
        raise ValueError("请选择 ZIP 结果包。")
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        tmp = Path(folder) / "results.zip"
        with ZipFile(tmp, "w", ZIP_DEFLATED) as z:
            z.writestr("project.json", body(data))
            z.writestr("plan.json", body(plan))
            z.writestr("summary.json", body(joint.summary(output)))
            z.writestr("联合仿真记录.html", report(output, data))
            for n, t in enumerate(output["trials"], 1):
                if "error" in t:
                    continue
                r = t["run"]
                wave = io.BytesIO()
                scope.write_wfs(wave, scope.pcs_signals(r), t["label"])
                z.writestr(f"{n}/capture.wfs", wave.getvalue(), compress_type=0)
                info = r["info"]
                header = c99.settings_header(
                    info["algorithm"],
                    info["pr_sections"],
                    info["unstable_float32_orders"],
                    r["probe"]["coefficients"],
                )
                z.writestr(f"{n}/controller/pcs_settings.h", header)
                for file in ("pcs_current.c", "pcs_current.h"):
                    z.writestr(f"{n}/controller/{file}", (c99.ASSETS / file).read_bytes())
                z.writestr(
                    f"{n}/events.csv",
                    scope.csv_text(dc.EVENT_COLUMNS, [dc.event_row(e) for e in r["events"]]).encode(
                        "utf-8-sig"
                    ),
                )
                z.writestr(
                    f"{n}/adc.csv",
                    scope.csv_text(
                        ("time_ms", "actual_A", "analog_A", "pin_V", "hold_V", "adc_A", "code"),
                        r["probe"]["adc"],
                    ),
                )
                if t["curve"]:
                    z.writestr(f"{n}/loop.csv", scope.fra_text(t["curve"]))
        tmp.replace(path)
