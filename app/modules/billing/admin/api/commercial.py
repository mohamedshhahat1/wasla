"""Custom plans and top-ups on the platform billing control plane (ADR-113).

Same prefix, same authority and same contract as `billing.py` beside it: platform
owner or admin on every route - owner only for hard-deleting a product - and 403
for every tenant role. Every mutation carries a reason and, where it changes an
existing row, the revision it was based on (409 when stale), and is audited.
Every read records a `platform_billing_read` access entry. Lists are paged,
`limit` at most 100. Nothing here returns a token, a secret or a payment key.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status

from app.modules.audit.dependencies import PlatformAccessAuditDep
from app.modules.billing.admin.custom_plan_admin import CustomPlanAdmin
from app.modules.billing.admin.custom_plan_offers import PlatformCustomPlanOffers
from app.modules.billing.admin.topup_admin import TopupAdmin
from app.modules.billing.dependencies import get_topup_admin
from app.modules.billing.models.topup import TopupEntitlement, TopupScope, TopupSource, TopupStatus
from app.modules.billing.schemas.custom_plan import (
    CustomPlanCreate,
    CustomPlanOfferCancel,
    CustomPlanOfferCreate,
    CustomPlanOfferRead,
    CustomPlanPreview,
    CustomPlanPreviewRequest,
    CustomPlanResult,
)
from app.modules.billing.schemas.platform_billing import MAX_PAGE, Page
from app.modules.billing.schemas.topup import (
    GrantWithdrawalResult,
    PlatformTopupProductRead,
    PlatformTopupPurchaseRead,
    TopupGrantCreate,
    TopupGrantWithdraw,
    TopupProductCreate,
    TopupProductUpdate,
    TopupRefundReview,
    TopupStateChange,
)
from app.modules.billing.services.custom_plan_offer_service import offer_terms
from app.modules.identity.dependencies import PlatformOwnerDep, PlatformStaffDep
from app.modules.platform.dependencies import SummariesDep
from app.modules.platform.schemas.billing_summary import PlatformTenantBillingSummary
from app.shared.channel import Channel
from app.shared.http.dependencies import SessionDep, SettingsDep
from app.shared.http.route import CommittingRoute
from app.shared.text.text import StorableText

router = APIRouter(route_class=CommittingRoute, prefix="/platform/billing", tags=["platform"])

LimitQuery = Annotated[int, Query(ge=1, le=MAX_PAGE)]
OffsetQuery = Annotated[int, Query(ge=0, le=1_000_000)]


def get_custom_plans(session: SessionDep, settings: SettingsDep) -> CustomPlanAdmin:
    return CustomPlanAdmin(session, settings=settings)


def get_offers(session: SessionDep) -> PlatformCustomPlanOffers:
    return PlatformCustomPlanOffers(session)


CustomPlansDep = Annotated[CustomPlanAdmin, Depends(get_custom_plans)]
OffersDep = Annotated[PlatformCustomPlanOffers, Depends(get_offers)]
TopupsDep = Annotated[TopupAdmin, Depends(get_topup_admin)]


def _scope(result: object) -> dict[str, Any]:
    """What an access entry records about a read (ADR-095)."""
    if isinstance(result, Page):
        return {"returned": len(result.items)}
    tenant_id = getattr(result, "tenant_id", None)
    if isinstance(tenant_id, uuid.UUID):
        return {"tenant_id": tenant_id}
    tenant = getattr(result, "tenant", None)
    tenant_ref = getattr(tenant, "id", None)
    return {"tenant_id": tenant_ref} if isinstance(tenant_ref, uuid.UUID) else {}


# ------------------------------------------------------------ custom plans


@router.post(
    "/tenants/{tenant_id}/custom-plan/preview",
    response_model=CustomPlanPreview,
)
async def preview_custom_plan(
    tenant_id: uuid.UUID,
    payload: CustomPlanPreviewRequest,
    staff: PlatformStaffDep,
    plans: CustomPlansDep,
) -> CustomPlanPreview:
    """What a custom plan with these terms would mean for this company. Writes nothing."""
    return CustomPlanPreview.of(await plans.preview(tenant_id, payload))


@router.post(
    "/tenants/{tenant_id}/custom-plan",
    response_model=CustomPlanResult,
    status_code=status.HTTP_201_CREATED,
)
async def create_custom_plan(
    tenant_id: uuid.UUID,
    payload: CustomPlanCreate,
    staff: PlatformStaffDep,
    plans: CustomPlansDep,
) -> CustomPlanResult:
    """A TENANT-scoped plan and its version 1, optionally assigned now or at renewal.

    A priced plan applied now needs a `financial_basis`; `customer_checkout`
    assigns nothing and makes an **offer** the company's owner accepts and
    pays (ADR-114). The plan applies only when that payment is confirmed.
    """
    return CustomPlanResult.of(await plans.create(tenant_id, payload, actor=staff.user))


@router.get(
    "/tenants/{tenant_id}/custom-offers",
    response_model=list[CustomPlanOfferRead],
)
async def list_custom_offers(
    tenant_id: uuid.UUID,
    staff: PlatformStaffDep,
    access: PlatformAccessAuditDep,
    offers: OffersDep,
    session: SessionDep,
) -> list[CustomPlanOfferRead]:
    """Every custom plan offer made to this company, newest first."""
    rows = await offers.list_for_tenant(tenant_id)
    now = datetime.now(UTC)
    access.billing_read(actor=staff.user, resource="custom_plan_offers", tenant_id=tenant_id)
    return [CustomPlanOfferRead.of(await offer_terms(session, row, now=now)) for row in rows]


@router.post(
    "/tenants/{tenant_id}/custom-offers",
    response_model=CustomPlanOfferRead,
    status_code=status.HTTP_201_CREATED,
)
async def offer_custom_plan(
    tenant_id: uuid.UUID,
    payload: CustomPlanOfferCreate,
    staff: PlatformStaffDep,
    offers: OffersDep,
    session: SessionDep,
) -> CustomPlanOfferRead:
    """Offer one version of this company's own priced custom plan. Grants nothing."""
    offer = await offers.offer(tenant_id, payload, actor=staff.user)
    return CustomPlanOfferRead.of(await offer_terms(session, offer, now=datetime.now(UTC)))


