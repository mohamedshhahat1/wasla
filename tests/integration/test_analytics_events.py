"""Handoffs, recorded where the domain forgets them.

`conversations.mode` answers "who has this now". These tests are about the
questions it cannot answer - when did it move, how often, and who decided - and
about the distinction the whole table exists for: an agent giving up, a
classifier judging a customer angry, and a colleague taking over are three
different facts that land in the same column.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.services.sentiment_reader import SentimentReading
from app.modules.analytics.models import AnalyticsEventType, AnalyticsSource
from app.modules.analytics.repository import AnalyticsEventRepository
from app.modules.channels.contracts import MessageKind, MessageOrigin, MessageStatus
from app.modules.channels.models.whatsapp import WhatsAppAccount
from app.modules.contacts.models.contact import Contact
from app.modules.conversations.models.conversation import (
    Conversation,
    ConversationMode,
    Message,
    MessageDirection,
)
from app.modules.conversations.models.mood import SentimentLabel
from app.modules.conversations.services.inbox_service import InboxService
from app.modules.identity.models.user import User
from app.modules.workspaces.models.enums import TenantRole
from app.modules.workspaces.models.membership import Membership
from app.modules.workspaces.models.tenant import Tenant
from app.shared.openai.types import TokenUsage
from app.workflows.agent_turn.escalation import SentimentService
from tests.fakes import as_analyzer
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration


class StubAnalyzer:
    """Reads every message as furious, without a provider."""

    def __init__(self, label: SentimentLabel) -> None:
        self._label = label

    async def read(self, text: str) -> SentimentReading:
        return SentimentReading(
            label=self._label,
            score=-0.95,
            intent="complaint",
            confidence=0.95,
            model="gpt-4.1-mini",
            usage=TokenUsage(input_tokens=20, output_tokens=8, total_tokens=28),
        )


async def _conversation(session: AsyncSession, *, slug: str = "acme") -> tuple[Any, ...]:
    tenant = Tenant(timezone=TEST_TIMEZONE, name=slug.title(), slug=slug)
    session.add(tenant)
    await session.flush()

    account = WhatsAppAccount(
        tenant_id=tenant.id,
        phone_number_id=f"phone-{slug}",
        waba_id="555000111",
        display_phone_number="+201000000000",
    )
    contact = Contact(tenant_id=tenant.id, wa_id=f"2010000{slug}")
    session.add_all([account, contact])
    await session.flush()

    conversation = Conversation(
        tenant_id=tenant.id,
        contact_id=contact.id,
        account_id=account.id,
        mode=ConversationMode.AI,
    )
    session.add(conversation)
    await session.flush()
    return tenant, conversation


async def _colleague(session: AsyncSession, tenant: Tenant) -> User:
    """A member of the workspace, who a takeover makes the owner (PD-CRM-3)."""
    user = User(email=f"rep-{uuid.uuid4().hex[:8]}@acme.test", hashed_password="x")
    session.add(user)
    await session.flush()
    session.add(Membership(tenant_id=tenant.id, user_id=user.id, role=TenantRole.MEMBER))
    await session.flush()
    return user


async def _events(session: AsyncSession, tenant: Tenant) -> Sequence[Any]:
    return await AnalyticsEventRepository(session, tenant_id=tenant.id).counts()


async def test_a_colleague_taking_over_is_recorded_with_their_name(
    db_session: AsyncSession,
) -> None:
    tenant, conversation = await _conversation(db_session)
    user = await _colleague(db_session, tenant)

    inbox = InboxService(session=db_session, tenant_id=tenant.id)
    await inbox.set_mode(
        conversation_id=conversation.id,
        mode=ConversationMode.HUMAN,
        handoff_reason="Customer asked for a person.",
        actor=user,
    )
    await db_session.flush()

    events = await AnalyticsEventRepository(db_session, tenant_id=tenant.id).list_for_conversation(
        conversation.id
    )
    assert len(events) == 1
    assert events[0].event_type is AnalyticsEventType.HANDOFF
    assert events[0].source is AnalyticsSource.USER
    assert events[0].actor_id == user.id
    assert events[0].meta == {"reason": "Customer asked for a person."}


async def test_an_agent_giving_up_is_a_different_source(db_session: AsyncSession) -> None:
    tenant, conversation = await _conversation(db_session)
    inbox = InboxService(session=db_session, tenant_id=tenant.id)

    await inbox.hand_off(
        conversation_id=conversation.id,
        reason="I cannot help with refunds.",
        source=AnalyticsSource.AGENT,
    )
    await db_session.flush()

    counts = await _events(db_session, tenant)
    assert [(row.event_type, row.source, row.count) for row in counts] == [
        (AnalyticsEventType.HANDOFF, AnalyticsSource.AGENT, 1)
    ]


async def test_an_escalation_is_recorded_as_the_classifier_deciding(
    db_session: AsyncSession,
) -> None:
    """The count that says how often the product judged a customer angry."""
    tenant, conversation = await _conversation(db_session)
    message = Message(
        tenant_id=tenant.id,
        conversation_id=conversation.id,
        direction=MessageDirection.INBOUND,
        kind=MessageKind.TEXT,
        status=MessageStatus.RECEIVED,
        body="This is the third time I have asked.",
        origin=MessageOrigin.CUSTOMER,
    )
    db_session.add(message)
    await db_session.flush()

    service = SentimentService(
        session=db_session,
        tenant_id=tenant.id,
        analyzer=as_analyzer(StubAnalyzer(SentimentLabel.ANGRY)),
    )
    outcome = await service.assess(
        conversation_id=conversation.id,
        escalation_sentiment=SentimentLabel.ANGRY,
    )
    await db_session.flush()

    assert outcome.escalated is True
    counts = await _events(db_session, tenant)
    assert [(row.event_type, row.source, row.count) for row in counts] == [
        (AnalyticsEventType.HANDOFF, AnalyticsSource.SENTIMENT, 1)
    ]


async def test_setting_a_mode_it_already_has_is_not_a_second_handoff(
    db_session: AsyncSession,
) -> None:
    """Taking over a conversation a colleague already owns is not a handoff,
    and counting it would inflate the one number this table reports. Nor does it
    rewrite the reason the first colleague gave (PD-CRM-5)."""
    tenant, conversation = await _conversation(db_session)
    first = await _colleague(db_session, tenant)
    second = await _colleague(db_session, tenant)
    inbox = InboxService(session=db_session, tenant_id=tenant.id)

    await inbox.set_mode(
        conversation_id=conversation.id,
        mode=ConversationMode.HUMAN,
        handoff_reason="Pricing question.",
        actor=first,
    )
    await inbox.set_mode(
        conversation_id=conversation.id,
        mode=ConversationMode.HUMAN,
        handoff_reason="Actually, a billing question.",
        actor=second,
    )
    await db_session.flush()

    counts = await _events(db_session, tenant)
    assert [row.count for row in counts] == [1]
    assert conversation.handoff_reason == "Pricing question."
    assert conversation.assigned_to_id == first.id


async def test_giving_a_conversation_back_is_its_own_event(db_session: AsyncSession) -> None:
    tenant, conversation = await _conversation(db_session)
    actor = await _colleague(db_session, tenant)
    inbox = InboxService(session=db_session, tenant_id=tenant.id)

    await inbox.set_mode(conversation_id=conversation.id, mode=ConversationMode.HUMAN, actor=actor)
    await inbox.set_mode(conversation_id=conversation.id, mode=ConversationMode.AI, actor=actor)
    await db_session.flush()

    counts = {row.event_type: row.count for row in await _events(db_session, tenant)}
    assert counts == {
        AnalyticsEventType.HANDOFF: 1,
        AnalyticsEventType.HANDOFF_RESUMED: 1,
    }


async def test_a_conversation_handed_over_twice_is_one_conversation(
    db_session: AsyncSession,
) -> None:
    """Events and conversations are different counts, and both are wanted: a
    resolution rate built on events would punish the same conversation twice."""
    tenant, conversation = await _conversation(db_session)
    actor = await _colleague(db_session, tenant)
    inbox = InboxService(session=db_session, tenant_id=tenant.id)

    for _ in range(2):
        await inbox.set_mode(
            conversation_id=conversation.id, mode=ConversationMode.HUMAN, actor=actor
        )
        await inbox.set_mode(conversation_id=conversation.id, mode=ConversationMode.AI, actor=actor)
    await db_session.flush()

    repository = AnalyticsEventRepository(db_session, tenant_id=tenant.id)
    touched = await repository.conversations_touched(event_type=AnalyticsEventType.HANDOFF)
    counts = {row.event_type: row.count for row in await repository.counts()}
    assert touched == 1
    assert counts[AnalyticsEventType.HANDOFF] == 2


async def test_one_workspace_cannot_see_anothers_handoffs(db_session: AsyncSession) -> None:
    acme, acme_conversation = await _conversation(db_session, slug="acme")
    rival, _ = await _conversation(db_session, slug="rival")

    await InboxService(session=db_session, tenant_id=acme.id).set_mode(
        conversation_id=acme_conversation.id,
        mode=ConversationMode.HUMAN,
        actor=await _colleague(db_session, acme),
    )
    await db_session.flush()

    assert await _events(db_session, rival) == []
    assert [row.count for row in await _events(db_session, acme)] == [1]


async def test_another_workspaces_conversation_cannot_be_handed_over(
    db_session: AsyncSession,
) -> None:
    """The isolation that matters most here: the id arrives in a request."""
    from app.shared.exceptions import TenantIsolationError

    _, conversation = await _conversation(db_session, slug="acme")
    rival, _ = await _conversation(db_session, slug="rival")

    rival_member = await _colleague(db_session, rival)

    with pytest.raises(TenantIsolationError):
        await InboxService(session=db_session, tenant_id=rival.id).set_mode(
            conversation_id=conversation.id,
            mode=ConversationMode.HUMAN,
            actor=rival_member,
        )


async def test_an_event_belongs_to_the_transaction_that_caused_it(db_session: AsyncSession) -> None:
    """A handoff that rolled back did not happen."""
    tenant, conversation = await _conversation(db_session)
    actor = await _colleague(db_session, tenant)
    # Held as values: a rollback expires the instances, and reading an
    # attribute off one afterwards would try to reload it outside the loop.
    tenant_id, conversation_id = tenant.id, conversation.id
    await db_session.commit()

    await InboxService(session=db_session, tenant_id=tenant_id).set_mode(
        conversation_id=conversation_id,
        mode=ConversationMode.HUMAN,
        actor=actor,
    )
    await db_session.flush()
    await db_session.rollback()

    assert await AnalyticsEventRepository(db_session, tenant_id=tenant_id).counts() == []


async def test_an_unknown_conversation_records_nothing(db_session: AsyncSession) -> None:
    tenant, _ = await _conversation(db_session)
    actor = await _colleague(db_session, tenant)
    from app.shared.exceptions import TenantIsolationError

    with pytest.raises(TenantIsolationError):
        await InboxService(session=db_session, tenant_id=tenant.id).set_mode(
            conversation_id=uuid.uuid4(),
            mode=ConversationMode.HUMAN,
            actor=actor,
        )
    assert await _events(db_session, tenant) == []
