"""One inbound message, one agent turn, however many envelopes carry it.

The queue is at-least-once by design and that is not being changed here. What is
being asserted is the thing the queue cannot assert for itself: that two
envelopes naming one customer message produce **one** logical turn, and that the
saving is taken before the expensive, billable, externally-visible part of the
turn rather than after it (WQ-01).

The distinction matters enough to be the point of this file. An idempotency key
on the final send alone would make `whatsapp_sends == 1` true while leaving two
sentiment classifications, two inferences, two tool loops and two bills - a
customer who is no longer answered twice, and a workspace still charged twice for
being nearly answered twice. So every assertion below counts provider calls, not
just messages.

Real PostgreSQL and real Redis. The two outbound hosts are the only things
stubbed, because what has to be counted is requests that genuinely left.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator, Awaitable
from datetime import UTC, datetime, timedelta
from typing import cast

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.modules.agents.models.agent import Agent, AgentStatus
from app.modules.agents.models.agent_turn import AgentTurn, AgentTurnState
from app.modules.agents.repositories.agent_turn_repository import AgentTurnRepository
from app.modules.agents.turn_queue import AgentJob, AgentQueue
from app.modules.channels.contracts import MessageKind, MessageOrigin
from app.modules.channels.models.whatsapp import (
    WhatsAppAccount,
    WhatsAppAccountStatus,
    WhatsAppEvent,
    WhatsAppEventKind,
    WhatsAppEventState,
)
from app.modules.contacts.models.contact import Contact
from app.modules.conversations.models.conversation import Conversation, Message, MessageDirection
from app.modules.workspaces.models.tenant import Tenant
from app.shared.config.settings import Settings
from app.shared.database.session import Database
from app.shared.redis import RedisClient
from app.workflows.agent_turn.worker import AgentWorker
from app.workflows.inbound_messages.recovery_worker import InboundRecoveryWorker
from tests.integration.ai_harness import wait_for_lock_waiter
from tests.redis_url import redis_url_for
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration


async def _int(result: Awaitable[int] | int) -> int:
    """Narrow a redis-py command result.

    One class backs both the sync and async clients, so every command is typed
    sync-or-async. The same narrowing `app.shared.jobs.queue._command` makes.
    """
    return await cast("Awaitable[int]", result)


async def _text(result: Awaitable[str | None] | str | None) -> str | None:
    return await cast("Awaitable[str | None]", result)


REDIS_URL = redis_url_for(13)
REPLY = "Yes, we are here."


class _Provider:
    """Counts what genuinely left the process, split by which API it went to.

    Both hosts share one transport so the counts cannot drift apart: a test that
    stubbed them separately could pass while one of them was never reached.
    """

    def __init__(self) -> None:
        self.sentiment = 0
        self.inference = 0
        self.sends = 0

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if "openai" in host:
            body = request.content.decode("utf-8", "replace") if request.content else ""
            if "sentiment" in body.lower():
                self.sentiment += 1
            else:
                self.inference += 1
            return httpx.Response(
                200,
                json={
                    "id": "resp_" + uuid.uuid4().hex[:8],
                    "model": "gpt-4o-mini",
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [{"type": "output_text", "text": REPLY}],
                        }
                    ],
                    "usage": {"input_tokens": 11, "output_tokens": 5},
                },
            )
        if "facebook" in host:
            self.sends += 1
            return httpx.Response(
                200,
                json={
                    "messages": [{"id": "wamid.OUT" + uuid.uuid4().hex[:10]}],
                    "contacts": [{"wa_id": "201555000222"}],
                },
            )
        raise AssertionError(f"the turn reached an unexpected host: {host}")


@pytest.fixture
def provider() -> _Provider:
    return _Provider()


@pytest.fixture
def stubbed_hosts(provider: _Provider, monkeypatch: pytest.MonkeyPatch) -> _Provider:
    """Point both outbound clients at the counting transport."""
    import app.modules.conversations.services.messaging_service as messaging_module
    import app.shared.openai.client as openai_client
    import app.workflows.agent_turn.worker as ai_worker

    transport = provider.transport()

    def openai(*_args: object, **_kwargs: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, base_url="https://api.openai.com")

    def whatsapp(*_args: object, **_kwargs: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, base_url="https://graph.facebook.com")

    monkeypatch.setattr(openai_client, "build_http_client", openai)
    monkeypatch.setattr(ai_worker, "build_http_client", openai)
    for name in ("build_http_client", "build_whatsapp_http_client"):
        if hasattr(messaging_module, name):
            monkeypatch.setattr(messaging_module, name, whatsapp)
    return provider


@pytest.fixture
async def turn_database(prepared_database: str) -> AsyncIterator[Database]:
    """A pool of the workers' own, because they commit on their own connections."""
    database = Database(_settings(prepared_database))
    try:
        yield database
    finally:
        await database.dispose()