@router.post(
    "/custom-offers/{offer_id}/cancel",
    response_model=CustomPlanOfferRead,
)
async def cancel_custom_offer(
    offer_id: uuid.UUID,
    payload: CustomPlanOfferCancel,
    staff: PlatformStaffDep,
    offers: OffersDep,
    session: SessionDep,
) -> CustomPlanOfferRead:
    """Withdraw an open offer. Money for it arriving afterwards is held, not granted."""
    offer = await offers.cancel(offer_id, payload, actor=staff.user)
    return CustomPlanOfferRead.of(await offer_terms(session, offer, now=datetime.now(UTC)))


@router.get(
    "/tenants/{tenant_id}/summary",
    response_model=PlatformTenantBillingSummary,
)
async def tenant_billing_summary(
    tenant_id: uuid.UUID,
    staff: PlatformStaffDep,
    access: PlatformAccessAuditDep,
    summaries: SummariesDep,
) -> PlatformTenantBillingSummary:
    """Plan, period, entitlements, top-ups, recent money and incidents, in one read."""
    result = await summaries.build(tenant_id)
    access.billing_read(actor=staff.user, resource="tenant_billing_summary", **_scope(result))
    return result


@router.post(
    "/tenants/{tenant_id}/topups/grant",
    response_model=PlatformTopupPurchaseRead,
    status_code=status.HTTP_201_CREATED,
)
async def grant_topup(
    tenant_id: uuid.UUID,
    payload: TopupGrantCreate,
    staff: PlatformStaffDep,
    topups: TopupsDep,
) -> PlatformTopupPurchaseRead:
    """Complimentary allowance until the current period ends. Never a payment."""
    return PlatformTopupPurchaseRead.of(await topups.grant(tenant_id, payload, actor=staff.user))


# ------------------------------------------------------------------ products


