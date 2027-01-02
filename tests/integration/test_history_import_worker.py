"""The WhatsApp history import, on the worker and the session a deployment runs (HI-06, HI-13).

`test_whatsapp_embedded_signup.py` calls the projector inside the test's own
transaction. Here every delivery commits by itself, as the webhook route
commits it, and `OnboardingWorker.run_once` projects what is waiting: up to
fifty deliveries, of every workspace, oldest first, in one transaction of the
application's own `Database`.

Found on 2026-12-31. A message that came twice in one pass was staged twice:
the second look did not see the first line, staged and not yet written. The
pass died on the message's unique key and rolled back, so nothing was imported
and every delivery stayed `received`; the next pass took the same oldest
deliveries and died the same way, and other workspaces' history waited behind
them. The shared `db_session` flushed by itself then, so the suite was green.

Since 2027-01-02 a delivery is projected alone: whatever goes wrong in one is
undone and tried again later, and the others of the pass are kept.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

import pytest
from sqlalchemy import delete, func, select

from app.modules.channels.models.channel_event import (
    ChannelEvent,
    ChannelEventKind,
    ChannelEventState,
)
from app.modules.channels.models.whatsapp import (
    OnboardingMethod,
    OnboardingMode,
    WhatsAppAccount,
)
from app.modules.contacts.models.contact import Contact
from app.modules.conversations.models.conversation import Conversation, Message
from app.modules.conversations.repositories.conversation_repository import MessageRepository
from app.modules.workspaces.models.tenant import Tenant
from app.shared.config.settings import Settings
from app.shared.database.session import Database
from app.workflows.inbound_messages.whatsapp_ingestion import WhatsAppIngestionService
from app.workflows.whatsapp_coexistence import worker as onboarding_worker
from app.workflows.whatsapp_coexistence.coexistence import GIVE_UP_AFTER, CoexistenceProjector
from app.workflows.whatsapp_coexistence.worker import OnboardingWorker
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration

CUSTOMER = "201234567890"
BUSINESS = "201000000099"


def _line(message_id: str) -> dict[str, Any]:
    """One message the customer wrote five days ago, as the app's history carries it."""
    at = datetime.now(UTC) - timedelta(days=5)
    return {
        "from": CUSTOMER,
        "id": message_id,
        "timestamp": str(int(at.timestamp())),
        "type": "text",
        "text": {"body": f"The words of {message_id}"},
        "history_context": {"status": "delivered"},
    }


class HistoryImport:
    """Workspaces with a Coexistence number, what the webhook stored, and the worker."""

    def __init__(self, database: Database, settings: Settings) -> None:
        self._database = database
        # No Meta app is configured, so a pass requests no sync and only projects.
        self.worker = OnboardingWorker(database=database, settings=settings)
        self.workspaces: list[uuid.UUID] = []

    async def workspace(self) -> uuid.UUID:
        tag = uuid.uuid4().hex[:10]
        async with self._database.session() as session:
            tenant = Tenant(timezone=TEST_TIMEZONE, name=f"History {tag}", slug=f"history-{tag}")
            session.add(tenant)
            await session.flush()
            session.add(
                WhatsAppAccount(
                    tenant_id=tenant.id,
                    phone_number_id=f"PN-{tenant.id.hex}",
                    waba_id=f"waba-{tag}",
                    display_phone_number=f"+{BUSINESS}",
                    onboarding_method=OnboardingMethod.EMBEDDED_SIGNUP.value,
                    onboarding_mode=OnboardingMode.COEXISTENCE.value,
                    onboarded_at=datetime.now(UTC),
                )
            )
        self.workspaces.append(tenant.id)
        return tenant.id

    async def deliver(self, tenant_id: uuid.UUID, *, chunk: int, lines: list[str]) -> None:
        """One `history` webhook of one chunk, stored and committed as the route does it."""
        payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "waba-history",
                    "changes": [
                        {
                            "field": "history",
                            "value": {
                                "messaging_product": "whatsapp",
                                "metadata": {
                                    "display_phone_number": BUSINESS,
                                    "phone_number_id": f"PN-{tenant_id.hex}",
                                },
                                "history": [
                                    {
                                        "metadata": {"phase": 0, "chunk_order": chunk},
                                        "threads": [
                                            {
                                                "id": CUSTOMER,
                                                "context": {"wa_id": CUSTOMER},
                                                "messages": [_line(line) for line in lines],
                                            }
                                        ],
                                    }
                                ],
                            },
                        }
                    ],
                }
            ],
        }
        async with self._database.session() as session:
            await WhatsAppIngestionService(session=session).ingest(payload)

    async def address_book(self, tenant_id: uuid.UUID, *, phone: str, name: str) -> None:
        """One `smb_app_state_sync` webhook of one contact."""
        value = {
            "messaging_product": "whatsapp",
            "metadata": {
                "display_phone_number": BUSINESS,
                "phone_number_id": f"PN-{tenant_id.hex}",
            },
            "state_sync": [
                {
                    "type": "contact",
                    "action": "add",
                    "contact": {"full_name": name, "phone_number": phone},
                }
            ],
        }
        changes = [{"field": "smb_app_state_sync", "value": value}]
        payload = {
            "object": "whatsapp_business_account",
            "entry": [{"id": "waba-history", "changes": changes}],
        }
        async with self._database.session() as session:
            await WhatsAppIngestionService(session=session).ingest(payload)

    async def names(self, tenant_id: uuid.UUID) -> list[str | None]:
        async with self._database.session() as session:
            found = await session.scalars(
                select(Contact.display_name).where(Contact.tenant_id == tenant_id)
            )
            return list(found)

    async def lines(self, tenant_id: uuid.UUID) -> list[str | None]:
        """The provider ids of the messages the workspace holds, one entry per row."""
        async with self._database.session() as session:
            found = await session.scalars(
                select(Message.wa_message_id)
                .where(Message.tenant_id == tenant_id)
                .order_by(Message.wa_message_id)
            )
            return list(found)

    async def deliveries(self, tenant_id: uuid.UUID) -> Counter[ChannelEventState]:
        async with self._database.session() as session:
            found = await session.scalars(
                select(ChannelEvent.state).where(
                    ChannelEvent.tenant_id == tenant_id,
                    ChannelEvent.kind == ChannelEventKind.HISTORY,
                )
            )
            return Counter(found)

    async def count(self, model: type[Contact] | type[Conversation], tenant_id: uuid.UUID) -> int:
        async with self._database.session() as session:
            found = await session.scalar(
                select(func.count()).select_from(model).where(model.tenant_id == tenant_id)
            )
            return int(found or 0)

    async def forget(self) -> None:
        async with self._database.session() as session:
            await session.execute(delete(Tenant).where(Tenant.id.in_(self.workspaces)))


