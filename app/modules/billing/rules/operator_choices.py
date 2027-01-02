"""The choices platform staff make when they change what a workspace is sold.

Said by an operator in a request and acted on by the billing services, so they
are stated here, inside, where both can read them.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from enum import StrEnum
from typing import Final, Protocol

from app.modules.billing.models.billing import BillingInterval, LimitKey

#: The seven keys a custom plan is written in, in the order the form shows them.
CUSTOM_PLAN_KEYS: Final[tuple[LimitKey, ...]] = (
    LimitKey.PERIOD_MESSAGES,
    LimitKey.PERIOD_AI_TURNS,
    LimitKey.PERIOD_CAMPAIGN_MESSAGES,
    LimitKey.STORAGE_BYTES,
    LimitKey.CHANNEL_CONNECTIONS,
    LimitKey.TEAM_MEMBERS,
    LimitKey.KNOWLEDGE_DOCUMENTS,
)


class MigrationMode(StrEnum):
    NEXT_RENEWAL = "next_renewal"


class ChangeMode(StrEnum):
    NOW = "now"
    NEXT_RENEWAL = "next_renewal"


class FinancialBasis(StrEnum):
    """What pays for a priced plan an operator applies *now*.

    There is deliberately no "just grant it". A priced plan held without money
    is either a complimentary grant, said out loud and recorded, or covered by
    a manual payment the operator has seen.
    """

    COMPLIMENTARY = "complimentary"
    MANUAL_PAYMENT = "manual_payment"


class AssignmentMode(StrEnum):
    NOW = "now"
    NEXT_RENEWAL = "next_renewal"


class CustomPlanBasis(StrEnum):
    """What pays for a *priced* custom plan applied now. Never "just grant it".

    ``complimentary`` and ``manual_payment`` are the operator bases the
    subscription change already knows. ``customer_checkout`` assigns nothing:
    it makes an **offer** (ADR-114) that the workspace's owner sees with its
    full terms and accepts and pays at a hosted checkout, after which
    settlement applies exactly the offered version.
    """

    COMPLIMENTARY = "complimentary"
    MANUAL_PAYMENT = "manual_payment"
    CUSTOMER_CHECKOUT = "customer_checkout"


class PriceTerms(Protocol):
    """One price a version is sold at: an amount per billing term (ADR-116)."""

    billing_interval: BillingInterval
    interval_count: int
    amount: Decimal
    currency: str


def headline_price[P: PriceTerms](prices: Sequence[P]) -> P | None:
    """The price the version row records as published: monthly if sold monthly.

    The database makes this the version's first `plan_prices` row; the others
    are added beside it. None for a free version.
    """
    for price in prices:
        if price.billing_interval is BillingInterval.MONTHLY and price.interval_count == 1:
            return price
    return prices[0] if prices else None


__all__ = [
    "CUSTOM_PLAN_KEYS",
    "AssignmentMode",
    "ChangeMode",
    "CustomPlanBasis",
    "FinancialBasis",
    "MigrationMode",
    "PriceTerms",
    "headline_price",
]
