"""What a count of consumption comes back as."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from app.modules.usage.models import UsageEventType, UsageUnit


@dataclass(frozen=True, slots=True)
class UsageTotal:
    """How much of one meter was consumed in a window."""

    event_type: UsageEventType
    unit: UsageUnit
    quantity: int
    events: int


@dataclass(frozen=True, slots=True)
class UsagePoint:
    """One day of one meter, for a chart."""

    day: datetime
    event_type: UsageEventType
    quantity: int


@dataclass(frozen=True, slots=True)
class TenantUsageTotal:
    """One workspace's consumption of one meter, for the platform view."""

    tenant_id: uuid.UUID
    event_type: UsageEventType
    unit: UsageUnit
    quantity: int
    events: int


__all__ = ["TenantUsageTotal", "UsagePoint", "UsageTotal"]
