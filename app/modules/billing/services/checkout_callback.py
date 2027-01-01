"""Applying the callback that answers a hosted checkout.

The page itself is opened by `checkout_start`. A payment is only settled by a
callback whose signature checked out: a customer returning to the site with
`?success=true` changes nothing, and there is deliberately no endpoint that
would let it.

**A callback is bound, not merely signed** (BILL-11). The event must name the
Paymob order this system recorded when it created the intention - `order.id`,
which Paymob signs - and must have run on one of this deployment's integrations
in this deployment's mode. `merchant_order_id`, which Paymob does not sign, is
only a cross-check.

**One payment page, several transactions** (BILL-07). A customer whose card is
declined can try again on the same page; that is another transaction on the
same order. A decline is recorded as history and the payment stays pending, so
a later success on the same order settles it.

Settlement itself - what paying an invoice grants - lives in
`app.modules.billing.services.settlement_service`, shared with reconciliation and with manual
payments so the three cannot disagree (BILL-10, BILL-20).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import AuditAction, AuditActorKind, AuditTrail
from app.modules.billing.models.billing_incident import BillingIncidentKind
from app.modules.billing.models.invoice import (
    CollectionState,
    Invoice,
    InvoicePurpose,
    InvoiceStatus,
    Payment,
    PaymentStatus,
    invoice_may_move,
    payment_may_move,
)
from app.modules.billing.models.payment_event import MAX_DETAIL_LENGTH, PaymentEvent
from app.modules.billing.providers.checkout import (
    CallbackEvent,
    CheckoutProvider,
    EventKind,
)
from app.modules.billing.repositories.billing_repository import (
    PlanRepository,
    SubscriptionRepository,
)
from app.modules.billing.repositories.invoice_repository import InvoiceRepository, PaymentRepository
from app.modules.billing.repositories.topup_repository import TopupPurchaseRepository
from app.modules.billing.services.billing_incident_service import raise_incident
from app.modules.billing.services.settlement_service import (
    APPLIED,
    DECLINED,
    DUPLICATE,
    MISMATCHED,
    NO_CHANGE,
    REFUSED,
    UNMATCHED,
    InvoiceSettlement,
    record_provider_outcome,
)
from app.modules.billing.services.subscription_service import SubscriptionService
from app.modules.billing.services.topup_ledger import TopupLedger
from app.shared.exceptions import (
    WaslaError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import (
    record_billing_callback,
    record_billing_checkout,
    record_billing_payment,
    record_billing_refund,
    record_topup_purchase,
)

logger = get_logger(__name__)


class CheckoutCallback:
    """Applies verified provider events to one workspace's payments."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        provider: CheckoutProvider | None = None,
        default_plan_code: str | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._provider = provider
        # Where a workspace lands when a settlement is reversed (ADR-096).
        # `None` is a real state - a reversal that needs a plan to fall back to
        # and has none logs and leaves the subscription alone.
        self._default_plan_code = default_plan_code
        self._invoices = InvoiceRepository(session, tenant_id=tenant_id)
        self._payments = PaymentRepository(session, tenant_id=tenant_id)
        self._plans = PlanRepository(session)
        self._subscriptions = SubscriptionRepository(session, tenant_id=tenant_id)
        self._audit = AuditTrail(session)
        self._settlement = InvoiceSettlement(
            session,
            tenant_id=tenant_id,
            provider_name=provider.name if provider is not None else None,
        )

    async def apply(self, event: CallbackEvent, *, now: datetime | None = None) -> str:
        """Apply one verified callback, exactly once, and say what it did.

        The caller has already authenticated the event; everything here is
        about whether it may be *believed*:

        1. **It must be new.** The `payment_events` insert is the claim.
        2. **It must name a payment we issued**, by the order we recorded.
        3. **That payment must belong to this workspace.**
        4. **It must be bound to us**: our order, our integration, our mode.
        5. **The figures must match what we asked for.**
        6. **The move it asks for must be legal.**
        """
        moment = now if now is not None else datetime.now(UTC)
        payment, retargeted = await self._matching_payment(event)
        if payment is not None and not retargeted:
            # Before the claim and before anything is written: the payment,
            # its invoice and the subscription, in the one settlement order
            # (DB-001, DB-003). A second callback for the same payment - or a
            # callback racing a manual payment or a reconciliation on the same
            # invoice - waits here, then decides on what the first committed.
            await self._settlement.lock(invoice_id=payment.invoice_id, payment_id=payment.id)

        record = await self._claim(event, payment=payment, now=moment)
        if record is None:
            await record_billing_callback(DUPLICATE)
            return DUPLICATE

        outcome: str
        detail: str | None
        if retargeted:
            outcome, detail = MISMATCHED, "The unsigned reference disagrees with the signed order."
        else:
            outcome, detail = await self._decide(event, payment=payment, now=moment)
        if outcome == MISMATCHED and payment is not None:
            await raise_incident(
                self._session,
                kind=BillingIncidentKind.MISMATCHED_CALLBACK,
                dedupe_key=event.event_id,
                tenant_id=self._tenant_id,
                payment_id=payment.id,
                invoice_id=payment.invoice_id,
                provider=self._provider_name(),
                provider_transaction_id=event.provider_transaction_id,
                amount=event.amount,
                currency=event.currency or None,
                detail=detail,
                now=moment,
            )
            await self._count_topup_mismatch(payment)
        record.outcome = outcome
        record.detail = detail[:MAX_DETAIL_LENGTH] if detail else None
        record.processed_at = moment
        await self._session.flush()

        logger.info(
            "billing.callback_processed",
            extra={
                "event": "billing.callback_processed",
                "tenant_id": str(self._tenant_id),
                "provider_event_id": event.event_id,
                "event_type": event.event_type,
                "payment_id": str(payment.id) if payment else None,
                "outcome": outcome,
                "detail": detail,
            },
        )
        await record_billing_callback(outcome)
        return outcome

    async def _decide(
        self,
        event: CallbackEvent,
        *,
        payment: Payment | None,
        now: datetime,
    ) -> tuple[str, str | None]:
        """What this callback is allowed to change, and what it changed."""
        if payment is None:
            return UNMATCHED, "No payment matches this reference."

        invoice = await self._invoices.get_by_id(payment.invoice_id)
        if invoice is None or invoice.tenant_id != self._tenant_id:
            return UNMATCHED, "The payment's invoice is not this workspace's."

        problem = self._binding_problem(event, payment=payment)
        if problem is not None:
            logger.warning(
                "billing.callback_unbound",
                extra={
                    "event": "billing.callback_unbound",
                    "payment_id": str(payment.id),
                    "reason": problem,
                },
            )
            return MISMATCHED, problem

        if event.currency.upper() != invoice.currency.upper():
            return MISMATCHED, f"Expected {invoice.currency}, was told {event.currency}."

        if event.kind in (EventKind.REFUNDED, EventKind.VOIDED):
            return await self._apply_reversal(event, payment=payment, invoice=invoice, now=now)
        return await self._apply_collection(event, payment=payment, invoice=invoice, now=now)

    def _binding_problem(self, event: CallbackEvent, *, payment: Payment) -> str | None:
        """Why this event cannot be about this payment (BILL-11), or None.

        The order comes first. A payment created before orders were recorded
        (migration 0071) has none to compare with; a *collection* on one is
        refused - the fail-safe answer for a stale page, which an operator can
        reconcile - while a *reversal* of money it already holds is still
        applied, because refusing to record a refund would leave the ledger
        claiming money the customer has been given back.
        """
        reversal = event.kind in (EventKind.REFUNDED, EventKind.VOIDED)
        if payment.provider_order_id is None:
            if not reversal:
                return "This payment predates order binding; reconcile it instead."
        elif event.order_id != payment.provider_order_id:
            return (
                f"The callback is for order {event.order_id}, "
                f"this payment's order is {payment.provider_order_id}."
            )

        # A provider that can bind callbacks says so by implementing
        # `CallbackBindingProvider`; Paymob does. One that cannot (a test
        # double) is bound by the order check above alone.
        check = getattr(self._provider, "callback_binding_problem", None)
        if check is None:
            return None
        problem: str | None = check(event, automatic=payment.is_automatic)
        return problem

    async def _apply_collection(
        self,
        event: CallbackEvent,
        *,
        payment: Payment,
        invoice: Invoice,
        now: datetime,
    ) -> tuple[str, str | None]:
        """A callback reporting what happened to an attempt at collecting."""
        if event.amount != payment.amount:
            logger.warning(
                "billing.callback_amount_mismatch",
                extra={
                    "event": "billing.callback_amount_mismatch",
                    "payment_id": str(payment.id),
                    "expected_amount": str(payment.amount),
                    "reported_amount": str(event.amount),
                },
            )
            payment.failure_reason = "The provider reported a different amount."
            await record_billing_payment("mismatched")
            return MISMATCHED, f"Expected {payment.amount}, was told {event.amount}."

        if (
            event.status is PaymentStatus.FAILED
            and not payment.is_automatic
            and payment.status is PaymentStatus.PENDING
        ):
            # A declined transaction on a hosted page (BILL-07). The customer can
            # try again on the same page - another transaction on the same order
            # - so the logical payment stays pending and the decline is history:
            # the event row keeps it, and `failure_reason` tells the customer.
            payment.failure_reason = event.failure_reason or "The card was declined."
            await record_billing_payment("declined")
            await record_billing_checkout("failed")
            return DECLINED, "Transaction declined; the payment page can still be paid."

        if event.status is payment.status:
            if (
                payment.status is PaymentStatus.SUCCEEDED
                and event.provider_transaction_id
                and payment.provider_reference
                and event.provider_transaction_id != payment.provider_reference
            ):
                # A *second* successful transaction on an order that was already
                # paid: the customer was charged twice for one page (BILL-15).
                await raise_incident(
                    self._session,
                    kind=(
                        BillingIncidentKind.TOPUP_DUPLICATE_PAYMENT
                        if invoice.purpose is InvoicePurpose.TOPUP
                        else BillingIncidentKind.DUPLICATE_PAYMENT
                    ),
                    dedupe_key=f"{payment.id}:{event.provider_transaction_id}",
                    tenant_id=self._tenant_id,
                    payment_id=payment.id,
                    invoice_id=invoice.id,
                    provider=self._provider_name(),
                    provider_transaction_id=event.provider_transaction_id,
                    amount=event.amount,
                    currency=event.currency,
                    detail="A second successful transaction on an order already paid.",
                    now=now,
                )
                await record_billing_payment("duplicate")
                return REFUSED, "A second success on an order that was already paid."
            return NO_CHANGE, f"Already {payment.status.value}."
        if not payment_may_move(payment.status, event.status):
            logger.warning(
                "billing.callback_illegal_transition",
                extra={
                    "event": "billing.callback_illegal_transition",
                    "payment_id": str(payment.id),
                    "from_status": payment.status.value,
                    "to_status": event.status.value,
                },
            )
            return REFUSED, f"{payment.status.value} cannot become {event.status.value}."

        record_provider_outcome(payment, event, now=now)
        if payment.is_unresolved_collection:
            # An automatic attempt has just learned its outcome, so the invoice
            # behind it stops being blocked. Written here because *this* is
            # where the answer arrives - the charge request only ever asked
            # (ADR-088).
            payment.collection_state = CollectionState.SETTLED

        if not event.succeeded:
            await record_billing_payment("failed")
            return APPLIED, f"Payment {event.status.value}."
        await record_billing_payment("succeeded")
        outcome, detail = await self._settlement.settle(invoice, payment=payment, now=now)
        if outcome == APPLIED and invoice.purpose in (
            InvoicePurpose.CHECKOUT,
            InvoicePurpose.TOPUP,
        ):
            await record_billing_checkout("settled")
        elif outcome == REFUSED:
            await record_billing_payment("refused")
        return outcome, detail

    async def _apply_reversal(
        self,
        event: CallbackEvent,
        *,
        payment: Payment,
        invoice: Invoice,
        now: datetime,
    ) -> tuple[str, str | None]:
        """A callback reporting that money we collected has gone back.

        Arrives whether or not this system asked for it: a refund issued from
        the provider's dashboard and one an operator approved here produce the
        same notification, and both must land in the same place.

        Three shapes, and the difference is who decided (BILL-13):

        - **An operator's partial refund** is a goodwill credit. The invoice
          stays paid, the customer keeps the period, and nobody is billed for
          the difference.
        - **A full refund**, however it was asked for, empties the invoice; the
          plan it bought is withdrawn if nothing else pays for it (ADR-096),
          and an operator's full refund voids the invoice as well, so no sweep
          ever tries to collect money that was deliberately given back.
        - **An unrequested partial reversal** - a chargeback, a dashboard
          refund - leaves a genuine debt: the invoice reopens and is dunned.

        **The provider's figure is a running total** (PAY-E2E-01). Paymob
        reports every refund of a transaction on that transaction, with
        `refunded_amount_cents` the cumulative amount returned so far, and
        allows several partial refunds. So the money this event moves is the
        *difference* from what is already recorded: 30 then 99 returns 30 and
        then 69. The same total again is a replay; a smaller total arriving
        late is stale provider state and the higher total stands - the
        database refuses `refunded_amount` going down in any case. A refund
        callback, an inquiry that found a refund and a transaction read all
        arrive here, so there is one place that turns provider reversal
        evidence into accounting.
        """
        if event.reversal_child:
            # The refund transaction itself (PAY-E2E-03): its amount is one
            # refund, not a total, and the parent's cumulative notification is
            # what moves the ledger. Recorded, never applied.
            return NO_CHANGE, (
                f"Refund transaction {event.provider_transaction_id} of "
                f"{event.parent_transaction_id}; the parent's running total is applied."
            )
        refunded = event.refunded_amount if event.refunded_amount else event.amount
        if refunded <= 0 or refunded > payment.amount:
            return MISMATCHED, f"Refund of {refunded} against a payment of {payment.amount}."
        reversed_transaction = self._reversed_transaction(event, payment=payment)
        if reversed_transaction is not None:
            return MISMATCHED, reversed_transaction
        if payment.status is PaymentStatus.PENDING:
            return await self._reversed_before_settlement(
                event, payment=payment, invoice=invoice, refunded=refunded, now=now
            )
        if payment.status not in (PaymentStatus.SUCCEEDED, PaymentStatus.REFUNDED):
            return REFUSED, f"{payment.status.value} was never collected."
        if refunded == payment.refunded_amount:
            return NO_CHANGE, f"Already refunded {payment.refunded_amount}."
        if refunded < payment.refunded_amount:
            logger.info(
                "billing.refund_state_stale",
                extra={
                    "event": "billing.refund_state_stale",
                    "tenant_id": str(self._tenant_id),
                    "payment_id": str(payment.id),
                    "reported_total": str(refunded),
                    "recorded_total": str(payment.refunded_amount),
                },
            )
            return NO_CHANGE, (
                f"Stale provider callback: a refunded total of {refunded} arrived after "
                f"{payment.refunded_amount} was recorded; the higher total stands."
            )

        requested = payment.refund_requested_amount
        operator_requested = requested is not None and refunded <= requested
        returned = refunded - payment.refunded_amount
        payment.refunded_amount = refunded
        payment.refunded_at = now
        if requested is not None and refunded >= requested:
            # The standing request is fulfilled. Cleared so the next request -
            # for what is left - is not refused as a duplicate of this one.
            payment.refund_requested_amount = None
        if refunded >= payment.amount and payment_may_move(payment.status, PaymentStatus.REFUNDED):
            payment.status = PaymentStatus.REFUNDED

        if payment.applied_at is None:
            # Money that was held, never applied: a duplicate payment or one
            # refused at settlement, sitting with its incident for an operator
            # (DB-001). Giving it back returns it to the customer and nothing
            # else - the invoice never counted it, so it must not lose it, and
            # nothing it bought is withdrawn.
            self._audit.record(
                AuditAction.PAYMENT_REFUNDED,
                actor=None,
                actor_kind=AuditActorKind.SYSTEM,
                tenant_id=self._tenant_id,
                target_type="payment",
                target_id=payment.id,
                meta={
                    "amount": str(returned),
                    "refunded_total": str(refunded),
                    "currency": invoice.currency,
                    "kind": event.kind.value,
                    "operator_requested": operator_requested,
                    "provider_reference": event.provider_transaction_id,
                    "held": True,
                },
            )
            await record_billing_refund("confirmed")
            return APPLIED, f"Refunded {returned} of held money; the invoice is unaffected."

        invoice.amount_paid = max(invoice.amount_paid - returned, Decimal("0.00"))
        full = invoice.amount_paid <= 0
        goodwill = operator_requested and not full
        if (
            invoice.status is InvoiceStatus.PAID
            and invoice.amount_paid < invoice.amount_due
            and not goodwill
            and invoice_may_move(invoice.status, InvoiceStatus.OPEN)
        ):
            invoice.status = InvoiceStatus.OPEN
            invoice.paid_at = None

        topup = invoice.purpose is InvoicePurpose.TOPUP
        if invoice.status is InvoiceStatus.OPEN:
            if full:
                await self._withdraw_purchased_plan(invoice, now=now)
                if operator_requested and invoice_may_move(invoice.status, InvoiceStatus.VOID):
                    invoice.status = InvoiceStatus.VOID
                    invoice.voided_at = now
                    invoice.notes = "Refunded in full at the platform's decision."
            elif invoice.issued_at is None and not topup:
                # An unrequested part-reversal is the one shape in which a
                # checkout row becomes a genuine debt, so the dunning clock
                # starts here (ADR-096). Never for a top-up: dunning one could
                # suspend a workspace over an add-on, and an operator decides
                # instead (ADR-113).
                invoice.issued_at = now
        if topup:
            await TopupLedger(self._session, tenant_id=self._tenant_id).invoice_reversed(
                invoice,
                payment=payment,
                full=full,
                operator_requested=operator_requested,
                now=now,
            )

        self._audit.record(
            AuditAction.PAYMENT_REFUNDED,
            actor=None,
            actor_kind=AuditActorKind.SYSTEM,
            tenant_id=self._tenant_id,
            target_type="payment",
            target_id=payment.id,
            meta={
                "amount": str(returned),
                "refunded_total": str(refunded),
                "currency": invoice.currency,
                "kind": event.kind.value,
                "operator_requested": operator_requested,
                "provider_reference": event.provider_transaction_id,
            },
        )
        logger.info(
            "billing.refund_applied",
            extra={
                "event": "billing.refund_applied",
                "tenant_id": str(self._tenant_id),
                "payment_id": str(payment.id),
                "invoice_id": str(invoice.id),
                "amount": str(returned),
            },
        )
        await record_billing_refund("confirmed")
        return APPLIED, f"Refunded {returned}."

    @staticmethod
    def _reversed_transaction(event: CallbackEvent, *, payment: Payment) -> str | None:
        """Why this reversal is of some other transaction than this payment's, or None.

        A reversal is found by its order, and one order can carry more than one
        collection - a page paid twice (BILL-15). Returning the second one must
        not take money off the invoice the first one funded, so the reversed
        transaction has to be the one this payment recorded: the event's own
        id for a reversal reported on the parent, or the parent it names. A
        payment that never recorded one has nothing to compare with.
        """
        recorded = payment.provider_reference
        if not recorded:
            return None
        if recorded in (event.provider_transaction_id, event.parent_transaction_id):
            return None
        return (
            f"The reversal is of transaction {event.provider_transaction_id}, "
            f"this payment collected {recorded}."
        )

    async def _reversed_before_settlement(
        self,
        event: CallbackEvent,
        *,
        payment: Payment,
        invoice: Invoice,
        refunded: Decimal,
        now: datetime,
    ) -> tuple[str, str | None]:
        """Money collected and given back before this system heard it was collected.

        The collection callback was lost and the payment refunded at the
        provider before reconciliation asked (PAY-E2E-03) - or the refund
        notification simply overtook it. The provider's reversal evidence
        proves both halves: the transaction collected `event.amount`, and
        `refunded` of it has gone back.

        Recorded as exactly that and **nothing is settled**: no invoice paid,
        no plan, offer or top-up granted from money that is already on its way
        back. The collection is kept as held money, the same shape as a
        refused settlement (DB-001) - `applied_at` stays NULL - with the
        reversal on it and an incident beside it, open while any of it is
        still held and an operator has to decide, resolved when all of it went
        back. The attempt stops being pending, so reconciliation does not ask
        about it again, and a delayed success callback finds a payment that
        cannot become collected a second time.
        """
        if event.amount != payment.amount:
            return MISMATCHED, (
                f"Expected {payment.amount}, the reversed transaction collected {event.amount}."
            )
        # The provider facts of the collection, written by the one helper that
        # records them; the status is then set from the reversal below.
        record_provider_outcome(payment, event, now=now)
        payment.status = PaymentStatus.SUCCEEDED
        if payment.is_unresolved_collection:
            payment.collection_state = CollectionState.SETTLED
        payment.refunded_amount = refunded
        payment.refunded_at = now
        full = refunded >= payment.amount
        if full:
            payment.status = PaymentStatus.REFUNDED
        requested = payment.refund_requested_amount
        if requested is not None and refunded >= requested:
            payment.refund_requested_amount = None

        await raise_incident(
            self._session,
            kind=BillingIncidentKind.REFUSED_SETTLEMENT,
            dedupe_key=f"{payment.id}:reversed_before_settlement",
            tenant_id=self._tenant_id,
            payment_id=payment.id,
            invoice_id=invoice.id,
            provider=self._provider_name(),
            provider_transaction_id=event.provider_transaction_id,
            amount=payment.amount - refunded,
            currency=invoice.currency,
            detail=(
                f"Collected {payment.amount} and reversed {refunded} at the provider before "
                "the collection was recorded; nothing was settled."
            ),
            resolved=full,
            now=now,
        )
        self._audit.record(
            AuditAction.PAYMENT_REFUNDED,
            actor=None,
            actor_kind=AuditActorKind.SYSTEM,
            tenant_id=self._tenant_id,
            target_type="payment",
            target_id=payment.id,
            meta={
                "amount": str(refunded),
                "refunded_total": str(refunded),
                "currency": invoice.currency,
                "kind": event.kind.value,
                "provider_reference": event.provider_transaction_id,
                "held": True,
                "reversed_before_settlement": True,
            },
        )
        logger.warning(
            "billing.reversed_before_settlement",
            extra={
                "event": "billing.reversed_before_settlement",
                "tenant_id": str(self._tenant_id),
                "payment_id": str(payment.id),
                "invoice_id": str(invoice.id),
                "refunded_total": str(refunded),
            },
        )
        await record_billing_payment("refused")
        return REFUSED, (
            f"Collected and reversed ({refunded}) at the provider before the collection "
            "was recorded; nothing was settled."
        )

    def _provider_name(self) -> str:
        return self._provider.name if self._provider is not None else "unknown"

    async def _count_topup_mismatch(self, payment: Payment) -> None:
        """Count a refused callback against a top-up's entitlement, for its alert."""
        invoice = await self._invoices.get_by_id(payment.invoice_id)
        if invoice is None or invoice.purpose is not InvoicePurpose.TOPUP:
            return
        purchase = await TopupPurchaseRepository(
            self._session, tenant_id=self._tenant_id
        ).lock_for_invoice(invoice.id)
        if purchase is not None:
            await record_topup_purchase(purchase.entitlement_key.value, "callback_mismatched")

    async def _matching_payment(self, event: CallbackEvent) -> tuple[Payment | None, bool]:
        """The payment this callback names, and whether it was re-aimed.

        By the provider's **order** first - the signed identifier, recorded
        when this system created the intention (BILL-11). The unsigned
        `merchant_order_id` must then agree with it; a callback whose signed
        order is ours but whose reference names a different payment has been
        edited, and is reported as re-aimed rather than applied to either.

        A payment created before orders were recorded is found by our own
        reference, and the binding check refuses a collection on it. A
        reversal is also findable by the transaction id recorded when the money
        arrived, because a refund names the transaction it reverses.
        """
        provider = self._provider_name()
        if event.order_id:
            found = await self._payments.get_by_order(provider=provider, order_id=event.order_id)
            if found is not None:
                retargeted = bool(event.reference) and event.reference != str(found.id)
                return found, retargeted

        if event.reference:
            try:
                payment_id = uuid.UUID(event.reference)
            except ValueError:
                payment_id = None
            if payment_id is not None:
                found = await self._payments.get_by_id(payment_id)
                if found is not None:
                    return found, False

        for transaction_id in (event.parent_transaction_id, event.provider_transaction_id):
            if not transaction_id:
                continue
            found = await self._payments.get_by_transaction(
                provider=provider,
                transaction_id=transaction_id,
            )
            if found is not None:
                return found, False
        return None, False

    async def _claim(
        self,
        event: CallbackEvent,
        *,
        payment: Payment | None,
        now: datetime,
    ) -> PaymentEvent | None:
        """Take ownership of this event, or report that somebody already has.

        A savepoint, because a unique violation poisons the transaction it
        happens in and this one has an invoice to settle afterwards.
        """
        record = PaymentEvent(
            provider=self._provider_name(),
            provider_event_id=event.event_id,
            provider_transaction_id=event.provider_transaction_id,
            event_type=event.event_type,
            payment_id=payment.id if payment is not None else None,
            outcome=NO_CHANGE,
            received_at=now,
            processed_at=None,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(record)
                await self._session.flush()
        except IntegrityError:
            logger.info(
                "billing.callback_duplicate",
                extra={
                    "event": "billing.callback_duplicate",
                    "provider_event_id": event.event_id,
                },
            )
            return None
        return record

    async def _withdraw_purchased_plan(self, invoice: Invoice, *, now: datetime) -> None:
        """Take back the plan an invoice bought, now that nothing paid for it.

        The mirror of settlement's grant, reached only when every unit
        collected against the invoice has gone back (ADR-096). A partial
        reversal leaves the plan alone. Four conditions:

        - there is a subscription, and a plan to fall back to;
        - it is not terminal;
        - the workspace is still on the plan this invoice bought;
        - nothing else covers the plan right now.

        Failure is contained: the record that a customer was repaid is the
        part that must never be rolled back.
        """
        if invoice.purpose is InvoicePurpose.TOPUP:
            # A top-up bought no plan, so refunding one withdraws no plan
            # (ADR-113); `TopupLedger.invoice_reversed` decides what happens to
            # the allowance.
            return
        subscription = await self._subscriptions.get()
        if subscription is None or subscription.is_terminal:
            return
        if not self._default_plan_code:
            logger.warning(
                "billing.reversal_without_default_plan",
                extra={
                    "event": "billing.reversal_without_default_plan",
                    "tenant_id": str(self._tenant_id),
                    "invoice_id": str(invoice.id),
                    "plan_code": invoice.plan_code,
                },
            )
            return
        if invoice.plan_code == self._default_plan_code:
            return

        current = await self._plans.get_by_id(subscription.plan_id)
        if current is None or current.code != invoice.plan_code:
            return
        if await self._invoices.has_other_settled_cover(
            invoice_id=invoice.id,
            plan_code=invoice.plan_code,
            at=now,
        ):
            logger.info(
                "billing.reversal_kept_plan",
                extra={
                    "event": "billing.reversal_kept_plan",
                    "tenant_id": str(self._tenant_id),
                    "invoice_id": str(invoice.id),
                    "plan_code": invoice.plan_code,
                },
            )
            return

        try:
            await SubscriptionService(self._session, tenant_id=self._tenant_id).change_plan(
                plan_code=self._default_plan_code,
                now=now,
                self_service=False,
                actor=None,
            )
        except WaslaError:
            logger.exception(
                "billing.plan_withdrawal_failed",
                extra={
                    "event": "billing.plan_withdrawal_failed",
                    "tenant_id": str(self._tenant_id),
                    "invoice_id": str(invoice.id),
                    "plan_code": invoice.plan_code,
                },
            )
            return

        self._audit.record(
            AuditAction.SUBSCRIPTION_PLAN_WITHDRAWN,
            actor=None,
            actor_kind=AuditActorKind.SYSTEM,
            tenant_id=self._tenant_id,
            target_type="subscription",
            target_id=subscription.id,
            target_label=self._default_plan_code,
            meta={
                "invoice_id": str(invoice.id),
                "plan_code": invoice.plan_code,
                "reason": "settlement_reversed",
            },
        )
        logger.info(
            "billing.plan_withdrawn",
            extra={
                "event": "billing.plan_withdrawn",
                "tenant_id": str(self._tenant_id),
                "invoice_id": str(invoice.id),
                "from_plan": invoice.plan_code,
                "to_plan": self._default_plan_code,
            },
        )


__all__ = ["CheckoutCallback"]
