"""The inbox's event stream: tickets, one reader per process, and the SSE frames (RT-01, RT-05).

**A ticket, because EventSource cannot set headers** (WHATWG HTML, "Server-sent
events": the constructor takes a URL and `withCredentials`, nothing else). An
authenticated member asks `POST /events/ticket` for a random single-use
ticket, valid `RT_TICKET_TTL_SECONDS`, bound to (user, workspace, token
version) and stored hashed in Redis; the stream route redeems it with GETDEL,
so it works once. The ticket is never logged.

**One Redis reader per process** (RT-03, ARCH-01). A stream does not hold a
Redis connection of its own, and neither does a workspace: the hub runs one
`XREAD BLOCK` over the streams of every workspace with a subscriber here and
fans each entry out to that workspace's queues. One read per workspace held one
connection of the shared pool per open inbox, so about twenty workspaces left
nothing for refresh tokens, logout or the job queues.

**What a stream re-checks** at every keep-alive: the person's token version
(logout, password change), their membership in the workspace, the workspace
still being served, and whether they opened a stream on another workspace
since (`workspace_switched` - one active workspace per person, as a session
has). Any of those closes it with an event `closed` and its reason.

**Every member reads every conversation of their workspace** today (the route
table: MEMBER on the inbox). The stream delivers exactly the workspace's hints,
which are ids only; `may_read` is the seam where a narrower rule would go.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import secrets
import uuid
import weakref
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import anyio
from redis.asyncio import Redis
from sqlalchemy import select
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.modules.identity.models.user import User
from app.modules.realtime import streams as realtime_streams
from app.modules.workspaces.models.enums import MembershipStatus
from app.modules.workspaces.models.membership import Membership
from app.modules.workspaces.services.workspace_serving import workspace_is_served
from app.shared.database.session import Database
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import EVENT_STREAMS_OPEN, record_events_stream_closed
from app.shared.realtime import CLOSED, RESYNC, stream_key

logger = get_logger(__name__)

_TICKET: Final = "wasla:rt:ticket:"
_ACTIVE_WORKSPACE: Final = "wasla:rt:workspace:"
#: The browser's reconnect delay (the SSE `retry:` field), in milliseconds.
RETRY_MILLISECONDS: Final = 3000
#: How long one XREAD blocks before the reader looks at its subscribers again.
_BLOCK_MILLISECONDS: Final = 5000


@dataclass(frozen=True, slots=True)
class Ticket:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    token_version: int


def _hash(ticket: str) -> str:
    return hashlib.sha256(ticket.encode()).hexdigest()


async def issue_ticket(
    redis: Redis, *, user_id: uuid.UUID, tenant_id: uuid.UUID, token_version: int, ttl: int
) -> tuple[str, datetime]:
    """A single-use ticket for one stream, and when it expires."""
    token = secrets.token_urlsafe(32)
    value = json.dumps(
        {"user_id": str(user_id), "tenant_id": str(tenant_id), "token_version": token_version}
    )
    await redis.set(f"{_TICKET}{_hash(token)}", value, ex=ttl)
    return token, datetime.now(UTC) + timedelta(seconds=ttl)


async def redeem_ticket(redis: Redis, ticket: str) -> Ticket | None:
    """The ticket's binding, once: GETDEL, so a second use finds nothing."""
    if not ticket or len(ticket) > 200:
        return None
    raw = await redis.getdel(f"{_TICKET}{_hash(ticket)}")
    if raw is None:
        return None
    stored = json.loads(raw)
    return Ticket(
        user_id=uuid.UUID(stored["user_id"]),
        tenant_id=uuid.UUID(stored["tenant_id"]),
        token_version=int(stored["token_version"]),
    )


# ------------------------------------------------------------------ the hub


@dataclass(eq=False)  # one subscriber is one stream: identity, so it can live in a set
class _Subscriber:
    ticket: Ticket
    stream_id: str
    queue: asyncio.Queue[tuple[str, str, str] | None] = field(
        default_factory=lambda: asyncio.Queue(maxsize=1000)
    )
    closing: str | None = None
    # Set when the queue was full and a hint was dropped: the stream says
    # `resync` so the client re-reads, rather than silently missing it.
    overflowed: bool = False


