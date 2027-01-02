"""What the platform billing services answer with.

Rows, and what was read beside them, before anybody decides how to say it. The
response contracts in `billing.schemas` are built from these, so a number's
format and a field's name are theirs and never these services'.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from app.modules.billing.models.billing import (
    BillingInterval,
    LimitKey,
    Plan,
    PlanPrice,
    PlanScope,
    PlanVersion,
    PlanVersionMigration,
    Subscription,
)
from app.modules.billing.models.billing_incident import BillingIncident
from app.modules.billing.models.invoice import Payment, PaymentStatus
from app.modules.billing.models.topup import TopupProduct, TopupPurchase
from app.modules.billing.ports import CapacityReduction
from app.modules.billing.rules.operator_choices import AssignmentMode, PriceTerms
from app.modules.billing.services.custom_plan_offer_service import OfferTerms
from app.modules.workspaces.public import Tenant
from app.shared.channel import Channel


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: list[T]
    total: int


# ------------------------------------------------------------------- plans


@dataclass(frozen=True, slots=True)
class Feature:
    """One thing a plan can set, and how Wasla enforces it."""

    key: str
    description: str
    unit: str
    kind: Literal["hard_limit", "meter_only", "account_limit", "channel_policy", "retired"]
    enforcement: str
    concurrency_safe: bool
    unlimited: str = "null"
    replaced_by: str | None = None
    # Whether a top-up product, a grant or a custom plan's top-up can raise it.
    topup_eligible: bool = False


@dataclass(frozen=True, slots=True)
class PublishedVersion:
    """A version, every price it was published with, and who holds it."""

    version: PlanVersion
    prices: Sequence[PlanPrice] = ()
    subscribers: int = 0


@dataclass(frozen=True, slots=True)
class CatalogPlan:
    plan: Plan
    current: PublishedVersion | None
    latest: PublishedVersion | None
    subscribers: int


@dataclass(frozen=True, slots=True)
class PublishedPrice:
    """A price, and how many of each thing still name it."""

    price: PlanPrice
    references: dict[str, int]


@dataclass(frozen=True, slots=True)
class LimitMove:
    key: LimitKey
    old: int | None
    new: int | None
    workspaces_above_new_limit: int | None


@dataclass(frozen=True, slots=True)
class ChannelTypesMove:
    old: list[Channel] | None
    new: list[Channel]
    removed: list[Channel]
    added: list[Channel]
    # Serving subscribers holding an active connection of a removed type.
    workspaces_holding_a_removed_type: int


@dataclass(frozen=True, slots=True)
class VersionForecast:
    """What publishing these terms would mean, and for how many."""

    plan_id: uuid.UUID
    current: PlanVersion | None
    proposed: PriceTerms | None
    currency: str
    interval: BillingInterval
    active_subscriptions: int
    subscriptions_on_current_version: int
    subscriptions_staying_on_old_versions: int
    subscriptions_scheduled_for_migration: int
    limits: list[LimitMove]
    channel_types: ChannelTypesMove
    note: str


@dataclass(frozen=True, slots=True)
class PlannedMigration:
    """A cohort's move to another version; no row while it is only previewed."""

    migration: PlanVersionMigration | None
    plan_id: uuid.UUID
    from_version: int
    to_version: int
    reason: str
    affected: int


# ----------------------------------------------------- subscriptions and money


@dataclass(frozen=True, slots=True)
class SubscriptionStanding:
    """A subscription and the names of what it holds."""

    subscription: Subscription
    plan_code: str | None
    version: int | None
    price: PlanPrice | None


@dataclass(frozen=True, slots=True)
class TimelineEvent:
    occurred_at: datetime
    kind: Literal["audit", "invoice", "payment"]
    action: str
    actor: str | None
    target_id: uuid.UUID | None
    detail: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class UnsettledKind:
    """One kind of money that needs somebody's attention, and how much of it."""

    category: str
    count: int
    description: str


