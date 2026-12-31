"""The platform view, and the boundary that keeps it out of everyone else's hands.

Two things are proved here and they pull in opposite directions. The service is
*supposed* to see every workspace, which is the one place in this codebase where
crossing a tenant boundary is correct - so the aggregation is checked against
several workspaces' rows. And the routes are supposed to be unreachable without
a platform role, including by the owner of a workspace, so the real guard runs
rather than a mock of it.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PlatformRole, Tenant, TenantStatus, User
from app.modules.channels.models.whatsapp import WhatsAppAccount, WhatsAppAccountStatus
from app.modules.identity.dependencies import get_current_user
from app.modules.reporting.dependencies import get_platform_analytics_service
from app.modules.reporting.platform.platform_analytics import (
    ConnectionCounts,
    PlatformAnalyticsService,
    PlatformOverview,
    WorkspacePage,
    WorkspaceRow,
)
from app.modules.reporting.platform.platform_usage import PlatformUsageService
from app.modules.usage.models import UsageEventType, UsageUnit
from app.modules.usage.repository import UsageTotal
from app.modules.usage.service import UsageRecorder, resolve_window, summarise
from app.shared.channel import Channel
from app.shared.http.dependencies import get_session
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration

PATH = "/api/v1/platform"
SINCE = datetime(2026, 8, 1, tzinfo=UTC)
UNTIL = datetime(2026, 9, 1, tzinfo=UTC)
INSIDE = datetime(2026, 8, 15, tzinfo=UTC)


async def _tenant(
    session: AsyncSession,
    slug: str,
    *,
    status: TenantStatus = TenantStatus.ACTIVE,
    name: str | None = None,
) -> Tenant:
    tenant = Tenant(timezone=TEST_TIMEZONE, name=name or slug.title(), slug=slug, status=status)
    session.add(tenant)
    await session.flush()
    return tenant


async def _number(
    session: AsyncSession,
    tenant: Tenant,
    *,
    status: WhatsAppAccountStatus = WhatsAppAccountStatus.ACTIVE,
) -> WhatsAppAccount:
    account = WhatsAppAccount(
        tenant_id=tenant.id,
        phone_number_id=f"phone-{uuid.uuid4().hex[:10]}",
        waba_id="555000111",
        display_phone_number="+201000000000",
        status=status,
    )
    session.add(account)
    await session.flush()
    return account


# ------------------------------------------------------------------ the service


async def test_the_overview_counts_every_workspace_and_its_numbers(
    db_session: AsyncSession,
) -> None:
    live = await _tenant(db_session, "acme")
    await _tenant(db_session, "rival")
    await _tenant(db_session, "paused", status=TenantStatus.SUSPENDED)
    await _number(db_session, live)
    await _number(db_session, live, status=WhatsAppAccountStatus.DISABLED)
    await db_session.flush()

    overview = await PlatformAnalyticsService(db_session).overview(since=SINCE, until=UNTIL)

    assert overview.tenants_total == 3
    assert overview.tenants_active == 2
    assert overview.tenants_suspended == 1
    assert overview.whatsapp_numbers == 2
    assert overview.whatsapp_numbers_active == 1
    # The same numbers, as connections of their channel (OMNI-014): mirrored
    # rows, so the two figures cannot disagree.
    assert dict(overview.connections_by_channel) == {
        Channel.WHATSAPP: ConnectionCounts(total=2, active=1)
    }


async def test_a_deleted_workspace_is_not_counted(db_session: AsyncSession) -> None:
    """It is gone as far as an operator is concerned, and including it would
    make the total disagree with the list under it."""
    await _tenant(db_session, "acme")
    gone = await _tenant(db_session, "closed")
    gone.deleted_at = datetime.now(UTC)
    await db_session.flush()

    overview = await PlatformAnalyticsService(db_session).overview(since=SINCE, until=UNTIL)
    assert overview.tenants_total == 1


async def test_platform_usage_is_the_sum_of_every_workspace(db_session: AsyncSession) -> None:
    acme = await _tenant(db_session, "acme")
    rival = await _tenant(db_session, "rival")
    UsageRecorder(db_session, tenant_id=acme.id).record(
        UsageEventType.WHATSAPP_MESSAGE_SENT,
        quantity=3,
        occurred_at=INSIDE,
    )
    UsageRecorder(db_session, tenant_id=rival.id).record(
        UsageEventType.WHATSAPP_MESSAGE_SENT,
        quantity=4,
        occurred_at=INSIDE,
    )
    await db_session.flush()

    overview = await PlatformAnalyticsService(db_session).overview(since=SINCE, until=UNTIL)
    assert overview.usage.messages_sent == 7


async def test_each_workspace_carries_its_own_consumption(db_session: AsyncSession) -> None:
    acme = await _tenant(db_session, "acme")
    rival = await _tenant(db_session, "rival")
    UsageRecorder(db_session, tenant_id=acme.id).ai_request(
        input_tokens=500,
        output_tokens=50,
        occurred_at=INSIDE,
    )
    await db_session.flush()

    page = await PlatformAnalyticsService(db_session).workspaces(since=SINCE, until=UNTIL)
    by_slug = {row.tenant.slug: row for row in page.rows}

    assert page.total == 2
    assert by_slug["acme"].usage.total_tokens == 550
    # A workspace that consumed nothing reads as zero, not as absent: a caller
    # should never have to tell "no rows" apart from "no usage".
    assert by_slug["rival"].usage.total_tokens == 0
    assert by_slug["rival"].tenant.id == rival.id


async def test_workspaces_can_be_searched_by_name_or_address(db_session: AsyncSession) -> None:
    await _tenant(db_session, "acme-finishing", name="Acme Finishing")
    await _tenant(db_session, "zeta", name="Zeta Contracting")
    await db_session.flush()

    service = PlatformAnalyticsService(db_session)
    by_name = await service.workspaces(search="finishing", since=SINCE, until=UNTIL)
    by_slug = await service.workspaces(search="zeta", since=SINCE, until=UNTIL)

    assert [row.tenant.slug for row in by_name.rows] == ["acme-finishing"]
    assert [row.tenant.slug for row in by_slug.rows] == ["zeta"]


async def test_a_wildcard_in_a_search_is_not_a_wildcard(db_session: AsyncSession) -> None:
    """A search for "100%" must match a workspace called that, not everything."""
    await _tenant(db_session, "hundred", name="100% Finishing")
    await _tenant(db_session, "other", name="Other")
    await db_session.flush()

    page = await PlatformAnalyticsService(db_session).workspaces(
        search="%",
        since=SINCE,
        until=UNTIL,
    )
    assert [row.tenant.slug for row in page.rows] == ["hundred"]


async def test_workspaces_can_be_filtered_by_status(db_session: AsyncSession) -> None:
    await _tenant(db_session, "acme")
    await _tenant(db_session, "paused", status=TenantStatus.SUSPENDED)
    await db_session.flush()

    page = await PlatformAnalyticsService(db_session).workspaces(
        status=TenantStatus.SUSPENDED,
        since=SINCE,
        until=UNTIL,
    )
    assert [row.tenant.slug for row in page.rows] == ["paused"]
    assert page.total == 1


async def test_the_page_total_counts_matches_not_the_page(db_session: AsyncSession) -> None:
    for index in range(5):
        await _tenant(db_session, f"tenant-{index}")
    await db_session.flush()

    page = await PlatformAnalyticsService(db_session).workspaces(limit=2, since=SINCE, until=UNTIL)
    assert len(page.rows) == 2
    assert page.total == 5


async def test_per_tenant_usage_of_an_empty_page_asks_nothing(db_session: AsyncSession) -> None:
    """The guard that keeps an empty dashboard from aggregating the platform."""
    window = resolve_window(since=SINCE, until=UNTIL)
    assert await PlatformUsageService(db_session).by_tenant([], window=window) == {}


# ------------------------------------------------------------------- the routes


class StubPlatform:
    """Stands in for the service so the guard is what is under test."""

    def __init__(self) -> None:
        self.calls = 0

    async def overview(
        self, *, since: datetime | None = None, until: datetime | None = None
    ) -> None:
        self.calls += 1
        raise AssertionError("The guard should have refused this request.")

    async def workspaces(self, **kwargs: Any) -> None:
        self.calls += 1
        raise AssertionError("The guard should have refused this request.")


def _as_user(app: FastAPI, role: PlatformRole | None) -> None:
    from app.modules.identity.dependencies import CurrentUser
    from app.shared.security.security import TokenClaims, TokenType

    user = User(
        id=uuid.uuid4(),
        email="someone@example.com",
        is_active=True,
        email_verified_at=datetime.now(UTC),
        platform_role=role,
    )
    claims = TokenClaims(
        subject=user.id,
        token_type=TokenType.ACCESS,
        token_id=uuid.uuid4(),
        issued_at=datetime.now(UTC),
        authenticated_at=datetime.now(UTC),
        expires_at=datetime.now(UTC),
        tenant_id=None,
    )
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(user=user, claims=claims)


@pytest.fixture
def app(app: FastAPI, db_session: AsyncSession) -> FastAPI:
    """The shared application, with a session the routes can actually write to.

    These routes read across workspaces, and a platform read now records that it
    happened (ADR-095) - so the request touches the database even when the
    analytics service is stubbed. Binding the test's own session here keeps
    that write real rather than mocking away the thing the trail exists for.
    """

    async def _session() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = _session
    return app


@pytest.fixture
def platform(app: FastAPI) -> StubPlatform:
    stub = StubPlatform()
    app.dependency_overrides[get_platform_analytics_service] = lambda: stub
    return stub


async def test_a_workspace_owner_is_refused(
    client: AsyncClient, app: FastAPI, platform: StubPlatform
) -> None:
    """Owning a workspace grants nothing across the platform."""
    _as_user(app, None)

    response = await client.get(f"{PATH}/overview")

    assert response.status_code == 403
    assert platform.calls == 0


async def test_an_anonymous_caller_is_refused(
    client: AsyncClient, app: FastAPI, platform: StubPlatform
) -> None:
    response = await client.get(f"{PATH}/tenants")

    assert response.status_code == 401
    assert platform.calls == 0


class AnsweringPlatform:
    """Returns fixed figures, so the response shape is what is asserted."""

    async def overview(
        self, *, since: datetime | None = None, until: datetime | None = None
    ) -> PlatformOverview:
        window = resolve_window(since=since, until=until)
        return PlatformOverview(
            window=window,
            usage=summarise(
                [
                    UsageTotal(
                        event_type=UsageEventType.WHATSAPP_MESSAGE_SENT,
                        unit=UsageUnit.COUNT,
                        quantity=120,
                        events=120,
                    )
                ],
                window=window,
            ),
            tenants_total=4,
            tenants_active=3,
            tenants_suspended=1,
            whatsapp_numbers=6,
            whatsapp_numbers_active=5,
            connections_by_channel={Channel.WHATSAPP: ConnectionCounts(total=6, active=5)},
        )

    async def workspaces(
        self, *, since: datetime | None = None, until: datetime | None = None, **kwargs: Any
    ) -> WorkspacePage:
        window = resolve_window(since=since, until=until)
        return WorkspacePage(
            window=window,
            total=1,
            rows=[
                WorkspaceRow(
                    tenant=Tenant(
                        timezone=TEST_TIMEZONE,
                        id=uuid.uuid4(),
                        name="Acme",
                        slug="acme",
                        status=TenantStatus.ACTIVE,
                        created_at=datetime.now(UTC),
                    ),
                    usage=summarise([], window=window),
                )
            ],
        )


@pytest.fixture
def answering(app: FastAPI) -> AnsweringPlatform:
    stub = AnsweringPlatform()
    app.dependency_overrides[get_platform_analytics_service] = lambda: stub
    return stub


async def test_platform_staff_can_read_the_overview(
    client: AsyncClient, app: FastAPI, answering: AnsweringPlatform
) -> None:
    _as_user(app, PlatformRole.PLATFORM_ADMIN)

    response = await client.get(f"{PATH}/overview")

    assert response.status_code == 200
    body = response.json()
    assert body["tenants_active"] == 3
    assert body["whatsapp_numbers_active"] == 5
    assert body["connections_by_channel"] == {"whatsapp": {"total": 6, "active": 5}}
    assert body["usage"]["messages_sent"] == 120
    # No revenue field, and none until there are subscriptions to compute one
    # from: a plausible zero is worse than an absent figure.
    assert "mrr" not in body
    assert "revenue" not in body


async def test_platform_staff_can_list_workspaces_with_their_usage(
    client: AsyncClient, app: FastAPI, answering: AnsweringPlatform
) -> None:
    _as_user(app, PlatformRole.PLATFORM_OWNER)

    response = await client.get(f"{PATH}/tenants", params={"search": "acme"})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["tenant"]["slug"] == "acme"
    # A workspace that consumed nothing still reports every counter.
    assert body["items"][0]["counters"]["messages_sent"] == 0
