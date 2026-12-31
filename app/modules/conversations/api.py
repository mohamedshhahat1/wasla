"""Conversation and messaging endpoints.

Every route is workspace-scoped through the active workspace dependency, so a
conversation id belonging to another workspace answers not-found.

These are operational routes: any member of the workspace may read, reply, hand
off and assign. Restricting them to admins would stop the people who actually
staff an inbox from using it.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, File, Form, Header, Query, Request, Response, UploadFile, status

from app.api.dependencies import FollowUpServiceDep
from app.modules.billing.models.invoice import MAX_IDEMPOTENCY_KEY_LENGTH
from app.modules.channels.contracts import MessageOrigin
from app.modules.channels.gateway.policy import REQUEST_CAPTION_CEILING
from app.modules.conversations.dependencies import (
    InboxServiceDep,
    MessagingServiceDep,
    ReadStateServiceDep,
)
from app.modules.conversations.models.conversation import Conversation, ConversationMode, Message
from app.modules.conversations.models.mood import ConversationPriority
from app.modules.conversations.repositories.read_state_repository import EMPTY_READ_STATE, ReadState
from app.modules.conversations.schemas import (
    AssignmentRequest,
    ConversationListPage,
    ConversationRead,
    LastMessageRead,
    MarkReadRequest,
    MessageRead,
    ModeUpdateRequest,
    ParticipantRead,
    PriorityUpdateRequest,
    ReadByRead,
    ReadMarkerRead,
    ReadStateRead,
    SendTemplateRequest,
    SendTextRequest,
    TemplateSentRead,
    UnreadSummaryRead,
    excerpt,
)
from app.modules.conversations.services.inbox_service import InboxService, InboxStatus
from app.modules.conversations.services.messaging_service import MessagingService
from app.modules.media.dependencies import MediaServiceDep
from app.modules.media.services.media_retention_service import purge_reason
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.schemas.follow_up import FollowUpHistoryRead, FollowUpStateRead
from app.services.follow_up_sequences import SequenceService
from app.services.realtime_streams import open_streams
from app.shared.channel import Channel
from app.shared.database.pagination import MAX_CURSOR_LENGTH
from app.shared.exceptions import NotFoundError, ValidationError
from app.shared.http.dependencies import RedisDep, SessionDep, SettingsDep
from app.shared.http.pagination import CursorPage
from app.shared.http.providers import MediaStorageDep
from app.shared.http.route import CommittingRoute
from app.shared.http.uploads import read_capped
from app.shared.text.media_types import CANONICAL_TYPES
from app.shared.text.text import StorableText
from app.workflows.agent_turn.dependencies import SentimentServiceDep

# The header a caller sends to say "this is the same request as before", so a
# double-clicked button or a retried mobile request produces one message rather
# than two. Opaque and client-generated: Wasla never infers one, because
# sending the same words twice is something people legitimately do and
# suppressing a duplicate body would swallow real intent (MSG-15).
#
# Scoped to the workspace, and a key reused for *different* content answers 409
# rather than silently returning the earlier message.
IdempotencyKeyHeader = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        max_length=MAX_IDEMPOTENCY_KEY_LENGTH,
        description=(
            "An opaque key of your own. Repeating a request with the same key "
            "returns the original message instead of sending a second one."
        ),
    ),
]


router = APIRouter(route_class=CommittingRoute, prefix="/conversations", tags=["conversations"])

LimitQuery = Annotated[int, Query(ge=1, le=100)]
# Opaque to callers: it comes from a previous page's `next_cursor` and is not
# meant to be constructed by hand. Bounded so a long query string is rejected
# before any decoding is attempted.
CursorQuery = Annotated[str | None, Query(max_length=MAX_CURSOR_LENGTH)]

# How long the inbox waits before polling again (RT-04, RT-07): with a stream
# open the poll is only the safety net behind it.
POLL_WITHOUT_STREAM_SECONDS = 30
POLL_WITH_STREAM_SECONDS = 60

# A search longer than this is refused by validation before it is read; the
# service's own bound (100) answers `search_term_invalid` below it (FEB-05).
SEARCH_QUERY_CEILING = 1_000

# The largest caption any supported channel accepts (OMNI-044); each channel's
# own limit is applied by the send.
MAX_CAPTION_LENGTH = REQUEST_CAPTION_CEILING


async def _present_all(
    conversations: Sequence[Conversation],
    *,
    inbox: InboxService,
    messaging: MessagingService,
) -> list[ConversationRead]:
    """Render conversations for the API, their participants and read states in one query each."""
    participants = await inbox.participants(conversations)
    states = await inbox.read_states(conversations)
    reads: list[ConversationRead] = []
    for conversation in conversations:
        who = participants[conversation.participant_identity_id]
        state = states.get(conversation.id, EMPTY_READ_STATE)
        reads.append(
            ConversationRead.from_model(
                conversation,
                service_window_open=messaging.window_open(conversation),
                reply_policy=messaging.reply_policy(conversation),
                participant=ParticipantRead.from_model(
                    who.identity, display_name=who.display_name, lead_id=who.lead_id
                ),
                unread_count=state.unread_count,
                last_message=_last_message(state),
                read=_read_marker(state),
            )
        )
    return reads


def _last_message(state: ReadState) -> LastMessageRead | None:
    last = state.last_message
    if last is None:
        return None
    return LastMessageRead(
        id=last.id,
        direction=last.direction,
        kind=last.kind,
        excerpt=excerpt(last.body),
        created_at=last.created_at,
    )


def _read_marker(state: ReadState) -> ReadMarkerRead | None:
    marker = state.read
    if marker is None:
        return None
    return ReadMarkerRead(
        message_id=marker.message_id,
        by=ReadByRead(user_id=marker.by_user_id, display_name=marker.by_name),
        at=marker.at,
    )


def _read_state(state: ReadState) -> ReadStateRead:
    return ReadStateRead(unread_count=state.unread_count, read=_read_marker(state))


async def _present_messages(
    messages: Sequence[Message], *, inbox: InboxService
) -> list[MessageRead]:
    """Render messages for the API, the files of all of them read in one query (FEB-03)."""
    media = await inbox.media_for(messages)
    return [
        MessageRead.from_model(message, media=media.get(message.id, ())) for message in messages
    ]


async def _present(
    conversation: Conversation,
    *,
    inbox: InboxService,
    messaging: MessagingService,
) -> ConversationRead:
    return (await _present_all([conversation], inbox=inbox, messaging=messaging))[0]


@router.get(
    "",
    response_model=ConversationListPage,
    responses={304: {"description": "Nothing changed since the ETag sent (first page)."}},
)
async def list_conversations(
    request: Request,
    workspace: ActiveWorkspaceDep,
    inbox: InboxServiceDep,
    messaging: MessagingServiceDep,
    redis: RedisDep,
    settings: SettingsDep,
    limit: LimitQuery = 50,
    cursor: CursorQuery = None,
    priority: ConversationPriority | None = None,
    channel: Channel | None = None,
    connection_id: uuid.UUID | None = None,
    updated_since: datetime | None = None,
    view_status: Annotated[InboxStatus | None, Query(alias="status")] = None,
    assigned_to: Annotated[
        str | None,
        Query(max_length=36, description="me, none, or a member's id (FEB-05)."),
    ] = None,
    mode: ConversationMode | None = None,
    unread: Annotated[
        bool,
        Query(description="Only conversations with a customer message nobody has seen (UR-09)."),
    ] = False,
    contact_id: Annotated[
        uuid.UUID | None,
        Query(description="Only this customer's conversations (FEB-19)."),
    ] = None,
    q: Annotated[
        str | None,
        Query(
            max_length=SEARCH_QUERY_CEILING,
            description=(
                "The customer's name or number, 2 to 100 characters (422 search_term_invalid). "
                "Never logged; keep it out of a page's address."
            ),
        ),
    ] = None,
) -> Response:
    """Open conversations, most recently active first.

    Paged by cursor rather than offset: the inbox is written to while it is
    being read, and an offset would let an arriving conversation push a row
    across the page boundary.

    `priority` narrows the list without reordering it, so the flagged queue can
    be worked deliberately while the default view stays as it was. `channel`
    and `connection_id` narrow it the same way, to one channel or one
    connection.

    **Views** (FEB-05): `status` - `open`, `pending`, `closed` or `all`; without
    it, everything not closed, as before. `assigned_to` - `me`, `none` or a
    member's id (one of another workspace matches nothing). `mode` - `ai` or
    `human`. `q` - the customer's name or number. `unread=true` - only
    conversations holding a customer message nobody has seen (UR-09).
    `contact_id` - one customer's conversations (FEB-19); with `status=all`,
    every one of them; a contact of another workspace matches nothing. They
    combine, and keep the same order. A `next_cursor` belongs to the view it came from: presented
    with other filters it is refused, 422 `cursor_view_mismatch`.

    **Catching up** (RT-04): `updated_since` (with its offset) lists every
    conversation changed at or after it - closed ones too - oldest change
    first. The first page carries an `ETag`: send it back as `If-None-Match`
    and an unchanged inbox answers 304. Poll after `poll_after_seconds`: 30
    with no event stream open, 60 with one.
    """
    if updated_since is not None:
        if updated_since.utcoffset() is None:
            raise ValidationError(
                "updated_since needs a UTC offset, for example 2026-10-30T09:00:00+02:00.",
                error_code="updated_since_needs_offset",
            )
        if unread or any(
            value is not None for value in (view_status, assigned_to, mode, q, contact_id)
        ):
            # Catching up lists every change, closed ones included; a view of
            # it would hide the very changes the client is catching up on.
            raise ValidationError(
                "updated_since lists every change; it takes no status, assigned_to, mode, q, "
                "unread or contact_id.",
                error_code="inbox_view_with_updated_since",
            )
        page = await inbox.list_changed_since(since=updated_since, limit=limit, cursor=cursor)
    else:
        page = await inbox.list_conversations(
            limit=limit,
            cursor=cursor,
            priority=priority,
            channel=channel,
            connection_id=connection_id,
            status=view_status,
            assigned_to=assigned_to,
            mode=mode,
            q=q,
            viewer_id=workspace.user.id,
            unread=unread,
            contact_id=contact_id,
        )
    try:
        streaming = await open_streams(
            redis.client,
            user_id=workspace.user.id,
            keepalive_seconds=settings.rt_keepalive_seconds,
        )
    except Exception:
        streaming = 0
    body = ConversationListPage(
        items=await _present_all(page.items, inbox=inbox, messaging=messaging),
        next_cursor=page.next_cursor,
        poll_after_seconds=POLL_WITH_STREAM_SECONDS if streaming else POLL_WITHOUT_STREAM_SECONDS,
    )
    headers = {"Cache-Control": "no-cache"}
    if cursor is None:
        stable = [
            [str(item.id), item.updated_at.isoformat() if item.updated_at else None]
            for item in body.items
        ]
        tag = (
            '"'
            + hashlib.sha256(
                json.dumps([stable, body.next_cursor, body.poll_after_seconds]).encode()
            ).hexdigest()[:32]
            + '"'
        )
        if request.headers.get("If-None-Match") == tag:
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers={"ETag": tag})
        headers["ETag"] = tag
    return Response(content=body.model_dump_json(), media_type="application/json", headers=headers)


@router.get("/unread-summary", response_model=UnreadSummaryRead)
async def unread_summary(reads: ReadStateServiceDep) -> UnreadSummaryRead:
    """The workspace's customer messages nobody has seen yet, over conversations not closed.

    Shared by the team - the same for every member - and capped at 1000 each
    (UR-10). There is no event of its own: refetch on `message.created` and on
    `conversation.updated` whose fields include `read` or `status`.
    """
    messages, conversations = await reads.summary()
    return UnreadSummaryRead(unread_messages=messages, unread_conversations=conversations)


@router.post("/{conversation_id}/read", response_model=ReadStateRead)
async def mark_read(
    conversation_id: uuid.UUID,
    payload: MarkReadRequest,
    workspace: ActiveWorkspaceDep,
    reads: ReadStateServiceDep,
) -> ReadStateRead:
    """Mark the conversation read up to a message, for the whole team (UR-06).

    Forward only: an older or equal message changes nothing, not even who and
    when. A message of another conversation is 404. Emits `conversation.updated`
    with `read` when the position moved.
    """
    state = await reads.mark_read(
        conversation_id=conversation_id,
        up_to_message_id=payload.up_to_message_id,
        actor=workspace.user,
    )
    return _read_state(state)


@router.post("/{conversation_id}/unread", response_model=ReadStateRead)
async def mark_unread(
    conversation_id: uuid.UUID,
    workspace: ActiveWorkspaceDep,
    reads: ReadStateServiceDep,
) -> ReadStateRead:
    """Mark the customer's newest message unread again, for the whole team (UR-11).

    The one way the read position moves back. A conversation the customer
    never wrote in answers its state unchanged.
    """
    state = await reads.mark_unread(conversation_id=conversation_id, actor=workspace.user)
    return _read_state(state)


@router.get("/{conversation_id}", response_model=ConversationRead)
async def get_conversation(
    conversation_id: uuid.UUID,
    workspace: ActiveWorkspaceDep,
    inbox: InboxServiceDep,
    messaging: MessagingServiceDep,
    session: SessionDep,
) -> ConversationRead:
    """One conversation, with its follow-ups' state (FUS-09)."""
    conversation = await inbox.get_conversation(conversation_id)
    read = await _present(conversation, inbox=inbox, messaging=messaging)
    state = await SequenceService(session, tenant_id=workspace.tenant.id).state(conversation.id)
    read.follow_up = FollowUpStateRead.from_state(state, timezone=workspace.tenant.timezone)
    return read