@dataclass(frozen=True, slots=True)
class Reconciliation:
    generated_at: datetime
    categories: list[UnsettledKind]
    pending_hosted_payments: list[Payment]
    unresolved_automatic_attempts: list[Payment]
    open_incidents: list[BillingIncident]


@dataclass(frozen=True, slots=True)
class ReconciliationRun:
    payment_id: uuid.UUID
    verdict: str
    payment: Payment | None


# ------------------------------------------------------------ custom plans


@dataclass(frozen=True, slots=True)
class HeldPlan:
    """What the workspace holds now: its version and the price it renews at."""

    plan_id: uuid.UUID
    code: str
    name: str
    scope: PlanScope
    version: int
    price: str
    currency: str
    interval: BillingInterval
    plan_price_id: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class LimitStanding:
    """One key, now and as proposed, against what the workspace uses."""

    key: LimitKey
    kind: Literal["usage", "capacity"]
    current: int | None
    proposed: int | None
    difference: int | None
    used: int
    active_topups: int
    proposed_effective: int | None
    below_current_usage: bool


@dataclass(frozen=True, slots=True)
class NextCharge:
    """The next money a plan would ask the customer for."""

    amount: str
    currency: str
    due_at: datetime | None
    basis: Literal["checkout", "manual_payment", "complimentary", "renewal", "none"]


@dataclass(frozen=True, slots=True)
class ProposedPrice:
    billing_interval: BillingInterval
    interval_count: int
    amount: str
    currency: str


@dataclass(frozen=True, slots=True)
class CustomPlanForecast:
    """What creating a custom plan would mean for the workspace."""

    tenant: Tenant
    current_plan: HeldPlan | None
    proposed_code: str
    proposed_name: str
    proposed_price: str
    currency: str
    interval: BillingInterval
    proposed_prices: list[ProposedPrice]
    limits: list[LimitStanding]
    inherited_limits: dict[str, int | None]
    current_channel_types: list[Channel] | None
    proposed_channel_types: list[Channel]
    connections_of_removed_types: int
    effective_mode: AssignmentMode
    effective_at: datetime | None
    estimated_next_charge: NextCharge | None
    warnings: list[str]


@dataclass(frozen=True, slots=True)
class CustomPlanPlacement:
    """Whether, and how, the workspace was put on its new plan."""

    mode: AssignmentMode | None
    status: Literal[
        "assigned", "scheduled", "awaiting_customer_checkout", "offered", "not_assigned"
    ]
    subscription: SubscriptionStanding | None = None


@dataclass(frozen=True, slots=True)
class CreatedCustomPlan:
    plan: CatalogPlan
    version: PublishedVersion
    assignment: CustomPlanPlacement
    preview: CustomPlanForecast
    offer: OfferTerms | None


# ----------------------------------------------------------------- top-ups


@dataclass(frozen=True, slots=True)
class ProductStanding:
    """A product, how often it was bought, and the plans it is offered to."""

    product: TopupProduct
    purchases: int
    eligible_plan_codes: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PurchaseStanding:
    purchase: TopupPurchase
    payment_status: PaymentStatus | None


@dataclass(frozen=True, slots=True)
class WithdrawnGrant:
    """A grant taken back, the limit before and after, and any reduction it opened."""

    purchase: PurchaseStanding
    effective_limit_before: int | None
    effective_limit_after: int | None
    reduction: CapacityReduction | None


__all__ = [
    "CatalogPlan",
    "ChannelTypesMove",
    "CreatedCustomPlan",
    "CustomPlanForecast",
    "CustomPlanPlacement",
    "Feature",
    "HeldPlan",
    "LimitMove",
    "LimitStanding",
    "NextCharge",
    "Page",
    "PlannedMigration",
    "ProductStanding",
    "ProposedPrice",
    "PublishedPrice",
    "PublishedVersion",
    "PurchaseStanding",
    "Reconciliation",
    "ReconciliationRun",
    "SubscriptionStanding",
    "TimelineEvent",
    "UnsettledKind",
    "VersionForecast",
    "WithdrawnGrant",
]
