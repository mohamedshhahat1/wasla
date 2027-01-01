"""Reading and writing campaign header files (HM-02, ADR-144).

Two classes, the shape `media_repository` has. `CampaignHeaderMediaRepository`
is what a request and a campaign worker use: scoped to one workspace, so
another workspace's asset id answers not found. `PlatformCampaignMediaRepository`
is for the platform sweeps - upload reconciliation and retention - which read
every workspace's rows and are reachable from no request.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import ColumnElement, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.media import ports
from app.modules.media.models.header_files import CampaignHeaderMedia, TemplateHeaderUpload
from app.modules.media.models.media import MediaStorageState
from app.shared.database.repository import TenantScopedRepository


def _still_named() -> ColumnElement[bool]:
    return or_(ports.named_by_campaign()(), ports.named_by_follow_up()())


class CampaignHeaderMediaRepository(TenantScopedRepository[CampaignHeaderMedia]):
    """One workspace's header files."""

    model = CampaignHeaderMedia

    def _tenant_filter(self) -> ColumnElement[bool]:
        return CampaignHeaderMedia.tenant_id == self.tenant_id

    async def get_by_id(self, asset_id: uuid.UUID) -> CampaignHeaderMedia | None:
        return await self._first(self._select().where(CampaignHeaderMedia.id == asset_id))

    async def require_by_id(self, asset_id: uuid.UUID) -> CampaignHeaderMedia:
        return await self._require(self._select().where(CampaignHeaderMedia.id == asset_id))

    async def lock_by_id(self, asset_id: uuid.UUID) -> CampaignHeaderMedia | None:
        """The row as it is now, locked: TX2 of the write protocol (ADR-087)."""
        result = await self._session.execute(
            self._select()
            .where(CampaignHeaderMedia.id == asset_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalars().first()

    async def by_ids(self, asset_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, CampaignHeaderMedia]:
        wanted = set(asset_ids)
        if not wanted:
            return {}
        rows = await self._all(self._select().where(CampaignHeaderMedia.id.in_(wanted)))
        return {row.id: row for row in rows}

    async def in_use(self, asset_id: uuid.UUID) -> bool:
        """A live campaign, a recipient of one, or a waiting follow-up names the file."""
        named = select(_still_named()).where(
            CampaignHeaderMedia.tenant_id == self.tenant_id, CampaignHeaderMedia.id == asset_id
        )
        return bool(await self._session.scalar(named))

    def create(
        self,
        *,
        kind: str,
        mime_type: str,
        byte_size: int,
        filename: str | None,
        content_hash: str,
        storage_key: str,
        upload_started_at: datetime,
        created_by_id: uuid.UUID | None,
    ) -> CampaignHeaderMedia:
        """Stage the intent: the key and what belongs at it, before the object exists."""
        return self.add(
            CampaignHeaderMedia(
                tenant_id=self.tenant_id,
                kind=kind,
                mime_type=mime_type,
                byte_size=byte_size,
                filename=filename,
                content_hash=content_hash,
                storage_key=storage_key,
                storage_state=MediaStorageState.PENDING,
                upload_started_at=upload_started_at,
                created_by_id=created_by_id,
            )
        )


class CampaignHeaderUploadRepository(TenantScopedRepository[TemplateHeaderUpload]):
    """Meta's ids for one campaign's header files, one per (file, connection) (HMR-02)."""

    model = TemplateHeaderUpload

    def _tenant_filter(self) -> ColumnElement[bool]:
        return TemplateHeaderUpload.tenant_id == self.tenant_id

    async def find(
        self, *, campaign_id: uuid.UUID, header_media_id: uuid.UUID, connection_id: uuid.UUID
    ) -> TemplateHeaderUpload | None:
        return await self._first(
            self._select().where(
                TemplateHeaderUpload.campaign_id == campaign_id,
                TemplateHeaderUpload.header_media_id == header_media_id,
                TemplateHeaderUpload.account_id == connection_id,
            )
        )

    async def record(
        self,
        *,
        campaign_id: uuid.UUID,
        header_media_id: uuid.UUID,
        connection_id: uuid.UUID,
        provider_media_id: str,
        uploaded_at: datetime,
    ) -> None:
        """Keep Meta's id for the file, over the one it replaces."""
        await self.session.execute(
            insert(TemplateHeaderUpload)
            .values(
                tenant_id=self.tenant_id,
                header_media_id=header_media_id,
                account_id=connection_id,
                campaign_id=campaign_id,
                provider_media_id=provider_media_id,
                uploaded_at=uploaded_at,
            )
            .on_conflict_do_update(
                index_elements=[
                    TemplateHeaderUpload.campaign_id,
                    TemplateHeaderUpload.header_media_id,
                    TemplateHeaderUpload.account_id,
                ],
                index_where=TemplateHeaderUpload.campaign_id.is_not(None),
                set_={"provider_media_id": provider_media_id, "uploaded_at": uploaded_at},
            )
        )

    async def forget(self, *, campaign_id: uuid.UUID, header_media_id: uuid.UUID) -> None:
        """Drop Meta's ids for the file, through every connection."""
        await self.session.execute(
            delete(TemplateHeaderUpload).where(
                self._tenant_filter(),
                TemplateHeaderUpload.campaign_id == campaign_id,
                TemplateHeaderUpload.header_media_id == header_media_id,
            )
        )


class PlatformCampaignMediaRepository:
    """Every workspace's header files, for the platform sweeps only."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def claim_stale_uploads(
        self, *, cutoff: datetime, limit: int
    ) -> list[CampaignHeaderMedia]:
        """Intents older than the grace whose write never reported back (ADR-087)."""
        statement = (
            select(CampaignHeaderMedia)
            .where(
                CampaignHeaderMedia.storage_state == MediaStorageState.PENDING,
                CampaignHeaderMedia.upload_started_at <= cutoff,
            )
            .order_by(CampaignHeaderMedia.upload_started_at, CampaignHeaderMedia.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self._session.execute(statement)).scalars())

    async def due_for_purge(self, *, cutoff: datetime, limit: int) -> list[CampaignHeaderMedia]:
        """Stored files past retention that no live campaign names (HM-07).

        Locked and skipped the way `message_media`'s sweep is. The live-campaign
        test is in the same statement as the lock, so a campaign composed on an
        old asset after this pass read it is the next pass's question - and a
        purged asset stops that campaign as `header_media_unavailable` rather
        than sending without its picture.
        """
        statement = (
            select(CampaignHeaderMedia)
            .where(
                CampaignHeaderMedia.storage_state == MediaStorageState.STORED,
                CampaignHeaderMedia.created_at < cutoff,
                ~_still_named(),
            )
            .order_by(CampaignHeaderMedia.created_at, CampaignHeaderMedia.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self._session.execute(statement)).scalars())

    async def deleted_for_purge(self, *, limit: int) -> list[CampaignHeaderMedia]:
        """Stored files deleted from the template header library (HMT-01), whatever their age.

        Deleting is refused while anything live names a file; the same test is
        repeated here, in the statement that locks, for a file named after it
        was deleted by a writer that skipped that check.
        """
        statement = (
            select(CampaignHeaderMedia)
            .where(
                CampaignHeaderMedia.storage_state == MediaStorageState.STORED,
                CampaignHeaderMedia.deleted_at.is_not(None),
                ~_still_named(),
            )
            .order_by(CampaignHeaderMedia.deleted_at, CampaignHeaderMedia.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self._session.execute(statement)).scalars())

    async def claimed_but_unfinished(self, *, limit: int) -> list[CampaignHeaderMedia]:
        statement = (
            select(CampaignHeaderMedia)
            .where(CampaignHeaderMedia.storage_state == MediaStorageState.PURGING)
            .order_by(CampaignHeaderMedia.purge_started_at, CampaignHeaderMedia.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self._session.execute(statement)).scalars())

    async def pending_upload_count(self) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(CampaignHeaderMedia)
                .where(CampaignHeaderMedia.storage_state == MediaStorageState.PENDING)
            )
            or 0
        )

    async def mismatched_count(self) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(CampaignHeaderMedia)
                .where(CampaignHeaderMedia.storage_state == MediaStorageState.MISMATCHED)
            )
            or 0
        )

    async def pending_purge_count(self) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(CampaignHeaderMedia)
                .where(CampaignHeaderMedia.storage_state == MediaStorageState.PURGING)
            )
            or 0
        )


__all__ = [
    "CampaignHeaderMediaRepository",
    "PlatformCampaignMediaRepository",
]