@router.get(
    "/{conversation_id}/follow-ups",
    response_model=CursorPage[FollowUpHistoryRead],
    summary="A conversation's follow-up history",
)
async def list_conversation_follow_ups(
    conversation_id: uuid.UUID,
    workspace: ActiveWorkspaceDep,
    inbox: InboxServiceDep,
    follow_ups: FollowUpServiceDep,
    limit: LimitQuery = 50,
    cursor: CursorQuery = None,
) -> CursorPage[FollowUpHistoryRead]:
    """Every follow-up of the conversation, latest due first: steps, one-offs, outcomes, reasons.

    The text is shown for a sent one only; what the model wrote for a step it
    skipped is never kept or shown (FUS-09).
    """
    await inbox.get_conversation(conversation_id)
    page = await follow_ups.list_follow_ups(
        conversation_id=conversation_id, limit=limit, cursor=cursor
    )
    return CursorPage[FollowUpHistoryRead](
        items=[
            FollowUpHistoryRead.from_model(row, timezone=workspace.tenant.timezone)
            for row in page.items
        ],
        next_cursor=page.next_cursor,
    )


@router.delete(
    "/{conversation_id}/follow-up",
    response_model=FollowUpStateRead,
    summary="Stop this conversation's automatic follow-ups",
)
async def stop_conversation_follow_ups(
    conversation_id: uuid.UUID,
    workspace: ActiveWorkspaceDep,
    inbox: InboxServiceDep,
    session: SessionDep,
) -> FollowUpStateRead:
    """Any member who may reply here: the run ends `stopped_by_person`, audited (FUS-09).

    Nothing waiting is not an error: the current state is returned. A
    reminder whose send has already been committed is not recalled.
    """
    await inbox.get_conversation(conversation_id)
    sequences = SequenceService(session, tenant_id=workspace.tenant.id)
    await sequences.stop_by_person(conversation_id, actor=workspace.user)
    state = await sequences.state(conversation_id)
    return FollowUpStateRead.from_state(state, timezone=workspace.tenant.timezone)


