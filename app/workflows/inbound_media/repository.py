"""Whether a conversation's files are ready for an agent to answer, and which are stuck.

`ConversationMediaGate` takes a lock, and it is a separate class for the same
reason `DueFollowUpClaim` is: locking a conversation row is not an ordinary read,
and a method that quietly did it from the middle of a repository would be found
by accident rather than on purpose.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import ColumnElement, and_, exists, func, or_, select

from app.modules.channels.models.channel_event import ChannelEvent, ChannelEventState
from app.modules.conversations.models.conversation import Conversation, Message
from app.modules.media.models.media import UNRESOLVED_MEDIA_STATUSES, MessageMedia
from app.shared.database.repository import BaseRepository, TenantScopedRepository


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


class StrandedMediaSweep(BaseRepository[MessageMedia]):
    """Files no attempt is going to finish, across every workspace (MEDIA-03).

    Unscoped, like `PlatformMediaRepository` and for the same reason. Nothing
    reachable from a request constructs it.
    """

    model = MessageMedia

    def _stranded(
        self, *, claimed_before: datetime, created_before: datetime
    ) -> ColumnElement[bool]:
        """Unresolved files no attempt is honouring (MEDIA-03).

        Two kinds, measured against two horizons (`app.modules.media.rules.media_horizons`):

        - **claimed** - a worker took the file up and its claim is older than
          the longest an attempt can take. Its worker died, or its job was
          dead-lettered before it could say so.
        - **unclaimed** - nobody has taken it up (or the sweep last put it back)
          for longer than the queue's whole retry budget. Its job is lost.

        A file whose inbound event is still `received` is excluded: its media
        job never reached the queue, and `InboundRecoveryWorker` owns putting
        it there (ADR-102). Two sweeps racing to enqueue one file is how a
        conversation gets answered twice.
        """
        owed_to_inbound_recovery = exists().where(
            ChannelEvent.tenant_id == MessageMedia.tenant_id,
            ChannelEvent.account_id == Message.connection_id,
            ChannelEvent.event_id == Message.wa_message_id,
            ChannelEvent.state == ChannelEventState.RECEIVED,
        )
        return and_(
            MessageMedia.status.in_(UNRESOLVED_MEDIA_STATUSES),
            or_(
                and_(
                    MessageMedia.claim_id.is_not(None),
                    MessageMedia.claimed_at < claimed_before,
                ),
                and_(
                    MessageMedia.claim_id.is_(None),
                    func.coalesce(MessageMedia.claimed_at, MessageMedia.created_at)
                    < created_before,
                ),
            ),
            ~owed_to_inbound_recovery,
        )

    async def claim(
        self,
        *,
        claimed_before: datetime,
        created_before: datetime,
        limit: int,
    ) -> list[MessageMedia]:
        """Take the stranded files for one recovery pass, oldest first.

        `FOR UPDATE SKIP LOCKED` on the media rows only, so two sweeps divide
        the work and a row a live worker is finishing right now - which holds
        its lock for a few statements - is simply skipped until next time.
        """
        statement = (
            select(MessageMedia)
            .join(Message, Message.id == MessageMedia.message_id)
            .where(self._stranded(claimed_before=claimed_before, created_before=created_before))
            .order_by(MessageMedia.created_at, MessageMedia.id)
            .limit(limit)
            .with_for_update(of=MessageMedia, skip_locked=True)
        )
        return list((await self._session.execute(statement)).scalars().all())

    async def backlog(
        self,
        *,
        claimed_before: datetime,
        created_before: datetime,
        now: datetime,
    ) -> tuple[int, float]:
        """How many files are stranded right now, and how long the oldest has waited.

        The gauge the stranded-media alert reads. Zero is the healthy reading;
        the recovery sweep drains anything else within one pass, so a number
        that stays above zero means the sweep is not running or cannot finish.
        """
        statement = (
            select(
                func.count(),
                func.min(func.coalesce(MessageMedia.claimed_at, MessageMedia.created_at)),
            )
            .select_from(MessageMedia)
            .join(Message, Message.id == MessageMedia.message_id)
            .where(self._stranded(claimed_before=claimed_before, created_before=created_before))
        )
        count, oldest = (await self._session.execute(statement)).one()
        age = (now - oldest).total_seconds() if oldest is not None else 0.0
        return int(count), max(age, 0.0)
