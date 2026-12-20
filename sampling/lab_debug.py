"""Closed-loop, bounded PCS debugging. Only trusted firmware and numeric edits."""

from __future__ import annotations

from copy import deepcopy
import difflib
from pathlib import Path
import sys
import numpy as np

from . import (
    __version__,
    lab_batch as batch,
    lab_presets,
    native_controller as native,
    project,
    prototype,
)
from .lab import Lab
from . import dsp

KNOBS = ("bdc_comp", "inv_comp")
FORMAT = "pcs-debug-v1"


def knobs(settings):
    return (*KNOBS, "ron_comp") if settings.get("network_ns") else KNOBS


def demo():
    lab = Lab(project.fresh())
    lab.data["title"] = "6 kW PCS · 四相 BDC 欠压复现"
    lab.cfg.update(scenario="dsp_run", duration=2100, events=[])
    for key, value in lab_presets.example("stress")["cases"][-1]["set"].items():
        lab.set(key, value)
    lab.data["prototype"] = lab.cfg
    return lab.data


def from_case(path, index):
    """Only accept a numbered, finished batch case, never run foreign C files."""
    path = Path(path)
    result = batch.loads(path.read_text(encoding="utf-8-sig"))
    if (
        not isinstance(result, dict)
        or result.get("format") != "pcs-lab-result-v1"
        or result.get("custom_source") is not False
        or not 1 <= index <= len(result["cases"])
    ):
        raise ValueError("需要内置固件试验的 result.json 和有效的工况序号。")
    row = result["cases"][index - 1]
    p = (path.parent / f"case-{index:02d}" / "project.json").resolve()
    if (
        row["status"] != "ok"
        or not p.is_relative_to(path.parent.resolve())
        or batch.digest(p) != row["files"]["project.json"]
    ):
        raise ValueError("试验未完成或复测工程已更改。")
    return project.read(p), {
        k: row["inputs"][k] for k in ("limits", "windows") if k in row["inputs"]
    }


def regression(spec, original):
    """Lock targets before searching, including previously supplied acceptance rules."""
    case = lab_presets.steady()
    target = spec["power"]
    margin = max(abs(target) * 0.03, 50)
    case["duration_ms"] = spec["duration"]
    end = round(spec["duration"] - 2, 4)
    for w in ("bus", "legs"):
        case["windows"][w]["ms"] = [round(end - 1000 / spec["grid_hz"], 4), end]
    case["windows"]["drive"]["ms"] = [round(end - 0.2, 4), end]
    case["limits"].update(
        {
            "dsp.measured_w": [target - margin, target + margin],
            "bus.bus_v.mean": [spec["target"] * 0.98, spec["target"] * 1.02],
        }
    )
    cases = [case, lab_presets.leak()]
    for name, scenario in (
        ("辅核心跳丢失", "dsp_link"),
        ("主核看门狗", "dsp_watch"),
        ("光照阶跃与恢复", "dsp_shade"),
    ):
        cases.append(
            dict(
                name=name,
                scenario=scenario,
                duration_ms=3200 if scenario == "dsp_shade" else 2100,
            )
        )
    if original:
        cases.append(
            dict(
                name="原工况窗口与判据",
                scenario="dsp_run",
                duration_ms=spec["duration"],
                **original,
            )
        )
    if "closed_graph" in spec:
        for item in cases:
            item.setdefault("limits", {}).setdefault("network.kcl_peak_a", [0, 1e-5])
    return dict(format=batch.FORMAT, cases=cases)


def power_balance(a, spec, stop, ports=None):
    """Port powers are means over the interval ENDING at each 100 us frame."""
    n = round(10000 / spec["grid_hz"])
    start = stop - n
    if start < 0 or stop >= len(a):
        return None
    s = prototype.S
    sl = slice(start + 1, stop + 1)

    def mean(key):
        return float(np.mean(a[sl, s[key]]))

    signal = dsp.signal_map(a)
    inv = float(np.mean(signal["inv_dc_w"][2][sl]))
    solar = float(np.mean(signal["solar_dc_w"][2][sl]))
    if "closed_graph" in spec:
        from .network_bridge import MEASURED

        if ports is None:
            raise ValueError("网络闭环缺少母线电容内部电压。")
        before, after = map(float, ports[[start, stop], MEASURED.index("storage_v")])
    else:
        before, after = map(float, a[[start, stop], s["bus_v"]])
    stored = spec["capacitance"] * (after**2 - before**2) / 2
    net = mean("bdc_w") + solar - inv
    return dict(
        start_ms=start / 10,
        end_ms=stop / 10,
        start_v=before,
        end_v=after,
        delta_j=stored,
        cap_w=stored / (n * 0.0001),
        bdc_w=mean("bdc_w"),
        pv_w=solar,
        inv_w=inv,
        ports_w=net,
    )


