"""Webhook payload parsing - the WhatsApp adapter's view of what Meta sent.

Nothing in this module raises. Meta adds fields and message types continuously,
and a parser that rejects what it does not recognise would drop legitimate
traffic the day a new type ships. Unrecognised entries are counted - by a
bounded reason, so a metric can say *why* - and the raw payload is stored whole
by the caller so anything not understood today can be replayed later.

Two rules this module used to break, both silently:

**A sender is whoever Meta says it is, and Meta no longer always says a phone
number** (OMNI-002). Since April 2026 every message webhook carries a
business-scoped user id (`messages[].from_user_id`, `contacts[].user_id`), and a
user with a username may arrive with no `from` and no `wa_id` at all. The parser
required `from`, so such a message was counted as ignored, answered 200, never
stored and never recovered - a customer's first message lost without trace. A
message is now accepted with any identifier Meta documents, and every one it
carries is kept: a phone and a business-scoped id arriving together are Meta
asserting they are the same person, which is the only basis on which Wasla ever
links two identities (ADR-118).

**A payload is WhatsApp's only if it says so** (OMNI-010). The top-level `object`
must be `whatsapp_business_account` and each change's `field` must be one this
adapter processes. A Page event posted here by a misconfigured subscription, or
a change of a field nobody handles, used to parse to nothing with
`ignored: 0`; both are now refused and counted by reason.

**Coexistence is a field set, not a refusal** (ADR-204). `history` and
`smb_app_state_sync` are captured whole for the onboarding worker,
`smb_message_echoes` become the neutral echo ADR-129 already answers,
`account_update` is applied to the connections it names, and a customer's
`edit` and `revoke` are revisions of the line they name - never a new turn.

Provider facts relied on here were re-checked against Meta's documentation on
2026-10-01 (OMNICHANNEL_READINESS_FINDINGS_REMEDIATION.md, section 5).
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Final

from app.channels.inbound import (
    MAX_ACTION_PAYLOAD_LENGTH,
    MAX_ACTION_TITLE_LENGTH,
    RefusalReason,
    ReplyAction,
    ReplyActionSource,
)
from app.db.models.channel import MAX_IDENTITY_VALUE_LENGTH
from app.db.models.media import MAX_MEDIA_HANDLE_LENGTH
from app.shared.text.filenames import display_filename
from app.shared.text.media_types import MAX_MIME_TYPE_LENGTH

TEXT_TYPE = "text"
# A customer editing (within 15 minutes) or revoking (within two days) a
# message they sent (Coexistence, EXT-ES-29, S5; changelog 2025-11-25).
EDIT_TYPE = "edit"
REVOKE_TYPE = "revoke"
REVISION_TYPES: Final = frozenset({EDIT_TYPE, REVOKE_TYPE})
# A tap on a template's quick-reply button: `"button": {"payload", "text"}`.
BUTTON_TYPE = "button"
# A tap on an interactive reply button or list row: `interactive.button_reply`
# or `interactive.list_reply`, each `{id, title}`.
INTERACTIVE_TYPE = "interactive"
INTERACTIVE_REPLIES: Final = {
    "button_reply": ReplyActionSource.BUTTON_REPLY,
    "list_reply": ReplyActionSource.LIST_REPLY,
}

# A person stopping or resuming marketing messages through WhatsApp itself
# (OMNI-046; `user_preferences` webhook reference, read 2026-10-02).
USER_PREFERENCES_FIELD: Final = "user_preferences"

# The one `object` a WhatsApp Business Account webhook carries.
WHATSAPP_OBJECT: Final = "whatsapp_business_account"

# The change fields this adapter processes. Messages and their statuses both
# arrive under `messages`; anything else a WABA can be subscribed to is
# refused and counted until something here handles it (ADR-120). The four
# Coexistence fields are handled since ADR-204 (EXT-ES-22).
# A template's status changing at Meta (CMQ-05): keyed by the business
# account, not a phone number, and applied to the registry by
# `template_status_events` rather than as an inbound event.
TEMPLATE_STATUS_FIELD: Final = "message_template_status_update"
# A business portfolio's messaging limit changing, and Meta's alerts about the
# account - a refused limit increase among them (LIM-01; "Messaging limits",
# `business_capability_update` and `account_alerts` references, read
# 2026-10-16). Keyed by the business account (`entry[].id`), like template
# status, and applied by `MessagingLimitService` rather than as inbound events.
CAPABILITY_FIELD: Final = "business_capability_update"
ACCOUNT_ALERTS_FIELD: Final = "account_alerts"
# Meta's word that a partner was added to or removed from a customer's
# Messaging account, or that the account was offboarded (EXT-ES-34, S8).
ACCOUNT_UPDATE_FIELD: Final = "account_update"
WABA_FIELDS: Final = frozenset(
    {TEMPLATE_STATUS_FIELD, CAPABILITY_FIELD, ACCOUNT_ALERTS_FIELD, ACCOUNT_UPDATE_FIELD}
)
# Coexistence (S5): the business app's history and contacts, captured whole
# and projected by a worker; and its sends, echoed back.
HISTORY_FIELD: Final = "history"
STATE_SYNC_FIELD: Final = "smb_app_state_sync"
ECHOES_FIELD: Final = "smb_message_echoes"
COEXISTENCE_SYNC_FIELDS: Final = frozenset({HISTORY_FIELD, STATE_SYNC_FIELD})
SUPPORTED_FIELDS: Final = (
    frozenset({"messages", USER_PREFERENCES_FIELD, ECHOES_FIELD})
    | WABA_FIELDS
    | COEXISTENCE_SYNC_FIELDS
)
# Meta's event and reason words are short upper-case words.
MAX_EVENT_WORD_LENGTH: Final = 64
# Meta's documented `alert_type`s for a limit increase that was not granted;
# anything else is counted as `other`.
LIMIT_ALERT_TYPES: Final = frozenset(
    {
        "INCREASED_CAPABILITIES_ELIGIBILITY_DEFERRED",
        "INCREASED_CAPABILITIES_ELIGIBILITY_FAILED",
        "INCREASED_CAPABILITIES_ELIGIBILITY_NEED_MORE_INFO",
    }
)

# A WABA id is a numeric string well inside this; a messaging-limit value is
# a short `TIER_*` word or a number.
MAX_WABA_ID_LENGTH: Final = 64
MAX_LIMIT_VALUE_LENGTH: Final = 40

# The width of `contacts.wa_id`. A phone number is at most fifteen digits
# (E.164); anything past this column is not a number Meta issued.
MAX_PHONE_LENGTH: Final = 32

# Meta's media message types. Voice notes arrive as "voice" rather than "audio"
# and carry the same descriptor, so both are read the same way; the distinction
# survives in the raw payload for anyone who needs it.
MEDIA_TYPES: Final = ("image", "document", "audio", "voice", "video", "sticker")


@dataclass(frozen=True, slots=True)
class InboundMedia:
    """The descriptor Meta sends instead of the file itself.

    `media_id` is a handle, not a URL: the file is fetched in two steps and the
    handle expires, which is why downloading is a worker's job rather than
    something the webhook could do on the way past.

    `sha256` is Meta's own checksum of the bytes. It is kept for the same reason
    a document's content hash is - recognising the same file twice - and never
    trusted as a substitute for hashing what actually arrived.
    """

    media_id: str
    kind: str
    mime_type: str | None
    sha256: str | None
    filename: str | None
    is_voice: bool


@dataclass(frozen=True, slots=True)
class InboundMessage:
    """A customer message. `event_id` is Meta's own message id.

    The sender is `from_number` (the phone number, `from`) and/or
    `from_user_id` (the business-scoped user id, `from_user_id`) - at least one
    of the two, and since April 2026 usually both. `from_parent_user_id` is the
    parent business-scoped id Meta adds for businesses managing several
    portfolios; it is carried, never used to link anything.

    `profile_name` comes from the delivery's `contacts` block rather than from
    the message itself, which is the only place Meta sends it.

    `text` carries a media message's caption as well as a text message's body,
    because a caption is what the customer actually typed. What Wasla later
    infers about the file - a transcript, a description - is deliberately not
    put here: the two must stay distinguishable in the stored conversation.
    """

    event_id: str
    phone_number_id: str
    from_number: str | None
    message_type: str
    timestamp: datetime | None
    text: str | None
    raw: dict[str, Any]
    profile_name: str | None = None
    media: InboundMedia | None = None
    from_user_id: str | None = None
    from_parent_user_id: str | None = None
    #: `context.id`: the message this one replies to, as Meta names it.
    context_id: str | None = None
    #: What the customer tapped, for a `button` or `interactive` reply (OMNI-030).
    action: ReplyAction | None = None


@dataclass(frozen=True, slots=True)
class DeliveryStatus:
    """A status update for a message we sent.

    `event_id` is composed as `{message_id}:{status}`. Meta reports sent,
    delivered and read for the same message under the same id, so keying on the
    id alone would file the first status and discard the rest as duplicates.
    """

    event_id: str
    phone_number_id: str
    message_id: str
    recipient: str | None
    status: str
    timestamp: datetime | None
    raw: dict[str, Any]
    recipient_user_id: str | None = None


@dataclass(frozen=True, slots=True)
class UserPreference:
    """A person's marketing preference change, from the `user_preferences` field (OMNI-046).

    `{"wa_id", "user_id"?, "detail", "category": "marketing_messages",
    "value": "stop" | "resume", "timestamp"}`. The sender is whoever Meta names,
    by phone and/or business-scoped id, exactly as for a message.
    """

    phone_number_id: str
    from_number: str | None
    from_user_id: str | None
    category: str
    value: str
    timestamp: datetime | None
    raw: dict[str, Any]

    @property
    def event_id(self) -> str:
        who = self.from_user_id or self.from_number or ""
        stamp = int(self.timestamp.timestamp()) if self.timestamp else 0
        return f"{USER_PREFERENCES_FIELD}:{who}:{self.category}:{self.value}:{stamp}"


@dataclass(frozen=True, slots=True)
class EchoedMessage:
    """A message the business sent from the WhatsApp Business app (`smb_message_echoes`)."""

    event_id: str
    phone_number_id: str
    #: The customer: Meta's `to` and `to_user_id` (EXT-ES-28).
    to_number: str | None
    to_user_id: str | None
    message_type: str
    timestamp: datetime | None
    text: str | None
    raw: dict[str, Any]
    media: InboundMedia | None = None


@dataclass(frozen=True, slots=True)
class MessageRevision:
    """A customer's edit or revoke of a message they sent (EXT-ES-29)."""

    #: The edit or revoke message's own id: its deduplication key.
    event_id: str
    phone_number_id: str
    original_message_id: str
    revoked: bool
    #: The new text of an edit; None for a revoke.
    text: str | None
    timestamp: datetime | None
    raw: dict[str, Any]


