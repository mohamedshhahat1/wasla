"""The hosted-checkout boundary: a second provider shape, not a bigger first one.

`PaymentProvider` in `base.py` models a **pull**: we hand a processor an amount
and it tells us what happened, synchronously, in one call. That is the right
model for a stored card and for the manual provider, and it is the wrong model
for every hosted checkout there is.

A hosted checkout inverts it. We describe an intended payment, the provider
gives back somewhere to send the customer, and the *answer* arrives later on a
different connection that the provider opens to us. Nothing is collected during
the call we make; a `ChargeOutcome` returned from `create_checkout` could only
ever say `PENDING`, which is a value that means "ask again later" and has no
later to be asked in.

So this is a separate protocol rather than three more methods on the first one.
`ManualProvider` cannot host a checkout and should not have to raise
`NotImplementedError` to say so, and a future stored-card provider may implement
`PaymentProvider` alone. A provider implements whichever shapes it actually has.

**Nothing here is Paymob.** The names are the ones the billing domain already
uses - an amount, a currency, a reference, an outcome - and a service above this
module cannot tell which processor is behind it. That is the whole point of the
boundary: `CheckoutService` asks for a checkout, and the day a second provider
is added it changes which object is constructed and nothing else (ADR-031).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Protocol, runtime_checkable

from app.modules.billing.models.invoice import PaymentStatus
from app.modules.billing.providers.base import ProviderError


@dataclass(frozen=True, slots=True)
class CheckoutRequest:
    """What the billing domain knows about a payment it wants collected.

    Deliberately every value the provider needs and nothing it does not. There
    is no plan object, no subscription and no workspace here: a processor is
    told an amount, a currency and an opaque reference to quote back, because
    anything more is our business model leaking into somebody else's system.

    `reference` is ours and is what the callback must carry home. It is the
    internal payment id, so the row a callback resolves to is decided by us
    rather than by anything the customer's browser passed through.

    `customer_email` and `customer_name` exist because hosted checkouts show
    them and some require them; they come from the account, never from request
    input. No address, no phone: this product does not collect them, and a
    field sent because a provider has a slot for it is a field leaking data.
    """

    reference: str
    amount: Decimal
    currency: str
    description: str
    customer_email: str | None = None
    customer_name: str | None = None
    # Small, non-secret facts the provider echoes back, used only for support
    # correlation. Never anything that would be damaging to disclose: whatever
    # is put here is stored on a third party's systems and comes back through a
    # request anybody can send at our webhook.
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CheckoutSession:
    """Where to send the customer, and what the provider called this attempt.

    `redirect_url` is the only part the API hands out. `provider_reference` is
    the provider's own id for the intended payment (Paymob's intention id),
    stored so support can find it in their dashboard.

    `order_reference` is the provider's *order* under that intention, and it is
    the identifier callbacks are bound to (BILL-04, BILL-11): the order id sits
    inside the transaction signature, and it is what a saved-card notification
    quotes. Two different identifiers with two different jobs, kept in two
    fields so neither can be mistaken for the other again.

    `mode` is the provider environment the session was created in - `test` or
    `live` - recorded on the payment so identifiers are never compared across
    the two.
    """

    redirect_url: str
    provider_reference: str
    order_reference: str | None = None
    mode: str | None = None


class EventKind(StrEnum):
    """What a provider callback is *reporting*, as opposed to what it is about.

    A processor does not send one notification per payment; it sends one per
    thing that happened to a payment, and the same transaction produces several
    over its life - in flight, collected, and later given back. This is that
    distinction, and it exists because idempotency depends on it: two
    deliveries of "collected" are the same event, and "collected" followed by
    "refunded" are two.

    `VOIDED` is kept apart from `REFUNDED` even though both map to
    `PaymentStatus.REFUNDED`. The money moved differently - a void cancels
    before settlement and a refund returns what was settled - and an operator
    reading the ledger to answer "where did this go" needs to see which.
    """

    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REFUNDED = "refunded"
    VOIDED = "voided"


@dataclass(frozen=True, slots=True)
class CallbackEvent:
    """A verified statement from the provider about one payment attempt.

    Produced only after the signature has been checked, which is why there is
    no `verified` flag: an unverified callback never becomes one of these. A
    caller holding this object is holding something the provider said.

    `reference` is the value we sent in `CheckoutRequest.reference` and is how
    the event is matched to a payment.

    `event_id` is what the idempotency constraint is built on, and it is
    deliberately **not** the raw transaction id. It pairs the transaction with
    the state being reported, because a processor sends more than one callback
    about one transaction: in flight, then collected, then - if somebody
    refunds it - collected-and-refunded. Keying on the transaction id alone
    would make each of those a duplicate of the first, so a 3-D Secure payment
    that reported `pending` before it reported `success` would settle nothing,
    and a refund notification on the original transaction would be silently
    dropped. Pairing keeps every delivery of one state a duplicate of itself,
    which is the property the constraint actually needs.

    `provider_transaction_id` is the raw id, kept because it is the number a
    support conversation and the provider's dashboard both use.

    A reversal reported on the *collecting* transaction carries the provider's
    **cumulative** refunded total in `refunded_amount`, and its `event_id`
    includes that total (PAY-E2E-01). Paymob allows several partial refunds of
    one transaction and reports each on the same parent id - 30.00, then 99.00
    - so an id of the parent and the state alone made every refund after the
    first a "duplicate" of it. With the total in the id, a replay of one
    cumulative state is still a duplicate of itself and a larger total is a
    new event; `CheckoutService` applies only the difference from what it
    already recorded, so a late, smaller total changes nothing.

    `parent_transaction_id` is documented as present on a refund or a void: it
    names the transaction being reversed. It is a second way to find the
    payment when the reversal does not carry our own reference home.

    `reversal_child` marks the refund or void transaction *itself* - Paymob's
    `is_refund` child, which says `success: true` because the refund
    succeeded, and whose `amount` is that one refund rather than a running
    total (PAY-E2E-03). It is never a collection. It does not say how much has
    been returned in all, so on its own it moves no money; the parent's
    cumulative state does, whether it arrives by callback or is read back from
    the provider.

    `amount` and `currency` are what the provider says was actually collected.
    They are carried so the caller can refuse an event that disagrees with the
    invoice rather than trusting it, which is the difference between a webhook
    that reports a payment and a webhook that decides one.

    `order_id`, `integration_id` and `is_live` are what the event is *bound*
    by (BILL-11). `reference` travels in a field the provider does not sign, so
    a validly signed callback could be re-aimed at another payment by editing
    it; the order id is signed, and settlement requires it to equal the order
    this system recorded when it created the intention. The integration and the
    mode must match the deployment's own configuration, so a Test transaction
    cannot settle a Live payment.
    """

    event_id: str
    reference: str | None
    kind: EventKind
    status: PaymentStatus
    amount: Decimal
    currency: str
    provider_transaction_id: str | None = None
    parent_transaction_id: str | None = None
    refunded_amount: Decimal | None = None
    failure_reason: str | None = None
    order_id: str | None = None
    integration_id: str | None = None
    is_live: bool | None = None
    reversal_child: bool = False

    @property
    def succeeded(self) -> bool:
        return self.status is PaymentStatus.SUCCEEDED

    @property
    def is_reversal(self) -> bool:
        """Whether this reports money going back rather than being collected."""
        return self.kind in (EventKind.REFUNDED, EventKind.VOIDED)

    @property
    def event_type(self) -> str:
        """The ledger's name for this kind of event, namespaced by subject."""
        return f"transaction.{self.kind.value}"