@router.get("/{conversation_id}/messages", response_model=CursorPage[MessageRead])
async def list_messages(
    conversation_id: uuid.UUID,
    inbox: InboxServiceDep,
    limit: LimitQuery = 50,
    cursor: CursorQuery = None,
    after: uuid.UUID | None = None,
) -> CursorPage[MessageRead]:
    """Most recent messages first - or, with `after` (a message id), the messages after it,
    oldest first, for a client catching up after a stream event (RT-04)."""
    if after is not None:
        newer = await inbox.list_messages_after(
            conversation_id=conversation_id, message_id=after, limit=limit
        )
        return CursorPage[MessageRead](
            items=await _present_messages(newer, inbox=inbox), next_cursor=None
        )
    page = await inbox.list_messages(
        conversation_id=conversation_id,
        limit=limit,
        cursor=cursor,
    )
    return CursorPage[MessageRead](
        items=await _present_messages(page.items, inbox=inbox),
        next_cursor=page.next_cursor,
    )


@router.post(
    "/{conversation_id}/messages",
    response_model=MessageRead,
    status_code=status.HTTP_201_CREATED,
)
async def send_text(
    conversation_id: uuid.UUID,
    payload: SendTextRequest,
    workspace: ActiveWorkspaceDep,
    messaging: MessagingServiceDep,
    inbox: InboxServiceDep,
    reads: ReadStateServiceDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> MessageRead:
    """Send free text, allowed only inside the 24-hour service window.

    Answers 201 even when Meta rejects the message: the attempt is recorded, and
    the returned status says whether it was sent or failed.

    Send `Idempotency-Key` to make a retry safe. Without one, a double-clicked
    button or a replayed request is two messages on the customer's phone.

    A member's reply marks the conversation read up to the message before it,
    and assigns an unassigned conversation to them (UR-06).
    """
    replayed = await inbox.idempotency_key_used(idempotency_key)
    message = await messaging.send_text(
        conversation_id=conversation_id,
        body=payload.body,
        preview_url=payload.preview_url,
        sent_by_id=workspace.user.id,
        idempotency_key=idempotency_key,
        origin=MessageOrigin.HUMAN,
    )
    await reads.after_member_reply(
        message=message, actor=workspace.user, inbox=inbox, replayed=replayed
    )
    return (await _present_messages([message], inbox=inbox))[0]


@router.post(
    "/{conversation_id}/messages/template",
    response_model=TemplateSentRead,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {
            "description": (
                "portfolio_limit_reached: Meta's messaging limit is used at 100 %; "
                "details {available_at, available_at_local}."
            )
        },
        422: {
            "description": (
                "header_media_must_be_uploaded, header_media_required, "
                "header_media_kind_mismatch (HMT-02)."
            )
        },
    },
)
async def send_template(
    conversation_id: uuid.UUID,
    payload: SendTemplateRequest,
    workspace: ActiveWorkspaceDep,
    messaging: MessagingServiceDep,
    storage: MediaStorageDep,
    inbox: InboxServiceDep,
    reads: ReadStateServiceDep,
    idempotency_key: IdempotencyKeyHeader = None,
) -> TemplateSentRead:
    """Send an approved template, which is valid outside the service window.

    Refused with 422 when the local registry records the template as paused,
    rejected or disabled. A template the registry has never heard of is allowed
    through, because a workspace that has not synced cannot be told apart from
    one whose template does not exist. Refused with 409 at 100 % of Meta's
    messaging limit, with when it can go (FLIM-02); sent while the limit is
    unknown, with the notice `messaging_limit_unknown`.

    Send `Idempotency-Key` to make a retry safe. Like text, a member's template
    marks read and assigns an unassigned conversation (UR-06).
    """
    replayed = await inbox.idempotency_key_used(idempotency_key)
    message, notices = await messaging.send_manual_template(
        conversation_id=conversation_id,
        name=payload.name,
        language=payload.language,
        components=payload.components,
        sent_by_id=workspace.user.id,
        idempotency_key=idempotency_key,
        # A marketing template is admin-only and opt-out-checked (CMQ-02).
        sender_role=workspace.role,
        header_media_id=payload.header_media_id,
        storage=storage,
    )
    await reads.after_member_reply(
        message=message, actor=workspace.user, inbox=inbox, replayed=replayed
    )
    read = (await _present_messages([message], inbox=inbox))[0]
    return TemplateSentRead(**read.model_dump(), notices=notices)


