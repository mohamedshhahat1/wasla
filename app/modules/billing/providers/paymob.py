"""Paymob, spoken to directly over HTTPS.

Two things happen here and nothing else: an intention is created so a customer
can be sent somewhere to pay, and a callback that arrives later is
authenticated and translated into the billing domain's vocabulary. No database,
no subscription, no plan - the checkout services own all of that, and this module
could not reach it if it wanted to.

Everything below follows the current official documentation
(https://developers.paymob.com/paymob-docs), read on 2026-08-27. The parts that
would be easy to get wrong from an older tutorial, and are therefore written
down here with the source:

**The API host and the checkout host are different.** Intentions are created at
``{base}/v1/intention/`` on ``accept.paymob.com``; the customer is redirected to
``eg.checkout.paymob.com``. An integration that assumed one host for both would
create intentions successfully and send every customer to a 404.

**Test and live share the base URL.** The docs are explicit: "Test and live use
the same regional base URL for each region. The mode is controlled by the keys
and integration IDs you use." There is no sandbox host to point at, so there is
no sandbox setting here - the key decides.

**Amounts are integer cents.** `amount` is "the total transaction amount,
expressed in cents", so a `Decimal` price is converted once, here, and the
conversion refuses anything that is not a whole number of cents rather than
rounding somebody's money silently.

**`special_reference` comes back as `merchant_order_id`.** That is the
documented round trip, and it is what ties a callback to a payment row. We send
the internal payment id and match on it, so the mapping is decided by us rather
than by anything that passed through a browser.

**The HMAC is over twenty named fields in a fixed order.** See
`hmac_signature`, which carries the documented order verbatim and is pinned by
the worked example the documentation publishes.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from decimal import Decimal
from typing import Any, Final

import httpx

from app.modules.billing.models.invoice import PaymentStatus
from app.modules.billing.providers.base import ProviderError
from app.modules.billing.providers.checkout import (
    CallbackEvent,
    CallbackVerificationError,
    ChargeInquiry,
    ChargeNotSentError,
    CheckoutRequest,
    CheckoutSession,
    EventKind,
    InquiryVerdict,
    PreparedCharge,
    RecurringUnavailableError,
    RefundOutcome,
    RefundRequest,
    SavedMethodCharge,
    SavedPaymentMethod,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import CallOutcome, Provider, ProviderCall
from app.shared.security.net import UnsafeUrlError, build_guarded_client
from app.shared.security.secure_compare import secrets_match

logger = get_logger(__name__)

PAYMOB_PROVIDER: Final = "paymob"
# Applied to connect, read, write and pool alike - `httpx.Timeout` of a single
# value sets all four. A provider that accepts a connection and then stalls is
# the failure mode that matters here, and it is a read timeout rather than a
# connect one.
DEFAULT_TIMEOUT_SECONDS: Final = 20.0
# Enough of a provider error to act on, too little to carry a credential back
# out through a log. Paymob error bodies quote the request.
MAX_ERROR_LENGTH: Final = 300

# What each provider call is counted under. Four fixed values, chosen here
# rather than derived from the request path: a path can carry a transaction
# reference, and a metric label domain must not grow with the traffic.
CHECKOUT: Final = "checkout"
MOTO_INTENTION: Final = "moto_intention"
SAVED_CARD_CHARGE: Final = "saved_card_charge"
REFUND: Final = "refund"

# Paymob's own "later", which is a different operational story from a
# refusal: one clears on its own and the other needs somebody to look.
RATE_LIMITED_STATUS: Final = 429
# A provider's decline text, bounded. Long enough to be actionable, short
# enough that nobody stores a payload in it.
MAX_FAILURE_REASON_LENGTH: Final = 200

# Neutral stand-ins for billing fields Paymob requires and this product does
# not collect (BILL-22). They used to read `NOT_COLLECTED`, which the customer
# saw on the hosted page as their own name. `NA` is what Paymob's own callback
# sample carries for an absent field; the name is the product's, so a payment
# page never addresses a customer by a string that looks like an error.
UNKNOWN_PHONE: Final = "NA"
UNKNOWN_FIRST_NAME: Final = "Wasla"
UNKNOWN_LAST_NAME: Final = "Customer"
# The shape Paymob's validator accepts for `billing_data.email`. Deliberately a
# loose check - one `@`, something either side, a dot in the domain - because
# its job is to refuse a placeholder before it reaches Paymob, not to police
# addresses the account system already verified.
_EMAIL_SHAPE: Final = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# The two environments Paymob keys belong to (see `Settings._paymob_key_problems`).
TEST_MODE: Final = "test"
LIVE_MODE: Final = "live"

# The regions Paymob publishes, each with its API base and its checkout host.
# Both are needed and they are not the same host - see the module docstring.
REGIONS: Final[dict[str, tuple[str, str]]] = {
    "egypt": ("https://accept.paymob.com", "https://eg.checkout.paymob.com"),
    "uae": ("https://uae.paymob.com", "https://uae.checkout.paymob.com"),
    "oman": ("https://oman.paymob.com", "https://om.checkout.paymob.com"),
    "saudi": ("https://ksa.paymob.com", "https://ksa.checkout.paymob.com"),
}

INTENTION_PATH: Final = "/v1/intention/"
# Reversal of a transaction, documented at
# developers.paymob.com/paymob-docs/developers/manage-payment-apis/refund
# (read 2026-08-29): POST with the secret key, taking `transaction_id` and
# `amount_cents`. The same page documents `/api/acceptance/void_refund/void`
# for a transaction that has not settled yet - deliberately not called here,
# see `PaymobProvider.refund`.
REFUND_PATH: Final = "/api/acceptance/void_refund/refund"
# Charging a card the customer already saved, without them present. Documented
# at developers.paymob.com/paymob-docs/developers/pay-with-saved-cards/mit
# (read 2026-08-29): create an intention against a **Moto** integration, take
# `payment_keys[0].key` from the response, then POST the card token and that
# payment token here.
PAY_PATH: Final = "/api/acceptance/payments/pay"
# Asking what became of a reference we sent. Two steps, both documented at
# developers.paymob.com/paymob-docs/developers/transaction-inquiry-apis/
# transaction-inquiry/by-order-id-or-reference (last updated 2026-06-28, read
# 2026-09-25), and at .../authentication-request-generate-auth-token-1:
#
#   POST /api/auth/tokens                       {"api_key": ...}   -> token
#   POST /api/ecommerce/orders/transaction_inquiry
#        {"auth_token": <token>, "merchant_order_id": ...}
#
# The page documents `auth_token` as a required body field. The earlier
# implementation followed Paymob's Postman collection, which sent the token as
# `Authorization: Bearer` instead; that header is still sent beside it (see
# `inquire_charge`), and the difference is recorded in
# CUSTOM_PLANS_TOPUPS_IMPLEMENTATION.md.
#
# `merchant_order_id` is the `special_reference` sent when the intention was
# created, which is the payment id - so the question asked is keyed on an
# identifier this system generated and committed before any money could move.
#
# **The credential is a different one.** This lookup takes the legacy API key
# and a bearer token minted from it, not the `Token <secret_key>` header every
# other call here uses. That is Paymob's design rather than a choice made
# here, and it is why `can_inquire` is a separate question from
# `can_charge_saved_methods`.
INQUIRY_AUTH_PATH: Final = "/api/auth/tokens"
INQUIRY_PATH: Final = "/api/ecommerce/orders/transaction_inquiry"
INQUIRY: Final = "transaction_inquiry"
INQUIRY_AUTH: Final = "inquiry_auth"
# One transaction by its own id - how a refund is read on the payment it
# reverses, with the running total. Same bearer token as the inquiry above.
TRANSACTION_PATH: Final = "/api/acceptance/transactions/"
TRANSACTION_INQUIRY: Final = "transaction_read"
# Card Token Inquiry - the saved card created under one order, documented at
# developers.paymob.com/paymob-docs/developers/transaction-inquiry-apis/
# card-token-inquiry (last updated 2026-08-04, read 2026-09-24):
#
#   POST /api/acceptance/order_card_tokens {"auth_token": ..., "order_id": N}
#   -> [{"type": "TOKEN", "obj": {id, token, masked_pan, card_subtype,
#        order_id, email, ...}}]
#
# The recovery path for a TOKEN callback that never arrived. Never the primary
# one: the authenticated callback is.
CARD_TOKEN_INQUIRY_PATH: Final = "/api/acceptance/order_card_tokens"  # noqa: S105 - a path
CARD_TOKEN_INQUIRY: Final = "card_token_inquiry"  # noqa: S105 - a metric label
# Paymob's auth token is documented as lasting an hour. Re-minted well inside
# that, because a reconciliation pass that starts at fifty-nine minutes and
# runs for two would otherwise fail on a token that expired mid-pass.
AUTH_TOKEN_LIFETIME_SECONDS: Final = 45 * 60

# The fields a *card token* callback is signed over, in the documented order.
# A different set and therefore a different string from a transaction
# callback - which is why saved cards need their own verification rather than
# being squeezed through `verify_callback`.
# developers.paymob.com/paymob-docs/developers/webhook-callbacks-and-hmac/hmac/hmac-for-card-tokens
# (read 2026-08-29).
TOKEN_HMAC_FIELDS: Final[tuple[str, ...]] = (
    "card_subtype",
    "created_at",
    "email",
    "id",
    "masked_pan",
    "merchant_id",
    "order_id",
    "token",
)

# What each reported state means for the payment row. Voiding and refunding
# both leave a payment that was collected and given back; the difference is
# whether it had settled first, and that is kept as the event kind rather than
# flattened into the status.
_STATUS_FOR_KIND: Final[dict[EventKind, PaymentStatus]] = {
    EventKind.PENDING: PaymentStatus.PENDING,
    EventKind.SUCCEEDED: PaymentStatus.SUCCEEDED,
    EventKind.FAILED: PaymentStatus.FAILED,
    EventKind.REFUNDED: PaymentStatus.REFUNDED,
    EventKind.VOIDED: PaymentStatus.REFUNDED,
}

# The exact keys the HMAC is built from, in the order the documentation lists
# them, for a *processed POST* callback. Written as a tuple of paths into the
# transaction object because two of them are nested, and because a list that
# can be read against the documentation line by line is the only way anybody
# checks this again later.
#
# The documented order is lexicographic by key name, with `obj.id` sorting as
# "id" and `order.id` sorting as "order_id" - which is why they sit where they
# do rather than where a naive sort of these strings would put them.
HMAC_FIELDS: Final[tuple[str, ...]] = (
    "amount_cents",
    "created_at",
    "currency",
    "error_occured",
    "has_parent_transaction",
    "id",
    "integration_id",
    "is_3d_secure",
    "is_auth",
    "is_capture",
    "is_refunded",
    "is_standalone_payment",
    "is_voided",
    "order.id",
    "owner",
    "pending",
    "source_data.pan",
    "source_data.sub_type",
    "source_data.type",
    "success",
)


def _dig(obj: dict[str, Any], path: str) -> Any:
    """Read a dotted path out of the transaction object.

    Returns `None` for anything missing rather than raising: a field absent
    from the payload contributes an empty string to the signed text, and the
    signature then simply fails to match. Guessing a default would be inventing
    the very bytes being authenticated.
    """
    current: Any = obj
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _canonical(value: Any) -> str:
    """One value as Paymob writes it into the signed string.

    Booleans are lowercase `true`/`false`, which is JSON's spelling and not
    Python's - `str(True)` would produce `True` and every signature would fail.
    `None` becomes empty. Everything else is its plain string form; the
    documented worked example concatenates integers with no separators, so
    there is no formatting to apply.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return str(value)


