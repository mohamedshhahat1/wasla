"""Who is still waiting for an answer, and how many conversations each view holds.

Against PostgreSQL, through the real routes:

- waiting is decided by the transcript, not by who has read it: an answer from the AI
  ends it though nobody read the conversation, and reading it does not;
- a campaign, a failed send and imported history answer nothing;
- the numbers are exact past a page, the caller's own where they say so, and never
  another workspace's.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import update

from app.modules.channels.contracts import MessageKind, MessageOrigin, MessageStatus
from app.modules.conversations.models.conversation import (
    Conversation,
    ConversationStatus,
    Message,
    MessageDirection,
)
from tests.integration.test_conversation_read_state import desk, mark, recent, writer
from tests.integration.test_inbox_contract import LIST, Inbox, message, statements

__all__ = ["desk"]

pytestmark = pytest.mark.integration

COUNTS = f"{LIST}/counts"


async def said(
    desk: Inbox,
    conversation: Conversation,
    origin: MessageOrigin,
    *,
    status: MessageStatus = MessageStatus.SENT,
    imported: bool = False,
) -> None:
    """Something the business said in this conversation, by `origin`."""
    async with desk.database.session_factory() as session:
        session.add(
            Message(
                tenant_id=conversation.tenant_id,
                conversation_id=conversation.id,
                direction=MessageDirection.OUTBOUND,
                kind=MessageKind.TEXT,
                status=status,
                origin=origin,
                imported=imported,
                body="an answer",
            )
        )
        await session.commit()


async def waiting(desk: Inbox, **view: Any) -> set[str]:
    response = await desk.client.get(
        LIST, params={"awaiting_reply": "true", **view}, headers=desk.mine.owner.headers
    )
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["items"]}


@pytest.mark.parametrize(
    "origin",
    [
        MessageOrigin.HUMAN,
        MessageOrigin.AGENT,
        MessageOrigin.FOLLOW_UP,
        MessageOrigin.EXTERNAL,
    ],
)
async def test_an_answer_ends_the_wait_and_the_next_question_starts_it_again(
    desk: Inbox, origin: MessageOrigin
) -> None:
    conversation = await writer(desk)
    assert await waiting(desk) == set(), "nobody wrote yet"
    await message(desk.database, conversation, body="do you deliver?")
    assert await waiting(desk) == {str(conversation.id)}
    await said(desk, conversation, origin)
    assert await waiting(desk) == set()
    await message(desk.database, conversation, body="and on Friday?")
    assert await waiting(desk) == {str(conversation.id)}


async def test_reading_is_not_answering_and_an_answer_needs_no_reading(desk: Inbox) -> None:
    headers = desk.mine.owner.headers
    read = await writer(desk, name="Read")
    newest, _ = await message(desk.database, read, body="hello?")
    await mark(desk, read, newest.id, headers)
    answered = await writer(desk, name="Answered by the AI")
    await message(desk.database, answered, body="hours?")
    await said(desk, answered, MessageOrigin.AGENT)

    assert await waiting(desk) == {str(read.id)}
    unread = await desk.client.get(LIST, params={"unread": "true"}, headers=headers)
    assert {item["id"] for item in unread.json()["items"]} == {str(answered.id)}


async def test_a_campaign_a_test_and_a_failed_send_answer_nothing(desk: Inbox) -> None:
    conversation = await writer(desk)
    await message(desk.database, conversation, body="hello?")
    await said(desk, conversation, MessageOrigin.CAMPAIGN)
    await said(desk, conversation, MessageOrigin.CAMPAIGN_TEST)
    await said(desk, conversation, MessageOrigin.HUMAN, status=MessageStatus.FAILED)
    assert await waiting(desk) == {str(conversation.id)}


async def test_imported_history_neither_waits_nor_answers(desk: Inbox) -> None:
    """History arrives after the live message it is older than, so it is placed after it."""
    old = await writer(desk, name="Old")
    newest, _ = await message(desk.database, old, body="from last year")
    async with desk.database.session_factory() as session:
        await session.execute(update(Message).where(Message.id == newest.id).values(imported=True))
        await session.commit()
    live = await writer(desk, name="Live")
    await message(desk.database, live, body="today")
    await said(desk, live, MessageOrigin.EXTERNAL, imported=True)
    assert await waiting(desk) == {str(live.id)}


async def test_a_message_the_customer_took_back_waits_for_nothing(desk: Inbox) -> None:
    conversation = await writer(desk)
    newest, _ = await message(desk.database, conversation, body="wrong number")
    async with desk.database.session_factory() as session:
        await session.execute(
            update(Message).where(Message.id == newest.id).values(revoked_at=datetime.now(UTC))
        )
        await session.commit()
    assert await waiting(desk) == set()


async def test_the_waiting_view_combines_pages_and_binds_its_cursor(desk: Inbox) -> None:
    headers = desk.mine.owner.headers
    expected = []
    for index in range(5):
        conversation = await writer(
            desk, name=f"Pager {index}", last_message_at=recent() - timedelta(minutes=index)
        )
        await message(desk.database, conversation, body="hi")
        expected.append(str(conversation.id))
    answered = await writer(desk, name="Pager answered")
    await message(desk.database, answered, body="hi")
    await said(desk, answered, MessageOrigin.HUMAN)

    seen: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"awaiting_reply": "true", "limit": 2, "q": "Pager"}
        if cursor:
            params["cursor"] = cursor
        page = (await desk.client.get(LIST, params=params, headers=headers)).json()
        seen += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
        crossed = await desk.client.get(
            LIST, params={"cursor": cursor, "unread": "true", "q": "Pager"}, headers=headers
        )
        assert crossed.json()["error"]["code"] == "cursor_view_mismatch"
    assert seen == expected

    caught_up = await desk.client.get(
        LIST,
        params={"awaiting_reply": "true", "updated_since": datetime.now(UTC).isoformat()},
        headers=headers,
    )
    assert caught_up.json()["error"]["code"] == "inbox_view_with_updated_since"


async def test_the_counts_are_exact_past_a_page_and_each_members_own(desk: Inbox) -> None:
    shop = desk.mine
    for index in range(103):
        await writer(desk, name=f"Quiet {index}")
    mine = await writer(desk, name="Mine", assigned_to_id=shop.member.user_id)
    await message(desk.database, mine, body="hello?")
    answered = await writer(desk, name="Answered", assigned_to_id=shop.owner.user_id)
    await message(desk.database, answered, body="hours?")
    await said(desk, answered, MessageOrigin.AGENT)
    closed = await writer(desk, name="Closed", status=ConversationStatus.CLOSED)
    await message(desk.database, closed, body="bye")
    elsewhere = await writer(desk, shop=desk.theirs, name="Another shop's")
    await message(desk.database, elsewhere, body="hello?")

    with statements(desk.database) as seen:
        answer = await desk.client.get(COUNTS, headers=shop.member.headers)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {
        "open": 105,
        "unread": 2,
        "awaiting_reply": 1,
        "mine": 1,
        "unassigned": 103,
    }
    assert len([s for s in seen if "messages" in s]) == 1, "one statement, of one moment"
    theirs = await desk.client.get(COUNTS, headers=desk.theirs.owner.headers)
    assert theirs.json() == {
        "open": 1,
        "unread": 1,
        "awaiting_reply": 1,
        "mine": 0,
        "unassigned": 1,
    }


async def test_a_visitor_reads_neither_the_counts_nor_who_is_waiting(desk: Inbox) -> None:
    assert (await desk.client.get(COUNTS)).status_code == 401
    assert (await desk.client.get(LIST, params={"awaiting_reply": "true"})).status_code == 401
