"""What a platform route owes beyond its role (ARCH-08).

These accounts reach every company, and a session was all it took to use one: a
laptop left open could suspend a workspace or refund a payment, and nothing
slowed a script reading company after company.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import PLATFORM_ROUTERS
from app.db.models import PlatformRole, Tenant, TenantStatus, User
from app.main import create_app
from app.shared.config.settings import Settings
from app.shared.http.dependencies import get_session
from app.shared.redis import RedisClient
from app.shared.security.security import (
    TokenType,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
)
from tests.redis_url import redis_url_for
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration

API = "/api/v1"
PASSWORD = "correct horse battery staple"
REDIS_URL = redis_url_for(11)


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": "test",
        "log_level": "WARNING",
        "cors_origins": [],
        "rate_limit_enabled": False,
        "redis_url": REDIS_URL,
        **overrides,
    }
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


@asynccontextmanager
async def _client(session: AsyncSession, settings: Settings) -> AsyncIterator[AsyncClient]:
    app = create_app(settings)
    redis = RedisClient(settings)
    app.state.redis = redis

    async def _session() -> AsyncIterator[AsyncSession]:
        yield session
        await session.flush()  # the route commits here

    app.dependency_overrides[get_session] = _session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://wasla.test"
        ) as client:
            yield client
    finally:
        await redis.close()


@pytest.fixture(autouse=True)
async def _clean_redis() -> AsyncIterator[None]:
    client = Redis.from_url(REDIS_URL, decode_responses=True)
    await client.flushdb()
    try:
        yield
    finally:
        await client.flushdb()
        await client.aclose()


async def _staff(session: AsyncSession) -> User:
    user = User(
        email=f"staff-{uuid.uuid4().hex[:8]}@example.com",
        full_name="Staff",
        hashed_password=hash_password(PASSWORD),
        is_active=True,
        email_verified_at=datetime.now(UTC),
        platform_role=PlatformRole.PLATFORM_ADMIN,
    )
    session.add(user)
    await session.flush()
    return user


async def _company(session: AsyncSession) -> Tenant:
    tenant = Tenant(name="Acme", slug=f"acme-{uuid.uuid4().hex[:8]}", timezone=TEST_TIMEZONE)
    session.add(tenant)
    await session.flush()
    return tenant


def _signed_in(user: User, settings: Settings, ago: timedelta | None) -> dict[str, str]:
    token, _ = create_access_token(
        settings=settings,
        subject=user.id,
        token_version=user.token_version,
        authenticated_at=None if ago is None else datetime.now(UTC) - ago,
    )
    return {"Authorization": f"Bearer {token}"}


async def _suspend(http: AsyncClient, tenant: Tenant, headers: dict[str, str]) -> tuple[int, str]:
    response = await http.post(
        f"{API}/platform/tenants/{tenant.id}/suspend",
        json={"reason": "abuse reported by a customer"},
        headers=headers,
    )
    body = response.json()
    return response.status_code, body.get("error", {}).get("code", "") if body else ""


@pytest.mark.parametrize("ago", [timedelta(minutes=16), None])
async def test_an_old_session_may_read_and_may_not_change(
    db_session: AsyncSession, ago: timedelta | None
) -> None:
    """None is a token from before sign-in times existed: not shown to be recent."""
    settings = _settings()
    staff, tenant = await _staff(db_session), await _company(db_session)
    old = _signed_in(staff, settings, ago)
    async with _client(db_session, settings) as http:
        assert (await http.get(f"{API}/platform/tenants", headers=old)).status_code == 200
        assert await _suspend(http, tenant, old) == (403, "recent_sign_in_required")
        await db_session.refresh(tenant)
        assert tenant.status is TenantStatus.ACTIVE

        recent = _signed_in(staff, settings, timedelta(minutes=14))
        assert (await _suspend(http, tenant, recent))[0] == 200


async def test_refreshing_proves_nothing_and_signing_in_does(db_session: AsyncSession) -> None:
    settings = _settings()
    staff, tenant = await _staff(db_session), await _company(db_session)
    signed_in = datetime.now(UTC) - timedelta(hours=2)
    refresh, _ = create_refresh_token(
        settings=settings,
        subject=staff.id,
        token_version=staff.token_version,
        authenticated_at=signed_in,
    )
    async with _client(db_session, settings) as http:
        renewed = await http.post(f"{API}/auth/refresh", json={"refresh_token": refresh})
        assert renewed.status_code == 200, renewed.text
        claims = decode_token(
            renewed.json()["access_token"], settings=settings, expected_type=TokenType.ACCESS
        )
        assert claims.authenticated_at == signed_in.replace(microsecond=0)
        headers = {"Authorization": f"Bearer {renewed.json()['access_token']}"}
        assert await _suspend(http, tenant, headers) == (403, "recent_sign_in_required")

        login = await http.post(
            f"{API}/auth/login", json={"email": staff.email, "password": PASSWORD}
        )
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        assert (await _suspend(http, tenant, headers))[0] == 200


async def test_each_member_of_staff_has_a_budget_of_their_own(db_session: AsyncSession) -> None:
    settings = _settings(rate_limit_enabled=True, rate_limit_platform_per_minute=3)
    one, two = await _staff(db_session), await _staff(db_session)
    async with _client(db_session, settings) as http:
        now = timedelta(0)
        seen = [
            (
                await http.get(f"{API}/platform/tenants", headers=_signed_in(one, settings, now))
            ).status_code
            for _ in range(4)
        ]
        assert seen == [200, 200, 200, 429]
        other = await http.get(f"{API}/platform/tenants", headers=_signed_in(two, settings, now))
        assert other.status_code == 200


async def test_somebody_who_is_not_staff_is_told_only_that(db_session: AsyncSession) -> None:
    settings = _settings()
    person, tenant = await _staff(db_session), await _company(db_session)
    person.platform_role = None
    await db_session.flush()
    async with _client(db_session, settings) as http:
        old = _signed_in(person, settings, timedelta(days=1))
        assert await _suspend(http, tenant, old) == (403, "permission_denied")


def test_every_platform_route_is_behind_the_guard() -> None:
    """By listing them, so a router added to the wrong group is caught here."""
    app = create_app(_settings())
    schema = app.openapi()["paths"]
    platform = {path for path in schema if path.startswith(f"{API}/platform")}
    guarded = {
        API + route.path
        for router in PLATFORM_ROUTERS
        for route in router.routes
        if isinstance(route, APIRoute)
    }
    assert len(platform) > 40
    assert platform == guarded
