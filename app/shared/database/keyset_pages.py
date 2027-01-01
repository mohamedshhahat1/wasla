"""One page of a newest-first listing, and the cursor that resumes it."""

from __future__ import annotations

import base64
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.shared.exceptions import ValidationError


@dataclass(frozen=True, slots=True)
class Page[T]:
    """One page of a keyset-ordered listing and the cursor for the next."""

    items: list[T]
    next_cursor: str | None


def encode_cursor(moment: datetime, row_id: uuid.UUID) -> str:
    """An opaque position after `(created_at, id)` in newest-first order."""
    raw = f"{moment.isoformat()}|{row_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """The position a cursor names; a malformed one is a validation error."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        moment, row_id = base64.urlsafe_b64decode(padded).decode().split("|", 1)
        return datetime.fromisoformat(moment), uuid.UUID(row_id)
    except (ValueError, UnicodeDecodeError) as error:
        raise ValidationError("That cursor is not valid.") from error


class _Listed(Protocol):
    """A row a listing can be ordered and resumed by."""

    @property
    def id(self) -> uuid.UUID: ...
    @property
    def created_at(self) -> datetime: ...


def page_of[T: _Listed](rows: list[T], limit: int) -> Page[T]:
    if len(rows) <= limit:
        return Page(items=rows, next_cursor=None)
    last = rows[limit - 1]
    return Page(items=rows[:limit], next_cursor=encode_cursor(last.created_at, last.id))


__all__ = ["Page", "decode_cursor", "encode_cursor", "page_of"]