@router.get("/topups", response_model=Page[PlatformTopupProductRead])
async def list_topup_products(
    staff: PlatformStaffDep,
    access: PlatformAccessAuditDep,
    topups: TopupsDep,
    scope: TopupScope | None = None,
    tenant_id: uuid.UUID | None = None,
    entitlement_key: TopupEntitlement | None = None,
    channel_type: Channel | None = None,
    active: bool | None = None,
    code: Annotated[StorableText | None, Query(min_length=1, max_length=50)] = None,
    search: Annotated[StorableText | None, Query(min_length=1, max_length=50)] = None,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> Page[PlatformTopupProductRead]:
    """Top-up products. `code` is exact; `search` matches code or name, any case (PLAT-G7)."""
    page = await topups.list_products(
        scope=scope,
        tenant_id=tenant_id,
        entitlement=entitlement_key,
        active=active,
        limit=limit,
        offset=offset,
        channel_type=channel_type,
        code=code,
        search=search,
    )
    result: Page[PlatformTopupProductRead] = Page(
        items=[PlatformTopupProductRead.of(row) for row in page.items],
        total=page.total,
        limit=limit,
        offset=offset,
    )
    access.billing_read(actor=staff.user, resource="topup_products", **_scope(result))
    return result


@router.post(
    "/topups", response_model=PlatformTopupProductRead, status_code=status.HTTP_201_CREATED
)
async def create_topup_product(
    payload: TopupProductCreate, staff: PlatformStaffDep, topups: TopupsDep
) -> PlatformTopupProductRead:
    """A new product. Its code, entitlement, scope and owner are permanent."""
    return PlatformTopupProductRead.of(await topups.create_product(payload, actor=staff.user))


@router.get("/topups/{topup_id}", response_model=PlatformTopupProductRead)
async def get_topup_product(
    topup_id: uuid.UUID,
    staff: PlatformStaffDep,
    access: PlatformAccessAuditDep,
    topups: TopupsDep,
) -> PlatformTopupProductRead:
    result = PlatformTopupProductRead.of(await topups.get_product(topup_id))
    access.billing_read(actor=staff.user, resource="topup_product", **_scope(result))
    return result


@router.patch("/topups/{topup_id}", response_model=PlatformTopupProductRead)
async def update_topup_product(
    topup_id: uuid.UUID,
    payload: TopupProductUpdate,
    staff: PlatformStaffDep,
    topups: TopupsDep,
) -> PlatformTopupProductRead:
    """New terms for future purchases. Existing purchases keep what they bought."""
    changed = await topups.update_product(topup_id, payload, actor=staff.user)
    return PlatformTopupProductRead.of(changed)


@router.post("/topups/{topup_id}/activate", response_model=PlatformTopupProductRead)
async def activate_topup_product(
    topup_id: uuid.UUID, payload: TopupStateChange, staff: PlatformStaffDep, topups: TopupsDep
) -> PlatformTopupProductRead:
    changed = await topups.set_active(
        topup_id,
        active=True,
        expected_revision=payload.expected_revision,
        reason=payload.reason,
        actor=staff.user,
    )
    return PlatformTopupProductRead.of(changed)


@router.post("/topups/{topup_id}/deactivate", response_model=PlatformTopupProductRead)
async def deactivate_topup_product(
    topup_id: uuid.UUID, payload: TopupStateChange, staff: PlatformStaffDep, topups: TopupsDep
) -> PlatformTopupProductRead:
    """No new purchases. Paid purchases, live grants and history are untouched."""
    changed = await topups.set_active(
        topup_id,
        active=False,
        expected_revision=payload.expected_revision,
        reason=payload.reason,
        actor=staff.user,
    )
    return PlatformTopupProductRead.of(changed)


@router.delete("/topups/{topup_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_topup_product(
    topup_id: uuid.UUID,
    owner: PlatformOwnerDep,
    topups: TopupsDep,
    reason: Annotated[StorableText, Query(min_length=3, max_length=500)],
) -> None:
    """Platform owner only, and only for a product nobody ever bought (409)."""
    await topups.delete_product(topup_id, reason=reason, actor=owner.user)


# ----------------------------------------------------------------- purchases


@router.get("/topup-purchases", response_model=Page[PlatformTopupPurchaseRead])
async def list_topup_purchases(
    staff: PlatformStaffDep,
    access: PlatformAccessAuditDep,
    topups: TopupsDep,
    tenant_id: uuid.UUID | None = None,
    purchase_status: Annotated[TopupStatus | None, Query(alias="status")] = None,
    source: TopupSource | None = None,
    entitlement_key: TopupEntitlement | None = None,
    channel_type: Channel | None = None,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> Page[PlatformTopupPurchaseRead]:
    """Purchases and grants. `channel_type` (PLAT-G8) finds the slots typed for one channel."""
    page = await topups.list_purchases(
        tenant_id=tenant_id,
        status=purchase_status,
        source=source,
        entitlement=entitlement_key,
        limit=limit,
        offset=offset,
        channel_type=channel_type,
    )
    result: Page[PlatformTopupPurchaseRead] = Page(
        items=[PlatformTopupPurchaseRead.of(row) for row in page.items],
        total=page.total,
        limit=limit,
        offset=offset,
    )
    access.billing_read(actor=staff.user, resource="topup_purchases", **_scope(result))
    return result


@router.get("/topup-purchases/{purchase_id}", response_model=PlatformTopupPurchaseRead)
async def get_topup_purchase(
    purchase_id: uuid.UUID,
    staff: PlatformStaffDep,
    access: PlatformAccessAuditDep,
    topups: TopupsDep,
) -> PlatformTopupPurchaseRead:
    result = PlatformTopupPurchaseRead.of(await topups.get_purchase(purchase_id))
    access.billing_read(actor=staff.user, resource="topup_purchase", **_scope(result))
    return result


@router.post(
    "/topup-purchases/{purchase_id}/refund-review", response_model=PlatformTopupPurchaseRead
)
async def review_topup_refund(
    purchase_id: uuid.UUID,
    payload: TopupRefundReview,
    staff: PlatformStaffDep,
    topups: TopupsDep,
) -> PlatformTopupPurchaseRead:
    """Keep or withdraw a refunded top-up's allowance. Withdrawal deletes nothing."""
    decided = await topups.review_refund(purchase_id, payload, actor=staff.user)
    return PlatformTopupPurchaseRead.of(decided)


@router.post("/topup-purchases/{purchase_id}/withdraw", response_model=GrantWithdrawalResult)
async def withdraw_grant(
    purchase_id: uuid.UUID,
    payload: TopupGrantWithdraw,
    staff: PlatformStaffDep,
    topups: TopupsDep,
) -> GrantWithdrawalResult:
    """Take a platform grant back before it ends (PLAT-G1). Never a refund, never a disable.

    The grant stops counting now. Channel capacity it leaves short opens a
    capacity reduction (`grant_withdrawn`) with the same grace, owner choice
    and automatic fallback as a downgrade; usage already recorded stays. 404
    for a grant of any other workspace than `tenant_id`; 409 for a paid
    purchase, a stale revision, or a grant that no longer counts.
    """
    withdrawn = await topups.withdraw_grant(purchase_id, payload, actor=staff.user)
    return GrantWithdrawalResult.of(withdrawn)
