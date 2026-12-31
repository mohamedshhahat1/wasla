"""Does an agent turn hold a database connection while it waits for OpenAI?

Before this phase it did, and that made the concurrency of agent turns
`pool_size + max_overflow` per worker process rather than the depth of the
queue. This file is the executed proof that it no longer does, and it is
written to *fail* if the provider call moves back inside the transaction
(ADR-080).

**Why the pool is one connection with no overflow.** A generous pool proves
nothing: two turns would both get a connection whether or not either released
it, and the test would pass on the broken code. With exactly one connection,
"both turns are inside the provider call at the same time" is only reachable if
the first one gave the connection back. That is the whole design.

**Why a barrier and not a stopwatch.** The proof is structural: each turn
announces itself on arrival at the provider and then waits for the other to
arrive. If the connection were held, the second turn could not reach the
provider at all, and the barrier would time out instead of a wall-clock
assertion coming out the wrong side of a threshold on a busy CI machine.

These tests own their data. They need real commits - a release *is* a commit -
so they cannot use the transaction-rollback fixture the rest of the suite
shares. Each builds its own engine and deletes its workspace afterwards.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TypedDict

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import QueuePool

from app.modules.agents.models.agent import Agent, AgentStatus
from app.modules.agents.tool_catalogue import ToolRegistry
from app.modules.billing.entitlements.entitlement_service import EntitlementService
from app.modules.billing.models.billing import (
    BillingInterval,
    LimitKey,
    Plan,
    Subscription,
    SubscriptionStatus,
)
from app.modules.billing.models.invoice import Invoice, InvoicePurpose, InvoiceStatus, Payment
from app.modules.billing.models.payment_method import PaymentMethodStatus
from app.modules.billing.providers.checkout import SavedMethodCharge, SavedPaymentMethod
from app.modules.billing.repositories.billing_repository import SubscriptionRepository
from app.modules.billing.services.recurring_service import RecurringService
from app.modules.channels.contracts import MessageKind, MessageOrigin, MessageStatus
from app.modules.channels.models.whatsapp import WhatsAppAccount
from app.modules.contacts.models.contact import Contact
from app.modules.conversations.models.conversation import (
    Conversation,
    ConversationMode,
    ConversationStatus,
    Message,
    MessageDirection,
)
from app.modules.usage.models import UsageEventType
from app.modules.workspaces.models.tenant import Tenant
from app.operations.metrics_service import API_ROLE, MetricsService
from app.shared.config.settings import Settings
from app.shared.database.session import Database
from app.shared.observability.metrics import MetricsRegistry
from app.shared.openai.types import AgentReply, TokenUsage
from app.workflows.agent_turn.orchestrator import AgentOrchestrator, AgentOutcome
from tests.billing_fixtures import erase_ledger
from tests.fakes import as_recurring, as_responses
from tests.payment_tokens import PROTECTOR, saved_card
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration


class Workspace(TypedDict):
    """What the fixture below hands each test: one tenant, two conversations."""

    tenant_id: uuid.UUID
    conversations: list[uuid.UUID]


MODEL = "claude-opus-5"
TURNS = 2
# Generous: it is a deadlock detector, not a performance threshold. A machine
# slow enough to miss this is a machine where nothing is being measured anyway.
BARRIER_TIMEOUT = 20.0

NOW = datetime.now(UTC)
PERIOD_START = NOW - timedelta(days=5)
PERIOD_END = NOW + timedelta(days=25)


class BlockingProvider:
    """A provider that parks every caller until the test lets it go.

    Duck-types `ResponsesClient.respond`. `arrived` is released as each turn
    reaches the provider and nothing returns until `resume` is set, so the
    window in which "every turn is inside the provider call" is held open by
    the test rather than closing the instant the last one arrives.

    That matters for what is being measured. A barrier the provider owns frees
    all its waiters the moment the last one turns up, and they immediately go
    back to the database - so a checkout count sampled afterwards catches the
    turns *resuming*, not the turns waiting, and reports a connection in use
    that has nothing to do with the provider call. Handing the gate to the test
    makes the sample point exact.
    """

    def __init__(self, *, reply: str = "answered") -> None:
        self.arrived = asyncio.Semaphore(0)
        self.resume = asyncio.Event()
        self.calls = 0
        self._reply = reply

    async def respond(self, **_: object) -> AgentReply:
        self.calls += 1
        self.arrived.release()
        async with asyncio.timeout(BARRIER_TIMEOUT):
            await self.resume.wait()
        return AgentReply(
            text=self._reply,
            tool_calls=(),
            usage=TokenUsage(input_tokens=7, output_tokens=11, total_tokens=18),
            response_id="resp_blocking",
        )


@pytest_asyncio.fixture
async def one_connection(prepared_database: str) -> AsyncIterator[Database]:
    """A `Database` whose pool holds exactly one connection.

    `pool_timeout` is short on purpose: on the broken code the second turn asks
    for a connection nobody will give back, and failing in seconds reads as the
    bug it is rather than as a hung suite.

    Built through `Database` rather than as a bare engine so that the pool
    these tests reason about is the same object a deployment has - which is
    what lets `test_the_pool_metric_agrees_with_the_pool` below scrape it the
    way `/metrics` does, instead of asserting against a pool assembled only for
    a test.
    """
    database = Database(
        Settings(
            _env_file=None,
            environment="test",
            database_url=prepared_database,
            database_pool_size=1,
            database_max_overflow=0,
            database_pool_timeout=5,
        )
    )
    try:
        yield database
    finally:
        await database.dispose()


@pytest_asyncio.fixture
async def workspace(
    one_connection: Database,
) -> AsyncIterator[Workspace]:
    """A committed workspace with two conversations, removed afterwards.

    Committed rather than staged, because the code under test commits and a
    staged row would vanish underneath it. Cleanup is a delete of the tenant,
    which cascades.
    """
    factory = one_connection.session_factory
    suffix = uuid.uuid4().hex[:8]
    async with factory() as session:
        tenant = Tenant(timezone=TEST_TIMEZONE, name="Pool Pressure", slug=f"pool-{suffix}")
        session.add(tenant)
        await session.flush()
        agent = Agent(
            tenant_id=tenant.id,
            name="Answering",
            model=MODEL,
            system_prompt="You answer briefly.",
            status=AgentStatus.ACTIVE,
            is_default=True,
        )
        account = WhatsAppAccount(
            tenant_id=tenant.id,
            phone_number_id=f"phone-{suffix}",
            waba_id="555000111",
            display_phone_number="+201000000000",
        )
        session.add_all([agent, account])
        await session.flush()

        conversations = []
        for index in range(TURNS):
            contact = Contact(tenant_id=tenant.id, wa_id=f"2010{suffix}{index}")
            session.add(contact)
            await session.flush()
            conversation = Conversation(
                tenant_id=tenant.id,
                contact_id=contact.id,
                account_id=account.id,
                status=ConversationStatus.OPEN,
                mode=ConversationMode.AI,
            )
            session.add(conversation)
            await session.flush()
            session.add(
                Message(
                    tenant_id=tenant.id,
                    conversation_id=conversation.id,
                    direction=MessageDirection.INBOUND,
                    kind=MessageKind.TEXT,
                    status=MessageStatus.DELIVERED,
                    body=f"How much does finishing cost? ({index})",
                    origin=MessageOrigin.CUSTOMER,
                )
            )
            conversations.append(conversation.id)
        await session.commit()
        tenant_id = tenant.id

    yield {"tenant_id": tenant_id, "conversations": conversations}

    async with factory() as session:
        await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
        await session.commit()


async def _turn(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    provider: BlockingProvider,
) -> AgentOutcome:
    """One agent turn on its own session, as the worker runs it."""
    async with factory() as session:
        orchestrator = AgentOrchestrator(
            session=session,
            tenant_id=tenant_id,
            client=as_responses(provider),
            registry=ToolRegistry(),
        )
        outcome = await orchestrator.answer(conversation_id=conversation_id)
        await session.commit()
        return outcome


async def test_two_turns_wait_on_the_provider_at_once_through_a_pool_of_one(
    one_connection: Database,
    workspace: Workspace,
) -> None:
    """GATE: the connection is in the pool while the provider is thinking.

    Two assertions, and the second is the one that cannot be argued with. The
    barrier proves both turns reached the provider, which a pool of one makes
    impossible unless the first released. The pool's own checkout count,
    sampled while both are parked, says the same thing from the other side.
    """
    factory = one_connection.session_factory
    provider = BlockingProvider()

    turns = [
        asyncio.create_task(
            _turn(
                factory,
                tenant_id=workspace["tenant_id"],
                conversation_id=conversation_id,
                provider=provider,
            )
        )
        for conversation_id in workspace["conversations"]
    ]
    try:
        # Both turns have entered the provider call. On the old code this line
        # is where the test hangs: turn two is still queued for a connection
        # turn one is holding for the length of the inference.
        async with asyncio.timeout(BARRIER_TIMEOUT):
            for _ in range(TURNS):
                await provider.arrived.acquire()

        # Sampled while both turns are parked inside the provider and neither
        # can have resumed, because only this line lets them.
        checked_out_while_waiting = _pool(one_connection).checkedout()
        provider.resume.set()
        outcomes = await asyncio.gather(*turns)
    finally:
        for task in turns:
            task.cancel()

    assert provider.calls == TURNS
    assert (
        checked_out_while_waiting == 0
    ), "a connection was checked out while every turn was waiting on the provider"
    assert [outcome.reply for outcome in outcomes] == ["answered"] * TURNS


async def test_the_pool_metric_agrees_with_the_pool(
    one_connection: Database, workspace: Workspace
) -> None:
    """What `/metrics` publishes is what `checkedout()` says, at the same instant.

    The gate above proves the connection is released while the provider is
    thinking. This proves an operator can *see* that: the exported gauge is
    sampled from the same pool at the same moment, and the two numbers have to
    match or the metric is describing something other than the pool it names.

    Deliberately sampled while the turns are parked. A gauge read after
    everything finished would read zero on the broken code too, and prove
    nothing at all.
    """
    database = one_connection
    factory = database.session_factory
    provider = BlockingProvider()
    service = MetricsService(None, registry=MetricsRegistry(), database=database)

    turns = [
        asyncio.create_task(
            _turn(
                factory,
                tenant_id=workspace["tenant_id"],
                conversation_id=conversation_id,
                provider=provider,
            )
        )
        for conversation_id in workspace["conversations"]
    ]
    try:
        async with asyncio.timeout(BARRIER_TIMEOUT):
            for _ in range(TURNS):
                await provider.arrived.acquire()

        checked_out = _pool(database).checkedout()
        exposition = await service.render()
        provider.resume.set()
        await asyncio.gather(*turns)
    finally:
        for task in turns:
            task.cancel()

    published = _gauge(exposition, "wasla_db_pool_checked_out")
    assert checked_out == 0
    assert published == float(checked_out)
    # The other half of saturation, so an alert can divide by something.
    assert _gauge(exposition, "wasla_db_pool_size") == 1.0
    assert _gauge(exposition, "wasla_db_pool_max_overflow") == 0.0


async def test_the_pool_metric_sees_a_connection_that_is_held(one_connection: Database) -> None:
    """The control for the test above.

    A gauge that answered zero unconditionally would satisfy it. This holds a
    connection open and asserts the exported number moves, which is what says
    the metric is reading the pool rather than reporting a constant.
    """
    database = one_connection
    service = MetricsService(None, registry=MetricsRegistry(), database=database)

    async with database.session_factory() as session:
        await session.execute(text("SELECT 1"))
        while_held = await service.render()
    released = await service.render()

    assert _gauge(while_held, "wasla_db_pool_checked_out") == 1.0
    assert _gauge(released, "wasla_db_pool_checked_out") == 0.0


async def test_the_pool_metric_names_the_process_it_describes(one_connection: Database) -> None:
    """The API can only see its own pool, and the series has to say so.

    Without the label this reads as "the deployment's database pool", which it
    is not: the worker holds a separate pool in a separate process and
    publishes none.
    """
    service = MetricsService(None, registry=MetricsRegistry(), database=one_connection)

    exposition = await service.render()

    assert 'wasla_db_pool_checked_out{process_role="api"}' in exposition


def _pool(database: Database) -> QueuePool:
    """The pool, narrowed the way `MetricsService` narrows it.

    `AsyncEngine.pool` is declared as the base `Pool`, which has no
    `checkedout`. Every engine this application builds has a `QueuePool`,
    and the `isinstance` proves it rather than claiming it.
    """
    pool = database.engine.pool
    assert isinstance(pool, QueuePool)
    return pool


def _gauge(exposition: str, name: str) -> float:
    prefix = f'{name}{{process_role="{API_ROLE}"}} '
    for line in exposition.splitlines():
        if line.startswith(prefix):
            return float(line.rsplit(" ", 1)[1])
    raise AssertionError(f"{name} is not in the exposition:\n{exposition}")


async def test_the_pool_is_genuinely_one_connection(
    one_connection: Database, workspace: Workspace
) -> None:
    """The control.

    If the pool silently allowed two connections the test above would pass on
    the broken code and mean nothing, so this asserts the constraint it relies
    on: a second connection, asked for while the first is held, is refused.
    """
    factory = one_connection.session_factory

    async with factory() as held:
        await held.execute(text("SELECT 1"))
        assert _pool(one_connection).checkedout() == 1
        async with factory() as second:
            with pytest.raises(Exception, match="(?i)timeout|QueuePool"):
                await second.execute(text("SELECT 1"))


async def test_a_release_makes_the_turns_work_committed_rather_than_pending(
    one_connection: Database,
    workspace: Workspace,
) -> None:
    """What the release costs, asserted rather than described.

    A turn is no longer one transaction, so a reply that is composed and then
    lost still leaves the sentiment reading and any tool work that preceded it.
    Here the observable is simpler and enough: the conversation row this turn
    read is still readable on a *different* session mid-turn, which it could
    not be if the turn were holding an uncommitted transaction over the only
    connection in the pool.
    """
    factory = one_connection.session_factory
    provider = BlockingProvider()
    conversation_id = workspace["conversations"][0]

    turn = asyncio.create_task(
        _turn(
            factory,
            tenant_id=workspace["tenant_id"],
            conversation_id=conversation_id,
            provider=provider,
        )
    )
    try:
        async with asyncio.timeout(BARRIER_TIMEOUT):
            await provider.arrived.acquire()
        # Mid-provider-call, on another session, over the same single-connection
        # pool. This is the read that used to be impossible.
        async with factory() as observer:
            mode = await observer.scalar(
                select(Conversation.mode).where(Conversation.id == conversation_id)
            )
        assert mode is ConversationMode.AI
        assert _pool(one_connection).checkedout() == 0
        provider.resume.set()
        outcome = await turn
    finally:
        turn.cancel()

    assert outcome.reply == "answered"


# ------------------------ what the release means for state that moves under it


async def test_the_allowance_is_resolved_again_for_every_round(
    one_connection: Database, workspace: Workspace
) -> None:
    """A plan that changes between reservations is seen by the next one, not cached.

    The reservation is what enforces the AI-turn limit, and moving the provider
    call out of the transaction only stays safe if each reservation still asks
    the database rather than a value read earlier. So this suspends the
    subscription between two reservations and asserts the second one resolved
    the change.

    The *policy* it asserts is the existing one and is deliberately not a
    lockout: a subscription that has stopped serving falls back to the default
    plan's limits (`EntitlementService._resolve`), so a suspended workspace
    keeps answering customers at free-tier allowance instead of going silent.
    Here the fallback plan permits nothing, which is what makes the change
    observable at all.
    """
    factory = one_connection.session_factory
    tenant_id = workspace["tenant_id"]

    async with factory() as session:
        paid = Plan(
            code=f"paid-{uuid.uuid4().hex[:8]}",
            name="Paid",
            price=Decimal("10.00"),
            currency="EGP",
            interval=BillingInterval.MONTHLY,
            limits={LimitKey.PERIOD_AI_TURNS.value: 100},
        )
        free = Plan(
            code=f"free-{uuid.uuid4().hex[:8]}",
            name="Free",
            price=Decimal("0.00"),
            currency="EGP",
            interval=BillingInterval.MONTHLY,
            limits={LimitKey.PERIOD_AI_TURNS.value: 0},
        )
        session.add_all([paid, free])
        await session.flush()
        plan_ids = [paid.id, free.id]
        subscription = SubscriptionRepository(session, tenant_id=tenant_id).create(
            plan_id=paid.id,
            status=SubscriptionStatus.ACTIVE,
            current_period_start=PERIOD_START,
            current_period_end=PERIOD_END,
        )
        await session.commit()
        subscription_id = subscription.id
        free_code = free.code

    async def reserve() -> bool:
        """One round's reservation, exactly as the worker builds it."""
        async with factory() as reservation:
            entitlements = EntitlementService(
                reservation,
                tenant_id=tenant_id,
                default_plan_code=free_code,
            )
            outcome = await entitlements.consume(
                LimitKey.PERIOD_AI_TURNS,
                event_type=UsageEventType.AI_TURN,
            )
            await reservation.commit()
            return outcome.allowed

    assert await reserve() is True

    # The turn is now, conceptually, inside its first inference. Nothing holds
    # a connection, which is what lets this happen at all on a pool of one.
    async with factory() as elsewhere:
        held = await elsewhere.get(Subscription, subscription_id)
        assert held is not None
        held.status = SubscriptionStatus.SUSPENDED
        await elsewhere.commit()

    assert await reserve() is False

    # Plans have no `tenant_id`, so the workspace fixture's delete does not
    # reach them. Left behind, they are rows the plan-catalogue suites count.
    #
    # The subscription goes first, and by hand: the foreign key from a
    # subscription to its plan is `RESTRICT`, deliberately, so a plan somebody
    # is paying for cannot be deleted out from under them. The workspace
    # fixture would cascade it away, but that teardown runs after this line.
    async with factory() as session:
        await session.execute(delete(Subscription).where(Subscription.id == subscription_id))
        await session.execute(delete(Plan).where(Plan.id.in_(plan_ids)))
        await session.commit()