@dataclass(frozen=True, slots=True)
class RefundRequest:
    """What the billing domain knows about money it wants returned.

    `transaction_reference` is the provider's own id for the transaction that
    collected the money, read off the payment row. Never anything a client
    sent: a caller that could name a transaction could refund somebody else's.

    `amount` is likewise the payment's, computed here rather than accepted.
    """

    transaction_reference: str
    amount: Decimal
    currency: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class RefundOutcome:
    """What the provider said when asked to reverse a payment.

    `provider_reference` is the reversal's own identifier, which is a different
    transaction from the one being reversed. Stored so the callback that
    reports the reversal can be tied back to the request that caused it.

    `pending` is the honest default for a processor that accepts a reversal and
    performs it later. A caller must not tell a customer their money is back
    because this returned.
    """

    provider_reference: str
    amount: Decimal
    pending: bool = False


@runtime_checkable
class CheckoutProvider(Protocol):
    """A provider that hosts the payment page and calls us back."""

    @property
    def name(self) -> str:
        """Stored on the payment, so a row says who handled it."""
        ...

    async def create_checkout(self, request: CheckoutRequest) -> CheckoutSession:
        """Describe an intended payment and get somewhere to send the customer.

        Raises `ProviderError` if the provider cannot be reached or refuses to
        create the session. Nothing is collected here, so there is no outcome
        to return - the answer arrives at the callback endpoint.
        """
        ...

    def verify_callback(
        self,
        *,
        payload: bytes,
        signature: str | None,
    ) -> CallbackEvent:
        """Authenticate a callback and say what it means.

        Synchronous and pure: it takes bytes and returns a fact, touching no
        database and no network, which is what makes the signature rule
        testable in isolation against the provider's own published vectors.

        Raises `CallbackVerificationError` when the signature does not check
        out, and `ValueError` when the body is not a shape this provider
        recognises. It must never return an event for input it could not
        authenticate: failing closed is the whole security property.
        """
        ...

    async def refund(self, request: RefundRequest) -> RefundOutcome:
        """Ask the provider to give a collected payment back.

        Synchronous in the sense that a result comes back on this call, unlike
        `create_checkout` - the provider either accepts the reversal or refuses
        it, and there is nobody's browser in the middle. The money still moves
        on the provider's own schedule, and a callback reporting the reversal
        arrives afterwards; this outcome says the request was accepted, not
        that a customer has their money.

        Raises `ProviderError` when the provider cannot be reached or refuses.
        A refusal is an error here rather than an outcome, and that is the
        opposite of `PaymentProvider.charge` on purpose: a declined card is an
        ordinary thing a customer did, while a refund the processor will not
        perform is a problem an operator has to look at.
        """
        ...


