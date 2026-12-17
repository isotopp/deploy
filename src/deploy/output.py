from __future__ import annotations

import json
import sys
from contextlib import suppress
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, TextIO

from .credentials import hide_credentials


def say(text: str, stream: TextIO | None = None, *, end: str = "\n") -> None:
    """Print progress. A terminal that has gone must not stop a command halfway."""
    with suppress(OSError):
        print(text, file=stream, end=end)


def warn(text: str) -> None:
    say(f"warning: {text}", sys.stderr)


def _normalize(value: Any) -> Any:
    if is_dataclass(value):
        return _normalize(asdict(value))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {
            key: hide_credentials(item)
            if key == "source" and isinstance(item, str)
            else _normalize(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_normalize(item) for item in value]
    return value


def printable(text: str) -> str:
    """Escape what a terminal would obey, hide or draw as another character."""
    return "".join(
        character if " " <= character <= "~" else ascii(character)[1:-1]
        for character in text.replace("\t", "    ")
    )


def escape_controls(text: str) -> str:
    """Escape what a terminal would obey or hide. Letters of all languages stay readable."""
    return "".join(char if char.isprintable() else printable(char) for char in text)


def dump_json(value: Any) -> str:
    """Format a value for people and scripts, without the credentials of a project's source."""
    return json.dumps(_normalize(value), indent=2, sort_keys=True)
