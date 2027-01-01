"""What `campaigns` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `Campaign`
- `CampaignRecipient`
"""

from __future__ import annotations

from app.modules.campaigns.models.campaign import (
    Campaign,
    CampaignRecipient,
    CampaignStatus,
    CampaignStopReason,
    RecipientStatus,
)
from app.modules.campaigns.services.campaign_service import CampaignService

__all__ = [
    "Campaign",
    "CampaignRecipient",
    "CampaignService",
    "CampaignStatus",
    "CampaignStopReason",
    "RecipientStatus",
]