#: Every hub of this process, so a shutdown signal can close their streams.
_HUBS: Final[weakref.WeakSet[StreamHub]] = weakref.WeakSet()


class StreamHub:
    """This process's one reader, and a watcher per workspace with a subscriber.

    The reader fans hints out; the watcher re-checks every subscriber of the
    workspace once per keep-alive, in one batch (`closing_reasons`): the cost
    of the RT-05 checks grows with the number of workspaces a process serves,
    not with the number of open streams.
    """

    def __init__(self, redis: Redis, database: Database, *, keepalive_seconds: float) -> None:
        self._redis = redis
        self._database = database
        self._keepalive_seconds = keepalive_seconds
        self._subscribers: dict[uuid.UUID, set[_Subscriber]] = {}
        #: The last entry read of each workspace the reader follows.
        self._positions: dict[uuid.UUID, str] = {}
        self._reader: asyncio.Task[None] | None = None
        #: Set when a workspace joins, to interrupt a read that does not name it.
        self._joined = asyncio.Event()
        self._watchers: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        # Set by `close_all`: a stream that joins afterwards is closed at once.
        self._closed_with: str | None = None
        _HUBS.add(self)

    @property
    def open_streams(self) -> int:
        return sum(len(group) for group in self._subscribers.values())

    def subscribe(
        self, tenant_id: uuid.UUID, *, start: str, ticket: Ticket, stream_id: str
    ) -> _Subscriber:
        """Join the reader; a workspace new to it is read from `start`, never from `$`.

        `$` would mean "whatever arrives after my first XREAD", and a hint
        committed between this call and that read would reach nobody.
        """
        self._loop = asyncio.get_running_loop()
        subscriber = _Subscriber(ticket=ticket, stream_id=stream_id)
        self._subscribers.setdefault(tenant_id, set()).add(subscriber)
        EVENT_STREAMS_OPEN.add(1)
        if self._closed_with is not None:
            _close(subscriber, self._closed_with)
        if tenant_id not in self._positions:
            self._positions[tenant_id] = start
            self._joined.set()
        if self._reader is None or self._reader.done():
            self._reader = asyncio.create_task(self._read())
        watcher = self._watchers.get(tenant_id)
        if watcher is None or watcher.done():
            self._watchers[tenant_id] = asyncio.create_task(self._watch(tenant_id))
        return subscriber

    def unsubscribe(self, tenant_id: uuid.UUID, subscriber: _Subscriber) -> None:
        group = self._subscribers.get(tenant_id)
        if group is not None and subscriber in group:
            group.discard(subscriber)
            EVENT_STREAMS_OPEN.add(-1)
            if not group:
                self._subscribers.pop(tenant_id, None)
                self._positions.pop(tenant_id, None)
                watcher = self._watchers.pop(tenant_id, None)
                if watcher is not None:
                    watcher.cancel()
                if not self._positions and self._reader is not None:
                    self._reader.cancel()
                    self._reader = None

    async def _read(self) -> None:
        while self._positions:
            asked = dict(self._positions)
            try:
                found = await self._next_entries(asked)
            except Exception:
                logger.warning("events.reader_failed", extra={"event": "events.reader_failed"})
                await asyncio.sleep(1.0)
                continue
            tenants = {stream_key(tenant_id): tenant_id for tenant_id in asked}
            for stream, entries in found:
                tenant_id = tenants[_text(stream)]
                if self._positions.get(tenant_id) != asked[tenant_id]:
                    # Everyone left while this was read, and perhaps somebody
                    # came back with a start of their own: read again from it.
                    continue
                for entry_id, raw in entries:
                    self._deliver(tenant_id, _text(entry_id), _fields(raw))

    async def _next_entries(self, asked: dict[uuid.UUID, str]) -> list[tuple[Any, Any]]:
        """New entries of these workspaces, or nothing once another one joins.

        Blocked reads cannot be told about a new stream, and one left to finish
        would hold the newcomer's hints back for up to its whole block. Giving
        a read up loses nothing: positions move only when entries are delivered.
        """
        self._joined.clear()
        read = asyncio.ensure_future(
            self._redis.xread(
                {stream_key(tenant_id): last for tenant_id, last in asked.items()},
                block=_BLOCK_MILLISECONDS,
                count=200,
            )
        )
        joined = asyncio.create_task(self._joined.wait())
        try:
            await asyncio.wait({read, joined}, return_when=asyncio.FIRST_COMPLETED)
            return list(read.result() or ()) if read.done() else []
        finally:
            joined.cancel()
            if not read.done():
                read.cancel()
                # Until it has unwound, its connection is not back in the pool.
                await asyncio.gather(read, return_exceptions=True)

    def _deliver(self, tenant_id: uuid.UUID, entry_id: str, fields: dict[str, str]) -> None:
        self._positions[tenant_id] = entry_id
        item = (entry_id, fields.get("type", ""), fields.get("data", "{}"))
        for subscriber in list(self._subscribers.get(tenant_id, ())):
            try:
                subscriber.queue.put_nowait(item)
            except asyncio.QueueFull:
                subscriber.overflowed = True

    async def stop(self) -> None:
        """Cancel this hub's reader and watchers, and wait for them (shutdown)."""
        tasks = [*self._watchers.values(), *([self._reader] if self._reader else [])]
        self._watchers.clear()
        self._reader = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _watch(self, tenant_id: uuid.UUID) -> None:
        """Once per keep-alive: count every stream alive, and close those that must (RT-05)."""
        while self._subscribers.get(tenant_id):
            await asyncio.sleep(self._keepalive_seconds)
            group = [sub for sub in self._subscribers.get(tenant_id, ()) if sub.closing is None]
            if not group:
                continue
            try:
                await realtime_streams.refresh_many(
                    self._redis,
                    tenant_id=tenant_id,
                    streams=[(sub.stream_id, sub.ticket.user_id) for sub in group],
                    keepalive_seconds=self._keepalive_seconds,
                )
                reasons = await closing_reasons(
                    self._database, self._redis, tenant_id, [sub.ticket for sub in group]
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("events.watch_failed", extra={"event": "events.watch_failed"})
                continue
            for subscriber, reason in zip(group, reasons, strict=True):
                if reason is not None:
                    _close(subscriber, reason)

    def close_all(self, reason: str) -> None:
        """Every open stream of this process says `closed` and ends (graceful shutdown)."""
        self._closed_with = reason
        for group in list(self._subscribers.values()):
            for subscriber in list(group):
                _close(subscriber, reason)


def _close(subscriber: _Subscriber, reason: str) -> None:
    """Tell one stream to say `closed` with `reason` and end."""
    subscriber.closing = reason
    # The queue may be full: make room, the stream is ending anyway.
    while True:
        try:
            subscriber.queue.put_nowait(None)
            return
        except asyncio.QueueFull:
            subscriber.queue.get_nowait()


async def closing_reasons(
    database: Database, redis: Redis, tenant_id: uuid.UUID, tickets: list[Ticket]
) -> list[str | None]:
    """Why each of a workspace's streams must close now, or None - in one batch (RT-05).

    One Redis MGET of the people's active workspaces, one read of their token
    versions, one of their active memberships, one serving check.
    """
    people = sorted({ticket.user_id for ticket in tickets})
    keys = [f"{_ACTIVE_WORKSPACE}{person}" for person in people]
    active = dict(zip(people, await redis.mget(keys), strict=True))
    async with database.session() as session:
        rows = await session.execute(select(User.id, User.token_version).where(User.id.in_(people)))
        versions = {user_id: int(version) for user_id, version in rows.tuples()}
        members = set(
            (
                await session.execute(
                    select(Membership.user_id).where(
                        Membership.tenant_id == tenant_id,
                        Membership.user_id.in_(people),
                        Membership.status == MembershipStatus.ACTIVE,
                    )
                )
            ).scalars()
        )
        served = await workspace_is_served(session, tenant_id)
    reasons: list[str | None] = []
    for ticket in tickets:
        switched = active.get(ticket.user_id)
        if switched is not None and _text(switched) != str(tenant_id):
            reasons.append("workspace_switched")
        elif versions.get(ticket.user_id) != ticket.token_version:
            reasons.append("token_changed")
        elif ticket.user_id not in members:
            reasons.append("membership_revoked")
        elif not served:
            reasons.append("workspace_unavailable")
        else:
            reasons.append(None)
    return reasons


class EventStreamResponse(StreamingResponse):
    """`text/event-stream` whose generator is always closed when the response ends (FSR-02).

    A client that leaves while Starlette is awaiting `send` cancels the
    response with the stream's generator suspended at a `yield`: its
    `finally` - unsubscribing from the hub and uncounting the stream - would
    then wait for garbage collection, and in the meantime the hub's watcher
    keeps counting the gone stream alive. After five such tabs a person was
    refused `stream_limit` until the process restarted. Closing the generator
    here runs its `finally` however the response ended.
    """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            iterator = self.body_iterator
            if isinstance(iterator, AsyncGenerator):
                await asyncio.shield(iterator.aclose())


def close_every_stream(reason: str = "server_restart") -> None:
    """Close every open stream of this process; safe to call from a signal handler.

    Uvicorn waits for open connections to finish before it runs the lifespan's
    shutdown, so a stream must be told to end when the exit signal arrives, not
    after (RT-06): `app.serve.StreamClosingServer.handle_exit` calls this.
    """
    for hub in list(_HUBS):
        loop = hub._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(hub.close_all, reason)


async def stop_every_hub() -> None:
    """Cancel this process's hub readers and watchers (the lifespan's shutdown).

    By then every stream has ended; a reader blocked in `XREAD` must not
    outlive the Redis client it reads with.
    """
    for hub in list(_HUBS):
        await hub.stop()


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def _fields(raw: Any) -> dict[str, str]:
    return {_text(key): _text(value) for key, value in dict(raw or {}).items()}


# ------------------------------------------------------------------ frames


def frame(*, data: dict[str, Any], event: str | None = None, event_id: str | None = None) -> str:
    """One SSE event: `id:`, `event:`, `data:` lines and a blank line."""
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    if event is not None:
        lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, separators=(',', ':'))}")
    return "\n".join(lines) + "\n\n"


