"""What happens to a workspace that stops paying, all the way to the end.

The defect this file exists for is the second half of the one ADR-059 closed.
That change made a paid plan unobtainable without a settled payment; this one is
about *retention*. `_chase_unpaid` moved a workspace to `PAST_DUE` and nothing
moved it anywhere afterwards - and `PAST_DUE` is a serving status, so a
workspace that simply stopped paying kept its paid plan for ever. The purchase
was protected and the retention was not, which is the same product given away by
a slower route (ADR-061).

**The assertions are about entitlements, not about a status column.** A test
that only checked `subscription.status is SUSPENDED` would pass against an
implementation that changed the label and went on serving the plan, which is
precisely the bug. So every lifecycle test below asks `EntitlementService` what
the workspace may actually do.

**Every moment is explicit.** `NOW` is a fixed datetime and every invoice states
its own `issued_at`; nothing reads the wall clock. Phase 0 lost a CI run to a
test whose rows landed on `now()` and fell outside a hardcoded window when the
month rolled over, and threshold tests are the easiest place in the codebase to
reintroduce that.
"""

from __future__ import annotations

import json
import secrets
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import create_app
from app.modules.audit.models import AuditAction, AuditActorKind, AuditLog
from app.modules.billing.dependencies import get_entitlement_service
from app.modules.billing.entitlements.entitlement_service import EntitlementService
from app.modules.billing.models.billing import (
    BillingInterval,
    LimitKey,
    Plan,
    Subscription,
    SubscriptionStatus,
)
from app.modules.billing.models.invoice import (
    CollectionState,
    Invoice,
    InvoiceStatus,
    Payment,
    PaymentStatus,
)
from app.modules.billing.providers import paymob
from app.modules.billing.providers.paymob import hmac_signature
from app.modules.billing.repositories.billing_repository import SubscriptionRepository
from app.modules.billing.repositories.invoice_repository import InvoiceRepository
from app.modules.billing.worker import BillingWorker
from app.modules.campaigns.models.campaign import Campaign, CampaignStatus, CampaignStopReason
from app.modules.channels.models.whatsapp import WhatsAppAccount
from app.modules.channels.models.whatsapp_template import (
    TemplateCategory,
    TemplateStatus,
    WhatsAppTemplate,
)
from app.modules.identity.models.user import User
from app.modules.notifications.models import OutboundEmail
from app.modules.workspaces.dependencies import ActiveWorkspace, get_active_workspace
from app.modules.workspaces.models.enums import TenantRole
from app.modules.workspaces.models.membership import Membership
from app.modules.workspaces.models.tenant import Tenant
from app.shared.config.settings import Settings
from app.shared.http.dependencies import SESSION_STATE_ATTRIBUTE, get_session
from tests.conftest import AllowingEntitlements
from tests.integration.plan_catalogue import own_plan
from tests.paymob_orders import order_for, order_from_request
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration

WEBHOOK = "/api/v1/webhooks/paymob"
HMAC_SECRET = "a-test-hmac-secret"

# Every moment in this file is derived from this one. Nothing calls `now()`.
NOW = datetime(2026, 8, 23, 12, 0, tzinfo=UTC)

# The thresholds under test, named here so a boundary test reads as a boundary
# rather than as arithmetic.
PAST_DUE_DAYS = 7
SUSPEND_DAYS = 30

FREE_AGENTS = 1
PAID_AGENTS = 25


class SessionHandle:
    """Hands the worker the test's own session, so its writes roll back."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        yield self._session
        await self._session.flush()  # `Database.session` commits here


class _Infra:
    def __init__(self) -> None:
        self.commands = self

    @property
    def client(self) -> _Infra:
        return self.commands

    async def incr(self, key: str) -> int:
        return 1

    async def expire(self, key: str, seconds: int) -> bool:
        return True

    async def ttl(self, key: str) -> int:
        return -1

    async def rpush(self, key: str, value: str) -> int:
        return 1

    async def check(self, timeout_seconds: float | None = None) -> None:
        return None


def _settings(**overrides: Any) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "environment": "test",
        "log_format": "console",
        "log_level": "WARNING",
        "cors_origins": [],
        "rate_limit_enabled": False,
        # Generated rather than written down, following the sibling suite: a
        # literal long enough to satisfy the setting also looks like a leaked
        # credential to a secret scanner.
        "jwt_secret": secrets.token_urlsafe(32),
        "billing_past_due_days": PAST_DUE_DAYS,
        "billing_suspend_after_days": SUSPEND_DAYS,
        # Email on, so the notices land somewhere a test can count them.
        "email_enabled": True,
        "email_provider": "fake",
        "email_from": "no-reply@wasla.test",
        "app_public_url": "https://app.wasla.test",
        "billing_provider": "paymob",
        "paymob_secret_key": "sk_test_notreal",
        "paymob_public_key": "pk_test_notreal",
        "paymob_hmac_secret": HMAC_SECRET,
        "paymob_integration_ids": [4097558],
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture
def dunning_settings() -> Settings:
    return _settings()


CLIENT_SECRET = "csk_test_onepagebearer"


@pytest.fixture
def provider_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer Paymob without a socket, leaving the rest of the graph real.

    Patched onto the provider class rather than injected through a dependency
    override, following the sibling billing suites: the recovery tests below
    are about the *real* dependency graph reaching a payment page, and that
    graph builds its own provider from settings.
    """
    original = paymob.PaymobProvider.__init__

    def handler(request: httpx.Request) -> httpx.Response:
        if "intention" in str(request.url):
            return httpx.Response(
                201,
                json={
                    "id": "pi_test_recovery",
                    "client_secret": CLIENT_SECRET,
                    "intention_order_id": order_from_request(request),
                },
            )
        return httpx.Response(200, json={"id": 579305, "success": True, "pending": False})

    def patched(self, **kwargs):  # type: ignore[no-untyped-def]
        kwargs.setdefault("transport", httpx.MockTransport(handler))
        original(self, **kwargs)

    monkeypatch.setattr(paymob.PaymobProvider, "__init__", patched)


