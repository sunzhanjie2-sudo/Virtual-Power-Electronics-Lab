"""Independent switching bench. Numeric network protocol, no topology dispatch."""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import csv
import math
from pathlib import Path
import re
import subprocess
import tempfile
import sys

import numpy as np

from . import __version__, native_controller as native, project

FORMAT = "pcs-network-v1"
KINDS = ("res", "ind", "cap", "voltage", "current", "diode", "nmos", "nigbt", "pv")
UNITS = dict(zip(KINDS, ("Ω", "H", "F", "V", "A", "V", "Ω", "Ω", "V")))
DEVICES = ("nmos", "nigbt")
NAME = r"[a-zA-Z_][a-zA-Z_0-9]{0,46}"
NODE = rf"(?:{NAME}|0)"
PROBE = re.compile(rf"([VIGM])\(({NODE})(?:,({NODE}))?\)")
FIELDS = {
    "res": (),
    "ind": ("series_ohm", "ic"),
    "cap": ("series_ohm", "ic"),
    "voltage": ("amp", "hz", "angle_deg"),
    "current": ("amp", "hz", "angle_deg"),
    "diode": ("rd",),
    "nmos": ("vf", "rd"),
    "nigbt": ("vf", "rd", "vce"),
    "pv": ("imp", "voc"),
}
DRIVER = (
    "high",
    "low",
    "zero",
    "hz",
    "carrier_deg",
    "dead_ns",
    "duty",
    "depth",
    "sine_hz",
    "angle_deg",
    "feedback",
)
LOOP = ("probe", "target", "kp", "ki", "step_us", "after", "min", "max")


def read(path):
    from .lab_batch import loads

    path = Path(path)
    if path.stat().st_size > 2_000_000:
        raise ValueError("网络文件上限为 2 MB。")
    return loads(path.read_text(encoding="utf-8-sig"))


def obj(record, fields, where):
    if not isinstance(record, dict):
        raise ValueError(f"{where} 需要一组字段。")
    unknown = set(record) - set(fields)
    if unknown:
        raise ValueError(f"{where} 不支持字段 {' / '.join(map(str, unknown))}。")
    return record


def seq(raw, minimum, maximum, name):
    if not isinstance(raw, list) or not minimum <= len(raw) <= maximum:
        raise ValueError(f"{name} 数量须在 {minimum} 至 {maximum} 之间。")
    return raw


def number(x, what, lo=-1e10, hi=1e10):
    if type(x) not in (int, float) or not lo <= x <= hi or not math.isfinite(x):
        raise ValueError(f"{what} 应为 {lo:g} 至 {hi:g} 之间的有限数值。")
    return float(x)


def ident(name, node=False):
    if not isinstance(name, str) or not re.fullmatch(NODE if node else NAME, name):
        raise ValueError(
            f"名称 {str(name)[:50]} 无效。请用字母、数字、下划线，以字母或下划线开头。参考点用 0。"
        )
    return name


def unit(key):
    return {"V": "V", "I": "A", "G": "逻辑", "M": "标幺"}[key[0]]


def terminal(p):
    a, b = p["nodes"][0], p["nodes"][-1]
    return f"V({a},{b})" if b != "0" else f"V({a})"