async def test_a_round_can_be_metered_while_a_provider_call_is_in_flight(
    one_connection: Database,
    workspace: Workspace,
) -> None:
    """The deadlock this ordering exists to avoid.

    `meter_round` needs a session of its own, because the turn's session has
    just handed its connection back for the inference and a write on it would
    check one straight out again. Two sessions at once needs two connections -
    unless the turn has given its own back, which is why the meter sits inside
    the released block rather than before it.
    """
    factory = one_connection.session_factory
    provider = BlockingProvider()
    reserved: list[bool] = []

    async def reserve(_model: str) -> None:
        async with factory() as reservation:
            await reservation.execute(text("SELECT 1"))
            reserved.append(True)

    async def turn() -> AgentOutcome:
        async with factory() as session:
            orchestrator = AgentOrchestrator(
                session=session,
                tenant_id=workspace["tenant_id"],
                client=as_responses(provider),
                registry=ToolRegistry(),
                meter_round=reserve,
            )
            outcome = await orchestrator.answer(conversation_id=workspace["conversations"][0])
            await session.commit()
            return outcome

    task = asyncio.create_task(turn())
    try:
        async with asyncio.timeout(BARRIER_TIMEOUT):
            await provider.arrived.acquire()
        assert reserved == [True], "the reservation ran before the provider was called"
        provider.resume.set()
        outcome = await task
    finally:
        task.cancel()

    assert outcome.reply == "answered"


