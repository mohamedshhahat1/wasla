"""The turns customers are owed, for those who owe them and those who go looking (ARCH-02).

Storing a message that needs an answer records its turn as owed in the same
transaction. The job on Redis is how the turn is run promptly; this is how it is
run at all when the job does not survive.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.models.agent_turn import AgentTurn, TurnOutcome
from app.modules.agents.repositories.agent_turn_repository import (
    INGESTION_HOLDER,
    AgentTurnRepository,
    LostTurnSweep,
)


async def owe_turn(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    trigger_message_id: uuid.UUID,
) -> None:
    """Record, in the caller's transaction, that this message is owed a turn. Idempotent."""
    await AgentTurnRepository(session, tenant_id=tenant_id).owe(
        conversation_id=conversation_id,
        trigger_message_id=trigger_message_id,
        holder=INGESTION_HOLDER,
    )


async def take_lost_turns(
    session: AsyncSession, *, published_before: datetime, now: datetime, limit: int
) -> list[AgentTurn]:
    """The owed turns with no live job, across workspaces, stamped as handled now."""
    return await LostTurnSweep(session).claim_lost(
        published_before=published_before, now=now, limit=limit
    )


async def answered_since(session: AsyncSession, turn: AgentTurn) -> bool:
    """Whether anybody has replied in the conversation since this turn was owed."""
    return await AgentTurnRepository(session, tenant_id=turn.tenant_id).answered_since(
        conversation_id=turn.conversation_id, since=turn.created_at
    )


async def end_lost_turn(
    session: AsyncSession, turn: AgentTurn, *, stamped: datetime, outcome: TurnOutcome
) -> bool:
    """End a turn taken at `stamped`, or answer False if a worker has it now."""
    return await AgentTurnRepository(session, tenant_id=turn.tenant_id).close_unclaimed(
        trigger_message_id=turn.trigger_message_id, lapsed_by=stamped, outcome=outcome
    )


__all__ = ["answered_since", "end_lost_turn", "owe_turn", "take_lost_turns"]
