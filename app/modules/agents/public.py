"""What `agents` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `Agent`
- `AgentTurn`
- `MessageSentiment`
- `ToolExecution`
"""

from __future__ import annotations

from app.modules.agents.access import (
    answering_agent,
    authorize_tool_execution,
    begin_tool_execution,
    claim_owed_releases,
    claim_turn,
    complete_turn,
    engage_turn,
    find_agent,
    find_tool_grant,
    record_owed_turn,
    record_sentiment_reading,
    record_tool_execution_again,
    release_turn_claim,
    sentiment_reading_for,
    settle_tool_execution,
    start_tool_execution,
    tool_grants_of,
    turn_id_for,
    withdraw_escalation,
)
from app.modules.agents.models.agent import DEFAULT_MAX_OUTPUT_TOKENS, Agent, AgentStatus
from app.modules.agents.models.agent_turn import AgentTurn, AITurnReleaseReason, TurnOutcome
from app.modules.agents.models.sentiment import MessageSentiment
from app.modules.agents.models.tool_execution import (
    ToolExecution,
    ToolExecutionReason,
    ToolExecutionState,
    meta_for,
)
from app.modules.agents.rules.disclosure import compose as compose_disclosure
from app.modules.agents.rules.disclosure import disclosure_due, disclosure_for
from app.modules.agents.rules.memory import build_window
from app.modules.agents.rules.number_grounding import check as check_numbers
from app.modules.agents.rules.number_grounding import (
    correction_instruction as number_correction_instruction,
)
from app.modules.agents.rules.reply import fallback_reply, prepare_channel_reply
from app.modules.agents.rules.turn_trigger import TriggerNotAnswerableError
from app.modules.agents.services.ai_turn_charge import AITurnCharge, SettleResult, record_settlement
from app.modules.agents.services.knowledge_preview import KnowledgePreview
from app.modules.agents.services.owed_turns import (
    answered_since,
    end_lost_turn,
    owe_turn,
    take_lost_turns,
)
from app.modules.agents.services.sentiment_reader import SentimentAnalyzer, SentimentReading
from app.modules.agents.tool_catalogue import (
    ToolArgumentError,
    ToolContext,
    ToolDefinition,
    ToolParameter,
    ToolRegistry,
    validate_arguments,
)
from app.modules.agents.tool_names import (
    HANDOFF_TOOL,
    RECORD_LEAD_TOOL,
    SCHEDULE_FOLLOW_UP_TOOL,
    SEARCH_KNOWLEDGE_TOOL,
)
from app.modules.agents.turn_queue import AgentJob, AgentQueue

__all__ = [
    "DEFAULT_MAX_OUTPUT_TOKENS",
    "HANDOFF_TOOL",
    "RECORD_LEAD_TOOL",
    "SCHEDULE_FOLLOW_UP_TOOL",
    "SEARCH_KNOWLEDGE_TOOL",
    "AITurnCharge",
    "AITurnReleaseReason",
    "Agent",
    "AgentJob",
    "AgentQueue",
    "AgentStatus",
    "AgentTurn",
    "KnowledgePreview",
    "MessageSentiment",
    "SentimentAnalyzer",
    "SentimentReading",
    "SettleResult",
    "ToolArgumentError",
    "ToolContext",
    "ToolDefinition",
    "ToolExecution",
    "ToolExecutionReason",
    "ToolExecutionState",
    "ToolParameter",
    "ToolRegistry",
    "TriggerNotAnswerableError",
    "TurnOutcome",
    "answered_since",
    "answering_agent",
    "authorize_tool_execution",
    "begin_tool_execution",
    "build_window",
    "check_numbers",
    "claim_owed_releases",
    "claim_turn",
    "complete_turn",
    "compose_disclosure",
    "disclosure_due",
    "disclosure_for",
    "end_lost_turn",
    "engage_turn",
    "fallback_reply",
    "find_agent",
    "find_tool_grant",
    "meta_for",
    "number_correction_instruction",
    "owe_turn",
    "prepare_channel_reply",
    "record_owed_turn",
    "record_sentiment_reading",
    "record_settlement",
    "record_tool_execution_again",
    "release_turn_claim",
    "sentiment_reading_for",
    "settle_tool_execution",
    "start_tool_execution",
    "take_lost_turns",
    "tool_grants_of",
    "turn_id_for",
    "validate_arguments",
    "withdraw_escalation",
]
