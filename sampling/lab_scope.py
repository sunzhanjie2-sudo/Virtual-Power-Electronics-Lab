"""Numeric interchange between the desktop, waveform-scope v1 and test equipment."""

from dataclasses import dataclass
import csv
import io
import json
import math
from pathlib import Path
import re
from zipfile import ZipFile, ZIP_DEFLATED, BadZipFile

import numpy as np


@dataclass
class Trace:
    name: str
    unit: str
    t: np.ndarray
    y: np.ndarray
    step: bool = False
    group: str = "PCS"

    def at(self, t):
        if self.step:
            return self.y[np.clip(np.searchsorted(self.t, t, side="right") - 1, 0, len(self.t) - 1)]
        return np.interp(t, self.t, self.y)

    def segment(self, first, last):
        a, b = max(first, self.t[0]), min(last, self.t[-1])
        if a >= b:
            raise ValueError("所选时间与信号没有重叠。")
        i, j = np.searchsorted(self.t, a, "right"), np.searchsorted(self.t, b, "left")
        t = np.r_[a, self.t[i:j], b]
        return t, np.r_[self.at(a), self.y[i:j], self.at(b)]


def measure(signal, first, last):
    t, v = signal.segment(first, last)
    dt = np.diff(t) / (t[-1] - t[0])
    a, b = v[:-1], v[1:]
    mean = np.dot(dt, a if signal.step else (a + b) / 2)
    square = np.dot(dt, a * a if signal.step else (a * a + a * b + b * b) / 3)
    return dict(
        mean=float(mean),
        rms=math.sqrt(float(square)),
        pp=float(np.ptp(v)),
        minimum=float(v.min()),
        maximum=float(v.max()),
    )


def spectrum(signal, first, last):
    t, _ = signal.segment(first, last)
    if len(t) < 16:
        raise ValueError("FFT 需要至少 16 个记录点。")
    n = min(len(t) - 1, 65536)
    dt = (t[-1] - t[0]) / n
    grid = signal.at(t[0] + np.arange(n) * dt)
    win = np.hanning(n)
    peak = np.abs(np.fft.rfft((grid - grid.mean()) * win)) * 2 / win.sum()
    if n % 2 == 0:
        peak[-1] *= 0.5
    return np.fft.rfftfreq(n, dt)[1:], peak[1:]


def compare(a, b, shift_us, first, last):
    if a.unit and b.unit and a.unit.lower() != b.unit.lower():
        raise ValueError(f"两条曲线的单位不同（{a.unit} / {b.unit}）。")
    delta = shift_us * 1e-6
    if not math.isfinite(delta):
        raise ValueError("时间偏移必须为有限值。")
    lo, hi = max(first, a.t[0], b.t[0] + delta), min(last, a.t[-1], b.t[-1] + delta)
    if hi <= lo:
        raise ValueError("两条曲线没有共同时间窗，请调整偏移。")
    times = np.linspace(lo, hi, min(65536, max(len(a.t), len(b.t))))
    diff = a.at(times) - b.at(times - delta)
    return dict(
        bias=float(np.mean(diff)), rms=float(np.sqrt(np.mean(diff * diff))), peak=float(max(abs(diff)))
    )


