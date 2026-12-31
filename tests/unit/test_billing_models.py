"""The rules a plan's limits are read under.

One of them decides more than the rest: an absent limit means unlimited. Get
that backwards and every Enterprise customer is entitled to nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from app.modules.billing.entitlements.entitlement_service import PERIOD_METERS
from app.modules.billing.models.billing import (
    ACCOUNT_LIMITS,
    PERIOD_LIMITS,
    RESOURCE_LIMITS,
    SERVING_STATUSES,
    TERMINAL_SUBSCRIPTION_STATUSES,
    BillingInterval,
    LimitKey,
    Plan,
    Subscription,
    SubscriptionStatus,
)
from tests.fakes import as_table

MOMENT = datetime(2026, 8, 23, tzinfo=UTC)


def _plan(**limits: Any) -> Plan:
    return Plan(
        code="test",
        name="Test",
        price=Decimal("0.00"),
        currency="EGP",
        interval=BillingInterval.MONTHLY,
        limits=dict(limits),
    )


def test_every_limit_is_a_resource_a_period_or_an_account_limit() -> None:
    """The three categories partition the vocabulary, with nothing left over.

    Two of them decide which query runs - a `COUNT` of what exists now, or a
    sum over the current billing period. The third, `ACCOUNT_LIMITS`, decides
    which *service* can answer at all: those limits span every tenant a person
    owns, so `EntitlementService` cannot evaluate one and refuses to try.

    A key in none of the three would fall into `PERIOD_LIMITS` by construction -
    it is defined by subtraction - and the period meters would then look for a
    meter that does not exist. So the partition is asserted rather than assumed.
    """
    assert frozenset(LimitKey) == RESOURCE_LIMITS | PERIOD_LIMITS | ACCOUNT_LIMITS
    assert not RESOURCE_LIMITS & PERIOD_LIMITS
    assert not RESOURCE_LIMITS & ACCOUNT_LIMITS
    assert not PERIOD_LIMITS & ACCOUNT_LIMITS


def test_every_period_limit_knows_which_meters_it_counts() -> None:
    """A period limit without meters would read as zero used, forever."""
    assert set(PERIOD_METERS) == PERIOD_LIMITS


def test_an_absent_limit_is_unlimited() -> None:
    """What "custom limits" means for Enterprise, and the reading that must not
    be inverted: the alternative is a magic number somebody compares against."""
    plan = _plan()
    assert plan.limit_for(LimitKey.AGENTS) is None
    assert plan.limit_for(LimitKey.PERIOD_MESSAGES) is None


def test_a_stored_limit_is_returned() -> None:
    plan = _plan(**{LimitKey.AGENTS: 5})
    assert plan.limit_for(LimitKey.AGENTS) == 5


def test_zero_is_a_real_limit_of_none_at_all() -> None:
    """Starter allows no campaign messages, and that has to be expressible."""
    plan = _plan(**{LimitKey.PERIOD_CAMPAIGN_MESSAGES: 0})
    assert plan.limit_for(LimitKey.PERIOD_CAMPAIGN_MESSAGES) == 0


@pytest.mark.parametrize("value", ["5", 5.5, None, True, [5]])
def test_a_malformed_limit_is_unlimited_rather_than_zero(
    value: bool | float | list[Any] | str | None,
) -> None:
    """A plan edited badly must not lock a paying customer out of their own
    product. Zero is never what a broken row was trying to say."""
    plan = Plan(
        code="test",
        name="Test",
        price=Decimal("0.00"),
        currency="EGP",
        interval=BillingInterval.MONTHLY,
        limits={LimitKey.AGENTS.value: value},
    )
    assert plan.limit_for(LimitKey.AGENTS) is None


def test_a_price_is_exact() -> None:
    """Money is Numeric, never float: 19.99 is not representable in binary
    floating point, and the error reaches an invoice."""
    assert as_table(Plan.__table__).columns["price"].type.python_type is Decimal


def _subscription(status: SubscriptionStatus) -> Subscription:
    return Subscription(
        tenant_id=None,
        plan_id=None,
        status=status,
        current_period_start=MOMENT,
        current_period_end=MOMENT,
    )


def test_a_workspace_being_chased_for_payment_is_still_served() -> None:
    """A failed card is a conversation to have, not a reason to cut somebody
    off mid-sentence with their own customers."""
    assert _subscription(SubscriptionStatus.PAST_DUE).is_serving is True
    assert _subscription(SubscriptionStatus.TRIALING).is_serving is True
    assert _subscription(SubscriptionStatus.ACTIVE).is_serving is True


def test_a_finished_subscription_serves_nobody() -> None:
    assert _subscription(SubscriptionStatus.CANCELLED).is_serving is False
    assert _subscription(SubscriptionStatus.EXPIRED).is_serving is False


def test_a_suspended_subscription_serves_nobody() -> None:
    """The whole point of the status (ADR-061).

    `PAST_DUE` serves so a late payment does not cut anybody off; `SUSPENDED`
    is where that grace ends, and if it served too then dunning would be a
    label change with no consequence - which is the defect it was added for.
    """
    assert _subscription(SubscriptionStatus.SUSPENDED).is_serving is False
    assert _subscription(SubscriptionStatus.SUSPENDED).is_terminal is True


def test_only_a_suspension_is_recoverable_by_paying() -> None:
    """Which non-serving state a payment may lift, and which it may not.

    `is_terminal` means the sweep advances the row no further - not that it can
    never move again. A suspension is waiting for exactly the money a
    settlement brings; a cancellation and an expiry are decisions somebody
    made, and paying an old invoice must not undo one.
    """
    assert _subscription(SubscriptionStatus.SUSPENDED).is_suspended_for_non_payment is True
    assert _subscription(SubscriptionStatus.CANCELLED).is_suspended_for_non_payment is False
    assert _subscription(SubscriptionStatus.EXPIRED).is_suspended_for_non_payment is False
    assert _subscription(SubscriptionStatus.PAST_DUE).is_suspended_for_non_payment is False


def test_serving_and_terminal_do_not_overlap() -> None:
    assert not SERVING_STATUSES & TERMINAL_SUBSCRIPTION_STATUSES
    assert set(SubscriptionStatus) == SERVING_STATUSES | TERMINAL_SUBSCRIPTION_STATUSES


def test_one_subscription_per_workspace_is_the_databases_job() -> None:
    names = {constraint.name for constraint in as_table(Subscription.__table__).constraints}
    assert "uq_subscriptions_tenant_id" in names
