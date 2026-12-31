"""Scaffolding for agent turns driven end to end.

Real PostgreSQL, real Redis and the real `AgentWorker`. The only fakes are the
two outbound hosts, and they are faked at the *transport*, so the request bytes,
headers and status handling the application produces are the real ones and what
gets counted is what genuinely left the process.

The transport dispatches through a closure rather than a bound method, and that
is load-bearing. A test that swaps a handler after the client was built has to
change what the client does; binding `self._handle` at construction silently
kept the old one, which is how an earlier probe measured an ordinary send while
believing it measured a refused one.

Every assertion about an *absence* in these suites - no send, no inference, no
row - should be paired with a presence proving the path was reached. The counters
here exist so that pairing is always one attribute away.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import httpx
import pytest
import pytest_asyncio
from redis.asyncio import Redis
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.agents.models.agent import Agent, AgentStatus, AgentTool
from app.modules.agents.models.agent_turn import AgentTurn
from app.modules.agents.models.tool_execution import ToolExecution
from app.modules.agents.tool_catalogue import ToolRegistry
from app.modules.agents.turn_queue import AgentJob, AgentQueue
from app.modules.analytics.models import AnalyticsEvent
from app.modules.audit.models import AuditLog
from app.modules.billing.models.billing import BillingInterval, Plan
from app.modules.channels.models.whatsapp import WhatsAppAccount, WhatsAppAccountStatus
from app.modules.conversations.models.conversation import Conversation, Message, MessageDirection
from app.modules.follow_ups.models.follow_up import FollowUp
from app.modules.identity.models.user import User
from app.modules.leads.models import Lead
from app.modules.usage.models import UsageEvent
from app.modules.workspaces.models.tenant import Tenant
from app.shared.channel import Channel
from app.shared.config.settings import Settings
from app.shared.database.session import Database
from app.workflows.agent_turn.worker import AgentWorker
from app.workflows.inbound_messages.whatsapp_ingestion import WhatsAppIngestionService
from tests.workspace_timezone import TEST_TIMEZONE

# A logical database of its own by default, and overridable so a run can point
# the whole AI suite at a disposable container instead of a developer's Redis.
REDIS_URL = os.environ.get("WASLA_TEST_REDIS_URL", "redis://localhost:6379/15")

# The structured-output name the sentiment reader asks for. How the fake tells a
# classification request from an agent request without trusting prose.
SENTIMENT_FORMAT = "customer_sentiment"
DEFAULT_REPLY = "Yes, we are here."

JsonObject = dict[str, Any]
AgentHandler = Callable[[JsonObject], Awaitable[JsonObject | httpx.Response]]
EmbeddingHandler = Callable[[JsonObject], Awaitable[httpx.Response]]


def embedding_response(
    body: JsonObject, *, value: object = ..., width: int | None = None
) -> httpx.Response:
    """An embeddings answer for `body`'s inputs.

    By default each vector is the suite's deterministic fake embedding of its
    input, so retrieval over what a turn searched behaves like the rest of the
    RAG suite. `value` fills every element instead - `math.nan`, `True`, `None` -
    and is written literally, because the point of those cases is what the
    provider's JSON says, not what Python's encoder would allow.
    """
    from tests.fake_embeddings import embed_text

    dimensions = width if width is not None else int(body.get("dimensions", 1536))
    data = []
    for index, item in enumerate(body["input"]):
        vector = embed_text(item, dimensions=dimensions) if value is ... else [value] * dimensions
        data.append({"object": "embedding", "index": index, "embedding": vector})
    content = json.dumps(
        {"object": "list", "data": data, "usage": {"prompt_tokens": 3, "total_tokens": 3}},
        allow_nan=True,
    )
    return httpx.Response(
        200, content=content.encode(), headers={"content-type": "application/json"}
    )


def text_response(
    text: str | None,
    *,
    input_tokens: int = 11,
    output_tokens: int = 5,
    usage: object = None,
    response_id: str | None = None,
) -> JsonObject:
    """A Responses API body carrying `text`, or no message at all for None."""
    output: list[JsonObject] = []
    if text is not None:
        output.append(
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text}],
            }
        )
    return {
        "id": response_id or "resp_" + uuid.uuid4().hex[:12],
        "object": "response",
        "status": "completed",
        "output": output,
        "usage": (
            usage
            if usage is not None
            else {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
            }
        ),
    }


def tool_call_response(
    name: str,
    arguments: JsonObject,
    *,
    text: str | None = None,
    call_id: str | None = None,
) -> JsonObject:
    """A body in which the model asks for one tool, optionally saying something too."""
    body = text_response(text)
    body["output"].append(
        {
            "type": "function_call",
            "call_id": call_id or "call_" + uuid.uuid4().hex[:8],
            "name": name,
            "arguments": json.dumps(arguments),
        }
    )
    return body


def tool_calls_response(
    calls: Sequence[tuple[str, JsonObject]],
    *,
    text: str | None = None,
    call_id: str | None = None,
) -> JsonObject:
    """One response asking for several tools, in the order given.

    `call_id` forces every call to share one id, which is how a test drives the
    duplicate-suppression path (PD-TOOLS-04) without waiting for a provider to
    do it by accident.
    """
    body = text_response(text)
    for index, (name, arguments) in enumerate(calls):
        body["output"].append(
            {
                "type": "function_call",
                "call_id": call_id or f"call_{index}_{uuid.uuid4().hex[:8]}",
                "name": name,
                "arguments": json.dumps(arguments),
            }
        )
    return body


async def wait_for_lock_waiter(engine: AsyncEngine, *, within: float = 10.0) -> None:
    """Return once some connection to this database is waiting on a row lock.

    What turns "the second write was probably concurrent" into "the second write
    was provably blocked behind the first". Sleeping a moment and asserting the
    second task had not finished is not the same claim: a connection that has
    not even reached its read yet has not finished either, and when it does read,
    after the first has committed, it sees the row and a read-then-insert passes
    - which is exactly how a mutation survived a race test that only slept.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + within
    async with engine.connect() as observer:
        while True:
            waiting = await observer.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            )
            if waiting:
                return
            if loop.time() > deadline:
                raise AssertionError("no connection ever waited on the first one's lock")
            # A new transaction per poll: activity statistics are snapshotted
            # for the length of one.
            await observer.commit()
            await asyncio.sleep(0.05)


