"""Recognising a customer asking to stop receiving campaigns.

This is deliberately the crudest possible matcher, and the crudeness is the
design. It fires only when the *entire* message is one of a short list of words
that mean nothing else. "stop" on its own is a customer asking to be left alone;
"stop by the shop tomorrow" is not, and a matcher that looked for the word
anywhere in a message would confuse the two constantly.

The asymmetry decides where to sit between too eager and too cautious. A false
positive stops marketing to somebody who did not quite mean it — recoverable in
a moment by a colleague, and the customer can always write again. A false
negative keeps sending promotional messages to somebody who asked twice to stop,
which is how a business loses its WhatsApp number. So the matcher is narrow in
what it looks at and generous in what it accepts *there*.

What this cannot do is understand a sentence. "please take me off your list" is
not recognised, and that is an accepted limit rather than an oversight: the
alternative is a model call on every inbound message to decide something a
person can record in one click.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from datetime import UTC, datetime
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.campaigns.services.campaign_results import attribute_opt_out
from app.modules.contacts.models.consent import (
    ConsentAction,
    ContactChannelConsent,
    ContactConsentEvent,
    OptOutSource,
    OptOutVia,
)
from app.modules.contacts.models.contact import Contact, ContactIdentity
from app.modules.contacts.repositories.consent_repository import ContactConsentRepository
from app.modules.contacts.repositories.contact_repository import ContactRepository
from app.modules.contacts.repositories.identity_repository import ContactIdentityRepository
from app.modules.follow_ups.models.follow_up_sequence import SequenceEndReason
from app.shared.channel import Channel
from app.shared.observability.logging import get_logger

logger = get_logger(__name__)

# Anything that is punctuation or whitespace around the word itself. A customer
# writing "stop." or "!!STOP!!" means what a customer writing "stop" means.
TRIM = re.compile(r"^[\W_]+|[\W_]+$", re.UNICODE)

# Arabic diacritics and the tatweel, which are decorative and vary by keyboard.
ARABIC_MARKS = re.compile("[ؐ-ًؚ-ٰٟـ]")

# Letters an Arabic keyboard writes several ways for the same sound, folded
# so that a customer's keyboard does not decide whether their opt-out is
# honoured: the three hamza-bearing alefs become a bare alef, alef maksura
# becomes ya, and teh marbuta becomes heh.
ARABIC_FOLDING: Final = str.maketrans("أإآىة", "ااايه")

# The whole vocabulary. Short on purpose: every entry must be a phrase that
# means "stop messaging me" and cannot plausibly mean anything else on its own.
STOP_WORDS: Final[frozenset[str]] = frozenset(
    {
        # English, including the wording WhatsApp's own opt-out button sends.
        "stop",
        "stop promotions",
        "unsubscribe",
        "opt out",
        "optout",
        "opt-out",
        "unsub",
        "no more messages",
        # Polite forms the owner chose to recognise (CMQ-12): still the whole
        # message, still unable to mean anything else on their own.
        "stop please",
        "please stop",
        "remove me",
        # Arabic. The alef variants are normalised before matching, so one
        # spelling of each is enough.
        "الغاء",
        "الغاء الاشتراك",
        "ايقاف",
        "ايقاف الرسائل",
        "توقف",
        "لا رسائل",
        # The imperative of ايقاف, with and without its object (CMP-12); the
        # hamza form folds to this one.
        "اوقف",
        "اوقف الرسائل",
        # Egyptian Arabizi for "stop", written in Arabic letters (CMP-12).
        "ستوب",
        # "Do not send" (CMQ-12).
        "لا ترسل",
        # Kept out, on purpose: كفاية ("enough"), وقف ("stopped" / an
        # endowment), بطل رسايل (colloquial, ambiguous) and "unsubscribe me".
    }
)

# Longer than the longest phrase above, with room for punctuation. A message
# beyond this is a sentence, and a sentence is not what this matcher reads.
MAX_STOP_LENGTH: Final = 40


def normalised(text: str) -> str:
    """The message reduced to the form the vocabulary is written in.

    Case folded, stripped of surrounding punctuation, with Arabic diacritics
    removed and the alef and ya variants collapsed — a customer's keyboard
    should not decide whether their opt-out is honoured.
    """
    cleaned = unicodedata.normalize("NFKC", text).strip().casefold()
    cleaned = TRIM.sub("", cleaned)
    cleaned = ARABIC_MARKS.sub("", cleaned).translate(ARABIC_FOLDING)
    # Collapse runs of whitespace so "stop   promotions" matches.
    return " ".join(cleaned.split())


def _repeats_a_stop_phrase(words: list[str]) -> bool:
    """Whether the message is one listed phrase said more than once - "STOP STOP".

    Compared word for word on the whole message, never as a substring: "stop
    stop" is a stop, "stop the order" is not, and nothing else counts (CMP-12).
    """
    for phrase in STOP_WORDS:
        unit = phrase.split()
        if (
            len(words) > len(unit)
            and len(words) % len(unit) == 0
            and words == unit * (len(words) // len(unit))
        ):
            return True
    return False


def is_stop_request(text: str | None) -> bool:
    """Whether this message, taken whole, asks to stop receiving campaigns."""
    if not text or len(text) > MAX_STOP_LENGTH:
        return False
    cleaned = normalised(text)
    if cleaned in STOP_WORDS:
        return True
    words = [word for word in (TRIM.sub("", token) for token in cleaned.split()) if word]
    return _repeats_a_stop_phrase(words)


async def record_opt_out(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    contact_id: uuid.UUID,
    channel: Channel,
    source: OptOutSource,
    via: OptOutVia,
    at: datetime,
    actor_user_id: uuid.UUID | None = None,
) -> bool:
    """Record that this person wants no marketing on `channel`. Returns whether anything changed.

    The one writer of an opt-out, whichever way it arrived - a stop word, a
    tapped button, the provider's own preference record or refusal, a replay of
    retained evidence, a colleague (OMNI-030, OMNI-046). Per channel (ENT-19):
    a STOP on WhatsApp covers every WhatsApp number of the workspace and no
    other channel. Idempotent, and it never moves the timestamp: the first
    refusal is the one a dispute about a marketing message turns on. `source`
    is who decided; `via` is by which evidence.

    A change - and only a change - is remembered in the consent history, in
    this transaction (CD-07); `actor_user_id` is the member who recorded it.
    """
    consent = await ContactConsentRepository(session, tenant_id=tenant_id).lock(contact_id, channel)
    if consent.marketing_opt_out_at is not None:
        return False
    consent.marketing_opt_out_at = at
    consent.opt_out_source = source
    consent.opt_out_via = via
    _remember(
        session,
        tenant_id=tenant_id,
        contact_id=contact_id,
        channel=channel,
        action=ConsentAction.OPTED_OUT,
        source=source,
        via=via,
        actor_user_id=actor_user_id,
    )
    # The automatic reminders on that channel stop with it (FUS-06), in this
    # transaction. Imported here: the sequence service reads consent.
    from app.modules.follow_ups.services.follow_up_sequences import SequenceService

    await SequenceService(session, tenant_id=tenant_id).stop_contact(
        contact_id, SequenceEndReason.OPTED_OUT, channel=channel.value
    )
    if source is OptOutSource.CUSTOMER:
        # The customer's own refusal soon after a campaign reached them
        # (PG-10); a colleague's note is not the campaign's result.
        await attribute_opt_out(session, tenant_id=tenant_id, contact_id=contact_id, at=at)
    logger.info(
        "campaign.opt_out_recorded",
        extra={
            "event": "campaign.opt_out_recorded",
            "contact_id": str(contact_id),
            "channel": channel.value,
            "source": source.value,
            "via": via.value,
        },
    )
    return True


async def record_resume(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    contact_id: uuid.UUID,
    channel: Channel,
    source: OptOutSource,
    via: OptOutVia,
    at: datetime,
    lifts: frozenset[OptOutVia] | None = None,
    actor_user_id: uuid.UUID | None = None,
) -> bool:
    """Record a re-admission to marketing on `channel`. Returns whether an opt-out was lifted.

    The resume is always recorded, if newer than the last one: it is the
    evidence that stops a replay of older opt-out evidence from undoing it
    (OMNI-030). The opt-out on that channel - and only that channel (ENT-19) -
    is lifted when `lifts` is None (a colleague's deliberate clear) or names
    the evidence it was recorded by: the provider's own resume undoes only what
    the provider's own stop recorded, never a stop word the customer sent.
    """
    consent = await ContactConsentRepository(session, tenant_id=tenant_id).lock(contact_id, channel)
    if consent.resumed_at is None or consent.resumed_at < at:
        consent.resumed_at = at
        consent.resume_source = source
        consent.resume_via = via
    if consent.marketing_opt_out_at is None:
        return False
    if lifts is not None and consent.opt_out_via not in lifts:
        return False
    consent.marketing_opt_out_at = None
    consent.opt_out_source = None
    consent.opt_out_via = None
    # Only a lifted opt-out is history (CD-07): a resume that found nothing to
    # lift changed nothing a person can see.
    _remember(
        session,
        tenant_id=tenant_id,
        contact_id=contact_id,
        channel=channel,
        action=ConsentAction.OPT_OUT_CLEARED,
        source=source,
        via=via,
        actor_user_id=actor_user_id,
    )
    logger.info(
        "campaign.opt_out_cleared",
        extra={
            "event": "campaign.opt_out_cleared",
            "contact_id": str(contact_id),
            "channel": channel.value,
            "via": via.value,
        },
    )
    return True


def _remember(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    contact_id: uuid.UUID,
    channel: Channel,
    action: ConsentAction,
    source: OptOutSource,
    via: OptOutVia,
    actor_user_id: uuid.UUID | None,
) -> None:
    """Stage one row of the consent history beside the change it records."""
    session.add(
        ContactConsentEvent(
            tenant_id=tenant_id,
            contact_id=contact_id,
            channel=channel,
            action=action,
            source=source,
            via=via,
            actor_user_id=actor_user_id,
        )
    )


class ConsentService:
    """What a member records about one customer's marketing consent."""

    def __init__(self, *, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._contacts = ContactRepository(session, tenant_id=tenant_id)

    async def set_opt_out(
        self,
        *,
        contact_id: uuid.UUID,
        channel: Channel,
        source: OptOutSource,
        at: datetime | None = None,
        actor_id: uuid.UUID | None = None,
    ) -> Contact:
        """Record that this person wants no marketing on `channel` (ENT-19).

        Idempotent, and it never moves the timestamp forward. The first refusal
        is the one that matters: a second "stop" from someone already opted out
        must not make it look as though they only just decided.
        """
        contact = await self._contacts.require_by_id(contact_id)
        # The same writer every other route uses (OMNI-030): recorded by a
        # colleague, whoever they say decided.
        await record_opt_out(
            self._session,
            tenant_id=self._tenant_id,
            contact_id=contact.id,
            channel=channel,
            source=source,
            via=OptOutVia.TEAM,
            at=at or datetime.now(UTC),
            actor_user_id=actor_id,
        )
        return contact

    async def opt_out_view(
        self, contact_id: uuid.UUID
    ) -> tuple[list[ContactIdentity], list[ContactChannelConsent]]:
        """A contact's identities and its consent on each channel (ENT-19).

        An opt-out covers the identities of its own channel - a WhatsApp phone
        and a WhatsApp business-scoped id alike - and none of another's.
        """
        identities = await ContactIdentityRepository(
            self._session, tenant_id=self._tenant_id
        ).list_for_contact(contact_id)
        consents = await ContactConsentRepository(
            self._session, tenant_id=self._tenant_id
        ).for_contact(contact_id)
        return identities, consents

    async def clear_opt_out(
        self, contact_id: uuid.UUID, *, channel: Channel, actor_id: uuid.UUID | None = None
    ) -> Contact:
        """Let this person receive marketing on `channel` again (ENT-19).

        A person's own decision to stop is not one a workspace should undo
        lightly, and this exists mostly for the case a colleague recorded it in
        error. What it cannot do is be triggered by anything automatic: nothing
        on the inbound path calls it, so a customer writing back after opting
        out does not silently re-enrol. The re-admission is recorded, so a
        replay of older opt-out evidence cannot undo it (OMNI-030).
        """
        contact = await self._contacts.require_by_id(contact_id)
        await record_resume(
            self._session,
            tenant_id=self._tenant_id,
            contact_id=contact.id,
            channel=channel,
            source=OptOutSource.TEAM,
            via=OptOutVia.TEAM,
            at=datetime.now(UTC),
            actor_user_id=actor_id,
        )
        return contact


__all__ = [
    "MAX_STOP_LENGTH",
    "STOP_WORDS",
    "ConsentService",
    "is_stop_request",
    "normalised",
    "record_opt_out",
    "record_resume",
]
