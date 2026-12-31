"""Data access for analytics events.

Writes are staged, never committed, exactly as usage is: an event describes
something that happened in the caller's transaction, so it lives or dies with
it. A handoff that rolled back did not happen.

Reads are aggregates. The one exception is the per-conversation history, which
is genuinely a list of rows - "why did this conversation end up with a person"
is answered by reading them, not by counting them.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.modules.analytics.models import AnalyticsEventType, AnalyticsSource


@dataclass(frozen=True, slots=True)
class EventCount:
    """How many of one kind of event, from one kind of source."""

    event_type: AnalyticsEventType
    source: AnalyticsSource
    count: int