# --------------------------------------------------- the collection provider


class BlockingCard:
    """A recurring provider that parks every caller until the test lets it go.

    The same shape as `BlockingProvider` above and for the same reason: the
    window in which "every collection is inside the Paymob call" is held open
    by the test, so a checkout count sampled there is measuring the wait rather
    than catching a caller resuming.
    """

    name = "paymob"

    def __init__(self) -> None:
        self.arrived = asyncio.Semaphore(0)
        self.resume = asyncio.Event()
        self.charges: list[str] = []

    @property
    def can_charge_saved_methods(self) -> bool:
        return True

    def verify_token_callback(self, *, payload: bytes, signature: str | None) -> SavedPaymentMethod:
        raise NotImplementedError("no saved-card callback arrives in this test")

    async def charge_saved_method(self, request: SavedMethodCharge) -> str:
        self.charges.append(request.reference)
        self.arrived.release()
        async with asyncio.timeout(BARRIER_TIMEOUT):
            await self.resume.wait()
        return f"txn-{len(self.charges)}"


@pytest_asyncio.fixture
async def renewals(one_connection: Database) -> AsyncIterator[list[uuid.UUID]]:
    """Two workspaces, each with a saved card and one collectible renewal.

    Two, because the property being tested is that a second collection can
    reach Paymob while the first is still waiting there - which a pool of one
    makes impossible unless the first gave its connection back.
    """
    factory = one_connection.session_factory
    tenants: list[uuid.UUID] = []
    plans: list[uuid.UUID] = []

    async with factory() as session:
        for index in range(TURNS):
            tenant = Tenant(
                timezone=TEST_TIMEZONE,
                name=f"Pool {index}",
                slug=f"pool-bill-{uuid.uuid4().hex[:10]}",
            )
            plan = Plan(
                code=f"pool-bill-{uuid.uuid4().hex[:8]}",
                name="Pool",
                price=Decimal("42.00"),
                currency="EGP",
                interval=BillingInterval.MONTHLY,
                limits={LimitKey.AGENTS.value: 5},
            )
            session.add_all([tenant, plan])
            await session.flush()
            subscription = Subscription(
                tenant_id=tenant.id,
                plan_id=plan.id,
                status=SubscriptionStatus.ACTIVE,
                current_period_start=PERIOD_START,
                current_period_end=PERIOD_END,
            )
            session.add(subscription)
            await session.flush()
            session.add(
                Invoice(
                    tenant_id=tenant.id,
                    subscription_id=subscription.id,
                    status=InvoiceStatus.OPEN,
                    purpose=InvoicePurpose.RENEWAL,
                    plan_code=plan.code,
                    amount_due=Decimal("42.00"),
                    amount_paid=Decimal("0.00"),
                    currency="EGP",
                    period_start=PERIOD_START - timedelta(days=30),
                    period_end=PERIOD_START,
                    issued_at=PERIOD_START,
                    lines=[],
                )
            )
            session.add(
                saved_card(
                    tenant_id=tenant.id,
                    provider="paymob",
                    token=f"tok-{uuid.uuid4().hex[:12]}",
                    provider_token_id="15978654",
                    masked_pan="**** 2346",
                    brand="MasterCard",
                    status=PaymentMethodStatus.ACTIVE,
                    is_default=True,
                )
            )
            tenants.append(tenant.id)
            plans.append(plan.id)
        await session.commit()

    yield tenants

    async with factory() as session:
        await erase_ledger(session, list(tenants))
        await session.execute(delete(Tenant).where(Tenant.id.in_(tenants)))
        await session.execute(delete(Plan).where(Plan.id.in_(plans)))
        await session.commit()


