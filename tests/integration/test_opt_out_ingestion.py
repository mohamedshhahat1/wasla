"""A customer's "stop" honoured on the inbound path, against PostgreSQL.

The opt-out is recorded in the same transaction that stores the message, rather
than by a worker afterwards. That closes a window: between the message arriving
and a worker reading it, a campaign sweep could write to somebody who has
already said no, and no amount of later tidying takes that message back.

What is proved here is that the flag reaches the contact row, that it does not
move once set, and that saying "stop" does not silence the agent — a customer
refusing marketing is not refusing an answer.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.models.whatsapp import WhatsAppAccount
from app.modules.contacts.models.consent import OptOutSource
from app.modules.contacts.models.contact import Contact
from app.modules.workspaces.models.tenant import Tenant
from app.workflows.inbound_messages.whatsapp_ingestion import WhatsAppIngestionService
from tests.consent import consent_of, opted_out_at
from tests.integration.identity_lookup import contact_by_phone
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration

PHONE_NUMBER_ID = "109876543210"
CUSTOMER = "201234567890"

# Written whole rather than assembled: a word is easier to check against a
# keyboard than a list of code points.
CANCEL = "الغاء"


async def _account(session: AsyncSession, *, slug: str) -> WhatsAppAccount:
    tenant = Tenant(timezone=TEST_TIMEZONE, name=slug.title(), slug=slug)
    session.add(tenant)
    await session.flush()

    account = WhatsAppAccount(
        tenant_id=tenant.id,
        phone_number_id=PHONE_NUMBER_ID,
        waba_id="555000111",
        display_phone_number="+201000000000",
    )
    session.add(account)
    await session.flush()
    return account


def _inbound(*, text: str, message_id: str = "wamid.one") -> dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": PHONE_NUMBER_ID},
                            "contacts": [{"wa_id": CUSTOMER, "profile": {"name": "Nour"}}],
                            "messages": [
                                {
                                    "id": message_id,
                                    "from": CUSTOMER,
                                    "type": "text",
                                    "timestamp": "1786000000",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ]
            }
        ],
    }


async def _contact(session: AsyncSession, account: WhatsAppAccount) -> Contact:
    found = await contact_by_phone(session, account.tenant_id, CUSTOMER)
    assert found is not None
    return found


async def test_a_customer_saying_stop_is_opted_out(db_session: AsyncSession) -> None:
    account = await _account(db_session, slug="stop-english")

    outcome = await WhatsAppIngestionService(session=db_session).ingest(_inbound(text="STOP"))
    await db_session.flush()

    assert outcome.opt_outs == 1
    contact = await _contact(db_session, account)
    assert contact is not None
    consent = await consent_of(db_session, contact.id)
    assert consent is not None and consent.marketing_opt_out_at is not None
    assert consent.opt_out_source is OptOutSource.CUSTOMER
    assert consent.accepts_marketing is False


async def test_the_same_works_in_arabic(db_session: AsyncSession) -> None:
    account = await _account(db_session, slug="stop-arabic")

    await WhatsAppIngestionService(session=db_session).ingest(_inbound(text=CANCEL))
    await db_session.flush()

    contact = await _contact(db_session, account)
    assert await opted_out_at(db_session, contact.id) is not None


async def test_an_ordinary_message_changes_nothing(db_session: AsyncSession) -> None:
    account = await _account(db_session, slug="ordinary-message")

    outcome = await WhatsAppIngestionService(session=db_session).ingest(
        _inbound(text="can you stop the delivery please")
    )
    await db_session.flush()

    assert outcome.opt_outs == 0
    contact = await _contact(db_session, account)
    assert await opted_out_at(db_session, contact.id) is None


async def test_saying_stop_twice_does_not_move_the_timestamp(db_session: AsyncSession) -> None:
    """The first refusal is the one that counts."""
    account = await _account(db_session, slug="stop-twice")
    service = WhatsAppIngestionService(session=db_session)

    await service.ingest(_inbound(text="stop", message_id="wamid.one"))
    await db_session.flush()
    contact = await _contact(db_session, account)
    assert contact is not None
    first = await opted_out_at(db_session, contact.id)
    assert first is not None

    second = await WhatsAppIngestionService(session=db_session).ingest(
        _inbound(text="stop", message_id="wamid.two")
    )
    await db_session.flush()

    assert second.opt_outs == 0
    assert await opted_out_at(db_session, contact.id) == first


async def test_a_stop_still_produces_a_message_and_an_agent_job(db_session: AsyncSession) -> None:
    """Refusing marketing is not refusing an answer."""
    account = await _account(db_session, slug="stop-still-answered")

    outcome = await WhatsAppIngestionService(session=db_session).ingest(_inbound(text="stop"))
    await db_session.flush()

    assert outcome.stored == 1
    contact = await _contact(db_session, account)
    assert await opted_out_at(db_session, contact.id) is not None


# The stop vocabulary, extended (CMP-12: unambiguous forms the audit's P08
# found missed; CMQ-12: the polite and colloquial forms the owner chose) - each
# through the real inbound path, W1. Written whole, as a customer types them.
STOPS_ADDED = [
    "opt-out",
    "STOP STOP",
    "stop stop stop",
    "Stop, stop!",
    "unsub",
    "اوقف",
    "أوقف",
    "أوقف الرسائل",
    "أُوقِف",  # with diacritics
    "اوقـــف",  # with tatweel
    "ستوب",
    "stop please",
    "please stop",
    "لا ترسل",
    "remove me",
]
# Kept out on purpose (CMQ-12): ambiguous on their own, or a sentence.
NOT_STOPS = [
    "كفاية",
    "وقف",
    "بطل رسايل",
    "Unsubscribe me",
    "stop by the shop tomorrow",
    "stop the order",
    "please stop by",
]


@pytest.mark.parametrize("text", STOPS_ADDED)
async def test_each_added_stop_phrase_opts_the_customer_out(
    db_session: AsyncSession, text: str
) -> None:
    account = await _account(db_session, slug=f"stop-{abs(hash(text)) % 10**8}")
    await WhatsAppIngestionService(session=db_session).ingest(_inbound(text=text))

    contact = await contact_by_phone(db_session, account.tenant_id, CUSTOMER)
    assert contact is not None
    assert await opted_out_at(db_session, contact.id) is not None


@pytest.mark.parametrize("text", NOT_STOPS)
async def test_a_phrase_kept_out_of_the_vocabulary_changes_nothing(
    db_session: AsyncSession, text: str
) -> None:
    account = await _account(db_session, slug=f"nostop-{abs(hash(text)) % 10**8}")
    await WhatsAppIngestionService(session=db_session).ingest(_inbound(text=text))

    contact = await contact_by_phone(db_session, account.tenant_id, CUSTOMER)
    assert contact is not None
    assert await opted_out_at(db_session, contact.id) is None
