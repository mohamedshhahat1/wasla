"""The sweep that advances a subscription when its period ends, and the
subscription a new workspace is given.

Two things only a real database can show. The first is the query: which rows a
sweep picks up and which it leaves alone, including the ones whose period ended
long ago but which nobody should touch again. The second is registration - a
workspace is created, a membership is created, and a subscription with them, in
one transaction that either all happens or none of it does.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditAction, AuditLog
from app.modules.billing.models.billing import (
    BillingInterval,
    Plan,
    Subscription,
    SubscriptionStatus,
)
from app.modules.billing.models.invoice import Invoice, InvoiceStatus
from app.modules.billing.models.payment_method import PaymentMethod, PaymentMethodStatus
from app.modules.billing.providers.paymob import PaymobProvider
from app.modules.billing.repositories.billing_repository import (
    PlatformSubscriptionRepository,
    SubscriptionRepository,
)
from app.modules.billing.repositories.invoice_repository import InvoiceRepository
from app.modules.billing.services.subscription_service import SubscriptionService
from app.modules.billing.worker import BillingWorker
from app.modules.identity.services.auth_service import AuthService
from app.modules.identity.sessions.token_store import RefreshTokenStore
from app.modules.workspaces.models.tenant import Tenant
from app.shared.config.settings import Settings
from app.workflows.workspace_lifecycle.registration import Registration
from tests.billing_fixtures import add_owner, renewal_invoice
from tests.fakes import as_database, as_redis_client
from tests.integration.plan_catalogue import own_plan
from tests.payment_tokens import ENCRYPTION_KEY, FINGERPRINT_KEY, saved_card
from tests.paymob_orders import order_from_request
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration

NOW = datetime(2026, 8, 23, 12, 0, tzinfo=UTC)
ENDED = NOW - timedelta(hours=1)


class SessionHandle:
    """Hands the worker the test's own session, so its writes roll back."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        yield self._session
        await self._session.flush()  # `Database.session` commits here


class FakeTokenStore:
    """Registration issues a refresh token; nothing here reads it back."""

    async def remember(self, *args: object, **kwargs: object) -> None:
        return None

    async def revoke(self, *args: object, **kwargs: object) -> None:
        return None

    async def is_revoked(self, *args: object, **kwargs: object) -> bool:
        return False


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "environment": "test",
        "log_format": "console",
        "log_level": "WARNING",
        "cors_origins": [],
        # Generated rather than written down. Nothing here depends on its value,
        # and a literal long enough to satisfy the setting is also long enough to
        # look like a leaked credential to a secret scanner.
        "jwt_secret": secrets.token_urlsafe(32),
        "credential_encryption_keys": [ENCRYPTION_KEY],
        "payment_token_fingerprint_key": FINGERPRINT_KEY,
    }
    values.update(overrides)
    return Settings(**values)


async def _tenant(session: AsyncSession, slug: str = "acme") -> Tenant:
    tenant = Tenant(timezone=TEST_TIMEZONE, name=slug.title(), slug=slug)
    session.add(tenant)
    await session.flush()
    return tenant


async def _plan(session: AsyncSession, *, code: str = "pro", trial_days: int = 0) -> Plan:
    return await own_plan(
        session,
        code=code,
        price=Decimal("99.00"),
        interval=BillingInterval.MONTHLY,
        trial_days=trial_days,
        limits={},
    )


async def _subscription(
    session: AsyncSession,
    tenant: Tenant,
    plan: Plan,
    *,
    status: SubscriptionStatus,
    end: datetime = ENDED,
    cancel: bool = False,
) -> Subscription:
    subscription = SubscriptionRepository(session, tenant_id=tenant.id).create(
        plan_id=plan.id,
        status=status,
        current_period_start=end - timedelta(days=30),
        current_period_end=end,
    )
    subscription.cancel_at_period_end = cancel
    await session.flush()
    return subscription