@pytest.fixture
async def history(prepared_database: str) -> AsyncIterator[HistoryImport]:
    settings = Settings(_env_file=None, environment="test", database_url=prepared_database)
    database = Database(settings)
    world = HistoryImport(database, settings)
    try:
        yield world
    finally:
        await world.forget()
        await database.dispose()


async def test_a_message_in_two_chunks_of_one_pass_is_one_line(history: HistoryImport) -> None:
    """From a customer nobody has seen: one contact, one conversation, each line once."""
    workspace = await history.workspace()
    await history.deliver(workspace, chunk=1, lines=["wamid.twice"])
    await history.deliver(workspace, chunk=2, lines=["wamid.twice", "wamid.once"])

    await history.worker.run_once()

    assert await history.lines(workspace) == ["wamid.once", "wamid.twice"]
    assert await history.deliveries(workspace) == {ChannelEventState.PROCESSED: 2}
    assert await history.count(Contact, workspace) == 1
    assert await history.count(Conversation, workspace) == 1


async def test_a_message_twice_in_one_chunk_is_one_line(history: HistoryImport) -> None:
    workspace = await history.workspace()
    await history.deliver(workspace, chunk=1, lines=["wamid.twice", "wamid.once", "wamid.twice"])

    await history.worker.run_once()

    assert await history.lines(workspace) == ["wamid.once", "wamid.twice"]
    assert await history.deliveries(workspace) == {ChannelEventState.PROCESSED: 1}


class BrokenError(Exception):
    """A fault nobody foresaw, in the projection of one delivery."""


@pytest.fixture
def breaks(monkeypatch: pytest.MonkeyPatch) -> set[uuid.UUID]:
    """The workspaces whose history cannot be projected, whatever is tried."""
    broken: set[uuid.UUID] = set()
    projects = CoexistenceProjector._thread

    async def _thread(self: CoexistenceProjector, account: WhatsAppAccount, *rest: Any) -> None:
        await projects(self, account, *rest)
        if account.tenant_id in broken:
            raise BrokenError

    monkeypatch.setattr(CoexistenceProjector, "_thread", _thread)
    return broken


async def test_one_broken_delivery_holds_back_nobody(
    history: HistoryImport, breaks: set[uuid.UUID], caplog: pytest.LogCaptureFixture
) -> None:
    """What it had half written is undone, and everybody else's is kept."""
    before, broken, after = [await history.workspace() for _ in range(3)]
    breaks.add(broken)
    for workspace, line in ((before, "wamid.a"), (broken, "wamid.b"), (after, "wamid.c")):
        await history.deliver(workspace, chunk=1, lines=[line])

    _, tally = await history.worker.run_once()

    assert (tally.imported, tally.failed) == (2, 1)
    assert await history.lines(before) == ["wamid.a"]
    assert await history.lines(after) == ["wamid.c"]
    assert await history.lines(broken) == []
    assert await history.count(Contact, broken) == 0
    assert await history.deliveries(broken) == {ChannelEventState.RECEIVED: 1}
    said = "".join(record.getMessage() for record in caplog.records)
    assert "The words of" not in said