@pytest.fixture
async def live_redis() -> AsyncIterator[Redis]:
    client = Redis.from_url(REDIS_URL, decode_responses=True)
    await client.flushdb()
    try:
        yield client
    finally:
        await client.flushdb()
        await client.aclose()


def _settings(url: str) -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        database_url=url,
        redis_url=REDIS_URL,
        openai_api_key="sk-test-not-real",
        meta_access_token="test-platform-token-not-real",
    )


def _namespace() -> str:
    """A queue of this test's own, so nothing here can see another test's jobs."""
    return f"test:agent-turn:{uuid.uuid4().hex[:10]}"


async def _seed(
    session: AsyncSession,
    *,
    conversations: int = 1,
) -> tuple[uuid.UUID, list[tuple[uuid.UUID, uuid.UUID]]]:
    """A workspace with a live number, a default agent, and N waiting messages.

    Each message gets an event aged past any grace window and left `RECEIVED`,
    which is exactly the state a webhook leaves behind when Redis refused it.
    Returns the workspace and the (conversation, message) pairs.
    """
    tenant = Tenant(timezone=TEST_TIMEZONE, name="Turns", slug=f"turns-{uuid.uuid4().hex[:8]}")
    session.add(tenant)
    await session.flush()

    account = WhatsAppAccount(
        tenant_id=tenant.id,
        phone_number_id=f"PN-{uuid.uuid4().hex[:8]}",
        waba_id="waba-turns",
        display_phone_number="+20 100 000 0001",
        status=WhatsAppAccountStatus.ACTIVE,
        ownership_started_at=datetime.now(UTC) - timedelta(days=2),
        ownership_verified_at=datetime.now(UTC) - timedelta(days=2),
    )
    session.add(account)
    session.add(
        Agent(
            tenant_id=tenant.id,
            name="Helper",
            is_default=True,
            status=AgentStatus.ACTIVE,
            model="gpt-4o-mini",
            system_prompt="Answer briefly.",
        )
    )
    await session.flush()

    aged = datetime.now(UTC) - timedelta(hours=1)
    pairs: list[tuple[uuid.UUID, uuid.UUID]] = []
    for index in range(conversations):
        # A conversation is unique per (workspace, contact, number), so N
        # conversations need N contacts.
        contact = Contact(
            tenant_id=tenant.id,
            wa_id=f"2015550{index:05d}",
            display_name=f"Nadia {index}",
        )
        session.add(contact)
        await session.flush()
        conversation = Conversation(
            tenant_id=tenant.id,
            contact_id=contact.id,
            account_id=account.id,
            # Inside the service window, so a reply is allowed to leave.
            last_inbound_at=datetime.now(UTC),
            last_message_at=datetime.now(UTC),
        )
        session.add(conversation)
        await session.flush()

        wamid = f"wamid.{uuid.uuid4().hex}"
        message = Message(
            tenant_id=tenant.id,
            conversation_id=conversation.id,
            wa_message_id=wamid,
            direction=MessageDirection.INBOUND,
            kind=MessageKind.TEXT,
            body="anyone there?",
            origin=MessageOrigin.CUSTOMER,
        )
        session.add(message)
        event = WhatsAppEvent(
            tenant_id=tenant.id,
            account_id=account.id,
            event_id=wamid,
            kind=WhatsAppEventKind.MESSAGE,
            payload={"seeded": True},
            received_at=aged,
            state=WhatsAppEventState.RECEIVED,
        )
        session.add(event)
        await session.flush()
        await session.execute(
            update(WhatsAppEvent).where(WhatsAppEvent.id == event.id).values(created_at=aged)
        )
        pairs.append((conversation.id, message.id))

    return tenant.id, pairs


def _sweeper(database: Database, redis: Redis, namespace: str) -> InboundRecoveryWorker:
    settings = _settings(str(database.engine.url))
    worker = InboundRecoveryWorker(
        database=database,
        redis=RedisClient(settings),
        settings=settings,
        # Zero grace, so the test need not wait five minutes for an event it
        # created a moment ago to become claimable.
        grace_seconds=0.0,
        batch_limit=500,
    )
    worker._agent_queue = AgentQueue(redis, namespace=namespace, visibility_timeout_seconds=60)
    return worker


