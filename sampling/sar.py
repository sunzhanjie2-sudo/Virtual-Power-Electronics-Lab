"""Linear SAR acquisition model shared by the channel budget and the scan scheduler."""

import math


def _decay(duration, tau):
    return math.exp(-duration / tau) if tau else 0.0


def acquisition_matrix(source, switch, reservoir, hold, duration):
    """Exact (pin, hold) error transition relative to a constant source, in SI units."""
    if source == 0 or reservoir == 0:
        return (0.0, 0.0, 0.0, _decay(duration, (source + switch) * hold))
    if switch == 0:
        total = reservoir + hold
        scale = _decay(duration, source * total) / total
        return (reservoir * scale, hold * scale, reservoir * scale, hold * scale)
    b = 1 / (switch * reservoir)
    c = 1 / (switch * hold)
    source_rate = 1 / (source * reservoir)
    a = source_rate + b
    gap = math.hypot(a - c, 2 * math.sqrt(b * c))
    fast = (a + c + gap) / 2
    slow = source_rate * (c / fast)  # det/fast avoids subtracting two large rates
    e_slow = math.exp(-duration * slow)
    e_fast = math.exp(-duration * fast)
    # Stable when the diagonal rates differ by many orders of magnitude.
    factor = e_slow * (-math.expm1(-duration * gap)) / gap
    return (
        e_fast + max(0.0, c - slow) * factor,
        b * factor,
        c * factor,
        e_fast + max(0.0, a - slow) * factor,
    )


def charge_fraction(source, switch, reservoir, hold, aperture, conversion, period, dummy, retain):
    """Retained residual per volt of initial mismatch, including repeated pin droop.

    The pin has its own local reservoir, while the ADC hold capacitor is shared.
    All intervals are seconds. Return None if the requested schedule cannot repeat.
    """
    visits = 2 if dummy else 1
    if period < visits * (aperture + conversion) * (1 - 1e-12):
        return None
    a, b, c, d = acquisition_matrix(source, switch, reservoir, hold, aperture)
    tau_pin = source * reservoir
    if dummy:
        gap = _decay(conversion, tau_pin)
        # The second visit starts from the discarded sample, or a fresh precharge.
        carry_pin, carry_hold = (c, d) if retain else (0.0, 1.0)
        a, b, c, d = (
            a * a * gap + b * carry_pin,
            a * b * gap + b * carry_hold,
            c * a * gap + d * carry_pin,
            c * b * gap + d * carry_hold,
        )
    off = max(0.0, period - (visits * aperture + (visits - 1) * conversion))
    recover = _decay(off, tau_pin)
    # One period maps initial pin error x to recover*(a*x + b*step).
    denominator = (1 - a) + a * (-math.expm1(-off / tau_pin) if tau_pin else 1.0)
    pin_error = min(1.0, recover * b / denominator) if denominator > 0 else 1.0
    return min(1.0, max(0.0, c * pin_error + d))


def first_sample(source, switch, reservoir, hold, aperture, bits):
    """A rested pin and a full-scale mismatch on CH. Inputs in SI, return LSB and s."""
    steps = 1 << bits

    def error(t):
        return steps * acquisition_matrix(source, switch, reservoir, hold, t)[3]

    residual = error(aperture)
    if error(0.0) <= 0.5:
        return residual, 0.0
    if not reservoir or not source:
        return residual, (bits + 1) * math.log(2) * (source + switch) * hold

    # At fixed source, d(t) is a positive weighted sum of decaying exponentials.
    # Start with a short bracket to keep precision even for very large Cpin / CH.
    lo = 0.0
    hi = (source + switch) * hold
    while error(hi) > 0.5:
        lo, hi = hi, 2 * hi
    for _ in range(44):
        mid = (lo + hi) / 2
        if error(mid) > 0.5:
            lo = mid
        else:
            hi = mid
    return residual, hi
