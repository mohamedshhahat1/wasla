"""An agent job Redis accepted and then lost is found and dealt with (ARCH-02).

The event behind it is `PROCESSED`, so the event sweep never sees it. What says a
reply is owed is the `agent_turns` row ingestion writes with the message; these
tests take the job away and check that somebody still answers the customer.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from redis.asyncio import Redis
from sqlalchemy import select, update

from app.modules.agents.models.agent_turn import AgentTurn, AgentTurnState, TurnOutcome
from app.modules.agents.repositories.agent_turn_repository import (
    INGESTION_HOLDER,
    AgentTurnRepository,
    LostTurnSweep,
)
from app.modules.agents.turn_queue import AgentJob, AgentQueue
from app.modules.channels.contracts import MessageKind, MessageOrigin, MessageStatus
from app.modules.channels.models.whatsapp import WhatsAppAccount, WhatsAppAccountStatus
from app.modules.conversations.models.conversation import (
    Conversation,
    ConversationMode,
    ConversationStatus,
    Message,
    MessageDirection,
)
from app.modules.media.rules.media_horizons import release_horizon
from app.modules.workspaces.models.tenant import Tenant
from app.shared.config.settings import Settings
from app.shared.database.session import Database
from app.shared.jobs.queue import JobEnvelope
from app.shared.redis import RedisClient
from app.workflows.inbound_messages.recovery_worker import (
    LOST_TURN_HANDOFF_REASON,
    InboundRecoveryWorker,
    LostTurnOutcome,
)
from app.workflows.inbound_messages.whatsapp_ingestion import WhatsAppIngestionService
from tests.redis_url import redis_url_for
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration

REDIS_URL = redis_url_for(12)
DEAD_REDIS_URL = "redis://127.0.0.1:6399/0"


def _settings(database_url: str, redis_url: str = REDIS_URL) -> Settings:
    return Settings(
        _env_file=None, environment="test", database_url=database_url, redis_url=redis_url
    )


class _Shop:
    """One workspace whose customer has written in, and whose job then vanished."""

    def __init__(self, database: Database, redis: Redis, url: str) -> None:
        self.database = database
        self.redis = redis
        self.settings = _settings(url)
        self.queue = AgentQueue(redis, visibility_timeout_seconds=60)
        self.tenant_id = uuid.uuid4()
        self.phone = f"PN-{uuid.uuid4().hex[:10]}"

    async def open(self) -> None:
        async with self.database.session() as session:
            session.add(
                Tenant(
                    id=self.tenant_id,
                    timezone=TEST_TIMEZONE,
                    name="Shop",
                    slug=uuid.uuid4().hex[:12],
                )
            )
            await session.flush()
            session.add(
                WhatsAppAccount(
                    tenant_id=self.tenant_id,
                    phone_number_id=self.phone,
                    waba_id="waba-lost-jobs",
                    display_phone_number="+20 100 000 0001",
                    status=WhatsAppAccountStatus.ACTIVE,
                    ownership_started_at=datetime.now(UTC) - timedelta(days=2),
                    ownership_verified_at=datetime.now(UTC) - timedelta(days=2),
                )
            )

    async def write(self, *texts: str) -> None:
        now = str(int(datetime.now(UTC).timestamp()))
        payload: dict[str, object] = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "metadata": {"phone_number_id": self.phone},
                                "contacts": [
                                    {"wa_id": "201555000222", "profile": {"name": "Nadia"}}
                                ],
                                "messages": [
                                    {
                                        "from": "201555000222",
                                        "id": f"wamid.{uuid.uuid4().hex}",
                                        "type": "text",
                                        "timestamp": now,
                                        "text": {"body": text},
                                    }
                                    for text in texts
                                ],
                            },
                        }
                    ]
                }
            ],
        }
        async with self.database.session() as session:
            await WhatsAppIngestionService(session=session, queue=self.queue).ingest(payload)

    async def lose_every_job(self) -> None:
        await self.redis.flushdb()

    async def jobs(self) -> list[AgentJob]:
        """What is waiting on the queue."""
        waiting = await cast(
            "Awaitable[list[str]]", self.redis.lrange(self.queue.namespace + ":pending", 0, -1)
        )
        return [AgentJob.decode(JobEnvelope.decode(raw).body) for raw in waiting]

    async def turn(self) -> AgentTurn:
        async with self.database.session() as session:
            return (
                await session.execute(
                    select(AgentTurn).where(AgentTurn.tenant_id == self.tenant_id)
                )
            ).scalar_one()

    async def conversation(self) -> Conversation:
        async with self.database.session() as session:
            return (
                await session.execute(
                    select(Conversation).where(Conversation.tenant_id == self.tenant_id)
                )
            ).scalar_one()

    async def owed_for(self, age: timedelta) -> None:
        """Pretend the message, and its job, are this old."""
        then = datetime.now(UTC) - age
        async with self.database.session() as session:
            await session.execute(
                update(AgentTurn)
                .where(AgentTurn.tenant_id == self.tenant_id)
                .values(created_at=then, claim_expires_at=then)
            )

    async def sweep(self, *, redis_url: str = REDIS_URL) -> LostTurnOutcome:
        settings = _settings(str(self.settings.database_url), redis_url)
        client = RedisClient(settings)
        try:
            return await InboundRecoveryWorker(
                database=self.database, redis=client, settings=settings
            ).recover_lost_turns()
        finally:
            await client.close()

    async def close(self) -> None:
        async with self.database.session() as session:
            tenant = await session.get(Tenant, self.tenant_id)
            if tenant is not None:
                await session.delete(tenant)


@pytest.fixture
async def shop(prepared_database: str) -> AsyncIterator[_Shop]:
    database = Database(_settings(prepared_database))
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    await redis.flushdb()
    opened = _Shop(database, redis, prepared_database)
    await opened.open()
    try:
        yield opened
    finally:
        await opened.close()
        await redis.flushdb()
        await redis.aclose()
        await database.dispose()


async def test_a_stored_message_records_the_turn_it_is_owed(shop: _Shop) -> None:
    """One turn for a delivery of two messages, as there is one job."""
    await shop.write("hello", "are you open?")

    turn = await shop.turn()
    assert (turn.state, turn.claimed_by) == (AgentTurnState.CLAIMED, INGESTION_HOLDER)
    [job] = await shop.jobs()
    assert job.trigger_message_id == turn.trigger_message_id


async def test_a_lost_job_is_run_again_once(shop: _Shop) -> None:
    await shop.write("anyone there?")
    turn = await shop.turn()
    await shop.lose_every_job()

    # Too soon to call it lost: a live job could still be retrying.
    assert await shop.sweep() == LostTurnOutcome()

    await shop.owed_for(release_horizon(shop.settings) + timedelta(minutes=1))
    assert await shop.sweep() == LostTurnOutcome(republished=1)
    # The next pass leaves the job it has just published alone.
    assert await shop.sweep() == LostTurnOutcome()

    [job] = await shop.jobs()
    assert job == AgentJob(
        tenant_id=shop.tenant_id,
        conversation_id=turn.conversation_id,
        trigger_message_id=turn.trigger_message_id,
    )


async def test_the_republished_job_can_claim_the_turn_and_only_one_can(shop: _Shop) -> None:
    """Even on a host whose clock is behind the one that recorded it."""
    await shop.write("anyone there?")
    turn = await shop.turn()
    behind = datetime.now(UTC) - timedelta(minutes=2)
    claims = []
    for worker in ("one", "two"):
        async with shop.database.session() as session:
            claims.append(
                await AgentTurnRepository(session, tenant_id=shop.tenant_id).claim(
                    conversation_id=turn.conversation_id,
                    trigger_message_id=turn.trigger_message_id,
                    worker_id=worker,
                    now=behind,
                )
            )
    assert claims == [True, False]


async def test_a_message_too_old_for_the_ai_goes_to_a_colleague(shop: _Shop) -> None:
    await shop.write("anyone there?")
    await shop.lose_every_job()
    await shop.owed_for(timedelta(hours=9))

    assert await shop.sweep() == LostTurnOutcome(handed_over=1)

    assert await shop.jobs() == []
    conversation = await shop.conversation()
    assert conversation.mode is ConversationMode.HUMAN
    assert conversation.handoff_reason == LOST_TURN_HANDOFF_REASON
    turn = await shop.turn()
    assert (turn.state, turn.outcome) == (AgentTurnState.COMPLETED, TurnOutcome.HANDED_OFF)


@pytest.mark.parametrize("how", ["answered", "closed"])
async def test_a_turn_no_longer_owed_is_ended_quietly(shop: _Shop, how: str) -> None:
    await shop.write("anyone there?")
    await shop.lose_every_job()
    await shop.owed_for(timedelta(hours=9))
    conversation = await shop.conversation()
    async with shop.database.session() as session:
        if how == "answered":
            session.add(
                Message(
                    tenant_id=shop.tenant_id,
                    conversation_id=conversation.id,
                    direction=MessageDirection.OUTBOUND,
                    origin=MessageOrigin.HUMAN,
                    kind=MessageKind.TEXT,
                    status=MessageStatus.SENT,
                    body="We are open until nine.",
                )
            )
        else:
            await session.execute(
                update(Conversation)
                .where(Conversation.id == conversation.id)
                .values(status=ConversationStatus.CLOSED)
            )

    assert await shop.sweep() == LostTurnOutcome(closed=1)

    assert await shop.jobs() == []
    assert (await shop.conversation()).mode is ConversationMode.AI
    assert (await shop.turn()).state is AgentTurnState.COMPLETED


async def test_a_refused_publish_keeps_the_turn_owed(shop: _Shop) -> None:
    await shop.write("anyone there?")
    await shop.lose_every_job()
    late = release_horizon(shop.settings) + timedelta(minutes=1)
    await shop.owed_for(late)

    assert await shop.sweep(redis_url=DEAD_REDIS_URL) == LostTurnOutcome(publish_failed=1)

    now = datetime.now(UTC)
    async with shop.database.session() as session:
        count, age = await LostTurnSweep(session).backlog(
            older_than=now - release_horizon(shop.settings), now=now
        )
    assert count >= 1
    assert age >= late.total_seconds()
    await shop.owed_for(late)
    assert await shop.sweep() == LostTurnOutcome(republished=1)


async def test_an_engaged_turn_is_never_run_again(shop: _Shop) -> None:
    """It may already have put a reply on the customer's phone."""
    await shop.write("anyone there?")
    await shop.lose_every_job()
    turn = await shop.turn()
    async with shop.database.session() as session:
        await AgentTurnRepository(session, tenant_id=shop.tenant_id).engage(
            trigger_message_id=turn.trigger_message_id
        )
    await shop.owed_for(timedelta(hours=9))

    assert await shop.sweep() == LostTurnOutcome()


async def test_a_due_retry_moves_in_one_command(
    shop: _Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two commands lost the job when the connection went between them."""
    raw = '{"body":"x"}'
    await shop.redis.zadd(shop.queue.namespace + ":delayed", {raw: 1})
    seen: list[str] = []
    execute: Any = shop.redis.execute_command

    async def watched(*args: object, **options: object) -> object:
        seen.append(str(args[0]))
        return await execute(*args, **options)

    monkeypatch.setattr(shop.redis, "execute_command", watched)
    assert await shop.queue.promote_due() == 1
    assert {name for name in seen if name not in {"EVALSHA", "SCRIPT LOAD"}} == set()
    assert await cast(
        "Awaitable[list[str]]", shop.redis.lrange(shop.queue.namespace + ":pending", 0, -1)
    ) == [raw]