def scripted(*bodies: JsonObject) -> AgentHandler:
    """An agent handler answering each round with the next body, then the last."""
    queue = list(bodies)

    async def handle(_request: JsonObject) -> JsonObject:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return handle


class FakeProviders:
    """OpenAI and Meta, counted separately and programmable per test."""

    def __init__(self) -> None:
        self.sentiment_requests: list[JsonObject] = []
        self.agent_requests: list[JsonObject] = []
        self.sends: list[JsonObject] = []
        # Embedding requests are counted apart from inference: a knowledge
        # search is its own provider call, and a test about retrieval needs to
        # know one was made - or was not.
        self.embedding_requests: list[JsonObject] = []
        self.embeddings: EmbeddingHandler = self._embed
        self.reading: JsonObject = {
            "sentiment": "neutral",
            "score": 0.0,
            "intent": None,
            "confidence": 0.9,
        }
        self.agent: AgentHandler = self._reply
        # Awaited inside the sentiment call, so a test can hold several turns at
        # the classifier until all of them have genuinely reached it.
        self.sentiment_gate: Callable[[], Awaitable[object]] | None = None
        self.meta_status = 200

    @property
    def inference(self) -> int:
        return len(self.agent_requests)

    @property
    def sentiment(self) -> int:
        return len(self.sentiment_requests)

    def transport(self) -> httpx.MockTransport:
        async def handle(request: httpx.Request) -> httpx.Response:
            return await self._dispatch(request)

        return httpx.MockTransport(handle)

    def inputs(self, index: int = -1) -> list[str]:
        """The text of each plain input item of one agent request, in order."""
        return [
            item["content"]
            for item in self.agent_requests[index]["input"]
            if isinstance(item.get("content"), str)
        ]

    async def _dispatch(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        body: JsonObject = json.loads(request.content or b"{}")
        if "openai" in host and request.url.path.endswith("/embeddings"):
            self.embedding_requests.append(body)
            return await self.embeddings(body)
        if "openai" in host:
            fmt = body.get("text", {}).get("format", {})
            if isinstance(fmt, dict) and fmt.get("name") == SENTIMENT_FORMAT:
                self.sentiment_requests.append(body)
                if self.sentiment_gate is not None:
                    await self.sentiment_gate()
                reading = text_response(json.dumps(self.reading), input_tokens=3, output_tokens=2)
                return httpx.Response(200, json=reading)
            self.agent_requests.append(body)
            answer = await self.agent(body)
            if isinstance(answer, httpx.Response):
                return answer
            return httpx.Response(200, json=answer)
        if "facebook" in host:
            self.sends.append(body)
            if self.meta_status != 200:
                return httpx.Response(
                    self.meta_status,
                    json={"error": {"message": "refused", "code": 100}},
                )
            return httpx.Response(
                200,
                json={
                    "messages": [{"id": "wamid.OUT" + uuid.uuid4().hex[:12]}],
                    "contacts": [{"wa_id": "201555000222"}],
                },
            )
        raise AssertionError(f"the turn reached an unexpected host: {host}")

    async def _reply(self, _request: JsonObject) -> JsonObject:
        return text_response(DEFAULT_REPLY)

    async def _embed(self, body: JsonObject) -> httpx.Response:
        return embedding_response(body)


class _TakesTheHandoff:
    """Accepts the agent job a delivery hands off, and keeps it.

    So the delivery settles its events as processed, the way a live queue
    would, while the test decides which turn runs and when.
    """

    def __init__(self) -> None:
        self.jobs: list[AgentJob] = []

    async def enqueue(self, job: AgentJob) -> None:
        self.jobs.append(job)


@dataclass(frozen=True, slots=True)
class Workspace:
    tenant_id: uuid.UUID
    account_id: uuid.UUID
    agent_id: uuid.UUID
    phone_number_id: str


def settings_for(url: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "environment": "test",
        "database_url": url,
        "redis_url": REDIS_URL,
        "openai_api_key": "sk-test-not-real",
        "meta_access_token": "test-platform-token-not-real",
        **overrides,
    }
    return Settings(_env_file=None, **values)


@dataclass
class TurnRunner:
    """Seeds workspaces, runs real workers against them, and cleans up after."""

    url: str
    database: Database
    redis: Redis
    namespace: str
    settings: Settings
    tenants: list[uuid.UUID] = field(default_factory=list)
    plans: list[str] = field(default_factory=list)
    # Platform-wide accounts a suite created; a workspace's deletion does not
    # remove them, and a later suite counting users would see them.
    users: list[uuid.UUID] = field(default_factory=list)
    #: A registry to run instead of the deployment's. See `worker`.
    registry: ToolRegistry | None = None

    def configure(self, **overrides: Any) -> None:
        """Replace the settings every worker built from here on will read."""
        self.settings = settings_for(self.url, **overrides)

    async def workspace(self, *, grants: Sequence[str] = (), **agent_fields: Any) -> Workspace:
        async with self.database.session() as session:
            tenant = Tenant(
                timezone=TEST_TIMEZONE, name="AI turns", slug=f"ai-{uuid.uuid4().hex[:10]}"
            )
            session.add(tenant)
            await session.flush()
            account = WhatsAppAccount(
                tenant_id=tenant.id,
                phone_number_id=f"PN-{uuid.uuid4().hex[:10]}",
                waba_id="waba-ai",
                display_phone_number="+20 100 000 0001",
                status=WhatsAppAccountStatus.ACTIVE,
                ownership_started_at=datetime.now(UTC) - timedelta(days=2),
                ownership_verified_at=datetime.now(UTC) - timedelta(days=2),
            )
            session.add(account)
            values: dict[str, Any] = {
                "name": "Helper",
                "is_default": True,
                "status": AgentStatus.ACTIVE,
                "model": "gpt-4o-mini",
                "system_prompt": "Answer briefly.",
                **agent_fields,
            }
            agent = Agent(tenant_id=tenant.id, **values)
            session.add(agent)
            await session.flush()
            for name in grants:
                session.add(
                    AgentTool(tenant_id=tenant.id, agent_id=agent.id, name=name, enabled=True)
                )
            workspace = Workspace(
                tenant_id=tenant.id,
                account_id=account.id,
                agent_id=agent.id,
                phone_number_id=account.phone_number_id,
            )
        self.tenants.append(workspace.tenant_id)
        return workspace

    async def plan(
        self, limits: dict[str, int], *, channels: Sequence[Channel] | None = None
    ) -> str:
        """A catalogue row of this test's own, used as the default plan.

        `channels` are the types it allows; unstated, WhatsApp alone, as any
        version published before ADR-131 is read (ENT-09). A test that answers
        on a second channel names it, as that channel's customer's plan would.
        """
        code = f"ai-{uuid.uuid4().hex[:10]}"
        async with self.database.session() as session:
            session.add(
                Plan(
                    code=code,
                    name="AI test plan",
                    price=Decimal("0.00"),
                    currency="EGP",
                    interval=BillingInterval.MONTHLY,
                    limits=limits,
                    allowed_channel_types=(
                        [channel.value for channel in channels] if channels is not None else None
                    ),
                )
            )
        self.plans.append(code)
        self.configure(default_plan_code=code)
        return code

    async def write(
        self,
        workspace: Workspace,
        texts: Sequence[str],
        *,
        wa_id: str = "201555000111",
    ) -> tuple[uuid.UUID, list[uuid.UUID]]:
        """Deliver `texts` exactly as one webhook delivery would.

        One Meta payload, one transaction, one Meta timestamp, payload order -
        and through the production write path itself (`WhatsAppIngestionService`):
        the event log, the sender's identity, the participant the conversation
        is pinned to. The agent job the delivery hands off is taken and kept by
        a recording queue, so every event settles as processed; a test enqueues
        the turn it wants to run itself, with `enqueue`.
        """
        moment = datetime.now(UTC).replace(microsecond=0)
        wamids = [f"wamid.{uuid.uuid4().hex}" for _ in texts]
        payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "waba-ai",
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "messaging_product": "whatsapp",
                                "metadata": {"phone_number_id": workspace.phone_number_id},
                                "contacts": [{"wa_id": wa_id}],
                                "messages": [
                                    {
                                        "id": wamid,
                                        "from": wa_id,
                                        "type": "text",
                                        "timestamp": str(int(moment.timestamp())),
                                        "text": {"body": text},
                                    }
                                    for wamid, text in zip(wamids, texts, strict=True)
                                ],
                            },
                        }
                    ],
                }
            ],
        }
        async with self.database.session() as session:
            outcome = await WhatsAppIngestionService(
                session=session, queue=cast("AgentQueue", _TakesTheHandoff())
            ).ingest(payload)
            assert outcome.stored == len(texts), outcome
            rows = await session.execute(
                select(Message.wa_message_id, Message.id, Message.conversation_id).where(
                    Message.tenant_id == workspace.tenant_id,
                    Message.wa_message_id.in_(wamids),
                )
            )
            found = {
                wamid: (message_id, conversation_id)
                for wamid, message_id, conversation_id in rows.all()
            }
            ids = [found[wamid][0] for wamid in wamids]
            return found[wamids[0]][1], ids

    def worker(self, database: Database | None = None) -> AgentWorker:
        """A real worker on this runner's queue.

        `registry`, when the test set one, replaces the deployment's own. That
        is how a suite reaches properties the four shipped tools cannot express
        on their own - a handler that stages a row and then raises, for
        instance, which is the only way to exercise the executor's savepoint
        while every real tool contains its own failures.
        """
        worker = AgentWorker(
            database=database or self.database,
            redis=_redis_client(self.settings),
            settings=self.settings,
        )
        if self.registry is not None:
            worker._registry = self.registry
        worker._queue = AgentQueue(
            self.redis, namespace=self.namespace, visibility_timeout_seconds=60
        )
        return worker

    async def enqueue(
        self,
        workspace: Workspace,
        conversation_id: uuid.UUID,
        trigger_message_id: uuid.UUID | None,
    ) -> None:
        queue = AgentQueue(self.redis, namespace=self.namespace, visibility_timeout_seconds=60)
        await queue.enqueue(
            AgentJob(
                tenant_id=workspace.tenant_id,
                conversation_id=conversation_id,
                trigger_message_id=trigger_message_id,
            )
        )

    async def answer(
        self,
        workspace: Workspace,
        conversation_id: uuid.UUID,
        trigger_message_id: uuid.UUID | None,
    ) -> int:
        """Enqueue one turn and drain the queue with one worker."""
        await self.enqueue(workspace, conversation_id, trigger_message_id)
        return await self.drain()

    async def drain(self, *, budget: int = 10) -> int:
        worker = self.worker()
        consumed = 0
        while consumed < budget and await worker.run_once(wait_seconds=1):
            consumed += 1
        return consumed

    async def race(self, workers: int) -> int:
        """Run `workers` workers at once, each on a connection pool of its own."""
        databases = [Database(self.settings) for _ in range(workers)]
        try:
            results = await asyncio.gather(
                *(self.worker(database).run_once(wait_seconds=1) for database in databases)
            )
        finally:
            for database in databases:
                await database.dispose()
        return sum(1 for result in results if result)

    async def turn_states(self, tenant_id: uuid.UUID) -> list[str]:
        async with self.database.session() as session:
            rows = await session.scalars(
                select(AgentTurn.state).where(AgentTurn.tenant_id == tenant_id)
            )
            return sorted(str(state) for state in rows)

    async def turn_outcomes(self, tenant_id: uuid.UUID) -> list[str | None]:
        """How each of a workspace's turns ended, sorted, `None` for none recorded."""
        async with self.database.session() as session:
            rows = await session.scalars(
                select(AgentTurn.outcome).where(AgentTurn.tenant_id == tenant_id)
            )
            return sorted((None if value is None else str(value) for value in rows), key=str)

    async def response_ids(self, tenant_id: uuid.UUID) -> list[str | None]:
        async with self.database.session() as session:
            rows = await session.scalars(
                select(AgentTurn.provider_response_id).where(AgentTurn.tenant_id == tenant_id)
            )
            return list(rows)

    async def executions(self, tenant_id: uuid.UUID) -> list[ToolExecution]:
        """Every durable tool execution record of a workspace, in request order."""
        async with self.database.session() as session:
            rows = await session.scalars(
                select(ToolExecution)
                .where(ToolExecution.tenant_id == tenant_id)
                .order_by(
                    ToolExecution.round_number,
                    ToolExecution.call_ordinal,
                    ToolExecution.requested_at,
                )
            )
            return list(rows)

    async def execution_outcomes(self, tenant_id: uuid.UUID) -> list[tuple[str, str, str | None]]:
        """(tool, state, reason) for every recorded call, in request order."""
        return [
            (
                row.tool_name,
                str(row.state),
                None if row.reason_code is None else str(row.reason_code),
            )
            for row in await self.executions(tenant_id)
        ]

    async def audit_actions(self, tenant_id: uuid.UUID) -> list[str]:
        async with self.database.session() as session:
            rows = await session.scalars(
                select(AuditLog.action)
                .where(AuditLog.tenant_id == tenant_id)
                .order_by(AuditLog.occurred_at)
            )
            return [str(row) for row in rows]

    async def leads(self, tenant_id: uuid.UUID) -> list[Lead]:
        async with self.database.session() as session:
            rows = await session.scalars(
                select(Lead).where(Lead.tenant_id == tenant_id).order_by(Lead.created_at)
            )
            return list(rows)

    async def follow_ups(self, tenant_id: uuid.UUID) -> list[FollowUp]:
        async with self.database.session() as session:
            rows = await session.scalars(
                select(FollowUp)
                .where(FollowUp.tenant_id == tenant_id)
                .order_by(FollowUp.created_at)
            )
            return list(rows)

    async def analytics_types(self, tenant_id: uuid.UUID) -> list[str]:
        async with self.database.session() as session:
            rows = await session.scalars(
                select(AnalyticsEvent.event_type)
                .where(AnalyticsEvent.tenant_id == tenant_id)
                .order_by(AnalyticsEvent.occurred_at)
            )
            return [str(row) for row in rows]

    async def execute(self, statement: Any) -> None:
        """Run one write on a connection of its own, committed - as a colleague would."""
        async with self.database.session() as session:
            await session.execute(statement)

    async def outbound(self, tenant_id: uuid.UUID) -> list[Message]:
        async with self.database.session() as session:
            rows = await session.scalars(
                select(Message)
                .where(
                    Message.tenant_id == tenant_id,
                    Message.direction == MessageDirection.OUTBOUND,
                )
                .order_by(Message.created_at)
            )
            return list(rows)

    async def conversation(self, conversation_id: uuid.UUID) -> Conversation:
        async with self.database.session() as session:
            found = await session.get(Conversation, conversation_id)
            assert found is not None
            return found

    async def usage(self, tenant_id: uuid.UUID) -> dict[str, int]:
        async with self.database.session() as session:
            rows = await session.execute(
                select(UsageEvent.event_type, func.sum(UsageEvent.quantity))
                .where(UsageEvent.tenant_id == tenant_id)
                .group_by(UsageEvent.event_type)
            )
            return {str(kind): int(total) for kind, total in rows.all()}

    async def cleanup(self) -> None:
        if os.environ.get("WASLA_TEST_KEEP_AI_DATA") == "1":
            # Kept so `test_ai_invariants.py`, run after the AI suites in the
            # same session, sweeps everything they did. The schema itself is
            # still dropped when the session ends.
            async for key in self.redis.scan_iter(match=f"{self.namespace}*"):
                await self.redis.delete(key)
            return
        async with self.database.session() as session:
            if self.tenants:
                # `audit_logs.tenant_id` is SET NULL, so deleting the workspace
                # alone would leave its handoff entries behind as platform-wide
                # rows that a later platform audit-log test counts.
                await session.execute(delete(AuditLog).where(AuditLog.tenant_id.in_(self.tenants)))
                await session.execute(delete(Tenant).where(Tenant.id.in_(self.tenants)))
            if self.plans:
                await session.execute(delete(Plan).where(Plan.code.in_(self.plans)))
            if self.users:
                await session.execute(delete(User).where(User.id.in_(self.users)))
        async for key in self.redis.scan_iter(match=f"{self.namespace}*"):
            await self.redis.delete(key)


