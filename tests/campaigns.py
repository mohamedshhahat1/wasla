"""Every campaign operation of one workspace in one object, for tests.

The application keeps them apart: a route takes the one part it needs and the
worker takes `CampaignSending`. A test usually composes, targets and schedules
what it then sends.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.public import EntitlementService
from app.modules.campaigns.services.campaign_audience import CampaignAudience
from app.modules.campaigns.services.campaign_composition import (
    DEFAULT_HEADER_MEDIA_MAX_FILES,
    CampaignComposition,
)
from app.modules.campaigns.services.campaign_header_upload import DEFAULT_HEADER_UPLOADS_PER_MINUTE
from app.modules.campaigns.services.campaign_lifecycle import CampaignLifecycle
from app.modules.campaigns.services.campaign_reports import CampaignReports
from app.modules.campaigns.services.campaign_sending import CampaignSending
from app.modules.campaigns.services.campaign_test_sending import CampaignTestSending
from app.modules.channels.public import MessagingLimitService
from app.modules.conversations.public import MessagingService
from app.shared.storage.storage import MediaStorage


class CampaignService(
    CampaignReports,
    CampaignComposition,
    CampaignAudience,
    CampaignTestSending,
    CampaignLifecycle,
    CampaignSending,
):
    """Reads, composes, targets, tests, schedules and sends."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        messaging: MessagingService | None = None,
        entitlements: EntitlementService | None = None,
        default_plan_code: str | None = None,
        provider_unreachable_pause: timedelta | None = None,
        storage: MediaStorage | None = None,
        header_media_refresh: timedelta | None = None,
        limits: MessagingLimitService | None = None,
        contact_cap_interval: timedelta | None = None,
        parameter_max_chars: int | None = None,
        header_media_max_files: int = DEFAULT_HEADER_MEDIA_MAX_FILES,
        header_uploads_per_minute: int = DEFAULT_HEADER_UPLOADS_PER_MINUTE,
    ) -> None:
        CampaignReports.__init__(self, session=session, tenant_id=tenant_id)
        CampaignComposition.__init__(
            self,
            session=session,
            tenant_id=tenant_id,
            parameter_max_chars=parameter_max_chars,
            header_media_max_files=header_media_max_files,
        )
        CampaignAudience.__init__(
            self, session=session, tenant_id=tenant_id, parameter_max_chars=parameter_max_chars
        )
        CampaignTestSending.__init__(
            self,
            session=session,
            tenant_id=tenant_id,
            parameter_max_chars=parameter_max_chars,
            header_media_refresh=header_media_refresh,
        )
        CampaignLifecycle.__init__(
            self, session=session, tenant_id=tenant_id, entitlements=entitlements, limits=limits
        )
        # Last: its eligibility is the one that knows the plan, and it serves
        # the questions the two before it ask as well.
        CampaignSending.__init__(
            self,
            session=session,
            tenant_id=tenant_id,
            messaging=messaging,
            default_plan_code=default_plan_code,
            provider_unreachable_pause=provider_unreachable_pause,
            storage=storage,
            header_media_refresh=header_media_refresh,
            header_uploads_per_minute=header_uploads_per_minute,
            contact_cap_interval=contact_cap_interval,
        )


__all__ = ["CampaignService"]