@dataclass(frozen=True, slots=True)
class SavedPaymentMethod:
    """A card a customer chose to keep, as the provider describes it.

    `token` is a reusable merchant credential. It is encrypted before storage
    and omitted from this object's diagnostic representation. `masked_pan` is
    the last four digits the provider already prints on receipts.

    There is deliberately no field for a card number, an expiry or a CVV.
    Those never reach this application: the customer types them into the
    provider's own page, and what comes back is this.
    """

    token: str = field(repr=False)
    provider_token_id: str
    masked_pan: str | None = None
    brand: str | None = None
    # Ties the saved card back to the checkout that created it, which is how a
    # token callback is matched to the workspace that owns it. The provider
    # quotes back the order it was saved against.
    order_reference: str | None = None
    email: str | None = None


@dataclass(frozen=True, slots=True)
class PreparedCharge:
    """The provider's identifiers for an automatic charge, before it is sent.

    Produced by the non-monetary first half of a saved-card charge (creating an
    intention) and handed to the caller *before* the half that moves money. The
    collection protocol commits these, so a callback that arrives before the
    charge request has even returned already finds the order it is bound to.
    """

    intention_reference: str | None
    order_reference: str | None


@dataclass(frozen=True, slots=True)
class SavedMethodCharge:
    """A renewal we want taken from a card already on file.

    `reference` is ours and is what the resulting callback quotes home, exactly
    as at checkout. `token` is the provider's, read from a stored payment
    method - never from a request.

    `customer_email` and `customer_name` are the workspace's billing contact,
    read from the account of its owner. A provider that validates its billing
    block refuses a placeholder, and Paymob did: every real automatic renewal
    was refused over `email = "NOT_COLLECTED"` (BILL-05).

    `on_prepared` is awaited between the two halves of the charge - after the
    intention exists and before the card is debited - with the identifiers the
    callback will be bound to (BILL-11).
    """

    reference: str
    token: str = field(repr=False)
    amount: Decimal
    currency: str
    description: str
    customer_email: str | None = None
    customer_name: str | None = None
    on_prepared: Callable[[PreparedCharge], Awaitable[None]] | None = field(
        default=None,
        repr=False,
        compare=False,
    )


