"""Sending a campaign's message to one person before its audience (PG-09)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import (
    AuditAction,
    AuditTrail,
)
from app.modules.campaigns.models.campaign import (
    Campaign,
    CampaignStatus,
    CampaignTestSend,
)
from app.modules.campaigns.repositories.campaign_repository import (
    CampaignRepository,
)
from app.modules.campaigns.services.campaign_eligibility import (
    HEADER_MEDIA_NOT_STORED_CODE,
    CampaignEligibility,
)
from app.modules.campaigns.services.campaign_header_upload import DEFAULT_HEADER_MEDIA_REFRESH
from app.modules.campaigns.services.campaign_rendering import (
    CampaignRendering,
    header_parameter,
    personal,
    upload_name,
)
from app.modules.channels.contracts import MessageOrigin
from app.modules.channels.public import (
    LIMIT_UNKNOWN_CODE,
    CampaignParameters,
    HeaderFileParameter,
    MessagingLimitUnknownError,
    PortfolioLimitReachedError,
    parameter_refusal,
    parameter_spec,
    require_template,
    send_components,
)
from app.modules.contacts.public import (
    accepts_marketing,
    require_contact,
)
from app.modules.conversations.public import (
    Message,
    MessagingService,
    find_contact_conversation,
)
from app.modules.identity.public import User
from app.modules.media.public import (
    CampaignHeaderMediaService,
    HeaderMediaUnavailableError,
    find_header_file,
)
from app.modules.workspaces.public import (
    TenantRole,
)
from app.shared.database import advisory_locks
from app.shared.exceptions import (
    ConflictError,
    RateLimitedError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import (
    record_campaign_event,
)
from app.shared.storage.storage import MediaStorage

logger = get_logger(__name__)

# The test send's stable error codes (PG-09).
CAMPAIGN_NOT_TESTABLE_CODE: Final = "campaign_not_testable"

TEST_CONTACT_NO_CONVERSATION_CODE: Final = "contact_has_no_conversation"

TEST_CONTACT_OPTED_OUT_CODE: Final = "contact_opted_out"

TEST_SEND_LIMIT_CODE: Final = "test_send_limit"

PORTFOLIO_LIMIT_REACHED_CODE: Final = "portfolio_limit_reached"

# The moving window a workspace's test allowance is counted over (PG-09).
TEST_SEND_WINDOW: Final = timedelta(hours=24)


class CampaignTestSending:
    """Sends one workspace's campaigns to one chosen person."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        header_media_refresh: timedelta | None = None,
        parameter_max_chars: int | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._header_refresh = (
            header_media_refresh
            if header_media_refresh is not None
            else DEFAULT_HEADER_MEDIA_REFRESH
        )
        self._campaigns = CampaignRepository(session, tenant_id=tenant_id)
        self._audit = AuditTrail(session, tenant_id=tenant_id)
        self._rendering = CampaignRendering(
            session=session, tenant_id=tenant_id, parameter_max_chars=parameter_max_chars
        )
        self._eligibility = CampaignEligibility(session=session, tenant_id=tenant_id)

    async def send_test(
        self,
        campaign_id: uuid.UUID,
        *,
        contact_id: uuid.UUID,
        actor: User,
        sender_role: TenantRole,
        messaging: MessagingService,
        storage: MediaStorage,
        per_day: int,
        now: datetime | None = None,
    ) -> Message:
        """Send this campaign's message to one contact - the admin's own (PG-09).

        The same composition a recipient gets: the one component builder, this
        contact's own values (resolved now), the header file. Sent as a
        `campaign_test` message through the same client and send path, but it
        is not a recipient: never in the list or the statistics, not under the
        per-contact cap or quiet hours. Counted in Meta's messaging limit
        like any business-initiated send outside the service window, and
        refused only when the portfolio has nothing left at all.

        ADR-025 holds: the contact must already have a conversation with this
        number - the admin writes to the business first. At most `per_day`
        tests per workspace in a moving 24 hours (429 `test_send_limit`).
        """
        moment = now or datetime.now(UTC)
        campaign = await self._campaigns.require_by_id(campaign_id)
        if campaign.status is CampaignStatus.CANCELLED:
            raise ConflictError(
                "A cancelled campaign cannot be tested.", error_code=CAMPAIGN_NOT_TESTABLE_CODE
            )
        contact = await require_contact(self._session, contact_id, tenant_id=self._tenant_id)
        conversation = await find_contact_conversation(
            self._session,
            contact_id=contact.id,
            account_id=campaign.account_id,
            tenant_id=self._tenant_id,
        )
        if conversation is None:
            raise ValidationError(
                "Write to this WhatsApp number from that phone first: a test reaches only a "
                "contact who already has a conversation with it.",
                error_code=TEST_CONTACT_NO_CONVERSATION_CODE,
            )
        if not await accepts_marketing(
            self._session, contact.id, conversation.channel, tenant_id=self._tenant_id
        ):
            raise ValidationError(
                "This contact has opted out of marketing messages.",
                error_code=TEST_CONTACT_OPTED_OUT_CODE,
            )
        template = await require_template(
            self._session, campaign.template_id, tenant_id=self._tenant_id
        )
        spec = parameter_spec(template.components)
        refused = (
            parameter_refusal(
                spec,
                CampaignParameters.from_campaign(
                    campaign.variables,
                    campaign.template_parameters,
                    header_file_kind=await self._eligibility.header_file_kind(campaign),
                ),
            )
            if spec is not None
            else None
        )
        if spec is None or refused is not None:
            raise refused or ValidationError("This template's components are not known yet.")

        # The header file first, outside any lock (ADR-093): the campaign's
        # own id while it is fresh, otherwise uploaded for this test - and
        # never written onto the campaign, whose upload is the worker's.
        header_file = await self._test_header_file(campaign, messaging=messaging, storage=storage)

        # The allowance and the record as one step.
        await self._session.execute(
            select(
                func.pg_advisory_xact_lock(
                    advisory_locks.CAMPAIGN_TEST_SENDS, self._tenant_id.int & 0x7FFFFFFF
                )
            )
        )
        since = moment - TEST_SEND_WINDOW
        recent = list(
            (
                await self._session.execute(
                    select(CampaignTestSend.created_at)
                    .where(
                        CampaignTestSend.tenant_id == self._tenant_id,
                        CampaignTestSend.created_at > since,
                    )
                    .order_by(CampaignTestSend.created_at, CampaignTestSend.id)
                )
            ).scalars()
        )
        if len(recent) >= per_day:
            reset_at = recent[0] + TEST_SEND_WINDOW
            raise RateLimitedError(
                f"A workspace may send {per_day} campaign tests in 24 hours.",
                error_code=TEST_SEND_LIMIT_CODE,
                details={"reset_at": reset_at.isoformat()},
            )
        record = CampaignTestSend(
            tenant_id=self._tenant_id,
            campaign_id=campaign.id,
            contact_id=contact.id,
            sent_by_id=actor.id,
        )
        self._session.add(record)
        await self._session.flush()

        renderer = await self._rendering.renderer(campaign)
        rendered = (
            renderer((await self._rendering.facts([contact]))[contact.id])
            if renderer is not None
            else None
        )
        components = send_components(
            spec,
            personal(
                CampaignParameters.from_campaign(
                    campaign.variables, campaign.template_parameters, header_file=header_file
                ),
                rendered,
            ),
        )
        try:
            message = await messaging.send_template(
                conversation_id=conversation.id,
                name=template.name,
                language=template.language,
                components=components,
                sent_by_id=actor.id,
                origin=MessageOrigin.CAMPAIGN_TEST,
                sender_role=sender_role,
                campaign_id=campaign.id,
            )
        except PortfolioLimitReachedError as error:
            raise ConflictError(
                "This business has reached its WhatsApp messaging limit for now.",
                error_code=PORTFOLIO_LIMIT_REACHED_CODE,
                details={"available_at": error.resumes_at.isoformat()},
            ) from error
        except MessagingLimitUnknownError as error:
            raise ValidationError(
                "This number's WhatsApp messaging limit has not been read yet.",
                error_code=LIMIT_UNKNOWN_CODE,
            ) from error
        record.message_id = message.id
        self._audit.record(
            AuditAction.CAMPAIGN_TEST_SENT,
            actor=actor,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
            meta={"contact_id": str(contact.id)},
        )
        logger.info(
            "campaign.test_sent",
            extra={"campaign_id": str(campaign.id), "message_id": str(message.id)},
        )
        await record_campaign_event("test_sent")
        return message

    async def _test_header_file(
        self, campaign: Campaign, *, messaging: MessagingService, storage: MediaStorage
    ) -> HeaderFileParameter | None:
        if campaign.header_media_id is None:
            return None
        asset = await find_header_file(
            self._session, campaign.header_media_id, tenant_id=self._tenant_id
        )
        if asset is None:
            raise ValidationError(
                "This campaign's header file is gone.", error_code=HEADER_MEDIA_NOT_STORED_CODE
            )
        now = datetime.now(UTC)
        if (
            campaign.header_provider_media_id is not None
            and campaign.header_provider_account_id == campaign.account_id
            and campaign.header_provider_uploaded_at is not None
            and now - campaign.header_provider_uploaded_at < self._header_refresh
        ):
            return header_parameter(asset, campaign.header_provider_media_id)
        loader = CampaignHeaderMediaService(
            session=self._session, tenant_id=self._tenant_id, storage=storage
        )
        try:
            header_bytes = await loader.load_for_upload(asset)
        except HeaderMediaUnavailableError as error:
            raise ValidationError(
                "This campaign's header file is not stored. Upload it again.",
                error_code=HEADER_MEDIA_NOT_STORED_CODE,
            ) from error
        provider_media_id = await messaging.upload_header_file(
            connection_id=campaign.account_id,
            content=header_bytes.content,
            mime_type=header_bytes.mime_type,
            filename=upload_name(asset),
        )
        return header_parameter(asset, provider_media_id)


__all__ = [
    "CAMPAIGN_NOT_TESTABLE_CODE",
    "PORTFOLIO_LIMIT_REACHED_CODE",
    "TEST_CONTACT_NO_CONVERSATION_CODE",
    "TEST_CONTACT_OPTED_OUT_CODE",
    "TEST_SEND_LIMIT_CODE",
    "TEST_SEND_WINDOW",
    "CampaignTestSending",
]
