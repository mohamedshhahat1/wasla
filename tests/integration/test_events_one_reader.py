"""One Redis connection reads for every workspace a process serves (ARCH-01).

The hub used to block one connection of the shared pool per workspace with an
open inbox. At the pool's size every other use of Redis in that process failed:
refresh tokens, logout, stream tickets and the job queues.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import cast

import pytest
import pytest_asyncio

from app.modules.realtime.hub import StreamHub, Ticket
from app.shared.config.settings import Settings
from app.shared.database.session import Database
from app.shared.realtime import stream_key
from app.shared.redis import RedisClient
from tests.redis_url import shared_redis_url

pytestmark = pytest.mark.integration

#: Far below the forty workspaces, as twenty was below a real process's.
POOL = 4
WORKSPACES = 40


@pytest_asyncio.fixture
async def client() -> AsyncIterator[RedisClient]:
    made = RedisClient(
        Settings(
            _env_file=None,
            environment="test",
            redis_url=shared_redis_url(),
            redis_max_connections=POOL,
        )
    )
    yield made
    await made.close()


@pytest_asyncio.fixture
async def hub(client: RedisClient) -> AsyncIterator[StreamHub]:
    # The watcher sleeps a whole keep-alive first, so it never reads here.
    made = StreamHub(client.client, cast(Database, None), keepalive_seconds=3600)
    yield made
    await made.stop()


def _ticket(tenant_id: uuid.UUID) -> Ticket:
    return Ticket(user_id=uuid.uuid4(), tenant_id=tenant_id, token_version=1)


async def _hint(client: RedisClient, tenant_id: uuid.UUID, number: int) -> None:
    key = stream_key(tenant_id)
    await client.client.xadd(key, {"type": "test", "data": json.dumps({"n": number})})
    await client.client.expire(key, 60)


async def _next(subscriber: object, within: float = 2.0) -> int:
    item = await asyncio.wait_for(subscriber.queue.get(), timeout=within)  # type: ignore[attr-defined]
    return int(json.loads(item[2])["n"])


async def test_more_workspaces_than_connections_leave_redis_usable(
    client: RedisClient, hub: StreamHub
) -> None:
    tenants = [uuid.uuid4() for _ in range(WORKSPACES)]
    subscribers = [
        hub.subscribe(tenant, start="0-0", ticket=_ticket(tenant), stream_id=str(index))
        for index, tenant in enumerate(tenants)
    ]
    await asyncio.sleep(0.2)  # the reader is inside its blocking read

    await client.check()
    for index, tenant in enumerate(tenants):
        await _hint(client, tenant, index)

    received = await asyncio.gather(*(_next(subscriber) for subscriber in subscribers))
    assert received == list(range(WORKSPACES)), "each workspace got its own hint"
    assert all(subscriber.queue.empty() for subscriber in subscribers), "and nobody else's"


async def test_a_workspace_joining_a_blocked_read_is_not_kept_waiting(
    client: RedisClient, hub: StreamHub
) -> None:
    first, second = uuid.uuid4(), uuid.uuid4()
    hub.subscribe(first, start="0-0", ticket=_ticket(first), stream_id="a")
    await asyncio.sleep(0.2)

    late = hub.subscribe(second, start="0-0", ticket=_ticket(second), stream_id="b")
    await _hint(client, second, 7)

    # The read it interrupts would have blocked for five seconds.
    assert await _next(late, within=1.5) == 7


async def test_interrupted_reads_neither_lose_nor_repeat_a_hint(
    client: RedisClient, hub: StreamHub
) -> None:
    tenant = uuid.uuid4()
    subscriber = hub.subscribe(tenant, start="0-0", ticket=_ticket(tenant), stream_id="a")
    for number in range(60):
        await _hint(client, tenant, number)
        other = uuid.uuid4()
        hub.subscribe(other, start="0-0", ticket=_ticket(other), stream_id=str(number))

    assert [await _next(subscriber) for _ in range(60)] == list(range(60))
    await asyncio.sleep(0.2)
    assert subscriber.queue.empty()


async def test_a_workspace_that_returns_is_read_from_its_new_start(
    client: RedisClient, hub: StreamHub
) -> None:
    stays, leaves = uuid.uuid4(), uuid.uuid4()
    hub.subscribe(stays, start="0-0", ticket=_ticket(stays), stream_id="s")
    gone = hub.subscribe(leaves, start="0-0", ticket=_ticket(leaves), stream_id="g")
    await _hint(client, leaves, 1)
    assert await _next(gone) == 1
    hub.unsubscribe(leaves, gone)
    await _hint(client, leaves, 2)

    back = hub.subscribe(leaves, start="0-0", ticket=_ticket(leaves), stream_id="g2")

    assert [await _next(back), await _next(back)] == [1, 2]


async def test_the_last_stream_to_leave_ends_the_reader(hub: StreamHub) -> None:
    tenant = uuid.uuid4()
    subscriber = hub.subscribe(tenant, start="0-0", ticket=_ticket(tenant), stream_id="a")
    reader = hub._reader
    assert reader is not None

    hub.unsubscribe(tenant, subscriber)
    await asyncio.wait({reader}, timeout=2)

    assert reader.cancelled()
    assert hub._reader is None
