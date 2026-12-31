"""Text a person wrote, as one line of a message."""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Final

_SPACES: Final = re.compile(r"[ \t\r\n]+")


def one_line(value: Any) -> str:
    """One line, single spaces, no control characters, trimmed (PER-05); None is empty."""
    if value is None:
        return ""
    text = _SPACES.sub(" ", str(value))
    return "".join(char for char in text if unicodedata.category(char) != "Cc").strip()


__all__ = ["one_line"]
