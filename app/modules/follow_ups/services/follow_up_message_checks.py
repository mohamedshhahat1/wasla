"""What is asked of a follow-up's message both when it is scheduled and when it is sent.

Scheduling asks because a person is present to fix it. Sending asks again because
hours pass between the two, and a template can be withdrawn in them.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.public import (
    find_template_by_name,
    refusal_reason_for,
)
from app.modules.media.public import TemplateHeaderMediaService
from app.shared.config.settings import Settings, get_settings
from app.shared.storage.storage import MediaStorage, build_media_storage


async def template_refusal(
    session: AsyncSession, *, tenant_id: uuid.UUID, name: str, language: str
) -> str | None:
    """Whether the registry knows a reason this template must not be sent.

    Silent when the registry has never heard of the template. A workspace
    that has not synced yet would otherwise lose every template-bearing
    follow-up it has, and "unknown" cannot be told apart from "never
    synced". See `refusal_reason_for`.
    """
    return refusal_reason_for(
        await find_template_by_name(session, name=name, language=language, tenant_id=tenant_id)
    )


def header_media(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    settings: Settings | None,
    storage: MediaStorage | None,
) -> TemplateHeaderMediaService:
    """Where a follow-up template's header file is checked and uploaded (HMT-03)."""
    refresh = (
        settings.campaign_header_media_refresh_seconds
        if settings is not None
        else get_settings().campaign_header_media_refresh_seconds
    )
    return TemplateHeaderMediaService(
        session,
        tenant_id=tenant_id,
        refresh=timedelta(seconds=refresh),
        storage=(
            storage if storage is not None else build_media_storage(settings or get_settings())
        ),
    )


__all__ = ["header_media", "template_refusal"]
