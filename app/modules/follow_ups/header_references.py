"""Which header files a pending follow-up still needs."""

from __future__ import annotations

from sqlalchemy import ColumnElement, exists

from app.modules.follow_ups.models.follow_up import FollowUp, FollowUpStatus
from app.modules.media.models.header_files import CampaignHeaderMedia


def named_by_pending_follow_up() -> ColumnElement[bool]:
    """A waiting follow-up names the file: SQL over `CampaignHeaderMedia`."""
    # A follow-up template waiting to be sent with the file (HMT-03).
    return exists().where(
        FollowUp.tenant_id == CampaignHeaderMedia.tenant_id,
        FollowUp.header_media_id == CampaignHeaderMedia.id,
        FollowUp.status == FollowUpStatus.PENDING,
    )