def _agent_worker(database: Database, redis: Redis, namespace: str) -> AgentWorker:
    settings = _settings(str(database.engine.url))
    worker = AgentWorker(database=database, redis=RedisClient(settings), settings=settings)
    worker._queue = AgentQueue(redis, namespace=namespace, visibility_timeout_seconds=60)
    return worker


async def _drain(worker: AgentWorker, *, budget: int) -> int:
    """Consume the queue, and report how many envelopes were actually taken.

    The count is an assertion in its own right: a test that proved one send
    because the second job was never consumed would prove nothing at all.
    """
    consumed = 0
    while consumed < budget and await worker.run_once(wait_seconds=1):
        consumed += 1
    return consumed


async def _outbound(database: Database, tenant_id: uuid.UUID) -> list[str | None]:
    async with database.session() as session:
        return list(
            (
                await session.execute(
                    select(Message.idempotency_key).where(
                        Message.tenant_id == tenant_id,
                        Message.direction == MessageDirection.OUTBOUND,
                    )
                )
            )
            .scalars()
            .all()
        )


async def _turns(database: Database, tenant_id: uuid.UUID) -> int:
    async with database.session() as session:
        return (
            await session.execute(
                select(func.count()).select_from(AgentTurn).where(AgentTurn.tenant_id == tenant_id)
            )
        ).scalar_one()


async def _cleanup(database: Database, tenant_id: uuid.UUID) -> None:
    """Remove what these tests committed; deleting the workspace cascades."""
    async with database.session() as session:
        await session.execute(delete(Tenant).where(Tenant.id == tenant_id))


@contextlib.asynccontextmanager
async def _commit_fails(database: Database) -> AsyncIterator[None]:
    """Make the next unit of work publish, then fail where `Database.session` commits.

    The precise shape of WQ-01: the sweeper's jobs are already on the queue when
    the transaction that would have marked them done rolls back, so the events
    stay owed and a later pass publishes them again.
    """
    original = database.session

    @contextlib.asynccontextmanager
    async def failing(*args: object, **kwargs: object) -> AsyncIterator[AsyncSession]:
        session = database.session_factory()
        try:
            yield session
            raise RuntimeError("the sweep published and then could not commit")
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

    database.session = failing  # type: ignore[method-assign]
    try:
        yield
    finally:
        database.session = original  # type: ignore[method-assign]


async def test_two_jobs_for_one_message_produce_one_turn_and_one_reply(
    turn_database: Database,
    live_redis: Redis,
    stubbed_hosts: _Provider,
) -> None:
    """The narrow case, stated without any recovery machinery around it.

    Two identical publications of one turn, both consumed by the real worker.
    The assertion is on provider calls, not only on sends: the second job must
    add **zero** inferences, because a turn that is not run is the saving, and a
    turn that is run and then discarded at the send is not.
    """
    namespace = _namespace()
    async with turn_database.session() as session:
        tenant_id, pairs = await _seed(session)
    conversation_id, message_id = pairs[0]

    try:
        queue = AgentQueue(live_redis, namespace=namespace, visibility_timeout_seconds=60)
        job = AgentJob(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            trigger_message_id=message_id,
        )
        await queue.enqueue(job)
        await queue.enqueue(job)

        consumed = await _drain(_agent_worker(turn_database, live_redis, namespace), budget=6)

        assert consumed == 2, "both envelopes must reach the worker, or this proves nothing"
        assert await _turns(turn_database, tenant_id) == 1
        assert stubbed_hosts.inference == 1
        assert stubbed_hosts.sentiment == 1
        assert stubbed_hosts.sends == 1
        assert await _outbound(turn_database, tenant_id) == [f"agent-turn:{message_id}"]
    finally:
        await _cleanup(turn_database, tenant_id)