class InquiryVerdict(StrEnum):
    """What a provider said when asked what became of one charge.

    Six answers, and the distinctions between them are the point. Collapsing
    any pair of them is how a reconciler either charges a card twice or leaves
    a paid invoice open for ever.

    ``ANSWERED``
        The provider described a transaction. What it says the transaction
        *did* is carried in the accompanying event and is decided by exactly
        the same code that reads a callback, because it is the same object.

    ``PENDING``
        The provider knows about it and has not finished - or has told us two
        things that do not yet agree, such as a refund whose parent does not
        show it. Nothing to do but ask again.

    ``NOT_FOUND``
        The provider has no record of this reference. That is evidence the
        request never arrived - but only evidence, and never on its own a
        licence to charge again: a provider that has not finished indexing an
        event answers this way too, which is why the caller weighs it against
        how long the attempt has been outstanding rather than acting on it.

    ``UNREACHABLE``
        Nothing was learned. **Not `NOT_FOUND`.** A provider that is down read
        as one that never received the request would re-charge every card in
        flight during an outage, which is the same class of mistake as reading
        an object store's timeout as a missing object (ADR-087).

    ``UNSUPPORTED``
        This deployment cannot ask. A provider without the credential the
        lookup needs, or a provider that has no such API. A configuration fact
        rather than a failure, and the attempt stays where it is.
    """

    ANSWERED = "answered"
    PENDING = "pending"
    NOT_FOUND = "not_found"
    UNREACHABLE = "unreachable"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True, slots=True)
class ChargeInquiry:
    """The answer to "what happened to the charge I called X?".

    `event` is present only for `ANSWERED`, and it is deliberately the *same*
    type a callback produces. A provider's answer about a transaction and a
    provider's notification about that transaction are the same fact arriving
    by two routes, so they are translated by one function and applied by one
    settlement path - which is what makes a callback and a reconciler racing
    for the same payment settle it exactly once rather than twice. See
    `CheckoutService.apply`, whose `payment_events` insert decides the race.
    """

    verdict: InquiryVerdict
    event: CallbackEvent | None = None

    @property
    def answered(self) -> bool:
        return self.verdict is InquiryVerdict.ANSWERED and self.event is not None


@runtime_checkable
class ChargeInquiryProvider(Protocol):
    """A provider that can be asked what became of a reference we sent it.

    A fourth shape, separate for the same reason the other three are separate:
    a provider may host a checkout, may debit a saved card, and may or may not
    offer a way to ask about either afterwards - and the credential the lookup
    needs is not necessarily the credential the charge needs.

    Implementing this protocol is not the same as being able to use it, which
    is why `can_inquire` exists beside it. A deployment that cannot ask is a
    supported state: an attempt whose outcome is unknown simply stays unknown,
    the invoice is not charged again, and the backlog is visible to an
    operator. Slow is the safe direction here; guessing is not.
    """

    @property
    def can_inquire(self) -> bool:
        """Whether this deployment holds what the lookup needs."""
        ...

    async def inquire_charge(self, reference: str) -> ChargeInquiry:
        """Ask what became of the charge sent under our own reference.

        Never raises for an unreachable provider or an unknown reference:
        both are answers a caller has to act on differently, and an exception
        would flatten them into the same thing at the first `except`.
        """
        ...


@runtime_checkable
class TransactionInquiryProvider(Protocol):
    """A provider that can describe one of its transactions by the id it gave it.

    The complement of `ChargeInquiryProvider`, which asks by *our* reference
    and gets back whatever happened last on the order - after a refund, the
    refund. Asking by transaction id is how a reversal is read on the
    transaction it reverses, with the cumulative total returned so far, and it
    is only ever asked about an id this system recorded when money arrived or
    that the provider named as a parent.
    """

    @property
    def can_inquire(self) -> bool:
        """Whether this deployment holds what the lookup needs."""
        ...

    async def inquire_transaction(self, transaction_id: str) -> ChargeInquiry:
        """Describe one provider transaction. Never raises for an outage."""
        ...