def _worker(db_session: AsyncSession) -> BillingWorker:
    return BillingWorker(database=as_database(SessionHandle(db_session)), settings=_settings())


# --------------------------------------------------------------- the sweep


async def test_a_finished_trial_expires(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    plan = await _plan(db_session, trial_days=14)
    subscription = await _subscription(
        db_session,
        tenant,
        plan,
        status=SubscriptionStatus.TRIALING,
    )

    handled = await _worker(db_session).run_once(now=NOW)

    assert handled == 1
    assert subscription.status is SubscriptionStatus.EXPIRED
    assert subscription.is_serving is False


async def test_an_active_subscription_opens_its_next_period(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _subscription(db_session, tenant, plan, status=SubscriptionStatus.ACTIVE)

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.ACTIVE
    # The new period starts where the old one ended, so a sweep that runs late
    # does not silently shorten the customer's month.
    assert subscription.current_period_start == ENDED
    assert subscription.current_period_end == ENDED + timedelta(days=31)


async def test_a_pending_cancellation_takes_effect(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _subscription(
        db_session,
        tenant,
        plan,
        status=SubscriptionStatus.ACTIVE,
        cancel=True,
    )

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.CANCELLED
    assert subscription.ended_at == NOW


async def test_a_period_still_running_is_left_alone(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    await _subscription(
        db_session,
        tenant,
        plan,
        status=SubscriptionStatus.ACTIVE,
        end=NOW + timedelta(days=5),
    )

    assert await _worker(db_session).run_once(now=NOW) == 0


async def test_a_subscription_that_already_ended_is_never_picked_up_again(
    db_session: AsyncSession,
) -> None:
    """Its period ending is the past, not an event. Sweeping it forever would
    rewrite `ended_at` on every pass."""
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    await _subscription(
        db_session,
        tenant,
        plan,
        status=SubscriptionStatus.CANCELLED,
        end=NOW - timedelta(days=90),
    )

    assert await _worker(db_session).run_once(now=NOW) == 0


async def test_an_unpaid_subscription_rolls_over_still_unpaid(db_session: AsyncSession) -> None:
    """A new period does not settle an old debt."""
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _subscription(
        db_session,
        tenant,
        plan,
        status=SubscriptionStatus.PAST_DUE,
    )

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.PAST_DUE
    assert subscription.current_period_end > NOW


async def test_the_sweep_crosses_workspaces(db_session: AsyncSession) -> None:
    """The one query in this module that is supposed to: a platform sweep sees
    every workspace, which is why it uses the platform repository."""
    acme = await _tenant(db_session, "acme")
    rival = await _tenant(db_session, "rival")
    plan = await _plan(db_session)
    await _subscription(db_session, acme, plan, status=SubscriptionStatus.TRIALING)
    await _subscription(db_session, rival, plan, status=SubscriptionStatus.TRIALING)

    assert await _worker(db_session).run_once(now=NOW) == 2


async def test_a_cohort_larger_than_the_claim_limit_finishes_in_one_pass(
    db_session: AsyncSession,
) -> None:
    """The claim limit is a batch size, not a ceiling on a sweep (ADR-082).

    It used to be both, which is what made a first-of-the-month cohort take
    hours: 200 subscriptions per pass and a pass every ten minutes. Five
    subscriptions against a limit of two now means three batches and one sweep.
    """
    plan = await _plan(db_session)
    for index in range(5):
        tenant = await _tenant(db_session, f"tenant-{index}")
        await _subscription(db_session, tenant, plan, status=SubscriptionStatus.ACTIVE)

    worker = BillingWorker(
        database=as_database(SessionHandle(db_session)),
        settings=_settings(),
        claim_limit=2,
    )

    assert await worker.run_once(now=NOW) == 5
    # And nothing is left behind to find on the next pass.
    assert await worker.run_once(now=NOW) == 0


async def test_the_due_query_ignores_what_is_not_due(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    await _subscription(
        db_session,
        tenant,
        plan,
        status=SubscriptionStatus.ACTIVE,
        end=NOW + timedelta(days=1),
    )

    due = await PlatformSubscriptionRepository(db_session).claim_due(now=NOW)
    assert list(due) == []


# ------------------------------------------------------------- registration


def _registration(session: AsyncSession, settings: Settings) -> Registration:
    auth = AuthService(
        session=session,
        settings=settings,
        token_store=RefreshTokenStore(as_redis_client(FakeTokenStore())),
    )
    return Registration(session=session, settings=settings, auth=auth)


async def test_registering_puts_the_workspace_on_the_default_plan(db_session: AsyncSession) -> None:
    await _plan(db_session, code="starter", trial_days=14)
    settings = _settings(default_plan_code="starter")

    session_result = await _registration(db_session, settings).register(
        email="owner@acme-example.com",
        password="a-very-long-password-1",
        timezone=TEST_TIMEZONE,
        workspace_name="Acme",
        workspace_slug="acme",
    )
    assert session_result is not None
    await db_session.flush()

    assert session_result.workspace is not None
    tenant_id = session_result.workspace.tenant.id
    subscription = await SubscriptionRepository(db_session, tenant_id=tenant_id).get()
    assert subscription is not None
    assert subscription.status is SubscriptionStatus.TRIALING


async def test_registration_survives_a_catalogue_that_has_no_such_plan(
    db_session: AsyncSession,
) -> None:
    """A signup that 500s over billing configuration is the least forgivable
    failure in the product. The workspace is still entitled to the default plan
    by code, so the worst case is a missing row."""
    settings = _settings(default_plan_code="not-a-plan")

    session_result = await _registration(db_session, settings).register(
        email="owner@acme-example.com",
        password="a-very-long-password-1",
        timezone=TEST_TIMEZONE,
        workspace_name="Acme",
        workspace_slug="acme",
    )
    assert session_result is not None
    await db_session.flush()

    assert session_result.workspace is not None
    tenant_id = session_result.workspace.tenant.id
    assert await SubscriptionRepository(db_session, tenant_id=tenant_id).get() is None


async def test_a_second_workspace_gets_its_own_subscription(db_session: AsyncSession) -> None:
    """One per workspace, not one per person: the same owner registering twice
    is two companies with two arrangements."""
    await _plan(db_session, code="starter")
    settings = _settings(default_plan_code="starter")
    service = _registration(db_session, settings)

    first = await service.register(
        email="one@acme-example.com",
        password="a-very-long-password-1",
        timezone=TEST_TIMEZONE,
        workspace_name="One",
        workspace_slug="one",
    )
    second = await service.register(
        email="two@acme-example.com",
        password="a-very-long-password-1",
        timezone=TEST_TIMEZONE,
        workspace_name="Two",
        workspace_slug="two",
    )
    await db_session.flush()

    for result in (first, second):
        assert result.workspace is not None
        tenant_id = result.workspace.tenant.id
        assert await SubscriptionRepository(db_session, tenant_id=tenant_id).get() is not None


async def test_a_workspace_created_before_billing_can_still_subscribe(
    db_session: AsyncSession,
) -> None:
    """The upgrade path for every workspace that predates this phase."""
    tenant = await _tenant(db_session)
    await _plan(db_session, code="pro")

    subscription = await SubscriptionService(db_session, tenant_id=tenant.id).start(
        plan_code="pro",
        now=NOW,
        # The platform putting a workspace on a paid plan, which is what
        # settlement does: a customer cannot ask for one (ADR-059).
        self_service=False,
    )

    assert subscription.status is SubscriptionStatus.ACTIVE
    assert subscription.tenant_id == tenant.id


# ------------------------------------------------------------- invoicing


async def test_the_sweep_bills_the_period_it_opens(db_session: AsyncSession) -> None:
    """Billed in advance, for the period that has just started (BILL-03).

    The period that ended was paid for by the invoice that opened it - the
    checkout, or the previous renewal. Billing it again in arrears is how the
    first paid month came to be charged twice.
    """
    from app.modules.billing.models.invoice import InvoicePurpose
    from app.modules.billing.repositories.invoice_repository import InvoiceRepository

    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _subscription(
        db_session,
        tenant,
        plan,
        status=SubscriptionStatus.ACTIVE,
    )

    await _worker(db_session).run_once(now=NOW)
    await db_session.flush()

    invoices = await InvoiceRepository(db_session, tenant_id=tenant.id).list_invoices()
    assert len(invoices) == 1
    assert invoices[0].purpose is InvoicePurpose.RENEWAL
    assert invoices[0].period_start == ENDED
    assert invoices[0].period_end == subscription.current_period_end
    assert invoices[0].plan_version_id == subscription.plan_version_id
    assert invoices[0].plan_code == "pro"


async def test_a_trial_is_never_invoiced(db_session: AsyncSession) -> None:
    """Nobody agreed to pay for it, and a bill saying "Pro plan" for a period
    the customer was told was free is a bill for something nobody sold."""
    from app.modules.billing.repositories.invoice_repository import InvoiceRepository

    tenant = await _tenant(db_session)
    plan = await _plan(db_session, trial_days=14)
    await _subscription(db_session, tenant, plan, status=SubscriptionStatus.TRIALING)

    await _worker(db_session).run_once(now=NOW)
    await db_session.flush()

    assert await InvoiceRepository(db_session, tenant_id=tenant.id).list_invoices() == []


async def test_two_sweeps_bill_the_period_once(db_session: AsyncSession) -> None:
    """The constraint makes it impossible; the service check makes the second
    sweep a no-op rather than an integrity error."""
    from app.modules.billing.repositories.invoice_repository import InvoiceRepository

    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    await _subscription(db_session, tenant, plan, status=SubscriptionStatus.ACTIVE)
    worker = _worker(db_session)

    await worker.run_once(now=NOW)
    # The second sweep finds a period that has already rolled forward, so it
    # picks nothing up at all - and even if it did, the invoice is idempotent.
    await worker.run_once(now=NOW)
    await db_session.flush()

    invoices = await InvoiceRepository(db_session, tenant_id=tenant.id).list_invoices()
    assert len(invoices) == 1


async def test_an_invoice_that_cannot_be_issued_does_not_stop_the_roll_over(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A billing problem must not become a customer whose plan never renews."""
    from app.modules.billing.services import renewal_service

    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _subscription(
        db_session,
        tenant,
        plan,
        status=SubscriptionStatus.ACTIVE,
    )

    class BrokenInvoices:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def issue_for_period(self, **kwargs: object) -> None:
            raise RuntimeError("the invoice service is having a day")

    monkeypatch.setattr(renewal_service, "InvoiceService", BrokenInvoices)

    handled = await _worker(db_session).run_once(now=NOW)

    assert handled == 1
    assert subscription.current_period_end > NOW


# --------------------------------------------------------------- the chasing


async def _overdue_invoice(
    session: AsyncSession,
    tenant: Tenant,
    subscription: Subscription,
    *,
    issued: datetime,
    amount: str = "99.00",
) -> Invoice:
    """A renewal invoice, as the sweep leaves one when it bills a period."""
    return InvoiceRepository(session, tenant_id=tenant.id).create(
        subscription_id=subscription.id,
        status=InvoiceStatus.OPEN,
        plan_code="pro",
        amount_due=Decimal(amount),
        currency="EGP",
        period_start=issued - timedelta(days=30),
        period_end=issued,
        lines=[],
    )


async def _issued(session: AsyncSession, invoice: Invoice, *, at: datetime) -> Invoice:
    """Mark the invoice as actually sent, which is when the grace starts."""
    invoice.issued_at = at
    await session.flush()
    return invoice


async def _renewing(
    session: AsyncSession,
    tenant: Tenant,
    plan: Plan,
    *,
    status: SubscriptionStatus = SubscriptionStatus.ACTIVE,
) -> Subscription:
    """A subscription mid-period, so the roll-over half of the sweep ignores it."""
    return await _subscription(
        session,
        tenant,
        plan,
        status=status,
        end=NOW + timedelta(days=20),
    )


async def _past_due_audits(session: AsyncSession) -> Sequence[AuditLog]:
    rows = await session.execute(
        select(AuditLog).where(AuditLog.action == AuditAction.SUBSCRIPTION_PAST_DUE)
    )
    return rows.scalars().all()


async def test_a_renewal_left_unpaid_past_the_grace_marks_the_workspace_behind(
    db_session: AsyncSession,
) -> None:
    """The half of recurring billing that was missing entirely.

    Invoices were already being issued at every period end and nothing ever
    looked at whether they were paid, so a workspace that stopped paying stayed
    `active` for ever and kept its whole plan. That is not a billing bug, it is
    the product given away.
    """
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan)
    invoice = await _overdue_invoice(db_session, tenant, subscription, issued=NOW)
    await _issued(db_session, invoice, at=NOW - timedelta(days=8))

    handled = await _worker(db_session).run_once(now=NOW)

    assert handled == 1
    assert subscription.status is SubscriptionStatus.PAST_DUE
    # Still served: a payment problem is a conversation to have, not a
    # disconnection, and `PAST_DUE` is in `SERVING_STATUSES` for that reason.
    assert subscription.is_serving is True


async def test_a_renewal_inside_the_grace_is_left_alone(db_session: AsyncSession) -> None:
    """Cards expire and finance departments pay on Fridays.

    A customer one working day late has not stopped paying, and marking them
    behind on the morning the invoice was issued would make the state mean
    nothing.
    """
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan)
    invoice = await _overdue_invoice(db_session, tenant, subscription, issued=NOW)
    await _issued(db_session, invoice, at=NOW - timedelta(days=3))

    handled = await _worker(db_session).run_once(now=NOW)

    assert handled == 0
    assert subscription.status is SubscriptionStatus.ACTIVE


async def test_the_grace_runs_from_when_the_customer_was_asked(db_session: AsyncSession) -> None:
    """Not from the period boundary, which the customer never saw.

    An invoice for a period that ended weeks ago is not weeks overdue if it was
    only issued yesterday - and a sweep that had been down for a fortnight
    would otherwise mark every one of its customers behind the moment it came
    back.
    """
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan)
    invoice = await _overdue_invoice(
        db_session,
        tenant,
        subscription,
        issued=NOW - timedelta(days=60),
    )
    await _issued(db_session, invoice, at=NOW - timedelta(days=1))

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.ACTIVE


async def test_an_invoice_nobody_was_ever_sent_is_not_chased(db_session: AsyncSession) -> None:
    """An abandoned checkout leaves an open invoice with no `issued_at`.

    Chasing somebody for a bill they were never sent is worse than not chasing,
    and it would mark a workspace behind for clicking Upgrade and changing its
    mind.
    """
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan)
    await _overdue_invoice(db_session, tenant, subscription, issued=NOW - timedelta(days=60))

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.ACTIVE


async def test_a_trial_is_not_marked_behind(db_session: AsyncSession) -> None:
    """Nobody agreed to pay for it, so nobody can be late paying for it."""
    tenant = await _tenant(db_session)
    plan = await _plan(db_session, trial_days=14)
    subscription = await _renewing(db_session, tenant, plan, status=SubscriptionStatus.TRIALING)
    invoice = await _overdue_invoice(db_session, tenant, subscription, issued=NOW)
    await _issued(db_session, invoice, at=NOW - timedelta(days=30))

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.TRIALING


async def test_a_cancelled_workspace_is_not_chased_for_an_old_bill(
    db_session: AsyncSession,
) -> None:
    """It is already not being served, and chasing it would serve it again.

    `PAST_DUE` is a serving status, so moving a cancelled subscription into it
    would hand back the entitlements the cancellation took away - which is the
    exact bug the previous commit fixed, reintroduced from the other end.
    """
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan, status=SubscriptionStatus.CANCELLED)
    invoice = await _overdue_invoice(db_session, tenant, subscription, issued=NOW)
    await _issued(db_session, invoice, at=NOW - timedelta(days=30))

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.CANCELLED
    assert subscription.is_serving is False


async def test_a_paid_renewal_is_never_chased(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan)
    invoice = await _overdue_invoice(db_session, tenant, subscription, issued=NOW)
    invoice.status = InvoiceStatus.PAID
    invoice.amount_paid = Decimal("99.00")
    invoice.paid_at = NOW
    await _issued(db_session, invoice, at=NOW - timedelta(days=30))

    await _worker(db_session).run_once(now=NOW)

    assert subscription.status is SubscriptionStatus.ACTIVE


async def test_a_workspace_already_behind_is_not_marked_behind_again(
    db_session: AsyncSession,
) -> None:
    """The sweep runs every ten minutes; it must not audit every ten minutes."""
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan)
    invoice = await _overdue_invoice(db_session, tenant, subscription, issued=NOW)
    await _issued(db_session, invoice, at=NOW - timedelta(days=30))
    worker = _worker(db_session)

    first = await worker.run_once(now=NOW)
    second = await worker.run_once(now=NOW)

    assert (first, second) == (1, 0)
    assert subscription.status is SubscriptionStatus.PAST_DUE
    assert len(await _past_due_audits(db_session)) == 1


async def test_being_marked_behind_is_audited_with_what_is_owed(db_session: AsyncSession) -> None:
    """ "Why did this workspace stop being active" has to have an answer."""
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan)
    invoice = await _overdue_invoice(db_session, tenant, subscription, issued=NOW)
    await _issued(db_session, invoice, at=NOW - timedelta(days=30))

    await _worker(db_session).run_once(now=NOW)

    rows = await _past_due_audits(db_session)
    assert len(rows) == 1
    assert rows[0].tenant_id == tenant.id
    assert rows[0].meta is not None
    assert rows[0].meta["outstanding"] == "99.00"
    assert rows[0].meta is not None
    assert rows[0].meta["invoice_id"] == str(invoice.id)


# ------------------------------------------------------- automatic renewal


def _paymob_settings(moto: int | None) -> Settings:
    """A worker configured to take renewals from saved cards, or not."""
    values: dict[str, Any] = {
        "billing_provider": "paymob",
        "paymob_secret_key": "sk_test_notreal000000",
        "paymob_public_key": "pk_test_notreal000000",
        "paymob_hmac_secret": "a-test-hmac-secret",
        "paymob_integration_ids": [4097558],
        "app_public_url": "https://app.example.com",
    }
    if moto is not None:
        values["paymob_moto_integration_id"] = moto
    return _settings(**values)


async def _card(
    session: AsyncSession,
    tenant: Tenant,
    *,
    token: str = "tok-worker",  # noqa: S107 - a fixture handle, not a credential
) -> PaymentMethod:
    method = saved_card(
        tenant_id=tenant.id,
        provider="paymob",
        token=token,
        provider_token_id="15978654",
        masked_pan="xxxx-xxxx-xxxx-2346",
        brand="MasterCard",
        status=PaymentMethodStatus.ACTIVE,
        is_default=True,
    )
    session.add(method)
    await session.flush()
    return method


def _charging_worker(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    moto: int | None = 9900001,
    seen: list[str] | None = None,
) -> BillingWorker:
    """A worker whose provider answers the two-step charge without a socket."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(str(request.url))
        if "intention" in str(request.url):
            return httpx.Response(
                201,
                json={
                    "id": "pi_w",
                    "client_secret": "c",
                    "intention_order_id": order_from_request(request),
                    "payment_keys": [{"key": "k"}],
                },
            )
        return httpx.Response(200, json={"id": 910000001, "success": True, "pending": False})

    original = PaymobProvider.__init__

    def patched(self: Any, **kwargs: Any) -> None:
        kwargs.setdefault("transport", httpx.MockTransport(handler))
        original(self, **kwargs)

    monkeypatch.setattr(PaymobProvider, "__init__", patched)
    return BillingWorker(
        database=as_database(SessionHandle(db_session)),
        settings=_paymob_settings(moto),
    )


async def test_the_sweep_charges_a_saved_card_for_a_due_renewal(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole automatic path, driven by the worker rather than the service."""
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan)
    await add_owner(db_session, tenant)
    invoice = await renewal_invoice(
        db_session, subscription=subscription, plan=plan, issued_at=NOW - timedelta(days=1)
    )
    await _card(db_session, tenant)
    seen: list[str] = []

    handled = await _charging_worker(db_session, monkeypatch, seen=seen).run_once(now=NOW)

    assert handled >= 1
    assert any("payments/pay" in url for url in seen)
    assert invoice.collection_attempts == 1
    # A request, not a settlement: the callback decides, as it does for a
    # customer paying a link.
    assert invoice.status is InvoiceStatus.PAID or invoice.status is InvoiceStatus.OPEN


async def test_the_sweep_does_not_charge_without_the_merchant_capability(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No Moto integration, so the automatic path is silently skipped.

    This is the state of the account this was built against, and renewals fall
    back to being invoiced and chased - which is what the rest of the sweep
    already does.
    """
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan)
    invoice = await _overdue_invoice(db_session, tenant, subscription, issued=NOW)
    await _issued(db_session, invoice, at=NOW - timedelta(days=1))
    await _card(db_session, tenant, token="tok-nomoto")
    seen: list[str] = []

    await _charging_worker(db_session, monkeypatch, moto=None, seen=seen).run_once(now=NOW)

    assert seen == []
    assert invoice.collection_attempts == 0


async def test_the_sweep_never_charges_a_cancelled_workspace(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Belt and braces at the worker level too, because this is the one."""
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan, status=SubscriptionStatus.CANCELLED)
    invoice = await _overdue_invoice(db_session, tenant, subscription, issued=NOW)
    await _issued(db_session, invoice, at=NOW - timedelta(days=30))
    await _card(db_session, tenant, token="tok-cancelled")
    seen: list[str] = []

    await _charging_worker(db_session, monkeypatch, seen=seen).run_once(now=NOW)

    assert seen == []
    assert invoice.collection_attempts == 0
    assert subscription.status is SubscriptionStatus.CANCELLED


async def test_a_provider_outage_does_not_stop_the_rest_of_the_sweep(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One workspace's trouble must not strand every other renewal behind it."""
    tenant = await _tenant(db_session)
    plan = await _plan(db_session)
    subscription = await _renewing(db_session, tenant, plan)
    invoice = await _overdue_invoice(db_session, tenant, subscription, issued=NOW)
    await _issued(db_session, invoice, at=NOW - timedelta(days=30))
    await _card(db_session, tenant, token="tok-outage")

    def exploding(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("provider down", request=request)

    original = PaymobProvider.__init__

    def patched(self: Any, **kwargs: Any) -> None:
        kwargs.setdefault("transport", httpx.MockTransport(exploding))
        original(self, **kwargs)

    monkeypatch.setattr(PaymobProvider, "__init__", patched)
    worker = BillingWorker(
        database=as_database(SessionHandle(db_session)),
        settings=_paymob_settings(9900001),
    )

    # The sweep completes rather than raising, and the dunning half still runs.
    handled = await worker.run_once(now=NOW)

    assert handled >= 1
    assert subscription.status is SubscriptionStatus.PAST_DUE
