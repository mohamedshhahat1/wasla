"""What `campaigns` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `CampaignRecipient`
"""

from __future__ import annotations

from app.modules.campaigns.models.campaign import (
    CampaignRecipient,
    CampaignStopReason,
    RecipientStatus,
)
from app.modules.campaigns.reactions import pause_for_quality_review
from app.modules.campaigns.services.campaign_lifecycle import CampaignLifecycle

__all__ = [
    "CampaignLifecycle",
    "CampaignRecipient",
    "CampaignStopReason",
    "RecipientStatus",
    "pause_for_quality_review",
]
