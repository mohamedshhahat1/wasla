"""What a provider did with a send, as the types a caller acts on.

These used to live in the WhatsApp client (OMNI-020), and nothing about them is
WhatsApp's: every provider Wasla will ever send through can refuse a request
before reading it, refuse the credential, or fail in a way nobody can see past.
The distinctions are ADR-093's and they decide what may happen next:

| Type | Delivered? | May the caller send again? |
| --- | --- | --- |
| `SendNotAttemptedError` | provably not | yes, as a new message |
| `ProviderConnectionRefusedError` | provably not | not until the connection is fixed |
| `ProviderAuthError` | provably not | not until the credential is fixed |
| `UncertainDeliveryError` | unknown | **never** on its own initiative |
| `RateLimitedError` (core) | provably not | later |

An adapter maps its provider's failures onto these and nothing else. The WhatsApp
client re-exports them under their old import path, so every `isinstance` and
`except` written against it still holds - they are the same classes.

Retry classification in the workers is by these types and never by message
text, which is what keeps a provider's error prose out of every decision.
"""

from __future__ import annotations

from app.shared.exceptions import ExternalServiceError, RateLimitedError


class SendNotAttemptedError(ExternalServiceError):
    """The request provably never reached the provider, or was read and declined.

    Raised only where nothing can have been delivered: a connection that was
    never established, or a rejection issued before the message was read. The
    caller may record the send as undelivered and, if it wants to, make a new
    one - which is a decision it cannot safely take after any other failure
    (ADR-093).

    `provider_code` is the provider's own numeric error code when it named one
    - Meta's 132000, 131049 and the rest. A published, fixed vocabulary, so it
    is safe to record and act on where the provider's prose is not (CMP-05,
    CMP-06, ADR-139).
    """

    def __init__(self, message: str | None = None, *, provider_code: int | None = None) -> None:
        super().__init__(message)
        self.provider_code = provider_code


class RecipientOptedOutError(SendNotAttemptedError):
    """The provider refused the send because the person stopped marketing messages.

    WhatsApp's 131050 ("chosen to stop receiving marketing messages ... Don't
    retry"). Nothing was delivered; and it is consent evidence the contact's
    record should carry, so the next campaign does not try again (OMNI-046).
    """

    message = "The customer has stopped receiving marketing messages."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message, provider_code=131050)


class ProviderUnreachableError(SendNotAttemptedError):
    """The provider could not be reached at all: no request was written (CMP-07).

    A refused or failed connection, a name that did not resolve. Provably
    nothing was delivered, and nothing about this recipient caused it: every
    other recipient meets the same outage. A bulk sender waits for it to pass
    rather than spending each recipient's attempts on it, which is how a Meta
    outage used to cost a campaign its whole audience (audit P06: 27 requests,
    everyone failed after three attempts).
    """

    message = "The provider could not be reached."


class PairRateLimitedError(RateLimitedError):
    """The provider's limit on one sender and one recipient pair (CMP-18).

    WhatsApp's 131056: too many messages from this number to this person in a
    short time; "messages to other numbers aren't affected". Provably not
    delivered. A bulk sender defers this one person and goes on with the rest
    rather than stopping the campaign and retrying the same person every
    window (audit P06: head-of-line block).
    """

    message = "Too many messages to this person from this number for now."

    def __init__(self, message: str | None = None, *, provider_code: int | None = None) -> None:
        super().__init__(message)
        self.provider_code = provider_code


class UncertainDeliveryError(ExternalServiceError):
    """The provider may or may not have accepted the request, and nobody can tell.

    A read timeout, a reset connection, a 5xx, a success that named no message.
    The request left this process and no usable answer came back, and no
    provider in scope publishes a way to ask what became of it. So this is
    terminal by construction: the one thing that must not follow it is another
    send.
    """


class ProviderConnectionRefusedError(SendNotAttemptedError):
    """The provider refused the connection, not this message (OMNI-035).

    A permission revoked, an account restricted, a number not registered: every
    other recipient fails identically until somebody fixes the connection, so a
    sweep stops rather than spending each recipient's attempts discovering it,
    and the connection's health records which it was. `health` is a
    `ConnectionHealth` value; `reason` a bounded token (`meta_code_10`), never
    provider text.
    """

    message = "The provider refused to send through this connection."
    health = "permission_missing"

    def __init__(self, message: str | None = None, *, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


class ProviderAuthError(ProviderConnectionRefusedError):
    """The provider refused the credential, so nothing was sent and nothing will be.

    A subclass of `SendNotAttemptedError` because that is the truth about this
    message - declined before reading, nothing reached a customer. A type of its
    own because the truth about the *connection* is different: every other
    recipient fails identically until somebody reconnects it, so a sweep lets
    this one out rather than discovering it once per person (MSG-18), and the
    connection's health records it (OMNI-012). The credential case of
    `ProviderConnectionRefusedError`.

    Carries no credential material, here or in its message.
    """

    message = "The provider refused this connection's credentials."
    health = "auth_failed"


__all__ = [
    "PairRateLimitedError",
    "ProviderAuthError",
    "ProviderConnectionRefusedError",
    "ProviderUnreachableError",
    "RecipientOptedOutError",
    "SendNotAttemptedError",
    "UncertainDeliveryError",
]
