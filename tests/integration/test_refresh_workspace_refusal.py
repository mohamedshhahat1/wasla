"""A refresh a workspace refuses does not spend the token (FEF-24, ADR-197).

A person reloads a page of a workspace staff suspended. The refresh into it is
refused, 403 `workspace_suspended` - and that refusal used to come *after* the
token was spent, so the browser kept a spent token: its next "Check again" was
a replay, which tears every session of the account down (ADR-039). Now the
workspace is asked before the token is spent, so asking again after a restore
is an ordinary refresh, and asking again while still suspended is the same
refusal. Reuse detection is unchanged: a token that *was* spent is a replay
whatever the workspace says.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Membership, Tenant, TenantRole, TenantStatus, User
from app.modules.audit.models import AuditAction, AuditLog
from app.modules.identity.services.auth_service import AuthenticatedSession, AuthService
from app.modules.identity.sessions.token_store import RefreshTokenStore
from app.modules.workspaces.models.enums import MembershipStatus
from app.shared.config.settings import Settings
from app.shared.exceptions import AuthenticationError, PermissionDeniedError, TenantIsolationError
from app.shared.security.security import TokenType, decode_token
from app.workflows.workspace_lifecycle.registration import Registration
from tests.fakes import as_redis_client
from tests.integration.test_refresh_reuse import PASSWORD, _RedisClient
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration

SLUG = "acme-refusal"


@pytest.fixture
def redis() -> _RedisClient:
    return _RedisClient()


@pytest.fixture
def auth(db_session: AsyncSession, settings: Settings, redis: _RedisClient) -> AuthService:
    return AuthService(
        session=db_session,
        settings=settings,
        token_store=RefreshTokenStore(as_redis_client(redis)),
    )


async def _register(auth: AuthService, session: AsyncSession) -> AuthenticatedSession:
    registration = Registration(session=session, settings=auth._settings, auth=auth)
    result = await registration.register(
        email="refusal@example.test",
        password=PASSWORD,
        timezone=TEST_TIMEZONE,
        workspace_name="Acme",
        workspace_slug=SLUG,
    )
    await session.flush()
    return result


async def _tenant(session: AsyncSession) -> Tenant:
    tenant = (await session.execute(select(Tenant).where(Tenant.slug == SLUG))).scalar_one()
    return tenant


async def _set_status(session: AsyncSession, status: TenantStatus) -> None:
    (await _tenant(session)).status = status
    await session.flush()


async def _spent(redis: _RedisClient, token: str, settings: Settings) -> bool:
    claims = decode_token(token, settings=settings, expected_type=TokenType.REFRESH)
    return await RefreshTokenStore(as_redis_client(redis)).is_revoked(claims.token_id)


async def _version(session: AsyncSession) -> int:
    user = (
        await session.execute(select(User).where(User.email == "refusal@example.test"))
    ).scalar_one()
    await session.refresh(user)
    return user.token_version


async def _reuse_entries(session: AsyncSession) -> int:
    rows = await session.execute(
        select(AuditLog).where(AuditLog.action == AuditAction.REFRESH_TOKEN_REUSED)
    )
    return len(rows.scalars().all())


async def test_a_suspended_workspace_refuses_by_its_code_and_leaves_the_token_unspent(
    auth: AuthService, db_session: AsyncSession, redis: _RedisClient, settings: Settings
) -> None:
    session = await _register(auth, db_session)
    version = await _version(db_session)
    await _set_status(db_session, TenantStatus.SUSPENDED)

    with pytest.raises(PermissionDeniedError) as refused:
        await auth.refresh(refresh_token=session.refresh_token, workspace_slug=SLUG)

    assert refused.value.error_code == "workspace_suspended"
    assert not await _spent(redis, session.refresh_token, settings)
    assert await _version(db_session) == version


async def test_checking_again_while_suspended_is_the_same_refusal_not_a_replay(
    auth: AuthService, db_session: AsyncSession, redis: _RedisClient, settings: Settings
) -> None:
    session = await _register(auth, db_session)
    version = await _version(db_session)
    await _set_status(db_session, TenantStatus.SUSPENDED)

    for _ in range(3):
        with pytest.raises(PermissionDeniedError) as refused:
            await auth.refresh(refresh_token=session.refresh_token, workspace_slug=SLUG)
        assert refused.value.error_code == "workspace_suspended"

    assert await _version(db_session) == version
    assert await _reuse_entries(db_session) == 0


async def test_after_a_restore_the_same_token_refreshes_and_rotates(
    auth: AuthService, db_session: AsyncSession, redis: _RedisClient, settings: Settings
) -> None:
    session = await _register(auth, db_session)
    version = await _version(db_session)
    await _set_status(db_session, TenantStatus.SUSPENDED)
    with pytest.raises(PermissionDeniedError):
        await auth.refresh(refresh_token=session.refresh_token, workspace_slug=SLUG)

    await _set_status(db_session, TenantStatus.ACTIVE)
    refreshed = await auth.refresh(refresh_token=session.refresh_token, workspace_slug=SLUG)

    assert refreshed.refresh_token != session.refresh_token
    assert refreshed.workspace is not None and refreshed.workspace.tenant.slug == SLUG
    assert await _spent(redis, session.refresh_token, settings)
    assert await _version(db_session) == version, "no family was revoked"
    assert await _reuse_entries(db_session) == 0


async def test_a_spent_token_is_still_a_replay_when_the_workspace_refuses(
    auth: AuthService, db_session: AsyncSession, redis: _RedisClient, settings: Settings
) -> None:
    """Reuse detection is unchanged: the workspace's refusal never hides a replay."""
    session = await _register(auth, db_session)
    version = await _version(db_session)
    await auth.refresh(refresh_token=session.refresh_token, workspace_slug=SLUG)
    await _set_status(db_session, TenantStatus.SUSPENDED)

    with pytest.raises(AuthenticationError):
        await auth.refresh(refresh_token=session.refresh_token, workspace_slug=SLUG)

    assert await _version(db_session) == version + 1
    assert await _reuse_entries(db_session) == 1


