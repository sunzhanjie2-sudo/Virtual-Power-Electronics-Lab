"""Native sampling and protection design workspace."""

from functools import lru_cache
import json
from pathlib import Path


@lru_cache(maxsize=1)
def release_history():
    """Read the history shipped with this installation, newest release first."""
    source = Path(__file__).with_name("assets") / "release_history.json"
    return tuple(json.loads(source.read_text(encoding="utf-8-sig"))["releases"])


__version__ = release_history()[0]["version"]
