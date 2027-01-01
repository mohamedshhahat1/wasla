"""Reading campaigns: the list, one campaign, its activity, its figures and its export.

Nothing here changes a campaign. The export is the one read that is recorded: who
took a list of customers out of the workspace is an audit entry.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import (
    AuditAction,
    AuditLog,
    AuditTrail,
    campaign_activity,
)
from app.modules.campaigns.models.campaign import (
    Campaign,
    CampaignRecipient,
    CampaignStatus,
    RecipientReason,
    RecipientStatus,
)
from app.modules.campaigns.repositories.campaign_repository import (
    CampaignRecipientRepository,
    CampaignRepository,
    CampaignStatistics,
    ExportRow,
)
from app.modules.campaigns.services.campaign_activity import ActivityEntry, activity_entry
from app.modules.identity.public import User
from app.modules.media.public import (
    CampaignHeaderMedia,
    header_files_by_id,
)
from app.shared.database import advisory_locks
from app.shared.database.pagination import Cursor, Page, paginate
from app.shared.exceptions import (
    NotFoundError,
    RateLimitedError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import (
    record_campaign_event,
)

logger = get_logger(__name__)

# The export's stable error code, window and page (PG-14).
EXPORT_LIMIT_CODE: Final = "export_limit"

EXPORT_WINDOW: Final = timedelta(hours=1)

EXPORT_PAGE: Final = 1000


class CampaignReports:
    """Reads one workspace's campaigns."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._campaigns = CampaignRepository(session, tenant_id=tenant_id)
        self._recipients = CampaignRecipientRepository(session, tenant_id=tenant_id)
        self._audit = AuditTrail(session, tenant_id=tenant_id)

    async def get(self, campaign_id: uuid.UUID) -> Campaign:
        return await self._campaigns.require_by_id(campaign_id)

    async def header_media_for(
        self, campaigns: Sequence[Campaign]
    ) -> dict[uuid.UUID, CampaignHeaderMedia]:
        """Each campaign's header file, by campaign id, for the ones that have one (HM-08)."""
        files = await header_files_by_id(
            self._session,
            (
                campaign.header_media_id
                for campaign in campaigns
                if campaign.header_media_id is not None
            ),
            tenant_id=self._tenant_id,
        )
        return {
            campaign.id: files[campaign.header_media_id]
            for campaign in campaigns
            if campaign.header_media_id is not None and campaign.header_media_id in files
        }

    async def list_campaigns(
        self,
        *,
        statuses: tuple[CampaignStatus, ...] = (),
        account_id: uuid.UUID | None = None,
        limit: int = 50,
        cursor: str | None = None,
        name_contains: str | None = None,
    ) -> Page[Campaign]:
        after = Cursor.decode(cursor) if cursor else None
        rows = await self._campaigns.list_campaigns(
            statuses=statuses,
            account_id=account_id,
            limit=limit,
            after=after,
            name_contains=name_contains,
        )
        return paginate(
            rows,
            limit=limit,
            key=lambda row: Cursor(sort_value=row.created_at, id=row.id),
        )

    async def activity(
        self, campaign_id: uuid.UUID, *, limit: int = 50, cursor: str | None = None
    ) -> Page[ActivityEntry]:
        """A campaign's activity, newest first (PG-05); another workspace's is not found."""
        campaign = await self._campaigns.require_by_id(campaign_id)
        after = Cursor.decode(cursor) if cursor else None
        rows = await campaign_activity(
            self._session,
            campaign.id,
            limit=limit,
            before=(after.sort_value, after.id) if after and after.sort_value else None,
            tenant_id=self._tenant_id,
        )
        # Paged on the trail's rows, then shown: an entry the page does not
        # show never ends a page early.
        page = paginate(rows, limit=limit, key=lambda row: Cursor(row[0].occurred_at, row[0].id))
        shown = [activity_entry(entry, name, campaign.id) for entry, name in page.items]
        return Page(
            items=[entry for entry in shown if entry is not None], next_cursor=page.next_cursor
        )

    async def summary(
        self,
        *,
        since: datetime,
        until: datetime,
        account_id: uuid.UUID | None = None,
    ) -> tuple[dict[str, int], CampaignStatistics]:
        """Every campaign of the workspace created in `[since, until)` (PG-11).

        Campaigns by status, and their recipients' statistics by the very
        queries a single campaign's use - aggregate SQL, never a page of a list.
        """
        if until <= since:
            raise ValidationError("The window's end must come after its start.")
        chosen = select(Campaign.id).where(
            Campaign.tenant_id == self._tenant_id,
            Campaign.created_at >= since,
            Campaign.created_at < until,
        )
        if account_id is not None:
            chosen = chosen.where(Campaign.account_id == account_id)
        by_status = {
            status.value: int(count)
            for status, count in (
                await self._session.execute(
                    select(Campaign.status, func.count())
                    .where(Campaign.id.in_(chosen))
                    .group_by(Campaign.status)
                )
            ).all()
        }
        statistics = await self._recipients.statistics_of(CampaignRecipient.campaign_id.in_(chosen))
        return by_status, statistics

    async def progress(
        self, campaign_ids: Sequence[uuid.UUID]
    ) -> tuple[list[Campaign], dict[uuid.UUID, dict[str, int]]]:
        """Up to twenty campaigns' live state in two queries (PG-12).

        An id of another workspace, or none, is not found.
        """
        unique = list(dict.fromkeys(campaign_ids))
        found = {
            campaign.id: campaign
            for campaign in (
                await self._session.execute(
                    select(Campaign).where(
                        Campaign.tenant_id == self._tenant_id, Campaign.id.in_(unique)
                    )
                )
            ).scalars()
        }
        if len(found) != len(unique):
            raise NotFoundError("One of those campaigns does not exist.")
        return [found[campaign_id] for campaign_id in unique], await self._recipients.progress(
            unique
        )

    async def export_recipients(
        self,
        campaign_id: uuid.UUID,
        *,
        status: RecipientStatus | None,
        reason: RecipientReason | None,
        actor: User,
        per_hour: int,
        now: datetime | None = None,
    ) -> tuple[Campaign, Callable[[], AsyncIterator[ExportRow]]]:
        """Allow and audit one CSV export, and return its rows a page at a time (PG-14).

        At most `per_hour` exports per workspace in a moving hour, counted from
        the audit trail itself under the export's advisory lock (429
        `export_limit`). Audited with the filters and the row count - never
        the rows. The rows are read in pages of 1,000 by recipient id.
        """
        moment = now or datetime.now(UTC)
        campaign = await self._campaigns.require_by_id(campaign_id)
        await self._session.execute(
            select(
                func.pg_advisory_xact_lock(
                    advisory_locks.CAMPAIGN_EXPORTS, self._tenant_id.int & 0x7FFFFFFF
                )
            )
        )
        recent = list(
            (
                await self._session.execute(
                    select(AuditLog.occurred_at)
                    .where(
                        AuditLog.tenant_id == self._tenant_id,
                        AuditLog.action == AuditAction.CAMPAIGN_RECIPIENTS_EXPORTED,
                        AuditLog.occurred_at > moment - EXPORT_WINDOW,
                    )
                    .order_by(AuditLog.occurred_at, AuditLog.id)
                )
            ).scalars()
        )
        if len(recent) >= per_hour:
            raise RateLimitedError(
                f"A workspace may export {per_hour} recipient lists an hour.",
                error_code=EXPORT_LIMIT_CODE,
                details={"reset_at": (recent[0] + EXPORT_WINDOW).isoformat()},
            )
        total = int(
            await self._session.scalar(
                select(func.count())
                .select_from(CampaignRecipient)
                .where(
                    CampaignRecipient.tenant_id == self._tenant_id,
                    CampaignRecipient.campaign_id == campaign.id,
                    *((CampaignRecipient.status == status,) if status is not None else ()),
                    *(
                        (CampaignRecipient.reason_code == reason.value,)
                        if reason is not None
                        else ()
                    ),
                )
            )
            or 0
        )
        self._audit.record(
            AuditAction.CAMPAIGN_RECIPIENTS_EXPORTED,
            actor=actor,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
            meta={
                "rows": total,
                "filters": {
                    "status": status.value if status is not None else None,
                    "reason_code": reason.value if reason is not None else None,
                },
            },
        )
        await record_campaign_event("exported")
        recipients = self._recipients

        async def pages() -> AsyncIterator[ExportRow]:
            after: uuid.UUID | None = None
            while True:
                page = await recipients.export_rows(
                    campaign.id,
                    status=status,
                    reason=reason.value if reason is not None else None,
                    after=after,
                    limit=EXPORT_PAGE,
                )
                for row in page:
                    yield row
                if len(page) < EXPORT_PAGE:
                    return
                after = page[-1].id

        return campaign, pages

    async def statistics(self, campaign_id: uuid.UUID) -> CampaignStatistics:
        campaign = await self._campaigns.require_by_id(campaign_id)
        return await self._recipients.statistics(campaign.id)

    async def list_recipients(
        self,
        campaign_id: uuid.UUID,
        *,
        status: RecipientStatus | None = None,
        reason: RecipientReason | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> Page[CampaignRecipient]:
        """Every recipient, a page at a time, filtered by status and reason code (CMP-13).

        Paged by id with a cursor, so a campaign of fifty thousand can be read
        to the end - the listing used to stop at the first hundred.
        """
        campaign = await self._campaigns.require_by_id(campaign_id)
        after = Cursor.decode(cursor).id if cursor else None
        rows = await self._recipients.list_for_campaign(
            campaign.id,
            status=status,
            reason=reason.value if reason is not None else None,
            limit=limit,
            after=after,
        )
        return paginate(rows, limit=limit, key=lambda row: Cursor(sort_value=None, id=row.id))


__all__ = ["EXPORT_LIMIT_CODE", "EXPORT_PAGE", "EXPORT_WINDOW", "CampaignReports"]