async def test_a_withdrawn_membership_refuses_by_its_code_and_leaves_the_token_unspent(
    auth: AuthService, db_session: AsyncSession, redis: _RedisClient, settings: Settings
) -> None:
    """FEB-34 (MR-02): a refresh into a workspace whose membership was withdrawn answers 403
    `membership_revoked`, FEB-07's code and sentence, and the token is not spent - it still
    opens the workspace the person has left, and the withdrawn one again once reinstated."""
    session = await _register(auth, db_session)
    user = (
        await db_session.execute(select(User).where(User.email == "refusal@example.test"))
    ).scalar_one()
    other = Tenant(name="Other", slug=f"{SLUG}-other", timezone=TEST_TIMEZONE)
    db_session.add(other)
    await db_session.flush()
    db_session.add(Membership(tenant_id=other.id, user_id=user.id, role=TenantRole.MEMBER))
    tenant = await _tenant(db_session)
    membership = (
        await db_session.execute(
            select(Membership).where(
                Membership.tenant_id == tenant.id, Membership.user_id == user.id
            )
        )
    ).scalar_one()
    membership.status = MembershipStatus.REVOKED
    await db_session.flush()

    with pytest.raises(PermissionDeniedError) as refused:
        await auth.refresh(refresh_token=session.refresh_token, workspace_slug=SLUG)
    assert refused.value.error_code == "membership_revoked"
    assert refused.value.status_code == 403
    assert refused.value.message == "You no longer have access to this workspace."
    assert not await _spent(redis, session.refresh_token, settings)

    membership.status = MembershipStatus.ACTIVE
    await db_session.flush()
    refreshed = await auth.refresh(refresh_token=session.refresh_token, workspace_slug=SLUG)
    assert refreshed.refresh_token != session.refresh_token


