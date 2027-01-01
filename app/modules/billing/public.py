"""What `billing` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `BillingIncident`
- `Invoice`
- `Payment`
- `Plan`
- `PlanPrice`
- `PlanVersion`
- `Subscription`
"""

from __future__ import annotations

from app.modules.billing.access import active_payment_methods, active_topups, find_subscription
from app.modules.billing.entitlements.channel_fit import ChannelCapacity, needs_reduction
from app.modules.billing.entitlements.entitlement_service import (
    CHANNEL_NOT_IN_PLAN_DETAIL,
    Entitlement,
    EntitlementService,
    hold_limit_lock,
)
from app.modules.billing.entitlements.entitlement_terms import ordered as channels_in_order
from app.modules.billing.entitlements.plan_catalog import PlanCatalog
from app.modules.billing.entitlements.workspace_allowance import WorkspaceEntitlementService
from app.modules.billing.models.billing import (
    SERVING_STATUSES,
    TOPUP_LIMITS,
    BillingInterval,
    LimitKey,
    Plan,
    PlanPrice,
    PlanScope,
    PlanVersion,
    ScheduledChangeSource,
    Subscription,
    SubscriptionStatus,
)
from app.modules.billing.models.billing_incident import BillingIncident, BillingIncidentStatus
from app.modules.billing.models.invoice import MAX_IDEMPOTENCY_KEY_LENGTH, Invoice, Payment
from app.modules.billing.models.payment_method import PaymentMethodStatus
from app.modules.billing.rules.billing_calendar import current_usage_period
from app.modules.billing.services.subscription_service import (
    SubscriptionService,
    bootstrap_default_subscription,
)

__all__ = [
    "CHANNEL_NOT_IN_PLAN_DETAIL",
    "MAX_IDEMPOTENCY_KEY_LENGTH",
    "SERVING_STATUSES",
    "TOPUP_LIMITS",
    "BillingIncident",
    "BillingIncidentStatus",
    "BillingInterval",
    "ChannelCapacity",
    "Entitlement",
    "EntitlementService",
    "Invoice",
    "LimitKey",
    "Payment",
    "PaymentMethodStatus",
    "Plan",
    "PlanCatalog",
    "PlanPrice",
    "PlanScope",
    "PlanVersion",
    "ScheduledChangeSource",
    "Subscription",
    "SubscriptionService",
    "SubscriptionStatus",
    "WorkspaceEntitlementService",
    "active_payment_methods",
    "active_topups",
    "bootstrap_default_subscription",
    "channels_in_order",
    "current_usage_period",
    "find_subscription",
    "hold_limit_lock",
    "needs_reduction",
]
