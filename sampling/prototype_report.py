"""Offline record of a virtual PCS scenario, including the exact firmware inputs."""

import csv
import io
import json
import os
import tempfile
from pathlib import Path
from html import escape
from zipfile import ZipFile, ZIP_DEFLATED

import numpy as np

from . import __version__, dsp, native_controller, project, virtual_mcu
from .prototype import COLUMNS, FAULTS, LIMITS, SCENARIOS, STATES, ROUTE, FIELDS


def verdict(s):
    return {True: "符合场景预期", False: "需复核", None: "自由编排 · 观察记录"}[s["accepted"]]


def describe(r):
    cfg, rp, m = r["settings"], r["inputs"], r["metrics"]
    failed = [k for k, v in r["checks"].items() if not v]
    headline = SCENARIOS[cfg["scenario"]][0] + "　 /　" + verdict(r)
    rows = [
        headline,
        f"终态　{m['terminal']}　　首个故障　{m['reason']}",
        f"首次运行　{clock(m['run_ms'])}　　首次锁定　{clock(m['first_fault_ms'])}",
        f"首次并网使能撤销　{clock(m['gate_off_ms'])}　　并网触点首次断开　{clock(m['relay_open_ms'])}",
        f"预充峰值　{m['peak_pre_a']:.3f} A　　电阻累计脉冲能量　{m['energy_j']:.3f} J",
        f"母线最高　{m['peak_bus_v']:.2f} V　　窗口末端　{m['end_v']:.2f} V　　交流端　{m['end_w']:.1f} W",
        f"电池峰值　{m['peak_bat_a']:.3f} A　　母线储能（窗口末端）　{0.5 * rp['capacitance'] * m['end_v'] ** 2:.2f} J",
        "故障试验的通过表示观察到预期响应。待机或锁定不代表母线已经放空。",
    ]
    if "mcu" in r:
        s = r["mcu"]
        rows.append(
            f"虚拟 MCU　{s['frame_count']} 帧　　有效装载 {s['loads']} 次　　总电感电流峰值 {s['peak_current_a']:.3f} A"
        )
        if s["peak_current_a"] > rp["current_limit"]:
            rows.append(
                f"待复核　总电感电流峰值超过 {rp['current_limit']:g} A 指令限幅。场景判据只检查状态与功能，不代表应力通过。"
            )
        if s["comparator_us"] is not None:
            rows.append(f"电池比较器首次动作　{s['comparator_us'] / 1000:.6f} ms")
        if "firmware_sha256" in cfg:
            rows.append(
                "自编固件　复算时须打开 project.json，按 F5，进入「虚拟 MCU」手动选择已核对的 source/pcs_sequence.h。批处理不自动执行自编源码。"
            )
    if "dsp" in r:
        rows += dsp.describe(r)
    if r.get("power_network_sha256"):
        rows.append("主功率电路 SHA-256　" + r["power_network_sha256"])
    if failed:
        rows.append("待复核　" + "、".join(failed))
    return rows


def clock(t):
    return "—" if t is None else f"{t:.1f} ms"