def _redis_client(settings: Settings) -> Any:
    from app.shared.redis import RedisClient

    return RedisClient(settings)


@pytest.fixture
def ai_providers(monkeypatch: pytest.MonkeyPatch) -> FakeProviders:
    """Point the agent worker and the messaging service at the fake hosts."""
    import app.modules.conversations.services.messaging_service as messaging_module
    import app.workflows.agent_turn.worker as ai_worker_module

    providers = FakeProviders()
    transport = providers.transport()

    def openai(*_args: object, **_kwargs: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, base_url="https://api.openai.com")

    def meta(*_args: object, **_kwargs: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, base_url="https://graph.facebook.com")

    monkeypatch.setattr(ai_worker_module, "build_http_client", openai)
    monkeypatch.setattr(messaging_module, "build_http_client", meta)
    return providers


@pytest_asyncio.fixture
async def ai_turns(prepared_database: str) -> AsyncIterator[TurnRunner]:
    settings = settings_for(prepared_database)
    database = Database(settings)
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    runner = TurnRunner(
        url=prepared_database,
        database=database,
        redis=redis,
        namespace=f"test:ai:{uuid.uuid4().hex[:10]}",
        settings=settings,
    )
    try:
        yield runner
    finally:
        try:
            await runner.cleanup()
        finally:
            await redis.aclose()
            await database.dispose()
