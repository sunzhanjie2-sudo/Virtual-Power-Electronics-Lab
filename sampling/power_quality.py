"""Power and harmonic RMS values on uniformly spaced samples spanning one complete cycle."""

import math
import numpy as np


def one_cycle(voltage, current, highest=25):
    v, i = np.asarray(voltage, dtype=float), np.asarray(current, dtype=float)
    if v.ndim != 1 or i.shape != v.shape or not 1 <= highest < len(v) / 2:
        raise ValueError("功率质量分析需要等长的整周期电压和电流，点数须大于最高谐波阶次的两倍。")
    if not (np.isfinite(v).all() and np.isfinite(i).all()):
        raise ValueError("功率质量样本含非有限数值。")
    vf, af = [np.fft.rfft(x)[1 : highest + 1] * (math.sqrt(2) / len(x)) for x in (v, i)]
    vrms, irms = (float(np.sqrt(x @ x / len(x))) for x in (v, i))
    p, s = float(v @ i / len(v)), vrms * irms
    v1, i1 = abs(vf[0]), abs(af[0])

    def thd(spectrum, fundamental):
        return float(100 * np.linalg.norm(spectrum[1:]) / fundamental) if fundamental > 1e-12 else None

    def pf(watts, va):
        return float(np.clip(watts / va, -1.0, 1.0)) if va > 1e-12 else None

    return dict(
        v_rms=vrms,
        i_rms=irms,
        active_w=p,
        apparent_va=s,
        pf=pf(p, s),
        dpf=pf((vf[0] * af[0].conjugate()).real, v1 * i1),
        i_thd_pct=thd(af, i1),
        v_thd_pct=thd(vf, v1),
        i_dc_a=float(i.mean()),
        highest=highest,
        harmonics=[
            dict(order=h + 1, v_rms=float(abs(vf[h])), i_rms=float(abs(af[h]))) for h in range(highest)
        ],
    )
