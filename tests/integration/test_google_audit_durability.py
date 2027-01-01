"""A refused Google request stays in the security trail, checked as it lands.

`GoogleAuthService` writes an entry for every refusal that names an account, and
then raises. A request that raises is rolled back, so the entry was discarded with
the refusal it described: the trail held every Google sign-in that succeeded and
none that was refused, where a refused password login has been kept since AUTH-04.

**Nothing here uses `db_session`**, for the reason `test_auth_audit_durability.py`
gives: a session shared with the application cannot tell an entry that was
committed from one the refusal threw away. Every test drives the real application
on the real `Database` and reads the trail back through another session. Google's
network is the one thing replaced, by the stand-ins of `test_google_endpoints.py`.
Rows are uniquely named and removed when the test ends.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import delete, select

from app.main import create_app
from app.modules.audit.models import AuditAction, AuditActorKind, AuditLog
from app.modules.identity.api import google_oauth as google_routes
from app.modules.identity.models.identity import FederatedIdentity, IdentityProvider
from app.modules.identity.models.user import User
from app.modules.identity.repositories.identity_repository import FederatedIdentityRepository
from app.shared.config.settings import Settings
from app.shared.database.session import Database
from tests.integration.test_google_endpoints import (
    API,
    CLIENT_ID,
    REDIRECT_URI,
    _bearer,
    _Exchange,
    _FixedKeyRing,
    _FlowRedis,
    _id_token,
    _start,
    _StubbedClient,
)

pytestmark = pytest.mark.integration

#: What each account is called before Google says anything.
CHOSEN_NAME = "Chosen In Wasla"


@dataclass(slots=True)
class _Google:
    """The running application with Google replaced, and its database beside it."""

    http: AsyncClient
    settings: Settings
    database: Database
    exchange: _Exchange
    suffix: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    made: list[uuid.UUID] = field(default_factory=list)

    @property
    def subject(self) -> str:
        """The Google account every callback of this test comes back with."""
        return f"subject-{self.suffix}"

    def address(self, name: str) -> str:
        return f"{name}-{self.suffix}@example.com"

    async def account(
        self,
        name: str,
        *,
        subject: str | None = None,
        is_active: bool = True,
        deleted: bool = False,
    ) -> User:
        """A committed account, connected to the Google account `subject` when one is given."""
        async with self.database.session() as session:
            user = User(
                email=self.address(name),
                full_name=CHOSEN_NAME,
                hashed_password="not-a-real-hash",
                is_active=is_active,
                deleted_at=datetime.now(UTC) if deleted else None,
            )
            session.add(user)
            await session.flush()
            self.made.append(user.id)
        if subject is not None:
            await self.connect(user, subject)
        return user

    async def connect(self, user: User, subject: str) -> None:
        async with self.database.session() as session:
            session.add(
                FederatedIdentity(
                    user_id=user.id,
                    provider=IdentityProvider.GOOGLE,
                    provider_subject=subject,
                )
            )

    async def sign_in(self, **claims: Any) -> Response:
        return await self._flow("google/authorize", "google/callback", None, None, claims)

    async def link(self, user: User, *, started_by: User | None = None) -> Response:
        return await self._flow(
            "identities/google/authorize", "identities/google/link", started_by or user, user, {}
        )

    async def reauthenticate(self, user: User, *, started_by: User | None = None) -> Response:
        return await self._flow(
            "google/reauth/authorize", "google/reauth/callback", started_by or user, user, {}
        )

    async def _flow(
        self,
        start: str,
        finish: str,
        starter: User | None,
        finisher: User | None,
        claims: dict[str, Any],
    ) -> Response:
        """One whole flow in one browser: authorize, come back from Google, finish."""
        state, nonce = await _start(self.http, f"/auth/{start}", headers=self._as(starter))
        self.exchange.id_token = _id_token(
            nonce=nonce, **{"sub": self.subject, "email": self.address("google"), **claims}
        )
        return await self.http.post(
            f"{API}/auth/{finish}",
            json={"code": "a-code", "state": state},
            headers=self._as(finisher),
        )

    def _as(self, user: User | None) -> dict[str, str]:
        return _bearer(user, self.settings) if user is not None else {}

    async def owners(self) -> dict[str, uuid.UUID]:
        """Which account holds each connected Google account, among this test's."""
        async with self.database.session() as session:
            rows = await session.execute(
                select(FederatedIdentity.provider_subject, FederatedIdentity.user_id).where(
                    FederatedIdentity.user_id.in_(self.made)
                )
            )
            return dict(rows.tuples().all())

    async def assert_kept(
        self, user: User, action: AuditAction, *, by: AuditActorKind, reason: str
    ) -> None:
        """Exactly one entry about this test's accounts: this refusal, with nothing extra in it.

        Compared whole, so a code, a token, or the Google subject finding its way
        into `meta` fails here too.
        """
        async with self.database.session() as session:
            entries = (
                await session.scalars(select(AuditLog).where(AuditLog.target_id.in_(self.made)))
            ).all()
        assert [
            (
                entry.action,
                entry.actor_kind,
                entry.actor_id,
                entry.actor_label,
                entry.target_type,
                entry.target_id,
                entry.target_label,
                entry.tenant_id,
                entry.meta,
            )
            for entry in entries
        ] == [
            (
                action,
                by,
                user.id,
                user.email,
                "user",
                user.id,
                user.email,
                None,
                {"provider": "google", "reason": reason},
            )
        ]


