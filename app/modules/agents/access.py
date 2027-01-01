"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.models.agent import Agent, AgentTool
from app.modules.agents.models.agent_turn import AgentTurn, TurnOutcome
from app.modules.agents.models.sentiment import MessageSentiment
from app.modules.agents.models.tool_execution import (
    ToolExecution,
    ToolExecutionReason,
    ToolExecutionState,
)
from app.modules.agents.repositories.agent_repository import AgentRepository, AgentToolRepository
from app.modules.agents.repositories.agent_turn_repository import (
    DEFAULT_CLAIM_SECONDS,
    MEDIA_RELEASE_HOLDER,
    AgentTurnRepository,
    OwedReleaseSweep,
)
from app.modules.agents.repositories.sentiment_repository import SentimentRepository
from app.modules.agents.repositories.tool_execution_repository import ToolExecutionRepository
from app.modules.conversations.public import SentimentLabel


async def answering_agent(session: AsyncSession, *, tenant_id: uuid.UUID) -> Agent | None:
    """The agent that replies when nothing more specific applies."""
    return await AgentRepository(session, tenant_id=tenant_id).get_answering_default()


async def find_agent(
    session: AsyncSession, agent_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> Agent | None:
    """One of this workspace's agents, if it is one."""
    return await AgentRepository(session, tenant_id=tenant_id).get_by_id(agent_id)


async def tool_grants_of(
    session: AsyncSession, *, tenant_id: uuid.UUID, agent_id: uuid.UUID, enabled_only: bool = True
) -> list[AgentTool]:
    """Grants for one agent."""
    return await AgentToolRepository(session, tenant_id=tenant_id).list_for_agent(
        agent_id=agent_id, enabled_only=enabled_only
    )


async def find_tool_grant(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    agent_id: uuid.UUID,
    name: str,
    populate_existing: bool = False,
) -> AgentTool | None:
    """One grant, or None because the agent does not have that tool."""
    return await AgentToolRepository(session, tenant_id=tenant_id).get(
        agent_id=agent_id, name=name, populate_existing=populate_existing
    )


async def engage_turn(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    trigger_message_id: uuid.UUID,
    now: datetime | None = None,
    hold: bool = False,
) -> bool:
    """Record that this turn is about to call somebody else's API."""
    return await AgentTurnRepository(session, tenant_id=tenant_id).engage(
        trigger_message_id=trigger_message_id, now=now, hold=hold
    )


async def complete_turn(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    trigger_message_id: uuid.UUID,
    now: datetime | None = None,
    outcome: TurnOutcome | None = None,
    provider_response_id: str | None = None,
) -> bool:
    """Record that this turn ran to its end, and how."""
    return await AgentTurnRepository(session, tenant_id=tenant_id).complete(
        trigger_message_id=trigger_message_id,
        now=now,
        outcome=outcome,
        provider_response_id=provider_response_id,
    )


async def claim_turn(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    trigger_message_id: uuid.UUID,
    worker_id: str | None = None,
    now: datetime | None = None,
    claim_seconds: float = DEFAULT_CLAIM_SECONDS,
) -> bool:
    """Take ownership of this turn, or answer False because somebody else has."""
    return await AgentTurnRepository(session, tenant_id=tenant_id).claim(
        conversation_id=conversation_id,
        trigger_message_id=trigger_message_id,
        worker_id=worker_id,
        now=now,
        claim_seconds=claim_seconds,
    )


async def turn_id_for(
    session: AsyncSession, *, tenant_id: uuid.UUID, trigger_message_id: uuid.UUID
) -> uuid.UUID | None:
    """This turn's durable id, for the records its tools will write."""
    return await AgentTurnRepository(session, tenant_id=tenant_id).id_for(
        trigger_message_id=trigger_message_id
    )


async def release_turn_claim(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    trigger_message_id: uuid.UUID,
    worker_id: str | None,
    now: datetime | None = None,
) -> bool:
    """Give back a claim this worker holds and never engaged, so a retry adopts it now."""
    return await AgentTurnRepository(session, tenant_id=tenant_id).release_claim(
        trigger_message_id=trigger_message_id, worker_id=worker_id, now=now
    )


async def record_owed_turn(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    trigger_message_id: uuid.UUID,
    now: datetime | None = None,
    holder: str = MEDIA_RELEASE_HOLDER,
) -> bool:
    """Record that this turn is owed, in the transaction that decided it."""
    return await AgentTurnRepository(session, tenant_id=tenant_id).owe(
        conversation_id=conversation_id,
        trigger_message_id=trigger_message_id,
        now=now,
        holder=holder,
    )


async def claim_owed_releases(
    session: AsyncSession, *, published_before: datetime, now: datetime, limit: int = 100
) -> list[AgentTurn]:
    """Take the owed turns not published since `published_before`, and stamp them."""
    return await OwedReleaseSweep(session).claim_owed(
        published_before=published_before, now=now, limit=limit
    )


async def sentiment_reading_for(
    session: AsyncSession, message_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> MessageSentiment | None:
    """How one message was read, if it has been."""
    return await SentimentRepository(session, tenant_id=tenant_id).get_for_message(message_id)


async def record_sentiment_reading(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    message_id: uuid.UUID,
    conversation_id: uuid.UUID,
    label: SentimentLabel,
    score: float,
    intent: str | None,
    confidence: float,
    escalated: bool,
    model: str | None = None,
) -> tuple[MessageSentiment, bool]:
    """Store a reading, atomically. Returns the row and whether this call wrote it."""
    return await SentimentRepository(session, tenant_id=tenant_id).record(
        message_id=message_id,
        conversation_id=conversation_id,
        label=label,
        score=score,
        intent=intent,
        confidence=confidence,
        escalated=escalated,
        model=model,
    )


def start_tool_execution(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    tool_name: str,
    round_number: int,
    call_ordinal: int,
    agent_turn_id: uuid.UUID | None = None,
    trigger_message_id: uuid.UUID | None = None,
    agent_id: uuid.UUID | None = None,
    provider_call_id: str | None = None,
    argument_fields: list[str] | None = None,
    now: datetime | None = None,
) -> ToolExecution:
    """Stage the `REQUESTED` record for one call the provider asked for."""
    return ToolExecutionRepository(session, tenant_id=tenant_id).start(
        conversation_id=conversation_id,
        tool_name=tool_name,
        round_number=round_number,
        call_ordinal=call_ordinal,
        agent_turn_id=agent_turn_id,
        trigger_message_id=trigger_message_id,
        agent_id=agent_id,
        provider_call_id=provider_call_id,
        argument_fields=argument_fields,
        now=now,
    )


def authorize_tool_execution(execution: ToolExecution, *, now: datetime | None = None) -> None:
    """Every gate passed. The handler has not run yet."""
    ToolExecutionRepository.authorize(execution, now=now)


def begin_tool_execution(execution: ToolExecution, *, now: datetime | None = None) -> None:
    """The handler was entered."""
    ToolExecutionRepository.begin(execution, now=now)


def settle_tool_execution(
    execution: ToolExecution,
    *,
    state: ToolExecutionState,
    reason: ToolExecutionReason | None = None,
    now: datetime | None = None,
) -> None:
    """Close the record out."""
    ToolExecutionRepository.settle(execution, state=state, reason=reason, now=now)


def record_tool_execution_again(
    session: AsyncSession,
    execution: ToolExecution,
    *,
    tenant_id: uuid.UUID,
    state: ToolExecutionState,
    reason: ToolExecutionReason | None,
) -> ToolExecution:
    """Stage a settled copy of a record whose own row was rolled back."""
    return ToolExecutionRepository(session, tenant_id=tenant_id).record_again(
        execution, state=state, reason=reason
    )


def withdraw_escalation(reading: MessageSentiment) -> None:
    """This reading asked for a person, and somebody had already taken the conversation."""
    reading.escalated = False


__all__ = [
    "answering_agent",
    "authorize_tool_execution",
    "begin_tool_execution",
    "claim_owed_releases",
    "claim_turn",
    "complete_turn",
    "engage_turn",
    "find_agent",
    "find_tool_grant",
    "record_owed_turn",
    "record_sentiment_reading",
    "record_tool_execution_again",
    "release_turn_claim",
    "sentiment_reading_for",
    "settle_tool_execution",
    "start_tool_execution",
    "tool_grants_of",
    "turn_id_for",
    "withdraw_escalation",
]
