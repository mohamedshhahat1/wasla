"""Who a campaign goes to, and what each of them would read.

**Only people who wrote to this business.** The audience is built from
conversations on the sending number. There is no route that uploads a list of
phone numbers, and that absence is the anti-spam boundary rather than a missing
feature.

Opt-out is part of the base population, not a filter a caller can omit, and it is
checked again at send time.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import (
    AuditAction,
    AuditTrail,
)
from app.modules.billing.public import (
    LimitKey,
    hold_limit_lock,
)
from app.modules.campaigns.models.campaign import (
    Campaign,
    CampaignStatus,
    HeaderMediaMode,
)
from app.modules.campaigns.repositories.campaign_repository import (
    AudienceFilter,
    AudienceRepository,
    CampaignRecipientRepository,
    CampaignRepository,
)
from app.modules.campaigns.rules.personalisation import (
    Rendered,
    fill,
)
from app.modules.campaigns.services.campaign_rendering import (
    CampaignRendering,
    button_texts,
    header_file_for,
    personal,
    template_header_text,
)
from app.modules.campaigns.services.campaign_segment_service import CampaignSegmentService, narrowed
from app.modules.channels.public import (
    CampaignParameters,
    parameter_spec,
    require_template,
    require_whatsapp_account,
)
from app.modules.identity.public import User
from app.shared.exceptions import (
    NotFoundError,
    ValidationError,
)
from app.shared.observability.logging import get_logger

logger = get_logger(__name__)

# How large an audience one campaign may hold. Not a licence to send that many —
# the rate limit governs that — but a bound on how much one materialisation
# writes in a single transaction, and a number a workspace has to ask to exceed.
MAX_AUDIENCE_SIZE: Final = 50_000


@dataclass(frozen=True, slots=True)
class MessagePreview:
    """What one person would receive (PER-04)."""

    contact_id: uuid.UUID
    header: str | None
    body: str
    buttons: tuple[str, ...]
    body_fallbacks: tuple[int, ...]
    header_fallbacks: tuple[int, ...]
    header_media_id: uuid.UUID | None = None


class CampaignAudience:
    """Chooses who a campaign of one workspace goes to."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        parameter_max_chars: int | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._campaigns = CampaignRepository(session, tenant_id=tenant_id)
        self._recipients = CampaignRecipientRepository(session, tenant_id=tenant_id)
        self._segments = CampaignSegmentService(session, tenant_id=tenant_id)
        self._audience = AudienceRepository(session, tenant_id=tenant_id)
        self._audit = AuditTrail(session, tenant_id=tenant_id)
        self._rendering = CampaignRendering(
            session=session, tenant_id=tenant_id, parameter_max_chars=parameter_max_chars
        )

    async def preview_audience(
        self,
        *,
        account_id: uuid.UUID,
        filters: AudienceFilter,
        segment_id: uuid.UUID | None = None,
    ) -> int:
        """How many people this filter - over a saved segment's rules - would reach.

        Nothing is written.
        """
        await require_whatsapp_account(self._session, account_id, tenant_id=self._tenant_id)
        if segment_id is not None:
            filters = narrowed(
                await self._segments.for_audience(segment_id, account_id=account_id), filters
            )
        return await self._audience.count_eligible(account_id=account_id, filters=filters)

    async def set_audience(
        self,
        *,
        campaign_id: uuid.UUID,
        filters: AudienceFilter,
        actor: User | None = None,
        segment_id: uuid.UUID | None = None,
    ) -> Campaign:
        """Materialise the recipient list.

        Written out now rather than computed as the campaign runs. A lazy
        audience would change under the campaign's feet — a contact who writes
        in halfway through drops out of a filter defined by silence — and nobody
        could answer "who was this sent to" afterwards.

        Draft only. Rebuilding the list of a campaign that has already sent to
        some of it would either duplicate those people or silently drop them.

        **Draft under the row lock, and under the allowance's lock** (CMP-04,
        ADR-136). The status was an unlocked read, so a wider audience could
        commit after another admin had scheduled - and reserved for - the
        narrower one, leaving a scheduled campaign owing more than it had
        reserved (audit P11b: 200 pending against 10). `schedule()` locks the
        same row, so the two are ordered: materialised first, the schedule
        counts every recipient; scheduled first, this is refused.
        """
        campaign = await self._campaigns.lock_by_id(campaign_id)
        if campaign.status is not CampaignStatus.DRAFT:
            raise ValidationError("An audience can only be set while the campaign is a draft.")
        if segment_id is not None:
            # The segment's rules, narrowed by the filters given with it, are
            # copied onto the campaign below (PG-06): a later edit of the
            # segment changes nothing here.
            filters = narrowed(
                await self._segments.for_audience(segment_id, account_id=campaign.account_id),
                filters,
            )
        campaign.audience_segment_id = segment_id
        # The campaign allowance's lock, taken after the row's as `schedule`
        # takes them, so nothing that reads promised recipients interleaves.
        await hold_limit_lock(
            self._session, tenant_id=self._tenant_id, key=LimitKey.PERIOD_CAMPAIGN_MESSAGES
        )

        members = await self._audience.list_eligible_members(
            account_id=campaign.account_id,
            filters=filters,
            limit=MAX_AUDIENCE_SIZE + 1,
        )
        if len(members) > MAX_AUDIENCE_SIZE:
            raise ValidationError(
                f"This audience is larger than {MAX_AUDIENCE_SIZE:,} contacts. "
                "Narrow it before sending."
            )

        already = await self._recipients.existing_contact_ids(campaign.id)
        # Each person's own values, resolved now and written down with them
        # (PER-02): what this campaign will send them, whatever changes later.
        renderer = await self._rendering.renderer(campaign)
        per_recipient = campaign.header_media_mode == HeaderMediaMode.PER_RECIPIENT.value
        facts = (
            await self._rendering.facts(
                [contact for contact, _ in members if contact.id not in already]
            )
            if renderer is not None or per_recipient
            else {}
        )
        added = 0
        for contact, participant_identity_id in members:
            if contact.id in already:
                continue
            # The exact identity this copy is addressed to (OMNI-004).
            recipient = self._recipients.create(
                campaign_id=campaign.id,
                contact_id=contact.id,
                participant_identity_id=participant_identity_id,
            )
            if renderer is not None:
                recipient.rendered_parameters = renderer(facts[contact.id]).as_dict()
            if per_recipient:
                # This person's header file, chosen now and frozen (HMR-01):
                # what the campaign will send them, whatever changes later.
                recipient.header_media_id = header_file_for(campaign, facts[contact.id])
            added += 1

        campaign.audience = filters.as_dict()
        campaign.audience_size = len(already) + added
        # Writing the list is an edit of the draft (PG-03).
        campaign.version += 1
        # Audited (CMP-14) with how many and which filters - the number of
        # hand-picked contacts, never who they are.
        summary = filters.as_dict()
        summary["contact_ids"] = len(filters.contact_ids)
        self._audit.record(
            AuditAction.CAMPAIGN_AUDIENCE_SET,
            actor=actor,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
            meta={
                "recipients": campaign.audience_size,
                "filters": summary,
                "segment_id": str(segment_id) if segment_id is not None else None,
            },
        )
        logger.info(
            "campaign.audience_set",
            extra={"campaign_id": str(campaign.id), "audience_size": campaign.audience_size},
        )
        return campaign

    async def preview_messages(
        self, campaign_id: uuid.UUID, contact_ids: Sequence[uuid.UUID]
    ) -> list[MessagePreview]:
        """What each of these people would receive (PER-04): theirs, and nobody else's.

        A contact of the campaign's written audience is shown the values
        written for them; before the audience is written, any contact of the
        eligible population is resolved now. Anybody else - another
        workspace's contact, somebody outside the audience - is not found.
        """
        campaign = await self._campaigns.require_by_id(campaign_id)
        template = await require_template(
            self._session, campaign.template_id, tenant_id=self._tenant_id
        )
        spec = parameter_spec(template.components)
        written = await self._recipients.rendered_for(campaign.id, contact_ids)
        has_audience = campaign.audience_size > 0
        renderer = await self._rendering.renderer(campaign)
        eligible = (
            {
                contact.id: contact
                for contact, _ in await self._audience.list_eligible_members(
                    account_id=campaign.account_id,
                    filters=AudienceFilter(contact_ids=tuple(contact_ids)),
                    limit=len(contact_ids) + 1,
                )
            }
            if not has_audience
            else {}
        )
        per_recipient = campaign.header_media_mode == HeaderMediaMode.PER_RECIPIENT.value
        facts = (
            await self._rendering.facts(list(eligible.values()))
            if renderer is not None or per_recipient
            else {}
        )
        chosen = (
            await self._recipients.header_files_for(campaign.id, contact_ids)
            if has_audience
            else {}
        )
        defaults = CampaignParameters.from_campaign(
            campaign.variables, campaign.template_parameters
        )
        previews: list[MessagePreview] = []
        for contact_id in contact_ids:
            if has_audience and contact_id not in written:
                raise NotFoundError("That contact is not in this campaign's audience.")
            if not has_audience and contact_id not in eligible:
                raise NotFoundError("That contact is not in this campaign's audience.")
            stored = written.get(contact_id)
            rendered = (
                Rendered.from_dict(stored)
                if stored
                else (renderer(facts[contact_id]) if renderer is not None else None)
            )
            parameters = personal(defaults, rendered)
            header_text = template_header_text(template.components)
            previews.append(
                MessagePreview(
                    contact_id=contact_id,
                    header=(
                        fill(header_text, spec.header, parameters.header)
                        if spec is not None and header_text
                        else None
                    ),
                    body=fill(template.body_text, spec.body if spec else (), parameters.body),
                    buttons=button_texts(template.components, parameters.buttons),
                    body_fallbacks=rendered.body_fallbacks if rendered else (),
                    header_fallbacks=rendered.header_fallbacks if rendered else (),
                    # This person's header file - Wasla's id, never Meta's (HMR-01).
                    header_media_id=(
                        (
                            chosen.get(contact_id)
                            if has_audience
                            else header_file_for(campaign, facts[contact_id])
                        )
                        if per_recipient
                        else None
                    )
                    or campaign.header_media_id,
                )
            )
        return previews


__all__ = ["MAX_AUDIENCE_SIZE", "CampaignAudience", "MessagePreview"]
