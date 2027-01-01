"""Each part of `campaigns` is built with the settings and helpers it decides by.

A part that is handed no entitlement service schedules without asking the plan,
and one that is handed no limit reader schedules on a stale limit: both work, so
nothing else notices. The route tests replace the parts with a stub.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.public import EntitlementService
from app.modules.campaigns.dependencies import (
    get_campaign_audience,
    get_campaign_composition,
    get_campaign_lifecycle,
    get_campaign_test_sending,
)
from app.modules.campaigns.services.campaign_sending import CampaignSending
from app.modules.channels.public import MessagingLimitService
from app.shared.config.settings import Settings
from app.shared.storage.storage import MediaStorage

WORKSPACE = cast(Any, SimpleNamespace(tenant=SimpleNamespace(id=uuid.uuid4())))


def _settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "default_plan_code": "wired-plan",
            "campaign_parameter_max_chars": 47,
            "campaign_header_media_max_files": 7,
        }
    )


def test_scheduling_asks_the_plan_and_reads_the_limit(settings: Settings) -> None:
    session = AsyncSession()
    part = get_campaign_lifecycle(_settings(settings), session, WORKSPACE)

    assert isinstance(part._entitlements, EntitlementService)
    assert part._entitlements._default_plan_code == "wired-plan"
    assert part._entitlements._session is session
    assert isinstance(part._limits, MessagingLimitService)
    # Its helpers write in the request's own transaction.
    assert part._outcomes._campaigns.session is session
    assert part._eligibility._session is session


def test_every_part_that_renders_keeps_the_configured_length(settings: Settings) -> None:
    session = AsyncSession()
    configured = _settings(settings)

    assert get_campaign_composition(configured, session, WORKSPACE)._parameter_max_chars == 47
    assert get_campaign_composition(configured, session, WORKSPACE)._header_max_files == 7
    for part in (
        get_campaign_audience(configured, session, WORKSPACE),
        get_campaign_test_sending(configured, session, WORKSPACE),
    ):
        assert part._rendering._parameter_max_chars == 47
        assert part._rendering._session is session


def test_sending_hands_its_helpers_what_the_worker_gave_it() -> None:
    session = AsyncSession()
    storage = cast(MediaStorage, object())
    part = CampaignSending(
        session=session,
        tenant_id=uuid.uuid4(),
        default_plan_code="wired-plan",
        provider_unreachable_pause=timedelta(hours=5),
        storage=storage,
        header_media_refresh=timedelta(days=3),
        header_uploads_per_minute=9,
        contact_cap_interval=timedelta(hours=11),
    )

    assert part._eligibility._default_plan_code == "wired-plan"
    assert part._provider_unreachable_pause == timedelta(hours=5)
    assert part._cap_interval == timedelta(hours=11)
    upload = part._header_upload
    assert upload._provider_unreachable_pause == timedelta(hours=5)
    assert upload._storage is storage
    assert upload._header_refresh == timedelta(days=3)
    assert upload._header_uploads_per_minute == 9
    # One transaction: the claim, the send intent and every way a send ends.
    for helper in (part._eligibility, upload):
        assert helper._session is session
    assert part._outcomes._campaigns.session is session
    assert upload._outcomes._campaigns.session is session
