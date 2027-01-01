"""The follow-ups of one conversation: reading them, and stopping them."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.modules.conversations.dependencies import InboxServiceDep
from app.modules.follow_ups.dependencies import FollowUpSchedulingDep
from app.modules.follow_ups.schemas import FollowUpHistoryRead, FollowUpStateRead
from app.modules.follow_ups.services.follow_up_sequences import SequenceService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.database.pagination import MAX_CURSOR_LENGTH
from app.shared.http.dependencies import SessionDep
from app.shared.http.pagination import CursorPage
from app.shared.http.route import CommittingRoute

LimitQuery = Annotated[int, Query(ge=1, le=100)]
CursorQuery = Annotated[str | None, Query(max_length=MAX_CURSOR_LENGTH)]

router = APIRouter(route_class=CommittingRoute, prefix="/conversations", tags=["conversations"])


@router.get(
    "/{conversation_id}/follow-ups",
    response_model=CursorPage[FollowUpHistoryRead],
    summary="A conversation's follow-up history",
)
async def list_conversation_follow_ups(
    conversation_id: uuid.UUID,
    workspace: ActiveWorkspaceDep,
    inbox: InboxServiceDep,
    follow_ups: FollowUpSchedulingDep,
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
