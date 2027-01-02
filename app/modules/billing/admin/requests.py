"""What each platform billing operation has to be told.

Said as shapes, so these services know nothing about HTTP: the request contracts
in `billing.schemas` carry these fields - already validated - and so does
anything else that asks. The services read them and never write to them.

The dataclasses are the three requests one service makes of another: a custom
plan is an ordinary plan, put on a workspace by an ordinary change or an
ordinary offer (ADR-113).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol

from app.modules.billing.models.billing import BillingInterval, PlanScope
from app.modules.billing.models.topup import TopupEntitlement, TopupScope
from app.modules.billing.rules.operator_choices import (
    AssignmentMode,
    ChangeMode,
    CustomPlanBasis,
    FinancialBasis,
    MigrationMode,
    PriceTerms,
)
from app.shared.channel import Channel


class Explained(Protocol):
    """Every change says why."""

    reason: str


class Revised(Explained, Protocol):
    """A change to an existing row, and the revision it was based on."""

    expected_revision: int


# ------------------------------------------------------------------- plans


class VersionTerms(Protocol):
    """The commercial terms of one plan version."""

    currency: str
    interval: BillingInterval | None
    limits: dict[str, int | None]
    allowed_channel_types: list[Channel]
    effective_at: datetime | None

    @property
    def trial_days(self) -> int: ...

    @property
    def resolved_prices(self) -> Sequence[PriceTerms]:
        """Every price the version is published with. Empty for a free version."""


class PlanOrder(VersionTerms, Explained, Protocol):
    code: str
    name: str
    description: str | None
    sort_order: int

    @property
    def tenant_id(self) -> uuid.UUID | None: ...

    @property
    def resolved_scope(self) -> PlanScope: ...


@dataclass(slots=True)
class NewPlan:
    """A plan one service asks for: a workspace's own."""

    code: str
    name: str
    description: str | None
    tenant_id: uuid.UUID
    currency: str
    resolved_prices: Sequence[PriceTerms]
    limits: dict[str, int | None]
    allowed_channel_types: list[Channel]
    effective_at: datetime | None
    reason: str
    resolved_scope: PlanScope = PlanScope.TENANT
    interval: BillingInterval | None = None
    trial_days: int = 0
    sort_order: int = 0


class PlanEdit(Revised, Protocol):
    name: str | None
    description: str | None
    is_public: bool | None
    sort_order: int | None


class VersionOrder(VersionTerms, Explained, Protocol):
    name: str | None
    expected_version: int


class PriceOrder(PriceTerms, Explained, Protocol):
    """A new price for an existing version."""


class MigrationOrder(Explained, Protocol):
    from_version: int
    to_version: int
    mode: MigrationMode
    confirm: bool


# ----------------------------------------------------- subscriptions and money


class ManualMoney(Protocol):
    """Money an operator has seen arrive outside the product."""

    amount: Decimal
    currency: str
    method: str
    reference: str | None
    occurred_at: datetime | None


class PlanChangeOrder(Revised, Protocol):
    plan_version_id: uuid.UUID
    plan_price_id: uuid.UUID | None
    mode: ChangeMode
    financial_basis: FinancialBasis | None
    complimentary_until: datetime | None

    @property
    def manual_payment(self) -> ManualMoney | None: ...


@dataclass(slots=True)
class PlanChange:
    plan_version_id: uuid.UUID
    plan_price_id: uuid.UUID | None
    mode: ChangeMode
    financial_basis: FinancialBasis | None
    manual_payment: ManualMoney | None
    complimentary_until: datetime | None
    reason: str
    expected_revision: int


class CancelOrder(Revised, Protocol):
    immediately: bool


class ManualPaymentOrder(ManualMoney, Revised, Protocol):
    recover_uncollectible: bool


class VoidOrder(Revised, Protocol):
    subscription_policy: Literal["unchanged", "cancel", "waive"] | None


class RefundOrder(Revised, Protocol):
    amount: Decimal
    currency: str


# ------------------------------------------------------------ custom plans


class CustomTerms(Protocol):
    """A custom plan's terms, as written for one workspace."""

    code: str
    name: str
    currency: str
    billing_interval: BillingInterval | None
    allowed_channel_types: list[Channel]
    assignment_mode: AssignmentMode

    def limits(self) -> dict[str, int | None]:
        """The seven limits, keyed as a plan version stores them."""

    @property
    def resolved_prices(self) -> Sequence[PriceTerms]: ...

    @property
    def selected(self) -> PriceTerms | None:
        """The price an offer or an assignment uses; None when free or unsaid."""


class CustomPlanOrder(CustomTerms, Explained, Protocol):
    description: str | None
    effective_at: datetime | None
    assign_to_tenant: bool
    financial_basis: CustomPlanBasis | None
    complimentary_until: datetime | None
    offer_expires_at: datetime | None
    expected_subscription_revision: int | None

    @property
    def is_free(self) -> bool: ...

    @property
    def operator_basis(self) -> FinancialBasis | None: ...

    @property
    def manual_payment(self) -> ManualMoney | None: ...


class OfferOrder(Explained, Protocol):
    plan_price_id: uuid.UUID | None
    plan_version_id: uuid.UUID | None
    expires_at: datetime | None


@dataclass(slots=True)
class NewOffer:
    plan_price_id: uuid.UUID | None
    plan_version_id: uuid.UUID | None
    expires_at: datetime | None
    reason: str


# ----------------------------------------------------------------- top-ups


class ProductOrder(Explained, Protocol):
    code: str
    name: str
    description: str | None
    entitlement_key: TopupEntitlement
    channel_type: Channel | None
    quantity: int
    price: Decimal
    currency: str
    scope: TopupScope
    tenant_id: uuid.UUID | None
    is_public: bool
    eligible_plan_codes: list[str] | None


class ProductEdit(Revised, Protocol):
    name: str | None
    description: str | None
    quantity: int | None
    price: Decimal | None
    is_public: bool | None
    channel_type: Channel | None
    eligible_plan_codes: list[str] | None

    @property
    def named(self) -> set[str]:
        """The fields the operator sent: an absent one is not a null one."""


class GrantOrder(Explained, Protocol):
    entitlement_key: TopupEntitlement
    quantity: int
    channel_type: Channel | None
    expected_subscription_revision: int

    @property
    def valid_until(self) -> str: ...


class RefundDecision(Revised, Protocol):
    decision: Literal["keep", "withdraw"]


class GrantWithdrawalOrder(Revised, Protocol):
    tenant_id: uuid.UUID


__all__ = [
    "CancelOrder",
    "CustomPlanOrder",
    "CustomTerms",
    "Explained",
    "GrantOrder",
    "GrantWithdrawalOrder",
    "ManualMoney",
    "ManualPaymentOrder",
    "MigrationOrder",
    "NewOffer",
    "NewPlan",
    "OfferOrder",
    "PlanChange",
    "PlanChangeOrder",
    "PlanEdit",
    "PlanOrder",
    "PriceOrder",
    "ProductEdit",
    "ProductOrder",
    "RefundDecision",
    "RefundOrder",
    "Revised",
    "VersionOrder",
    "VersionTerms",
    "VoidOrder",
]
