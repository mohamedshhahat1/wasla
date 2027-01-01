"""Shared test fixtures.

httpx's ASGITransport does not run lifespan events, so infrastructure is
injected onto the application state directly. The suite therefore needs no
PostgreSQL, Redis, Meta or OpenAI credentials.
"""

from __future__ import annotations

import gc
import ipaddress
import os
import pathlib
import socket

# Set before anything imports `app`, and that ordering is load-bearing.
# `app/main.py` builds a `Settings` at module scope, and the settings validator
# now requires a real `JWT_SECRET` in every environment except `test` - so
# importing the application with no `ENVIRONMENT` set would raise during
# collection rather than run the suite. Pinning it here makes the suite
# self-sufficient no matter what the developer's shell happens to hold, and
# `setdefault` leaves an explicit override alone.
os.environ.setdefault("ENVIRONMENT", "test")

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

# Aliased: the fixture below is also called `app`, and one name for both
# made the module unreachable from inside it.
import app as app_package
from app.bootstrap.wiring import install as install_ports
from app.main import create_app
from app.modules.billing.dependencies import get_entitlement_service
from app.modules.billing.entitlements.entitlement_service import Entitlement
from app.modules.billing.models.billing import LimitKey
from app.shared.config.settings import Settings
from app.shared.exceptions import DependencyUnavailableError

# The suite must test the checkout it lives in, and until AUTHZ-07 was fixed it
# could silently not. An editable install left behind by an older clone pointed
# `app` at a different directory entirely, so a pytest started from anywhere but
# the repository root imported *that* tree - and an audit reading it reported a
# route matrix of 98 routes for a checkout that has 138. Nothing failed; the
# numbers were simply about somewhere else.
#
# Checked at collection, because by here the imports above have already bound
# whichever `app` was going to win. Derived from this file's own location rather
# than written down: a hardcoded path is the same bug wearing a different hat,
# passing on the machine it was written on and misleading everywhere else.
_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
_APP_ROOT = pathlib.Path(app_package.__file__).resolve()
if _REPO_ROOT not in _APP_ROOT.parents:  # pragma: no cover - an environment fault
    raise RuntimeError(
        f"tests import `app` from {_APP_ROOT}, which is outside this checkout "
        f"({_REPO_ROOT}). A stale editable install is shadowing the working tree; "
        f"reinstall with `pip install -e .` from {_REPO_ROOT}."
    )


# Services are tested without an application or a worker, and ask the same ports.
install_ports()


class FakeRedisCommands:
    """The Redis commands a request issues: enqueueing work, and counting it.

    Reserving, releasing and dead-lettering belong to the worker, which is
    covered by its own fake. Implementing them here would invite a route to
    start using them.

    The counter commands exist because the rate limiter runs inside the request
    path. They are only reached by tests that switch limiting on - the default
    settings fixture leaves it off.
    """

    def __init__(self) -> None:
        self.pushed: dict[str, list[str]] = {}
        self.counters: dict[str, int] = {}
        self.expiries: dict[str, int] = {}

    async def rpush(self, key: str, value: str) -> int:
        queue = self.pushed.setdefault(key, [])
        queue.append(value)
        return len(queue)

    async def incr(self, key: str) -> int:
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def expire(self, key: str, seconds: int) -> bool:
        self.expiries[key] = seconds
        return True

    async def ttl(self, key: str) -> int:
        return self.expiries.get(key, -1)

    def register_script(self, source: str) -> _RefusedScript:
        """Let a queue be *built*, without letting a route run one.

        `ReliableQueue.__init__` registers its terminal-transition scripts, so a
        request that constructs a queue to enqueue work now touches this. That
        is registration rather than execution, and it has to succeed.

        Calling the script is a different matter, and it raises. Dead-lettering
        and retry scheduling belong to the worker, exactly as reserving and
        releasing do - and the reason this class implements so little is that
        implementing them here would invite a route to start using them.
        """
        return _RefusedScript(source)


class _RefusedScript:
    """A registered script a request may hold and must never run."""

    def __init__(self, source: str) -> None:
        self._source = source

    async def __call__(self, *, keys: list[str], args: list[object]) -> int:
        raise AssertionError(
            "a request ran a queue's terminal-transition script; "
            "dead-lettering and retry scheduling belong to the worker"
        )


