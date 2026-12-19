"""Engineering quantities at the form boundary. Project files always use field units."""

from decimal import Decimal
import math
import re

_PREFIX = {"f": -15, "p": -12, "n": -9, "µ": -6, "m": -3, "": 0, "k": 3, "M": 6, "G": 9}
_UNITS = {"F", "V", "W", "H", "s", "Hz", "Ω", "A", "C", "J", "Vrms", "ARMS", "Vp-p"}
_NUMBER = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(.*)")


def _unit(text):
    return (
        re.sub("ohms?", "Ω", "".join(text.split()), flags=re.I)
        .replace("μ", "µ")
        .replace("u", "µ")
        .replace("℃", "°C")
    )


def _split(unit):
    if unit in _UNITS:
        return unit, 0
    if unit[:1] in _PREFIX and unit[1:] in _UNITS:
        return unit[1:], _PREFIX[unit[:1]]
    return unit, 0


def quantity(text, unit):
    """A bare value uses the displayed unit. Never guess a missing dimension."""
    match = _NUMBER.fullmatch(text.strip().replace("−", "-"))
    if not match:
        raise ValueError("请填写有限数值，可附单位。")
    value, suffix = match.groups()
    scale = 0
    if suffix:
        actual, power = _split(_unit(suffix))
        expected, base = _split(_unit(unit))
        if actual != expected or not expected or expected == "—":
            raise ValueError(f"单位不匹配，应为 {unit}。" if unit and unit != "—" else "只接受数值。")
        scale = power - base
    try:
        decimal = Decimal(value)
        number = float(decimal.scaleb(scale)) if scale else float(value)
    except ArithmeticError:
        raise ValueError("数值超出可计算范围。") from None
    if not math.isfinite(number) or (number == 0 and decimal):
        raise ValueError("数值超出可计算范围。")
    return number