class Model:
    """Validate the wire graph before building a native numeric input. All indices are local."""

    def __init__(self, document, *, external_gates=False):
        d = self.document = deepcopy(document)
        obj(
            d,
            (
                "format",
                "title",
                "duration_us",
                "max_step_ns",
                "parts",
                "coupling",
                "drivers",
                "probes",
                "layout",
            ),
            "网络",
        )
        if d.get("format") != FORMAT:
            raise ValueError("请选择 pcs-network-v1 网络文件。")
        self.title = d.get("title", "自定义网络")
        if (
            not isinstance(self.title, str)
            or not self.title.strip()
            or len(self.title) > 120
        ):
            raise ValueError("试验名称须为 1 到 120 个字符。")
        self.stop = number(d.get("duration_us"), "仿真时长 / µs", 0.001, 2e6)
        self.step = number(
            d.get("max_step_ns"), "最大步长 / ns", 0.01, self.stop * 1000
        )
        self.parts = {}
        self.nodes = {"0": 0}
        self.gates = {}
        adj = defaultdict(set)
        for p in seq(d.get("parts"), 1, 128, "器件"):
            if (
                not isinstance(p, dict)
                or not isinstance(p.get("kind"), str)
                or p["kind"] not in KINDS
            ):
                raise ValueError("器件类型须为 " + " / ".join(KINDS))
            kind = p["kind"]
            ref = ident(p.get("ref"))
            obj(p, ("ref", "kind", "nodes", "value", *FIELDS[kind]), ref)
            if ref in self.parts:
                raise ValueError(f"{ref} 位号重复。")
            self.parts[ref] = p
            count = 3 if kind in DEVICES else 2
            pins = seq(p.get("nodes"), count, count, ref + " 引脚")
            if len(set(ident(v, True) for v in pins)) != count:
                raise ValueError(f"{ref} 引脚短接。")
            if count == 3:
                gate = ident(pins[1])
                self.gates.setdefault(gate, len(self.gates) + 1)
            a, b = pins[0], pins[-1]
            for x, y in ((a, b), (b, a)):
                self.nodes.setdefault(x, len(self.nodes))
                if kind != "current":
                    adj[x].add(y)
        if len(self.nodes) > 129 or len(self.gates) > 96:
            raise ValueError("网络最多 128 个非参考节点和 96 个驱动。")
        if self.parts.keys() & (self.nodes.keys() | self.gates.keys()):
            raise ValueError("位号请与节点、门极名称区分，避免画布选错对象。")
        if self.nodes.keys() & self.gates.keys():
            raise ValueError("门极信号不能用作功率节点。")
        visited = set()
        todo = ["0"]
        while todo:
            node = todo.pop()
            if node not in visited:
                visited.add(node)
                todo.extend(adj[node] - visited)
        missing = self.nodes.keys() - visited
        if missing:
            raise ValueError(
                "存在与 0 隔离的浮置节点或电流源割集　" + "、".join(sorted(missing))
            )
        self.refs = list(self.parts)
        self.pairs = {}
        for row in seq(d.get("coupling", []), 0, 64, "耦合对"):
            a, b, k = seq(row, 3, 3, "互感 [L1,L2,k]")
            for r in (a, b):
                if (
                    self.parts.get(ident(r), {}).get("kind") != "ind"
                    or r in self.pairs
                    or a == b
                ):
                    raise ValueError("每只电感仅允许出现在一组互感内。")
            k = number(k, "耦合系数", -0.99999999, 0.99999999)
            m = k * math.sqrt(
                math.prod(number(self.parts[r].get("value"), r, 1e-12) for r in (a, b))
            )
            self.pairs[a] = (self.refs.index(b), m)
            self.pairs[b] = (self.refs.index(a), m)
        self.drivers = seq(d.get("drivers", []), 0, 32, "载波")
        self.outputs = set()
        self.names = (
            [f"V({k})" for k in self.nodes if k != "0"]
            + [f"I({r})" for r in self.parts]
            + [f"G({g})" for g in self.gates]
        )
        rows = [self.element(p) for p in self.parts.values()]
        self.check_initial_voltages()
        frequencies = []
        for driver in self.drivers:
            rows.append(self.pwm(driver))
            self.names.append("M(" + driver["high"] + ")")
            frequencies.append(driver["hz"])
        missing = self.gates.keys() - self.outputs
        if missing and not external_gates:
            raise ValueError("以下门极缺少驱动　" + "、".join(sorted(missing)))
        self.probes = seq(d.get("probes"), 1, 32, "显示测点")
        for key in self.probes:
            self.probe(key)
        if len(set(self.probes)) != len(self.probes):
            raise ValueError("存在重复测点。")
        self.limit = min(450000, 16000000 // (len(self.names) + 1))
        if (
            max(
                self.stop * 1000 / self.step,
                self.stop * max(frequencies, default=0) * 1e-6,
            )
            > self.limit
        ):
            raise ValueError("记录过长，请缩短仿真时长或增大最大步长。")
        if frequencies and self.step * max(frequencies) > 1e9 / 4:
            raise ValueError("最大步长不能超过最短开关周期的四分之一。")
        head = [
            len(self.nodes) - 1,
            len(self.parts),
            len(self.gates),
            len(self.drivers),
            self.limit,
            self.step * 1e-9,
            self.stop * 1e-6,
        ]
        self.payload = (
            "\n".join(
                " ".join(map(str, line)) for line in [head, list(self.nodes), *rows]
            )
            + "\n"
        ).encode("ascii")
        self.digest = native.digest(self.payload)

    def check_initial_voltages(self):
        # Ideal voltage constraints form a graph. A vanishing integration
        # interval must not hide contradictory capacitor initial conditions.
        graph = defaultdict(list)
        for ref, p in self.parts.items():
            if p["kind"] == "voltage":
                drop = p["value"] + p.get("amp", 0) * math.sin(
                    math.radians(p.get("angle_deg", 0))
                )
            elif p["kind"] == "cap" and not p.get("series_ohm", 0):
                drop = p.get("ic", 0)
            elif p["kind"] == "res" and p["value"] == 0:
                drop = 0
            else:
                continue
            a, b = p["nodes"]
            graph[a].append((b, -drop, ref))
            graph[b].append((a, drop, ref))
        seen = {}
        for start in graph:
            if start in seen:
                continue
            seen[start] = 0
            stack = [start]
            while stack:
                here = stack.pop()
                for node, delta, ref in graph[here]:
                    value = seen[here] + delta
                    if node not in seen:
                        seen[node] = value
                        stack.append(node)
                    elif not math.isclose(
                        value, seen[node], rel_tol=1e-10, abs_tol=1e-8
                    ):
                        raise ValueError(
                            f"{ref} 回路初始电压冲突，请核对理想电压源、电容初值或串联电阻。"
                        )

    def probe(self, key):
        m = PROBE.fullmatch(key) if isinstance(key, str) else None
        if m:
            k, a, b = m.groups()
            if (
                k == "V"
                and a in self.nodes
                and (b or "0") in self.nodes
                and a != (b or "0")
            ):
                return k, a, b or "0"
            if key in self.names:
                return k, a, None
        raise ValueError(
            f"无效测点 {str(key)[:70]}。可测 V(节点)、V(正端,负端)、I(位号)、G(门极)、M(高端门极)。"
        )

    def element(self, p):
        ref, k = p["ref"], p["kind"]
        a, b = p["nodes"][0], p["nodes"][-1]
        gate = self.gates[p["nodes"][1]] if k in DEVICES else 0

        def get(field, default, lo=-1e10):
            return number(p.get(field, default), ref + "." + field, lo)

        lo = (
            -1e10
            if k in ("voltage", "current")
            else 0
            if k in ("res", "diode")
            else 1e-12
        )
        value = get("value", None, lo)
        if k in DEVICES and value < 1e-7:
            raise ValueError(ref + " 导通电阻不得小于 0.1 µΩ。")
        amp = get("imp", None, 0) if k == "pv" else get("amp", 0)
        vf = (
            get("voc", None, value * 1.00001)
            if k == "pv"
            else value
            if k == "diode"
            else get("vf", 0.8, 0)
        )
        return [
            ref,
            KINDS.index(k),
            self.nodes[a],
            self.nodes[b],
            gate,
            value,
            get("series_ohm", 0, 0),
            get("ic", 0),
            amp,
            get("hz", 0, 0),
            math.radians(get("angle_deg", 0)),
            vf,
            get("rd", 0.012, 1e-7),
            get("vce", 1.2, 0),
            *self.pairs.get(ref, (-1, 0.0)),
        ]

    def pwm(self, d):
        obj(d, DRIVER, "载波")
        high = ident(d.get("high"))
        ix = []
        for field in ("high", "low", "zero"):
            if field not in d:
                ix.append(0)
                continue
            name = ident(d[field])
            if name not in self.gates or name in self.outputs:
                raise ValueError(f"门极 {name} 未接入或已由其他载波驱动。")
            self.outputs.add(name)
            ix.append(self.gates[name])
        if ix[2] and not ix[1]:
            raise ValueError("三状态调制需要 high、low、zero 三个驱动。")
        period = 1.0 / number(d.get("hz"), high + " 载波频率", 0.1, 5e7)
        dead = number(d.get("dead_ns", 0), high + " 死区", 0) * 1e-9
        if dead >= period / 2:
            raise ValueError("死区须小于载波周期的一半。")

        def param(k):
            return number(d.get(k, 0), high + "." + k)

        sense = a = b = 0
        fb = obj(d.get("feedback", {}), LOOP, "反馈环")
        if fb:
            k, x, y = self.probe(fb.get("probe"))
            if k == "I":
                sense, a = 2, self.refs.index(x)
            elif k == "V":
                sense, a, b = 1, self.nodes[x], self.nodes[y]
            else:
                raise ValueError("反馈须使用电压或电流。")

        def field(k, default=0.0):
            return number(fb.get(k, default), high + "." + k)

        if ("after" in fb) != ("step_us" in fb):
            raise ValueError("阶跃需同时配置 step_us 和 after。")
        if fb and "target" not in fb:
            raise ValueError("反馈缺少 target。")
        left = -1 if ix[2] else 0
        lower, upper = field("min", left), field("max", 1.0)
        if not left <= lower < upper <= 1:
            raise ValueError("无效调制限幅。")
        if not left <= param("duty") <= 1:
            raise ValueError("duty 超出调制范围。")
        return [
            high,
            *ix,
            period,
            (param("carrier_deg") % 360) / 360,
            dead,
            param("duty"),
            param("depth"),
            number(d.get("sine_hz", 0), "调制频率", 0),
            math.radians(param("angle_deg")),
            sense,
            a,
            b,
            field("target"),
            number(fb.get("step_us", 1e10), "阶跃时刻", 0) * 1e-6,
            field("after"),
            field("kp"),
            field("ki"),
            lower,
            upper,
        ]


def metrics(t, y):
    """Piecewise-linear integration; events with identical timestamps have zero width."""
    delta = np.diff(t)
    a, b = y[:-1], y[1:]
    span = t[-1] - t[0]
    return dict(
        low=float(y.min()),
        high=float(y.max()),
        pp=float(np.ptp(y)),
        last=float(y[-1]),
        mean=float(np.sum(delta * (a + b) * 0.5) / span),
        rms=float(np.sqrt(np.sum(delta * (a * a + b * b + a * b) / 3) / span)),
    )


class Record:
    def __init__(self, m, raw, log, source):
        self.model = m
        rows, iterations, edges, retries, restarts, peak = log.decode("ascii").split()
        self.raw = np.frombuffer(raw, dtype=np.float64).reshape(
            (int(rows), len(m.names) + 1)
        )
        self.t = self.raw[:, 0]
        if (
            len(self.t) < 2
            or self.t[0] != 0
            or abs(self.t[-1] - m.stop) > 1e-6
            or not np.all(np.isfinite(self.raw))
            or np.any(np.diff(self.t) < 0)
        ):
            raise ValueError("网络求解记录无效。")
        self.signals = {name: self.raw[:, i] for i, name in enumerate(m.names, 1)}
        self.meta = dict(
            format="pcs-network-result-v1",
            version=__version__,
            network_id=m.digest,
            kernel_id=native.network_digest(source),
            custom_controller=source is not None,
            rows=len(self.t),
            iterations=int(iterations),
            changes=int(edges),
            retries=int(retries),
            edge_regularizations=int(restarts),
            kcl_peak_a=float(peak),
            duration_us=m.stop,
            step_ns=m.step,
            energy=self.balance(),
        )
        self.source = source
        self.checked = None

    def signal(self, key):
        if key in self.signals:
            return self.signals[key]
        _, a, b = self.model.probe(key)

        def voltage(n):
            return 0 if n == "0" else self.signals[f"V({n})"]

        return voltage(a) - voltage(b)

    def measure(self, key, begin=0, end=None):
        end = self.model.stop if end is None else end
        if not 0 <= begin < end <= self.model.stop:
            raise ValueError("测量区间超出仿真记录。")
        t, y = self.t, self.signal(key)
        if not begin and end == self.model.stop:
            return metrics(t, y)
        lo, hi = (
            np.searchsorted(t, begin, side="right"),
            np.searchsorted(t, end, side="left"),
        )
        return metrics(
            np.r_[begin, t[lo:hi], end],
            np.r_[
                np.interp(begin, t, y),
                y[lo:hi],
                np.interp(end, t, y) if hi == len(t) or t[hi] != end else y[hi],
            ],
        )

    def balance(self):
        dt = np.diff(self.t) * 1e-6

        def integral(y):
            return float(np.sum((y[:-1] + y[1:]) * 0.5 * dt))

        stored = loss = net = through = 0.0
        for p in self.model.parts.values():
            k = p["kind"]
            v = self.signal(terminal(p))
            i = self.signal(f"I({p['ref']})")
            if k in ("ind", "cap"):
                rs = p.get("series_ohm", 0.0)
                loss += rs * integral(i * i)
                final = i[-1] if k == "ind" else v[-1] - i[-1] * rs
                stored += 0.5 * p["value"] * (final**2 - p.get("ic", 0.0) ** 2)
            elif k in ("pv", "voltage", "current"):
                net -= integral(v * i)
                through += integral(np.abs(v * i))
            else:
                loss += integral(v * i)
        for a, b, _ in self.model.document.get("coupling", []):
            mutual = self.model.pairs[a][1]
            stored += mutual * (
                self.signal(f"I({a})")[-1] * self.signal(f"I({b})")[-1]
                - self.model.parts[a].get("ic", 0) * self.model.parts[b].get("ic", 0)
            )
        gap = net - stored - loss
        return dict(
            sources_j=net,
            dissipation_j=float(loss),
            stored_change_j=float(stored),
            residual_j=float(gap),
            relative_pct=float(
                100 * abs(gap) / max(through, abs(stored), abs(loss), 1e-12)
            ),
        )

    def refine(self, keys=None):
        doc = deepcopy(self.model.document)
        doc["max_step_ns"] = self.model.step / 2
        fine = run(doc, source=self.source)
        checks = {}
        for key in keys or self.model.probes:
            before = self.measure(key)
            after = fine.measure(key)
            checks[key] = {
                k: after[k] - before[k] for k in ("mean", "rms", "pp", "last")
            }
        self.checked = dict(
            step_ns=fine.model.step,
            energy=fine.meta["energy"],
            kcl_peak_a=fine.meta["kcl_peak_a"],
            delta=checks,
        )
        return self.checked

    def export(self, out, probes=None):
        from .network_report import render

        out = Path(out)
        keys = list(self.model.probes if probes is None else probes)
        if not keys or len(keys) > 32 or len(keys) != len(set(keys)):
            raise ValueError("请选 1 至 32 个不同测点。")
        waves = {k: self.signal(k) for k in keys}
        out.mkdir(parents=True, exist_ok=False)
        project.write_json(
            out / "network.json", {**self.model.document, "probes": keys}
        )
        if self.source is not None:
            (out / "network_control.h").write_bytes(self.source)
        summary = {
            **self.meta,
            "measurements": {
                k: dict(unit=unit(k), **metrics(self.t, y)) for k, y in waves.items()
            },
        }
        if self.model.drivers:
            d = self.model.drivers[0]
            start = self.model.stop - 1e6 / d["hz"]
            if start >= -1e-9:
                summary["last_cycle"] = dict(
                    carrier=d["high"],
                    hz=d["hz"],
                    begin_us=max(0, start),
                    end_us=self.model.stop,
                    measurements={
                        k: dict(unit=unit(k), **self.measure(k, max(0, start)))
                        for k in keys
                    },
                )
        if self.checked and set(keys) == set(self.checked["delta"]):
            summary["refined"] = self.checked
        with (out / "trace.csv").open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["time_us", *keys])
            writer.writerows(zip(self.t, *waves.values()))
        project.write_json(out / "result.json", summary)
        (out / "report.html").write_text(render(self, summary), encoding="utf-8")
        return summary