@pytest.fixture
def app(
    dunning_settings: Settings,
    db_session: AsyncSession,
    provider_transport: None,
) -> Iterator[FastAPI]:
    """The real application, for the callback half of the lifecycle."""
    application = create_app(dunning_settings)
    application.state.database = _Infra()
    application.state.redis = _Infra()

    async def _session(request: Request) -> AsyncIterator[AsyncSession]:
        setattr(request.state, SESSION_STATE_ATTRIBUTE, db_session)
        yield db_session

    application.dependency_overrides[get_session] = _session
    application.dependency_overrides[get_entitlement_service] = AllowingEntitlements
    try:
        yield application
    finally:
        application.dependency_overrides.clear()


@pytest_asyncio.fixture
async def http(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://wasla.test",
    ) as client:
        yield client


# ------------------------------------------------------------------ fixtures


async def _tenant(session: AsyncSession, slug: str = "acme") -> Tenant:
    tenant = Tenant(timezone=TEST_TIMEZONE, name=slug.title(), slug=slug)
    session.add(tenant)
    await session.flush()
    return tenant


async def _owner(session: AsyncSession, tenant: Tenant) -> User:
    """Somebody for a notice to be addressed to.

    `EmailOutbox.enqueue_for_tenant_owners` writes one row per *active owner*,
    so a workspace with no membership produces no mail however correct the
    transition is. The tests that count notices need a real recipient.
    """
    user = User(
        email=f"owner-{tenant.slug}@example.com",
        hashed_password="not-a-real-hash",
        is_active=True,
    )
    session.add(user)
    await session.flush()
    session.add(Membership(tenant_id=tenant.id, user_id=user.id, role=TenantRole.TENANT_OWNER))
    await session.flush()
    return user


async def _plan(session: AsyncSession, *, code: str, price: str, agents: int) -> Plan:
    return await own_plan(
        session,
        code=code,
        price=Decimal(price),
        interval=BillingInterval.MONTHLY,
        trial_days=0,
        limits={LimitKey.AGENTS.value: agents},
    )


async def _paid_plan(session: AsyncSession) -> Plan:
    return await _plan(session, code="pro", price="99.00", agents=PAID_AGENTS)


async def _free_plan(session: AsyncSession) -> Plan:
    """The fallback `DEFAULT_PLAN_CODE` names, so degradation has a floor."""
    return await _plan(session, code="starter", price="0.00", agents=FREE_AGENTS)


async def _subscription(
    session: AsyncSession,
    tenant: Tenant,
    plan: Plan,
    *,
    status: SubscriptionStatus,
) -> Subscription:
    """Mid-period, so the roll-over half of the sweep leaves it alone."""
    subscription = SubscriptionRepository(session, tenant_id=tenant.id).create(
        plan_id=plan.id,
        status=status,
        current_period_start=NOW - timedelta(days=10),
        current_period_end=NOW + timedelta(days=20),
    )
    await session.flush()
    return subscription


async def _unpaid_invoice(
    session: AsyncSession,
    tenant: Tenant,
    subscription: Subscription,
    *,
    issued_days_ago: float,
) -> Invoice:
    """A renewal invoice, issued a stated number of days before `NOW`.

    `issued_at` is what both thresholds read, and it is set explicitly here for
    the reason the module docstring gives: a row left to the column default
    would land on the wall clock and the test would mean something different
    tomorrow.
    """
    invoice = InvoiceRepository(session, tenant_id=tenant.id).create(
        subscription_id=subscription.id,
        status=InvoiceStatus.OPEN,
        plan_code="pro",
        amount_due=Decimal("99.00"),
        currency="EGP",
        # Billed in advance for the period the subscription is in (BILL-03).
        period_start=subscription.current_period_start,
        period_end=subscription.current_period_end,
        lines=[],
    )
    await session.flush()
    invoice.issued_at = NOW - timedelta(days=issued_days_ago)
    await session.flush()
    return invoice


def _worker(session: AsyncSession, **overrides: Any) -> BillingWorker:
    return BillingWorker(
        database=SessionHandle(session),  # type: ignore[arg-type]
        settings=_settings(**overrides),
    )


async def _agent_limit(session: AsyncSession, tenant: Tenant) -> int | None:
    """What the workspace may actually do, which is the real invariant."""
    entitlement = await EntitlementService(
        session,
        tenant_id=tenant.id,
        default_plan_code="starter",
    ).check(LimitKey.AGENTS, additional=0)
    return entitlement.limit


async def _audits(session: AsyncSession, action: AuditAction) -> list[AuditLog]:
    rows = await session.execute(select(AuditLog).where(AuditLog.action == action))
    return list(rows.scalars().all())


async def _notices(session: AsyncSession, template: str) -> list[OutboundEmail]:
    rows = await session.execute(select(OutboundEmail).where(OutboundEmail.template == template))
    return list(rows.scalars().all())


