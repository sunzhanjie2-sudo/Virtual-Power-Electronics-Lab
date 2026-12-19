"""Shared desktop and batch experiments. Only the F9 bandwidth is tunable."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import threading
from numpy.linalg import LinAlgError

from . import adc_scan, controller_sil as sil, digital_control as dc, virtual_fra as vf

ROUTE = "joint_sim"
TITLE = "联合仿真与整定"
MODES = {"run": "单次闭环", "fault": "故障对照", "tune": "自动整定", "matrix": "多工况复验"}
FAULTS = {"freeze": "ADC 保持上一码", "missing": "封锁 PWM 脉冲", "stall": "ISR 延时", "bias": "ADC 码偏移"}
MEMORY = {"mid": "前路量程中点", "low": "前路最低值", "high": "前路最高值", "ideal": "忽略换路残差"}
FIELDS = (
    ("shift_us", "整帧触发后移", "µs", 0.0, 0.0, 1e5),
    ("start_ms", "故障开始", "ms", 45.0, 0.0, 1e5),
    ("length_us", "故障持续", "µs", 200.0, 0.001, 1e6),
    ("stall_us", "额外执行时间", "µs", 160.0, 0.0, 1e5),
    ("bias_lsb", "附加偏移", "码", 100.0, -65535.0, 65535.0),
    ("target_hz", "目标交越", "Hz", 1000.0, 1.0, 1e6),
    ("pm_deg", "最小相位裕度", "°", 45.0, 0.0, 90.0),
    ("gm_db", "最小增益裕度", "dB", 6.0, 0.0, 60.0),
    ("thd_pct", "并网电流 THD 上限", "%", 5.0, 0.0, 1000.0),
    ("peak_a", "L1 峰值上限", "A", 55.0, 0.001, 1e6),
    ("error_pct", "有功偏差上限", "%", 5.0, 0.0, 1000.0),
    ("span_pct", "母线电压偏差", "%", 5.0, 0.1, 40.0),
    ("l_pct", "L1 电感偏差", "%", 10.0, 0.1, 40.0),
)
CHOICES = {"fault": FAULTS, "memory": MEMORY}
METHOD = (
    "时域沿用 F12 内置 C 控制器、F9 电流环与 F7 时序。读取当前 IINV 的增益、模拟滤波、量程与 ADC 位数。"
    "整帧后移仅作用于本试验，超过扫描周期会拒绝运行。",
    "换路采用 F7 周期静态系数 α。锁存值为当前引脚电压加 α 乘以前路与当前之差。前路按选定包络估计，"
    "复位模式取 0 V，单通道保留前一码。前路并未逐个动态求解。F7 的首样半码校核仍需单独复核。",
    "故障窗含起点、不含终点。卡码和偏移按采样时刻，延迟按进入 ISR 的时刻，封锁按载波起点。"
    "封锁令整个载波续流，影子寄存器照常更新。时域峰值覆盖六个工频周期，跟踪、THD 与有功取最后一周波。",
    "扫频在误差求和点注入正交小信号。按实际重复时序逐段传播 LCL、模拟前端、保持桥压与离散 PR 状态，"
    "解 x[q] = exp(jωq) x[0]，取基频反馈 Y 和误差 E 的比值 Y/E。异步时钟会产生边带，曲线只报告同频分量。"
    "ρ 是重复周期状态矩阵谱半径的 q 次方根，ρ ≥ 1 表示该线性模型不收敛。",
    "频域使用标称母线和平均桥，不含故障、随机抖动、死区、削顶和量化。开关模型下纳入导通电阻与网侧阻抗。"
    "时域用 C 重新求解。目标取最高频 0 dB 交越，检查所有观测交越的最小裕度。未测到交越需复核。",
    "仅搜索 F9 带宽。先筛选增益，再对入围参数独立复扫并重跑 C 闭环。固定 C 系数分别改变母线和 L1。候选须在标称和四个单项偏差下满足全部试验约束，"
    "基线已满足时还须更接近目标。试验阈值用于对照，不构成硬件保护或安规结论。",
)


def normalize(raw=None):
    raw = {} if raw is None else raw
    if not isinstance(raw, dict) or set(raw) - set(CHOICES) - {x[0] for x in FIELDS}:
        raise ValueError("联合仿真配置含有未知字段。")
    cfg = {}
    for k, opts in CHOICES.items():
        val = raw.get(k, next(iter(opts)))
        if not isinstance(val, str) or val not in opts:
            raise ValueError("请选择有效的故障和换路模型。")
        cfg[k] = val
    for k, name, unit, default, lo, hi in FIELDS:
        v = raw.get(k, default)
        try:
            if isinstance(v, bool) or not lo <= float(v) <= hi:
                raise ValueError
            cfg[k] = float(v)
        except (ValueError, TypeError, OverflowError):
            raise ValueError(f"{name}应为 {lo:g} 至 {hi:g} {unit}。") from None
    return cfg


def fingerprint(data):
    from .project import checked

    return hashlib.sha256(
        json.dumps(
            checked(data), ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


class Probe:
    def __init__(self, cfg, fault, hardware=None):
        self.hardware = hardware or {}
        self.cfg, self.fault = cfg, fault
        self.begin = round(cfg["start_ms"] * 1e9)
        self.end = self.begin + round(cfg["length_us"] * 1e6)
        self.hits, self.adc, self.blocks = [], [], []
        self.carriers = []
        self.peak, self.last = 0.0, None

    def hit(self, kind, tick):
        if self.fault == kind and self.begin <= tick < self.end:
            self.hits.append(tick)
            return True
        return False

    def stall(self, tick):
        return self.cfg["stall_us"] if self.hit("stall", tick) else 0.0

    def drive(self, tick, compare):
        value = compare
        if self.hit("missing", tick):
            self.blocks.append(tick)
            value = 0
        self.carriers.append((tick / dc.PS, compare, value))
        return value

    def configure(self, case, row, front, duration, switching):
        if self.fault and self.begin >= round(duration * dc.PS):
            raise ValueError(f"故障起点须早于 {duration * 1000:g} ms。")
        if self.fault == "missing" and not switching:
            raise ValueError("封锁脉冲需要在 F12 选择开关桥。")
        self.front = front
        self.ref = case["device"]["adc_ref_v"]
        group = case["groups"][row.lane]
        previous = group[row.rank - 2]
        key = self.cfg["memory"]
        memory = case["config"]["memory"]
        self.fraction = 0.0 if key == "ideal" else row.full_lsb / (1 << case["device"]["adc_bits"])
        lo, hi = previous.span if memory != "unknown" else (0.0, self.ref)
        lo, hi = [min(self.ref, max(0.0, x)) for x in (lo, hi)]
        self.previous_v = 0.0 if memory == "zero" else {"low": lo, "high": hi}.get(key, (lo + hi) / 2)
        self.single = previous is row and memory == "hold"
        self.meta = dict(
            hardware=self.hardware,
            fraction=self.fraction,
            previous=previous.code,
            previous_v=self.previous_v,
            full_lsb=row.full_lsb,
            adjacent_lsb=row.adjacent_lsb,
            memory=memory,
            single=self.single,
        )

    def acquire(self, event, pin, actual, analog):
        prior = self.last * self.front.lsb if self.single and self.last is not None else self.previous_v
        hold = pin + self.fraction * (prior - pin)
        code = self.front.code(hold)
        tick = event.capture
        if self.hit("bias", tick):
            code = self.front.code(hold + self.cfg["bias_lsb"] * self.front.lsb)
        if self.hit("freeze", tick):
            code = self.last if self.last is not None else 0
        self.last = code
        self.adc.append(
            (tick / 1e9, actual, analog, pin, hold, self.front.current(code * self.front.lsb), code)
        )
        return code

    def observe(self, tick, plant):
        self.peak = max(self.peak, abs(float(plant.state[0])), getattr(plant, "full_peak_a", 0.0))


def _checks(run, cfg, curve, reason):
    m, q = run["metrics"], run["quality"]
    error = abs(m["grid_w"] - m["target_w"]) / max(abs(m["target_w"]), 1.0) * 100
    rows = []

    def test(label, actual, bound, unit, above=False):
        ok = actual is not None and (actual >= bound if above else actual <= bound)
        rows.append(dict(label=label, value=actual, limit=bound, unit=unit, op="≥" if above else "≤", ok=ok))

    test("桥侧峰值", run["probe"]["peak_a"], cfg["peak_a"], "A")
    test("电流 THD", q["i_thd_pct"], cfg["thd_pct"], "%")
    test("有功偏差", error, cfg["error_pct"], "%")
    test("ADC 削顶", m["clipped"], 0, "次")
    test("丢样及覆盖", m["dropped"] + m["overwritten"], 0, "次")
    test("最小相位裕度", curve.get("worst_pm_deg"), cfg["pm_deg"], "°", True)
    test("最小增益裕度", curve.get("worst_gm_db"), cfg["gm_db"], "dB", True)
    rows.append(
        dict(
            label="线性极点模",
            value=curve.get("radius"),
            limit=1.0,
            unit="",
            op="<",
            ok=curve.get("radius", 1.0) < 1.0 and not curve.get("singular", True),
        )
    )
    if reason:
        run["notes"].append(reason)
    return rows


def _trial(data, cfg, label, cancel, *, fault=None, changes=None):
    probe = Probe(cfg, fault, {k: v for k, v in (changes or {}).items() if k in ("bus_v", "ac_l1_uh")})
    result = sil.run(data, cancel=cancel, probe=probe)
    if fault and not probe.hits:
        raise ValueError("故障窗没有覆盖对应事件，请增大持续时间或移动起点。")
    result["probe"] = dict(
        probe.meta,
        peak_a=probe.peak,
        hits_us=[t / 1e6 for t in probe.hits],
        blocked_us=[t / 1e6 for t in probe.blocks],
        adc=probe.adc,
        carriers=probe.carriers,
    )
    reason = ""
    try:
        curve = vf.sweep(data, result)
    except (ValueError, ArithmeticError, LinAlgError) as exc:
        curve, reason = {}, str(exc)
    checks = _checks(result, cfg, curve, reason)
    return dict(
        label=label,
        fault=fault,
        changes=changes or {},
        run=result,
        curve=curve,
        checks=checks,
        accepted=all(c["ok"] for c in checks),
    )


def _shift(data, shift):
    if not shift:
        return
    from .project import sampling_points

    top = data["topology"]
    points = sampling_points(top)
    plan = adc_scan.normalize(data.get(adc_scan.ROUTE, {}).get(top, {}), top, points)
    role = next(
        r.role
        for case in adc_scan.analyze(data, points).values()
        for r in case["rows"]
        if r.route == dc.POINT
    )
    plan["devices"][role]["offset_us"] += shift
    data[adc_scan.ROUTE][top] = plan


def execute(data, mode="run", settings=None, *, cancel=None, progress=None):
    if mode not in MODES or data["topology"] not in dc.SUPPORTED:
        raise ValueError("PCS 联合闭环支持单相 HERIC 逆变与整流。")
    cancel = cancel or threading.Event()
    top = data["topology"]
    cfg = normalize(data.get(ROUTE, {}).get(top) if settings is None else settings)
    from .project import checked

    base = checked(data)
    _shift(base, cfg["shift_us"])
    out = dict(
        mode=mode, settings=cfg, project_sha256=fingerprint(data), trials=[], selected=None, message=""
    )

    def trial(name, model, **kw):
        if cancel.is_set():
            raise ValueError("仿真已停止。")
        if progress:
            progress(name)
        item = _trial(model, cfg, name, cancel, **kw)
        out["trials"].append(item)
        return item

    first = trial("工程基线", base)
    if mode == "fault":
        trial(FAULTS[cfg["fault"]], base, fault=cfg["fault"])

    def corners(model, prefix, edits):
        start = len(out["trials"])
        for name, key, pct in (("母线", "bus_v", cfg["span_pct"]), ("L1", "ac_l1_uh", cfg["l_pct"])):
            for sign in (-1, 1):
                change = {**edits, key: model["power"][top][key] * (1 + sign * pct / 100)}
                label = f"{prefix}{name} {sign * pct:+g}%"
                try:
                    trial(label, model, changes=change)
                except (ValueError, ArithmeticError) as exc:
                    if cancel.is_set():
                        raise
                    out["trials"].append(dict(label=label, accepted=False, changes=change, error=str(exc)))
        return all(t["accepted"] for t in out["trials"][start:])

    if mode == "matrix":
        corners(base, "", {})
    if mode == "tune":
        before = first["curve"]
        if not before:
            out["message"] = first["run"]["notes"][-1]
            return out
        try:
            proposals = vf.suggest(first["run"], before, cfg)
        except ValueError as exc:
            out["message"] = str(exc)
            return out
        old = vf.crossing(before)
        score = abs(math.log(old / cfg["target_hz"])) if old and first["accepted"] else math.inf
        out["message"] = "未找到满足试验约束的改进方案。保留原工程，详见工况与验收。"
        tested = []
        for bw in proposals:
            if any(abs(bw / t - 1) < 0.015 for t in tested):
                continue
            tested.append(bw)
            model = deepcopy(base)
            model[dc.ROUTE][top] = {**first["run"]["config"], "bandwidth_hz": bw}
            name = f"候选 {len(tested)} · {bw:.1f} Hz"
            try:
                candidate = trial(name, model, changes={"bandwidth_hz": bw})
            except (ValueError, ArithmeticError) as exc:
                if cancel.is_set():
                    raise
                out["trials"].append(dict(label=name, accepted=False, error=str(exc)))
            else:
                fc = vf.crossing(candidate["curve"])
                if candidate["accepted"] and fc and abs(math.log(fc / cfg["target_hz"])) < score:
                    idx = len(out["trials"]) - 1
                    if corners(model, f"方案{len(tested)} · ", {"bandwidth_hz": bw}):
                        out["selected"] = idx
                        out["message"] = (
                            f"候选 {len(tested)} 通过 5 个工况，带宽 {bw:.2f} Hz，交越 {fc:.1f} Hz，目标 {cfg['target_hz']:g} Hz。"
                        )
                        break
            if len(tested) >= 4:
                break
    return out


def summary(output):
    rows = []
    for t in output["trials"]:
        if "error" in t:
            rows.append(t.copy())
            continue
        r = t["run"]
        probe = {k: v for k, v in r["probe"].items() if k not in ("adc", "hits_us", "blocked_us", "carriers")}
        rows.append(
            dict(
                label=t["label"],
                accepted=t["accepted"],
                checks=t["checks"],
                changes=t["changes"],
                metrics=r["metrics"],
                probe=probe,
                hits=len(r["probe"]["hits_us"]),
                fault=t["fault"],
                first_hit_us=next(iter(r["probe"]["hits_us"]), None),
                config=r["config"],
                controller=r["native"]["controller"],
                model_sha256=r["native"]["project_sha256"],
                environment=r["native"]["environment"],
                info=r["info"],
                notes=r["notes"],
                quality={k: v for k, v in r["quality"].items() if k != "harmonics"},
                crossover_hz=vf.crossing(t["curve"]),
                curve=t["curve"],
            )
        )
    return dict(
        format="pcs-joint-v1",
        **{k: v for k, v in output.items() if k != "trials"},
        trials=rows,
        accepted=(
            output["selected"] is not None if output["mode"] == "tune" else all(t["accepted"] for t in rows)
        ),
    )