async def _collect(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: uuid.UUID,
    provider: BlockingCard,
) -> bool:
    """One collection on its own session, as the billing worker runs it."""
    async with factory() as session:
        invoices = await session.execute(select(Invoice).where(Invoice.tenant_id == tenant_id))
        invoice = invoices.scalars().one()
        owners = await session.execute(
            select(Subscription).where(Subscription.id == invoice.subscription_id)
        )
        service = RecurringService(
            session,
            tenant_id=tenant_id,
            provider=as_recurring(provider),
            payment_tokens=PROTECTOR,
        )
        outcome = await service.collect(invoice, subscription=owners.scalars().one())
        await session.commit()
        return outcome.charged


async def test_two_collections_wait_on_paymob_at_once_through_a_pool_of_one(
    one_connection: Database,
    renewals: list[uuid.UUID],
) -> None:
    """GATE: the connection is in the pool while Paymob is deciding.

    The billing sweep used to hold one invoice's row lock, and its connection,
    for the length of a Paymob round trip - deliberately, and documented as
    such. Committing the attempt before the call (ADR-088) removed the reason
    to: the durable record no longer depends on a transaction staying open, so
    the transaction ends before the provider is asked.

    The barrier proves both collections reached Paymob, which a pool of one
    makes impossible unless the first released. The pool's own checkout count,
    sampled while both are parked, says the same thing from the other side.
    """
    factory = one_connection.session_factory
    provider = BlockingCard()

    collections = [
        asyncio.create_task(_collect(factory, tenant_id=tenant_id, provider=provider))
        for tenant_id in renewals
    ]
    try:
        # Both collections have entered the Paymob call. Before the attempt was
        # committed first, this line is where the test hangs: the second is
        # queued for a connection the first is holding for the length of a
        # provider request.
        async with asyncio.timeout(BARRIER_TIMEOUT):
            for _ in range(TURNS):
                await provider.arrived.acquire()

        checked_out_while_waiting = _pool(one_connection).checkedout()
        provider.resume.set()
        charged = await asyncio.gather(*collections)
    finally:
        for task in collections:
            task.cancel()

    assert len(provider.charges) == TURNS
    assert (
        checked_out_while_waiting == 0
    ), "a connection was checked out while every collection was waiting on Paymob"
    assert charged == [True] * TURNS