def _transaction(*, reference: str, amount_cents: int = 9900, **overrides: Any) -> dict[str, Any]:
    transaction: dict[str, Any] = {
        "id": 700000000 + int(reference.replace("-", "")[:6], 16) % 1_000_000,
        "pending": False,
        "amount_cents": amount_cents,
        "success": True,
        "is_auth": False,
        "is_capture": False,
        "is_standalone_payment": True,
        "is_voided": False,
        "is_refunded": False,
        "is_3d_secure": True,
        "integration_id": 4097558,
        "has_parent_transaction": False,
        "order": {"id": order_for(reference), "merchant_order_id": reference},
        "is_live": False,
        "created_at": "2026-08-27T11:33:44.592345",
        "currency": "EGP",
        "source_data": {"pan": "2346", "type": "card", "sub_type": "MasterCard"},
        "error_occured": False,
        "owner": 302852,
    }
    transaction.update(overrides)
    return transaction


async def _pay_reference(
    http: AsyncClient,
    reference: str,
    *,
    amount_cents: int = 9900,
) -> Response:
    """A callback exactly as Paymob sends one, signed with the real scheme."""
    transaction = _transaction(reference=reference, amount_cents=amount_cents)
    signature = hmac_signature(transaction, secret=HMAC_SECRET)
    return await http.post(
        WEBHOOK,
        params={"hmac": signature},
        json={"type": "TRANSACTION", "obj": transaction},
    )


async def _pay(http: AsyncClient, payment: Payment) -> Response:
    return await _pay_reference(http, str(payment.id))


async def _act_as_owner(
    app: FastAPI,
    session: AsyncSession,
    tenant: Tenant,
    user: User,
) -> None:
    """Resolve the workspace to this owner, using the membership row that exists.

    The membership is read from the database rather than fabricated, because
    the question these tests ask is whether a *suspended* workspace still
    resolves - and a hand-built `ACTIVE` membership would answer that by
    construction. Dunning writes to `subscriptions.status` and touches neither
    the tenant nor the membership, and this is what holds it to that.
    """
    membership = (
        await session.execute(
            select(Membership).where(
                Membership.tenant_id == tenant.id,
                Membership.user_id == user.id,
            )
        )
    ).scalar_one()

    app.dependency_overrides[get_active_workspace] = lambda: ActiveWorkspace(
        user=user,
        membership=membership,
        tenant=tenant,
    )


async def _pending_payment(
    session: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
) -> Payment:
    payment = Payment(
        tenant_id=tenant.id,
        invoice_id=invoice.id,
        status=PaymentStatus.PENDING,
        amount=Decimal("99.00"),
        currency="EGP",
        provider="paymob",
    )
    session.add(payment)
    await session.flush()
    payment.provider_order_id = str(order_for(payment.id))
    await session.flush()
    return payment


# ---------------------------------------------------- 1. soft: still serving


async def test_past_the_soft_threshold_the_workspace_is_behind_but_still_served(
    db_session: AsyncSession,
) -> None:
    """A failed card is a conversation, not a disconnection.

    The grace period is the product's promise that one late payment does not
    cut somebody off mid-sentence with their own customers, so this asserts the
    plan is *still* resolved - the opposite of the test below it.
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.ACTIVE)
    await _unpaid_invoice(db_session, tenant, subscription, issued_days_ago=PAST_DUE_DAYS + 1)

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.PAST_DUE
    assert subscription.is_serving is True
    assert await _agent_limit(db_session, tenant) == PAID_AGENTS


async def test_inside_the_soft_threshold_nothing_moves(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.ACTIVE)
    await _unpaid_invoice(db_session, tenant, subscription, issued_days_ago=PAST_DUE_DAYS - 1)

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.ACTIVE
    assert await _agent_limit(db_session, tenant) == PAID_AGENTS


# ------------------------ 2b. an unresolved charge holds suspension back


async def _unresolved_attempt(
    session: AsyncSession,
    tenant: Tenant,
    invoice: Invoice,
) -> Payment:
    """What a killed collection worker leaves behind on an invoice.

    A committed attempt saying a card may already have been debited, which is
    the state the suspension guard exists for (ADR-088).
    """
    payment = Payment(
        tenant_id=tenant.id,
        invoice_id=invoice.id,
        status=PaymentStatus.PENDING,
        amount=invoice.amount_due,
        currency=invoice.currency,
        provider="paymob",
        is_automatic=True,
        collection_state=CollectionState.REQUESTED,
        idempotency_key=f"auto:{invoice.id}:1",
        refunded_amount=Decimal("0.00"),
    )
    session.add(payment)
    invoice.collection_attempts = 1
    await session.flush()
    return payment


async def test_a_workspace_whose_charge_may_have_landed_is_not_suspended(
    db_session: AsyncSession,
) -> None:
    """GATE: nobody is cut off over money they may already have sent.

    The audit named two harms and this is the second. A worker debits a card,
    dies before recording it, and the callback never arrives: the invoice stays
    open, and thirty days later dunning suspends a customer who has paid.

    The invoice here is well past the hard threshold and the workspace is still
    served, because its last collection attempt has no outcome.
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.PAST_DUE)
    invoice = await _unpaid_invoice(
        db_session, tenant, subscription, issued_days_ago=SUSPEND_DAYS + 10
    )
    await _unresolved_attempt(db_session, tenant, invoice)

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.PAST_DUE
    assert subscription.is_serving is True
    assert await _agent_limit(db_session, tenant) == PAID_AGENTS
    assert await _audits(db_session, AuditAction.SUBSCRIPTION_SUSPENDED) == []