def methods(r):
    p = r["inputs"]
    tau = (p["rpre"] * p["bleed"] / (p["rpre"] + p["bleed"])) * p["capacitance"]
    vinf = p["battery"] * p["bleed"] / (p["rpre"] + p["bleed"])
    return (
        [
            "一　从电池到母线",
            f"电池 {p['battery']:g} V，母线设定 {p['target']:g} V，C = {p['capacitance'] * 1e6:g} µF。预充只充到电池电压附近，由双向 DC/DC 继续升压。若带残压重启，单向预充支路不向电池倒灌。",
            f"预充导通后，τ = (Rpre ∥ Rbleed) C = {1000 * tau:.3f} ms，渐近电压 V∞ = {vinf:.3f} V。转接阈值为电池的 {p['pre_pct']:g}%，即 {p['pre_pct'] * p['battery'] / 100:.2f} V。",
            "以上为忽略 ESR 的预充参考值。网络闭环按 D_PRE 支路电流累计 i²R 热量，转接按 ADC 实际回读判断，超时含触点动作时间。"
            if "network" in r else
            "V(t) = V∞ + (V₀ − V∞) exp(−t/τ)。电阻热量对各段 i²R 精确积分。预充超时从命令发出开始计，包含触点动作时间。转接按 ADC 实际回读判断。",
            "二　运行与测量",
            f"额定电池端双向限流 {p['current_limit']:g} A。试验可把上限收紧到 25%。运行时母线回读小于 {p['target'] * 0.82:.2f} V（目标 82%）触发欠压。过压沿用 VBUS 上限 {p['overvolt']:g} V。",
            "交流端正功率为向电网送电，电池正电流为放电。网络解出母线各支路电流，电容储能 E = C × uC² / 2，uC 为扣除 ESR 压降后的内部电压。"
            if "network" in r else
            "交流端正功率为向电网送电，电池正电流为放电。母线储能按 E = CV²/2 更新，增量由 BDC、PV、逆变级和泄放功率共同决定。BDC 使用前馈与母线电压反馈，受电池电流上限约束。"
            + (
                "并网桥、分相电池桥与两路 Boost 按开关状态向同一母线交换能量。"
                if "dsp" in r
                else "交流及光伏功率分别采用 3 ms 与 5 ms 一阶响应。效率为恒定输入。"
            ),
            f"VBUS 灵敏度 {p['gain']:.6g} V/V，偏置 {p['offset']:.4f} V。F7 周期 {p['sample_us']:.3f} µs，锁存 {p['capture_us']:.3f} µs，就绪 {p['ready_us']:.3f} µs。模拟链按名义半功率点等效一阶，保留最近已完成的一次量化读数。未叠加器差和换路残差。",
            "三　命令、反馈与复位",
            "Kpre 为预充支路，Kbat 为电池主接触器，Kgrid 为并网继电器。自检核对触点、母线数据和 BMS 应答。并网前理想正交电网锁相误差须连续 60 ms 小于 0.035 rad。辅助电源以 3.10 V 释放复位，低于 2.85 V 复位。",
            f"故障锁定后恢复电池、辅助电源、BMS、电网、母线采样和断开反馈，撤除 Trip，母线低于过压门限且小于目标 107%。连续稳定 {p['recovery_ms']:g} ms 后先复位、后启动。故障原因保留首故障。电气状态在重新启动时不清零。",
            "四　适用边界",
            "双 DSP 逐开关仿真，整机波形每 0.1 ms 取样一次。将示波器调到 20 µs/div，可导出当前窗口的变步长记录。未模拟器件寄生、硬件指令或真实通信总线。"
            if "dsp" in r
            else LIMITS
            if "mcu" not in r
            else "本模式下电池桥按开关状态求解各相电流，整机记录间隔为 0.1 ms，整机 C 任务为 1 ms。上文的电流上限仅约束指令。PV 按比例投入，电网采用理想正交量，未计算开关应力与实际故障电流。结果仅用于仿真。",
        ]
        + virtual_mcu.notes(r)
        + dsp.notes(r)
    )


def _plot(a, col, title, unit, color):
    y = a[:, col]
    lo = min(0.0, float(y.min()))
    hi = max(1.0, float(y.max()))
    times = np.arange(len(y))
    bins = np.array_split(times, min(580, len(y)))
    pts = sorted(set([0, len(y) - 1] + [int(b[op(y[b])]) for b in bins for op in (np.argmin, np.argmax)]))
    path = " ".join(
        f"{72 + 873 * i / (len(y) - 1):.2f},{155 - 125 * (y[i] - lo) / (hi - lo):.2f}" for i in pts
    )
    grid = ""
    for i in range(6):
        x = 72 + i * 873 / 5
        grid += f'<path d="M{x} 30V155" stroke="#d6e0eb"/><text x="{x}" y="177" text-anchor="middle">{a[-1, 0] * i / 5:g}</text>'
    for i in range(3):
        z = 155 - i * 62.5
        grid += f'<path d="M72 {z}H945" stroke="#d6e0eb"/><text x="66" y="{z + 5}" text-anchor="end">{lo + i * (hi - lo) / 2:.2f}</text>'
    return f'<svg viewBox="0 0 980 189" role="img" aria-label="{title}"><text x="8" y="18">{title} / {unit}</text>{grid}<polyline points="{path}" stroke="{color}" stroke-width="2" fill="none"/><text x="959" y="177">ms</text></svg>'


