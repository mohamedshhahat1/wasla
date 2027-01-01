"""What an unpaid renewal does to the workspace that owes it (ADR-061).

Two steps, each with its audit row and its notice: a workspace is marked behind,
which still serves it, and later suspended. `BillingWorker` decides which invoice
has waited long enough and claims it with its subscription; the step itself is
taken here, on the worker's session, so it commits with the message about it.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import AuditAction, AuditActorKind, AuditTrail
from app.modules.billing import ports
from app.modules.billing.models.billing import Subscription, SubscriptionStatus
from app.modules.billing.models.invoice import Invoice
from app.modules.notifications.public import EmailTemplate
from app.modules.workspaces.public import OwnerNotices, find_workspace
from app.shared.config.settings import Settings
from app.shared.observability.logging import get_logger

logger = get_logger(__name__)


class Dunning:
    """Moves one claimed, overdue subscription on."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings

    async def move_on(
        self,
        invoice: Invoice,
        subscription: Subscription,
        *,
        become: SubscriptionStatus,
        unpaid_days: int,
    ) -> None:
        """One transition, its audit row and its notice, staged together.

        The status, the audit row and the outbox row commit together or not at
        all (ADR-042), so nobody is suspended without the message saying so.
        `unpaid_days` is the threshold the invoice has passed.
        """
        subscription.status = become
        if become is SubscriptionStatus.SUSPENDED:
            # `ended_at` is deliberately left alone. It records a
            # subscription that finished, and this one has not: it is
            # waiting for a payment that lifts it
            # (`InvoiceSettlement.settle`).
            action = AuditAction.SUBSCRIPTION_SUSPENDED
            template = EmailTemplate.SUBSCRIPTION_SUSPENDED
            prefix = f"subscription-suspended:{invoice.id}"
            meta: dict[str, object] = {
                "invoice_id": str(invoice.id),
                "outstanding": str(invoice.outstanding),
                "currency": invoice.currency,
                "unpaid_days": unpaid_days,
            }
            tenant = await find_workspace(self._session, subscription.tenant_id)
            # Service is withheld pending payment (ADR-061), and that
            # includes broadcasting to the workspace's customers (CMQ-11):
            # its live campaigns are paused in this transaction, with the
            # reason. Settling the invoice does not resume them - an admin
            # reschedules. `past_due`, the grace, leaves them sending.
            await ports.pause_campaigns()(self._session, subscription.tenant_id)
            context = {
                "workspace_name": tenant.name if tenant is not None else "your workspace",
                "amount_due": f"{invoice.outstanding:.2f}",
                "currency": invoice.currency,
            }
        else:
            action = AuditAction.SUBSCRIPTION_PAST_DUE
            # The same template as the bill itself: a past-due notice is
            # that bill again, said louder.
            template = EmailTemplate.INVOICE_ISSUED
            prefix = f"invoice-overdue:{invoice.id}"
            meta = {
                "invoice_id": str(invoice.id),
                "outstanding": str(invoice.outstanding),
                "currency": invoice.currency,
            }
            context = {
                "amount_due": f"{invoice.outstanding:.2f}",
                "currency": invoice.currency,
                "period_start": invoice.period_start.date().isoformat(),
                "period_end": invoice.period_end.date().isoformat(),
            }

        AuditTrail(self._session, tenant_id=subscription.tenant_id).record(
            action,
            actor=None,
            actor_kind=AuditActorKind.SYSTEM,
            target_type="subscription",
            target_id=subscription.id,
            meta=meta,
        )
        # Keyed to the invoice, so a workspace that stays behind is told
        # once about this bill rather than once every sweep.
        await OwnerNotices(self._session, self._settings).enqueue(
            tenant_id=subscription.tenant_id,
            template=template,
            idempotency_prefix=prefix,
            context=context,
        )
        logger.warning(
            (
                "billing.subscription_suspended"
                if become is SubscriptionStatus.SUSPENDED
                else "billing.subscription_past_due"
            ),
            extra={
                "event": (
                    "billing.subscription_suspended"
                    if become is SubscriptionStatus.SUSPENDED
                    else "billing.subscription_past_due"
                ),
                "tenant_id": str(subscription.tenant_id),
                "invoice_id": str(invoice.id),
                "outstanding": str(invoice.outstanding),
            },
        )


__all__ = ["Dunning"]