async def test_a_sole_withdrawn_membership_is_refused_by_name_and_opens_no_workspace_without(
    auth: AuthService, db_session: AsyncSession, redis: _RedisClient, settings: Settings
) -> None:
    """FEB-34 (MR-02, MR-03): with no workspace left, a refresh *into* the withdrawn one is the
    same 403 `membership_revoked`, token unspent; a refresh that names none is not refused - it
    opens a session without a workspace, as a person with no membership gets."""
    session = await _register(auth, db_session)
    tenant = await _tenant(db_session)
    membership = (
        await db_session.execute(select(Membership).where(Membership.tenant_id == tenant.id))
    ).scalar_one()
    membership.status = MembershipStatus.REVOKED
    await db_session.flush()

    with pytest.raises(PermissionDeniedError) as refused:
        await auth.refresh(refresh_token=session.refresh_token, workspace_slug=SLUG)
    assert refused.value.error_code == "membership_revoked"
    assert not await _spent(redis, session.refresh_token, settings)

    refreshed = await auth.refresh(refresh_token=session.refresh_token)
    assert refreshed.workspace is None


async def test_a_stranger_a_deleted_workspace_and_an_unknown_slug_keep_the_generic_answer(
    auth: AuthService, db_session: AsyncSession, redis: _RedisClient, settings: Settings
) -> None:
    """MR-05: `membership_revoked` is told only to somebody who was a member of a workspace
    that still exists. Never a member, a workspace since deleted, a slug nobody holds: the
    not-found each always got, and the token unspent."""
    session = await _register(auth, db_session)
    user = (
        await db_session.execute(select(User).where(User.email == "refusal@example.test"))
    ).scalar_one()
    strange = Tenant(name="Strange", slug=f"{SLUG}-strange", timezone=TEST_TIMEZONE)
    gone = Tenant(name="Gone", slug=f"{SLUG}-gone", timezone=TEST_TIMEZONE)
    db_session.add_all([strange, gone])
    await db_session.flush()
    db_session.add(
        Membership(
            tenant_id=gone.id,
            user_id=user.id,
            role=TenantRole.MEMBER,
            status=MembershipStatus.REVOKED,
        )
    )
    gone.deleted_at = datetime.now(UTC)
    await db_session.flush()

    for slug in (f"{SLUG}-strange", f"{SLUG}-gone", f"{SLUG}-nobody"):
        with pytest.raises(TenantIsolationError) as refused:
            await auth.refresh(refresh_token=session.refresh_token, workspace_slug=slug)
        assert refused.value.error_code == "not_found", slug
        assert refused.value.status_code == 404
    assert not await _spent(redis, session.refresh_token, settings)


async def test_a_reload_names_no_workspace_and_is_refused_when_every_one_is_suspended(
    auth: AuthService, db_session: AsyncSession, redis: _RedisClient, settings: Settings
) -> None:
    """A reload holds no token yet, so its refresh names no workspace. With only a suspended
    one, that used to open a session with none - which no page can draw. Now it is the same
    refusal as the named case, and the token is not spent; after a restore it opens it."""
    session = await _register(auth, db_session)
    await _set_status(db_session, TenantStatus.SUSPENDED)

    with pytest.raises(PermissionDeniedError) as refused:
        await auth.refresh(refresh_token=session.refresh_token)
    assert refused.value.error_code == "workspace_suspended"
    assert not await _spent(redis, session.refresh_token, settings)

    await _set_status(db_session, TenantStatus.ACTIVE)
    refreshed = await auth.refresh(refresh_token=session.refresh_token)
    assert refreshed.workspace is not None and refreshed.workspace.tenant.slug == SLUG


async def test_a_reload_with_another_active_workspace_opens_that_one(
    auth: AuthService, db_session: AsyncSession
) -> None:
    """Unchanged: with an active workspace left, a refresh naming none opens it."""
    session = await _register(auth, db_session)
    user = (
        await db_session.execute(select(User).where(User.email == "refusal@example.test"))
    ).scalar_one()
    other = Tenant(name="Other", slug=f"{SLUG}-active", timezone=TEST_TIMEZONE)
    db_session.add(other)
    await db_session.flush()
    db_session.add(Membership(tenant_id=other.id, user_id=user.id, role=TenantRole.MEMBER))
    await _set_status(db_session, TenantStatus.SUSPENDED)

    refreshed = await auth.refresh(refresh_token=session.refresh_token)
    assert refreshed.workspace is not None and refreshed.workspace.tenant.slug == f"{SLUG}-active"
