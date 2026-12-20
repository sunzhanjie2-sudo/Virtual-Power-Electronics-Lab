"""Self-contained HTML lab report with event-aware waveform previews."""

from html import escape
import numpy as np
from .lab_batch import LABEL, ripple, title as metric_title


def fmt(v):
    return (
        "—"
        if v is None
        else f"{v:,.8g}"
        if isinstance(v, (int, float))
        else escape(str(v))
    )


def preview(cap):
    # Within each bucket keep extrema in time order. Never interpolate across invalid data.
    t = cap.ticks
    x = (t - t[0]) / (t[-1] - t[0]) * 1000
    rows = []
    for n, p, y in cap.traces:
        m = cap.values[p.key]
        if m.get("incomplete"):
            rows.append(f"<p>{escape(m['name'])} · 读数不完整，见 CSV</p>")
            continue
        use = np.arange(len(t))
        if len(t) > 1800:
            step = int(np.ceil(len(t) / 600))
            blocks = y[: len(y) // step * step].reshape(-1, step)
            offset = np.arange(len(blocks)) * step
            use = np.unique(
                np.r_[
                    0,
                    offset + blocks.argmin(1),
                    offset + blocks.argmax(1),
                    len(blocks) * step : len(t),
                    len(t) - 1,
                ]
            )
        span = np.ptp(y)
        u = (y[use] - y.min()) / span if span else np.full(len(use), 0.5)
        xy = zip(x[use], 58 - 52 * u)
        a, b = next(xy)
        path = f"M{a:.2f},{b:.2f}" + "".join(
            (f"H{a:.2f}V{b:.2f}" if m["stepped"] else f"L{a:.2f},{b:.2f}")
            for a, b in xy
        )
        color = ("#ffda58", "#42e1ec", "#ff88c5", "#8af0a7", "#b8a3ff", "#ffad73")[
            n % 6
        ]
        rows.append(f"""<div class="trace" style="color:{color}"><div>{escape(m["name"])}
        <small>{escape(p.key)} · {escape(m["unit"])}</small></div>
        <svg viewBox="0 0 1000 64" preserveAspectRatio="none"><path d="{path}" stroke="currentColor" fill="none" vector-effect="non-scaling-stroke" stroke-width="1.4"/></svg>
        <div>{fmt(m["high"])}<small>{fmt(m["low"])}</small></div></div>""")
    return '<div class="scope">' + "".join(rows) + "</div>"


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#eff3f8;color:#132b45;font:15px/1.6 'Segoe UI','Microsoft YaHei',sans-serif;font-variant-numeric:tabular-nums}
header{background:#10273f;color:white;border-top:5px solid #12bca2}main,header>div{max-width:1220px;padding:24px 4%;margin:auto}
h1,h2,h3,p{margin:8px 0}h1{letter-spacing:1px;font-size:28px}h2{font-size:21px}h3{font-size:16px;margin-top:20px}
small{display:block;opacity:.8}a{color:#105ab9;text-decoration:none}header a{color:#89eadd}article,section{background:white;border:1px solid #d6e2ee;padding:20px 24px;margin-bottom:20px;border-radius:9px;overflow:auto}
table{width:100%;border-collapse:collapse;font-size:14px;text-align:right}td,th{padding:8px 10px;border-bottom:1px solid #dfebf5;white-space:nowrap}
td:first-child,th:first-child{text-align:left}th{color:#49647b;background:#f1f6fb}tr:hover{background:#f6fafc}
b{padding:2px 7px;border-radius:4px;background:#fbebca;color:#834800}.pass{background:#dbf6ef;color:#006859}.fail,.error{color:#af2631;background:#ffebea}
nav{display:flex;gap:16px;flex-wrap:wrap}summary{cursor:pointer;font-weight:600;padding:11px 0}details{border-top:1px solid #e1ebf5;margin-top:14px}
.scope{background:#0b1828;color:white;padding:4px 12px;border-radius:6px}.trace{display:grid;grid-template-columns:19% 70% 11%;align-items:center;border-bottom:1px solid #243349;font-size:13px;overflow-wrap:anywhere}.trace div:last-child{text-align:right}
svg{width:100%;height:64px;background:repeating-linear-gradient(to right,#25374b 0 1px,transparent 1px 10%)}
code{color:#37536c;word-break:break-all}.dim{color:#566e84}.warn{border-left:3px solid #bf460e;padding:6px 12px;background:#fff7ed}
@media print{article{break-before:page}body{background:#fff;print-color-adjust:exact}summary,h3{break-after:avoid}.trace,tr{break-inside:avoid}}
"""


def badge(key):
    return f'<b class="{key}">{LABEL[key]}</b>'


def table(columns, rows):
    return (
        "<table><thead><tr>"
        + "".join(f"<th>{c}</th>" for c in columns)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in rows
        )
        + "</tbody></table>"
    )


def render(s, charts):
    cases = s["cases"]
    passed = sum(r["verdict"] == "pass" for r in cases)
    title = "双 DSP 自动化试验"
    body = [
        f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{title}</title><style>{STYLE}</style><body><header id="top"><div>虚拟电力电子实验室　/　v{s["version"]}　/　单相 HERIC
    <h1>{title}　{badge(s["verdict"])}</h1>
    <nav>计划 {s["total"]} 项　已执行 {len(cases)} 项　通过 {passed} 项
    <a href="plan.json">复测清单</a><a href="base.json">原始工程副本</a><a href="result.json">结果 JSON</a></nav></div></header><main><section><h2>01　验收结果</h2>"""
    ]
    rows = []
    for r in cases:
        d = r.get("dsp", {})
        m = r.get("metrics", {})
        vpp, star = ripple(r)
        rows.append(
            [
                f'<a href="#{r["folder"]}">{escape(r["name"])}</a>',
                badge(r["verdict"]),
                fmt(d.get("measured_w")),
                fmt(vpp) + star,
                fmt(m.get("first_fault_ms")),
                fmt(m.get("reason")),
            ]
        )
    body.append(
        table(
            [
                "工况",
                "判定",
                "周期有功 / W",
                "母线纹波 / Vpp",
                "首次故障 / ms",
                "故障原因",
            ],
            rows,
        )
    )
    for x in s["best"]:
        body.append(
            f'<p class="pass">合格候选中 {escape(metric_title(x["objective"]))} 最小的一项为 {escape(x["name"])}，读数 {fmt(x["value"])}。</p>'
        )
        if x.get("verified_by"):
            body.append(
                "<p>该候选同时通过独立复验 · " + escape(x["verified_by"]) + "</p>"
            )
    body.append(
        """<p class="dim">母线纹波取 bus 窗口扣除滑动均值后的峰峰值。带 * 时取最近有效运行周期的母线电压总览峰峰值，记录间隔 100 µs。表中周期量取内核最近的有效运行区间，故障后可能保留故障前的读数。下方测量按各自窗口独立计算。内置检查和清单限值均需满足，缺少判定依据时标为未判定。</p></section>"""
    )
    for i, (r, plots) in enumerate(zip(cases, charts), 2):
        folder = r["folder"]
        body.append(
            f'<article id="{folder}"><a href="#top" style="float:right">返回总表 ↑</a><h2>{i:02}　{escape(r["name"])}　{badge(r["verdict"])}</h2>'
        )
        if r["failures"]:
            body.append(
                '<p class="warn">'
                + " · ".join(escape(k) for k in r["failures"])
                + "</p>"
            )
        if r["status"] == "ok":
            inputs = r["inputs"]
            body.append(
                "<p><code>"
                + escape(
                    "   ·   ".join(
                        f"{k} = {v}" for k, v in inputs.get("set", {}).items()
                    )
                )
                + "</code></p>"
            )
            body.append(
                f'<nav><a href="{folder}/project.json">工况工程</a><a href="{folder}/run.json">事件与内置检查</a><a href="{folder}/catalog.json">测点目录</a></nav>'
            )
            m = r["metrics"]
            d = r["dsp"]
            if "network_solver" in r:
                n = r["network_solver"]
                body.append(
                    f"<p>双 DSP 网络闭环　最大步长 {n['max_step_ns']:g} ns　{n['steps']:,} 步　"
                    f"网络迭代 {n['iterations']:,} 次　节点电流最大残差 {n['kcl_peak_a']:.3g} A。"
                    "残差用于检查电流守恒。器件为分段模型，采样为一阶调理与定时锁存，漏电由外部注入。</p>"
                )
            body.append(
                "<h3>关键时刻 / ms</h3>"
                + table(
                    [
                        "进入运行",
                        "DSP 封锁",
                        "使能撤销",
                        "故障锁定",
                        "并网触点分断",
                        "终态",
                    ],
                    [
                        [
                            fmt(m["run_ms"]),
                            fmt(
                                d["first_block_us"] / 1000
                                if d["first_block_us"] is not None
                                else None
                            ),
                            fmt(m["gate_off_ms"]),
                            fmt(m["first_fault_ms"]),
                            fmt(m["relay_open_ms"]),
                            fmt(m["terminal"]),
                        ]
                    ],
                )
            )
            if r["rules"]:
                body.append(
                    "<h3>工程判据</h3>"
                    + table(
                        ["指标", "下限", "仿真值", "上限", "结论"],
                        [
                            [
                                f"{escape(metric_title(x['key']))}<small>{escape(x['key'])}</small>",
                                fmt(x["low"]),
                                fmt(x["value"]),
                                fmt(x["high"]),
                                badge("pass" if x["passed"] else "fail"),
                            ]
                            for x in r["rules"]
                        ],
                    )
                )
            for j, (key, w) in enumerate(r["windows"].items()):
                mode = "逐开关" if w["mode"] == "native" else "总览"
                body.append(f"""<details {"open" if not j else ""}><summary>{key}　{w["ms"][0]} 至 {w["ms"][1]} ms　·　{mode}　·　{w["rows"]:,} 点</summary>
                <a href="{folder}/{w["file"]}">原始 CSV ↓</a>　<span class="dim">各轨独立纵轴，右侧为最大、最小值。预览按时间顺序保留分段峰谷。</span>""")
                body.append(plots[key])
                body.append(
                    table(
                        ["测点", "单位", "均值", "有效值", "峰峰值", "记录"],
                        [
                            [
                                escape(k),
                                escape(x["unit"]),
                                fmt(x.get("mean")),
                                fmt(x.get("rms")),
                                fmt(x.get("pp")),
                                x["source"],
                            ]
                            for k, x in w["signals"].items()
                        ],
                    )
                )
                body.append(
                    "<p>"
                    + "　".join(f"{k} = {fmt(v)}" for k, v in w["derived"].items())
                    + "</p></details>"
                )
        body.append("</article>")
    body.append("""<section><h2>量值与适用范围</h2><p>逐开关记录按实际时间间隔积分。连续量按线性段，逻辑量和电容电流按阶梯保持。100us_hold 表示由整机记录保持，不能推断更细时序。总览下 Cdc 电流有效值取积分步平方积分。重叠时间只统计已选窗口内同一半桥上下管的逻辑重叠。分相不均衡取各相平均电流偏离各相均值的最大绝对值，除以均值绝对值。</p>
    <p>电容按理想等效容量，开关按逻辑驱动建模。未评估实际栅压、器件寄生或热应力。示例阈值只用于本次仿真。可用同版应用和本目录 plan.json 复测。自编固件须另行指定可信源码。</p></section></main></body></html>""")
    return "".join(body)