async def test_being_chased_is_not_held_back_by_an_unresolved_charge(
    db_session: AsyncSession,
) -> None:
    """Only suspension is guarded, and the asymmetry is deliberate.

    `PAST_DUE` still serves the customer, and the notice is what gets a person
    to look at an attempt nobody can resolve - so withholding it would hide the
    very thing that needs attention. Being cut off is the irreversible-feeling
    act, and that is the one that waits.
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.ACTIVE)
    invoice = await _unpaid_invoice(
        db_session, tenant, subscription, issued_days_ago=PAST_DUE_DAYS + 1
    )
    await _unresolved_attempt(db_session, tenant, invoice)

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.PAST_DUE
    assert subscription.is_serving is True


async def test_once_the_charge_is_known_to_have_failed_suspension_resumes(
    db_session: AsyncSession,
) -> None:
    """The guard is about *unknown*, not about having tried.

    A workspace whose attempt came back declined is a workspace that has not
    paid, and it is suspended on the next sweep exactly as one that was never
    charged at all.
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.PAST_DUE)
    invoice = await _unpaid_invoice(
        db_session, tenant, subscription, issued_days_ago=SUSPEND_DAYS + 10
    )
    payment = await _unresolved_attempt(db_session, tenant, invoice)

    await _worker(db_session).run_once(now=NOW)
    assert subscription.status is SubscriptionStatus.PAST_DUE

    # The provider answered, or reconciliation asked and was told.
    payment.status = PaymentStatus.FAILED
    payment.collection_state = CollectionState.SETTLED
    await db_session.flush()

    await _worker(db_session).run_once(now=NOW)

    # Re-read rather than trusting the instance the test has been holding: the
    # assertion is about what the database says after two sweeps.
    settled = await db_session.get(Subscription, subscription.id)
    assert settled is not None
    assert settled.status is SubscriptionStatus.SUSPENDED
    assert settled.is_serving is False
    assert await _agent_limit(db_session, tenant) == FREE_AGENTS


# ------------------------------------------- 2. hard: entitlements disappear


async def test_past_the_hard_threshold_the_paid_plan_stops_applying(
    db_session: AsyncSession,
) -> None:
    """The defect, closed, asserted where it actually mattered.

    The status is checked, but the assertion that would have failed against the
    old code is the entitlement one: `PAST_DUE` served for ever, so the paid
    limits stayed resolved no matter how long the bill went unpaid.
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.PAST_DUE)
    await _unpaid_invoice(db_session, tenant, subscription, issued_days_ago=SUSPEND_DAYS + 1)

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.SUSPENDED
    assert subscription.is_serving is False
    # Degraded to the configured default plan, not to nothing: the workspace
    # keeps a usable free tier rather than being locked out, and the fallback
    # is `EntitlementService`'s existing behaviour rather than a second copy of
    # plan resolution inside the worker.
    assert await _agent_limit(db_session, tenant) == FREE_AGENTS


async def test_a_workspace_never_chased_is_told_before_it_is_cut_off(
    db_session: AsyncSession,
) -> None:
    """Both transitions in one sweep, in order, when the worker was down.

    An invoice already past the hard threshold the first time this loop sees it
    must still produce the past-due state and its notice, rather than a
    workspace being suspended having never been told anything.
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.ACTIVE)
    await _unpaid_invoice(db_session, tenant, subscription, issued_days_ago=SUSPEND_DAYS + 5)

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.SUSPENDED
    assert len(await _audits(db_session, AuditAction.SUBSCRIPTION_PAST_DUE)) == 1
    assert len(await _audits(db_session, AuditAction.SUBSCRIPTION_SUSPENDED)) == 1


async def test_a_suspended_workspace_is_not_invoiced_again(
    db_session: AsyncSession,
) -> None:
    """Billing somebody you have cut off is worse than not billing them.

    `PlatformSubscriptionRepository.due` selects only the serving statuses, so
    a suspended subscription opens no new period and raises no further invoice.
    Asserted rather than assumed, because that exclusion is an allow-list a
    future edit could widen without noticing.
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(
        db_session, tenant, paid, status=SubscriptionStatus.SUSPENDED
    )
    subscription.current_period_end = NOW - timedelta(hours=1)
    await db_session.flush()
    before = len(
        (await db_session.execute(select(Invoice).where(Invoice.tenant_id == tenant.id)))
        .scalars()
        .all()
    )

    await _worker(db_session).run_once(now=NOW)

    after = (
        (await db_session.execute(select(Invoice).where(Invoice.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert len(after) == before
    assert subscription.status is SubscriptionStatus.SUSPENDED


# --------------------------------------------------- 3. payment recovers it


async def test_paying_during_the_grace_restores_service(
    http: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """`PAST_DUE` → `ACTIVE`, by the same signed callback as any other payment."""
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.PAST_DUE)
    invoice = await _unpaid_invoice(
        db_session, tenant, subscription, issued_days_ago=PAST_DUE_DAYS + 1
    )
    payment = await _pending_payment(db_session, tenant, invoice)

    delivered = await _pay(http, payment)

    assert delivered.status_code == 200
    await db_session.refresh(subscription)
    await db_session.refresh(invoice)
    assert invoice.status is InvoiceStatus.PAID
    assert subscription.status is SubscriptionStatus.ACTIVE
    assert await _agent_limit(db_session, tenant) == PAID_AGENTS


async def test_paying_after_suspension_restores_service(
    http: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """`SUSPENDED` → `ACTIVE`, and this is the recovery a new status buys.

    Reusing `CANCELLED` for non-payment would have made this impossible to
    express: settlement deliberately does not revive a subscription somebody
    chose to end, so a customer paying their overdue bill would have settled
    the invoice and stayed cut off.
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(
        db_session, tenant, paid, status=SubscriptionStatus.SUSPENDED
    )
    invoice = await _unpaid_invoice(
        db_session, tenant, subscription, issued_days_ago=SUSPEND_DAYS + 2
    )
    payment = await _pending_payment(db_session, tenant, invoice)
    assert await _agent_limit(db_session, tenant) == FREE_AGENTS

    delivered = await _pay(http, payment)

    assert delivered.status_code == 200
    await db_session.refresh(subscription)
    assert subscription.status is SubscriptionStatus.ACTIVE
    assert subscription.is_serving is True
    assert await _agent_limit(db_session, tenant) == PAID_AGENTS