async def test_the_attempt_is_already_committed_while_paymob_is_waiting(
    one_connection: Database,
    renewals: list[uuid.UUID],
) -> None:
    """GATE: and the record of it is durable at that moment, not merely staged.

    Releasing the connection would be worth nothing on its own - a charge with
    no committed attempt behind it is exactly WSL-01. This reads the payments
    table on a connection of its own while the charge is parked, which is only
    possible for rows another transaction has committed.
    """
    factory = one_connection.session_factory
    provider = BlockingCard()
    seen: list[uuid.UUID] = []

    collections = [
        asyncio.create_task(_collect(factory, tenant_id=tenant_id, provider=provider))
        for tenant_id in renewals
    ]
    try:
        async with asyncio.timeout(BARRIER_TIMEOUT):
            for _ in range(TURNS):
                await provider.arrived.acquire()

        # The pool has one connection and both collections are parked, so this
        # can only get one if they really did give it back.
        async with factory() as watcher:
            rows = await watcher.execute(select(Payment.id).where(Payment.tenant_id.in_(renewals)))
            seen = list(rows.scalars())
        provider.resume.set()
        await asyncio.gather(*collections)
    finally:
        for task in collections:
            task.cancel()

    assert len(seen) == TURNS, "the attempts were not durable while Paymob was being called"
    assert sorted(str(payment_id) for payment_id in seen) == sorted(
        provider.charges
    ), "Paymob was told about a reference that no committed row carried"