@dataclass(frozen=True, slots=True)
class WebhookEnvelope:
    """What one delivery held. `ignored` is every refusal; `refused` says why."""

    messages: tuple[InboundMessage, ...]
    statuses: tuple[DeliveryStatus, ...]
    ignored: int
    refused: Mapping[RefusalReason, int] = field(default_factory=lambda: MappingProxyType({}))
    preferences: tuple[UserPreference, ...] = ()
    echoes: tuple[EchoedMessage, ...] = ()
    revisions: tuple[MessageRevision, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.messages and not self.statuses


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _sequence(value: Any) -> list[Any]:
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return list(value)
    return []


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _bounded(value: Any, limit: int) -> str | None:
    """An identifier Meta could have issued, or None."""
    text = _text(value)
    return text if text is not None and len(text) <= limit else None


def _timestamp(value: Any) -> datetime | None:
    """Meta sends epoch seconds as a string. Anything else is discarded."""
    try:
        return datetime.fromtimestamp(int(value), tz=UTC)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _message_text(message: Mapping[str, Any], message_type: str) -> str | None:
    """The words the customer typed, whether alone or attached to a file.

    A caption counts. It is the customer's own sentence and often carries the
    whole question - "how much is this one?" under a photo - so dropping it
    would leave the agent with a picture and no idea what was being asked.

    What Wasla later concludes about the file is not text and does not come back
    from here.
    """
    if message_type == TEXT_TYPE:
        return _text(_mapping(message.get(TEXT_TYPE)).get("body"))
    if message_type in MEDIA_TYPES:
        return _text(_mapping(message.get(message_type)).get("caption"))
    # A tap's words are the words on the button: what the customer chose, and
    # what a person reading the transcript needs to see (OMNI-030).
    action = reply_action(message, message_type)
    if action is not None:
        return action.title
    return None


def reply_action(message: Mapping[str, Any], message_type: str) -> ReplyAction | None:
    """The button or list row the customer tapped, or None if this is not a tap.

    Meta documents two shapes (messages webhook reference, re-read 2026-10-02):
    a template quick reply arrives as `"type": "button"` with
    `"button": {"payload", "text"}`; an interactive reply as
    `"type": "interactive"` with `interactive.button_reply` or
    `interactive.list_reply`, each `{id, title}`. Both used to be stored with
    no text at all, so the agent read `[interactive]` and a "Stop promotions"
    tap opted nobody out.

    A payload or id longer than Meta issues is dropped rather than cut - a cut
    id would match nothing, or the wrong thing; a title is display text and is
    bounded the same way.
    """
    if message_type == BUTTON_TYPE:
        button = _mapping(message.get(BUTTON_TYPE))
        payload = _bounded(button.get("payload"), MAX_ACTION_PAYLOAD_LENGTH)
        title = _bounded(button.get("text"), MAX_ACTION_TITLE_LENGTH)
        source = ReplyActionSource.BUTTON
    elif message_type == INTERACTIVE_TYPE:
        interactive = _mapping(message.get(INTERACTIVE_TYPE))
        reply_type = interactive.get("type")
        if not isinstance(reply_type, str) or reply_type not in INTERACTIVE_REPLIES:
            return None
        reply = _mapping(interactive.get(reply_type))
        payload = _bounded(reply.get("id"), MAX_ACTION_PAYLOAD_LENGTH)
        title = _bounded(reply.get("title"), MAX_ACTION_TITLE_LENGTH)
        source = INTERACTIVE_REPLIES[reply_type]
    else:
        return None
    if payload is None and title is None:
        return None
    return ReplyAction(source=source, id_or_payload=payload, title=title)


def _media(message: Mapping[str, Any], message_type: str) -> InboundMedia | None:
    """Read the media descriptor, or None if this message carries no file.

    An entry without an id is treated as no media at all rather than as a
    parse failure: the message itself is still worth storing, and there is
    nothing to download without the handle.

    The filename is never used to build a path. It arrives from a stranger's
    phone, and a value like "../../etc/passwd" is a request, not an accident.
    Storage derives its own key; this is only ever shown to a person.

    Every string here is brought within its column before anything is stored
    (MEDIA-05). A 301-character document name used to fail the webhook's write
    and, because the whole delivery is one transaction, lose every sibling
    message with it on each of Meta's retries. The name is normalised and
    bounded (`display_filename`); a declared type too wide to record is dropped,
    since the bytes decide the type anyway; and a handle longer than any Meta
    issues is treated as no handle at all.
    """
    if message_type not in MEDIA_TYPES:
        return None

    descriptor = _mapping(message.get(message_type))
    media_id = _text(descriptor.get("id"))
    if media_id is None or len(media_id) > MAX_MEDIA_HANDLE_LENGTH:
        return None

    return InboundMedia(
        media_id=media_id,
        kind=message_type,
        mime_type=_mime_type(descriptor.get("mime_type")),
        sha256=_text(descriptor.get("sha256")),
        filename=display_filename(descriptor.get("filename")),
        # Meta marks a recorded voice note this way; an attached audio file
        # arrives without it. Both are transcribed, but only one is somebody
        # speaking to the business, and that is worth keeping.
        is_voice=message_type == "voice" or descriptor.get("voice") is True,
    )


def _mime_type(value: Any) -> str | None:
    """Strip the codec parameters Meta appends to audio types.

    A voice note arrives as "audio/ogg; codecs=opus". The parameters matter to a
    decoder and not to us, and keeping them would make two identical types
    compare unequal wherever the value is matched.
    """
    text = _text(value)
    if text is None:
        return None
    declared = text.split(";", 1)[0].strip()
    if not declared or len(declared) > MAX_MIME_TYPE_LENGTH:
        return None
    return declared


def _profile_names(value: Mapping[str, Any]) -> dict[str, str]:
    """Map every identifier Meta names a contact by to its profile name.

    The block is optional and a customer may have no name set, so a missing
    entry is normal rather than a parse failure. Keyed by the phone number and
    by the business-scoped id alike, so a sender known by either finds it.
    """
    names: dict[str, str] = {}
    for raw_contact in _sequence(value.get("contacts")):
        contact = _mapping(raw_contact)
        name = _text(_mapping(contact.get("profile")).get("name"))
        if name is None:
            continue
        for key in ("wa_id", "user_id"):
            identifier = _text(contact.get(key))
            if identifier is not None:
                names[identifier] = name
    return names


def _sender(message: Mapping[str, Any]) -> tuple[str | None, str | None, bool]:
    """The phone and business-scoped id a message was sent from, and whether one was dropped.

    Each is kept only if it is within what Meta documents; one that is not is
    dropped rather than stored, and reported so the caller can refuse the
    message if nothing usable is left.
    """
    raw_phone = _text(message.get("from"))
    raw_user = _text(message.get("from_user_id"))
    phone = _bounded(raw_phone, MAX_PHONE_LENGTH)
    user = _bounded(raw_user, MAX_IDENTITY_VALUE_LENGTH)
    dropped = (raw_phone is not None and phone is None) or (raw_user is not None and user is None)
    return phone, user, dropped


def parse_webhook(payload: Mapping[str, Any]) -> WebhookEnvelope:
    """Flatten Meta's nested envelope into messages and statuses, counting what is refused."""
    messages: list[InboundMessage] = []
    statuses: list[DeliveryStatus] = []
    preferences: list[UserPreference] = []
    echoes: list[EchoedMessage] = []
    revisions: list[MessageRevision] = []
    refused: Counter[RefusalReason] = Counter()
    entries = _sequence(payload.get("entry"))

    obj = payload.get("object")
    if obj != WHATSAPP_OBJECT:
        # Not a WhatsApp Business Account delivery: another Meta product's
        # (a misrouted subscription) or not Meta's shape at all. Every entry
        # is refused and counted - and a payload with no entries still counts
        # once, so it is never an empty success.
        reason = (
            RefusalReason.FOREIGN_OBJECT
            if isinstance(obj, str) and obj
            else RefusalReason.MALFORMED
        )
        refused[reason] += max(len(entries), 1)
        return _envelope(messages, statuses, refused, preferences)

    for entry in entries:
        for raw_change in _sequence(_mapping(entry).get("changes")):
            change = _mapping(raw_change)
            change_field = change.get("field")
            # A string first: a list is unhashable and would raise on the
            # membership test, and this module does not raise.
            if not isinstance(change_field, str) or change_field not in SUPPORTED_FIELDS:
                refused[RefusalReason.UNSUPPORTED_FIELD] += 1
                continue

            if change_field in WABA_FIELDS or change_field in COEXISTENCE_SYNC_FIELDS:
                # Not a conversation event: `template_status_events`,
                # `capability_events`, `account_alert_events` and
                # `account_update_events` read the account's fields, and
                # `coexistence_deliveries` the Coexistence syncs (ADR-204).
                continue

            value = _mapping(change.get("value"))
            phone_number_id = _text(_mapping(value.get("metadata")).get("phone_number_id"))
            if phone_number_id is None:
                # Without it there is no way to know which workspace this is for.
                refused[RefusalReason.MISSING_CONNECTION] += 1
                continue

            if change_field == USER_PREFERENCES_FIELD:
                preferences.extend(_preferences(value, phone_number_id, refused))
                continue

            if change_field == ECHOES_FIELD:
                echoes.extend(_echoes(value, phone_number_id, refused))
                continue

            profile_names = _profile_names(value)

            for raw_message in _sequence(value.get("messages")):
                message = _mapping(raw_message)
                event_id = _text(message.get("id"))
                if event_id is None:
                    refused[RefusalReason.MISSING_EVENT_ID] += 1
                    continue
                phone, user_id, dropped = _sender(message)
                if phone is None and user_id is None:
                    refused[
                        (
                            RefusalReason.IDENTIFIER_TOO_LONG
                            if dropped
                            else RefusalReason.MISSING_SENDER
                        )
                    ] += 1
                    continue

                message_type = _text(message.get("type")) or "unknown"
                if message_type in REVISION_TYPES:
                    revision = _revision(message, event_id, phone_number_id, message_type)
                    if revision is None:
                        refused[RefusalReason.MALFORMED] += 1
                    else:
                        revisions.append(revision)
                    continue
                messages.append(
                    InboundMessage(
                        event_id=event_id,
                        phone_number_id=phone_number_id,
                        from_number=phone,
                        message_type=message_type,
                        timestamp=_timestamp(message.get("timestamp")),
                        text=_message_text(message, message_type),
                        raw=message,
                        profile_name=profile_names.get(phone or "")
                        or profile_names.get(user_id or ""),
                        media=_media(message, message_type),
                        from_user_id=user_id,
                        from_parent_user_id=_bounded(
                            message.get("from_parent_user_id"), MAX_IDENTITY_VALUE_LENGTH
                        ),
                        context_id=_text(_mapping(message.get("context")).get("id")),
                        action=reply_action(message, message_type),
                    )
                )

            for raw_status in _sequence(value.get("statuses")):
                status_payload = _mapping(raw_status)
                message_id = _text(status_payload.get("id"))
                status = _text(status_payload.get("status"))
                if message_id is None:
                    refused[RefusalReason.MISSING_EVENT_ID] += 1
                    continue
                if status is None:
                    refused[RefusalReason.MISSING_STATUS] += 1
                    continue

                statuses.append(
                    DeliveryStatus(
                        event_id=f"{message_id}:{status}",
                        phone_number_id=phone_number_id,
                        message_id=message_id,
                        recipient=_text(status_payload.get("recipient_id")),
                        status=status,
                        timestamp=_timestamp(status_payload.get("timestamp")),
                        raw=status_payload,
                        recipient_user_id=_bounded(
                            status_payload.get("recipient_user_id"), MAX_IDENTITY_VALUE_LENGTH
                        ),
                    )
                )

    return _envelope(messages, statuses, refused, preferences, echoes, revisions)


@dataclass(frozen=True, slots=True)
class TemplateStatusEvent:
    """Meta reporting a template's new status (CMQ-05).

    `{"event": "APPROVED" | "PAUSED" | ..., "message_template_id",
    "message_template_name", "message_template_language", "reason"}` under the
    business account's entry (`entry.id`, `entry.time`) - "Message templates",
    developers.facebook.com, read 2026-10-13.
    """

    waba_id: str
    name: str
    language: str
    event: str
    at: datetime | None


def template_status_events(payload: Mapping[str, Any]) -> list[TemplateStatusEvent]:
    """Every well-formed `message_template_status_update` in one delivery."""
    if payload.get("object") != WHATSAPP_OBJECT:
        return []
    found: list[TemplateStatusEvent] = []
    for raw_entry in _sequence(payload.get("entry")):
        entry = _mapping(raw_entry)
        waba_id = _text(entry.get("id"))
        at = _timestamp(entry.get("time"))
        for raw_change in _sequence(entry.get("changes")):
            change = _mapping(raw_change)
            if change.get("field") != TEMPLATE_STATUS_FIELD:
                continue
            value = _mapping(change.get("value"))
            name = _text(value.get("message_template_name"))
            language = _text(value.get("message_template_language"))
            event = _text(value.get("event"))
            if waba_id is None or name is None or language is None or event is None:
                continue
            found.append(
                TemplateStatusEvent(
                    waba_id=waba_id, name=name, language=language, event=event, at=at
                )
            )
    return found


@dataclass(frozen=True, slots=True)
class CapabilityEvent:
    """A `business_capability_update`: the portfolio's new messaging limit (LIM-01).

    `value` is Meta's: `max_daily_conversations_per_business` (a `TIER_*`
    string, or an integer in Meta's own example) or, before it, the deprecated
    `max_daily_conversation_per_phone` (an integer, -1 for unlimited).
    """

    waba_id: str
    value: str | int
    at: datetime | None


@dataclass(frozen=True, slots=True)
class AccountAlertEvent:
    """An `account_alerts` delivery, its `alert_type` folded into a closed set."""

    waba_id: str
    alert_type: str
    at: datetime | None


def _waba_changes(
    payload: Mapping[str, Any], field: str
) -> list[tuple[str, datetime | None, Mapping[str, Any]]]:
    if payload.get("object") != WHATSAPP_OBJECT:
        return []
    found: list[tuple[str, datetime | None, Mapping[str, Any]]] = []
    for raw_entry in _sequence(payload.get("entry")):
        entry = _mapping(raw_entry)
        waba_id = _bounded(entry.get("id"), MAX_WABA_ID_LENGTH)
        at = _timestamp(entry.get("time"))
        for raw_change in _sequence(entry.get("changes")):
            change = _mapping(raw_change)
            if change.get("field") != field or waba_id is None:
                continue
            found.append((waba_id, at, _mapping(change.get("value"))))
    return found


def capability_events(payload: Mapping[str, Any]) -> list[CapabilityEvent]:
    """Every well-formed `business_capability_update` in one delivery."""
    found: list[CapabilityEvent] = []
    for waba_id, at, value in _waba_changes(payload, CAPABILITY_FIELD):
        stated: Any = value.get("max_daily_conversations_per_business")
        if stated is None:
            stated = value.get("max_daily_conversation_per_phone")
        if isinstance(stated, bool):
            continue
        if isinstance(stated, int):
            found.append(CapabilityEvent(waba_id=waba_id, value=stated, at=at))
            continue
        text = _bounded(stated, MAX_LIMIT_VALUE_LENGTH)
        if text is not None:
            found.append(CapabilityEvent(waba_id=waba_id, value=text, at=at))
    return found


def account_alert_events(payload: Mapping[str, Any]) -> list[AccountAlertEvent]:
    """Every `account_alerts` delivery, its type in `LIMIT_ALERT_TYPES` or `other`."""
    found: list[AccountAlertEvent] = []
    for waba_id, at, value in _waba_changes(payload, ACCOUNT_ALERTS_FIELD):
        stated = _text(value.get("alert_type"))
        found.append(
            AccountAlertEvent(
                waba_id=waba_id,
                alert_type=stated if stated in LIMIT_ALERT_TYPES else "other",
                at=at,
            )
        )
    return found


def _preferences(
    value: Mapping[str, Any], phone_number_id: str, refused: Counter[RefusalReason]
) -> list[UserPreference]:
    """Every marketing preference change in one `user_preferences` change (OMNI-046)."""
    found: list[UserPreference] = []
    for raw in _sequence(value.get("user_preferences")):
        entry = _mapping(raw)
        phone = _bounded(entry.get("wa_id"), MAX_PHONE_LENGTH)
        user = _bounded(entry.get("user_id"), MAX_IDENTITY_VALUE_LENGTH)
        category = _text(entry.get("category"))
        choice = _text(entry.get("value"))
        if phone is None and user is None:
            refused[RefusalReason.MISSING_SENDER] += 1
            continue
        if category is None or choice is None:
            refused[RefusalReason.MALFORMED] += 1
            continue
        found.append(
            UserPreference(
                phone_number_id=phone_number_id,
                from_number=phone,
                from_user_id=user,
                category=category,
                value=choice,
                timestamp=_timestamp(entry.get("timestamp")),
                raw=entry,
            )
        )
    return found


def _envelope(
    messages: list[InboundMessage],
    statuses: list[DeliveryStatus],
    refused: Counter[RefusalReason],
    preferences: list[UserPreference] | None = None,
    echoes: list[EchoedMessage] | None = None,
    revisions: list[MessageRevision] | None = None,
) -> WebhookEnvelope:
    return WebhookEnvelope(
        messages=tuple(messages),
        statuses=tuple(statuses),
        ignored=sum(refused.values()),
        refused=MappingProxyType(dict(refused)),
        preferences=tuple(preferences or ()),
        echoes=tuple(echoes or ()),
        revisions=tuple(revisions or ()),
    )


# ------------------------------------------------ Coexistence (ADR-204, S5)


@dataclass(frozen=True, slots=True)
class CoexistenceDelivery:
    """One `history` or `smb_app_state_sync` change, kept whole for the onboarding worker.

    Not interpreted here beyond its number: Meta's advice is to "capture its
    contents first, then process the contents asynchronously" (EXT-ES-25), so
    the webhook stores it and `OnboardingWorker` projects it (HI-01, CT-01).
    `event_id` is a digest of the change, so Meta's retry of the same delivery
    is the same event and is stored once (HI-13).
    """

    field: str
    phone_number_id: str
    event_id: str
    value: dict[str, Any]
    at: datetime | None


@dataclass(frozen=True, slots=True)
class AccountUpdateEvent:
    """An `account_update` about a customer's Messaging account (AU-01, EXT-ES-34).

    `waba_id` is `waba_info.waba_id` where Meta sends it - the PARTNER_*
    examples carry the *partner's* business id in `entry.id` - and `entry.id`
    otherwise (ACCOUNT_OFFBOARDED / RECONNECTED put the WABA there).
    """

    waba_id: str
    event: str
    reason: str | None
    initiated_by: str | None
    at: datetime | None
    event_id: str


def _digest(field_name: str, value: Mapping[str, Any]) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return f"{field_name}:{hashlib.sha256(canonical.encode()).hexdigest()[:40]}"


def coexistence_deliveries(payload: Mapping[str, Any]) -> list[CoexistenceDelivery]:
    """Every well-addressed `history` and `smb_app_state_sync` change in one delivery."""
    if payload.get("object") != WHATSAPP_OBJECT:
        return []
    found: list[CoexistenceDelivery] = []
    for raw_entry in _sequence(payload.get("entry")):
        entry = _mapping(raw_entry)
        at = _timestamp(entry.get("time"))
        for raw_change in _sequence(entry.get("changes")):
            change = _mapping(raw_change)
            name = change.get("field")
            if name not in COEXISTENCE_SYNC_FIELDS:
                continue
            value = _mapping(change.get("value"))
            phone_number_id = _text(_mapping(value.get("metadata")).get("phone_number_id"))
            if phone_number_id is None:
                continue
            found.append(
                CoexistenceDelivery(
                    field=str(name),
                    phone_number_id=phone_number_id,
                    event_id=_digest(str(name), value),
                    value=value,
                    at=at,
                )
            )
    return found


def account_update_events(payload: Mapping[str, Any]) -> list[AccountUpdateEvent]:
    """Every `account_update` naming an event and a Messaging account (AU-01, AU-02)."""
    found: list[AccountUpdateEvent] = []
    for entry_id, at, value in _waba_changes(payload, ACCOUNT_UPDATE_FIELD):
        event = _bounded(value.get("event"), MAX_EVENT_WORD_LENGTH)
        if event is None:
            continue
        waba = _bounded(_mapping(value.get("waba_info")).get("waba_id"), MAX_WABA_ID_LENGTH)
        info = _mapping(value.get("disconnection_info"))
        stamp = int(at.timestamp()) if at is not None else 0
        found.append(
            AccountUpdateEvent(
                waba_id=waba or entry_id,
                event=event,
                reason=_bounded(info.get("reason"), MAX_EVENT_WORD_LENGTH),
                initiated_by=_bounded(info.get("initiated_by"), MAX_EVENT_WORD_LENGTH),
                at=at,
                event_id=f"{ACCOUNT_UPDATE_FIELD}:{event}:{waba or entry_id}:{stamp}",
            )
        )
    return found


def _echoes(
    value: Mapping[str, Any], phone_number_id: str, refused: Counter[RefusalReason]
) -> list[EchoedMessage]:
    """`smb_message_echoes`: what the business sent from the WhatsApp Business app (EXT-ES-28).

    `from` is the business; the customer is `to` and `to_user_id`.
    """
    found: list[EchoedMessage] = []
    for raw in _sequence(value.get("message_echoes")):
        echo = _mapping(raw)
        event_id = _text(echo.get("id"))
        if event_id is None:
            refused[RefusalReason.MISSING_EVENT_ID] += 1
            continue
        raw_phone = _text(echo.get("to"))
        raw_user = _text(echo.get("to_user_id"))
        phone = _bounded(raw_phone, MAX_PHONE_LENGTH)
        user = _bounded(raw_user, MAX_IDENTITY_VALUE_LENGTH)
        if phone is None and user is None:
            dropped = raw_phone is not None or raw_user is not None
            refused[
                RefusalReason.IDENTIFIER_TOO_LONG if dropped else RefusalReason.MISSING_SENDER
            ] += 1
            continue
        message_type = _text(echo.get("type")) or "unknown"
        found.append(
            EchoedMessage(
                event_id=event_id,
                phone_number_id=phone_number_id,
                to_number=phone,
                to_user_id=user,
                message_type=message_type,
                timestamp=_timestamp(echo.get("timestamp")),
                text=_message_text(echo, message_type),
                raw=echo,
                media=_media(echo, message_type),
            )
        )
    return found


def _revision(
    message: Mapping[str, Any], event_id: str, phone_number_id: str, message_type: str
) -> MessageRevision | None:
    """A customer's `edit` or `revoke` (EXT-ES-29), or None when it names no original."""
    detail = _mapping(message.get(message_type))
    original = _text(detail.get("original_message_id"))
    if original is None:
        return None
    text: str | None = None
    if message_type == EDIT_TYPE:
        edited = _mapping(detail.get("message"))
        inner_type = _text(edited.get("type")) or TEXT_TYPE
        text = _message_text(edited, inner_type)
    return MessageRevision(
        event_id=event_id,
        phone_number_id=phone_number_id,
        original_message_id=original,
        revoked=message_type == REVOKE_TYPE,
        text=text,
        timestamp=_timestamp(message.get("timestamp")),
        raw=dict(message),
    )


#: The words a message carries, for readers outside the parser (the Coexistence
#: history projection reads the same fields a live message does).
message_text = _message_text
