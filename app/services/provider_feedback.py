"""Acting on what a provider says later about a message it accepted (CMP-10, CMQ-05, ADR-142).

A send Meta accepts is `sent`; Meta can still report it `failed` afterwards, and
its status webhook names why with a code. Two codes carry facts that outlive
the message:

- **131050** - the person stopped marketing messages. Meta says do not retry.
  On a campaign or marketing message it is consent evidence, recorded through
  the one opt-out writer (`record_opt_out`) on the conversation's channel,
  `via=provider_status`, exactly as the same code on a send already is.
- **135000 on a held message** - Meta's portfolio pacing dropped a message it
  held, and the portfolio "will be prevented from sending or creating
  templates while it undergoes further review" ("Business portfolio pacing",
  read 2026-10-16). The campaign the message belongs to is paused
  `meta_quality_review` for a person to resume (LIM-08); its other people are
  not failed one by one.
- **131049** - Meta's per-user marketing limit: "wait at least 24 hours before
  resending". On a marketing message the person's marketing claim is pushed
  to now, so no campaign of this workspace asks for a day (FREQ-01, LIM-08).
- **132015 / 132016 / 132001** - the template was paused, disabled or is gone.
  Template pacing holds a new marketing template's messages and, on negative
  feedback, pauses it and fails each held message with 132015 ("Template
  pacing", developers.facebook.com, read 2026-10-13; EXT-CMP-08). The registry
  is written back to `PAUSED`, as a refusal on a send already does, so the
  next campaign batch stops instead of discovering it per recipient.

The registry write-back lives here once, for both sources: a refused send
(`MessagingService`) and a later status (`ConversationService`).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditAction, AuditActorKind
from app.modules.audit.recorder import AuditTrail
from app.modules.campaigns.models.campaign import (
    Campaign,
    CampaignRecipient,
    CampaignStatus,
    CampaignStopReason,
)
from app.modules.channels.contracts import MessageOrigin
from app.modules.channels.models.whatsapp_template import TemplateCategory
from app.modules.channels.providers.whatsapp.client import MARKETING_OPTED_OUT_CODE
from app.modules.channels.repositories.template_repository import WhatsAppTemplateRepository
from app.modules.channels.services.template_service import (
    STATUS_WEBHOOK,
    TEMPLATE_WITHDRAWN,
    withdraw_template,
)
from app.modules.contacts.models.consent import OptOutSource, OptOutVia
from app.modules.contacts.services import contact_cap
from app.modules.contacts.services.opt_out import record_opt_out
from app.modules.conversations.models.conversation import Message
from app.modules.conversations.repositories.conversation_repository import ConversationRepository
from app.shared.channel import Channel
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import record_campaign_stop, record_opt_outs

logger = get_logger(__name__)

#: Meta's code for a person who stopped marketing messages, and its codes for a
#: template that may not be sent - the client's own constants, one definition.
MARKETING_OPTED_OUT: Final = MARKETING_OPTED_OUT_CODE

#: A held message dropped after Meta's portfolio review (LIM-08), and Meta's
#: per-user marketing limit (LIM-08, FREQ-01).
QUALITY_REVIEW_DROPPED: Final = 135000
MARKETING_LIMIT_PER_USER: Final = 131049


async def _is_marketing(session: AsyncSession, tenant_id: uuid.UUID, message: Message) -> bool:
    """A campaign copy, or a template the registry files as marketing."""
    if message.origin is MessageOrigin.CAMPAIGN:
        return True
    if not message.template_name or not message.template_language:
        return False
    template = await WhatsAppTemplateRepository(session, tenant_id=tenant_id).find_anywhere(
        name=message.template_name, language=message.template_language
    )
    return template is not None and template.category is TemplateCategory.MARKETING


async def _pause_for_quality_review(
    session: AsyncSession, *, tenant_id: uuid.UUID, message: Message
) -> None:
    """Pause the live campaign this message belongs to: Meta is reviewing the portfolio."""
    campaign = await session.scalar(
        select(Campaign)
        .join(CampaignRecipient, CampaignRecipient.campaign_id == Campaign.id)
        .where(
            CampaignRecipient.tenant_id == tenant_id,
            CampaignRecipient.message_id == message.id,
            Campaign.status.in_([CampaignStatus.SCHEDULED, CampaignStatus.RUNNING]),
        )
        .with_for_update(of=Campaign)
    )
    if campaign is None:
        return
    campaign.status = CampaignStatus.PAUSED
    campaign.status_reason = CampaignStopReason.META_QUALITY_REVIEW.value
    campaign.next_send_at = None
    campaign.lease_token = None
    campaign.waiting_reason = None
    campaign.resumes_at = None
    AuditTrail(session, tenant_id=tenant_id).record(
        AuditAction.CAMPAIGN_PAUSED,
        actor=None,
        actor_kind=AuditActorKind.SYSTEM,
        target_type="campaign",
        target_id=campaign.id,
        target_label=campaign.name,
        meta={"reason": CampaignStopReason.META_QUALITY_REVIEW.value},
    )
    await record_campaign_stop(CampaignStopReason.META_QUALITY_REVIEW.value)
    logger.warning(
        "campaign.paused_quality_review",
        extra={"event": "campaign.paused_quality_review", "campaign_id": str(campaign.id)},
    )


async def act_on_failed_status(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    message: Message,
    channel: Channel,
    code: int | None,
    at: datetime | None = None,
) -> None:
    """What a `failed` status with `code` means beyond this one message (CMP-10)."""
    if code is None:
        return
    if code == QUALITY_REVIEW_DROPPED and message.origin is MessageOrigin.CAMPAIGN:
        await _pause_for_quality_review(session, tenant_id=tenant_id, message=message)
        return
    if code == MARKETING_LIMIT_PER_USER and await _is_marketing(session, tenant_id, message):
        conversation = await ConversationRepository(session, tenant_id=tenant_id).get_by_id(
            message.conversation_id
        )
        if conversation is not None:
            await contact_cap.push(
                session,
                tenant_id=tenant_id,
                contact_id=conversation.contact_id,
                at=at or datetime.now(UTC),
            )
        return
    if code == MARKETING_OPTED_OUT and await _is_marketing(session, tenant_id, message):
        conversation = await ConversationRepository(session, tenant_id=tenant_id).get_by_id(
            message.conversation_id
        )
        if conversation is None:
            return
        if await record_opt_out(
            session,
            tenant_id=tenant_id,
            contact_id=conversation.contact_id,
            channel=channel,
            source=OptOutSource.CUSTOMER,
            via=OptOutVia.PROVIDER_STATUS,
            at=at or datetime.now(UTC),
        ):
            await record_opt_outs({OptOutVia.PROVIDER_STATUS.value: 1})
        return
    if code in TEMPLATE_WITHDRAWN and message.template_name and message.template_language:
        await withdraw_template(
            session,
            tenant_id=tenant_id,
            name=message.template_name,
            language=message.template_language,
            code=code,
            source=STATUS_WEBHOOK,
        )


__all__ = [
    "MARKETING_OPTED_OUT",
    "act_on_failed_status",
]
