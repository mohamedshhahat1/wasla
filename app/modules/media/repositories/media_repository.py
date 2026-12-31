"""Data access for attached files.

`MediaRepository` is tenant-scoped like everything a request touches.
`ConversationMediaGate` is the one thing here that takes a lock, and it is a
separate class for the same reason `DueFollowUpClaim` is: locking a conversation
row is not an ordinary read, and a method that quietly did it from the middle of
a repository would be found by accident rather than on purpose.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.contracts import MediaLocatorKind
from app.modules.channels.models.channel import ChannelConnection, ConnectionStatus
from app.modules.channels.models.channel_event import ChannelEvent, ChannelEventState
from app.modules.conversations.models.conversation import Conversation, Message
from app.modules.media.models.media import (
    UNRESOLVED_MEDIA_STATUSES,
    MediaStatus,
    MediaStorageState,
    MessageMedia,
)
from app.modules.workspaces.models.enums import TenantStatus
from app.modules.workspaces.models.tenant import Tenant
from app.shared.database.repository import BaseRepository, TenantScopedRepository


@dataclass(frozen=True, slots=True)
class MediaServing:
    """Whether the platform is still serving the workspace and number a file came in on.

    Read as columns at the moment it is asked, never from mapped objects: a
    worker that loaded the conversation before a suspension would otherwise go
    on seeing the workspace it loaded (the same reasoning as
    `app.workflows.agent_turn.lifecycle`).
    """

    workspace_active: bool
    workspace_deleted: bool
    channel_available: bool


class MediaRepository(TenantScopedRepository[MessageMedia]):
    """Attached files of one workspace."""

    model = MessageMedia

    def _tenant_filter(self) -> ColumnElement[bool]:
        return MessageMedia.tenant_id == self.tenant_id

    async def get_by_id(self, media_id: uuid.UUID) -> MessageMedia | None:
        return await self._first(self._select().where(MessageMedia.id == media_id))

    async def require_by_id(self, media_id: uuid.UUID) -> MessageMedia:
        return await self._require(self._select().where(MessageMedia.id == media_id))

    async def get_for_message(self, message_id: uuid.UUID) -> MessageMedia | None:
        """The message's first file. A message may carry several; see `list_for_message`."""
        return await self._first(
            self._select()
            .where(MessageMedia.message_id == message_id)
            .order_by(MessageMedia.position)
        )

    async def list_for_message(self, message_id: uuid.UUID) -> list[MessageMedia]:
        """Every file a message carries, in the provider's order (OMNI-009)."""
        return await self._all(
            self._select()
            .where(MessageMedia.message_id == message_id)
            .order_by(MessageMedia.position)
        )

    async def lock_for_upload(self, media_id: uuid.UUID) -> MessageMedia:
        """Re-read this row under a row lock, so one object key is allocated once.

        The queue can deliver the same media job twice - a lease that expired
        while the worker was still holding it, a replay after a crash - and two
        attempts each allocating a key would each write an object, of which
        only one could end up on the row. The other would be an object with no
        owner, which is the exact failure ADR-087 exists to make impossible.

        Serialising the allocation is enough to prevent it: the second attempt
        waits, re-reads, finds the key the first one committed, and writes its
        bytes to that same key rather than to a new one.

        Tenant-scoped like every other read here, so the lock cannot be taken
        on a row belonging to somebody else. Held for the length of the intent
        transaction only, which makes no network call.

        `populate_existing` is not optional. Without it SQLAlchemy takes the
        lock, returns the instance already in the identity map, and leaves its
        attributes exactly as this session last saw them - so the caller would
        hold the lock and still be reading the values it was trying to
        re-check, which is the whole point of taking it.
        """
        return await self._require(
            self._select()
            .where(MessageMedia.id == media_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def list_for_conversation(self, conversation_id: uuid.UUID) -> list[MessageMedia]:
        return await self._all(
            self._select()
            .where(MessageMedia.conversation_id == conversation_id)
            .order_by(MessageMedia.created_at, MessageMedia.id)
        )

    async def record(
        self,
        *,
        message_id: uuid.UUID,
        conversation_id: uuid.UUID,
        wa_media_id: str | None,
        mime_type: str | None,
        filename: str | None,
        is_voice: bool,
        position: int = 0,
        locator_kind: MediaLocatorKind | None = None,
        locator: str | None = None,
        locator_expires_at: datetime | None = None,
    ) -> tuple[MessageMedia, bool]:
        """Note that a message carries a file at `position`. Returns the row and whether it is new.

        A position already recorded is returned as it stands. That is a webhook
        replay, and `UNIQUE(message_id, position)` would refuse a second row
        anyway - checking first turns a crash into a no-op.

        A WhatsApp handle given as `wa_media_id` is also recorded as a `handle`
        locator, which is what fetching reads (OMNI-009); the column is kept
        for the compatibility window.
        """
        existing = await self._first(
            self._select().where(
                MessageMedia.message_id == message_id,
                MessageMedia.position == position,
            )
        )
        if existing is not None:
            return existing, False

        if locator is None and wa_media_id is not None:
            locator_kind, locator = MediaLocatorKind.HANDLE, wa_media_id
        media = MessageMedia(
            tenant_id=self.tenant_id,
            message_id=message_id,
            conversation_id=conversation_id,
            position=position,
            wa_media_id=wa_media_id,
            locator_kind=locator_kind if locator is not None else None,
            locator=locator,
            locator_expires_at=locator_expires_at,
            status=MediaStatus.PENDING,
            mime_type=mime_type,
            filename=filename,
            is_voice=is_voice,
        )
        return self.add(media), True

    async def map_for_messages(
        self,
        message_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, MessageMedia]:
        """The files attached to these messages, keyed by message id.

        One query for a whole conversation window. The alternative - reaching
        through a relationship while rendering each message - is a query per
        message, and inside an async session it does not merely cost more, it
        raises.
        """
        if not message_ids:
            return {}

        rows = await self._all(
            self._select()
            .where(MessageMedia.message_id.in_(message_ids))
            .order_by(MessageMedia.message_id, MessageMedia.position.desc())
        )
        # Descending, so each message keeps its first file when the dict is built.
        return {row.message_id: row for row in rows}

    async def map_all_for_messages(
        self,
        message_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, list[MessageMedia]]:
        """Every file of these messages, by message, each in the provider's order."""
        if not message_ids:
            return {}
        rows = await self._all(
            self._select()
            .where(MessageMedia.message_id.in_(message_ids))
            .order_by(MessageMedia.message_id, MessageMedia.position)
        )
        grouped: dict[uuid.UUID, list[MessageMedia]] = {}
        for row in rows:
            grouped.setdefault(row.message_id, []).append(row)
        return grouped

    async def serving(self, conversation_id: uuid.UUID) -> MediaServing | None:
        """The lifecycle a file is processed under, read now (MEDIA-08).

        Tenant-scoped on the conversation, so another workspace's conversation
        reads as missing rather than as somebody else's state.
        """
        row = (
            await self._session.execute(
                select(
                    Tenant.status,
                    Tenant.deleted_at,
                    ChannelConnection.status,
                    ChannelConnection.released_at,
                )
                .select_from(Conversation)
                .join(Tenant, Tenant.id == Conversation.tenant_id)
                .join(
                    ChannelConnection,
                    and_(
                        ChannelConnection.id == Conversation.account_id,
                        ChannelConnection.tenant_id == Conversation.tenant_id,
                    ),
                )
                .where(
                    Conversation.id == conversation_id,
                    Conversation.tenant_id == self.tenant_id,
                )
            )
        ).one_or_none()
        if row is None:
            return None
        workspace_status, deleted_at, account_status, released_at = row
        return MediaServing(
            workspace_active=workspace_status is TenantStatus.ACTIVE,
            workspace_deleted=deleted_at is not None,
            channel_available=(account_status is ConnectionStatus.ACTIVE and released_at is None),
        )

    async def connection_for(self, conversation_id: uuid.UUID) -> ChannelConnection | None:
        """The connection a conversation's messages arrived on, read fresh.

        The owner of the credential an inbound file is fetched with (MEDIA-13),
        and the channel whose adapter fetches it. Decided here from the
        conversation, server-side - never from anything the job, the customer
        or a model supplies.
        """
        found: ChannelConnection | None = (
            await self._session.execute(
                select(ChannelConnection)
                .join(
                    Conversation,
                    and_(
                        Conversation.account_id == ChannelConnection.id,
                        Conversation.tenant_id == ChannelConnection.tenant_id,
                    ),
                )
                .where(
                    Conversation.id == conversation_id,
                    Conversation.tenant_id == self.tenant_id,
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        return found

    async def count_unresolved(self, conversation_id: uuid.UUID) -> int:
        """How many files on this conversation still owe it an answer."""
        statement = (
            select(func.count())
            .select_from(MessageMedia)
            .where(
                self._tenant_filter(),
                MessageMedia.conversation_id == conversation_id,
                MessageMedia.status.in_(UNRESOLVED_MEDIA_STATUSES),
            )
        )
        return int((await self._session.execute(statement)).scalar_one())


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


class PlatformMediaRepository(BaseRepository[MessageMedia]):
    """Attached files across every workspace, for the retention sweep.

    Unscoped, like `PlatformSubscriptionRepository` and for the same reason: a
    sweep that had to be told which workspace to look at would need a list of
    workspaces to iterate, which is a query per tenant to do the work of one.

    Kept as a separate class rather than a flag on `MediaRepository`, so that
    "this repository is not tenant-scoped" is a fact about the type and visible
    at every call site, instead of an argument somebody can pass by accident.
    Nothing reachable from a request constructs it.
    """

    model = MessageMedia

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)

    async def due_for_purge(self, *, cutoff: datetime, limit: int) -> list[MessageMedia]:
        """Fully stored files older than `cutoff`, plus anything mid-purge, oldest first.

        `STORED` and nothing looser. It used to be `storage_key IS NOT NULL`,
        which was the same set while a key could only exist once its object
        did; it is not the same set now that a key is committed before the
        write. An upload still in flight carries a key, is old enough the
        moment its message is, and deleting its object would be retention
        destroying a file nobody has finished writing - so `PENDING` is not
        here, and reconciliation owns those instead (ADR-087).

        `PURGING` is included for the same reason it always was: a claim that
        was not finished is exactly what the next pass has to pick up.

        Ordered oldest first so a backlog drains in the order it accumulated,
        and bounded so a deployment with a large one takes several passes
        rather than one enormous transaction.
        """
        statement = (
            select(MessageMedia)
            .where(
                MessageMedia.storage_state.in_(
                    (MediaStorageState.STORED, MediaStorageState.PURGING)
                ),
                MessageMedia.created_at < cutoff,
            )
            .order_by(MessageMedia.created_at, MessageMedia.id)
            .limit(limit)
        )
        return list((await self._session.execute(statement)).scalars().all())

    async def claimed_but_unfinished(self, *, limit: int) -> list[MessageMedia]:
        """Rows a sweep claimed and never completed, whatever their age now.

        Separate from `due_for_purge` because a claimed row can outlive its own
        eligibility: raise the retention period after a failed pass and the age
        query stops selecting the rows it left half-done. They would then stay
        claimed for ever with their objects still in the store, and no query
        anywhere would be looking for them.
        """
        statement = (
            select(MessageMedia)
            .where(MessageMedia.storage_state == MediaStorageState.PURGING)
            .order_by(MessageMedia.purge_started_at, MessageMedia.id)
            .limit(limit)
        )
        return list((await self._session.execute(statement)).scalars().all())

    async def pending_purge_count(self) -> int:
        """How many claimed files still have an object.

        Published as a metric. A number that stays above zero across sweeps is a
        store refusing deletions, which is otherwise invisible: the rows are
        claimed, the sweep reports itself as having run, and the volume does not
        shrink.
        """
        statement = (
            select(func.count())
            .select_from(MessageMedia)
            .where(MessageMedia.storage_state == MediaStorageState.PURGING)
        )
        return int((await self._session.execute(statement)).scalar_one())

    async def claim_stale_uploads(
        self,
        *,
        cutoff: datetime,
        limit: int,
    ) -> list[MessageMedia]:
        """Take ownership of upload intents whose write never finished.

        `FOR UPDATE SKIP LOCKED`, so two reconcilers divide the work instead of
        both verifying and both finalising the same object. The lock is what
        makes the claim; there is no claim *column* here, unlike retention,
        because unlike a purge this decision is cheap to repeat and the rows
        are few - a healthy deployment has none. Adding a column would mean a
        write before the work and a second write to release it, on a query that
        normally returns nothing.

        `cutoff` is the grace period: an intent younger than it belongs to a
        request or job that is very probably still running, and reconciling
        underneath it would race the finalisation it is about to do.

        The lock is held only for the length of the claiming transaction, which
        contains no network call. Verification happens afterwards, against a
        connection this is not holding (ADR-080).
        """
        statement = (
            select(MessageMedia)
            .where(
                MessageMedia.storage_state == MediaStorageState.PENDING,
                MessageMedia.upload_started_at < cutoff,
            )
            .order_by(MessageMedia.upload_started_at, MessageMedia.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self._session.execute(statement)).scalars().all())

    async def pending_upload_count(self) -> int:
        """How many uploads are in flight or stuck, across every workspace.

        A level, published like `pending_purge_count` is. Zero is the healthy
        reading; a number that stays above it across passes is a store that is
        accepting neither writes nor questions about them.
        """
        statement = (
            select(func.count())
            .select_from(MessageMedia)
            .where(MessageMedia.storage_state == MediaStorageState.PENDING)
        )
        return int((await self._session.execute(statement)).scalar_one())

    async def mismatched_count(self) -> int:
        """How many objects were found to disagree with the row that owns them.

        Never zero by accident. Anything above zero is an object in the bucket
        that Wasla wrote a key for and did not write the contents of, and it
        needs a person.
        """
        statement = (
            select(func.count())
            .select_from(MessageMedia)
            .where(MessageMedia.storage_state == MediaStorageState.MISMATCHED)
        )
        return int((await self._session.execute(statement)).scalar_one())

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

    async def claim_stranded(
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

    async def stranded_backlog(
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
