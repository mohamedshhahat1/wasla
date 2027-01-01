"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.contracts import MediaLocatorKind
from app.modules.media.models.header_files import CampaignHeaderMedia, TemplateHeaderUpload
from app.modules.media.models.media import MediaStatus, MediaStorageState, MessageMedia
from app.modules.media.repositories.header_files import (
    CampaignHeaderMediaRepository,
    CampaignHeaderUploadRepository,
)
from app.modules.media.repositories.media_purge_repository import MediaPurgeLedger, OwedDelete
from app.modules.media.repositories.media_repository import MediaRepository
from app.modules.media.rules.media_outcomes import MediaReason, status_for, text_for
from app.modules.media.services.media_service import content_hash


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


async def owe_media_deletes(
    session: AsyncSession, *, tenant_id: uuid.UUID, keys: Sequence[str], now: datetime
) -> None:
    """Record object deletes the purge worker owes, in the caller's transaction."""
    await MediaPurgeLedger(session).owe(tenant_id=tenant_id, keys=keys, now=now)


async def find_campaign_header_upload(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    campaign_id: uuid.UUID,
    header_media_id: uuid.UUID,
    connection_id: uuid.UUID,
) -> TemplateHeaderUpload | None:
    """Meta's id for a campaign's file through this connection, if it was uploaded."""
    return await CampaignHeaderUploadRepository(session, tenant_id=tenant_id).find(
        campaign_id=campaign_id, header_media_id=header_media_id, connection_id=connection_id
    )


async def record_campaign_header_upload(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    campaign_id: uuid.UUID,
    header_media_id: uuid.UUID,
    connection_id: uuid.UUID,
    provider_media_id: str,
    uploaded_at: datetime,
) -> None:
    """Keep Meta's id for a campaign's file, over the one it replaces."""
    await CampaignHeaderUploadRepository(session, tenant_id=tenant_id).record(
        campaign_id=campaign_id,
        header_media_id=header_media_id,
        connection_id=connection_id,
        provider_media_id=provider_media_id,
        uploaded_at=uploaded_at,
    )


async def forget_campaign_header_upload(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    campaign_id: uuid.UUID,
    header_media_id: uuid.UUID,
) -> None:
    """Drop Meta's ids for a campaign's file, through every connection."""
    await CampaignHeaderUploadRepository(session, tenant_id=tenant_id).forget(
        campaign_id=campaign_id, header_media_id=header_media_id
    )


def mark_media_sent(media: MessageMedia, *, content: bytes) -> None:
    """The provider took this file from us: it needs no reading, and this is what it holds."""
    media.byte_size = len(content)
    media.content_hash = content_hash(content)
    media.status = MediaStatus.READY


def begin_media_upload(media: MessageMedia, *, key: str, at: datetime) -> None:
    """Name the object this file is about to be written to, before it can exist (ADR-087)."""
    media.storage_key = key
    media.storage_state = MediaStorageState.PENDING
    media.upload_started_at = at


def mark_media_stored(media: MessageMedia) -> None:
    """The store confirmed the object."""
    media.storage_state = MediaStorageState.STORED


def give_up_on_media(media: MessageMedia, *, reason: MediaReason, at: datetime) -> None:
    """Settle a file nobody will fetch, with why."""
    media.status = status_for(reason)
    media.last_error = text_for(reason)
    media.processed_at = at


def return_media_to_queue(media: MessageMedia, *, now: datetime) -> None:
    """Free a stranded file for another attempt (MEDIA-03).

    A worker died holding it, or its job was lost before anybody took it up.
    The first already spent an attempt when it claimed; the second is counted
    here, so a file whose jobs keep vanishing is still given up on after
    `MAX_ATTEMPTS`.
    """
    if media.claim_id is None:
        media.attempts += 1
    media.claim_id = None
    media.claimed_at = now
    if media.status is MediaStatus.DOWNLOADING:
        # Nothing is downloading it. Whether bytes were written is the
        # storage state's business, and the next attempt reads it.
        media.status = MediaStatus.PENDING


__all__ = [
    "begin_media_upload",
    "count_unresolved_media",
    "due_media_purges",
    "find_campaign_header_upload",
    "find_header_file",
    "first_media_of",
    "forget_campaign_header_upload",
    "give_up_on_media",
    "header_files_by_id",
    "mark_media_sent",
    "mark_media_stored",
    "media_by_message",
    "media_of_message",
    "outstanding_media_purges",
    "owe_media_deletes",
    "record_campaign_header_upload",
    "record_media",
    "record_refused_media_purge",
    "require_header_file",
    "require_media",
    "return_media_to_queue",
    "settle_media_purge",
]
