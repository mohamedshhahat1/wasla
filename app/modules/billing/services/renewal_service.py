"""What a subscription becomes when its term, or its usage cycle, has ended.

`BillingWorker` finds the rows whose moment has come and holds each one under a
claim in a transaction of its own. What that moment means is decided here, on
the worker's session: which version and price the next term runs on, what it is
billed at, the invoice that bills it in advance (BILL-03), and who is told when
a trial ends.

The arithmetic of the roll itself is `roll_over`, a pure function over a row.
Nothing here ends a transaction.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import AuditAction, AuditActorKind, AuditTrail
from app.modules.billing.entitlements.plan_catalog import PlanCatalog
from app.modules.billing.models.billing import (
    PlanPrice,
    PlanVersion,
    ScheduledChangeSource,
    Subscription,
    SubscriptionStatus,
)
from app.modules.billing.repositories.billing_repository import (
    PlanRepository,
    PlanVersionMigrationRepository,
)
from app.modules.billing.rules.billing_calendar import current_usage_period
from app.modules.billing.rules.capacity_reduction import CapacityReductionCause
from app.modules.billing.services.capacity_notices import reductions_for
from app.modules.billing.services.invoice_service import InvoiceService
from app.modules.billing.services.settlement_service import InvoiceSettlement
from app.modules.billing.services.subscription_service import roll_over
from app.modules.notifications.public import EmailTemplate
from app.modules.workspaces.public import OwnerNotices, find_workspace
from app.shared.config.settings import Settings
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import record_billing_renewal

logger = get_logger(__name__)


class Renewals:
    """Advances claimed subscriptions on the caller's session."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    async def advance(self, subscription: Subscription, *, now: datetime) -> bool:
        """Roll over or expire one claimed subscription whose term has ended.

        False when nothing was done because its plan is missing.
        """
        catalog = PlanCatalog(self._session)
        current = await catalog.pinned_version(subscription, at=now)
        current_price = (
            await catalog.pinned_price(subscription, version=current)
            if current is not None
            else None
        )
        if current is None:
            # RESTRICT on the foreign keys makes this unreachable, and it is
            # logged rather than crashed on: one impossible row must not
            # strand every other workspace's renewal behind it.
            logger.warning(
                "billing.plan_missing_for_subscription",
                extra={"subscription_id": str(subscription.id)},
            )
            return False

        previous = subscription.status
        ended_start = subscription.current_period_start
        # Read before the change is applied, which clears it.
        change_source = subscription.scheduled_change_source
        switch_now, bill_at = await self._next_terms(
            subscription, current=current, current_price=current_price
        )
        # The term that opens is as long as the price it is billed at: a
        # yearly renewal opens a year even while its version is adopted
        # only once paid.
        billed = bill_at or switch_now or (current, current_price)
        await roll_over(
            subscription,
            plan=current,
            price=current_price,
            now=now,
            next_version=switch_now[0] if switch_now is not None else None,
            next_price=switch_now[1] if switch_now is not None else None,
            term_price=billed[1],
        )
        if not subscription.is_terminal:
            if switch_now is not None:
                self._record_applied_change(
                    subscription, version=switch_now[0], price=switch_now[1]
                )
                # A change that takes capacity or channel types away is a
                # capacity boundary (ENT-14): fit, apply the owner's
                # pre-selection, or open the grace.
                await reductions_for(
                    self._session, self._settings, tenant_id=subscription.tenant_id
                ).boundary(
                    cause=(
                        CapacityReductionCause.DOWNGRADE
                        if change_source is ScheduledChangeSource.DOWNGRADE
                        else CapacityReductionCause.MIGRATION
                    ),
                    now=now,
                )
            # Billed *after* the roll and for the term that has just
            # opened: advance billing (BILL-03). The bounds now describe the
            # new term, and the terms are the version and price it is
            # billed at: a pending migration's target, else a change just
            # applied, else unchanged.
            await self._invoice(
                subscription=subscription,
                version=billed[0],
                price=billed[1],
                now=now,
                usage_since=ended_start,
            )
        if (
            previous is SubscriptionStatus.TRIALING
            and subscription.status is SubscriptionStatus.EXPIRED
        ):
            # The one transition nobody chose, so the owners are the last to
            # know unless they are told. Queued on this transaction, so the
            # notice and the expiry commit together (ADR-042). Only a
            # *priced* trial can expire now: a free plan never does.
            await self._notify_trial_expired(subscription)
        logger.info(
            "billing.subscription_advanced",
            extra={
                "event": "billing.subscription_advanced",
                "tenant_id": str(subscription.tenant_id),
                "from_status": previous.value,
                "status": subscription.status.value,
            },
        )
        return True

    async def _next_terms(
        self,
        subscription: Subscription,
        *,
        current: PlanVersion,
        current_price: PlanPrice | None,
    ) -> tuple[
        tuple[PlanVersion, PlanPrice | None] | None,
        tuple[PlanVersion, PlanPrice | None] | None,
    ]:
        """What the opening term runs on, and what it is billed at.

        Returns `(switch_now, bill_at)`: the version and price the subscription
        moves to at the boundary, if any, and the version and price the renewal
        invoice charges, if different from the current ones. Three sources, one
        of them at most:

        - **A change the customer scheduled** - a lower tier, or a shorter
          term such as yearly to monthly - or an operator change that bills no
          more: applied at the boundary, at the exact price pinned when it was
          scheduled (ADR-116). A price retired since is still honoured; what
          was agreed does not change under the customer.
        - **A migration**, or an operator change that bills more: *billed* at
          the boundary and adopted only when that renewal is paid
          (`InvoiceSettlement.adopt_renewal_version`). Entitlements never move
          ahead of the money behind them (spec: scheduled version migration).
        - **A cohort migration** out of the current version that nobody has
          scheduled on this row individually: treated exactly as the above,
          at the target version's price on the *same term* the subscriber
          holds. A target that does not sell that term leaves the subscriber
          where they are and says so - a monthly subscriber is never silently
          moved to a yearly bill.
        """
        catalog = PlanCatalog(self._session)
        target: PlanVersion | None = None
        target_price: PlanPrice | None = None
        source = subscription.scheduled_change_source
        if subscription.scheduled_plan_version_id is not None:
            target = await catalog.get_version(subscription.scheduled_plan_version_id)
            target_price = await catalog.get_price(subscription.scheduled_plan_price_id)
        if target is None:
            migration = await PlanVersionMigrationRepository(self._session).live_from(current.id)
            if migration is not None:
                target = await catalog.get_version(migration.to_version_id)
                source = ScheduledChangeSource.MIGRATION
                if target is not None and not target.is_free:
                    target_price = (
                        await catalog.price_for_term(
                            target,
                            interval=current_price.billing_interval,
                            interval_count=current_price.interval_count,
                        )
                        if current_price is not None
                        else await catalog.default_price(target)
                    )
                    if target_price is None:
                        logger.warning(
                            "billing.migration_term_unavailable",
                            extra={
                                "event": "billing.migration_term_unavailable",
                                "tenant_id": str(subscription.tenant_id),
                                "subscription_id": str(subscription.id),
                                "to_version_id": str(target.id),
                            },
                        )
                        return None, None
        if target is None or (
            target.id == current.id
            and (target_price.id if target_price else None)
            == (current_price.id if current_price else None)
        ):
            return None, None
        billed = target_price.amount if target_price is not None else Decimal("0.00")
        held = current_price.amount if current_price is not None else Decimal("0.00")
        if source is ScheduledChangeSource.DOWNGRADE or (
            source is ScheduledChangeSource.OPERATOR and billed <= held
        ):
            return (target, target_price), None
        return None, (target, target_price)

    def _record_applied_change(
        self,
        subscription: Subscription,
        *,
        version: PlanVersion,
        price: PlanPrice | None,
    ) -> None:
        """The audit row for a scheduled change taking effect at the boundary."""
        subscription.clear_scheduled_change()
        AuditTrail(self._session, tenant_id=subscription.tenant_id).record(
            AuditAction.SUBSCRIPTION_PLAN_CHANGED,
            actor=None,
            actor_kind=AuditActorKind.SYSTEM,
            target_type="subscription",
            target_id=subscription.id,
            meta={
                "to_version_id": str(version.id),
                "to_price_id": str(price.id) if price is not None else None,
                "billing_interval": price.billing_interval.value if price is not None else None,
                "reason": "scheduled_change_applied",
                "effective_at": subscription.current_period_start.isoformat(),
            },
        )

    async def _invoice(
        self,
        *,
        subscription: Subscription,
        version: PlanVersion,
        price: PlanPrice | None,
        now: datetime,
        usage_since: datetime | None = None,
    ) -> None:
        """Bill the period that has just opened, in advance.

        A trial is not invoiced. Nobody agreed to pay for it.

        A free renewal is issued already paid - "you were on Starter and used
        this much" is still worth a record - and, being paid, it lets the
        subscription adopt the version it was issued for at once.

        Failures are contained. An invoice that could not be issued is worth a
        loud log and a retry on the next sweep; letting it escape would stop the
        subscription rolling over at all.
        """
        if subscription.status is SubscriptionStatus.TRIALING:
            return

        plan_code = await self._plan_code(version)
        service = InvoiceService(self._session, tenant_id=subscription.tenant_id)
        try:
            async with self._session.begin_nested():
                invoice, created = await service.issue_for_period(
                    subscription=subscription,
                    plan=version,
                    price=price,
                    plan_code=plan_code,
                    period_start=subscription.current_period_start,
                    period_end=subscription.current_period_end,
                    now=now,
                    usage_since=usage_since,
                )
                if created and invoice.status.value == "paid":
                    await InvoiceSettlement(
                        self._session, tenant_id=subscription.tenant_id
                    ).adopt_renewal_version(invoice, subscription=subscription, now=now)
        except Exception:
            logger.exception(
                "billing.invoice_failed",
                extra={"subscription_id": str(subscription.id)},
            )
            return
        if created:
            await record_billing_renewal("invoiced")

        if created:
            # Keyed to the invoice row, so a sweep that runs twice over the
            # same period notifies once. No payment link: the template says so
            # and means it, because a bill with a link in it is the shape every
            # invoice-phishing email takes.
            await OwnerNotices(self._session, self._settings).enqueue(
                tenant_id=subscription.tenant_id,
                template=EmailTemplate.INVOICE_ISSUED,
                idempotency_prefix=f"invoice-issued:{invoice.id}",
                context={
                    # Numeric(12, 2) already, so it is formatted rather than
                    # scaled: money is never divided on its way into a notice.
                    "amount_due": f"{invoice.amount_due:.2f}",
                    "currency": invoice.currency,
                    "period_start": invoice.period_start.date().isoformat(),
                    "period_end": invoice.period_end.date().isoformat(),
                },
            )
            logger.info(
                "billing.invoice_issued_by_sweep",
                extra={
                    "event": "billing.invoice_issued_by_sweep",
                    "tenant_id": str(subscription.tenant_id),
                    "invoice_id": str(invoice.id),
                },
            )

    async def _plan_code(self, version: PlanVersion) -> str:
        plan = await PlanRepository(self._session).get_by_id(version.plan_id)
        return plan.code if plan is not None else "unknown"

    async def _notify_trial_expired(
        self,
        subscription: Subscription,
    ) -> None:
        """Tell a workspace's owners that its trial has ended.

        Keyed to the subscription rather than the moment: a trial expires
        once, so a sweep replayed against the same row must not send twice.
        """
        tenant = await find_workspace(self._session, subscription.tenant_id)
        await OwnerNotices(self._session, self._settings).enqueue(
            tenant_id=subscription.tenant_id,
            template=EmailTemplate.TRIAL_EXPIRED,
            idempotency_prefix=f"trial-expired:{subscription.id}",
            context={"workspace_name": tenant.name if tenant is not None else "your workspace"},
        )


def advance_usage_cycle(subscription: Subscription, *, now: datetime) -> bool:
    """Move one claimed subscription's usage cycle to the one the clock is in.

    The new cycle is computed directly from the anchor (`current_usage_period`),
    so a worker that was down for three months lands on the right one in a single
    write.

    **Nothing about money happens here**: no invoice, no payment attempt, no
    change to the billing term. The usage counters need no reset - they are sums
    over `usage_events` inside the cycle - so moving the window is the whole of
    it. Usage top-ups bought for the old cycle expire at its end by their own
    clock.
    """
    before = subscription.usage_period_start, subscription.usage_period_end
    opened = current_usage_period(subscription, now)
    if opened == before:  # pragma: no cover - the claim says it is due
        return False
    subscription.usage_period_start, subscription.usage_period_end = opened
    logger.info(
        "billing.usage_period_advanced",
        extra={
            "event": "billing.usage_period_advanced",
            "tenant_id": str(subscription.tenant_id),
            "subscription_id": str(subscription.id),
            "usage_period_start": opened[0].isoformat(),
            "usage_period_end": opened[1].isoformat(),
            "billing_period_end": subscription.current_period_end.isoformat(),
        },
    )
    return True


__all__ = ["Renewals", "advance_usage_cycle"]