async def test_the_sweepers_failed_commit_still_answers_the_customer_once(
    turn_database: Database,
    live_redis: Redis,
    stubbed_hosts: _Provider,
) -> None:
    """The audit's own reproduction, end to end, with the expected result inverted.

    Publish, fail the commit, sweep again, then drive both envelopes through the
    real worker. Before this fix the customer got two identical replies and the
    workspace was billed for two turns.
    """
    namespace = _namespace()
    async with turn_database.session() as session:
        tenant_id, _ = await _seed(session)

    try:
        sweeper = _sweeper(turn_database, live_redis, namespace)

        async with _commit_fails(turn_database):
            with pytest.raises(RuntimeError):
                await sweeper.run_once()

        pending = f"{namespace}:pending"
        assert (
            await _int(live_redis.llen(pending)) == 1
        ), "the publish must survive the failed commit"

        # A healthy pass finds the event still owed and publishes a second time.
        await sweeper.run_once()
        assert await _int(live_redis.llen(pending)) == 2, "the window must genuinely be reproduced"

        consumed = await _drain(_agent_worker(turn_database, live_redis, namespace), budget=6)

        assert consumed == 2
        assert await _turns(turn_database, tenant_id) == 1
        assert stubbed_hosts.inference == 1
        assert stubbed_hosts.sentiment == 1
        assert stubbed_hosts.sends == 1
        assert len(await _outbound(turn_database, tenant_id)) == 1
    finally:
        await _cleanup(turn_database, tenant_id)


async def test_a_whole_batch_losing_its_commit_costs_n_turns_and_not_two_n(
    turn_database: Database,
    live_redis: Redis,
    stubbed_hosts: _Provider,
) -> None:
    """The blast radius, which is what made WQ-01 an incident rather than a blemish.

    `InboundRecoveryWorker` publishes for a whole batch inside one transaction
    and commits once at the end, so a single failed commit duplicated every
    conversation it was holding - up to `BATCH_LIMIT` of them. Eight here rather
    than a hundred: the property is the ratio, and the ratio is visible at eight.
    """
    conversations = 8
    namespace = _namespace()
    async with turn_database.session() as session:
        tenant_id, pairs = await _seed(session, conversations=conversations)

    try:
        sweeper = _sweeper(turn_database, live_redis, namespace)

        async with _commit_fails(turn_database):
            with pytest.raises(RuntimeError):
                await sweeper.run_once()
        await sweeper.run_once()

        pending = f"{namespace}:pending"
        assert await _int(live_redis.llen(pending)) == 2 * conversations

        consumed = await _drain(
            _agent_worker(turn_database, live_redis, namespace),
            budget=4 * conversations,
        )

        assert consumed == 2 * conversations, "every duplicate must reach the worker"
        assert await _turns(turn_database, tenant_id) == conversations
        assert stubbed_hosts.inference == conversations
        assert stubbed_hosts.sends == conversations

        keys = await _outbound(turn_database, tenant_id)
        assert len(keys) == conversations
        # None would mean a reply that carried no key at all, which is the
        # defect; asserting the exact set is what proves each turn produced its
        # own one rather than N copies of one key.
        assert None not in keys
        assert sorted(str(key) for key in keys) == sorted(
            f"agent-turn:{message_id}" for _, message_id in pairs
        )
    finally:
        await _cleanup(turn_database, tenant_id)


async def test_two_messages_in_one_conversation_are_still_two_turns(
    turn_database: Database,
    live_redis: Redis,
    stubbed_hosts: _Provider,
) -> None:
    """The other half of the guarantee, and the one a cruder fix would break.

    Deduplicating on the conversation would make this test fail by answering
    only the first message. A customer who writes twice is owed two answers; it
    is the *same* message arriving twice that must be answered once.
    """
    namespace = _namespace()
    async with turn_database.session() as session:
        tenant_id, pairs = await _seed(session)
        conversation_id, first_message = pairs[0]
        second = Message(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            wa_message_id=f"wamid.{uuid.uuid4().hex}",
            direction=MessageDirection.INBOUND,
            kind=MessageKind.TEXT,
            body="still there?",
            origin=MessageOrigin.CUSTOMER,
        )
        session.add(second)
        await session.flush()
        second_message = second.id

    try:
        queue = AgentQueue(live_redis, namespace=namespace, visibility_timeout_seconds=60)
        for trigger in (first_message, second_message):
            await queue.enqueue(
                AgentJob(
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    trigger_message_id=trigger,
                )
            )

        consumed = await _drain(_agent_worker(turn_database, live_redis, namespace), budget=6)

        assert consumed == 2
        assert await _turns(turn_database, tenant_id) == 2
        assert stubbed_hosts.inference == 2
        assert stubbed_hosts.sends == 2
    finally:
        await _cleanup(turn_database, tenant_id)


