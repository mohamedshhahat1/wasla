"""What `analytics` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `AnalyticsEvent`
"""

from __future__ import annotations

from app.modules.analytics.access import conversation_events, event_counts
from app.modules.analytics.models import AnalyticsEvent, AnalyticsEventType, AnalyticsSource
from app.modules.analytics.recorder import AnalyticsRecorder
from app.modules.analytics.totals import EventCount

__all__ = [
    "AnalyticsEvent",
    "AnalyticsEventType",
    "AnalyticsRecorder",
    "AnalyticsSource",
    "EventCount",
    "conversation_events",
    "event_counts",
]
