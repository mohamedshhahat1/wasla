"""What agents and their turns take of a plan's allowance: the answers to billing's ports."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.repositories.agent_repository import agents_in_use
from app.modules.agents.repositories.agent_turn_repository import ExpiredHoldSweep, ai_turns_held


async def release_expired_holds(
    session: AsyncSession, *, held_before: datetime, now: datetime, limit: int
) -> list[uuid.UUID]:
    """Let go of one batch of holds past their time; the workspace of each."""
    return await ExpiredHoldSweep(session).release_expired(
        held_before=held_before, now=now, limit=limit
    )


__all__ = ["agents_in_use", "ai_turns_held", "release_expired_holds"]