def hmac_message(transaction: dict[str, Any]) -> str:
    """The exact string Paymob signs for a transaction callback.

    Public and separately testable because this is the part that is worth
    pinning: the documentation publishes a worked example, and
    `tests/unit/test_paymob_hmac.py` asserts this function reproduces it
    character for character. A field reordered by a future edit fails that test
    rather than failing silently in production against a live secret.
    """
    return "".join(_canonical(_dig(transaction, field)) for field in HMAC_FIELDS)


def hmac_signature(transaction: dict[str, Any], *, secret: str) -> str:
    """HMAC-SHA512 of the signed string, hex encoded, as documented."""
    return _digest(hmac_message(transaction), secret=secret)


def token_hmac_message(token: dict[str, Any]) -> str:
    """The exact string Paymob signs for a card-token callback.

    Eight fields rather than twenty, in their own documented order. Public and
    separately testable for the same reason `hmac_message` is: the
    documentation publishes a worked example, and a test pins this function
    against it so a reordered field fails here rather than against a live
    merchant account.
    """
    return "".join(_canonical(_dig(token, field)) for field in TOKEN_HMAC_FIELDS)


def token_hmac_signature(token: dict[str, Any], *, secret: str) -> str:
    """HMAC-SHA512 of the card-token string, hex encoded, as documented."""
    return _digest(token_hmac_message(token), secret=secret)


def _digest(message: str, *, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha512,
    ).hexdigest()


def _to_cents(amount: Decimal) -> int:
    """A decimal amount as the integer cents Paymob expects.

    Refuses a fraction of a cent instead of rounding it. A rounded amount is a
    charge that disagrees with the invoice by a hundredth, which the callback
    check would then reject anyway - and doing it here means the customer is
    never sent to a checkout for the wrong figure in the first place.
    """
    cents = amount * 100
    if cents != cents.to_integral_value():
        raise ProviderError("An amount must be a whole number of cents.")
    return int(cents)


def _optional_str(value: Any) -> str | None:
    """A payload field as a string, or None when the provider omitted it."""
    if value is None or value == "":
        return None
    return str(value)


def _callback_object(payload: bytes, *, expected: str) -> dict[str, Any]:
    """The `obj` of a callback of the expected `type`, or a refusal.

    Shared by both verification paths so the parsing rules cannot drift apart,
    and so neither can be persuaded to read a body of the wrong kind: a card
    token callback checked against the transaction field list would be
    verifying a signature over the wrong string, which is not verification.
    """
    try:
        document = json.loads(payload)
    except ValueError as error:
        raise CallbackVerificationError("The callback body was not JSON.") from error
    if not isinstance(document, dict):
        raise CallbackVerificationError("The callback body was not an object.")
    if document.get("type") != expected:
        raise CallbackVerificationError(f"The callback was not a {expected} notification.")

    obj = document.get("obj")
    if not isinstance(obj, dict):
        raise CallbackVerificationError("The callback carried no object.")
    return obj


def callback_type(payload: bytes) -> str | None:
    """What kind of callback this is, without authenticating it.

    Read *before* verification purely to choose which signature scheme applies,
    and therefore trusted for nothing else: a body claiming to be a card token
    is still checked against the card-token signature, so lying about the type
    only changes which way it fails.
    """
    try:
        document = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(document, dict):
        return None
    kind = document.get("type")
    return kind if isinstance(kind, str) else None