def pcs_signals(run):
    signals = {}

    def add(key, name, unit, time, y, step=False, group="PCS"):
        signals[key] = Trace(name, unit, time, np.asarray(y, dtype=float), step, group)

    w = run["wave"]
    t = np.asarray(w["time_ms"]) / 1000
    for k, name, unit in (
        ("bridge_a", "桥侧 iL1", "A"),
        ("reference_a", "电流给定", "A"),
        ("grid_a", "并网 iL2", "A"),
        ("grid_v", "PCC 电压", "V"),
        ("duty_pct", "载波占空比", "%"),
    ):
        add(k, name, unit, t, w[k], k == "duty_pct")
    native = run["native"]
    if native["bus_wave_v"]:
        add("bus_v", "直流母线", "V", t, native["bus_wave_v"])
    adc = np.asarray(run["probe"]["adc"]).T
    t = adc[0] / 1000
    for k, row, name, unit in (
        ("actual", 1, "锁存时 iL1", "A"),
        ("sense", 2, "前端折算电流", "A"),
        ("pin", 3, "引脚等效电压", "V"),
        ("hold", 4, "保持电压", "V"),
        ("adc", 5, "ADC 折算电流", "A"),
        ("code", 6, "ADC 原码", "码"),
    ):
        add(k, name, unit, t, adc[row], row >= 5, "ADC")
    loaded = [e for e in run["events"] if e.load is not None]
    if loaded:
        add(
            "cmp",
            "PWM 装载计数",
            "计数",
            np.array([e.load for e in loaded]) / 1e12,
            [e.compare for e in loaded],
            True,
            "PWM",
        )
    if "switch_wave" in native:
        pwm = np.asarray(run["probe"]["carriers"]).T
        for key, index, name in (("pwm_cmd", 1, "PWM 指令"), ("pwm_drive", 2, "封锁后 PWM")):
            add(key, name, "%", pwm[0], pwm[index] * 100 / run["config"]["pwm_counts"], True, "PWM")
        sw = native["switch_wave"]
        local = native["switch_start_ms"] * 0.001 + np.asarray(sw["time_us"]) * 1e-6
        for k, name, unit in (
            ("bridge_a", "开关窗 iL1", "A"),
            ("sensed_a", "开关窗前端", "A"),
            ("grid_a", "开关窗 iL2", "A"),
            ("state", "桥状态", ""),
            ("bus_v", "开关窗母线", "V"),
            ("bridge_v", "桥端电压", "V"),
        ):
            add("sw_" + k, name, unit, local, sw[k], k == "state", "开关窗")
    return signals


def write_wfs(target, signals, label):
    axes = {}
    pages = []
    meta = dict(
        format="waveform-scope", version=1, label=label, signals=[], time_axes={}, pages=pages, attachments=[]
    )
    with ZipFile(target, "w", ZIP_DEFLATED) as z:

        def array(key, v):
            raw = io.BytesIO()
            np.save(raw, v, allow_pickle=False)
            z.writestr(key, raw.getvalue())

        for index, (k, s) in enumerate(signals.items()):
            if id(s.t) not in axes:
                key = f"arrays/time-{len(axes)}.npy"
                # The external viewer uses strictly increasing coordinates.
                keep = np.r_[np.diff(s.t) > 0, True]
                axes[id(s.t)] = key, keep
                array(key, s.t[keep])
                meta["time_axes"][key] = dict(
                    count=int(keep.sum()), start_s=float(s.t[0]), stop_s=float(s.t[-1])
                )
            axis, keep = axes[id(s.t)]
            path = f"arrays/signal-{index}.npy"
            array(path, s.y[keep])
            meta["signals"].append(
                dict(
                    id=k,
                    label=s.name,
                    unit=s.unit,
                    group=s.group,
                    axis=axis,
                    array=path,
                    kind="step" if s.step else "analog",
                    binary=False,
                )
            )
        for title, parts in (
            ("PCS", [["bridge_a", "reference_a", "grid_a"], ["bus_v"], ["duty_pct"]]),
            ("ADC", [["actual", "sense", "adc"], ["pin", "hold"], ["code"], ["cmp"]]),
            ("PWM", [["sw_bridge_a", "sw_sensed_a"], ["sw_bridge_v"], ["sw_state"]]),
        ):
            if title == "ADC" and "pwm_drive" in signals:
                parts.append(["pwm_cmd", "pwm_drive"])
            panes = [[k for k in row if k in signals] for row in parts]
            panes = [p for p in panes if p]
            if panes:
                t = signals[panes[0][0]].t
                pages.append(dict(title=title, panes=panes, columns=1, bounds_s=[float(t[0]), float(t[-1])]))
        if "sensor_a" in signals and "il_a" in signals:
            pages.insert(
                0,
                dict(
                    title="PV",
                    panes=[["il_a", "sensor_a", "adc_a"], ["vout_v"], ["pwm_h"]],
                    columns=1,
                    bounds_s=None,
                ),
            )
        if not pages:
            pages.append(
                dict(title="Overview", panes=[[k] for k in list(signals)[:3]], columns=1, bounds_s=None)
            )
        z.writestr("manifest.json", json.dumps(meta, ensure_ascii=False, allow_nan=False).encode())