def may_read(_ticket: Ticket, _data: dict[str, Any]) -> bool:
    """Whether this person may read what the hint names: every member reads the inbox today."""
    return True


@dataclass
class StreamSession:
    """One open stream: what it was opened as, and how it is checked."""

    ticket: Ticket
    stream_id: str
    database: Database
    redis: Redis
    hub: StreamHub
    keepalive_seconds: float
    last_event_id: str | None = None

    async def closing_reason(self) -> str | None:
        """Why this stream must not open, or None (RT-05): the watcher's check, for one."""
        found = await closing_reasons(
            self.database, self.redis, self.ticket.tenant_id, [self.ticket]
        )
        return found[0]

    async def frames(self) -> AsyncIterator[str]:
        """The stream: retry, the catch-up since Last-Event-ID (or resync), then live hints."""
        await self.redis.set(
            f"{_ACTIVE_WORKSPACE}{self.ticket.user_id}",
            str(self.ticket.tenant_id),
            ex=int(self.keepalive_seconds * 4) + 3600,
        )
        # The newest hint before subscribing: everything after it reaches this
        # stream, either from the catch-up read below or from the reader.
        floor = self.last_event_id or await self._newest()
        subscriber = self.hub.subscribe(
            self.ticket.tenant_id, start=floor, ticket=self.ticket, stream_id=self.stream_id
        )
        loop = asyncio.get_running_loop()
        try:
            yield f"retry: {RETRY_MILLISECONDS}\n\n"
            async for text, last in self._catch_up(floor):
                floor = last
                yield text
            check_at = loop.time() + self.keepalive_seconds
            while True:
                idle = False
                try:
                    item = await asyncio.wait_for(
                        subscriber.queue.get(), timeout=max(0.0, check_at - loop.time())
                    )
                except TimeoutError:
                    item, idle = None, True
                if loop.time() >= check_at:
                    # On a schedule, not only when idle. The checks themselves
                    # are the hub's watcher, for every stream of the workspace.
                    check_at = loop.time() + self.keepalive_seconds
                    yield ": keep-alive\n\n"
                if idle:
                    continue
                if item is None:
                    yield await self._closed(subscriber.closing or "server_restart")
                    return
                if subscriber.overflowed:
                    subscriber.overflowed = False
                    yield frame(data={}, event=RESYNC)
                entry_id, kind, data = item
                if _before_or_at(entry_id, floor):
                    continue
                floor = entry_id
                payload = json.loads(data)
                if may_read(self.ticket, payload):
                    yield frame(data=payload, event=kind, event_id=entry_id)
        finally:
            self.hub.unsubscribe(self.ticket.tenant_id, subscriber)
            # Shielded (FSR-02): a stream ends by being cancelled when its
            # client leaves, and anyio cancels every await inside a cancelled
            # scope - an unshielded uncount would never run, and the person's
            # place would stay taken until three keep-alives were missed.
            with anyio.CancelScope(shield=True), contextlib.suppress(Exception):
                await realtime_streams.unregister(
                    self.redis,
                    stream_id=self.stream_id,
                    user_id=self.ticket.user_id,
                    tenant_id=self.ticket.tenant_id,
                )

    async def _newest(self) -> str:
        """The id of the workspace's newest hint, or `0-0` when it has none."""
        newest = await self.redis.xrevrange(stream_key(self.ticket.tenant_id), count=1)
        return _text(newest[0][0]) if newest else "0-0"

    async def _catch_up(self, floor: str) -> AsyncIterator[tuple[str, str]]:
        """Every hint after `floor`, each with its id (RT-01).

        For a reconnect, `floor` is the client's Last-Event-ID: when the stream
        no longer holds it the first event is `resync`, and the stream carries
        on from the newest hint. For a fresh open it is the newest hint seen
        before subscribing, and this reads what arrived since.
        """
        key = stream_key(self.ticket.tenant_id)
        if self.last_event_id is not None:
            oldest = await self.redis.xrange(key, count=1)
            if not oldest or _before(self.last_event_id, _text(oldest[0][0])):
                yield frame(data={}, event=RESYNC), await self._newest()
                return
        for entry_id, raw in await self.redis.xrange(key, min=f"({floor}"):
            identifier = _text(entry_id)
            fields = _fields(raw)
            payload = json.loads(fields.get("data", "{}"))
            if may_read(self.ticket, payload):
                yield (
                    frame(data=payload, event=fields.get("type"), event_id=identifier),
                    identifier,
                )

    async def _closed(self, reason: str) -> str:
        await record_events_stream_closed(reason)
        logger.info(
            "events.stream_closed", extra={"event": "events.stream_closed", "reason": reason}
        )
        return frame(data={"reason": reason}, event=CLOSED)


def _parts(entry_id: str) -> tuple[int, int]:
    milliseconds, _, sequence = entry_id.partition("-")
    return int(milliseconds), int(sequence or 0)


def _before(left: str, right: str) -> bool:
    try:
        return _parts(left) < _parts(right)
    except ValueError:
        return True


def _before_or_at(left: str, right: str) -> bool:
    try:
        return _parts(left) <= _parts(right)
    except ValueError:
        return False


def valid_event_id(value: str | None) -> str | None:
    """A Last-Event-ID that names a stream entry, or None."""
    if not value or len(value) > 40:
        return None
    try:
        _parts(value)
    except ValueError:
        return None
    return value


def new_stream_id() -> str:
    return uuid.uuid4().hex


__all__ = [
    "RETRY_MILLISECONDS",
    "EventStreamResponse",
    "StreamHub",
    "StreamSession",
    "Ticket",
    "close_every_stream",
    "frame",
    "issue_ticket",
    "may_read",
    "new_stream_id",
    "redeem_ticket",
    "stop_every_hub",
    "valid_event_id",
]
