"""Whether a campaign may send at all: its workspace, its number, its template, its plan.

Only questions. Each is asked at composition or scheduling, where a person is
present to act on the answer, and again before every batch.
"""

from __future__ import annotations

import uuid
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.public import (
    EntitlementService,
    Subscription,
    SubscriptionStatus,
)
from app.modules.campaigns.models.campaign import (
    Campaign,
    CampaignStopReason,
)
from app.modules.channels.public import (
    CampaignParameters,
    TemplateStatus,
    find_template,
    find_whatsapp_account,
    parameter_refusal,
    parameter_spec,
    refusal_reason_for,
    require_connection,
)
from app.modules.media.public import (
    find_header_file,
)
from app.modules.workspaces.public import (
    QuietHours,
    Tenant,
    WorkspaceServing,
    workspace_serving,
)
from app.shared.channel import Channel
from app.shared.observability.logging import get_logger

logger = get_logger(__name__)

# The stable error code for a header file that is not stored: never written, or
# removed by retention (HM-02, HM-07).
HEADER_MEDIA_NOT_STORED_CODE: Final = "header_media_not_stored"


class CampaignEligibility:
    """Answers whether a campaign of one workspace may send."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        default_plan_code: str | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        # The plan in force decides which channels a campaign may still send on
        # (ENT-16); a workspace not served is on the default plan.
        self._default_plan_code = default_plan_code

    async def channel_of(self, campaign: Campaign) -> Channel:
        """The channel this campaign sends on: its connection's."""
        connection = await require_connection(
            self._session, campaign.account_id, tenant_id=self._tenant_id
        )
        return connection.channel

    async def channel_in_plan(self, campaign: Campaign) -> bool:
        """Whether the plan in force includes the channel this campaign sends on (ENT-16)."""
        return await EntitlementService(
            self._session, tenant_id=self._tenant_id, default_plan_code=self._default_plan_code
        ).channel_in_plan(await self.channel_of(campaign))

    async def blocking_reason(self, campaign: Campaign) -> tuple[CampaignStopReason, str] | None:
        """Why this campaign must not send at all, and the sentence for it, or None.

        Distinct from a recipient failing: these are conditions that will not
        improve by trying the next person, so the campaign stops rather than
        working through its list collecting the same error ten thousand times.
        """
        account = await find_whatsapp_account(
            self._session, campaign.account_id, tenant_id=self._tenant_id
        )
        if account is None or not account.is_active:
            return (
                CampaignStopReason.CONNECTION_DISABLED,
                "The WhatsApp number this campaign sends from is disabled.",
            )

        template = await find_template(
            self._session, campaign.template_id, tenant_id=self._tenant_id
        )
        if template is None:
            return (
                CampaignStopReason.TEMPLATE_REMOVED,
                "The template this campaign sends has been removed.",
            )
        refusal = refusal_reason_for(template)
        if refusal is not None or not template.is_sendable:
            return (
                # Paused or disabled by Meta is a withdrawal; pending or
                # rejected was never an approval.
                (
                    CampaignStopReason.TEMPLATE_WITHDRAWN
                    if template.status in (TemplateStatus.PAUSED, TemplateStatus.DISABLED)
                    else CampaignStopReason.TEMPLATE_NOT_APPROVED
                ),
                refusal or "WhatsApp has not approved this template.",
            )
        if not template.is_marketing:
            # Re-checked per batch (CMP-09): a sync can recategorise a template
            # after the campaign was composed.
            return (
                CampaignStopReason.TEMPLATE_CATEGORY,
                f"This campaign's template is now {template.category.value}; "
                "a campaign sends marketing templates only.",
            )
        refused = parameter_refusal(
            parameter_spec(template.components),
            CampaignParameters.from_campaign(
                campaign.variables,
                campaign.template_parameters,
                header_file_kind=await self.header_file_kind(campaign),
            ),
        )
        if refused is not None:
            # A sync changed what the template needs since composition: Meta
            # would refuse every recipient for it, so the campaign stops once.
            return (CampaignStopReason.TEMPLATE_PARAMETERS_REFUSED, refused.message)
        return None

    async def header_file_kind(self, campaign: Campaign) -> str | None:
        """The kind of the campaign's header file, or None if it has none."""
        if campaign.header_media_id is None:
            return None
        header_file = await find_header_file(
            self._session, campaign.header_media_id, tenant_id=self._tenant_id
        )
        return header_file.kind if header_file is not None else None

    async def unserved_reason(self) -> CampaignStopReason | None:
        """Why this workspace is not one Wasla sends for now, or None (CMP-02, CMQ-11).

        The workspace's lifecycle through the one predicate every automated
        sender shares (`workspace_serving`, which the follow-up gate asks too),
        then the subscription: one suspended for an unpaid invoice is service
        withheld pending payment (ADR-061), so its campaigns stop. `past_due`
        is the grace, and keeps sending, as BILLING.md defines it. Two indexed
        scalar reads, against a Graph API call.
        """
        state = await workspace_serving(self._session, self._tenant_id)
        if state is WorkspaceServing.SUSPENDED:
            return CampaignStopReason.WORKSPACE_SUSPENDED
        if state is not WorkspaceServing.SERVED:
            return CampaignStopReason.WORKSPACE_DELETED
        subscription = await self._session.scalar(
            select(Subscription.status).where(Subscription.tenant_id == self._tenant_id)
        )
        if subscription is SubscriptionStatus.SUSPENDED:
            return CampaignStopReason.SUBSCRIPTION_SUSPENDED
        return None

    async def quiet_hours(self) -> QuietHours:
        """This workspace's quiet hours as committed now (TZ-03).

        Read by columns rather than as a `Tenant` object, which the session
        may hold from earlier in its life: a window an admin moved is honoured
        from the next batch on.
        """
        row = (
            await self._session.execute(
                select(
                    Tenant.campaign_quiet_hours_enabled,
                    Tenant.campaign_quiet_hours_start,
                    Tenant.campaign_quiet_hours_end,
                    Tenant.timezone,
                ).where(Tenant.id == self._tenant_id)
            )
        ).one()
        return QuietHours(enabled=row[0], start=row[1], end=row[2], timezone=row[3])


__all__ = ["HEADER_MEDIA_NOT_STORED_CODE", "CampaignEligibility"]