@pytest_asyncio.fixture
async def google(prepared_database: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Google]:
    settings = Settings(
        _env_file=None,
        environment="test",
        database_url=prepared_database,
        log_format="console",
        log_level="CRITICAL",
        cors_origins=[],
        rate_limit_enabled=False,
        google_enabled=True,
        google_client_id=CLIENT_ID,
        google_client_secret="a-test-client-secret",
        google_redirect_uri=REDIRECT_URI,
    )
    exchange = _Exchange()
    monkeypatch.setattr(_StubbedClient, "exchange_result", exchange)
    monkeypatch.setattr(google_routes, "GoogleOAuthClient", _StubbedClient)
    monkeypatch.setattr(google_routes, "_KEY_RING", _FixedKeyRing())
    database = Database(settings)
    application = create_app(settings)
    application.state.database = database
    application.state.redis = _FlowRedis()
    async with AsyncClient(
        transport=ASGITransport(app=application), base_url="http://wasla.test"
    ) as http:
        running = _Google(http=http, settings=settings, database=database, exchange=exchange)
        try:
            yield running
        finally:
            async with database.session() as session:
                await session.execute(delete(AuditLog).where(AuditLog.target_id.in_(running.made)))
                await session.execute(delete(User).where(User.id.in_(running.made)))
            await database.dispose()


# ------------------------------------------------------------------ signing in


@pytest.mark.parametrize(
    ("state", "status", "reason"),
    [
        ({"is_active": False}, 403, "account_disabled"),
        ({"deleted": True}, 401, "account_deleted"),
    ],
)
async def test_a_refused_sign_in_to_a_known_account_is_kept(
    google: _Google, state: dict[str, bool], status: int, reason: str
) -> None:
    """And it is the only thing kept: the name and picture Google sent are not."""
    user = await google.account("closed", subject=google.subject, **state)

    answer = await google.sign_in()

    assert answer.status_code == status, answer.text
    await google.assert_kept(
        user, AuditAction.GOOGLE_LOGIN_FAILED, by=AuditActorKind.SYSTEM, reason=reason
    )
    async with google.database.session() as session:
        stored = await session.get(User, user.id)
        assert stored is not None
        assert (stored.full_name, stored.avatar_url) == (CHOSEN_NAME, None)


async def test_a_first_sign_in_onto_a_registered_address_is_kept(google: _Google) -> None:
    user = await google.account("registered")

    answer = await google.sign_in(email=user.email)

    assert answer.status_code == 409, answer.text
    await google.assert_kept(
        user,
        AuditAction.GOOGLE_LOGIN_FAILED,
        by=AuditActorKind.SYSTEM,
        reason="address_already_registered",
    )
    assert await google.owners() == {}


