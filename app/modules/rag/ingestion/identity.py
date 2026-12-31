"""What makes two uploads the same document."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Final


def content_hash(text: str) -> str:
    """SHA-256 of the text, hex encoded.

    Computed over the extracted text rather than the uploaded bytes so that the
    same content submitted as a file and as a paste is recognised as the same
    document.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_FILENAME_SPACE: Final = re.compile(r"\s+")


def derive_source_key(source_key: str | None, filename: str | None) -> str | None:
    """The document's stable identity in its knowledge base (RQ-07).

    An explicit key wins; otherwise the filename, NFC-normalised, case-folded
    and with whitespace collapsed, so `Pricing.PDF` and `pricing.pdf` are one
    document. No key at all leaves identity to the content hash.
    """
    chosen = source_key if source_key is not None else filename
    if chosen is None:
        return None
    key = _FILENAME_SPACE.sub(" ", unicodedata.normalize("NFC", chosen)).strip().casefold()
    return key[:300] or None


__all__ = ["content_hash"]
