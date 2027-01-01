"""What a count of events comes back as."""

from __future__ import annotations

from dataclasses import dataclass

from app.modules.analytics.models import AnalyticsEventType, AnalyticsSource


@dataclass(frozen=True, slots=True)
class EventCount:
    """How many of one kind of event, from one kind of source."""

    event_type: AnalyticsEventType
    source: AnalyticsSource
    count: int


__all__ = ["EventCount"]
