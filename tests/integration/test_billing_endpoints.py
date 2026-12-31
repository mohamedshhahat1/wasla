"""Subscriptions through the service and the API.

Two halves. The service is driven against real rows, because the interesting
claims are about state that persists - a trial that becomes a subscription, a
cancellation that has not happened yet, a plan change that restarts the period.
The routes are then checked for the line that matters most here: an
administrator may invite colleagues, and is still not somebody who can commit
the company to a subscription.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Membership, Tenant, TenantRole, TenantStatus, User
from app.modules.billing.dependencies import (
    get_entitlement_service,
    get_plan_catalog,
    get_subscription_service,
)
from app.modules.billing.entitlements.entitlement_service import Entitlement
from app.modules.billing.models.billing import (
    BillingInterval,
    LimitKey,
    Plan,
    Subscription,
    SubscriptionStatus,
)
from app.modules.billing.services.subscription_service import SubscriptionService
from app.modules.workspaces.dependencies import ActiveWorkspace, get_active_workspace
from app.shared.exceptions import ConflictError, NotFoundError, ValidationError
from tests.integration.plan_catalogue import own_plan
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration

PATH = "/api/v1/billing"
TENANT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
USER_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")
NOW = datetime(2026, 8, 23, 12, 0, tzinfo=UTC)


async def _tenant(session: AsyncSession, slug: str = "acme") -> Tenant:
    tenant = Tenant(timezone=TEST_TIMEZONE, name=slug.title(), slug=slug)
    session.add(tenant)
    await session.flush()
    return tenant


async def _plan(
    session: AsyncSession,
    limits: Mapping[LimitKey, int] | None = None,
    *,
    code: str,
    trial_days: int = 0,
    is_public: bool = True,
    price: str = "99.00",
) -> Plan:
    return await own_plan(
        session,
        code=code,
        price=Decimal(price),
        interval=BillingInterval.MONTHLY,
        trial_days=trial_days,
        is_public=is_public,
        limits={key.value: value for key, value in (limits or {}).items()},
    )


# ------------------------------------------------------------------- service


async def test_a_plan_with_a_trial_starts_the_workspace_on_it(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    await _plan(db_session, code="pro", trial_days=14)

    subscription = await SubscriptionService(db_session, tenant_id=tenant.id).start(
        plan_code="pro",
        now=NOW,
        self_service=False,
    )

    assert subscription.status is SubscriptionStatus.TRIALING
    assert subscription.trial_ends_at == NOW + timedelta(days=14)
    assert subscription.current_period_end == subscription.trial_ends_at


async def test_a_plan_without_a_trial_starts_active_for_a_full_period(
    db_session: AsyncSession,
) -> None:
    tenant = await _tenant(db_session)
    await _plan(db_session, code="pro")

    subscription = await SubscriptionService(db_session, tenant_id=tenant.id).start(
        plan_code="pro",
        now=NOW,
        self_service=False,
    )

    assert subscription.status is SubscriptionStatus.ACTIVE
    assert subscription.current_period_end == datetime(2026, 9, 23, 12, 0, tzinfo=UTC)


async def test_a_workspace_cannot_hold_two_subscriptions(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    await _plan(db_session, code="pro")
    service = SubscriptionService(db_session, tenant_id=tenant.id)
    await service.start(plan_code="pro", now=NOW, self_service=False)

    with pytest.raises(ConflictError):
        await service.start(plan_code="pro", now=NOW, self_service=False)


async def test_a_plan_nobody_offers_is_refused(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    retired = await _plan(db_session, code="old")
    retired.is_active = False
    await db_session.flush()

    service = SubscriptionService(db_session, tenant_id=tenant.id)
    with pytest.raises(ValidationError):
        await service.start(plan_code="old", now=NOW)
    with pytest.raises(ValidationError):
        await service.start(plan_code="imaginary", now=NOW)


async def test_a_private_plan_cannot_be_self_selected(db_session: AsyncSession) -> None:
    """The catalogue filter was standing in for an authorization rule.

    `GET /billing/plans` has always excluded non-public plans, so Enterprise
    never appears in the list a customer sees. Nothing stopped an owner from
    posting its code anyway, and `start` moved them onto it - with its limits,
    and at whatever price it was negotiated at for somebody else.
    """
    tenant = await _tenant(db_session)
    await _plan(db_session, code="enterprise", is_public=False)

    service = SubscriptionService(db_session, tenant_id=tenant.id)
    with pytest.raises(ValidationError):
        await service.start(plan_code="enterprise", now=NOW)


async def test_a_private_plan_cannot_be_switched_to_either(db_session: AsyncSession) -> None:
    """`change_plan` is the same hole by another door."""
    tenant = await _tenant(db_session)
    await _plan(db_session, code="pro")
    await _plan(db_session, code="enterprise", is_public=False)

    service = SubscriptionService(db_session, tenant_id=tenant.id)
    await service.start(plan_code="pro", now=NOW, self_service=False)
    with pytest.raises(ValidationError):
        await service.change_plan(plan_code="enterprise", now=NOW)


async def test_a_private_plan_is_refused_exactly_like_one_that_does_not_exist(
    db_session: AsyncSession,
) -> None:
    """Same message, deliberately.

    A distinct refusal would confirm that a private plan code is real, which is
    what somebody guessing codes is trying to learn.
    """
    tenant = await _tenant(db_session)
    await _plan(db_session, code="enterprise", is_public=False)
    service = SubscriptionService(db_session, tenant_id=tenant.id)

    with pytest.raises(ValidationError) as private:
        await service.start(plan_code="enterprise", now=NOW)
    with pytest.raises(ValidationError) as absent:
        await service.start(plan_code="imaginary", now=NOW)

    assert str(private.value) == str(absent.value)


async def test_the_platform_can_still_assign_a_private_plan(db_session: AsyncSession) -> None:
    """`self_service=False` is the door registration comes through.

    A deployment whose configured default plan is private is making a
    deliberate choice, and signup must not start failing because of it.
    """
    tenant = await _tenant(db_session)
    await _plan(db_session, code="enterprise", is_public=False)

    subscription = await SubscriptionService(db_session, tenant_id=tenant.id).start(
        plan_code="enterprise",
        now=NOW,
        self_service=False,
    )

    assert subscription.status is SubscriptionStatus.ACTIVE


async def test_changing_plan_restarts_the_period_and_ends_the_trial(
    db_session: AsyncSession,
) -> None:
    tenant = await _tenant(db_session)
    await _plan(db_session, code="starter", trial_days=14, price="0.00")
    await _plan(db_session, code="pro")
    service = SubscriptionService(db_session, tenant_id=tenant.id)
    await service.start(plan_code="starter", now=NOW)

    later = NOW + timedelta(days=3)
    subscription = await service.change_plan(plan_code="pro", now=later, self_service=False)

    assert subscription.status is SubscriptionStatus.ACTIVE
    assert subscription.trial_ends_at is None
    assert subscription.current_period_start == later
    assert subscription.current_period_end == datetime(2026, 9, 26, 12, 0, tzinfo=UTC)


async def test_changing_to_the_plan_already_held_is_refused(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    await _plan(db_session, code="pro")
    service = SubscriptionService(db_session, tenant_id=tenant.id)
    await service.start(plan_code="pro", now=NOW, self_service=False)

    with pytest.raises(ConflictError):
        await service.change_plan(plan_code="pro", now=NOW, self_service=False)


async def test_cancelling_leaves_the_customer_the_period_they_paid_for(
    db_session: AsyncSession,
) -> None:
    """Ending it the instant they click takes something they bought, and is
    what makes people afraid to click."""
    tenant = await _tenant(db_session)
    await _plan(db_session, code="pro")
    service = SubscriptionService(db_session, tenant_id=tenant.id)
    await service.start(plan_code="pro", now=NOW, self_service=False)

    subscription = await service.cancel(now=NOW)

    assert subscription.cancel_at_period_end is True
    assert subscription.status is SubscriptionStatus.ACTIVE
    assert subscription.is_serving is True
    assert subscription.ended_at is None


async def test_cancelling_immediately_ends_the_period_too(db_session: AsyncSession) -> None:
    """Nothing should count against an allowance the workspace no longer has."""
    tenant = await _tenant(db_session)
    await _plan(db_session, code="pro")
    service = SubscriptionService(db_session, tenant_id=tenant.id)
    await service.start(plan_code="pro", now=NOW, self_service=False)

    subscription = await service.cancel(immediately=True, now=NOW)

    assert subscription.status is SubscriptionStatus.CANCELLED
    assert subscription.ended_at == NOW
    assert subscription.current_period_end == NOW
    assert subscription.is_serving is False


async def test_a_cancellation_can_be_taken_back_before_it_happens(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    await _plan(db_session, code="pro")
    service = SubscriptionService(db_session, tenant_id=tenant.id)
    await service.start(plan_code="pro", now=NOW, self_service=False)
    await service.cancel(now=NOW)

    subscription = await service.resume()

    assert subscription.cancel_at_period_end is False
    assert subscription.cancelled_at is None


async def test_choosing_a_new_plan_takes_back_a_pending_cancellation(
    db_session: AsyncSession,
) -> None:
    """Somebody choosing a plan has plainly changed their mind about leaving."""
    tenant = await _tenant(db_session)
    await _plan(db_session, code="starter", price="0.00")
    await _plan(db_session, code="pro")
    service = SubscriptionService(db_session, tenant_id=tenant.id)
    await service.start(plan_code="starter", now=NOW)
    await service.cancel(now=NOW)

    subscription = await service.change_plan(plan_code="pro", now=NOW, self_service=False)

    assert subscription.cancel_at_period_end is False


async def test_an_ended_subscription_cannot_be_resumed_or_changed(db_session: AsyncSession) -> None:
    tenant = await _tenant(db_session)
    await _plan(db_session, code="starter", price="0.00")
    await _plan(db_session, code="pro")
    service = SubscriptionService(db_session, tenant_id=tenant.id)
    await service.start(plan_code="starter", now=NOW)
    await service.cancel(immediately=True, now=NOW)

    with pytest.raises(ConflictError):
        await service.resume()
    with pytest.raises(ConflictError):
        await service.change_plan(plan_code="pro", now=NOW, self_service=False)


async def test_a_workspace_with_no_subscription_has_nothing_to_cancel(
    db_session: AsyncSession,
) -> None:
    tenant = await _tenant(db_session)
    with pytest.raises(NotFoundError):
        await SubscriptionService(db_session, tenant_id=tenant.id).cancel()


async def test_a_new_plans_limits_apply_at_once(db_session: AsyncSession) -> None:
    """The point of an upgrade: the allowance arrives when the customer pays."""
    from app.modules.billing.entitlements.entitlement_service import EntitlementService

    tenant = await _tenant(db_session)
    await _plan(db_session, {LimitKey.AGENTS: 1}, code="starter", price="0.00")
    await _plan(db_session, {LimitKey.AGENTS: 5}, code="pro")
    service = SubscriptionService(db_session, tenant_id=tenant.id)
    await service.start(plan_code="starter", now=NOW)

    before = await EntitlementService(db_session, tenant_id=tenant.id).check(LimitKey.AGENTS)
    await service.change_plan(plan_code="pro", now=NOW, self_service=False)
    after = await EntitlementService(db_session, tenant_id=tenant.id).check(LimitKey.AGENTS)

    assert before.limit == 1
    assert after.limit == 5


async def test_one_workspace_cannot_reach_anothers_subscription(db_session: AsyncSession) -> None:
    acme = await _tenant(db_session, "acme")
    rival = await _tenant(db_session, "rival")
    await _plan(db_session, code="pro")
    await SubscriptionService(db_session, tenant_id=acme.id).start(
        plan_code="pro", now=NOW, self_service=False
    )

    assert await SubscriptionService(db_session, tenant_id=rival.id).get() is None
    with pytest.raises(NotFoundError):
        await SubscriptionService(db_session, tenant_id=rival.id).cancel()


# --------------------------------------------------------------------- routes


class StubSubscriptions:
    """Records the calls a route makes, without touching a database."""

    def __init__(self) -> None:
        self.plans: StubPlans = StubPlans()
        self.started: list[str] = []
        self.changed: list[str] = []
        self.cancelled: list[bool] = []
        self.resumed = 0
        # Set by whichever operation the test drives; the route reads it back.
        self.subscription: Subscription | None = None
        self.plan = Plan(
            id=uuid.uuid4(),
            code="pro",
            name="Pro",
            price=Decimal("99.00"),
            currency="EGP",
            interval=BillingInterval.MONTHLY,
            trial_days=14,
            limits={LimitKey.AGENTS.value: 5},
        )

    def _row(self, **overrides: Any) -> Subscription:
        values = {
            "id": uuid.uuid4(),
            "tenant_id": TENANT_ID,
            "plan_id": self.plan.id,
            "status": SubscriptionStatus.ACTIVE,
            "current_period_start": NOW,
            "current_period_end": NOW + timedelta(days=30),
            "cancel_at_period_end": False,
        }
        values.update(overrides)
        return Subscription(**values)

    async def get(self) -> Subscription | None:
        return self.subscription

    async def plan_for(self, subscription: Subscription) -> Plan:
        return self.plan

    async def version_for(self, subscription: Subscription) -> None:
        return None

    async def price_for(self, subscription: Subscription, version: object) -> None:
        return None

    async def scheduled_price_for(self, subscription: Subscription) -> None:
        return None

    async def prices_for(self, version: object) -> list[Any]:
        return []

    async def request_plan(
        self,
        *,
        plan_code: str | None = None,
        plan_price_id: uuid.UUID | None = None,
        now: datetime | None = None,
        actor: User | None = None,
    ) -> Subscription:
        assert plan_code is not None
        return await self.change_plan(plan_code=plan_code, now=now, actor=actor)

    async def start(
        self,
        *,
        plan_code: str,
        now: datetime | None = None,
        actor: User | None = None,
    ) -> Subscription:
        self.started.append(plan_code)
        self.subscription = self._row(status=SubscriptionStatus.TRIALING)
        assert self.subscription is not None
        return self.subscription

    async def change_plan(
        self,
        *,
        plan_code: str,
        now: datetime | None = None,
        actor: User | None = None,
    ) -> Subscription:
        self.changed.append(plan_code)
        self.subscription = self._row()
        assert self.subscription is not None
        return self.subscription

    async def cancel(
        self,
        *,
        immediately: bool = False,
        now: datetime | None = None,
        actor: User | None = None,
    ) -> Subscription:
        self.cancelled.append(immediately)
        self.subscription = self._row(cancel_at_period_end=not immediately)
        assert self.subscription is not None
        return self.subscription

    async def resume(self, *, actor: User | None = None) -> Subscription:
        self.resumed += 1
        self.subscription = self._row()
        assert self.subscription is not None
        return self.subscription


class StubEntitlements:
    async def snapshot(self, keys: Sequence[LimitKey] | None = None) -> list[Any]:
        return [
            Entitlement(key=LimitKey.AGENTS, limit=5, used=2, allowed=True, plan_code="pro"),
            Entitlement(key=LimitKey.PERIOD_MESSAGES, limit=None, used=9, allowed=True),
        ]


class StubPlans:
    def __init__(self) -> None:
        self.plan = Plan(
            id=uuid.uuid4(),
            code="pro",
            name="Pro",
            price=Decimal("99.00"),
            currency="EGP",
            interval=BillingInterval.MONTHLY,
            trial_days=14,
            limits={LimitKey.AGENTS.value: 5},
        )

        self.asked_for: list[uuid.UUID | None] = []

    async def prices(self, version: object) -> list[Any]:
        return []

    async def offered(self, *, tenant_id: uuid.UUID | None = None) -> list[Any]:
        # The route must ask for *its own* workspace's catalogue: that is what
        # adds the workspace's custom plans and never another's (ADR-113).
        self.asked_for.append(tenant_id)
        return [(self.plan, None)]


def _workspace(role: TenantRole) -> ActiveWorkspace:
    return ActiveWorkspace(
        user=User(id=USER_ID, email="owner@example.com", is_active=True),
        membership=Membership(id=uuid.uuid4(), user_id=USER_ID, tenant_id=TENANT_ID, role=role),
        tenant=Tenant(
            timezone=TEST_TIMEZONE,
            id=TENANT_ID,
            name="Acme",
            slug="acme",
            status=TenantStatus.ACTIVE,
        ),
    )


def _as(app: FastAPI, role: TenantRole) -> None:
    app.dependency_overrides[get_active_workspace] = lambda: _workspace(role)


@pytest.fixture
def subscriptions(app: FastAPI) -> StubSubscriptions:
    stub = StubSubscriptions()
    app.dependency_overrides[get_subscription_service] = lambda: stub
    app.dependency_overrides[get_entitlement_service] = lambda: StubEntitlements()
    app.dependency_overrides[get_plan_catalog] = lambda: stub.plans
    return stub


async def test_any_member_can_read_the_catalogue(
    client: AsyncClient, app: FastAPI, subscriptions: StubSubscriptions
) -> None:
    _as(app, TenantRole.MEMBER)

    response = await client.get(f"{PATH}/plans")

    assert response.status_code == 200
    plan = response.json()[0]
    assert plan["code"] == "pro"
    # Every key is named, so a comparison table renders "unlimited" rather than
    # a blank cell it has to guess the meaning of.
    limits = {row["key"]: row["limit"] for row in plan["limits"]}
    assert limits["agents"] == 5
    assert limits["period_messages"] is None
    # Asked for this workspace's own catalogue, never another's (ADR-113).
    assert subscriptions.plans.asked_for == [TENANT_ID]


async def test_a_member_sees_where_the_workspace_stands(
    client: AsyncClient, app: FastAPI, subscriptions: StubSubscriptions
) -> None:
    _as(app, TenantRole.MEMBER)

    response = await client.get(f"{PATH}/entitlements")

    assert response.status_code == 200
    body = {row["key"]: row for row in response.json()}
    assert body["agents"]["remaining"] == 3
    # Unlimited reports null rather than a large number: "999999 left" is false.
    assert body["period_messages"]["remaining"] is None


async def test_a_workspace_without_a_subscription_still_reports_its_limits(
    client: AsyncClient,
    app: FastAPI,
    subscriptions: StubSubscriptions,
) -> None:
    """It is being held to the default plan, and an empty list would say the
    opposite."""
    _as(app, TenantRole.MEMBER)

    response = await client.get(f"{PATH}/subscription")

    assert response.status_code == 200
    body = response.json()
    assert body["subscription"] is None
    assert len(body["entitlements"]) == 2


async def test_an_owner_can_choose_a_plan(
    client: AsyncClient, app: FastAPI, subscriptions: StubSubscriptions
) -> None:
    _as(app, TenantRole.TENANT_OWNER)

    response = await client.post(f"{PATH}/subscription", json={"plan_code": "pro"})

    assert response.status_code == 201
    assert subscriptions.started == ["pro"]
    assert response.json()["status"] == "trialing"


async def test_an_administrator_cannot_commit_the_company_to_a_subscription(
    client: AsyncClient,
    app: FastAPI,
    subscriptions: StubSubscriptions,
) -> None:
    """Inviting colleagues and signing a contract are different authorities."""
    _as(app, TenantRole.TENANT_ADMIN)

    response = await client.post(f"{PATH}/subscription", json={"plan_code": "pro"})

    assert response.status_code == 403
    assert subscriptions.started == []


async def test_a_member_cannot_cancel(
    client: AsyncClient, app: FastAPI, subscriptions: StubSubscriptions
) -> None:
    _as(app, TenantRole.MEMBER)

    response = await client.post(f"{PATH}/subscription/cancel", json={})

    assert response.status_code == 403
    assert subscriptions.cancelled == []


async def test_cancelling_defaults_to_the_end_of_the_period(
    client: AsyncClient, app: FastAPI, subscriptions: StubSubscriptions
) -> None:
    _as(app, TenantRole.TENANT_OWNER)

    response = await client.post(f"{PATH}/subscription/cancel", json={})

    assert response.status_code == 200
    assert subscriptions.cancelled == [False]
    assert response.json()["cancel_at_period_end"] is True


async def test_an_owner_can_give_up_the_rest_of_the_period(
    client: AsyncClient, app: FastAPI, subscriptions: StubSubscriptions
) -> None:
    _as(app, TenantRole.TENANT_OWNER)

    response = await client.post(f"{PATH}/subscription/cancel", json={"immediately": True})

    assert response.status_code == 200
    assert subscriptions.cancelled == [True]


async def test_a_plan_change_is_its_own_route(
    client: AsyncClient, app: FastAPI, subscriptions: StubSubscriptions
) -> None:
    """Not a PATCH on a status field: that route lets a customer end their own
    trial and start a free forever."""
    _as(app, TenantRole.TENANT_OWNER)

    response = await client.post(f"{PATH}/subscription/plan", json={"plan_code": "business"})

    assert response.status_code == 200
    assert subscriptions.changed == ["business"]


async def test_a_resume_is_a_route_of_its_own(
    client: AsyncClient, app: FastAPI, subscriptions: StubSubscriptions
) -> None:
    _as(app, TenantRole.TENANT_OWNER)

    response = await client.post(f"{PATH}/subscription/resume")

    assert response.status_code == 200
    assert subscriptions.resumed == 1


async def test_an_unknown_field_is_rejected_rather_than_ignored(
    client: AsyncClient, app: FastAPI, subscriptions: StubSubscriptions
) -> None:
    _as(app, TenantRole.TENANT_OWNER)

    response = await client.post(
        f"{PATH}/subscription",
        json={"plan_code": "pro", "trial_days": 3650},
    )

    assert response.status_code == 422
    assert subscriptions.started == []