def _first_payment_key(intention: dict[str, Any]) -> str | None:
    """`payment_keys[0].key` from an intention response.

    Documented as the token the pay request needs. Read defensively: a 2xx
    without it is a provider failure rather than something to send onward.
    """
    keys = intention.get("payment_keys")
    if not isinstance(keys, list) or not keys:
        return None
    first = keys[0]
    if not isinstance(first, dict):
        return None
    key = first.get("key")
    return key if isinstance(key, str) and key else None


def _from_cents(value: Any) -> Decimal:
    """Integer cents from a payload back into money.

    Anything that is not an integer becomes zero rather than raising. The
    caller compares this against the invoice and refuses a mismatch, so a
    malformed amount is refused by that comparison - which is a better failure
    than an exception inside an already-verified callback, because the event
    still gets recorded and an operator can see it.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return Decimal("0")
    return Decimal(value) / 100


def _intention_order_id(intention: dict[str, Any]) -> str | None:
    """The order Paymob created under an intention - `intention_order_id`.

    Documented on the Create Intention response (read 2026-09-24). Read
    defensively, falling back to the order id Paymob also writes on each
    payment key, because a 2xx lacking both is a response nothing can be bound
    to and the caller treats it as a failure.
    """
    value = intention.get("intention_order_id")
    if isinstance(value, bool):
        value = None
    if value in (None, ""):
        keys = intention.get("payment_keys")
        if isinstance(keys, list) and keys and isinstance(keys[0], dict):
            value = keys[0].get("order_id")
    if value in (None, "") or isinstance(value, bool):
        return None
    return str(value)


def _is_integer_id(entry: int | str) -> bool:
    if isinstance(entry, bool):
        return False
    if isinstance(entry, int):
        return True
    return entry.isdigit()


def _is_email(value: str | None) -> bool:
    return bool(value) and _EMAIL_SHAPE.match(value or "") is not None


def _billing_block(*, email: str | None, name: str | None) -> dict[str, str]:
    """The billing block Paymob requires, with neutral stand-ins (BILL-22).

    The e-mail is sent as held and never replaced; a missing one is left empty
    so Paymob's own validation refuses a hosted checkout, and an automatic
    charge refuses itself before it gets this far.
    """
    first, _, last = (name or "").strip().partition(" ")
    return {
        "email": email or "",
        "first_name": first or UNKNOWN_FIRST_NAME,
        "last_name": last.strip() or UNKNOWN_LAST_NAME,
        "phone_number": UNKNOWN_PHONE,
    }


class PaymobProvider:
    """Creates Paymob intentions and authenticates Paymob callbacks."""

    def __init__(
        self,
        *,
        secret_key: str,
        public_key: str,
        hmac_secret: str,
        integration_ids: list[int | str],
        moto_integration_id: int | None = None,
        api_key: str | None = None,
        region: str = "egypt",
        notification_url: str | None = None,
        redirection_url: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
        callback_integration_ids: list[int] | None = None,
    ) -> None:
        if region not in REGIONS:
            raise ProviderError(f"Unknown Paymob region: {region}.")
        if not integration_ids:
            # An intention with no payment method is refused by Paymob, and
            # discovering that at the first customer is worse than at startup.
            raise ProviderError("At least one Paymob integration id is required.")

        self._secret_key = secret_key
        self._public_key = public_key
        self._hmac_secret = hmac_secret
        self._integration_ids = integration_ids
        # Separate from `integration_ids` on purpose. Those are the methods a
        # customer may choose at checkout; this one is never offered to anybody
        # - it exists solely so a renewal can be taken from a saved card, and
        # Paymob issues it as a distinct integration type.
        self._moto_integration_id = moto_integration_id
        # The integrations a *customer-facing* transaction may legitimately run
        # on (BILL-11): every numeric entry of `integration_ids`, plus any the
        # deployment names explicitly. An entry configured by name ("card")
        # has no id to compare with, which is what the explicit list is for;
        # with neither, the binding refuses rather than accepts anything.
        self._hosted_integration_ids = frozenset(
            {str(entry) for entry in integration_ids if _is_integer_id(entry)}
            | {str(entry) for entry in (callback_integration_ids or [])}
        )
        # The legacy API key, which is what the transaction-inquiry API takes -
        # not the secret key, and not interchangeable with it. Optional,
        # because a deployment can collect money perfectly well without being
        # able to ask afterwards what became of a charge; what it cannot then
        # do is reconcile one whose callback never arrived.
        self._api_key = api_key
        # The bearer token minted from it, with the moment it stops being
        # usable. In memory only, and never logged.
        self._auth: tuple[str, float] | None = None
        self._api_base, self._checkout_base = REGIONS[region]
        self._notification_url = notification_url
        self._redirection_url = redirection_url
        self._timeout = timeout_seconds
        # Only a test supplies one. Production leaves it `None` and gets
        # `build_guarded_client`; see `_client`.
        self._transport = transport

    @property
    def name(self) -> str:
        return PAYMOB_PROVIDER

    @property
    def mode(self) -> str | None:
        """`test` or `live`, read from the secret key; None when it does not say.

        Paymob documents that the keys decide the environment - there is no
        sandbox host - so the key is the only honest source. A key that
        declares neither leaves this None, and callback binding then refuses
        every transaction rather than guessing which environment it is in.
        """
        for mode in (TEST_MODE, LIVE_MODE):
            if f"sk_{mode}_" in self._secret_key:
                return mode
        return None

    def callback_binding_problem(self, event: CallbackEvent, *, automatic: bool) -> str | None:
        """Why a verified transaction cannot belong to this deployment (BILL-11).

        Two checks, both against configuration rather than against anything a
        caller controls:

        - **Integration.** An automatic renewal runs on the MOTO integration and
          nothing else; a customer's checkout runs on one of the customer-facing
          integrations. `integration_id` is inside the HMAC, and Test and Live
          integrations have different ids - so this is the check that actually
          stops a validly signed Test transaction settling a Live payment.
        - **Mode.** `is_live` must match the environment the keys declare.
          Paymob does not sign `is_live`, so on its own this is a guard against
          a misconfigured or mixed deployment rather than against an attacker;
          the integration check is the cryptographic one.

        Refunds and voids arrive on the same integration as the transaction
        they reverse, so the rule is the same for every event kind.
        """
        if event.integration_id is None:
            return "The callback named no integration."
        if automatic:
            if self._moto_integration_id is None or event.integration_id != str(
                self._moto_integration_id
            ):
                return f"Integration {event.integration_id} is not the MOTO integration."
        elif event.integration_id not in self._hosted_integration_ids:
            return f"Integration {event.integration_id} is not a configured checkout integration."

        mode = self.mode
        if mode is None:
            return "The deployment's Paymob mode cannot be determined from its keys."
        if event.is_live is None:
            return "The callback did not say whether it was live."
        if event.is_live != (mode == LIVE_MODE):
            return f"A {'live' if event.is_live else 'test'} callback reached a {mode} deployment."
        return None

    def __repr__(self) -> str:  # pragma: no cover - stops a key reaching a log
        return f"PaymobProvider(region={self._api_base!r})"

    async def create_checkout(self, request: CheckoutRequest) -> CheckoutSession:
        """Create an intention and build the URL the customer is sent to.

        The amount and currency come from the caller, which got them from the
        database - there is no path by which a request body reaches this.
        """
        body: dict[str, Any] = {
            "amount": _to_cents(request.amount),
            "currency": request.currency,
            # Exactly what was configured, in order, uninterpreted. Which
            # methods the customer is then offered is Paymob's decision from
            # this list - there is deliberately no branching here on card
            # versus wallet, because this integration does not know which an
            # entry is and does not need to.
            "payment_methods": list(self._integration_ids),
            # Ours, and quoted back to us as `merchant_order_id`. This is the
            # entire mapping from a callback to a payment row.
            "special_reference": request.reference,
            "items": [
                {
                    "name": request.description,
                    "amount": _to_cents(request.amount),
                    "quantity": 1,
                }
            ],
        }
        if request.metadata:
            body["extras"] = dict(request.metadata)
        if self._notification_url:
            body["notification_url"] = self._notification_url
        if self._redirection_url:
            body["redirection_url"] = self._redirection_url

        # Always sent, never conditionally: Paymob refuses an intention whose
        # billing block is missing a required key, so an empty one is not a
        # smaller request, it is a rejected one.
        body["billing_data"] = self._billing_data(request)

        payload = await self._post(INTENTION_PATH, body, operation=CHECKOUT)

        client_secret = payload.get("client_secret")
        intention_id = payload.get("id")
        if not isinstance(client_secret, str) or not client_secret:
            # A 2xx without the one field the whole flow needs. Treated as a
            # provider failure rather than parsed around: sending a customer to
            # a checkout URL built from a missing secret is a broken page and a
            # payment that can never arrive.
            raise ProviderError("Paymob did not return a client secret.")
        order_id = _intention_order_id(payload)
        if order_id is None:
            # Just as fatal, for a quieter reason. Every callback about this
            # payment is bound to this order (BILL-11) and a saved card finds
            # its workspace by it (BILL-04); a checkout without one could be
            # paid and never settle.
            raise ProviderError("Paymob did not return the intention's order id.")

        logger.info(
            "billing.paymob_intention_created",
            extra={
                "event": "billing.paymob_intention_created",
                "reference": request.reference,
                "intention_id": str(intention_id) if intention_id else None,
                "order_id": order_id,
                # Never the client secret: it is a bearer value for this
                # payment page, and a log is not where it belongs.
            },
        )
        return CheckoutSession(
            redirect_url=self.checkout_url(client_secret),
            provider_reference=str(intention_id) if intention_id else request.reference,
            order_reference=order_id,
            mode=self.mode,
        )

    def checkout_url(self, client_secret: str) -> str:
        """The documented Unified Checkout URL for this region.

        Built from configuration and the provider's own secret, with no caller
        input anywhere in it - the same rule the emailed links follow.
        """
        return (
            f"{self._checkout_base}/?publicKey={self._public_key}" f"&clientSecret={client_secret}"
        )

    @staticmethod
    def _billing_data(request: CheckoutRequest) -> dict[str, str]:
        """The billing block Paymob requires, filled from what we actually hold.

        Paymob validates this object rather than treating it as decoration: an
        intention carrying a partial one is refused with
        `{"billing_data":{"phone_number":["This field is required."]}}` - which
        is how this was found, against the live test API, after a version that
        sent only the fields we had was accepted by every mocked test.

        So the required keys are always present. Where the account holds a real
        value it is sent; where it does not, `NOT_COLLECTED` stands in.

        That placeholder is a deliberate reversal of what this method used to
        do, and the reasoning has changed with the facts. Declining to invent
        values is right for *optional* fields - it keeps fiction off somebody
        else's systems. It is not available for required ones: the choice there
        is a placeholder or no card payments at all. The string is spelled to
        be unmistakable in Paymob's dashboard, so nobody reading a transaction
        mistakes it for a customer's real telephone number. Paymob's own
        documented example fills these with `"dumy"`, and their callback sample
        ships `"NA"`, so a placeholder is the convention rather than an abuse.

        Wasla collects no address and no telephone number for a billing
        contact, and this is not the place to start: an address field here
        would be a data-protection question, not a payments one.

        **The e-mail is never a placeholder** (BILL-05). Paymob validates it,
        and a hosted checkout without a real address is the account holder's
        problem to see, not something to paper over. An automatic charge
        refuses to be built without one - see `charge_saved_method`.
        """
        return _billing_block(email=request.customer_email, name=request.customer_name)

    def _redacted(self, text: str) -> str:
        """This deployment's own secrets taken back out of a provider's text.

        Paymob quotes the request back in its error bodies, and a provider
        error is carried into an exception message and from there into a log
        and possibly into an operator's screen. Truncating the body bounds how
        much comes back; it does nothing about *what*, because a credential
        echoed in the first two hundred characters survives truncation intact.

        Only values this process holds are removed, which is the only thing
        that can be done reliably - a general secret-shaped-string scrubber
        would be guessing. Both are checked because an error about the wrong
        key is exactly the error most likely to quote it.
        """
        # The inquiry token travels in a request body now, so an error quoting
        # that body could carry it back out.
        bearer = self._auth[0] if self._auth is not None else None
        for secret in (self._secret_key, self._hmac_secret, self._api_key, bearer):
            if secret and secret in text:
                text = text.replace(secret, "[redacted]")
        return text

    def _client(self) -> httpx.AsyncClient:
        """The HTTP client every Paymob call uses.

        `build_guarded_client`, the same constructor OpenAI, WhatsApp and Google
        use, so the answer to "which outbound clients are guarded?" is "all of
        them" rather than a list that goes stale (SEC-08). This integration was
        the stale entry: it built a bare `httpx.AsyncClient`, and it is the one
        request that carries the Paymob secret key.

        The URLs are constants from `REGIONS`, so the exposure this closes is
        narrow - a hijacked or poisoned resolver for `accept.paymob.com` and its
        regional siblings. Narrow is not the same as absent, and the guard
        costs nothing: it resolves once, refuses any answer that is not
        publicly routable, and connects to the address it judged rather than to
        a name that can change its mind between the check and the socket.

        What the guard is **not** is a retry policy. It adds no attempts, and
        deliberately: `_post` creates payment intentions and charges saved
        cards, and a transparent retry after a timeout would turn one payment
        request into two financial operations. Retryability stays a *label* on
        `ProviderError` for a caller with idempotency to decide about.

        Redirects stay off, which is the `httpx` default and also what
        `GuardedTransport` assumes - it validates one hop, so a client that
        followed redirects by itself would follow the second one unjudged.
        Paymob's API endpoints are JSON POSTs and do not redirect.

        A `transport` is supplied only by tests, which need a mock socket
        rather than a real one. Production never passes it, so the guarded path
        is the only path a deployment can take.
        """
        timeout = httpx.Timeout(self._timeout)
        if self._transport is not None:
            return httpx.AsyncClient(timeout=timeout, transport=self._transport)
        return build_guarded_client(timeout=timeout)

    async def _post(
        self,
        path: str,
        body: dict[str, Any],
        *,
        operation: str,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """One JSON POST - see `_request`."""
        return await self._request("POST", path, body, operation=operation, headers=headers)

    async def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        *,
        operation: str,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """One JSON request, with the credential in exactly one place.

        POST for everything but the transaction read, which is a GET with no
        body (`inquire_transaction`).

        `headers` replaces the default `Token <secret_key>` authorization
        rather than adding to it, and only the inquiry path passes it: that
        API takes a bearer token minted from a different credential, and
        sending both would put two secrets on one request.

        Every failure leaves as a `ProviderError` with the body truncated:
        Paymob quotes the request back in its errors, and this request carries
        the secret key.

        A destination the guard refuses leaves as a `ProviderError` too, and
        **not** as `UnsafeUrlError`. That exception is deliberately not a
        `WaslaError`, so left uncaught it reaches the unhandled-error handler
        and becomes a 500 - which is the wrong report for "this deployment
        cannot safely reach its payment provider", and it would be raised from
        inside a route. `GoogleOAuthClient.exchange` makes the same catch for
        the same reason. What the caller learns is that Paymob could not be
        reached; which address was refused stays out of the message, following
        the argument `app/shared/security/net.py` gives for keeping it out of its own log
        line.
        """
        url = f"{self._api_base}{path}"
        # Observed here because this is where the outcome is already
        # distinguished: a timeout, a refused destination, a 429 and a 4xx are
        # four different operational problems and only this method can tell
        # them apart. Nothing about the *money* is a label - not the amount,
        # not the currency, not the reference - because a payment's value is
        # what a metric label domain must never be keyed on.
        #
        # Timed from here, before the client is built, so the duration includes
        # connecting: that is where a payment provider which has become
        # unreachable spends its time, and it is the failure whose shape an
        # operator most needs to see.
        call = ProviderCall(provider=Provider.PAYMOB, operation=operation)
        try:
            async with self._client() as client:
                response = await client.request(
                    method,
                    url,
                    json=body,
                    headers={
                        **(
                            {"Authorization": f"Token {self._secret_key}"}
                            if headers is None
                            else headers
                        ),
                        "Content-Type": "application/json",
                    },
                )
        except httpx.TimeoutException as error:
            # No answer, so the request may well have been carried out.
            # Retryable, and safe to retry: an intention is keyed on our own
            # unique reference, and a refund is guarded by the reference stored
            # before one is believed to have happened.
            await call.record(CallOutcome.UNAVAILABLE)
            raise ProviderError("Paymob did not respond in time.", retryable=True) from error
        except UnsafeUrlError as error:
            # The guarded transport refused the destination: a Paymob host that
            # resolved to an address inside the deployment network, or a base
            # URL that is not https. Not retryable, and that is the difference
            # from the branch below - nothing was sent, and sending it again
            # produces the same refusal, because this is a statement about
            # where the request was pointed rather than about the network.
            logger.error(
                "billing.paymob_destination_refused",
                extra={
                    # No address and no host. The refusal is the thing being
                    # probed for, so the log must not become the oracle.
                    "event": "billing.paymob_destination_refused",
                    "reason": type(error).__name__,
                },
            )
            await call.record(CallOutcome.FAILURE)
            raise ProviderError("Paymob could not be reached.") from error
        except httpx.HTTPError as error:
            # Deliberately not interpolating the error: httpx puts the request
            # URL in it, and a future signed URL would end up in a log.
            await call.record(CallOutcome.UNAVAILABLE)
            raise ProviderError("Paymob could not be reached.", retryable=True) from error

        if response.status_code >= 400:
            # 5xx is their failure and may pass; 4xx is a statement about this
            # request - wrong credentials, an unknown integration, an amount
            # they will not take - and sending it again changes nothing. 429 is
            # grouped with the first: it is an explicit "later".
            retryable = response.status_code >= 500 or response.status_code == 429
            detail = self._redacted(response.text[:MAX_ERROR_LENGTH])
            logger.warning(
                "billing.paymob_rejected",
                extra={
                    "event": "billing.paymob_rejected",
                    "status_code": response.status_code,
                    "retryable": retryable,
                },
            )
            await call.record(
                CallOutcome.RATE_LIMITED
                if response.status_code == RATE_LIMITED_STATUS
                else CallOutcome.FAILURE
            )
            raise ProviderError(
                f"Paymob refused the request ({response.status_code}): {detail}",
                retryable=retryable,
                provider_status=response.status_code,
            )

        try:
            payload = response.json()
        except ValueError as error:
            # A 2xx we cannot read. Not retryable: the same request produces
            # the same unreadable answer.
            await call.record(CallOutcome.FAILURE)
            raise ProviderError("Paymob returned a response that was not JSON.") from error
        if not isinstance(payload, dict):
            raise ProviderError("Paymob returned a response of an unexpected shape.")
        await call.record(CallOutcome.SUCCESS)
        return payload

    def verify_callback(
        self,
        *,
        payload: bytes,
        signature: str | None,
    ) -> CallbackEvent:
        """Authenticate a processed-transaction callback and read it.

        Fails closed on every path. A missing signature, a body that is not
        JSON, a body that is not a transaction, and a signature that does not
        match all raise - there is no branch that returns an event for input
        this could not authenticate.

        The comparison is `secrets_match` (constant-time, over bytes, so a
        non-ASCII value is a mismatch rather than a crash), and a near-miss takes the same
        time as a wild guess. A byte-at-a-time equality check against a
        128-character hex digest is a genuinely practical oracle over enough
        requests.
        """
        if not signature:
            raise CallbackVerificationError("The callback carried no signature.")

        transaction = _callback_object(payload, expected="TRANSACTION")

        expected = hmac_signature(transaction, secret=self._hmac_secret)
        if not secrets_match(expected, signature):
            # Neither digest is logged. A rejected signature is worth knowing
            # about; the value that would have matched is not something to
            # write down next to the value that did not.
            raise CallbackVerificationError("The callback signature did not match.")

        return self._event(transaction)

    @staticmethod
    def _event(transaction: dict[str, Any]) -> CallbackEvent:
        """Translate a verified transaction into the billing vocabulary.

        Two judgements, and both decide whether money is believed to have
        moved.

        **What is being reported.** The reversal flags win over the success
        flags, because `is_refunded` arrives on a transaction that *did*
        succeed - the documentation is explicit that a refund produces
        callbacks for the parent transaction carrying `is_refunded: true`, and
        that transaction still says `success: true` because it did succeed
        before the money was given back. Reading `success` first would file a
        refund as another collection and settle the invoice twice.

        **Whether a success is a success.** Deliberately strict: `success` true
        while `pending` is also true is a transaction still in flight, and
        treating it as collected would activate a subscription for money that
        has not moved. Everything that is neither a clean success nor still in
        progress is a failure, because a payment that is neither did not
        happen.

        **A refund transaction is never a collection** (PAY-E2E-03). Paymob
        records each refund as a transaction of its own - `is_refund: true`,
        `success: true`, `parent_transaction` naming the payment - and
        Transaction Inquiry answers with the *latest* transaction of an order,
        so after a refund it answers with that child. Its `success` is the
        refund's success. It is read first, before any success flag, and
        comes out as a reversal child that moves no money on its own. A
        transaction with a parent that is not flagged as a reversal of itself
        is treated the same way: this integration never authorises and
        captures separately, so no payment of ours is ever a child of another.

        The event id pairs the transaction with the state - see
        `CallbackEvent.event_id` - and, for a reversal of the collecting
        transaction, with the cumulative total returned (PAY-E2E-01).
        """
        success = bool(transaction.get("success"))
        pending = bool(transaction.get("pending"))
        error_occured = bool(transaction.get("error_occured"))
        parent = transaction.get("parent_transaction")
        has_parent = bool(transaction.get("has_parent_transaction")) or parent not in (None, "")

        child = False
        if transaction.get("is_void"):
            kind, child = EventKind.VOIDED, True
        elif transaction.get("is_refund"):
            kind, child = EventKind.REFUNDED, True
        elif transaction.get("is_voided"):
            kind = EventKind.VOIDED
        elif transaction.get("is_refunded"):
            kind = EventKind.REFUNDED
        elif has_parent:
            kind, child = EventKind.REFUNDED, True
        elif success and not pending and not error_occured:
            kind = EventKind.SUCCEEDED
        elif pending and not error_occured:
            kind = EventKind.PENDING
        else:
            kind = EventKind.FAILED

        order = transaction.get("order")
        reference = order.get("merchant_order_id") if isinstance(order, dict) else None
        # Signed (it is `order.id` in the HMAC field list), unlike the
        # `merchant_order_id` beside it - which is why settlement binds on this.
        order_id = order.get("id") if isinstance(order, dict) else None
        integration = transaction.get("integration_id")
        is_live = transaction.get("is_live")

        transaction_id = str(transaction.get("id"))
        refunded_cents = transaction.get("refunded_amount_cents")
        cumulative_cents = (
            refunded_cents
            if isinstance(refunded_cents, int) and not isinstance(refunded_cents, bool)
            else None
        )

        failure_reason: str | None = None
        if kind is EventKind.FAILED:
            data = transaction.get("data")
            if isinstance(data, dict):
                message = data.get("message")
                if isinstance(message, str):
                    failure_reason = message[:MAX_FAILURE_REASON_LENGTH]

        event_id = f"{transaction_id}:{kind.value}"
        if kind in (EventKind.REFUNDED, EventKind.VOIDED) and not child:
            # One event per cumulative state of the parent (PAY-E2E-01). A
            # void carries no refunded total and reverses everything, so its
            # state is the whole amount.
            amount_cents = transaction.get("amount_cents")
            state = cumulative_cents if cumulative_cents else amount_cents
            event_id = f"{event_id}:{state}"

        return CallbackEvent(
            event_id=event_id,
            reference=str(reference) if reference else None,
            kind=kind,
            status=_STATUS_FOR_KIND[kind],
            amount=_from_cents(transaction.get("amount_cents")),
            currency=str(transaction.get("currency") or ""),
            provider_transaction_id=transaction_id,
            parent_transaction_id=str(parent) if parent else None,
            # None rather than zero when absent, so a caller can tell "the
            # provider did not say" from "the provider says nothing has been
            # given back". The documented sample carries null on a fresh
            # payment. A refund child's own figure is always 0 - the running
            # total lives on the parent - so it is never read as one.
            refunded_amount=(
                _from_cents(cumulative_cents)
                if cumulative_cents is not None and not child
                else None
            ),
            failure_reason=failure_reason,
            order_id=str(order_id) if order_id not in (None, "") else None,
            integration_id=(
                str(integration)
                if integration not in (None, "") and not isinstance(integration, bool)
                else None
            ),
            is_live=is_live if isinstance(is_live, bool) else None,
            reversal_child=child,
        )

    @property
    def can_charge_saved_methods(self) -> bool:
        """Whether this deployment can debit a card with nobody present.

        True only when a Moto integration id is configured, because Paymob
        gates merchant-initiated transactions on one: the MIT documentation
        states the intention must use a Moto card integration, and the
        Subscriptions Module says the same of a subscription plan.

        A Moto integration is issued by Paymob per merchant and cannot be
        created from the dashboard alongside the ordinary card types, so this
        being False is an account fact rather than a mistake in configuration.
        Renewals fall back to invoicing the customer, which is how this product
        billed before saved cards existed.
        """
        return self._moto_integration_id is not None

    def verify_token_callback(
        self,
        *,
        payload: bytes,
        signature: str | None,
    ) -> SavedPaymentMethod:
        """Authenticate a saved-card notification and read the card out of it.

        Arrives at the same endpoint as a transaction callback, distinguished
        by `type: "TOKEN"`, and signed over a different set of fields - so it
        cannot be verified by `verify_callback` and must not be, since a
        signature checked against the wrong field list is not a check.

        Fails closed on every path, exactly as the transaction one does.
        """
        document = _callback_object(payload, expected="TOKEN")
        expected = token_hmac_signature(document, secret=self._hmac_secret)
        if not signature or not secrets_match(expected, signature):
            raise CallbackVerificationError("The card token signature did not match.")

        token = document.get("token")
        if not isinstance(token, str) or not token:
            raise CallbackVerificationError("The card token callback carried no token.")

        return SavedPaymentMethod(
            token=token,
            provider_token_id=str(document.get("id") or ""),
            # The provider's own masking. Four digits, never a card number -
            # see `PaymentMethod`, which has nowhere to put one.
            masked_pan=_optional_str(document.get("masked_pan")),
            brand=_optional_str(document.get("card_subtype")),
            # Ties the card to the checkout that saved it, which is how it is
            # matched to a workspace.
            order_reference=_optional_str(document.get("order_id")),
            email=_optional_str(document.get("email")),
        )

    async def charge_saved_method(self, request: SavedMethodCharge) -> str:
        """Debit a saved card, in the two documented steps.

        An intention against the Moto integration, then the pay request
        carrying the card token and the payment token that intention returned.
        The *outcome* is not here: it arrives at the callback endpoint like any
        other payment, which is why this returns the provider's reference and
        nothing about success.

        **Only the second request can move money**, and a failure in the first
        leaves as `ChargeNotSentError` so a caller can tell the two apart.
        Without that distinction every failed intention would have to be
        treated as a card that may have been debited, and the invoice behind it
        would wait for a lookup about a request that provably never left
        (ADR-088).
        """
        if self._moto_integration_id is None:
            raise RecurringUnavailableError(
                "This Paymob account has no Moto integration, which is what "
                "merchant-initiated charges require."
            )
        if not _is_email(request.customer_email):
            # Paymob refuses a MOTO intention whose billing e-mail is not an
            # address - the real Test API answered 400 to `NOT_COLLECTED`, and
            # every automatic renewal failed on it (BILL-05). Refused here,
            # before anything is sent, and as a *permanent* refusal: retrying
            # changes nothing until somebody fixes the workspace's owner.
            raise ChargeNotSentError(
                "The workspace has no billing e-mail to send with the charge.",
                provider_status=422,
            )

        try:
            intention = await self._post(
                INTENTION_PATH,
                {
                    "amount": _to_cents(request.amount),
                    "currency": request.currency,
                    "payment_methods": [self._moto_integration_id],
                    "special_reference": request.reference,
                    "items": [
                        {
                            "name": request.description,
                            "amount": _to_cents(request.amount),
                            "quantity": 1,
                        }
                    ],
                    "billing_data": _billing_block(
                        email=request.customer_email,
                        name=request.customer_name,
                    ),
                    **(
                        {"notification_url": self._notification_url}
                        if self._notification_url
                        else {}
                    ),
                },
                operation=MOTO_INTENTION,
            )
        except ProviderError as error:
            # Nothing financial has happened yet: creating an intention
            # describes a payment, it does not take one. Re-raised with the
            # same message and the same retryability so only the *class*
            # changes, which is the one thing the caller needs.
            raise ChargeNotSentError(
                str(error), retryable=error.retryable, provider_status=error.provider_status
            ) from error

        payment_token = _first_payment_key(intention)
        if payment_token is None:
            raise ChargeNotSentError("Paymob did not return a payment token for the saved card.")

        if request.on_prepared is not None:
            # The identifiers the callback will be bound to, made durable by
            # the caller *before* the request that moves money (BILL-11). A
            # failure here is still before the pay request, so it leaves as
            # "not sent" like everything else in this half.
            intention_id = intention.get("id")
            try:
                await request.on_prepared(
                    PreparedCharge(
                        intention_reference=str(intention_id) if intention_id else None,
                        order_reference=_intention_order_id(intention),
                    )
                )
            except Exception as error:
                raise ChargeNotSentError(
                    "The charge could not be recorded before it was sent.",
                    retryable=True,
                ) from error

        paid = await self._post(
            PAY_PATH,
            {
                "source": {"identifier": request.token, "subtype": "TOKEN"},
                "payment_token": payment_token,
            },
            operation=SAVED_CARD_CHARGE,
        )

        reference = paid.get("id")
        if reference is None:
            raise ProviderError("Paymob did not identify the saved-card transaction.")

        logger.info(
            "billing.paymob_saved_method_charged",
            extra={
                "event": "billing.paymob_saved_method_charged",
                "reference": request.reference,
                "transaction_id": str(reference),
                # Never the card token: it is a bearer value for charging that
                # card, and a log is not where it belongs.
            },
        )
        return str(reference)

    @property
    def can_inquire(self) -> bool:
        """Whether this deployment holds what the transaction lookup needs.

        A different credential from every other call here: Paymob's inquiry
        API takes the legacy API key and a bearer token minted from it, not
        the secret key. So a perfectly working checkout integration may be
        unable to ask what became of a charge, and that is a configuration
        fact rather than a fault.

        False is a supported state. An attempt whose outcome is unknown stays
        unknown, no card is charged again, and the backlog is a metric an
        operator can see - see `PaymentReconciler`.
        """
        return self._api_key is not None

    async def inquire_charge(self, reference: str) -> ChargeInquiry:
        """Ask Paymob what became of the charge sent under our own reference.

        Two documented requests: a bearer token minted from the API key, then
        the inquiry keyed on `merchant_order_id` - which is the
        `special_reference` this system sent, which is the payment id. The
        question is therefore asked about an identifier we generated and
        committed before Paymob could move anything.

        **Nothing here raises for an unreachable provider or an unknown
        reference.** Both are answers, and they are opposite ones: a provider
        that is down must never be read as a provider that never received the
        request, because that reading re-charges every card in flight during
        an outage. An exception would flatten them at the first `except`, so
        they leave as verdicts instead.

        A transaction that is found is translated by `_event` - the same
        function that reads a callback - so that what Paymob says on a lookup
        and what Paymob says on a webhook cannot come to mean different
        things, and so both go through one settlement path.
        """
        if self._api_key is None:
            return ChargeInquiry(verdict=InquiryVerdict.UNSUPPORTED)

        try:
            token = await self._auth_token()
            payload = await self._post(
                INQUIRY_PATH,
                # `auth_token` in the body is the current documented contract
                # ("Transaction Inquiry by Order ID or Reference", last updated
                # 2026-06-28). The bearer header is what Paymob's Postman
                # collection sent and what the real Test API accepted on
                # 2026-09-04; both carry the same short-lived token, so
                # sending both keeps either reading of the contract working.
                {"auth_token": token, "merchant_order_id": reference},
                operation=INQUIRY,
                headers={"Authorization": f"Bearer {token}"},
            )
        except ProviderError as error:
            if error.retryable:
                # No answer. Explicitly not "no transaction".
                return ChargeInquiry(verdict=InquiryVerdict.UNREACHABLE)
            if self._is_absent(error):
                return ChargeInquiry(verdict=InquiryVerdict.NOT_FOUND)
            # A refusal that is neither. Wrong credential, an API this
            # merchant does not have - operationally a thing to fix, and never
            # a licence to charge again, so it reads as "learned nothing".
            logger.warning(
                "billing.paymob_inquiry_refused",
                extra={"event": "billing.paymob_inquiry_refused"},
            )
            return ChargeInquiry(verdict=InquiryVerdict.UNREACHABLE)

        transaction = self._inquiry_transaction(payload)
        if transaction is None:
            # A 200 describing no transaction: the order exists, or does not,
            # and either way nothing has been charged under it yet.
            return ChargeInquiry(verdict=InquiryVerdict.NOT_FOUND)

        event = self._event(transaction)
        if event.reversal_child:
            # The latest transaction on the order is a refund (PAY-E2E-03).
            # What matters is the payment it reverses and how much of it has
            # gone back, so the answer is the parent, read by its own id.
            return await self._parent_of(event)
        if event.kind is EventKind.PENDING:
            return ChargeInquiry(verdict=InquiryVerdict.PENDING, event=event)
        return ChargeInquiry(verdict=InquiryVerdict.ANSWERED, event=event)

    async def _parent_of(self, child: CallbackEvent) -> ChargeInquiry:
        """The collecting transaction a refund child reverses, as an inquiry answer.

        The parent is named by the child, which Paymob signed into nothing we
        can check here - so it is bound: it must be on the same order, and it
        must itself say it was reversed. Anything else is two provider
        statements that do not agree yet, and the honest answer is "ask
        again" (`PENDING`), never the parent's `success` read as a collection
        of money that is on its way back.
        """
        parent_id = child.parent_transaction_id
        if not parent_id:
            return ChargeInquiry(verdict=InquiryVerdict.UNREACHABLE)
        answer = await self.inquire_transaction(parent_id)
        if not answer.answered or answer.event is None:
            return ChargeInquiry(
                verdict=(
                    InquiryVerdict.UNREACHABLE
                    if answer.verdict is InquiryVerdict.NOT_FOUND
                    else answer.verdict
                )
            )
        parent = answer.event
        if parent.reversal_child or parent.order_id != child.order_id:
            logger.warning(
                "billing.paymob_refund_parent_unbound",
                extra={
                    "event": "billing.paymob_refund_parent_unbound",
                    "transaction_id": child.provider_transaction_id,
                    "parent_transaction_id": parent_id,
                },
            )
            return ChargeInquiry(verdict=InquiryVerdict.UNREACHABLE)
        if not parent.is_reversal:
            return ChargeInquiry(verdict=InquiryVerdict.PENDING)
        return ChargeInquiry(verdict=InquiryVerdict.ANSWERED, event=parent)

    async def inquire_transaction(self, transaction_id: str) -> ChargeInquiry:
        """Describe one Paymob transaction by its id.

        `GET /api/acceptance/transactions/{id}` with the inquiry bearer token -
        the read Paymob's Transaction Inquiry section documents by transaction
        id, verified against the real Test API on 2026-09-27: for a payment
        refunded twice it answered with the payment itself, `is_refunded:
        true` and `refunded_amount_cents` the running total. That object is
        exactly what a refund callback carries, so it is translated by `_event`
        and applied by the same reversal path.

        Same verdicts as `inquire_charge`, and the same refusal to raise for an
        outage. Only ever asked about an id this system recorded or that the
        provider named as a parent; never a list.
        """
        if self._api_key is None:
            return ChargeInquiry(verdict=InquiryVerdict.UNSUPPORTED)
        if not transaction_id.isdigit():
            return ChargeInquiry(verdict=InquiryVerdict.NOT_FOUND)
        try:
            token = await self._auth_token()
            payload = await self._request(
                "GET",
                f"{TRANSACTION_PATH}{transaction_id}",
                None,
                operation=TRANSACTION_INQUIRY,
                headers={"Authorization": f"Bearer {token}"},
            )
        except ProviderError as error:
            if error.retryable:
                return ChargeInquiry(verdict=InquiryVerdict.UNREACHABLE)
            if self._is_absent(error):
                return ChargeInquiry(verdict=InquiryVerdict.NOT_FOUND)
            logger.warning(
                "billing.paymob_transaction_inquiry_refused",
                extra={"event": "billing.paymob_transaction_inquiry_refused"},
            )
            return ChargeInquiry(verdict=InquiryVerdict.UNREACHABLE)

        transaction = self._inquiry_transaction(payload)
        if transaction is None or str(transaction.get("id")) != transaction_id:
            # An answer about some other transaction is not an answer.
            return ChargeInquiry(verdict=InquiryVerdict.NOT_FOUND)
        event = self._event(transaction)
        if event.kind is EventKind.PENDING:
            return ChargeInquiry(verdict=InquiryVerdict.PENDING, event=event)
        return ChargeInquiry(verdict=InquiryVerdict.ANSWERED, event=event)

    async def _auth_token(self) -> str:
        """A bearer token for the inquiry API, minted from the API key.

        Cached for less than its documented hour, because a pass that starts
        near the end of one would otherwise fail halfway through on an expiry
        it could have avoided. Held in memory only: it is a bearer credential
        with a short life, and a database is a worse place for it than a
        process that will be restarted anyway.
        """
        now = time.monotonic()
        cached = self._auth
        if cached is not None and cached[1] > now:
            return cached[0]

        # No `Authorization` header: this request *is* the authentication, and
        # sending the secret key with it would put a second credential on a
        # call that does not need one.
        payload = await self._post(
            INQUIRY_AUTH_PATH,
            {"api_key": self._api_key},
            operation=INQUIRY_AUTH,
            headers={},
        )
        token = payload.get("token")
        if not isinstance(token, str) or not token:
            raise ProviderError("Paymob did not return an inquiry token.")
        self._auth = (token, now + AUTH_TOKEN_LIFETIME_SECONDS)
        return token

    @staticmethod
    def _inquiry_transaction(payload: dict[str, Any]) -> dict[str, Any] | None:
        """The transaction object out of an inquiry response, if there is one.

        Paymob answers with the transaction itself. Read defensively and
        through one field that must be present - a body with no `id` is not a
        transaction whatever else it contains, and reading a shapeless
        response as "found" would settle an invoice on nothing.
        """
        if payload.get("id") is None:
            return None
        return payload

    @staticmethod
    def _is_absent(error: ProviderError) -> bool:
        """Whether a refusal means "no such reference" rather than something else.

        Paymob answers 404 for an order it has no record of. Matched on the
        status this integration writes into the message itself rather than on
        provider prose, so a reworded error body cannot silently turn "we have
        never heard of this" into "we could not tell", or the reverse.
        """
        return "(404)" in str(error)

    async def inquire_saved_method(self, order_reference: str) -> SavedPaymentMethod | None:
        """The card saved under one of our orders, if Paymob has one (spec: BILL-04).

        Card Token Inquiry by order id. The recovery path for a TOKEN callback
        that never arrived - the authenticated callback stays primary, and this
        is only asked about an order this system created and recorded.

        None for "no card on that order" and for anything that cannot be
        answered: a missing inquiry credential, a refusal, an unreachable
        provider. Recovery is best effort; a card that is not recovered is a
        customer invoiced by e-mail, never a charge.
        """
        if self._api_key is None:
            return None
        try:
            order_id: int | str = int(order_reference)
        except ValueError:
            return None
        try:
            token = await self._auth_token()
            payload = await self._post_any(
                CARD_TOKEN_INQUIRY_PATH,
                {"auth_token": token, "order_id": order_id},
                operation=CARD_TOKEN_INQUIRY,
            )
        except ProviderError as error:
            if self._is_absent(error):
                # Paymob answers 404 "No card tokens found for this order" for
                # every checkout where the customer did not save the card -
                # observed on the real Test API. That is the ordinary answer,
                # not a failure worth a warning.
                return None
            logger.warning(
                "billing.paymob_card_token_inquiry_failed",
                extra={"event": "billing.paymob_card_token_inquiry_failed"},
            )
            return None

        entries = payload if isinstance(payload, list) else [payload]
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("type") != "TOKEN":
                continue
            obj = entry.get("obj")
            if not isinstance(obj, dict):
                continue
            if str(obj.get("order_id")) != str(order_reference):
                # Paymob answering about a different order is not a card for
                # this one, however the lookup went.
                continue
            card = obj.get("token")
            if not isinstance(card, str) or not card:
                continue
            return SavedPaymentMethod(
                token=card,
                provider_token_id=str(obj.get("id") or ""),
                masked_pan=_optional_str(obj.get("masked_pan")),
                brand=_optional_str(obj.get("card_subtype")),
                order_reference=_optional_str(obj.get("order_id")),
                email=_optional_str(obj.get("email")),
            )
        return None

    async def _post_any(self, path: str, body: dict[str, Any], *, operation: str) -> Any:
        """A POST whose 2xx body may be a list - Card Token Inquiry answers with one.

        `_post` insists on an object because every other response here is
        one; rather than loosen that for every caller, the one endpoint that
        answers with an array wraps its body so `_post`'s handling of errors,
        redaction and metrics applies unchanged.
        """
        call = ProviderCall(provider=Provider.PAYMOB, operation=operation)
        try:
            async with self._client() as client:
                response = await client.post(
                    f"{self._api_base}{path}",
                    json=body,
                    headers={"Content-Type": "application/json"},
                )
        except httpx.HTTPError as error:
            await call.record(CallOutcome.UNAVAILABLE)
            raise ProviderError("Paymob could not be reached.", retryable=True) from error
        except UnsafeUrlError as error:
            await call.record(CallOutcome.FAILURE)
            raise ProviderError("Paymob could not be reached.") from error
        if response.status_code >= 400:
            await call.record(CallOutcome.FAILURE)
            raise ProviderError(
                f"Paymob refused the request ({response.status_code}).",
                retryable=response.status_code >= 500 or response.status_code == 429,
                provider_status=response.status_code,
            )
        try:
            payload = response.json()
        except ValueError as error:
            await call.record(CallOutcome.FAILURE)
            raise ProviderError("Paymob returned a response that was not JSON.") from error
        await call.record(CallOutcome.SUCCESS)
        return payload

    async def refund(self, request: RefundRequest) -> RefundOutcome:
        """Reverse a collected payment through the documented refund endpoint.

        `POST /api/acceptance/void_refund/refund`, authenticated with the
        secret key, taking the transaction id and an amount in cents. The
        response is a *new* transaction - the reversal - and its id is what a
        later callback about this refund carries.

        Void is not attempted as a fallback. Paymob documents a separate
        endpoint for reversing a transaction that has not settled yet, and
        choosing between the two from an error body would mean guessing at
        response codes this integration has never seen. A refund the provider
        refuses surfaces as a `ProviderError` carrying its reason, which is a
        state an operator can act on.
        """
        payload = await self._post(
            REFUND_PATH,
            {
                "transaction_id": request.transaction_reference,
                "amount_cents": _to_cents(request.amount),
            },
            operation=REFUND,
        )

        reversal_id = payload.get("id")
        if reversal_id is None:
            raise ProviderError("Paymob did not identify the refund transaction.")
        if payload.get("success") is False:
            # A 200 that says it did not work. Treated as a refusal rather than
            # read past: recording a refund the provider declined would tell a
            # customer their money is coming back when it is not.
            raise ProviderError("Paymob refused the refund.")

        logger.info(
            "billing.paymob_refund_accepted",
            extra={
                "event": "billing.paymob_refund_accepted",
                "transaction_id": request.transaction_reference,
                "refund_transaction_id": str(reversal_id),
            },
        )
        return RefundOutcome(
            provider_reference=str(reversal_id),
            amount=request.amount,
            pending=bool(payload.get("pending")),
        )