# ------------------------------------------------ 4. no accidental revival


@pytest.mark.parametrize(
    "status",
    [SubscriptionStatus.CANCELLED, SubscriptionStatus.EXPIRED],
)
async def test_an_old_callback_does_not_revive_an_ended_subscription(
    http: AsyncClient,
    db_session: AsyncSession,
    status: SubscriptionStatus,
) -> None:
    """A decision somebody made is not undone by money arriving afterwards.

    The recovery above is a closed set of two statuses for exactly this reason.
    The payment is still recorded and the invoice still settles - the ledger
    must stay honest - but the subscription does not come back.
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=status)
    invoice = await _unpaid_invoice(db_session, tenant, subscription, issued_days_ago=40)
    payment = await _pending_payment(db_session, tenant, invoice)

    delivered = await _pay(http, payment)

    assert delivered.status_code == 200
    await db_session.refresh(subscription)
    await db_session.refresh(invoice)
    await db_session.refresh(payment)
    # The money is recorded truthfully...
    assert payment.status is PaymentStatus.SUCCEEDED
    assert invoice.status is InvoiceStatus.PAID
    # ...and the subscription stays where the customer left it.
    assert subscription.status is status
    assert subscription.is_serving is False


async def test_the_worker_does_not_suspend_a_cancelled_subscription(
    db_session: AsyncSession,
) -> None:
    """Only a `PAST_DUE` row is suspended, so an ended one is left as it is."""
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(
        db_session, tenant, paid, status=SubscriptionStatus.CANCELLED
    )
    await _unpaid_invoice(db_session, tenant, subscription, issued_days_ago=SUSPEND_DAYS + 10)

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.CANCELLED
    assert await _audits(db_session, AuditAction.SUBSCRIPTION_SUSPENDED) == []


# ------------------------------------------------------- 5. idempotency


async def test_sweeping_twice_suspends_once(db_session: AsyncSession) -> None:
    """The status is the claim, so only one pass can find it in `PAST_DUE`.

    A worker that runs every ten minutes against a workspace that stays
    suspended must not write an audit row or an email every cycle.
    """
    tenant = await _tenant(db_session)
    await _owner(db_session, tenant)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.PAST_DUE)
    await _unpaid_invoice(db_session, tenant, subscription, issued_days_ago=SUSPEND_DAYS + 1)

    worker = _worker(db_session)
    first = await worker.run_once(now=NOW)
    second = await worker.run_once(now=NOW + timedelta(minutes=10))

    assert first >= 1
    assert second == 0
    assert subscription.status is SubscriptionStatus.SUSPENDED
    assert len(await _audits(db_session, AuditAction.SUBSCRIPTION_SUSPENDED)) == 1
    assert len(await _notices(db_session, "subscription_suspended")) == 1


async def test_the_suspension_notice_is_keyed_to_the_invoice(
    db_session: AsyncSession,
) -> None:
    """Idempotent by key as well as by status, which is belt and braces.

    Even if a future edit let the transition run twice, the outbox key is the
    invoice - so the workspace is told once about this bill rather than once
    per sweep for ever.
    """
    tenant = await _tenant(db_session)
    await _owner(db_session, tenant)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.PAST_DUE)
    invoice = await _unpaid_invoice(
        db_session, tenant, subscription, issued_days_ago=SUSPEND_DAYS + 1
    )

    await _worker(db_session).run_once(now=NOW)
    # Put it back and sweep again: the key, not the status, is what refuses.
    subscription.status = SubscriptionStatus.PAST_DUE
    await db_session.flush()
    await _worker(db_session).run_once(now=NOW + timedelta(minutes=10))

    notices = await _notices(db_session, "subscription_suspended")
    assert len(notices) == 1
    assert str(invoice.id) in notices[0].idempotency_key


# ------------------------------------------------------- 6. tenant isolation


async def test_one_workspaces_unpaid_invoice_cannot_suspend_another(
    db_session: AsyncSession,
) -> None:
    tenant = await _tenant(db_session, "debtor")
    bystander = await _tenant(db_session, "bystander")
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    behind = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.PAST_DUE)
    other = await _subscription(db_session, bystander, paid, status=SubscriptionStatus.ACTIVE)
    await _unpaid_invoice(db_session, tenant, behind, issued_days_ago=SUSPEND_DAYS + 1)

    await _worker(db_session).run_once(now=NOW)

    assert behind.status is SubscriptionStatus.SUSPENDED
    assert other.status is SubscriptionStatus.ACTIVE
    assert await _agent_limit(db_session, bystander) == PAID_AGENTS
    suspended = await _audits(db_session, AuditAction.SUBSCRIPTION_SUSPENDED)
    assert [row.tenant_id for row in suspended] == [tenant.id]


# ------------------------------------------------------------ 7. boundaries


@pytest.mark.parametrize(
    ("issued_days_ago", "expected"),
    [
        # Just inside: the threshold is strict, so a workspace one hour short
        # of it keeps its plan.
        (SUSPEND_DAYS - 0.5, SubscriptionStatus.PAST_DUE),
        # Exactly at it. `overdue` compares `issued_at < now - grace`, so an
        # invoice issued precisely `SUSPEND_DAYS` ago is not yet past it.
        (SUSPEND_DAYS, SubscriptionStatus.PAST_DUE),
        # Just past it.
        (SUSPEND_DAYS + 0.5, SubscriptionStatus.SUSPENDED),
    ],
)
async def test_the_hard_threshold_is_exact(
    db_session: AsyncSession,
    issued_days_ago: float,
    expected: SubscriptionStatus,
) -> None:
    """Before, at and after, against a fixed clock.

    The boundary is asserted rather than assumed because "unpaid for 30 days"
    is the sentence a customer will quote back, and an off-by-one here suspends
    somebody a day early.
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.PAST_DUE)
    await _unpaid_invoice(db_session, tenant, subscription, issued_days_ago=issued_days_ago)

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is expected


