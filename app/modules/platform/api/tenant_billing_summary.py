"""Assembling one company's billing summary for platform staff (ADR-113).

Reads only. Every figure comes from the service that owns it - the entitlement
breakdown from `EntitlementService`, the pinned terms from `PlanCatalog` - so
the summary cannot disagree with what the workspace is actually held to.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLog
from app.modules.billing.admin.topup_admin import TopupAdmin
from app.modules.billing.entitlements.entitlement_service import EntitlementService
from app.modules.billing.entitlements.plan_catalog import PlanCatalog
from app.modules.billing.models.billing import TOPUP_LIMITS, LimitKey, Plan, PlanPrice, PlanVersion
from app.modules.billing.models.billing_incident import BillingIncident, BillingIncidentStatus
from app.modules.billing.models.invoice import Invoice, Payment
from app.modules.billing.repositories.billing_repository import SubscriptionRepository
from app.modules.billing.repositories.topup_repository import TopupPurchaseRepository
from app.modules.billing.rules.billing_calendar import current_usage_period
from app.modules.billing.schemas.billing import entitlement_reads
from app.modules.billing.schemas.platform_billing import (
    IncidentRead,
    PlanVersionRead,
    PlatformInvoiceRead,
    PlatformPaymentRead,
    PlatformSubscriptionRead,
    TimelineEntry,
)
from app.modules.channels.capacity.reduction import ChannelCapacityReductions
from app.modules.channels.schemas.channel_capacity import CapacityReductionRead
from app.modules.platform.schemas.billing_summary import (
    SUMMARY_RECENT,
    SUMMARY_TIMELINE,
    PlatformTenantBillingSummary,
    SummaryPlan,
    SummaryScheduledChange,
    SummaryTenant,
)
from app.modules.workspaces.models.tenant import Tenant
from app.shared.config.settings import Settings
from app.shared.exceptions import NotFoundError

#: The entitlements a billing page shows, in the order it shows them.
SUMMARY_KEYS: tuple[LimitKey, ...] = tuple(key for key in LimitKey if key in TOPUP_LIMITS)

# Audit targets that belong on a company's billing timeline.
_TIMELINE_TARGETS = ("subscription", "invoice", "payment", "topup_purchase", "plan")


class TenantBillingSummaryBuilder:
    """The platform's one-request view of a company's billing."""

    def __init__(self, session: AsyncSession, *, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    async def build(
        self, tenant_id: uuid.UUID, *, now: datetime | None = None
    ) -> PlatformTenantBillingSummary:
        moment = now if now is not None else datetime.now(UTC)
        tenant = await self._session.get(Tenant, tenant_id)
        if tenant is None:
            raise NotFoundError("No such workspace.")
        subscription = await SubscriptionRepository(self._session, tenant_id=tenant.id).get()
        catalog = PlanCatalog(self._session)

        plan: Plan | None = None
        version: PlanVersion | None = None
        price: PlanPrice | None = None
        subscription_read: PlatformSubscriptionRead | None = None
        scheduled: SummaryScheduledChange | None = None
        if subscription is not None:
            plan = await self._session.get(Plan, subscription.plan_id)
            version = await catalog.pinned_version(subscription)
            price = (
                await catalog.pinned_price(subscription, version=version)
                if version is not None
                else None
            )
            subscription_read = PlatformSubscriptionRead.build(
                subscription,
                plan_code=plan.code if plan is not None else None,
                version=version.version if version is not None else None,
                price=price,
            )
            # The cycle in force now, which the sweep may not have recorded.
            usage = current_usage_period(subscription, moment)
            subscription_read.usage_period_start, subscription_read.usage_period_end = usage
            if subscription.scheduled_plan_version_id is not None:
                target = await catalog.get_version(subscription.scheduled_plan_version_id)
                target_price = await catalog.get_price(subscription.scheduled_plan_price_id)
                target_plan = (
                    await self._session.get(Plan, target.plan_id) if target is not None else None
                )
                scheduled = SummaryScheduledChange(
                    plan_version_id=subscription.scheduled_plan_version_id,
                    plan_price_id=subscription.scheduled_plan_price_id,
                    plan_code=target_plan.code if target_plan is not None else None,
                    version=target.version if target is not None else None,
                    price=(
                        f"{target_price.amount:.2f}"
                        if target_price is not None
                        else ("0.00" if target is not None else None)
                    ),
                    billing_interval=(
                        target_price.billing_interval if target_price is not None else None
                    ),
                    source=subscription.scheduled_change_source,
                    effective_at=subscription.current_period_end,
                )

        entitlements = EntitlementService(
            self._session,
            tenant_id=tenant.id,
            default_plan_code=self._settings.default_plan_code,
            clock=lambda: moment,
        )
        breakdown = await entitlement_reads(entitlements, SUMMARY_KEYS)
        reduction = await ChannelCapacityReductions(
            self._session,
            tenant_id=tenant.id,
            default_plan_code=self._settings.default_plan_code,
            clock=lambda: moment,
        ).latest()
        admin = TopupAdmin(self._session, settings=self._settings)
        active = await TopupPurchaseRepository(self._session, tenant_id=tenant.id).active(at=moment)

        renews = (
            subscription is not None
            and subscription.is_serving
            and not subscription.cancel_at_period_end
        )
        return PlatformTenantBillingSummary(
            tenant=SummaryTenant(
                id=tenant.id, name=tenant.name, slug=tenant.slug, status=tenant.status
            ),
            subscription=subscription_read,
            plan=(
                SummaryPlan(
                    id=plan.id,
                    code=plan.code,
                    name=plan.name,
                    scope=plan.scope,
                    is_custom=plan.is_custom,
                    is_active=plan.is_active,
                )
                if plan is not None
                else None
            ),
            plan_version=(
                PlanVersionRead.from_model(
                    version, prices=await catalog.prices(version, active_only=False)
                )
                if version is not None
                else None
            ),
            custom_plan=plan is not None and plan.is_custom,
            plan_price_id=price.id if price is not None else None,
            billing_interval=price.billing_interval if price is not None else None,
            price=(
                f"{price.amount:.2f}"
                if price is not None
                else ("0.00" if version is not None else None)
            ),
            currency=version.currency if version is not None else None,
            current_period_start=subscription.current_period_start if subscription else None,
            current_period_end=subscription.current_period_end if subscription else None,
            usage_period_start=(
                subscription_read.usage_period_start if subscription_read is not None else None
            ),
            usage_period_end=(
                subscription_read.usage_period_end if subscription_read is not None else None
            ),
            next_renewal_at=(
                subscription.current_period_end if renews and subscription is not None else None
            ),
            scheduled_change=scheduled,
            entitlements=breakdown,
            channel_capacity_reduction=(
                CapacityReductionRead.from_model(reduction) if reduction is not None else None
            ),
            active_topups=[await admin.read_purchase(row) for row in active],
            recent_invoices=[
                PlatformInvoiceRead.from_model(row)
                for row in (
                    await self._session.scalars(
                        select(Invoice)
                        .where(Invoice.tenant_id == tenant.id)
                        .order_by(Invoice.created_at.desc(), Invoice.id)
                        .limit(SUMMARY_RECENT)
                    )
                ).all()
            ],
            recent_payments=[
                PlatformPaymentRead.from_model(row)
                for row in (
                    await self._session.scalars(
                        select(Payment)
                        .where(Payment.tenant_id == tenant.id)
                        .order_by(Payment.created_at.desc(), Payment.id)
                        .limit(SUMMARY_RECENT)
                    )
                ).all()
            ],
            open_incidents=[
                IncidentRead.from_model(row)
                for row in (
                    await self._session.scalars(
                        select(BillingIncident)
                        .where(BillingIncident.tenant_id == tenant.id)
                        .where(BillingIncident.status == BillingIncidentStatus.OPEN)
                        .order_by(BillingIncident.created_at.desc(), BillingIncident.id.desc())
                        .limit(SUMMARY_RECENT)
                    )
                ).all()
            ],
            timeline=[
                TimelineEntry(
                    occurred_at=row.occurred_at,
                    kind="audit",
                    action=row.action.value,
                    actor=row.actor_label,
                    target_id=row.target_id,
                    detail=row.meta,
                )
                for row in (
                    await self._session.scalars(
                        select(AuditLog)
                        .where(AuditLog.tenant_id == tenant.id)
                        .where(AuditLog.target_type.in_(_TIMELINE_TARGETS))
                        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
                        .limit(SUMMARY_TIMELINE)
                    )
                ).all()
            ],
        )


__all__ = ["SUMMARY_KEYS", "TenantBillingSummaryBuilder"]
