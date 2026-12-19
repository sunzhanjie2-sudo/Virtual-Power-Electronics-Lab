"""Regenerate the two inline help illustrations and, optionally, standalone SVGs."""

import argparse
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sampling.architecture_map import VIEWS, svg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional directory for the standalone SVG files")
    args = parser.parse_args()
    path = ROOT / "sampling/assets/help/architecture.html"
    source = result = path.read_text(encoding="utf-8")
    for key, title in VIEWS.items():
        marker = f"<!-- map:{key} -->"
        result, count = re.subn(
            marker + r".*?<!-- /map -->",
            lambda _: marker + "\n" + svg(key, inline=True) + "\n<!-- /map -->",
            result,
            flags=re.S,
        )
        if count != 1:
            raise ValueError(f"Expected exactly one {key} illustration")
        if args.output:
            args.output.mkdir(parents=True, exist_ok=True)
            (args.output / (title + ".svg")).write_text(svg(key), encoding="utf-8")
    if result != source:
        path.write_text(result, encoding="utf-8")


if __name__ == "__main__":
    main()
