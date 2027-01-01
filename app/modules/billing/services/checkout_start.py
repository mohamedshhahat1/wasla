"""Starting a hosted checkout: what is being bought, and the page that sells it.

The other end of the flow - the callback that says what happened - is
`checkout_callback`. Neither calls the other; what they share is the row this
half writes before the provider is asked, and the other half looks up.

The rule that shapes both: **the browser is never believed.** The customer
chooses a price (`plan_price_id`), a plan code (its default, monthly price), or
one of their own invoices, and nothing else. The amount, the currency, the
billing term and the workspace are read from the database and the authenticated
session, and the reference the provider quotes back is one we generated.

**A checkout is a frozen purchase** (BILL-06, ADR-116). Each one opens its own
`CHECKOUT` invoice naming an immutable plan version and one immutable price of
it - amount, currency and billing term - and that invoice is never re-pointed.
A price the platform retires, or replaces with a dearer one, after the page was
opened changes nothing about what the page charges or what paying it grants.
Opening a Business page after a Pro page therefore leaves the Pro page buying
Pro, whichever is paid first; before, the second checkout re-priced the shared
invoice and paying the cheaper page bought the pricier plan.

The word "Paymob" appears nowhere below outside comments. This service talks to
a `CheckoutProvider`, which is a protocol in `modules/billing/providers/checkout.py`
(ADR-031, ADR-044).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.entitlements.plan_catalog import NO_SUCH_PRICE, PlanCatalog
from app.modules.billing.models.billing import Plan, PlanPrice, PlanVersion, Subscription
from app.modules.billing.models.invoice import (
    Invoice,
    InvoicePurpose,
    InvoiceStatus,
    Payment,
    PaymentStatus,
)
from app.modules.billing.providers.checkout import (
    CheckoutProvider,
    CheckoutRequest,
)
from app.modules.billing.repositories.billing_repository import (
    PlanRepository,
    SubscriptionRepository,
)
from app.modules.billing.repositories.invoice_repository import InvoiceRepository, PaymentRepository
from app.modules.billing.rules import billing_calendar
from app.modules.billing.rules.commercial_policy import ChangeTiming, Terms, change_timing
from app.modules.billing.services.settlement_service import (
    InvoiceSettlement,
)
from app.modules.identity.public import User
from app.shared.database.session import released
from app.shared.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import (
    record_billing_checkout,
)

logger = get_logger(__name__)

# How many microseconds a new checkout invoice's provisional period start may
# be nudged to stay distinct from another opened in the same instant.
_PERIOD_NUDGE_ATTEMPTS = 3


def _description(version: PlanVersion, price: PlanPrice) -> str:
    """What the payment page says the customer is buying."""
    term = {1: "monthly", 12: "yearly"}.get(price.months, f"{price.months} months")
    return f"{version.name} plan ({term})"


def invoice_lines(version: PlanVersion, price: PlanPrice) -> list[dict[str, object]]:
    """An invoice's subscription line, with the terms copied in (ADR-116).

    Enough to answer "why was I charged this" without joining anything: the
    plan, its version, the price and the one billing term it pays for - one
    line for a year on a yearly price, never twelve.
    """
    return [
        {
            "kind": "subscription",
            "description": f"{version.name} plan",
            "amount": str(price.amount),
            "quantity": 1,
            "plan_version": version.version,
            "plan_price_id": str(price.id),
            "interval": price.billing_interval.value,
            "interval_count": price.interval_count,
        }
    ]


@dataclass(frozen=True, slots=True)
class StartedCheckout:
    """Where to send the customer, and what it is for.

    The provider's client secret is deliberately absent. It is a bearer value
    for one payment page: it belongs in the URL the customer follows and
    nowhere else, least of all in a response body a client might log.
    """

    redirect_url: str
    payment_id: uuid.UUID
    invoice_id: uuid.UUID
    amount: Decimal
    currency: str


class CheckoutStart:
    """Issues hosted checkouts for one workspace."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        provider: CheckoutProvider | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._provider = provider
        self._invoices = InvoiceRepository(session, tenant_id=tenant_id)
        self._payments = PaymentRepository(session, tenant_id=tenant_id)
        self._plans = PlanRepository(session)
        self._catalog = PlanCatalog(session)
        self._subscriptions = SubscriptionRepository(session, tenant_id=tenant_id)
        self._settlement = InvoiceSettlement(
            session,
            tenant_id=tenant_id,
            provider_name=provider.name if provider is not None else None,
        )

    @property
    def has_provider(self) -> bool:
        """Whether a payment page can be opened at all in this deployment."""
        return self._provider is not None

    async def start(
        self,
        *,
        plan_code: str | None = None,
        plan_price_id: uuid.UUID | None = None,
        invoice_id: uuid.UUID | None = None,
        actor: User | None = None,
        idempotency_key: str | None = None,
        now: datetime | None = None,
    ) -> StartedCheckout:
        """Open a payment page, either for a price or for an invoice already due.

        Exactly one of `plan_price_id`, `plan_code` and `invoice_id`. Naming a
        price is somebody choosing what to buy and how often to pay for it; a
        plan code alone is the same choice at that plan's default (monthly)
        price, kept for clients written before yearly prices (ADR-116); naming
        an invoice is somebody paying a bill this system issued them.

        The invoice and the pending payment are written *before* the provider
        is called, so the reference handed to the provider is a row that
        already exists. The provider call is the last thing, and the caller
        commits afterwards.
        """
        if self._provider is None:
            raise ValidationError(
                "No payment provider is configured.", error_code="payment_provider_unavailable"
            )
        if sum(value is not None for value in (plan_code, plan_price_id, invoice_id)) != 1:
            raise ValidationError("Name exactly one of a price, a plan or an invoice.")

        moment = now if now is not None else datetime.now(UTC)
        await self._refuse_repeat(idempotency_key)

        if invoice_id is not None:
            invoice = await self._collectible_invoice(invoice_id)
            description = f"{invoice.plan_code} plan"
        else:
            if plan_price_id is not None:
                plan, version, price = await self._selected_price(plan_price_id, now=moment)
            else:
                plan, version, price = await self._priced_plan(str(plan_code), now=moment)
            subscription = await self._subscriptions.get()
            await self._refuse_purchase(
                plan, version=version, price=price, subscription=subscription
            )
            invoice = await self._open_invoice(
                plan=plan, version=version, price=price, subscription=subscription, now=moment
            )
            description = _description(version, price)

        return await self.open_page(
            invoice, description=description, actor=actor, idempotency_key=idempotency_key
        )

    async def start_offer(
        self,
        *,
        plan: Plan,
        version: PlanVersion,
        price: PlanPrice,
        offer_id: uuid.UUID,
        actor: User | None,
        idempotency_key: str | None,
        now: datetime,
    ) -> StartedCheckout:
        """Open a payment page for an accepted custom plan offer (ADR-114).

        The caller has locked the offer and checked it may be accepted. The
        invoice is an ordinary `CHECKOUT` pinned to the offered version and the
        offered price, and naming the offer, so settlement grants exactly those
        terms at exactly that price on exactly that billing term - whatever
        version or price the plan has reached by the time the money arrives -
        and can refuse the money if the offer was declined or withdrawn in the
        meantime.
        """
        if self._provider is None:
            raise ValidationError(
                "No payment provider is configured.", error_code="payment_provider_unavailable"
            )
        await self._refuse_repeat(idempotency_key)
        subscription = await self._subscriptions.get()
        await self._refuse_purchase(plan, version=version, price=price, subscription=subscription)
        invoice = await self._open_invoice(
            plan=plan,
            version=version,
            price=price,
            subscription=subscription,
            now=now,
            offer_id=offer_id,
        )
        return await self.open_page(
            invoice,
            description=_description(version, price),
            actor=actor,
            idempotency_key=idempotency_key,
        )

    async def open_page(
        self,
        invoice: Invoice,
        *,
        description: str,
        actor: User | None,
        idempotency_key: str | None,
    ) -> StartedCheckout:
        """A hosted payment page for one open invoice this workspace owns.

        The one way any customer purchase reaches the provider - a plan, a bill
        already due, or a top-up (ADR-113) - so every page is created, bound
        and settled by the same code.

        **No transaction is open while the provider is asked** (DB-008). The
        invoice and the pending payment are committed first, so the reference
        handed over is a durable row; the provider is called with the
        connection back in the pool and no row locked - an offer being
        accepted included; and the order it answers with is bound in a second,
        short transaction under the settlement locks. Whatever the caller
        staged before calling this is committed with the first transaction,
        and anything it writes afterwards it must re-read under a lock.

        A provider call that fails leaves the committed attempt pending - the
        outcome may be ambiguous, and hosted reconciliation asks the provider
        about its reference - and releases its idempotency key, so the
        customer's retry opens a page instead of being told one exists.
        """
        if self._provider is None:
            raise ValidationError(
                "No payment provider is configured.", error_code="payment_provider_unavailable"
            )
        await self._session.flush()

        payment = await self._new_attempt(
            invoice,
            provider_name=self._provider.name,
            idempotency_key=idempotency_key,
        )

        request = CheckoutRequest(
            # Our id, quoted back by the provider as `merchant_order_id`.
            # Fresh for every attempt, which is why a retried request cannot
            # reuse an earlier page and is refused instead.
            reference=str(payment.id),
            amount=payment.amount,
            currency=payment.currency,
            description=description,
            customer_email=actor.email if actor else None,
            customer_name=actor.full_name if actor else None,
            metadata={"invoice_id": str(invoice.id)},
        )
        payment_id, invoice_id = payment.id, invoice.id

        try:
            # TX1 ends here: invoice and pending attempt are durable, and
            # nothing - no connection, no row lock - is held across the call.
            async with released(self._session):
                session = await self._provider.create_checkout(request)
        except Exception:
            await self._release_unopened(payment_id)
            raise

        # TX2: bind what the provider answered, under the settlement locks.
        rows = await self._settlement.lock(invoice_id=invoice_id, payment_id=payment_id)
        if rows.payment is None:  # pragma: no cover - committed in TX1
            raise NotFoundError("No such payment.")
        payment, invoice = rows.payment, rows.invoice
        payment.provider_intent_reference = session.provider_reference
        payment.provider_order_id = session.order_reference
        payment.provider_mode = session.mode
        invoice.provider = self._provider.name
        await self._session.flush()

        logger.info(
            "billing.checkout_started",
            extra={
                "event": "billing.checkout_started",
                "tenant_id": str(self._tenant_id),
                "invoice_id": str(invoice.id),
                "payment_id": str(payment.id),
                "provider": self._provider.name,
                "amount": str(payment.amount),
                "currency": payment.currency,
                # Never the redirect URL: it carries the client secret.
            },
        )
        await record_billing_checkout("created")
        return StartedCheckout(
            redirect_url=session.redirect_url,
            payment_id=payment.id,
            invoice_id=invoice.id,
            amount=payment.amount,
            currency=payment.currency,
        )

    async def _release_unopened(self, payment_id: uuid.UUID) -> None:
        """After a failed provider call: free the retry, keep the evidence.

        Committed on its own, because the exception about to propagate rolls
        the request's transaction back. The attempt stays `PENDING` - a timeout
        does not say whether the provider created the page - with a reason a
        support person can read, and hosted reconciliation asks the provider
        about its reference like any other unanswered page. Its idempotency
        key is cleared so the customer's retry is a new attempt rather than a
        409 about a page they never received.
        """
        payment = await self._payments.lock(payment_id)
        if payment is not None and payment.provider_order_id is None:
            payment.idempotency_key = None
            payment.failure_reason = "The payment page could not be opened."
        await self._session.commit()

    async def _new_attempt(
        self,
        invoice: Invoice,
        *,
        provider_name: str,
        idempotency_key: str | None,
    ) -> Payment:
        """The pending payment this checkout will collect against.

        The savepoint is for the idempotency key: `_refuse_repeat` reads first
        and produces the good error message, and the unique constraint decides
        two requests that arrive together.
        """
        try:
            async with self._session.begin_nested():
                payment = self._payments.record(
                    invoice_id=invoice.id,
                    status=PaymentStatus.PENDING,
                    amount=invoice.outstanding,
                    currency=invoice.currency,
                    provider=provider_name,
                    provider_reference=None,
                    idempotency_key=idempotency_key,
                )
                await self._session.flush()
        except IntegrityError:
            if not idempotency_key:
                raise
            raise ConflictError(
                "A checkout has already been started for this request. "
                "Read its status rather than starting another.",
                error_code="checkout_already_started",
            ) from None
        return payment

    async def _refuse_repeat(self, idempotency_key: str | None) -> None:
        """Stop a retried request from becoming a second payment page.

        Refused rather than replayed: the response carries a client secret that
        is deliberately never stored (ADR-044), so an honest replay does not
        exist. The unique constraint on `(tenant_id, idempotency_key)` is the
        guarantee; this read only produces the better message.
        """
        if not idempotency_key:
            return
        existing = await self._payments.get_by_idempotency_key(idempotency_key)
        if existing is not None:
            raise ConflictError(
                "A checkout has already been started for this request. "
                "Read its status rather than starting another.",
                error_code="checkout_already_started",
            )

    async def _selected_price(
        self, price_id: uuid.UUID, *, now: datetime
    ) -> tuple[Plan, PlanVersion, PlanPrice]:
        """The price a customer named, if a checkout may sell it (ADR-116).

        `PlanCatalog.selectable_price` refuses a retired price, a price of a
        superseded version or a retired plan, and another workspace's custom
        price (as if it did not exist). A public plan's price is sold here; the
        workspace's own custom plan is sold only through its offer, whose
        terms the customer was shown.
        """
        terms = await self._catalog.selectable_price(price_id, tenant_id=self._tenant_id, at=now)
        if terms.price is None:  # pragma: no cover - a price row is never free
            raise ValidationError("That plan does not require payment.")
        if not terms.plan.is_public:
            if terms.plan.is_custom and terms.plan.tenant_id == self._tenant_id:
                raise ValidationError(
                    "This plan is bought by accepting its offer: "
                    "POST /billing/custom-offers/{id}/accept."
                )
            raise ValidationError(NO_SUCH_PRICE)
        return terms.plan, terms.version, terms.price

    async def _priced_plan(
        self, plan_code: str, *, now: datetime
    ) -> tuple[Plan, PlanVersion, PlanPrice]:
        """The plan a customer may pay for, the version and its default price.

        Inactive, private and not-yet-effective plans are refused alike, so the
        refusal confirms nothing about which private codes are real. A plan
        code alone buys the plan's monthly price - what it always meant; a plan
        sold only yearly must be bought by naming that price.
        """
        plan = await self._plans.get_by_code(plan_code)
        if plan is None or not plan.is_active:
            raise ValidationError("No such plan.")
        if not plan.is_public:
            # A custom plan is never bought by naming its code: its owner
            # accepts the offer made for it, which is what freezes the terms
            # they were shown (ADR-114). Another workspace's custom plan is
            # refused exactly like a private or a missing one, so the refusal
            # confirms nothing about which codes are real.
            if plan.is_custom and plan.tenant_id == self._tenant_id:
                raise ValidationError(
                    "This plan is bought by accepting its offer: "
                    "POST /billing/custom-offers/{id}/accept."
                )
            raise ValidationError("No such plan.")
        version = await self._catalog.current_version(plan, at=now)
        if version is None:
            raise ValidationError("No such plan.")
        if version.is_free:
            raise ValidationError("That plan does not require payment.")
        price = await self._catalog.default_price(version)
        if price is None:
            raise ValidationError(
                "That plan is not sold monthly. Choose its price with plan_price_id."
            )
        return plan, version, price

    async def _refuse_purchase(
        self,
        plan: Plan,
        *,
        version: PlanVersion,
        price: PlanPrice,
        subscription: Subscription | None,
    ) -> None:
        """Refuse, before any money moves, a purchase that cannot be granted.

        `commercial_policy.change_timing` decides, and two outcomes answer 409
        with the way forward:

        - **The plan and billing term the workspace is already serving on.**
          There is nothing to buy; a workspace behind on it pays the open
          renewal instead. Moving the *same* plan from monthly to yearly is a
          purchase, not this.
        - **A lower tier, or a shorter term, while a paid term runs.** It takes
          effect at the end of the paid term, so nothing paid for is forfeited
          - a yearly customer is never moved to monthly mid-year - and it is
          scheduled, not bought (spec: downgrades).
        """
        if subscription is None or not subscription.is_serving:
            return
        current = await self._catalog.pinned_version(subscription)
        if current is None:  # pragma: no cover - RESTRICT keeps a pinned version
            return
        held = await self._catalog.pinned_price(subscription, version=current)
        like_for_like = (
            await self._catalog.price_for_term(
                version, interval=held.billing_interval, interval_count=held.interval_count
            )
            if held is not None
            else None
        )
        timing = change_timing(
            Terms(current, held), Terms(version, price), target_on_current_term=like_for_like
        )
        if timing is ChangeTiming.UNCHANGED:
            raise ConflictError(
                "This workspace is already on that plan and billing term. To settle what it "
                "owes, pay its open invoice instead."
            )
        if timing is ChangeTiming.AT_TERM_END:
            raise ConflictError(
                "A lower plan or a shorter billing term starts when the current paid term "
                "ends. Schedule it with POST /billing/subscription/plan."
            )

    async def _collectible_invoice(self, invoice_id: uuid.UUID) -> Invoice:
        """One of this workspace's invoices, if a customer may pay it.

        Tenant-scoped, so another workspace's invoice id is indistinguishable
        from one that does not exist. An invoice written off as uncollectible
        is recovered only by an operator (spec: invoice state machine).
        """
        invoice = await self._invoices.get_by_id(invoice_id)
        if invoice is None:
            raise NotFoundError("No such invoice.")
        if invoice.purpose is InvoicePurpose.TOPUP:
            # A top-up is bought through its own checkout, one page per
            # purchase (ADR-113). A second page on the same invoice would be
            # a second chance to pay for one allowance twice.
            raise ConflictError("Top-ups are bought with POST /billing/topups/{id}/checkout.")
        if invoice.status is InvoiceStatus.PAID:
            raise ConflictError("This invoice has already been paid.")
        if invoice.status is not InvoiceStatus.OPEN:
            raise ConflictError("This invoice cannot be collected.")
        if invoice.outstanding <= 0:
            raise ConflictError("Nothing is outstanding on this invoice.")
        return invoice

    async def _open_invoice(
        self,
        *,
        plan: Plan,
        version: PlanVersion,
        price: PlanPrice,
        subscription: Subscription | None,
        now: datetime,
        offer_id: uuid.UUID | None = None,
    ) -> Invoice:
        """A new, immutable `CHECKOUT` invoice for exactly this version and price.

        Always new: two checkouts are two independent purchases. The amount,
        currency and billing term are the price's own - never the request's -
        and the database refuses anything else. The period is provisional -
        one term from now, a year for a yearly price - and is fixed at
        settlement, when it is known when the paid term actually starts
        (BILL-03).
        """
        period_start = now
        for _ in range(_PERIOD_NUDGE_ATTEMPTS):
            try:
                async with self._session.begin_nested():
                    created = self._invoices.create(
                        subscription_id=subscription.id if subscription else None,
                        status=InvoiceStatus.OPEN,
                        plan_code=plan.code,
                        amount_due=price.amount,
                        currency=price.currency,
                        period_start=period_start,
                        period_end=billing_calendar.add_interval(
                            period_start, price.billing_interval, price.interval_count
                        ),
                        lines=invoice_lines(version, price),
                        purpose=InvoicePurpose.CHECKOUT,
                        plan_version_id=version.id,
                    )
                    created.plan_price_id = price.id
                    created.billing_interval = price.billing_interval
                    created.interval_count = price.interval_count
                    created.custom_plan_offer_id = offer_id
                    # When the customer opened this page, in the same clock the
                    # cancellation is written with - settlement compares the two.
                    created.created_at = now
                    await self._session.flush()
                return created
            except IntegrityError:
                period_start = period_start.replace(
                    microsecond=(period_start.microsecond + 1) % 10**6
                )
        raise ConflictError("Another checkout was opened at the same instant. Try again.")

    async def require_payment(self, payment_id: uuid.UUID) -> Payment:
        """One payment of this workspace's, or a 404."""
        payment = await self._payments.get_by_id(payment_id)
        if payment is None:
            raise NotFoundError("No such payment.")
        return payment


__all__ = ["CheckoutStart", "StartedCheckout", "invoice_lines"]