async def test_the_thresholds_are_configuration(db_session: AsyncSession) -> None:
    """A deployment changes the numbers; nothing changes the code.

    Driven at a shorter grace than the default so the test also proves the
    worker reads settings rather than its module constants.
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.PAST_DUE)
    await _unpaid_invoice(db_session, tenant, subscription, issued_days_ago=4)

    await _worker(db_session, billing_past_due_days=1, billing_suspend_after_days=3).run_once(
        now=NOW
    )

    assert subscription.status is SubscriptionStatus.SUSPENDED


def test_a_hard_threshold_before_the_soft_one_is_refused() -> None:
    """Configuration that would suspend somebody before telling them anything.

    Refused in every environment, `test` included: this is an ordering rather
    than a credential, and an ordering that is wrong is wrong everywhere.
    """
    with pytest.raises(ValueError, match="BILLING_SUSPEND_AFTER_DAYS"):
        _settings(billing_past_due_days=7, billing_suspend_after_days=7)
    with pytest.raises(ValueError, match="BILLING_SUSPEND_AFTER_DAYS"):
        _settings(billing_past_due_days=10, billing_suspend_after_days=3)


async def test_a_suspended_workspace_cannot_change_its_way_out_of_the_bill(
    db_session: AsyncSession,
) -> None:
    """Refused, and told the truth about why.

    Cancelling, resuming or downgrading to the free tier would all be ways to
    escape an unpaid invoice, so a suspended subscription refuses each - which
    it already did, because `SUSPENDED` is terminal. What this also asserts is
    the message: three call sites used to say "this subscription has ended",
    which is false for a workspace that owes money and would send somebody down
    a path that does not fix their problem.
    """
    from app.modules.billing.services.subscription_service import SubscriptionService
    from app.shared.exceptions import ConflictError

    tenant = await _tenant(db_session)
    free = await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    await _subscription(db_session, tenant, paid, status=SubscriptionStatus.SUSPENDED)
    service = SubscriptionService(db_session, tenant_id=tenant.id, settings=_settings())

    refusals: tuple[Callable[[], Awaitable[object]], ...] = (
        lambda: service.change_plan(plan_code=free.code, now=NOW),
        lambda: service.cancel(now=NOW),
        lambda: service.resume(),
    )
    for call in refusals:
        with pytest.raises(ConflictError) as caught:
            await call()
        assert "suspended" in str(caught.value).lower()
        assert "unpaid invoice" in str(caught.value)


# ------------------------------------------- 9. recovery is actually reachable
#
# Everything in section 3 proves that a verified settlement lifts a suspension.
# None of it proves a suspended customer can *get* to a settlement: those tests
# insert the pending payment row directly, which is a state only this system can
# create. So the recovery they demonstrate would have been unreachable in the
# product if any guard on the way to a payment page refused a non-serving
# workspace - SUSPENDED is in TERMINAL_SUBSCRIPTION_STATUSES, and one
# `if subscription.is_terminal` on the checkout path would have closed the loop:
# needs to pay to recover, cannot start a payment because it has not paid.
#
# These tests walk the whole reachable path over HTTP instead - suspension by
# the real sweep, then the customer's own requests - so the loop is proved open
# end to end rather than inferred from `_settle` supporting the transition.


async def _suspended_workspace(
    session: AsyncSession,
    app: FastAPI,
) -> tuple[Tenant, User, Subscription, Invoice]:
    """A workspace the *worker* suspended, with its owner at the keyboard."""
    tenant = await _tenant(session)
    user = await _owner(session, tenant)
    await _free_plan(session)
    paid = await _paid_plan(session)
    subscription = await _subscription(session, tenant, paid, status=SubscriptionStatus.ACTIVE)
    invoice = await _unpaid_invoice(session, tenant, subscription, issued_days_ago=SUSPEND_DAYS + 1)

    # The real dunning path rather than a status assignment, and walked one
    # stage at a time. The first sweep runs inside the grace - eleven days after
    # the invoice was issued, past the soft threshold and well short of the hard
    # one - so it can only chase. The second runs after the hard threshold, and
    # `_suspend_unpaid` acts on nothing but a `PAST_DUE` row, so this is the
    # transition a customer actually experiences rather than a shortcut to the
    # end state.
    await _worker(session).run_once(now=NOW - timedelta(days=20))
    assert subscription.status is SubscriptionStatus.PAST_DUE

    await _worker(session).run_once(now=NOW)
    status: SubscriptionStatus = subscription.status
    assert status is SubscriptionStatus.SUSPENDED

    await _act_as_owner(app, session, tenant, user)
    return tenant, user, subscription, invoice


async def test_a_suspended_owner_can_pay_the_bill_that_suspended_them(
    http: AsyncClient,
    app: FastAPI,
    db_session: AsyncSession,
) -> None:
    """The whole loop, over the routes a customer actually has.

    Read the state, open a checkout against the overdue invoice, receive the
    signed callback, and be served again - with no operator, no console and no
    UPDATE anywhere in it.
    """
    tenant, _, subscription, invoice = await _suspended_workspace(db_session, app)
    assert await _agent_limit(db_session, tenant) == FREE_AGENTS

    # 1. The customer can see what is wrong.
    state = await http.get("/api/v1/billing/subscription")
    assert state.status_code == 200
    assert state.json()["subscription"]["status"] == "suspended"

    # 2. And can start paying for it. This is the assertion the section exists
    #    for: a terminal-status guard here would make the suspension permanent.
    started = await http.post(
        "/api/v1/billing/checkout",
        json={"invoice_id": str(invoice.id)},
    )
    assert started.status_code == 201, started.text
    checkout = started.json()
    assert checkout["amount"] == "99.00"
    assert checkout["invoice_id"] == str(invoice.id)
    # The page is real, and the bearer value stays in the URL and nowhere else.
    assert CLIENT_SECRET in checkout["redirect_url"]
    assert CLIENT_SECRET not in json.dumps(
        {key: value for key, value in checkout.items() if key != "redirect_url"}
    )

    # 3. A pending attempt exists, against that invoice and no other.
    payment = (
        await db_session.execute(
            select(Payment).where(Payment.id == uuid.UUID(checkout["payment_id"]))
        )
    ).scalar_one()
    assert payment.invoice_id == invoice.id
    assert payment.status is PaymentStatus.PENDING

    # 4. Paymob says the money arrived, signed the way Paymob signs it.
    delivered = await _pay_reference(http, checkout["payment_id"])
    assert delivered.status_code == 200

    # 5. Service is back, measured as an entitlement rather than as a label.
    await db_session.refresh(subscription)
    await db_session.refresh(invoice)
    assert invoice.status is InvoiceStatus.PAID
    assert subscription.status is SubscriptionStatus.ACTIVE
    assert subscription.is_serving is True
    assert await _agent_limit(db_session, tenant) == PAID_AGENTS


async def test_a_suspended_owner_can_also_recover_by_naming_the_plan(
    http: AsyncClient,
    app: FastAPI,
    db_session: AsyncSession,
) -> None:
    """The other door onto checkout works from SUSPENDED too.

    Naming a plan issues an invoice for the current period rather than
    collecting the overdue one, and a customer who has lost access is at least
    as likely to press "subscribe" as to hunt for an invoice id. Both have to
    reach settlement, or recovery depends on which button the UI happens to
    show.
    """
    tenant, _, subscription, overdue = await _suspended_workspace(db_session, app)

    started = await http.post("/api/v1/billing/checkout", json={"plan_code": "pro"})

    assert started.status_code == 201, started.text
    checkout = started.json()
    # A fresh invoice for the current period, not the overdue one.
    assert checkout["invoice_id"] != str(overdue.id)

    assert (await _pay_reference(http, checkout["payment_id"])).status_code == 200

    await db_session.refresh(subscription)
    assert subscription.status is SubscriptionStatus.ACTIVE
    assert await _agent_limit(db_session, tenant) == PAID_AGENTS


async def test_a_suspended_owner_who_starts_a_checkout_and_never_pays_stays_cut_off(
    http: AsyncClient,
    app: FastAPI,
    db_session: AsyncSession,
) -> None:
    """Reaching the payment page is not the same as having paid.

    The counterweight to the two tests above: if opening a checkout restored
    service, recovery would be free and the suspension pointless.
    """
    tenant, _, subscription, invoice = await _suspended_workspace(db_session, app)

    started = await http.post(
        "/api/v1/billing/checkout",
        json={"invoice_id": str(invoice.id)},
    )

    assert started.status_code == 201
    await db_session.refresh(subscription)
    assert subscription.status is SubscriptionStatus.SUSPENDED
    assert subscription.is_serving is False
    assert await _agent_limit(db_session, tenant) == FREE_AGENTS


async def test_a_suspended_owner_cannot_select_the_paid_plan_instead_of_paying(
    http: AsyncClient,
    app: FastAPI,
    db_session: AsyncSession,
) -> None:
    """The recovery door does not open a second, free one.

    `POST /billing/subscription/plan` is the self-service route, and the Phase 0
    commercial invariant is that a priced plan is granted only by settlement
    (ADR-059). Making checkout reachable from SUSPENDED must not weaken it: a
    workspace that could simply re-select `pro` would have recovered without
    paying anybody.
    """
    tenant, _, subscription, _ = await _suspended_workspace(db_session, app)

    refused = await http.post("/api/v1/billing/subscription/plan", json={"plan_code": "pro"})

    # Refused as "already on that plan": the way back is paying the invoice,
    # never selecting the plan again.
    assert refused.status_code == 409
    await db_session.refresh(subscription)
    assert subscription.status is SubscriptionStatus.SUSPENDED
    assert await _agent_limit(db_session, tenant) == FREE_AGENTS


async def test_a_suspended_owner_cannot_downgrade_out_of_the_bill_over_http(
    http: AsyncClient,
    app: FastAPI,
    db_session: AsyncSession,
) -> None:
    """The free tier is not an exit from an unpaid invoice, over HTTP either.

    The service-level refusal is asserted in section 8; this is the same rule
    reaching the customer, with the message that tells them what would help.
    """
    tenant, _, subscription, _ = await _suspended_workspace(db_session, app)

    refused = await http.post("/api/v1/billing/subscription/plan", json={"plan_code": "starter"})

    assert refused.status_code == 409
    assert "suspended" in refused.text.lower()
    await db_session.refresh(subscription)
    assert subscription.status is SubscriptionStatus.SUSPENDED


@pytest.mark.parametrize(
    "status",
    [SubscriptionStatus.CANCELLED, SubscriptionStatus.EXPIRED],
)
async def test_a_fresh_checkout_after_the_subscription_ended_grants_the_plan(
    http: AsyncClient,
    app: FastAPI,
    db_session: AsyncSession,
    status: SubscriptionStatus,
) -> None:
    """BILL-01, proved the reachable way, with real routes.

    This test used to pin the defect: a customer whose subscription had ended
    opened a brand-new checkout, paid it, and "the subscription stays where
    the customer left it" - the money taken and nothing granted. The audit
    reproduced it with real Paymob money (txn 541139493).

    Ending was a decision; choosing to buy again *after* it is a new one. The
    purchase now brings the workspace back on exactly what it paid for, from
    the moment the payment settled. (An *old* payment - a page opened before
    the cancellation, or a renewal - still revives nothing; see section 4 and
    `test_paymob_checkout.py`.)
    """
    tenant = await _tenant(db_session)
    user = await _owner(db_session, tenant)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=status)
    await _act_as_owner(app, db_session, tenant, user)

    started = await http.post("/api/v1/billing/checkout", json={"plan_code": "pro"})
    assert started.status_code == 201, started.text
    checkout = started.json()

    assert (await _pay_reference(http, checkout["payment_id"])).status_code == 200

    invoice = (
        await db_session.execute(
            select(Invoice).where(Invoice.id == uuid.UUID(checkout["invoice_id"]))
        )
    ).scalar_one()
    assert invoice.status is InvoiceStatus.PAID
    await db_session.refresh(subscription)
    assert subscription.status is SubscriptionStatus.ACTIVE
    assert subscription.plan_id == paid.id
    assert (subscription.current_period_start, subscription.current_period_end) == (
        invoice.period_start,
        invoice.period_end,
    )
    assert await _agent_limit(db_session, tenant) == PAID_AGENTS


# --------------------------------------------------------------- campaigns


async def _live_campaign(session: AsyncSession, tenant: Tenant) -> Campaign:
    """A scheduled campaign, as the worker would find it due."""
    account = WhatsAppAccount(
        tenant_id=tenant.id,
        phone_number_id=f"pn-dunning-{tenant.slug}",
        waba_id=f"waba-dunning-{tenant.slug}",
        display_phone_number="+201000000000",
    )
    session.add(account)
    await session.flush()
    template = WhatsAppTemplate(
        tenant_id=tenant.id,
        account_id=account.id,
        name="dunning_offer",
        language="ar_EG",
        category=TemplateCategory.MARKETING,
        status=TemplateStatus.APPROVED,
        body_text="Hello.",
        variable_count=0,
        components=[{"type": "BODY", "text": "Hello."}],
    )
    session.add(template)
    await session.flush()
    campaign = Campaign(
        tenant_id=tenant.id,
        account_id=account.id,
        template_id=template.id,
        name="Dunning",
        status=CampaignStatus.SCHEDULED,
        audience_size=0,
        messages_per_minute=60,
        scheduled_at=NOW,
    )
    session.add(campaign)
    await session.flush()
    return campaign


async def test_dunning_suspension_pauses_the_workspaces_campaigns(
    db_session: AsyncSession,
) -> None:
    """Service withheld pending payment includes broadcasting (CMQ-11).

    The transition itself pauses the workspace's live campaigns, with the
    reason and a system audit entry; the campaign worker's per-batch gate is
    the guard behind it (`test_campaign_served_gate.py`).
    """
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.PAST_DUE)
    await _unpaid_invoice(db_session, tenant, subscription, issued_days_ago=SUSPEND_DAYS + 1)
    campaign = await _live_campaign(db_session, tenant)

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.SUSPENDED
    await db_session.refresh(campaign)
    assert campaign.status is CampaignStatus.PAUSED
    assert campaign.status_reason == CampaignStopReason.SUBSCRIPTION_SUSPENDED
    paused = await _audits(db_session, AuditAction.CAMPAIGN_PAUSED)
    assert [(entry.target_id, entry.actor_kind, entry.meta) for entry in paused] == [
        (campaign.id, AuditActorKind.SYSTEM, {"reason": "subscription_suspended"})
    ]


async def test_the_dunning_grace_leaves_campaigns_sending(db_session: AsyncSession) -> None:
    """`past_due` is the grace BILLING.md promises: campaigns are not touched."""
    tenant = await _tenant(db_session)
    await _free_plan(db_session)
    paid = await _paid_plan(db_session)
    subscription = await _subscription(db_session, tenant, paid, status=SubscriptionStatus.ACTIVE)
    await _unpaid_invoice(db_session, tenant, subscription, issued_days_ago=PAST_DUE_DAYS + 1)
    campaign = await _live_campaign(db_session, tenant)

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.PAST_DUE
    await db_session.refresh(campaign)
    assert campaign.status is CampaignStatus.SCHEDULED
    assert campaign.status_reason is None