def html(a, r, title):
    head = escape(title)
    lines = describe(r)
    charts = "".join(
        _plot(a, *args)
        for args in [
            (4, "母线电压", "V", "#1666b6"),
            (7, "预充电流", "A", "#a06116"),
            (10, "并网有功", "W", "#087b72"),
        ]
    )
    if "dsp" in r:
        for key in ("bridge_a", "cf_a", "grid_a", "lcl_v", "cf_v", "grid_inst_w", "pv1_input_v", "pv1_a", "pv2_a", "leak_ma", "rx_age", "watch0", "watch1"):
            label, unit = dsp.CHANNELS[key]
            charts += _plot(a, len(COLUMNS) + list(dsp.CHANNELS).index(key), label, unit or "数值", "#087b72")
    info = "".join(f"<p>{escape(t)}</p>" for t in lines[1:])
    checks = "".join(f"<li>{'符合' if ok else '复核'}　{escape(key)}</li>" for key, ok in r["checks"].items())
    rows = ""
    for e in r["events"]:
        point = a[e["tick"]]
        rows += f"<tr><td>{e['ms']:.1f}</td><td>{e['kind']}</td><td>{escape(e['text'])}</td><td>{point[4]:.2f}</td><td>{point[10]:.1f}</td></tr>"
    notes = "".join(
        f"<{('h3' if len(t) < 18 else 'p')}>{escape(t)}</{('h3' if len(t) < 18 else 'p')}>"
        for t in methods(r)
    )
    inputs = "".join(
        f"<tr><td>{name}</td><td>{r['settings'][k]:g} {u}</td></tr>" for k, (name, u, *_) in FIELDS.items()
    )
    if "dsp" in r:
        inputs += "".join(
            f"<tr><td>{f[0]}</td><td>{r['settings']['dsp'][k]:g} {f[1]}</td></tr>"
            for k, f in dsp.FIELDS.items()
        )
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{head} · 虚拟样机记录</title><style>body{{max-width:980px;margin:30px auto;padding:0 4%;font:17px/1.65 Cambria,SimSun,serif;color:#19334f}}
    h1,h2,h3,nav,th,svg,b{{font-family:'Microsoft YaHei',sans-serif}}h1{{padding-top:18px;border-top:5px solid #155993}}h2{{margin-top:1.5em;border-bottom:1px solid #bfd1df}}p{{margin:.4em 0}}b,a{{color:#086e6a}}svg{{display:block;margin:12px 0;width:100%;font-size:14px;fill:#284562}}
    table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #d3e1ed;text-align:left;padding:6px}}th{{background:#eaf3fc;position:sticky;top:0}}@media print{{tr,svg{{break-inside:avoid}}@page{{size:A4;@bottom-center{{content:counter(page)}}}}}}</style>
    <h1>PCS 虚拟样机试验记录</h1><p>{head}　 /　 工作台 v{__version__}　 /　 {"双 DSP 逐开关仿真" if "dsp" in r else "电池桥逐开关仿真" if "mcu" in r else "状态时序校验"}</p>
    <nav><a href="#trace">波形</a>　<a href="#log">事件</a>　<a href="#spec">参数</a>　<a href="#calc">计算方法</a></nav>
    <h2>{escape(lines[0])}</h2>{info}<ul>{checks}</ul><h2 id="trace">1　共用时间轴</h2>{charts}
    <h2 id="log">2　操作、状态与触点</h2><table><thead><tr><th>时刻 / ms</th><th>类别</th><th>事件</th><th>母线 / V</th><th>有功 / W</th></tr></thead><tbody>{rows}</tbody></table>
    <h2 id="spec">3　试验参数</h2><table>{inputs}</table><h2 id="calc">4　计算方法与边界</h2>{notes}</html>"""


def write(path, data, a, r, *, frames=None, source=None, aux=None, ports=None):
    cfg = r["settings"]
    if native_controller.plant_digest(source) != r["firmware"]:
        raise ValueError("记录与当前固件不一致。")
    if "mcu" in r and (frames is None or len(frames) != r["mcu"]["frame_count"]):
        raise ValueError("缺少与本次试验一致的 MCU 帧。")
    if "dsp" in r and (aux is None or len(aux) != r["mcu"]["aux_count"]):
        raise ValueError("缺少与本次试验一致的辅核帧。")
    snap = project.checked({**data, ROUTE: cfg})
    plan = dict(
        format="pcs-engineering-study-v1",
        project="project.json",
        cases=[dict(name=SCENARIOS[cfg["scenario"]][0], kind="prototype", settings=cfg)],
    )
    dest = Path(path)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "record.zip"
        with ZipFile(stage, "w", ZIP_DEFLATED, compresslevel=4) as z:
            for name, doc in (("project", snap), ("summary", r), ("plan", plan)):
                z.writestr(name + ".json", json.dumps(doc, ensure_ascii=False, allow_nan=False, indent=2))
            z.writestr("虚拟样机试验记录.html", html(a, r, data["title"]))
            for name in native_controller.PLANT_FILES:
                if name == "pcs_sequence.h" and source is not None:
                    z.writestr("source/" + name, source)
                else:
                    z.write(native_controller.ASSETS / name, "source/" + name)
            if frames is not None:
                with z.open("mcu_frames.csv", "w") as f:
                    np.savetxt(
                        f,
                        frames,
                        fmt="%.14g",
                        delimiter=",",
                        comments="",
                        header=",".join(virtual_mcu.columns(r["inputs"])),
                    )
                z.writestr(
                    "mcu_status.json", json.dumps(dict(enumerate(virtual_mcu.STATUS)), ensure_ascii=False)
                )
            if "dsp" in r:
                with z.open("aux_frames.csv", "w") as f:
                    np.savetxt(
                        f, aux, fmt="%.14g", delimiter=",", comments="", header=",".join(dsp.AUX_FRAME)
                    )
                # Keep grid_v for the existing RMS input column.
                extra_channels = {("grid_inst_v" if k == "grid_v" else k): v for k, v in dsp.CHANNELS.items()}
                z.writestr("dsp_channels.json", json.dumps(extra_channels, ensure_ascii=False, indent=2))
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(("时刻 / ms", "类别", "事件"))
            writer.writerows((e["ms"], e["kind"], e["text"]) for e in r["events"])
            z.writestr("events.csv", buf.getvalue().encode("utf-8-sig"))
            z.writestr(
                "channels.json",
                json.dumps(
                    dict(
                        states=STATES,
                        reason=FAULTS,
                        contacts_and_command=["Kpre", "Kbat", "Kgrid"],
                        sampled_contacts=["Kpre", "Kbat", "Kgrid"],
                        requests=["启动请求", "停机请求", "复位请求"],
                        pin_v="当下调理模型输出，V，包含滤波。ADC 码为已完成的转换。",
                        sample_age_us="当前码对应锁存时刻距当前的微秒数。-1 表示未就绪。",
                        active_cmp="电池桥生效的比较值，-1 表示封锁或快速模型。",
                        dc_request="C 电池桥使能命令，硬件联锁前",
                        ac_request="C 并网桥使能命令，硬件联锁前",
                        io=[
                            "电池",
                            "复位释放",
                            "BMS",
                            "电网",
                            "Trip",
                            "VBUS 有效",
                            "BDC 使能",
                            "并网使能",
                            "电池限流",
                        ],
                        packing="位标志，按最低位到最高位排列",
                    ),
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            if ports is not None:
                from .network_bridge import MEASURED
                with z.open("network_ports.csv", "w") as f:
                    np.savetxt(f, np.column_stack((a[:, 0], ports)), fmt="%.15g", delimiter=",",
                               comments="", header=",".join((COLUMNS[0], *MEASURED)))
            with z.open("waveforms.csv", "w") as f:
                extra = tuple(extra_channels) if "dsp" in r else ()
                np.savetxt(f, a, fmt="%.12g", delimiter=",", comments="", header=",".join(COLUMNS + extra))
        os.replace(stage, dest)
