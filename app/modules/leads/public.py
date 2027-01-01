"""What `leads` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `Lead`
"""

from __future__ import annotations

from app.modules.leads.access import find_lead
from app.modules.leads.models import TERMINAL_STATUSES, ActorKind, Lead, LeadStatus
from app.modules.leads.service import MAX_BUDGET as LEAD_MAX_BUDGET
from app.modules.leads.service import MAX_EMAIL_LENGTH as LEAD_MAX_EMAIL_LENGTH
from app.modules.leads.service import MAX_INTEREST_LENGTH as LEAD_MAX_INTEREST_LENGTH
from app.modules.leads.service import MAX_NAME_LENGTH as LEAD_MAX_NAME_LENGTH
from app.modules.leads.service import MAX_PHONE_LENGTH as LEAD_MAX_PHONE_LENGTH
from app.modules.leads.service import ExtractedLead, LeadService

__all__ = [
    "LEAD_MAX_BUDGET",
    "LEAD_MAX_EMAIL_LENGTH",
    "LEAD_MAX_INTEREST_LENGTH",
    "LEAD_MAX_NAME_LENGTH",
    "LEAD_MAX_PHONE_LENGTH",
    "TERMINAL_STATUSES",
    "ActorKind",
    "ExtractedLead",
    "Lead",
    "LeadService",
    "LeadStatus",
    "find_lead",
]