def load_network(path):
    from . import network_examples

    if str(path) in network_examples.EXAMPLES:
        return network_examples.example(str(path))
    d = read(path)
    if isinstance(d, dict) and d.get("format") == "power-sampling-project":
        d = network_examples.from_project(project.checked(d))
    return d


def cli(args):
    out = args.net_output
    try:
        if out.exists():
            raise FileExistsError("结果目录已存在，请换用新目录。")
        doc = load_network(args.net_run)
        if args.net_source and args.net_source.stat().st_size > 512000:
            raise ValueError("自编控制器过大。")
        r = run(doc, source=args.net_source.read_bytes() if args.net_source else None)
        if args.net_check:
            r.refine()
        r.export(out)
        return 0
    except (
        ValueError,
        ArithmeticError,
        TypeError,
        KeyError,
        RuntimeError,
        OSError,
        subprocess.TimeoutExpired,
    ) as exc:
        if sys.stderr is not None:
            print(str(exc), file=sys.stderr)
        if not out.exists():
            out.mkdir(parents=True)
            project.write_json(
                out / "result.json",
                dict(format="pcs-network-result-v1", error=str(exc)),
            )
        return 3 if isinstance(exc, OSError) else 2


def run(doc, *, source=None, compiler=None):
    m = Model(doc)
    if source is not None and (
        not isinstance(source, bytes) or not 0 < len(source) <= 512000
    ):
        raise ValueError("只接受明确指定的可信 C 控制器头文件，最多 500 KiB。")
    with tempfile.TemporaryDirectory(prefix="switch-net-") as tmp:
        host = native.network_host() if source is None and not compiler else None
        if not host:
            host = Path(tmp) / native.NETWORK_HOST
            native.build_network(host, source=source, compiler=compiler)
        try:
            proc = subprocess.run(
                [str(host)],
                cwd=tmp,
                input=m.payload,
                capture_output=True,
                timeout=55,
                creationflags=native.HIDDEN,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("计算超时，请缩短试验时长。") from exc
        if proc.returncode:
            msg = {
                2: "数值输入协议与内核不一致。",
                3: "初值或换流点无解，请检查浮置节点、电压源回路和器件方向。",
                4: "步进未收敛，请检查接线、初始储能与步长。",
                5: "波形点数超过容量，请缩短时长。",
                6: "波形输出失败。",
                7: "C 控制器返回非有限调制指令。",
            }.get(proc.returncode, "求解器异常退出。")
            raise ValueError(msg + " " + proc.stderr.decode(errors="replace")[-180:])
        return Record(m, proc.stdout, proc.stderr, source)
