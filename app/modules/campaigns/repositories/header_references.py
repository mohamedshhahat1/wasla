"""Which header files a live campaign still needs."""

from __future__ import annotations

from sqlalchemy import ColumnElement, exists, or_

from app.modules.campaigns.models.campaign import Campaign, CampaignRecipient, CampaignStatus
from app.modules.media.models.header_files import CampaignHeaderMedia

# The campaigns whose header file retention must keep (HM-07): anything that
# may still send. A completed, cancelled or failed campaign's file follows
# ordinary retention - a failed campaign is resumable, but resuming one whose
# file has been purged pauses it `header_media_unavailable`, which says why.
LIVE_CAMPAIGN_STATUSES: frozenset[CampaignStatus] = frozenset(
    {
        CampaignStatus.DRAFT,
        CampaignStatus.SCHEDULED,
        CampaignStatus.RUNNING,
        CampaignStatus.PAUSED,
    }
)


def named_by_live_campaign() -> ColumnElement[bool]:
    """A campaign that may still send names the file: SQL over `CampaignHeaderMedia`."""
    # The campaign's own file, or one its rules froze on a recipient (HMR-03).
    own = exists().where(
        Campaign.tenant_id == CampaignHeaderMedia.tenant_id,
        Campaign.header_media_id == CampaignHeaderMedia.id,
        Campaign.status.in_(LIVE_CAMPAIGN_STATUSES),
    )
    recipients = exists().where(
        CampaignRecipient.tenant_id == CampaignHeaderMedia.tenant_id,
        CampaignRecipient.header_media_id == CampaignHeaderMedia.id,
        Campaign.tenant_id == CampaignRecipient.tenant_id,
        Campaign.id == CampaignRecipient.campaign_id,
        Campaign.status.in_(LIVE_CAMPAIGN_STATUSES),
    )
    return or_(own, recipients)


__all__ = ["LIVE_CAMPAIGN_STATUSES", "named_by_live_campaign"]
