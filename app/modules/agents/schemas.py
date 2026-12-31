"""Agent configuration contracts.

Bounds live here rather than in the service so an unreasonable prompt or budget
is refused before any code runs, and so the limits appear in the generated API
documentation instead of only in a rejection message.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.agents.models.agent import (
    DEFAULT_ESCALATION_SENTIMENT,
    DEFAULT_MEMORY_MESSAGE_LIMIT,
    DEFAULT_MEMORY_TOKEN_BUDGET,
    DEFAULT_TEMPERATURE,
    AgentStatus,
)
from app.modules.conversations.models.mood import SentimentLabel
from app.shared.config.settings import MAX_AGENT_OUTPUT_TOKENS
from app.shared.text.bounds import TOOL_CONFIG, check_json
from app.shared.text.text import StorableText

MAX_NAME_LENGTH = 200
MAX_DESCRIPTION_LENGTH = 500
MAX_MODEL_LENGTH = 100
MAX_TOOL_NAME_LENGTH = 100
# Long enough for a detailed persona with examples, short enough that a runaway
# paste cannot become the system prompt.
MAX_PROMPT_LENGTH = 20_000
MIN_MESSAGE_LIMIT = 1
MAX_MESSAGE_LIMIT = 200
MIN_TOKEN_BUDGET = 200
MAX_TOKEN_BUDGET = 100_000
# One home, in configuration, because `Settings` validates its own ceiling
# against it and two copies of a bound drift.
MAX_OUTPUT_TOKENS = MAX_AGENT_OUTPUT_TOKENS
MIN_TEMPERATURE = 0.0
MAX_TEMPERATURE = 2.0

AgentName = Annotated[StorableText, Field(min_length=1, max_length=MAX_NAME_LENGTH)]
Description = Annotated[StorableText, Field(min_length=1, max_length=MAX_DESCRIPTION_LENGTH)]
Prompt = Annotated[StorableText, Field(min_length=1, max_length=MAX_PROMPT_LENGTH)]
ModelName = Annotated[StorableText, Field(min_length=1, max_length=MAX_MODEL_LENGTH)]
ToolName = Annotated[StorableText, Field(min_length=1, max_length=MAX_TOOL_NAME_LENGTH)]
Temperature = Annotated[float, Field(ge=MIN_TEMPERATURE, le=MAX_TEMPERATURE)]
MessageLimit = Annotated[int, Field(ge=MIN_MESSAGE_LIMIT, le=MAX_MESSAGE_LIMIT)]
TokenBudget = Annotated[int, Field(ge=MIN_TOKEN_BUDGET, le=MAX_TOKEN_BUDGET)]
OutputTokens = Annotated[int, Field(ge=1, le=MAX_OUTPUT_TOKENS)]


class AgentCreate(BaseModel):
    """A new agent. It starts as a draft whatever else is sent."""

    # An undeclared field is a 422, not a shrug. Nothing here reads `tenant_id`
    # from a body - the workspace comes from the signed token by way of
    # `ActiveWorkspaceDep`, and the route copies the declared fields one at a
    # time - so a `"tenant_id": "<somebody else>"` was already inert. Refusing
    # it says so out loud instead of accepting and discarding, which is the
    # difference between a contract and a coincidence, and it is what the rest
    # of this package already does.
    model_config = ConfigDict(extra="forbid")

    name: AgentName
    system_prompt: Prompt
    description: Description | None = None
    model: ModelName | None = None
    temperature: Temperature = DEFAULT_TEMPERATURE
    max_output_tokens: OutputTokens | None = None
    memory_message_limit: MessageLimit = DEFAULT_MEMORY_MESSAGE_LIMIT
    memory_token_budget: TokenBudget = DEFAULT_MEMORY_TOKEN_BUDGET
    # How unhappy a customer must sound before this agent stops replying and
    # hands over. Null switches automatic handoff off; the reading is still
    # taken and the conversation is still flagged.
    escalation_sentiment: SentimentLabel | None = DEFAULT_ESCALATION_SENTIMENT


class AgentUpdate(BaseModel):
    """Changes to an agent. An absent field is left alone.

    Clearing a description is deliberately not expressible: telling "not sent"
    from "sent as null" needs a sentinel, and no screen needs it yet.

    `escalation_sentiment` is the exception, because null is a setting there
    rather than an absence - it is how a workspace switches automatic handoff
    off. Pydantic records which fields arrived, so `was_sent` reads that rather
    than inventing a sentinel value in the wire format.
    """

    model_config = ConfigDict(extra="forbid")

    name: AgentName | None = None
    system_prompt: Prompt | None = None
    description: Description | None = None
    model: ModelName | None = None
    status: AgentStatus | None = None
    temperature: Temperature | None = None
    max_output_tokens: OutputTokens | None = None
    memory_message_limit: MessageLimit | None = None
    memory_token_budget: TokenBudget | None = None
    escalation_sentiment: SentimentLabel | None = None

    def was_sent(self, field: str) -> bool:
        """Whether the caller included this field, null or not."""
        return field in self.model_fields_set


class AgentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    status: AgentStatus
    model: str
    system_prompt: str
    temperature: float
    max_output_tokens: int
    memory_message_limit: int
    memory_token_budget: int
    is_default: bool
    escalation_sentiment: SentimentLabel | None
    created_at: datetime
    updated_at: datetime
    #: The workspace has ready documents and its answering agent - the ACTIVE
    #: default - holds no enabled `search_knowledge` grant, so no customer
    #: question reaches them (RQ-11, RC-7). A workspace fact, on every agent.
    knowledge_unreachable: bool = False


class ToolGrantRequest(BaseModel):
    """Granting a tool to an agent, or changing an existing grant."""

    model_config = ConfigDict(extra="forbid")

    name: ToolName
    enabled: bool = True
    # Shape belongs to the tool, so it is stored rather than modelled - but a
    # value nobody models is a value nobody bounds unless somebody does it
    # here. See `app.shared.text.bounds`.
    config: dict[str, Any] | None = None

    @field_validator("config")
    @classmethod
    def _bounded_config(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            check_json(value, TOOL_CONFIG, field="config")
        return value


class ToolGrantRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    agent_id: uuid.UUID
    name: str
    enabled: bool
    config: dict[str, Any] | None
    created_at: datetime


class ToolSpecRead(BaseModel):
    """A tool this build can actually run."""

    model_config = ConfigDict(from_attributes=True)

    name: str
    description: str
    parameters: dict[str, Any]


class LengthBound(BaseModel):
    """The longest a text field may be."""

    max_length: int


class RangeBound(BaseModel):
    """The smallest and largest a number may be."""

    min: float
    max: float


class OutputTokenOptions(BaseModel):
    """What `max_output_tokens` may be on this deployment."""

    default: int
    ceiling: int


class AgentBounds(BaseModel):
    """The fixed bounds of an agent's fields, read from this module's constants."""

    name: LengthBound
    description: LengthBound
    system_prompt: LengthBound
    temperature: RangeBound
    memory_message_limit: RangeBound
    memory_token_budget: RangeBound


class AgentOptionsRead(BaseModel):
    """What this deployment lets an agent be (FEB-37).

    `models` is the permitted list, the default first - or null when the
    deployment restricts nothing. Numbers and model names only: no key, no
    provider address, nothing of any workspace.
    """

    models: list[str] | None
    default_model: str
    max_output_tokens: OutputTokenOptions
    bounds: AgentBounds
    default_knowledge_grant: bool


def agent_bounds() -> AgentBounds:
    """The bounds the request schemas above enforce, from the same constants."""
    return AgentBounds(
        name=LengthBound(max_length=MAX_NAME_LENGTH),
        description=LengthBound(max_length=MAX_DESCRIPTION_LENGTH),
        system_prompt=LengthBound(max_length=MAX_PROMPT_LENGTH),
        temperature=RangeBound(min=MIN_TEMPERATURE, max=MAX_TEMPERATURE),
        memory_message_limit=RangeBound(min=MIN_MESSAGE_LIMIT, max=MAX_MESSAGE_LIMIT),
        memory_token_budget=RangeBound(min=MIN_TOKEN_BUDGET, max=MAX_TOKEN_BUDGET),
    )