async def test_a_turn_that_engaged_is_never_run_again(
    turn_database: Database,
    live_redis: Redis,
    stubbed_hosts: _Provider,
) -> None:
    """The business-level engagement barrier, asserted where it bites.

    A turn recorded as `ENGAGED` may already have reached a provider and may
    already have put a reply on somebody's phone. No later attempt may run it,
    ever - no lease, no adoption, no second opinion. This is `ReservationStage`'s
    judgement (ADR-074) made about the business fact rather than the envelope,
    and it is what stops a replayed or recovered job answering twice.
    """
    namespace = _namespace()
    async with turn_database.session() as session:
        tenant_id, pairs = await _seed(session)
    conversation_id, message_id = pairs[0]

    async with turn_database.session() as session:
        session.add(
            AgentTurn(
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                trigger_message_id=message_id,
                state=AgentTurnState.ENGAGED,
                engaged_at=datetime.now(UTC),
            )
        )

    try:
        queue = AgentQueue(live_redis, namespace=namespace, visibility_timeout_seconds=60)
        await queue.enqueue(
            AgentJob(
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                trigger_message_id=message_id,
            )
        )

        consumed = await _drain(_agent_worker(turn_database, live_redis, namespace), budget=4)

        assert consumed == 1, "the job must be consumed, not merely left on the queue"
        assert stubbed_hosts.inference == 0
        assert stubbed_hosts.sentiment == 0
        assert stubbed_hosts.sends == 0
        assert await _outbound(turn_database, tenant_id) == []
    finally:
        await _cleanup(turn_database, tenant_id)


# ------------------------------------------------ the claim, on real connections
#
# Every test above drives one worker at a time, where nothing can interleave. The
# claim's atomicity - one `INSERT ... ON CONFLICT DO NOTHING` rather than a read
# followed by an insert - is the whole of WQ-01's first line of defence, and until
# these two tests nothing in the repository's own suite would have failed if it
# were replaced by the read-then-insert it exists to avoid (audit mutation AI-M02).


async def test_eight_connections_racing_one_trigger_yield_one_winner(
    prepared_database: str, turn_database: Database
) -> None:
    """Eight claims released together at one message: one winner, seven told no."""
    async with turn_database.session() as session:
        tenant_id, pairs = await _seed(session)
    conversation_id, message_id = pairs[0]
    engine = create_async_engine(prepared_database, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    contenders = 8
    barrier = asyncio.Barrier(contenders)

    async def contend(index: int) -> bool:
        async with factory() as session:
            await asyncio.wait_for(barrier.wait(), 10)
            won = await AgentTurnRepository(session, tenant_id=tenant_id).claim(
                conversation_id=conversation_id,
                trigger_message_id=message_id,
                worker_id=f"worker-{index}",
            )
            await session.commit()
            return won

    try:
        results = await asyncio.gather(*(contend(index) for index in range(contenders)))
        rows = await _turns(turn_database, tenant_id)
    finally:
        await engine.dispose()
        await _cleanup(turn_database, tenant_id)

    # A loser is *told*, never raised at: an exception here would be a
    # dead-lettered job and an unanswered customer.
    assert sorted(results) == [False] * (contenders - 1) + [True]
    assert rows == 1


async def test_a_claim_waiting_on_an_uncommitted_one_is_told_it_lost(
    prepared_database: str, turn_database: Database
) -> None:
    """The deterministic interleaving: the second claim genuinely waits.

    The first claim is written and held uncommitted; the second is made while it
    is, and must be seen waiting before the first commits. A read-then-insert
    would read "nothing there", insert, wait on the unique index, and raise.
    """
    async with turn_database.session() as session:
        tenant_id, pairs = await _seed(session)
    conversation_id, message_id = pairs[0]
    engine = create_async_engine(prepared_database, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def second() -> bool:
        async with factory() as session:
            won = await AgentTurnRepository(session, tenant_id=tenant_id).claim(
                conversation_id=conversation_id,
                trigger_message_id=message_id,
                worker_id="second",
            )
            await session.commit()
            return won

    try:
        async with factory() as first:
            assert await AgentTurnRepository(first, tenant_id=tenant_id).claim(
                conversation_id=conversation_id,
                trigger_message_id=message_id,
                worker_id="first",
            )
            racing = asyncio.create_task(second())
            await wait_for_lock_waiter(engine)
            assert not racing.done(), "the second claim must be waiting on the first"
            await first.commit()
        assert await asyncio.wait_for(racing, 10) is False
        assert await _turns(turn_database, tenant_id) == 1
    finally:
        await engine.dispose()
        await _cleanup(turn_database, tenant_id)
