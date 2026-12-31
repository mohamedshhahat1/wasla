"""Async database engine and session management.

One ``Database`` instance is created per process during application startup and
stored on the application state, so the engine and its connection pool are
shared. Sessions are short-lived and request-scoped.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.shared.config.settings import Settings
from app.shared.database.after_commit import run_committed
from app.shared.database.pgvector_version import pgvector_problem
from app.shared.exceptions import DependencyUnavailableError
from app.shared.observability.logging import get_logger
from app.shared.observability.tracing import DB_SYSTEM, DB_SYSTEM_VALUE, span

logger = get_logger(__name__)

#: One name for every unit of work, because a span name has to be bounded and
#: what varies between two of these is the statements inside, which are
#: deliberately not exported.
DB_SESSION_SPAN: Final = "db.session"


def session_timeouts(settings: Settings) -> dict[str, str]:
    """The per-session bounds every application connection starts with (DB-007).

    Sent as connection-startup parameters, so they hold from the first
    statement and cannot be forgotten by a code path; a unit of work that
    legitimately needs longer - the workspace purge - raises its own with
    `SET LOCAL`, which ends with its transaction.
    """
    return {
        "statement_timeout": str(settings.database_statement_timeout_ms),
        "lock_timeout": str(settings.database_lock_timeout_ms),
        "idle_in_transaction_session_timeout": str(
            settings.database_idle_in_transaction_timeout_ms
        ),
    }


#: Every connection Wasla opens reads and writes `timestamptz` in UTC (TZ-06).
#: A server whose own `TimeZone` is, say, Africa/Cairo would otherwise move
#: every `date_trunc('day', ...)` and `::date` boundary to its midnight.
UTC_SESSION: Final[dict[str, str]] = {"TimeZone": "UTC"}


def utc_connect_args(url: str) -> dict[str, Any]:
    """Connect arguments pinning the session time zone, for an engine opened outside `Database`.

    The scripts and Alembic open their own engines; each passes these so no
    connection of this application inherits the server's zone. Only asyncpg
    takes `server_settings`; another driver gets nothing.
    """
    if "asyncpg" not in url:
        return {}
    return {"server_settings": dict(UTC_SESSION)}


class Database:
    """Owns the async engine and hands out sessions."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._engine = create_async_engine(
            settings.database_url,
            echo=settings.database_echo,
            pool_pre_ping=True,
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            pool_timeout=settings.database_pool_timeout,
            pool_recycle=settings.database_pool_recycle_seconds,
            # **Bound parameters never reach a log line** (TOOL-10). Without
            # this, SQLAlchemy formats the statement's parameters into the
            # exception's own message, and anything that logs a database
            # failure with its traceback publishes them: a probe captured a
            # customer's name, an agent's handoff sentence and a follow-up body
            # in `[parameters: (...)]` blocks. That is exactly the content the
            # audit trail is built never to copy (ADR-052), reaching the log
            # store by another route, with a different retention story, on
            # precisely the failures an operator greps.
            #
            # What is lost is the values in a debugging session, and the trade
            # is not close: the statement, the constraint name and the SQLSTATE
            # are all still there, and they are what identifies the bug.
            hide_parameters=True,
            connect_args=self._connect_args(settings),
        )
        self._session_factory = async_sessionmaker(
            bind=self._engine,
            expire_on_commit=False,
            autoflush=False,
        )

    @staticmethod
    def _connect_args(settings: Settings) -> dict[str, Any]:
        """asyncpg-specific connect arguments, skipped for other drivers."""
        if "asyncpg" not in settings.database_url:
            return {}
        return {
            "timeout": settings.database_connect_timeout_seconds,
            "server_settings": {
                "application_name": settings.app_name.lower(),
                **session_timeouts(settings),
                **UTC_SESSION,
            },
        }

    @property
    def engine(self) -> AsyncEngine:
        return self._engine

    @property
    def max_overflow(self) -> int:
        """How many connections this pool may open beyond its size.

        Read from settings rather than from the pool, because `QueuePool` keeps
        the number private and this object is where it was decided. Published
        as a metric so an operator can compute pool saturation - the useful
        denominator is `pool_size + max_overflow`, and half of it is otherwise
        invisible to a scraper.
        """
        return self._settings.database_max_overflow

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        return self._session_factory

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Yield a session, committing on success and rolling back on failure.

        Used directly by the workers, where this *is* the unit of work. Requests
        take a different path: they commit inside the handler chain rather than
        here, because a commit in this teardown finishes after the response has
        already been sent (see `app.shared.http.dependencies.get_session`). The commit
        below is then a no-op for them - the transaction is already closed - and
        the rollback still does its job on the way out of an exception.

        The span around it is what makes ADR-080 visible rather than merely
        true: in a traced agent turn the database spans *end* before the
        provider span begins, so a reader can see the connection went back to
        the pool instead of having to trust that it did. It carries
        `db.system` and nothing else - no statement, no parameters, no row
        counts, none of which could be bounded or safe.
        """
        with span(DB_SESSION_SPAN, attributes={DB_SYSTEM: DB_SYSTEM_VALUE}):
            session = self._session_factory()
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise
            else:
                # After the commit, outside the rollback: what was deferred until
                # this unit of work was durable (RGM-16). Never raises.
                await run_committed(session)
            finally:
                await session.close()

    async def check(self, timeout_seconds: float | None = None) -> None:
        """Verify connectivity. Raises DependencyUnavailableError on failure."""
        limit = self._settings.health_check_timeout_seconds
        if timeout_seconds is not None:
            limit = timeout_seconds
        try:
            async with asyncio.timeout(limit):
                await self._select_one()
        except DependencyUnavailableError:
            raise
        except Exception as exc:
            logger.warning(
                "health.database_unavailable",
                extra={"event": "health.database_unavailable", "reason": type(exc).__name__},
            )
            raise DependencyUnavailableError(
                "PostgreSQL is unavailable.",
                details={"dependency": "postgresql"},
            ) from exc

    async def _select_one(self) -> None:
        async with self._engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
            # A database on a pgvector older than knowledge search needs answers
            # every query but this one and fails every search (RV-03, FX-1.3).
            problem = await pgvector_problem(connection)
        if problem is not None:
            raise DependencyUnavailableError(problem, details={"dependency": "postgresql"})

    async def dispose(self) -> None:
        """Close all pooled connections."""
        await self._engine.dispose()


@asynccontextmanager
async def released(session: AsyncSession) -> AsyncIterator[None]:
    """Hand this session's connection back while something slow happens.

    For calls that take a network round trip to somebody else's API. A pooled
    connection held across an inference is a connection no other worker can
    use, and it makes the effective concurrency of an agent turn
    `pool_size + max_overflow` rather than the queue depth - which is the
    bottleneck this exists to remove (ADR-080).

    **It commits.** That is not a side effect to work around, it is the
    mechanism: SQLAlchemy returns a connection to the pool when the transaction
    ends, so nothing short of ending it releases anything. Two consequences
    the caller has to mean:

    - Everything staged so far becomes durable. Callers therefore use this at a
      point where what is staged is a finished unit of work - a sentiment
      reading and the request that paid for it, a tool's rows and its audit
      entry - and never mid-write.
    - The transaction that resumes afterwards is a *new* one, so anything read
      before the call is a snapshot from before it. `expire_on_commit=False`
      keeps those objects readable, which is what makes the snapshot usable;
      what it does not do is make it fresh. State that may have changed while
      the provider was thinking has to be read again, deliberately, by the
      caller that cares.

    Nothing may touch the session inside the block. Doing so silently opens a
    new transaction and checks a connection straight back out, which is the
    regression `tests/integration/test_provider_session_lifetime.py` exists to
    catch.
    """
    await session.commit()
    yield
