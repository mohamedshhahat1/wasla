"""What `audit` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `AuditLog`
"""

from __future__ import annotations

from app.modules.audit.access import campaign_activity, latest_entries_about
from app.modules.audit.models import AuditAction, AuditActorKind, AuditLog
from app.modules.audit.recorder import AuditTrail

__all__ = [
    "AuditAction",
    "AuditActorKind",
    "AuditLog",
    "AuditTrail",
    "campaign_activity",
    "latest_entries_about",
]