@runtime_checkable
class RecurringProvider(Protocol):
    """A provider that can charge a card the customer already saved.

    A third shape, and separate for the same reason `CheckoutProvider` is
    separate from `PaymentProvider`: this is a *merchant-initiated* charge with
    nobody's browser involved, and a provider may support hosted checkout
    without supporting it. `ManualProvider` cannot do this and should not have
    to raise `NotImplementedError` to say so.

    Implementing this protocol is not the same as being able to use it. A
    provider may require merchant-level capability that a given account does
    not have, which is why `RecurringUnavailableError` exists as a distinct
    outcome from "the request failed".
    """

    @property
    def name(self) -> str:
        """Stored on the payment, so a row says who handled it."""
        ...

    @property
    def can_charge_saved_methods(self) -> bool:
        """Whether this deployment is configured to charge without a customer.

        False is a normal, supported state: it means renewals are collected by
        asking the customer to pay an invoice rather than by debiting a card.
        Callers check this instead of catching an exception, because "we do not
        do that here" is a configuration fact rather than a failure.
        """
        ...

    def verify_token_callback(
        self,
        *,
        payload: bytes,
        signature: str | None,
    ) -> SavedPaymentMethod:
        """Authenticate a saved-card notification and read the card out of it.

        Separate from `verify_callback` because providers sign these
        differently - a different field set, and therefore a different string.
        Fails closed on every path, exactly as the transaction one does.
        """
        ...

    async def charge_saved_method(self, request: SavedMethodCharge) -> str:
        """Debit a stored card and return the provider's reference for it.

        The outcome arrives at the callback endpoint like any other payment,
        so this returns only what the attempt was called - not whether it
        worked. A provider that answered "collected" here would be asking to be
        believed without a signature.

        Raises `RecurringUnavailableError` when the account cannot do this at
        all, and `ProviderError` when it can and the attempt failed.
        """
        ...


@runtime_checkable
class CallbackBindingProvider(Protocol):
    """A provider that can say whether a verified callback belongs to us.

    Separate from `CheckoutProvider` because it is a statement about the
    deployment's configuration - which integrations and which environment are
    ours - rather than about signatures. Checked by settlement after the
    signature and before anything changes (BILL-11).
    """

    @property
    def mode(self) -> str | None:
        """`test` or `live` - the environment this deployment's keys belong to."""
        ...

    def callback_binding_problem(self, event: CallbackEvent, *, automatic: bool) -> str | None:
        """Why this event cannot be ours, or None when it can.

        `automatic` says which integration the payment should have run on: the
        merchant-initiated one for a renewal, a customer-facing one otherwise.
        """
        ...


class CallbackVerificationError(Exception):
    """A callback could not be authenticated as coming from the provider.

    Deliberately not an `ExternalServiceError`: nothing external failed. Either
    somebody forged a request, or the deployment's signing secret is wrong, and
    both are refusals rather than outages.
    """


class ChargeNotSentError(ProviderError):
    """The money-moving request was never made, so no money can have moved.

    Charging a saved card takes two requests: an intention is created, and
    only then is the card debited. A failure in the first half is a failure
    before anything financial happened, and a caller that could not tell it
    from a failure in the second half would have to treat both as "a card may
    have been charged" - stranding an invoice behind a lookup for a request
    that provably never left.

    A `ProviderError` subclass rather than a sibling, so every existing
    `except ProviderError` keeps working and only the collection path, which
    orders its handlers deliberately, sees the difference.
    """


class RecurringUnavailableError(Exception):
    """This account cannot charge a saved card, however well the code works.

    Deliberately not a `ProviderError`. Nothing failed and nothing is
    misconfigured on our side: the merchant account lacks a capability the
    provider gates, and no retry, credential or code change here will alter
    that. Callers treat it as "collect this renewal the other way" rather than
    as an outage, so a deployment without the capability bills exactly as it
    did before.
    """
