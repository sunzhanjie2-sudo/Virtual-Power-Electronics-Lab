"""Offline evidence report from actual, time-aligned C simulator histories."""

from html import escape
import numpy as np

LABELS = {
    "healthy": "原工程通过",
    "repaired": "已找到通过复验的参数",
    "hold": "保留原工程，需复核",
    "error": "执行异常",
    "cancelled": "调试已停止",
}
STAGES = {"baseline": "原工程", "control": "对照", "candidate": "候选"}


def num(x, digits=2):
    return "—" if x is None else f"{x:,.{digits}f}"


def chart(traces, chosen, col, target, unit, fault):
    pairs = [(traces[1], "#cc6336")]
    if chosen and chosen != 1:
        pairs.append((traces[chosen], "#057e79"))
    duration = pairs[0][0][-1, 0]
    start = max(0, min((fault or duration) - 400, duration - 800))
    top = max([target, 0] + [a[:, col].max() for a, _ in pairs])
    low = min([target, 0] + [a[:, col].min() for a, _ in pairs])
    height = max(top - low, 1)

    def x(t):
        return 74 + 880 * (t - start) / (duration - start)

    def y(v):
        return 185 - 155 * (v - low) / height

    el = ['<svg viewBox="0 0 990 229" xmlns="http://www.w3.org/2000/svg" role="img">']
    for v in np.linspace(low, top, 5):
        el.append(
            f'<path stroke="#dce5ee" d="M74 {y(v)}H954"/><text x="65" y="{y(v) + 5}" text-anchor="end">{v:.0f}</text>'
        )
    for v in np.linspace(start, duration, 7):
        el.append(f'<text x="{x(v)}" y="211" text-anchor="middle">{v:.0f}</text>')
    el.append(
        f'<text x="21" y="16">{unit}</text><text x="948" y="227">ms</text><path d="M74 {y(target)}H954" stroke="#617da0" stroke-dasharray="5 6"/>'
    )
    for a, c in pairs:
        part = a[a[:, 0] >= start]
        # Preserve min/max in time order at each horizontal bin.
        groups = np.array_split(part, min(1100, len(part)))
        pts = []
        for g in groups:
            for j in sorted({g[:, col].argmin(), g[:, col].argmax()}):
                pts.append(f"{x(g[j, 0]):.2f},{y(g[j, col]):.2f}")
        el.append(
            f'<polyline fill="none" points="{" ".join(pts)}" stroke="{c}" stroke-width="1.7"/>'
        )
    if fault is not None and start <= fault <= duration:
        el.append(
            f'<path d="M{x(fault)} 22V185" stroke="#be4621" stroke-dasharray="3 4"/><text x="{min(x(fault) + 5, 813)}" y="15" fill="#ae442f">故障 {fault:g} ms</text>'
        )
    return "".join(el) + "</svg>"


def render(result, traces):
    steps = result["steps"]
    chosen = result.get("selected")
    title = LABELS[result["outcome"]]
    heading = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PCS 自主调试记录 · {title}</title>