def read_wfs(path):
    """Read bounded numeric arrays in memory. Never extract attachments or unpickle."""
    try:
        with ZipFile(path) as z:
            if (
                len(z.infolist()) > 600
                or sum(x.file_size for x in z.infolist()) > 192 * 1024**2
                or z.getinfo("manifest.json").file_size > 1_000_000
            ):
                raise ValueError("波形包过大，请拆分后再导入。")
            m = json.loads(z.read("manifest.json"))
            if (
                m.get("format") != "waveform-scope"
                or m.get("version") != 1
                or not 1 <= len(m["signals"]) <= 128
            ):
                raise ValueError("请选择带数值信号的 WFS v1 波形。")
            cache = {}
            size = 0

            def read(name):
                nonlocal size
                if name not in cache:
                    body = io.BytesIO(z.read(name))
                    fmt = np.lib.format
                    ver = fmt.read_magic(body)
                    if ver not in ((1, 0), (2, 0)):
                        raise ValueError("波形数组版本无法识别。")
                    header = fmt.read_array_header_1_0 if ver == (1, 0) else fmt.read_array_header_2_0
                    shape, _, dtype = header(body)
                    if len(shape) != 1 or not 1 <= shape[0] <= 4_000_000 or dtype.kind not in "fiub":
                        raise ValueError("波形数组需要一维数值。")
                    size += shape[0]
                    if (
                        size > 16_000_000
                        or shape[0] * dtype.itemsize != body.getbuffer().nbytes - body.tell()
                    ):
                        raise ValueError("波形数据大小异常。")
                    arr = np.frombuffer(body.getbuffer(), dtype=dtype, offset=body.tell()).astype(float)
                    if not np.all(np.isfinite(arr)):
                        raise ValueError("波形包含无效数值。")
                    cache[name] = arr
                return cache[name]

            signals = {}
            for s in m["signals"]:
                t, y = read(s["axis"]), read(s["array"])
                k = s["id"]
                if (
                    not isinstance(k, str)
                    or not k
                    or k in signals
                    or len(t) != len(y)
                    or (np.diff(t) < 0).any()
                ):
                    raise ValueError("波形的标识、时间轴或通道长度异常。")
                signals[k] = Trace(
                    str(s["label"]), str(s["unit"]), t, y, s.get("kind") == "step", str(s["group"])
                )
            return signals
    except (BadZipFile, EOFError, KeyError, IndexError, AttributeError, TypeError, RuntimeError) as exc:
        raise ValueError("WFS 波形文件不完整或格式错误。") from exc


def read_csv(path):
    path = Path(path)
    if path.stat().st_size > 32_000_000:
        raise ValueError("CSV 超过 32 MB。")
    text = path.read_bytes()
    rows = csv.reader(io.StringIO(text.decode("utf-8-sig") if _utf8(text) else text.decode("gb18030")))
    header = next(rows, [])
    if not 2 <= len(header) <= 65:
        raise ValueError("CSV 需要时间列和 1 至 64 条测量曲线。")
    name = header[0].lower().strip().replace("μ", "u").replace("µ", "u")
    match = re.fullmatch(r"(?:time|时间|t)\s*[_(/\[ ]?\s*(s|ms|us|ns)?[\])]?", name)
    if not match:
        raise ValueError("首列需为 time_s、time_ms、time_us 或 time_ns。")
    data = []
    for n, row in enumerate(rows, 2):
        if not row:
            continue
        if len(row) != len(header) or len(data) >= 500000:
            raise ValueError(f"第 {n} 行列数不一致或文件超过 50 万行。")
        data.append([float(x) for x in row])
    if len(data) < 2:
        raise ValueError("至少需要两个时刻。")
    matrix = np.asarray(data).T
    t = matrix[0] * {None: 1, "s": 1, "ms": 0.001, "us": 1e-6, "ns": 1e-9}[match.group(1)]
    if not np.isfinite(matrix).all() or (np.diff(t) <= 0).any():
        raise ValueError("时间需要严格递增，数值必须有限。")
    result = {}
    for i, h in enumerate(header[1:], 1):
        found = re.search(r"(?:_|/|\[|\()\s*(mV|mA|A|V|W|%)\s*[\])]?$", h, re.I)
        unit = found.group(1) if found else ""
        scale = 0.001 if len(unit) == 2 else 1.0
        result[f"ch{i}"] = Trace(h, unit[-1:].upper(), t, matrix[i] * scale)
    return result


def _utf8(text):
    try:
        text.decode("utf-8-sig")
        return True
    except UnicodeDecodeError:
        return False


def csv_text(headers, rows):
    stream = io.StringIO()
    w = csv.writer(stream, lineterminator="\n")
    w.writerow(headers)
    w.writerows(rows)
    return stream.getvalue()


def fra_text(curve):
    return csv_text(
        ("Frequency_Hz", "Gain_dB", "Phase_deg"),
        zip(*(curve[k] for k in ("frequency_hz", "magnitude_db", "phase_deg"))),
    )