def firmware(settings, out):
    src = (native.ASSETS / "pcs_sequence.h").read_bytes()
    edited = src
    for name in knobs(settings):
        line = f"#define {name.upper()}(io) "
        original = (line + f"((io)->{name})").encode()
        if edited.count(original) != 1:
            raise ValueError("内置 C 固件版本不匹配。")
        edited = edited.replace(original, (line + repr(float(settings[name]))).encode())
    diff = difflib.unified_diff(
        src.decode().splitlines(True),
        edited.decode().splitlines(True),
        fromfile="a/pcs_sequence.h",
        tofile="b/pcs_sequence.h",
    )
    (out / "pcs_sequence.h").write_bytes(edited)
    (out / "firmware.diff").write_bytes("".join(diff).encode())
    return edited


class Stopped(Exception):
    pass


class Session:
    def __init__(
        self, data, out, *, original=None, stop=None, notify=None, compiler=None
    ):
        self.lab = Lab(data)
        self.cfg = self.lab.cfg
        if self.cfg.get("firmware_sha256"):
            raise ValueError("自主调试仅处理内置双 DSP 固件，未载入自编 C。")
        if self.cfg["scenario"] != "dsp_run" or self.cfg["events"]:
            raise ValueError(
                "请选择双 DSP 并网跟踪且无手动事件的工程。保护注入工况只用于复验。"
            )
        if self.cfg["duration"] < 2100:
            raise ValueError("并网记录须至少 2100 ms，便于与故障注入复验核对。")
        self.lab.data["prototype"] = self.cfg
        self.out = Path(out)
        self.original = original
        self.stop = stop
        self.notify = notify
        self.compiler = compiler
        self.rows = []
        self.result = dict(
            format=FORMAT,
            version=__version__,
            verdict="fail",
            outcome="hold",
            steps=self.rows,
            checks=[],
            notes=[],
            rebuild={"state": "未执行"},
            recommendation=None,
        )
        self.params = self.cfg["dsp"]
        self.knobs = knobs(self.params)
        self.traces = {}
        self.history = {}

    def check(self):
        if self.stop and self.stop():
            raise Stopped()

    def emit(self, text, **kw):
        if self.notify:
            self.notify(dict(text=text, **kw))

    def note(self, text):
        self.result["notes"].append(text)
        self.emit(text)

    def experiment(self, role, title, why, **changes):
        self.check()
        allowed = (
            self.knobs
            if role == "candidate"
            else ("bdc_dead_ns", "inv_dead_ns", "bdc_comp")
            if role == "control"
            else ()
        )
        if set(changes) - set(allowed):
            raise ValueError("超出获准参数范围。")
        cfg = deepcopy(self.cfg)
        cfg["dsp"].update(changes)
        params = cfg["dsp"]
        self.emit(title + "   ·   " + why)
        trace = {} if params["network_ns"] else None
        a, r = prototype.simulate(self.lab.data, cfg, trace=trace)
        spec = r["inputs"]
        if not self.rows:
            self.spec = spec
            self.plan = regression(spec, self.original)
            project.write_json(self.out / "criteria.json", self.plan)
            self.result.update(
                target_w=spec["power"],
                target_v=spec["target"],
                phases=int(spec["bdc_legs"]),
                duration_ms=spec["duration"],
                gate_ns=params["gate_ns"],
                network=r["power_network_sha256"],
                host=r["firmware"],
            )
        elif role == "candidate":
            if r["power_network_sha256"] != self.result["network"] or {
                k: v for k, v in spec.items() if k not in self.knobs
            } != {k: v for k, v in self.spec.items() if k not in self.knobs}:
                raise ValueError("候选改变了规定以外的仿真输入。")
        m = r["metrics"]
        d = r["dsp"]
        power = d.get("measured_w")
        i = len(self.rows) + 1
        error = None if power is None else abs(power - spec["power"])
        ok = bool(
            r["accepted"]
            and m["first_fault_ms"] is None
            and error is not None
            and error <= max(50, 0.03 * abs(spec["power"]))
            and d.get("bus_mean_v") is not None
            and abs(d["bus_mean_v"] - spec["target"]) <= 0.02 * spec["target"]
        )
        row = dict(
            id=i,
            stage=role,
            title=title,
            why=why,
            params={k: params[k] for k in (*self.knobs, "bdc_dead_ns", "inv_dead_ns")},
            tracking_ok=ok,
            fault_ms=m["first_fault_ms"],
            reason=m["reason"],
            terminal=m["terminal"],
            measured_w=power,
            end_w=m["end_w"],
            error_w=error,
            mean_v=d.get("bus_mean_v"),
            pp_v=d.get("bus_pp_v"),
            peak_a=d["peak_bridge_a"],
            pf=d.get("pf"),
            failures=[k for k, v in r["checks"].items() if not v],
            file=f"trial-{i:02d}.json",
        )
        if not self.rows:
            self.anchor = (
                round(m["first_fault_ms"] * 10) - 1
                if m["first_fault_ms"] is not None
                else len(a) - 1
            )
        row["balance"] = power_balance(a, spec, self.anchor, (trace or {}).get("ports"))
        if "network" in r:
            row["network_solver"] = r["network"]
        project.write_json(self.out / row["file"], r)
        self.rows.append(row)
        s = prototype.S
        ports = dsp.signal_map(a)
        self.traces[i] = np.column_stack(
            (
                a[:, [s[k] for k in ("ms", "bus_v", "grid_w", "bdc_w")]],
                ports["solar_dc_w"][2],
                ports["inv_dc_w"][2],
            )
        )
        self.history[i] = cfg
        self.emit(title, row=row)
        return row

    def find(self, base):
        p = self.params
        if base["tracking_ok"]:
            self.note("原工程已满足闭环跟踪判据，继续检查开关波形和故障联锁。")
            return base
        if base["reason"] not in ("无", "母线欠压", "母线建立超时"):
            self.note(
                "首发故障为"
                + base["reason"]
                + "，超出控制补偿范围。请先核查联锁和故障前测点。"
            )
            return
        balance = base["balance"]
        if balance and base["reason"] == "母线欠压":
            self.note(
                f"首发故障前 {balance['start_ms']:g} 至 {balance['end_ms']:g} ms，母线电容储能变化 {balance['delta_j']:+.2f} J，平均充电功率 {balance['cap_w']:+.1f} W。"
            )
        # Counterfactual runs are diagnostic only and never enter the candidate pool.
        best = base
        adjust_dc = False
        if p["bdc_dead_ns"] and (
            base["fault_ms"] is not None
            or base["mean_v"] is None
            or abs(base["mean_v"] - self.spec["target"]) > 0.02 * self.spec["target"]
        ):
            dc = self.experiment(
                "control",
                "隔离 BDC 死区",
                "仅在对照组令 BDC 死区为零，观察母线能否建立并保持。",
                bdc_dead_ns=0,
            )
            if (
                dc["fault_ms"] is None
                and dc["mean_v"] is not None
                and abs(dc["mean_v"] - self.spec["target"])
                <= 0.02 * self.spec["target"]
            ):
                adjust_dc = True
                self.note(
                    f"去掉 BDC 死区后母线维持在 {dc['mean_v']:.2f} V。恢复原死区，用电池电流方向修正高侧占空比。"
                )
                for gain in (1.0, 0.75, 0.5, 1.25):
                    if gain == p["bdc_comp"]:
                        continue
                    trial = self.experiment(
                        "candidate",
                        "补偿 BDC",
                        "按死区占周期的比例做前馈，过零区用总电流平滑。",
                        bdc_comp=gain,
                    )
                    if (
                        trial["fault_ms"] is None
                        and trial["mean_v"] is not None
                        and abs(trial["mean_v"] - self.spec["target"])
                        <= 0.02 * self.spec["target"]
                    ):
                        best = trial
                        break
            else:
                self.note("单独移除 BDC 死区仍未恢复母线，证据不足以归因于 BDC。")
        if (
            "ron_comp" in self.knobs
            and p["ron_comp"] != 1
            and not best["tracking_ok"]
            and best["fault_ms"] is None
            and best["error_w"] is not None
        ):
            trial = self.experiment(
                "candidate",
                "补偿桥臂导通压降",
                "保持器件参数和死区，按桥臂导通路径估算前馈压降，复测周期有功。",
                bdc_comp=best["params"]["bdc_comp"],
                ron_comp=1.0,
            )
            if trial["tracking_ok"] and trial["error_w"] < best["error_w"]:
                self.note(
                    f"导通压降前馈使周期有功绝对偏差从 {best['error_w']:.2f} W 降至 {trial['error_w']:.2f} W。"
                )
                best = trial
        if not best["tracking_ok"] and p["inv_dead_ns"]:
            # This comparison must share the same DC correction as the most recent viable trial.
            dc_gain = best["params"]["bdc_comp"]
            self.check()
            ctrl = self.experiment(
                "control",
                "隔离逆变死区",
                "与上一可用工况比较，保留直流侧设置，仅令逆变死区为零。",
                inv_dead_ns=0,
                bdc_comp=dc_gain,
            )
            if (
                ctrl["fault_ms"] is None
                and ctrl["error_w"] is not None
                and (
                    best["fault_ms"] is not None
                    or best["error_w"] is None
                    or ctrl["error_w"] < best["error_w"]
                )
            ):
                self.note(
                    f"逆变对照的周期有功为 {ctrl['measured_w']:.1f} W。恢复原死区，依据 L1 采样电流修正调制量。"
                )
                prev = best
                gain = 3.0 if p["inv_comp"] != 3.0 else 2.5
                tested = {p["inv_comp"]}
                for _ in range(3):
                    if gain in tested:
                        break
                    tested.add(gain)
                    trial = self.experiment(
                        "candidate",
                        "补偿逆变" if len(tested) == 2 else "按功率偏差修正",
                        "按 HERIC 续流区间给出初值，再依照实测功率斜率修正系数。",
                        bdc_comp=dc_gain,
                        inv_comp=gain,
                    )
                    if trial["tracking_ok"]:
                        best = trial
                        break
                    if (
                        trial["fault_ms"] is not None
                        or trial["measured_w"] is None
                        or prev["measured_w"] is None
                    ):
                        break
                    delta = trial["measured_w"] - prev["measured_w"]
                    if abs(delta) < 5:
                        break
                    step = (
                        (self.spec["power"] - trial["measured_w"])
                        * (gain - prev["params"]["inv_comp"])
                        / delta
                    )
                    gain = round(
                        max(0.0, min(4.0, gain + max(-1.0, min(1.0, step)))), 3
                    )
                    prev = trial
            else:
                self.note("隔离逆变死区未改善跟踪，停止调整逆变系数。")
        if not best["tracking_ok"]:
            self.note(
                "没有得到稳定且满足功率误差要求的候选。请核查母线能量、限流、ADC 时序及电流环参数。"
            )
            return
        if adjust_dc and best["params"]["bdc_comp"] > 0:
            alt = self.experiment(
                "candidate",
                "减少补偿量",
                "将当前 BDC 补偿降至 75%，在合格候选中优先减小周期有功误差。",
                bdc_comp=round(best["params"]["bdc_comp"] * 0.75, 4),
                inv_comp=best["params"]["inv_comp"],
                **(
                    {"ron_comp": best["params"]["ron_comp"]}
                    if "ron_comp" in self.knobs
                    else {}
                ),
            )
            if alt["tracking_ok"] and alt["error_w"] < best["error_w"]:
                best = alt
        return best

    def verify(self, chosen):
        self.check()
        self.result["selected"] = chosen["id"]
        self.result["rebuild"] = {
            "state": "无需改动" if chosen["stage"] == "baseline" else "待复验"
        }
        cfg = self.history[chosen["id"]]
        data = {**self.lab.data, "prototype": cfg}
        changed = chosen["stage"] == "candidate"
        self.note(
            f"第 {chosen['id']} 轮进入独立复验。保持原功率目标、死区、传播延时及保护阈值。"
        )

        def record(r):
            row = dict(
                name=r["name"],
                verdict=r["verdict"],
                failures=r["failures"],
                timing=r.get("timing", {}),
                rules=r.get("rules", []),
            )
            self.result["checks"].append(row)
            self.emit(r["name"], test=row)

        summary = batch.execute(
            data, self.plan, self.out / "validation", stop=self.stop, notify=record
        )
        self.check()
        if summary["verdict"] != "pass":
            self.note("独立复验存在未通过项。保留证据，禁止生成推荐工程。")
            if summary["verdict"] == "error":
                self.result["verdict"] = "error"
            return
        if changed:
            src = firmware(cfg["dsp"], self.out)
            try:
                cc = native._compiler(self.compiler)
            except ValueError:
                if self.compiler:
                    raise
                self.result["rebuild"] = {"state": "未检测到编译器"}
                self.note(
                    "本机无 GCC 或 Clang。参数版已用内置 C 内核复验，导出的固定系数 C 副本未编译。"
                )
            else:
                self.result["rebuild"] = {"state": "编译或比对未完成"}
                self.emit("编译固件副本，使用原工程核对每一帧")
                expected, _ = prototype.simulate(data, cfg)
                actual, report = prototype.simulate(
                    self.lab.data, self.cfg, source=src, compiler=cc
                )
                project.write_json(self.out / "recompiled.json", report)
                same = bool(report["accepted"] and np.array_equal(expected, actual))
                self.result["rebuild"] = dict(
                    state="逐帧一致" if same else "存在差异",
                    compiler=cc.name,
                    frames=len(expected),
                    signals=expected.shape[1],
                    firmware=report["firmware"],
                )
                if not same:
                    self.note("固化系数 C 副本与参数版有差异，已拦截。")
                    return
            self.check()
            project.write(self.out / "recommended.json", data)
            self.result.update(
                recommendation={
                    f"dsp.{k}": cfg["dsp"][k]
                    for k in self.knobs
                    if cfg["dsp"][k] != self.params[k]
                },
                outcome="repaired",
                verdict="pass",
            )
            self.note("复验通过。建议仅应用列出的控制参数，原始工程保持不变。")
        else:
            self.result.update(outcome="healthy", verdict="pass")
            self.note("全部复验通过，保留现有参数。")

    def run(self):
        from .debug_report import render

        self.out.mkdir(parents=True, exist_ok=False)
        project.write(self.out / "base.json", self.lab.data)
        try:
            base = self.experiment(
                "baseline",
                "复现原工况",
                "使用原工程的并网指令和全套保护，记录首次故障及周期有功。",
            )
            candidate = self.find(base)
            if candidate:
                self.verify(candidate)
        except Stopped:
            self.result.update(outcome="cancelled", verdict="cancelled")
            self.note("已停止。仅保留已完成的试验。")
        except (
            ArithmeticError,
            TypeError,
            RuntimeError,
            ValueError,
            OSError,
            TimeoutError,
        ) as exc:
            self.result.update(outcome="error", verdict="error")
            self.note(str(exc))
        for i, a in self.traces.items():
            np.savetxt(
                self.out / f"trial-{i:02d}.csv",
                a,
                fmt="%.9g",
                delimiter=",",
                header="ms,bus_v,grid_w,bdc_w,solar_dc_w,inv_dc_w",
                comments="",
            )
        (self.out / "report.html").write_text(
            render(self.result, self.traces), encoding="utf-8"
        )
        self.result["files"] = {
            p.name: batch.digest(p) for p in self.out.iterdir() if p.is_file()
        }
        project.write_json(self.out / "result.json", self.result)
        return self.result


def execute(data, out, **options):
    return Session(data, out, **options).run()


def cli(path, out, index=None, compiler=None):
    try:
        data, original = (
            from_case(path, index) if index is not None else (project.read(path), None)
        )
        result = execute(data, out, original=original, compiler=compiler)
        return batch.CODES[result["verdict"]]
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
        if sys.stderr is not None:
            print(str(exc), file=sys.stderr)
        if not out.exists():
            out.mkdir(parents=True)
            project.write_json(
                out / "result.json",
                dict(format=FORMAT, verdict="error", reason=str(exc)),
            )
        return 3 if isinstance(exc, OSError) else 2