@router.post(
    "/{conversation_id}/messages/media",
    response_model=MessageRead,
    status_code=status.HTTP_201_CREATED,
)
async def send_media(
    conversation_id: uuid.UUID,
    workspace: ActiveWorkspaceDep,
    messaging: MessagingServiceDep,
    storage: MediaStorageDep,
    inbox: InboxServiceDep,
    reads: ReadStateServiceDep,
    file: Annotated[UploadFile, File()],
    caption: Annotated[StorableText | None, Form(max_length=MAX_CAPTION_LENGTH)] = None,
    idempotency_key: IdempotencyKeyHeader = None,
) -> MessageRead:
    """Send an attachment, which Meta receives as an upload rather than a link.

    Multipart rather than JSON: base64 in a request body inflates a file by a
    third and has to be held in memory twice.

    An attachment is a free-form message, so the 24-hour service window applies
    exactly as it does to text. Answers 201 even when Meta rejects it - the
    attempt is recorded, and the returned status says whether it was sent.
    """
    content = await read_capped(file)
    if not content:
        raise ValidationError("The uploaded file is empty.")

    replayed = await inbox.idempotency_key_used(idempotency_key)
    message = await messaging.send_media(
        conversation_id=conversation_id,
        idempotency_key=idempotency_key,
        origin=MessageOrigin.HUMAN,
        content=content,
        # `content_type` is what the browser claimed, and it is treated as a
        # hint from here. The service resolves the real type from the file's
        # own bytes and refuses a claim that contradicts them (SEC-09); what
        # Meta is told, what is stored and what is served back all come from
        # that result rather than from this header.
        mime_type=file.content_type,
        filename=file.filename,
        caption=caption,
        sent_by_id=workspace.user.id,
        storage=storage,
    )
    await reads.after_member_reply(
        message=message, actor=workspace.user, inbox=inbox, replayed=replayed
    )
    return (await _present_messages([message], inbox=inbox))[0]