async def test_a_broken_delivery_is_tried_again_after_longer_and_longer(
    history: HistoryImport, breaks: set[uuid.UUID]
) -> None:
    workspace = await history.workspace()
    breaks.add(workspace)
    await history.deliver(workspace, chunk=1, lines=["wamid.a"])
    start = datetime.now(UTC)
    tried = []
    for minute in range(20):
        _, tally = await history.worker.run_once(now=start + timedelta(minutes=minute))
        if tally.failed:
            tried.append(minute)
    assert tried[0] == 0
    gaps = [later - earlier for earlier, later in pairwise(tried)]
    assert len(tried) < 8, "not every half a minute for three days"
    assert gaps == sorted(gaps), tried

    breaks.clear()
    await history.worker.run_once(now=start + timedelta(hours=2))
    assert await history.lines(workspace) == ["wamid.a"]
    assert await history.deliveries(workspace) == {ChannelEventState.PROCESSED: 1}


async def test_a_delivery_that_never_works_is_given_up_on_and_kept(
    history: HistoryImport, breaks: set[uuid.UUID]
) -> None:
    workspace = await history.workspace()
    breaks.add(workspace)
    await history.deliver(workspace, chunk=1, lines=["wamid.a"])
    late = datetime.now(UTC) + GIVE_UP_AFTER + timedelta(minutes=1)
    await history.worker.run_once(now=late)
    assert await history.deliveries(workspace) == {ChannelEventState.FAILED: 1}
    _, tally = await history.worker.run_once(now=late + timedelta(days=1))
    assert tally.events == 0


async def test_deliveries_that_wait_do_not_hide_the_ones_behind_them(
    history: HistoryImport, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Address books whose contacts do not exist yet keep their place at the front (CT-03)."""
    monkeypatch.setattr(onboarding_worker, "PROJECTION_BATCH", 2)
    waiting, other = await history.workspace(), await history.workspace()
    for number in range(5):
        await history.address_book(waiting, phone=f"20100000010{number}", name="Nobody Yet")
    await history.deliver(other, chunk=1, lines=["wamid.a"])
    await history.address_book(other, phone=CUSTOMER, name="Somebody")

    _, tally = await history.worker.run_once()

    assert (tally.contacts_waiting, tally.contacts_applied) == (5, 1)
    assert await history.names(other) == ["Somebody"]


async def test_deliveries_already_stuck_are_imported_by_the_next_pass(
    history: HistoryImport, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the fault left behind in a deployment needs no repair of its own."""
    workspace = await history.workspace()
    await history.deliver(workspace, chunk=1, lines=["wamid.twice"])
    await history.deliver(workspace, chunk=2, lines=["wamid.twice", "wamid.once"])

    async def sees_nothing(self: MessageRepository, *args: Any, **kwargs: Any) -> None:
        return None

    with monkeypatch.context() as as_it_was:
        # The fault itself: the look for a message this pass already holds finds nothing.
        as_it_was.setattr(MessageRepository, "find_provider_message", sees_nothing)
        as_it_was.setattr(MessageRepository, "get_by_wa_message_id", sees_nothing)
        await history.worker.run_once()
    # The repeated message stops its own delivery, no longer the one before it.
    assert await history.lines(workspace) == ["wamid.twice"]
    assert await history.deliveries(workspace) == {
        ChannelEventState.PROCESSED: 1,
        ChannelEventState.RECEIVED: 1,
    }

    await history.worker.run_once(now=datetime.now(UTC) + timedelta(minutes=5))

    assert await history.lines(workspace) == ["wamid.once", "wamid.twice"]
    assert await history.deliveries(workspace) == {ChannelEventState.PROCESSED: 2}


async def test_another_workspaces_history_does_not_wait_behind_a_repeated_message(
    history: HistoryImport,
) -> None:
    repeating, other = await history.workspace(), await history.workspace()
    await history.deliver(repeating, chunk=1, lines=["wamid.twice"])
    await history.deliver(repeating, chunk=2, lines=["wamid.twice"])
    await history.deliver(other, chunk=1, lines=["wamid.other"])

    await history.worker.run_once()

    assert await history.lines(other) == ["wamid.other"]
    assert await history.deliveries(other) == {ChannelEventState.PROCESSED: 1}
    assert await history.lines(repeating) == ["wamid.twice"]
