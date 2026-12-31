"""The words every channel shares: identities, message kinds and statuses, media references."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from app.shared.database.enum_types import _enum_type

# A provider's name for a person. A WhatsApp business-scoped user id is a
# two-letter country, a dot and up to 128 characters (131 in all), and a parent
# id adds `ENT.`; a PSID or IGSID is shorter. 255 holds every documented form
# with room, and anything longer is refused at the adapter as not being an
# identifier any provider issued - counted, never silently dropped.
MAX_IDENTITY_VALUE_LENGTH: Final = 255

# What a scope reference may hold: a WhatsApp Business Account id, or a
# connection id as text.
MAX_SCOPE_REF_LENGTH: Final = 128


class IdentityKind(StrEnum):
    """What kind of address an identity value is."""

    #: A WhatsApp phone number - `wa_id`, `from`.
    PHONE = "phone"
    #: A WhatsApp business-scoped user id - `user_id`, `from_user_id`.
    BSUID = "bsuid"
    #: A Messenger page-scoped id. Vocabulary only; no adapter writes one.
    PSID = "psid"
    #: An Instagram-scoped id. Vocabulary only; no adapter writes one.
    IGSID = "igsid"


class IdentityScope(StrEnum):
    """Within what a provider guarantees an identity value names one person.

    `scope_ref` names the particular scope: nothing for the workspace, the
    provider account for `PROVIDER_ACCOUNT`, the connection id for `CONNECTION`.
    """

    #: The whole workspace. A phone number names one person wherever it
    #: arrives, which is how `contacts.wa_id` has always behaved.
    WORKSPACE = "workspace"
    #: One provider account. A WhatsApp business-scoped user id is unique per
    #: business portfolio and user; the WhatsApp Business Account the message
    #: arrived through belongs to exactly one portfolio, so it is a safe
    #: stand-in - one that can only ever over-split a person, never merge two.
    PROVIDER_ACCOUNT = "provider_account"
    #: One connection. A Messenger PSID is page-scoped, an IGSID account-scoped.
    CONNECTION = "connection"


class IdentitySource(StrEnum):
    """How an identity came to belong to its contact.

    There is no "matched" source, and that absence is the rule: an identity is
    attached to a contact only because it was the contact's own column, because
    it was the sender of a signed provider event, or because the provider named
    it in the same signed payload as an identity the contact already had.
    Display names, emails and phone numbers typed into a lead never link
    anything (ADR-048, ADR-049, ADR-118).
    """

    #: `contacts.wa_id` as it stood when this table was created (0082).
    BACKFILL = "backfill"
    #: The sender of a signed inbound event.
    PROVIDER = "provider"
    #: Named by the provider together with an identity this contact already
    #: held, in one signed payload - a WhatsApp phone and business-scoped id.
    PROVIDER_PAIRING = "provider_pairing"


IDENTITY_KIND_TYPE = _enum_type(IdentityKind, name="identity_kind")
IDENTITY_SCOPE_TYPE = _enum_type(IdentityScope, name="identity_scope")
IDENTITY_SOURCE_TYPE = _enum_type(IdentitySource, name="identity_source")


class MessageKind(StrEnum):
    """Mirrors the WhatsApp message types Wasla handles."""

    TEXT = "text"
    IMAGE = "image"
    DOCUMENT = "document"
    AUDIO = "audio"
    VIDEO = "video"
    LOCATION = "location"
    INTERACTIVE = "interactive"
    # Outbound only. Meta renders an approved template from its own copy, so
    # what Wasla holds is the name and language it asked for, never the text the
    # customer read.
    TEMPLATE = "template"
    UNSUPPORTED = "unsupported"


class MessageOrigin(StrEnum):
    """What produced this line in the transcript.

    Attribution used to be inferred from `sent_by_id`, and the inference was
    wrong twice: a campaign carries its creator, so it read as a human reply,
    and a follow-up carries nobody, so it read as an AI reply (MSG-16). It was
    recoverable by joining `campaign_recipients` or `follow_ups` on
    `message_id` - but not by reading the transcript, which is what an auditor,
    an analytics query and a colleague scrolling the inbox all actually do.

    Total over every message, inbound included, so one column answers the
    question for any row rather than answering it only where a caller
    remembered to set it. `CUSTOMER` is the inbound value; `direction` still
    says which way it went, and this says who caused it.

    The set is open at the end on purpose. WhatsApp Coexistence lets the
    Business App originate messages on a number Wasla also holds, and those are
    neither `HUMAN` (no Wasla user sent them) nor `AGENT`. A `BUSINESS_APP`
    member slots in beside these when that work happens; adding an enum label
    is an `ALTER TYPE`, which is why having the column at all is the part worth
    doing now.
    """

    CUSTOMER = "customer"
    HUMAN = "human"
    AGENT = "agent"
    CAMPAIGN = "campaign"
    FOLLOW_UP = "follow_up"
    # Not produced by anything today. Reserved for a message the platform sends
    # on its own behalf rather than on a workspace's - a service notice - so
    # that when one exists it is not filed as somebody's reply.
    SYSTEM = "system"
    # Sent by the business from outside Wasla - the provider's own app, or the
    # WhatsApp Business app under Coexistence - and reported back as an echo
    # (OMNI-037, ADR-129). Nobody in Wasla sent it, and it is still the
    # business talking: the AI stops and a person has the conversation.
    EXTERNAL = "external"
    # An admin's test of a campaign, sent to their own contact (PG-09): the
    # campaign's composition, not one of its recipients, never in its
    # statistics and not held to the per-contact cap. 0117.
    CAMPAIGN_TEST = "campaign_test"


class ReplyActionSource(StrEnum):
    """Which provider control a customer used to answer, in neutral terms (OMNI-030)."""

    #: A quick-reply button under a WhatsApp template (`type: button`).
    BUTTON = "button"
    #: A WhatsApp interactive reply button (`interactive.button_reply`).
    BUTTON_REPLY = "button_reply"
    #: A row of a WhatsApp interactive list (`interactive.list_reply`).
    LIST_REPLY = "list_reply"
    #: A Messenger or Instagram quick reply (`message.quick_reply.payload`).
    QUICK_REPLY = "quick_reply"
    #: A Messenger or Instagram postback (`postback {title, payload}`), which
    #: ADR-125 represents as a message carrying this action (OMNI-053).
    POSTBACK = "postback"


#: The longest provider id or payload a reply action keeps. Meta documents 256
#: characters for an interactive button id and 1,000 for a Messenger payload;
#: one that is longer is not a value Meta issued, and is dropped, not cut.
MAX_ACTION_PAYLOAD_LENGTH: Final = 1_000
#: The longest display title kept. Meta's titles are 20-24 characters.
MAX_ACTION_TITLE_LENGTH: Final = 255


class MessageStatus(StrEnum):
    """Delivery state, advanced by webhook status events.

    Inbound messages are `RECEIVED` and stay there: the states after it describe
    Wasla's own sends.
    """

    RECEIVED = "received"
    PENDING = "pending"
    SENT = "sent"
    DELIVERED = "delivered"
    READ = "read"
    FAILED = "failed"


MESSAGE_KIND_TYPE = _enum_type(MessageKind, name="message_kind")
MESSAGE_ORIGIN_TYPE = _enum_type(MessageOrigin, name="message_origin")
MESSAGE_STATUS_TYPE = _enum_type(MessageStatus, name="message_status")


REPLY_ACTION_SOURCE_TYPE = _enum_type(ReplyActionSource, name="reply_action_source")


# Meta's handle for a file: `message_media.wa_media_id`. A handle longer than
# this is not one Meta issued, and an inbound message carrying one is stored as a
# message without a downloadable file rather than failing its delivery (MEDIA-05).
MAX_MEDIA_HANDLE_LENGTH: Final = 255

# Where a provider says a file can be fetched from: a handle (WhatsApp) or a URL
# (Messenger and Instagram send signed CDN links, which routinely run past 255
# characters). A deliberate ceiling well above any documented form; a longer one
# is not a locator any provider issued and is recorded as no file.
MAX_MEDIA_LOCATOR_LENGTH: Final = 4_096


class MediaLocatorKind(StrEnum):
    """How a provider tells us where a file is (OMNI-009).

    A handle is resolved through the provider's API with the connection's
    credential; a URL is fetched directly, through the same SSRF guard and a
    host allow-list of that provider's own. Neither is ever a path on our side.
    """

    HANDLE = "handle"
    URL = "url"


MEDIA_LOCATOR_KIND_TYPE = _enum_type(MediaLocatorKind, name="media_locator_kind")


__all__ = [
    "MAX_IDENTITY_VALUE_LENGTH",
    "MAX_SCOPE_REF_LENGTH",
    "IdentityKind",
    "IdentityScope",
    "IdentitySource",
]