@router.get("/{conversation_id}/media/{media_id}")
async def download_media(
    conversation_id: uuid.UUID,
    media_id: uuid.UUID,
    media_service: MediaServiceDep,
    workspace: ActiveWorkspaceDep,
) -> Response:
    """The stored bytes of one attachment.

    Streamed back through the application rather than served from a public URL.
    A customer's photograph is workspace data, and a link that needs no
    authentication is a link that can be forwarded out of the workspace.

    `Content-Disposition: attachment` is not decoration. Serving a customer-
    supplied file inline invites the browser to render it on this origin, which
    turns an uploaded HTML file into a script running against the session
    viewing it.
    """
    media = await media_service.get(media_id)
    if media.conversation_id != conversation_id:
        # The media exists in this workspace but not on this conversation.
        # Answered as not-found rather than as a mismatch, which would confirm
        # the id names something real.
        raise NotFoundError()

    reason = purge_reason(media)
    if reason is not None:
        # Retention removed the file. Said plainly rather than left to fail as a
        # storage error, because "this was deleted on purpose" and "the store is
        # unavailable" are different sentences, a colleague acts on them
        # differently, and only this row can tell them apart (ADR-078).
        raise NotFoundError(reason)

    content = await media_service.read(media)
    # After the read, so only a file actually served is recorded (MEDIA-17).
    media_service.record_colleague_download(media, actor=workspace.user)
    return Response(
        content=content,
        # The stored type, and only if it is one this system canonically
        # supports. Every row written since SEC-09 was closed holds a type
        # resolved from the file's own bytes, but a row is still input to
        # whatever reads it: one written by an older release holds whatever
        # a caller claimed, and serving that back would keep the defect alive
        # for every file already in the store.
        media_type=(
            media.mime_type if media.mime_type in CANONICAL_TYPES else "application/octet-stream"
        ),
        headers={
            "Content-Disposition": "attachment",
            # Belt and braces with the disposition above: a file that is never
            # sniffed is never re-typed into something executable.
            "X-Content-Type-Options": "nosniff",
            # Customer content, served to one authenticated colleague. A shared
            # cache holding it would serve it to the next person through the
            # same proxy, and a browser cache would leave it on a machine after
            # the session that fetched it has gone.
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/{conversation_id}/mode", response_model=ConversationRead)
async def set_mode(
    conversation_id: uuid.UUID,
    payload: ModeUpdateRequest,
    workspace: ActiveWorkspaceDep,
    inbox: InboxServiceDep,
    messaging: MessagingServiceDep,
) -> ConversationRead:
    """Take the conversation over, or return it to the AI.

    Taking over an AI conversation makes you its owner. On a conversation a
    colleague already owns it changes nothing - neither the owner nor the
    reason - and answers the conversation as it is; move it between colleagues
    with `/assignment`. Returning it to the AI clears the handoff reason and
    does not answer what the customer said while a person owned it.
    """
    conversation = await inbox.set_mode(
        conversation_id=conversation_id,
        mode=payload.mode,
        handoff_reason=payload.handoff_reason,
        # Recorded against the person who did it, in the analytics event and
        # the audit trail, and made the owner of what they took over.
        actor=workspace.user,
    )
    return await _present(conversation, inbox=inbox, messaging=messaging)


@router.post("/{conversation_id}/priority", response_model=ConversationRead)
async def set_priority(
    conversation_id: uuid.UUID,
    payload: PriorityUpdateRequest,
    sentiment: SentimentServiceDep,
    inbox: InboxServiceDep,
    messaging: MessagingServiceDep,
) -> ConversationRead:
    """Set the priority by hand.

    The only way it comes down. Assessment raises priority on a bad reading and
    never lowers it on a good one, so returning a conversation to the ordinary
    queue is a decision somebody makes after looking at it.
    """
    conversation = await sentiment.set_priority(
        conversation_id=conversation_id,
        priority=payload.priority,
    )
    return await _present(conversation, inbox=inbox, messaging=messaging)


@router.post("/{conversation_id}/assignment", response_model=ConversationRead)
async def assign(
    conversation_id: uuid.UUID,
    payload: AssignmentRequest,
    workspace: ActiveWorkspaceDep,
    inbox: InboxServiceDep,
    messaging: MessagingServiceDep,
) -> ConversationRead:
    """Assign to a member of this workspace, or clear the assignment.

    Any member may do this. Send the owner you are replacing as
    `expected_assigned_to_id`; if somebody changed it first the answer is 409
    `stale_assignment`, nothing changes, and a fresh read shows who has it.
    """
    conversation = await inbox.assign(
        conversation_id=conversation_id,
        assigned_to_id=payload.assigned_to_id,
        expected_assigned_to_id=payload.expected_assigned_to_id,
        actor=workspace.user,
    )
    return await _present(conversation, inbox=inbox, messaging=messaging)


@router.post("/{conversation_id}/close", response_model=ConversationRead)
async def close_conversation(
    conversation_id: uuid.UUID,
    workspace: ActiveWorkspaceDep,
    inbox: InboxServiceDep,
    messaging: MessagingServiceDep,
) -> ConversationRead:
    conversation = await inbox.close(conversation_id, actor=workspace.user)
    return await _present(conversation, inbox=inbox, messaging=messaging)


@router.post("/{conversation_id}/reopen", response_model=ConversationRead)
async def reopen_conversation(
    conversation_id: uuid.UUID,
    workspace: ActiveWorkspaceDep,
    inbox: InboxServiceDep,
    messaging: MessagingServiceDep,
) -> ConversationRead:
    conversation = await inbox.reopen(conversation_id, actor=workspace.user)
    return await _present(conversation, inbox=inbox, messaging=messaging)
