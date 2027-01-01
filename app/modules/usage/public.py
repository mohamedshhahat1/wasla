"""What `usage` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `UsageEvent`
"""

from __future__ import annotations

from app.modules.usage.access import (
    platform_usage_totals,
    record_ai_turn,
    usage_by_workspace,
    usage_totals,
)
from app.modules.usage.models import UsageEvent, UsageEventType
from app.modules.usage.service import (
    AI_PURPOSE_AGENT,
    AI_PURPOSE_RERANK,
    AI_PURPOSE_SENTIMENT,
    EMBEDDING_PURPOSE_INGEST,
    EMBEDDING_PURPOSE_QUERY,
    UsageRecorder,
    UsageSummary,
    UsageWindow,
)
from app.modules.usage.service import resolve_window as resolve_usage_window
from app.modules.usage.service import summarise as summarise_usage
from app.modules.usage.totals import TenantUsageTotal, UsageTotal

__all__ = [
    "AI_PURPOSE_AGENT",
    "AI_PURPOSE_RERANK",
    "AI_PURPOSE_SENTIMENT",
    "EMBEDDING_PURPOSE_INGEST",
    "EMBEDDING_PURPOSE_QUERY",
    "TenantUsageTotal",
    "UsageEvent",
    "UsageEventType",
    "UsageRecorder",
    "UsageSummary",
    "UsageTotal",
    "UsageWindow",
    "platform_usage_totals",
    "record_ai_turn",
    "resolve_usage_window",
    "summarise_usage",
    "usage_by_workspace",
    "usage_totals",
]
