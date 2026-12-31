"""Whether a conversation's files are ready for an agent to answer."""

from __future__ import annotations

import uuid

from sqlalchemy import ColumnElement, select

from app.modules.conversations.models.conversation import Conversation
from app.shared.database.repository import TenantScopedRepository


class ConversationMediaGate(TenantScopedRepository[Conversation]):
    """Serialises the decision to let an agent answer a conversation.

    The problem this exists for: one webhook delivery can carry two photographs,
    which become two media jobs, possibly on two workers. Each finishes, each
    asks "is anything still unread here?", and if both ask at the same moment
    both see nothing and both ask an agent to reply. The customer gets two
    answers to one question, because an agent turn - unlike ingestion - is not
    idempotent.

    Taking a row lock on the conversation turns that race into a queue. The
    second worker waits for the first to commit, then counts, then sees the
    truth. It is the cheapest correct answer available: no new table, no Redis
    key, and the lock is held for a single count.
    """

    model = Conversation

    def _tenant_filter(self) -> ColumnElement[bool]:
        return Conversation.tenant_id == self.tenant_id

    async def lock(self, conversation_id: uuid.UUID) -> None:
        """Hold this workspace's conversation row until the transaction ends.

        Deliberately returns nothing. The row is not the point - the ordering
        is - and returning it would invite a caller to read it and believe the
        lock was about its contents.

        The tenant predicate is here for uniformity rather than because
        anything leaked without it (F-10, carried over as M-04). This selects
        one column, hands back nothing, and its only reachable argument is a
        `media.conversation_id` read moments earlier through a scoped
        repository - so the unscoped version disclosed nothing and locked
        nothing it should not have.

        It is still worth closing, because the repository's tenancy rule is
        that the predicate lives in one place and a subclass that forgets it
        cannot be constructed. One conversation addressed by id alone was the
        single exception to that, and an exception is what a reader has to
        remember. `TenantScopedRepository` makes forgetting a `TypeError`.

        The tenant comes from the job the media row was loaded under, never
        from anything the row itself carries: a predicate fed by the value it
        is supposed to constrain is decoration.
        """
        await self._session.execute(
            select(Conversation.id)
            .where(self._tenant_filter())
            .where(Conversation.id == conversation_id)
            .with_for_update()
        )
