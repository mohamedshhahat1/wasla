"""What a route asks for: the plan, what it allows, and the ways to pay."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends

from app.modules.billing.admin.platform_billing import PlatformBillingService
from app.modules.billing.admin.topup_admin import TopupAdmin
from app.modules.billing.entitlements.entitlement_service import Entitlement, EntitlementService
from app.modules.billing.entitlements.plan_catalog import PlanCatalog
from app.modules.billing.models.billing import LimitKey
from app.modules.billing.providers import build_checkout_provider
from app.modules.billing.repositories.billing_repository import PlanRepository
from app.modules.billing.services.checkout_service import CheckoutService
from app.modules.billing.services.custom_plan_offer_service import CustomPlanOfferService
from app.modules.billing.services.invoice_service import InvoiceService
from app.modules.billing.services.payment_method_service import PaymentMethodService
from app.modules.billing.services.refund_service import RefundService
from app.modules.billing.services.subscription_service import SubscriptionService
from app.modules.billing.services.topup_service import TopupService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep, SettingsDep


def get_topup_admin(session: SessionDep, settings: SettingsDep) -> TopupAdmin:
    """Top-ups as platform staff manage them, across workspaces."""
    return TopupAdmin(session, settings=settings)


def get_plan_repository(session: SessionDep) -> PlanRepository:
    """The catalogue. Not workspace-scoped, because a plan belongs to nobody."""
    return PlanRepository(session)


PlanRepositoryDep = Annotated[PlanRepository, Depends(get_plan_repository)]


def get_plan_catalog(session: SessionDep) -> PlanCatalog:
    """The plan catalogue as customers see it: plans at their current versions."""
    return PlanCatalog(session)


PlanCatalogDep = Annotated[PlanCatalog, Depends(get_plan_catalog)]


def get_subscription_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> SubscriptionService:
    """Workspace-scoped, so no route can name a tenant of its own choosing."""
    return SubscriptionService(session, tenant_id=workspace.tenant.id)


SubscriptionServiceDep = Annotated[SubscriptionService, Depends(get_subscription_service)]


def get_entitlement_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> EntitlementService:
    """The one authority on what this workspace may do.

    The default plan code comes from settings rather than from a caller: it is
    what a workspace without a subscription is held to, and a route able to name
    it is a route able to grant itself a better plan.
    """
    return EntitlementService(
        session,
        tenant_id=workspace.tenant.id,
        default_plan_code=settings.default_plan_code,
    )


EntitlementServiceDep = Annotated[EntitlementService, Depends(get_entitlement_service)]


def get_invoice_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> InvoiceService:
    """Workspace-scoped, and deliberately without a payment provider.

    Nothing reachable by a workspace collects money. Reading an invoice back is
    database work; issuing and collecting happen in the worker and the platform
    layer.
    """
    return InvoiceService(session, tenant_id=workspace.tenant.id)


InvoiceServiceDep = Annotated[InvoiceService, Depends(get_invoice_service)]


def get_checkout_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> CheckoutService:
    """Workspace-scoped, and built with whatever provider is configured.

    Unlike `get_invoice_service` this one *does* carry a provider, because
    starting a checkout is the one thing a workspace does that reaches a
    processor. It still collects nothing itself: the provider is asked for a
    page to send the customer to, and the money is reported later by callback
    (ADR-044).

    `build_checkout_provider` returns None when `BILLING_PROVIDER` is manual,
    which is the default and the state every test and local deployment runs in.
    The service refuses to start a checkout in that state rather than the
    dependency failing to resolve - a workspace reading its invoices should not
    404 because nobody configured Paymob.
    """
    return CheckoutService(
        session,
        tenant_id=workspace.tenant.id,
        provider=build_checkout_provider(settings),
        default_plan_code=settings.default_plan_code,
    )


CheckoutServiceDep = Annotated[CheckoutService, Depends(get_checkout_service)]


def get_topup_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
    checkout: CheckoutServiceDep,
    settings: SettingsDep,
) -> TopupService:
    """Workspace-scoped top-ups (ADR-113), buying through the one checkout path."""
    return TopupService(
        session,
        tenant_id=workspace.tenant.id,
        checkout=checkout,
        default_plan_code=settings.default_plan_code,
    )


TopupServiceDep = Annotated[TopupService, Depends(get_topup_service)]


def get_custom_plan_offer_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
    checkout: CheckoutServiceDep,
) -> CustomPlanOfferService:
    """Workspace-scoped custom plan offers (ADR-114), paid through the one checkout path."""
    return CustomPlanOfferService(session, tenant_id=workspace.tenant.id, checkout=checkout)


CustomPlanOfferServiceDep = Annotated[
    CustomPlanOfferService, Depends(get_custom_plan_offer_service)
]


def get_refund_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> RefundService:
    """Workspace-scoped reversals, built with whatever provider is configured.

    Same shape as `get_checkout_service` and for the same reason: the provider
    is optional, and the service refuses rather than the dependency failing to
    resolve. A deployment billing manually has payments that no processor took,
    and asking to reverse one answers a conflict that says so.
    """
    return RefundService(
        session,
        tenant_id=workspace.tenant.id,
        provider=build_checkout_provider(settings),
    )


RefundServiceDep = Annotated[RefundService, Depends(get_refund_service)]


def get_payment_method_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> PaymentMethodService:
    """Saved cards for the active workspace.

    No provider: nothing here reaches a processor. Cards arrive on a signed
    callback, and all a customer may do through the API is choose between the
    ones they already have.
    """
    return PaymentMethodService(session, tenant_id=workspace.tenant.id)


PaymentMethodServiceDep = Annotated[PaymentMethodService, Depends(get_payment_method_service)]


def get_platform_billing_service(session: SessionDep) -> PlatformBillingService:
    """Invoice administration across workspaces, for platform staff only.

    Recording a payment asserts that somebody has seen the money, and voiding
    withdraws a bill. A workspace able to do either pays nothing.
    """
    return PlatformBillingService(session)


PlatformInvoiceServiceDep = Annotated[
    PlatformBillingService,
    Depends(get_platform_billing_service),
]


def require_entitlement(
    key: LimitKey,
) -> Callable[[EntitlementService], Awaitable[Entitlement]]:
    """Build a dependency that refuses an action the plan does not allow.

    Shaped exactly like `require_tenant_roles`, and for the same reason: a check
    written inside a handler is a check the next handler forgets. Declaring it in
    the signature means the route cannot run without it.

    It is a limit on *creating* something, so it belongs only on the routes that
    create. Nothing here is on the inbound path - see ADR-030 for why a customer's
    message is never refused for a business's billing.
    """

    async def guard(entitlements: EntitlementServiceDep) -> Entitlement:
        # Under the workspace's advisory lock for this limit, held until the
        # request commits - after the route has written the row it is
        # creating (BILL-08). A plain count-then-create let two simultaneous
        # requests both take the last slot.
        return await entitlements.reserve_or_refuse(key)

    return guard


# There is no number slot dependency any more (ENT-05, ENT-08): a channel slot
# depends on which channel is being connected, so `ChannelCapacityGuard` runs
# inside the services that activate a connection - before any provider is
# asked, and again under the lock in the activating transaction - and a scan of
# every activation writer refuses one that sidesteps it.
SeatDep = Annotated[Entitlement, Depends(require_entitlement(LimitKey.TEAM_MEMBERS))]
