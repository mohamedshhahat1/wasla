"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.contracts import MediaLocatorKind
from app.modules.media.models.header_files import CampaignHeaderMedia
from app.modules.media.models.media import MessageMedia
from app.modules.media.repositories.header_files import CampaignHeaderMediaRepository
from app.modules.media.repositories.media_purge_repository import MediaPurgeLedger, OwedDelete
from app.modules.media.repositories.media_repository import MediaRepository


async def header_files_by_id(
    session: AsyncSession, asset_ids: Iterable[uuid.UUID], *, tenant_id: uuid.UUID
) -> dict[uuid.UUID, CampaignHeaderMedia]:
    """These header files, by id; one that is not this workspace's is not there."""
    return await CampaignHeaderMediaRepository(session, tenant_id=tenant_id).by_ids(asset_ids)


async def find_header_file(
    session: AsyncSession, asset_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> CampaignHeaderMedia | None:
    """One of this workspace's header files, if it is one."""
    return await CampaignHeaderMediaRepository(session, tenant_id=tenant_id).get_by_id(asset_id)


async def require_header_file(
    session: AsyncSession, asset_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> CampaignHeaderMedia:
    """This workspace's header file, or a tenant-scoped miss."""
    return await CampaignHeaderMediaRepository(session, tenant_id=tenant_id).require_by_id(asset_id)


async def due_media_purges(session: AsyncSession, *, now: datetime, limit: int) -> list[OwedDelete]:
    """Keys whose delete may be attempted now, the longest-owed first."""
    return await MediaPurgeLedger(session).due(now=now, limit=limit)


async def outstanding_media_purges(
    session: AsyncSession, tenant_id: uuid.UUID | None = None
) -> int:
    """How many deletes are still owed, overall or for one workspace."""
    return await MediaPurgeLedger(session).outstanding(tenant_id)


async def settle_media_purge(session: AsyncSession, entry_id: uuid.UUID) -> None:
    """The store confirmed the object is gone; the debt is paid."""
    await MediaPurgeLedger(session).settle(entry_id)


async def record_refused_media_purge(
    session: AsyncSession, entry_id: uuid.UUID, *, now: datetime
) -> None:
    """The store would not delete it this time. The row stays, and says so."""
    await MediaPurgeLedger(session).refused(entry_id, now=now)


async def media_by_message(
    session: AsyncSession, message_ids: Sequence[uuid.UUID], *, tenant_id: uuid.UUID
) -> dict[uuid.UUID, list[MessageMedia]]:
    """Every file of these messages, by message, each in the provider's order."""
    return await MediaRepository(session, tenant_id=tenant_id).map_all_for_messages(message_ids)


async def first_media_of(
    session: AsyncSession, message_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> MessageMedia | None:
    """The message's first file. A message may carry several; see `list_for_message`."""
    return await MediaRepository(session, tenant_id=tenant_id).get_for_message(message_id)


async def record_media(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    message_id: uuid.UUID,
    conversation_id: uuid.UUID,
    wa_media_id: str | None,
    mime_type: str | None,
    filename: str | None,
    is_voice: bool,
    position: int = 0,
    locator_kind: MediaLocatorKind | None = None,
    locator: str | None = None,
    locator_expires_at: datetime | None = None,
) -> tuple[MessageMedia, bool]:
    """Note that a message carries a file at `position`. Returns the row and whether it is new."""
    return await MediaRepository(session, tenant_id=tenant_id).record(
        message_id=message_id,
        conversation_id=conversation_id,
        wa_media_id=wa_media_id,
        mime_type=mime_type,
        filename=filename,
        is_voice=is_voice,
        position=position,
        locator_kind=locator_kind,
        locator=locator,
        locator_expires_at=locator_expires_at,
    )


async def count_unresolved_media(
    session: AsyncSession, conversation_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> int:
    """How many files on this conversation still owe it an answer."""
    return await MediaRepository(session, tenant_id=tenant_id).count_unresolved(conversation_id)


async def require_media(
    session: AsyncSession, media_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> MessageMedia:
    """This workspace's file, or a tenant-scoped miss."""
    return await MediaRepository(session, tenant_id=tenant_id).require_by_id(media_id)


async def media_of_message(
    session: AsyncSession, message_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> list[MessageMedia]:
    """Every file a message carries, in the provider's order (OMNI-009)."""
    return await MediaRepository(session, tenant_id=tenant_id).list_for_message(message_id)


__all__ = [
    "count_unresolved_media",
    "due_media_purges",
    "find_header_file",
    "first_media_of",
    "header_files_by_id",
    "media_by_message",
    "media_of_message",
    "outstanding_media_purges",
    "record_media",
    "record_refused_media_purge",
    "require_header_file",
    "require_media",
    "settle_media_purge",
]
