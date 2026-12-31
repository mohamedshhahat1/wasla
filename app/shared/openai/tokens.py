"""What a text costs in tokens, estimated without asking the model."""

from __future__ import annotations

from math import ceil
from typing import Final

CHARACTERS_PER_TOKEN: Final = 4.0
NON_ASCII_CHARACTERS_PER_TOKEN: Final = 2.0


def estimate_tokens(text: str) -> int:
    """Approximate the token cost of a string.

    Deliberately an estimate, and deliberately pessimistic on non-Latin scripts.
    It is used to decide how much history fits, never to report usage: real
    counts come back from the provider.
    """
    if not text:
        return 0

    ascii_characters = sum(1 for character in text if character.isascii())
    other_characters = len(text) - ascii_characters
    estimate = (
        ascii_characters / CHARACTERS_PER_TOKEN + other_characters / NON_ASCII_CHARACTERS_PER_TOKEN
    )
    return max(1, ceil(estimate))
