"""What the media library asks of the modules above it."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import ColumnElement

from app.shared.ports import Port

#: Whether something still needs a header file: SQL over the `CampaignHeaderMedia`
#: row of the query it is put in, so a sweep asks in the statement that locks it.
StillNamed = Callable[[], ColumnElement[bool]]

named_by_campaign: Port[StillNamed] = Port("media.named_by_campaign")
named_by_follow_up: Port[StillNamed] = Port("media.named_by_follow_up")