class FakeDependency:
    """Stands in for the database or Redis client.

    The check signature mirrors the real clients so the fake stays honest.
    """

    def __init__(self, *, name: str, healthy: bool = True) -> None:
        self.name = name
        self.healthy = healthy
        self.calls = 0
        self.commands = FakeRedisCommands()
        # A real engine, deliberately, over a URL nothing ever dials. Creating
        # one builds the connection pool without connecting, so the pool gauges
        # the scrape reads are read off the same `QueuePool` a deployment has -
        # all zero, because nothing has been checked out, which is exactly what
        # is true. Faking the numbers instead would let the exposition claim a
        # metric the real code path could not produce.
        self._engine = create_async_engine("postgresql+asyncpg://unused/unused")

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Mirrors Database.session, yielding a session bound to nothing.

        Routes that reject a request before touching the database - an absent
        bearer token, a failed authorization check - resolve their session
        dependency all the same, so one has to exist. It is deliberately
        unbound: a test that reaches an actual query fails loudly here instead
        of silently passing against a stub, and belongs in the PostgreSQL-backed
        suite or should override the service dependency outright.
        """
        yield AsyncSession()

    @property
    def client(self) -> FakeRedisCommands:
        """Mirrors RedisClient.client, which routes that queue work reach for."""
        return self.commands

    @property
    def engine(self) -> AsyncEngine:
        """Mirrors Database.engine, which the scrape reads pool depth from."""
        return self._engine

    @property
    def max_overflow(self) -> int:
        """Mirrors Database.max_overflow, the other half of pool saturation."""
        return 10

    async def check(self, timeout_seconds: float | None = None) -> None:
        self.calls += 1
        if not self.healthy:
            raise DependencyUnavailableError(
                f"{self.name} is unavailable.",
                details={"dependency": self.name},
            )

    async def close(self) -> None:
        return None

    async def dispose(self) -> None:
        return None


# What a test may still look up: an address literal (every service the suites
# run against is reached by one, or by `localhost`) - never a name that only
# the network could answer.
_REAL_GETADDRINFO = socket.getaddrinfo
_LOCAL_NAMES = frozenset({"localhost", "localhost.localdomain"})


def _is_address_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


@pytest.fixture(scope="module", autouse=True)
def _cleaned_up_between_files() -> None:
    """Python's own cleanup happens between test files, not in the middle of a timed test.

    A full garbage collection stops the whole process, event loop included,
    while it walks every live object. A CI shard ends with over a million of
    them, and one walk took up to a second: enough to fail a test that gives a
    worker a half-second lease, or allows the loop no pause of a second, for
    something that is not in the code.

    So each file starts with a collection, and what is still alive after it is
    frozen. The ones that follow walk only what the file itself makes: 0.2 s at
    most where it was measured.
    """
    gc.collect()
    gc.freeze()


@pytest.fixture(autouse=True)
def _no_live_dns(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test resolves a real host name, so no test can reach a real provider (OMNI-024).

    It happened: a seam moved under the delivery-protocol suite, the patch that
    was its provider double reached nothing, and its sends went to the real
    Graph API with a fixture token - silently, because the refusal looked like
    any other provider answer. With every name lookup refused here, a double
    that stops intercepting fails on the lookup instead.

    Address literals and `localhost` still resolve, which is how the suites
    reach PostgreSQL, Redis and the object store. A test that needs a name
    answered injects a resolver (`app.shared.security.net.static_resolver`) or patches
    `getaddrinfo` itself, which overrides this for that test. The opt-in
    real-provider suite is the one exception: reaching the provider is its point.
    """
    if "real_provider" in request.node.path.parts:
        return

    def guarded(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host
        if name is None or name.lower() in _LOCAL_NAMES or _is_address_literal(name):
            return _REAL_GETADDRINFO(host, *args, **kwargs)
        raise socket.gaierror(
            socket.EAI_NONAME, f"live DNS is disabled in the test suite (asked for {name!r})"
        )

    monkeypatch.setattr(socket, "getaddrinfo", guarded)


@pytest.fixture(autouse=True)
def _quiet_hours_only_where_tested(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quiet hours bind only the tests that are about them (TZ-03).

    Every workspace has quiet hours on from the start - 22:00 to 09:00 in its
    own zone - and most suites drive campaigns at the real time of day. Left
    alone, the same suite would pass by day and wait at night: a campaign
    suite run at 23:00 Cairo time would find every campaign waiting for the
    morning. So outside a test marked `quiet_hours` the window is never open,
    exactly as for a workspace that switched quiet hours off. Every test of
    the window itself carries the mark and runs the real check, at times it
    chooses.
    """
    if request.node.get_closest_marker("quiet_hours") is not None:
        return
    from app.modules.workspaces.rules.quiet_hours import QuietHours

    monkeypatch.setattr(QuietHours, "contains", lambda self, at: False)


@pytest.fixture(autouse=True)
def _messaging_limit_only_where_tested(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Meta's messaging limit binds only the tests that are about it (LIM-01, LIM-04).

    A number whose portfolio limit was never read is neither scheduled nor
    sent (fail closed), and seventy-odd suites build numbers directly, with no
    portfolio, and drive campaigns through them. Outside a test marked
    `messaging_limit` every number's limit therefore reads as known and
    unlimited - the world every one of those suites was written in - and the
    limit read never reaches the network. Every test of the limit, the ledger
    and the budget carries the mark and runs the real reads, rows and locks.
    """
    if request.node.get_closest_marker("messaging_limit") is not None:
        return
    from app.modules.campaigns.services import (
        campaign_lifecycle,
        campaign_planner,
        campaign_sending,
    )
    from app.modules.channels.providers.whatsapp.messaging_limit import (
        MessagingLimitUnreadableError,
        MetaMessagingLimitReader,
    )
    from app.modules.channels.services import messaging_limit_service

    async def unlimited(session: Any, account_id: Any) -> Any:
        return messaging_limit_service.PortfolioLimit(
            portfolio_id=None, known=True, messaging_limit=None
        )

    async def unreadable(self: Any, *, access_token: str, phone_number_id: str) -> str:
        raise MessagingLimitUnreadableError()

    for reader in (messaging_limit_service, campaign_planner, campaign_lifecycle, campaign_sending):
        monkeypatch.setattr(reader, "limit_for_account", unlimited)
    monkeypatch.setattr(MetaMessagingLimitReader, "read", unreadable)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        log_format="console",
        log_level="WARNING",
        cors_origins=[],
        # Off by default here, and deliberately. A limiter counting across a
        # file makes every test in it order-dependent: the eleventh login would
        # fail for a reason the test never mentions. The limiter has its own
        # tests, which switch it on.
        rate_limit_enabled=False,
    )


@pytest.fixture
def fake_database() -> FakeDependency:
    return FakeDependency(name="postgresql")


@pytest.fixture
def fake_redis() -> FakeDependency:
    return FakeDependency(name="redis")


class AllowingEntitlements:
    """An entitlement service that permits everything, and queries nothing.

    Routes that create a limited resource declare a plan-limit guard, and that
    guard reads the database - a count of agents, a sum of usage. The fake
    session here is deliberately unbound, so without this override every
    endpoint test that merely stubs its own service would fail on a query it is
    not about.

    Allowing by default is the right bias for these tests: they exist to pin
    routing, shapes and roles. What a limit actually does is proved against real
    rows in `tests/integration/test_entitlements.py`, and the refusals are
    proved in `test_plan_enforcement.py` by overriding this again.
    """

    async def check(self, key: LimitKey, *, additional: int = 1) -> Entitlement:
        return Entitlement(key=key, limit=None, used=0, allowed=True)

    async def require(self, key: LimitKey, *, additional: int = 1) -> Entitlement:
        return await self.check(key, additional=additional)

    async def reserve_or_refuse(self, key: LimitKey, *, additional: int = 1) -> Entitlement:
        return await self.check(key, additional=additional)

    async def allows(self, key: LimitKey, *, additional: int = 1) -> bool:
        return True

    async def snapshot(self, keys: Sequence[LimitKey] | None = None) -> list[Entitlement]:
        return [await self.check(key, additional=0) for key in LimitKey]


@pytest.fixture
def app(
    settings: Settings,
    fake_database: FakeDependency,
    fake_redis: FakeDependency,
) -> FastAPI:
    application = create_app(settings)
    application.state.database = fake_database
    application.state.redis = fake_redis
    application.dependency_overrides[get_entitlement_service] = AllowingEntitlements
    return application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://wasla.test",
    ) as http_client:
        yield http_client