<style>
*{{box-sizing:border-box}} body{{margin:0;background:#eef3f7;color:#182e45;font:16px/1.65 'Segoe UI','Microsoft YaHei',sans-serif;font-variant-numeric:tabular-nums}}
main{{max-width:1120px;margin:auto;padding:28px 24px}}section,header{{background:white;border-radius:14px;padding:24px 32px;margin-bottom:18px;box-shadow:0 2px 6px #1436570b}}
header{{background:#112b46;color:white}}header small{{color:#9ad8ee;letter-spacing:1px}} h1{{font-size:30px;margin:12px 0}}h2{{font-size:21px;margin:0 0 12px}}p{{margin:9px 0}}small,svg{{font-size:14px;color:#49647d;fill:#49647d}}svg{{width:100%}}
table{{border-collapse:collapse;width:100%;white-space:nowrap;font-size:15px}}th,td{{padding:10px 9px;border-bottom:1px solid #e7edf4;text-align:right}}th{{background:#eef4fb;color:#345474}}td:first-child,th:first-child{{text-align:left}}
.chosen{{background:#e3f7f0}}.ok{{color:#007468}}.bad{{color:#b64026}}.scroll{{overflow:auto}}a{{color:#125fb4;text-underline-offset:4px}} .metrics{{display:flex;flex-wrap:wrap;gap:20px 48px;margin:16px 0 0}}.metrics b{{display:block;font-size:24px;color:#88e3d0}}
@media print{{main{{padding:0}}body{{background:white}}header,section{{break-inside:avoid;box-shadow:none;border:1px solid #dbdfef}}header,.metrics b,header small{{color:#153655}}table{{font-size:12px}}td,th{{padding:5px}}.scroll{{overflow:visible}}}}
</style><main><header><small>虚拟电力电子实验室　 / 　PCS 自主调试　 · 　v{escape(result["version"])}</small><h1>{title}</h1>"""
    parts = [heading]
    if steps:
        first = steps[0]
        last = steps[chosen - 1] if chosen else first
        p = first["params"]
        parts.append(f"""<p>{result["phases"]} 相 BDC　 · 　{result["target_v"]:g} V 母线　 · 　目标 {result["target_w"]:g} W　 · 　BDC / 逆变死区 {p["bdc_dead_ns"]:g} / {p["inv_dead_ns"]:g} ns　 · 　驱动延时 {result["gate_ns"]:g} ns</p>
        <div class="metrics"><div>原工程末端功率<b>{num(first["end_w"])} W</b></div><div>{"第 " + str(chosen) + " 轮" if chosen else "原工程"}末端功率<b>{num(last["end_w"])} W</b></div><div>复验通过<b>{sum(c["verdict"] == "pass" for c in result["checks"])} / {len(result["checks"])}</b></div><div>固件副本<b>{escape(result["rebuild"]["state"])}</b></div></div>""")
    parts.append("</header><section><h2>01　诊断与处置</h2>")
    for s in result["notes"]:
        parts.append(f"<p>{escape(s)}</p>")
    if result["recommendation"]:
        parts.append(
            '<p class="ok"><b>建议变更　'
            + "　 · 　".join(
                f"{k}　{p[k[4:]]:g} → {v:g}"
                for k, v in result["recommendation"].items()
            )
            + "</b></p>"
        )
    links = [("base.json", "原工程"), ("result.json", "完整记录")]
    if steps:
        links.append(("criteria.json", "复验判据"))
    if result["checks"]:
        links.append(("validation/report.html", "复验波形与明细"))
    if result["recommendation"]:
        links.extend(
            [
                ("recommended.json", "推荐工程"),
                ("pcs_sequence.h", "C 固件副本"),
                ("firmware.diff", "差异"),
            ]
        )
    parts.append(
        "<p>"
        + "　".join(f'<a href="{href}">{text}</a>' for href, text in links)
        + "</p></section>"
    )
    if steps:
        parts.append(
            '<section><h2>02　同一时刻的母线电压与并网有功</h2><p><b style="color:#bf5328">━ 原工程</b>'
        )
        if chosen and chosen != 1:
            parts.append(f'　<b class="ok">━ 第 {chosen} 轮</b>')
        parts.append("　┄ 目标值　 · 　100 µs 记录间隔</p>")
        for col, target, unit in ((1, "target_v", "V"), (2, "target_w", "W")):
            parts.append(
                chart(traces, chosen, col, result[target], unit, first["fault_ms"])
            )
        parts.append(
            "<small>末端功率取记录终点。下表的周期有功取最后一个完整运行周期，可能早于故障。两者在停机时含义不同。</small></section>"
        )
        b = first.get("balance")
        if b:
            parts.append(
                f'<section><h2>母线功率核对　·　{b["start_ms"]:g} 至 {b["end_ms"]:g} ms</h2><div class="scroll"><table><tr><th>同一时间窗</th><th>BDC / W</th><th>光伏 / W</th><th>逆变取电 / W</th><th>端口净输入 / W</th><th>电容储能变化 / J</th></tr>'
            )
            for r in [first, last] if first != last else [first]:
                b = r["balance"]
                parts.append(
                    f"<tr><td>第 {r['id']} 轮</td>"
                    + "".join(
                        f"<td>{num(b[k])}</td>"
                        for k in ("bdc_w", "pv_w", "inv_w", "ports_w", "delta_j")
                    )
                    + "</tr>"
                )
            parts.append(
                "</table></div><small>端口净输入按 BDC ＋ 光伏 − 逆变取电计算。电容储能变化取 C × (V末² − V初²) / 2，包含泄放和预充支路影响。时间窗以首发故障前一帧为终点，无故障则取记录末端。</small></section>"
            )
        parts.append(
            '<section><h2>03　试验轨迹</h2><div class="scroll"><table><tr><th>轮次 / 目的</th><th>死区 / ns</th><th>补偿系数</th><th>均压 / V</th><th>周期有功 / W</th><th>结果</th><th>证据</th></tr>'
        )
        for r in steps:
            c = r["params"]
            i = r["id"]
            reason = (
                r["reason"]
                if r["fault_ms"] is not None
                else "跟踪达标"
                if r["tracking_ok"]
                else "跟踪偏差"
            )
            parts.append(
                f"""<tr class="{"chosen" if i == chosen else ""}"><td>{i}　{escape(r["title"])}</td><td>{c["bdc_dead_ns"]:g} / {c["inv_dead_ns"]:g}</td><td>{c["bdc_comp"]:g} / {c["inv_comp"]:g} / {num(c.get("ron_comp"))}</td><td>{num(r["mean_v"])}</td><td>{num(r["measured_w"])}</td><td>{escape(reason)}</td><td><a href="{r["file"]}">事件</a>　<a href="trial-{i:02d}.csv">CSV</a></td></tr>"""
            )
        parts.append(
            "</table></div><p><small>死区按 BDC / 逆变排列。补偿系数依次为 BDC 与逆变死区补偿、桥臂压降前馈倍数。零死区对照只用于隔离变量，不能入选。绿色行是送交复验的工况。</small></p></section>"
        )
    if result["checks"]:
        parts.append("<section><h2>04　独立复验</h2>")
        for item in result["checks"]:
            ok = item["verdict"] == "pass"
            detail = "　".join(escape(t) for t in item["failures"])
            parts.append(
                f"""<p class="{"ok" if ok else "bad"}"><b>{"通过" if ok else "未通过"}　{escape(item["name"])}</b>　{detail}</p>"""
            )
        if result["rebuild"].get("frames"):
            v = result["rebuild"]
            parts.append(
                f"<p>使用 {escape(v['compiler'])} 编译固定系数 C 副本，按原工程输入对照参数版，共 {v['frames']:,} 帧、每帧 {v['signals']} 列。结果为{escape(v['state'])}。</p>"
            )
        parts.append("</section>")
    parts.append(
        "<section><h2>方法与边界</h2><p>控制器使用采样电流方向计算补偿。BDC 对高侧占空比减去 k × 死区时间 / PWM 周期 × 平滑方向，逆变侧向调制指令加上同类校正并受调制上限约束。两个 k 均为无量纲系数。网络闭环可补偿 MOSFET 导通电阻或 IGBT 与二极管的导通压降，储能变化取母线电容内部电压计算。</p><p>复验使用本实验室的示范限值，包括母线纹波 20 Vpp、电容电流 20 A RMS 和观测窗口内零驱动重叠。原批次判据另行保留。仅用于双 DSP 开关模型仿真，仍需结合器件和实测评估硬件。</p></section></main></html>"
    )
    return "".join(parts)