async def test_a_refusal_that_names_no_account_still_writes_nothing(google: _Google) -> None:
    """The callback is open to anybody, so a row a stranger can cause is a way to flood the trail.

    The address is registered, but Google has not verified that the caller holds it.
    """
    user = await google.account("registered")

    answer = await google.sign_in(email=user.email, email_verified=False)

    assert answer.status_code == 401, answer.text
    async with google.database.session() as session:
        about = select(AuditLog).where(AuditLog.target_label == user.email)
        assert (await session.scalars(about)).all() == []


# ------------------------------------------------------------------ connecting


async def test_a_link_finished_by_another_account_is_kept(google: _Google) -> None:
    starter = await google.account("starter")
    finisher = await google.account("finisher")

    answer = await google.link(finisher, started_by=starter)

    assert answer.status_code == 401, answer.text
    await google.assert_kept(
        finisher,
        AuditAction.GOOGLE_IDENTITY_LINK_FAILED,
        by=AuditActorKind.USER,
        reason="flow_owner_mismatch",
    )
    assert await google.owners() == {}


async def test_connecting_somebody_elses_google_account_is_kept(google: _Google) -> None:
    """The one worth most in the trail: its owner may ask later whether anybody tried."""
    owner = await google.account("owner", subject=google.subject)
    other = await google.account("other")

    answer = await google.link(other)

    assert answer.status_code == 409, answer.text
    assert answer.json()["error"]["code"] == "google_identity_in_use"
    await google.assert_kept(
        other,
        AuditAction.GOOGLE_IDENTITY_LINK_FAILED,
        by=AuditActorKind.USER,
        reason="owned_by_another_account",
    )
    assert await google.owners() == {google.subject: owner.id}


@pytest.mark.parametrize(
    ("connected", "reason"),
    [("the same", "already_linked_here"), ("another", "already_connected")],
)
async def test_connecting_google_twice_is_kept(
    google: _Google, connected: str, reason: str
) -> None:
    subject = google.subject if connected == "the same" else f"{google.subject}-before"
    user = await google.account("linked", subject=subject)

    answer = await google.link(user)

    assert answer.status_code == 409, answer.text
    assert answer.json()["error"]["code"] == "google_already_connected"
    await google.assert_kept(
        user, AuditAction.GOOGLE_IDENTITY_LINK_FAILED, by=AuditActorKind.USER, reason=reason
    )
    assert await google.owners() == {subject: user.id}


async def test_a_link_that_loses_the_race_is_kept(
    google: _Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody connects the same Google account between this request's look and its insert.

    The database refuses the insert, which ends the transaction the entry would
    have been written in - so this refusal needs more than a commit to be kept.
    """
    rival = await google.account("rival")
    user = await google.account("late")
    look = FederatedIdentityRepository.get_for_user

    async def look_then_lose(
        repository: FederatedIdentityRepository, *, user_id: uuid.UUID, provider: IdentityProvider
    ) -> FederatedIdentity | None:
        found = await look(repository, user_id=user_id, provider=provider)
        await google.connect(rival, google.subject)
        return found

    monkeypatch.setattr(FederatedIdentityRepository, "get_for_user", look_then_lose)

    answer = await google.link(user)

    assert answer.status_code == 409, answer.text
    await google.assert_kept(
        user,
        AuditAction.GOOGLE_IDENTITY_LINK_FAILED,
        by=AuditActorKind.USER,
        reason="lost_race",
    )
    assert await google.owners() == {google.subject: rival.id}


# --------------------------------------------- proving it again, to close an account


async def test_a_proof_finished_by_another_account_is_kept(google: _Google) -> None:
    starter = await google.account("starter", subject=google.subject)
    finisher = await google.account("finisher")

    answer = await google.reauthenticate(finisher, started_by=starter)

    assert answer.status_code == 401, answer.text
    await google.assert_kept(
        finisher,
        AuditAction.GOOGLE_LOGIN_FAILED,
        by=AuditActorKind.SYSTEM,
        reason="reauth_flow_owner_mismatch",
    )


async def test_a_proof_with_the_wrong_google_account_is_kept(google: _Google) -> None:
    user = await google.account("leaving", subject=f"{google.subject}-before")

    answer = await google.reauthenticate(user)

    assert answer.status_code == 401, answer.text
    await google.assert_kept(
        user,
        AuditAction.GOOGLE_LOGIN_FAILED,
        by=AuditActorKind.SYSTEM,
        reason="reauth_subject_mismatch",
    )
