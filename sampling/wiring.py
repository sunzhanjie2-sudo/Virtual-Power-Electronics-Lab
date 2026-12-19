"""Verify the rendered sheet against the electrical graph, without a SPICE dependency."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Placement:
    kind: str
    pins: tuple
    value: str
    options: str
    prefix: str | None


def verify(sheet, network, sampling=None):
    """Compare complete pin partitions, not just the number of nets or the net labels.

    The sheet already splits T-junctions into actual vertices. Crossing interiors
    must never be joined. Shunts are inserted before the voltage source/L1 or
    after L2, with one distinct Kelvin net per physical resistance.
    """
    expected = {p.ref: (p.kind, p.nodes) for p in network.parts.values()}
    if sampling:
        for ref, group in sampling.shunts.items():
            kind, pins = expected[ref]
            first = not ref.startswith("L2_")
            port = pins[0 if first else 1]
            for i, tag in reversed(list(enumerate(group.values()))):
                kelvin = f"K_{ref}_{i}"
                expected["RSH_" + tag] = ("res", (port, kelvin) if first else (kelvin, port))
                port = kelvin
            expected[ref] = (kind, (port, pins[1]) if first else (pins[0], port))

    extra = sheet.symbols.keys() ^ expected.keys()
    if extra:
        raise ValueError("功率图与模型的位号不一致　" + ", ".join(sorted(extra)))
    parents = {}

    def root(p):
        while p in parents:
            p = parents[p]
        return p

    def join(a, b):
        a, b = root(a), root(b)
        if a != b:
            parents[b] = a

    segments = sheet.segments()
    for a, b in segments:
        join(a, b)
    for pt, name in sheet.flags.items():
        join(name, pt)
    by_pin, by_net = {}, {}

    def assign(point, net, owner):
        group = root(point)
        if group in by_pin and by_pin[group] != net:
            raise ValueError(f"功率图短接　{owner} 的 {net} 与 {by_pin[group]} 相连。")
        if net in by_net and by_net[net] != group:
            raise ValueError(f"功率图断线　{owner} 未接入 {net}。")
        by_pin[group] = net
        by_net[net] = group

    for pt, net in sheet.flags.items():
        assign(pt, net, str(pt))
    for ref, (kind, nodes) in expected.items():
        symbol = sheet.symbols[ref]
        if kind != symbol.kind or len(nodes) != len(symbol.pins):
            raise ValueError(f"功率图器件类型或脚数不符　{ref}")
        for i, (pt, net) in enumerate(zip(symbol.pins, nodes), 1):
            assign(pt, net, f"{ref}.{i}")
    return {seg: by_pin[root(seg[0])] for seg in segments if root(seg[0]) in by_pin}
