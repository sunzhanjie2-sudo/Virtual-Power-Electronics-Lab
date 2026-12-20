"""Self-contained network experiment and peak-preserving plot helpers."""

from html import escape
import numpy as np

from .network import UNITS

COLORS = (
    "#ffd460",
    "#43dbeb",
    "#ff93bd",
    "#81edaf",
    "#b0a0ff",
    "#ffa26c",
    "#8eb7ff",
    "#dce57d",
)


def reduce_trace(y, width):
    n = len(y)
    if n <= 2 * width:
        return np.arange(n)
    step = int(np.ceil(n / width))
    size = (n // step) * step
    blocks = y[:size].reshape(-1, step)
    start = np.arange(0, size, step)
    return np.unique(
        np.r_[0, start + blocks.argmin(1), start + blocks.argmax(1), size:n, n - 1]
    )


def render(record, summary):
    e = summary["energy"]
    m = record.model

    def table(headers, rows):
        def row(values, tag):
            return (
                "<tr>"
                + "".join(f"<{tag}>{escape(str(x))}</{tag}>" for x in values)
                + "</tr>"
            )

        return (
            '<div class="box"><table>'
            + row(headers, "th")
            + "".join(row(r, "td") for r in rows)
            + "</table></div>"
        )

    def f(x):
        return f"{x:.7g}"

    title = escape(m.title)
    parts = [
        f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · 开关网络</title>
<style>
body{{background:#eef3f8;color:#192f46;font:16px/1.6 'Segoe UI','Microsoft YaHei',sans-serif;font-variant-numeric:tabular-nums;margin:0}}
main{{max-width:1100px;margin:auto;padding:18px}}header,section{{background:white;padding:20px 30px;margin:16px 0;border-radius:12px}}header{{background:#112b46;color:white}} h1,h2{{margin:8px 0}}h1{{font-size:29px}}h2{{font-size:20px}}small{{color:#526b83}}header small{{color:#83e5d6}}nav a{{margin-right:18px;color:#125eb5}}
.box{{overflow:auto}}table{{width:100%;border-collapse:collapse;white-space:nowrap;text-align:right;font-size:14px}}th{{color:#32516e;background:#eaf3fc}}td,th{{padding:8px;border-bottom:1px solid #dce6ee}}td:first-child,th:first-child{{text-align:left}}.screen{{background:#0b192b;padding:14px 20px;color:#a6c1db;border-radius:7px}}
.trace{{display:grid;grid-template-columns:185px 1fr 110px;align-items:center;font:14px/1.5 Consolas,monospace;overflow-wrap:anywhere;border-bottom:1px solid #284059}}svg{{width:100%;height:104px;background:linear-gradient(90deg,#243a5011 99%,#223952 99%) 0 0/10% 100%}}.right{{text-align:right}}.warn{{color:#b64220}}.time{{margin-left:185px;margin-right:110px;display:flex;justify-content:space-between;font-size:13px}}
@media print{{body{{background:white}}section{{padding:8px;break-inside:avoid}}header,.screen{{print-color-adjust:exact}}}}
</style><main><header><small>虚拟电力电子实验室　 / 　通用开关网络　 · 　v{escape(summary["version"])}</small>
<h1>{title}</h1> {len(m.parts)} 个器件　·　{len(m.nodes) - 1} 个非参考节点　·　{len(m.drivers)} 组载波　·　{m.stop:g} µs　·　最大步长 {m.step:g} ns
</header><nav><a href="network.json">网络与激励</a><a href="trace.csv">波形 CSV</a><a href="result.json">数值记录</a><a href="#net">器件与接线</a></nav>
<section><h2>01　求解记录</h2><p>C99 内核输出 {summary["rows"]:,} 行，包含 {summary["changes"]} 组门极状态变化。最大节点电流残差 {summary["kcl_peak_a"]:.3g} A，步长回退 {summary["retries"]} 次，换流点等效微步 {summary["edge_regularizations"]} 次。</p>"""
    ]
    if summary["custom_controller"]:
        parts.append(
            '<p>使用本次指定的 <a href="network_control.h">自编 C 控制器</a>，复测须显式指定同一文件。</p>'
        )
    parts.append(
        table(
            [
                "源净供能 / J",
                "元件耗散 / J",
                "储能变化 / J",
                "能量差 / J",
                "相对残差 / %",
            ],
            [
                [
                    f(e[k])
                    for k in (
                        "sources_j",
                        "dissipation_j",
                        "stored_change_j",
                        "residual_j",
                        "relative_pct",
                    )
                ]
            ],
        )
    )
    if e["relative_pct"] > 1 or summary["kcl_peak_a"] > 1e-4:
        parts.append(
            '<p class="warn">数值残差较大。请缩小最大步长，并检查初值、开关时序和器件阻抗。</p>'
        )
    parts.append(
        '<p><small>能量差为电源净供能减去电阻与器件耗散、储能增量。分母取源绝对能量吞吐、耗散和储能变化绝对值中的最大值。全窗口按非等间隔时间积分。相同时刻的两行分别记录换流前后瞬时值。</small></p></section><section><h2>02　测点波形</h2><div class="screen">'
    )
    values = summary["measurements"]
    for i, (k, v) in enumerate(values.items()):
        y = record.signal(k)
        idx = reduce_trace(y, 1100)
        x = 1000 * record.t[idx] / m.stop
        yy = (
            95 - 90 * (y[idx] - v["low"]) / v["pp"]
            if v["pp"]
            else np.full(len(x), 50.0)
        )
        points = " ".join(f"{xx:.4f},{z:.3f}" for xx, z in zip(x, yy))
        parts.append(
            f'<div class="trace" style="color:{COLORS[i % 8]}"><div>{escape(k)}<br>{v["unit"]}</div><svg viewBox="0 0 1000 100" preserveAspectRatio="none"><polyline points="{points}" fill="none" stroke="currentColor" stroke-width="1.4" vector-effect="non-scaling-stroke"/></svg><div class="right">{v["high"]:.6g}<br>{v["low"]:.6g}</div></div>'
        )
    parts.append(
        f'<div class="time"><span>0</span><span>时间 / µs</span><span>{m.stop:g}</span></div></div>'
    )
    parts.append(
        table(
            ["测点", "单位", "最小", "最大", "峰峰值", "均值", "有效值"],
            [
                [k, r["unit"], *[f(r[a]) for a in ("low", "high", "pp", "mean", "rms")]]
                for k, r in values.items()
            ],
        )
    )
    if "last_cycle" in summary:
        last = summary["last_cycle"]
        parts.append(
            f"<h2>末周期读数</h2><p>取第一组载波 {last['carrier']} 的一个周期，区间 {last['begin_us']:.8g} 至 {last['end_us']:.8g} µs。多频系统各支路共用此窗口，需另行判断是否达到稳态。</p>"
        )
        parts.append(
            table(
                ["测点", "单位", "峰峰值", "均值", "有效值"],
                [
                    [k, r["unit"], *[f(r[t]) for t in ("pp", "mean", "rms")]]
                    for k, r in last["measurements"].items()
                ],
            )
        )
    if "refined" in summary:
        fine = summary["refined"]
        parts.append(
            f"<h2>步长收敛检查</h2><p>最大步长改为 {fine['step_ns']:g} ns，表中为细步长值减原值，单位与原测点一致。细步长能量相对残差为 {fine['energy']['relative_pct']:.5g}%。</p>"
        )
        parts.append(
            table(
                ["测点", "Δ 均值", "Δ 有效值", "Δ 峰峰值", "Δ 终值"],
                [
                    [k, *[f(v[a]) for a in ("mean", "rms", "pp", "last")]]
                    for k, v in fine["delta"].items()
                ],
            )
        )
    parts.append('</section><section id="net"><h2>03　器件、接线与初值</h2>')
    parts.append(
        table(
            ["位号", "类型", "端子顺序", "参数 / SI", "串联电阻 / Ω", "初值 / A 或 V"],
            [
                [
                    r,
                    p["kind"],
                    " → ".join(p["nodes"]),
                    f(p["value"]) + " " + UNITS[p["kind"]],
                    f(p.get("series_ohm", 0)) if p["kind"] in ("ind", "cap") else "—",
                    f(p.get("ic", 0)) if p["kind"] in ("ind", "cap") else "—",
                ]
                for r, p in m.parts.items()
            ],
        )
    )
    if m.drivers:
        parts.append(
            table(
                [
                    "高 / 低 / 零",
                    "频率 / Hz",
                    "载波初相 / °",
                    "死区 / ns",
                    "基值",
                    "调制深度",
                    "反馈",
                ],
                [
                    [
                        " / ".join(d.get(k, "—") for k in ("high", "low", "zero")),
                        d["hz"],
                        d.get("carrier_deg", 0),
                        d.get("dead_ns", 0),
                        f(d.get("duty", 0)),
                        f(d.get("depth", 0)),
                        d.get("feedback", {}).get("probe", "开环"),
                    ]
                    for d in m.drivers
                ],
            )
        )
    parts.append(
        "<p>支路电流由首端流向末端为正。MOS 与 IGBT 中间引脚是门极。电感初值为电流，电容初值为去掉 ESR 后的电压。网络采用分段线性器件、变步长二阶后向差分及事件重启，忽略寄生耦合、反向恢复与开关过渡损耗。来自 PCS 工程的网络采用预置工作点和独立激励，未接入整机启停、继电器或双 DSP 保护时序。</p></section></main></html>"
    )
    return "".join(parts)
