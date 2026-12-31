"""What a tool is, and how the arguments a model gives it are checked."""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.models.tool_execution import ToolExecutionReason
from app.modules.channels.gateway.policy import ChannelPolicy
from app.modules.rag.embeddings.query_embedding_cache import QueryEmbeddingCache
from app.modules.rag.retrieval.policy import RetrievalPolicy
from app.modules.rag.retrieval.rerank import LlmReranker
from app.modules.rag.retrieval.retrieval_service import Retrieval
from app.shared.observability.logging import get_logger
from app.shared.openai.embeddings import EmbeddingsClient
from app.shared.openai.types import ToolSpec
from app.shared.text.text_safety import storable_problem

logger = get_logger(__name__)


ParameterType = Literal["string", "integer", "number", "boolean"]


class ToolArgumentError(Exception):
    """The model called a tool with arguments it cannot use.

    Deliberately not a domain exception. Domain exceptions carry HTTP statuses,
    and this one must never become a response: the orchestrator turns it into
    tool output so the model can correct itself on the next turn.

    `reason` is which *kind* of refusal it was, from the closed vocabulary the
    execution record stores. The message and the reason exist for different
    readers and neither does the other's job: "delay_minutes must be at most
    43200" is what a model needs to correct itself and is useless in a
    `GROUP BY`; `range_violation` is what an operator counts and is useless to
    the model.
    """

    def __init__(
        self,
        message: str,
        *,
        reason: ToolExecutionReason = ToolExecutionReason.INVALID_ARGUMENTS,
    ) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ToolContext:
    """What a tool is allowed to know about where it was called.

    The tenant id is passed explicitly rather than inferred, so a tool cannot
    accidentally act outside the workspace whose conversation triggered it.

    `embeddings` is optional because not every caller has a provider to hand -
    a test driving the handoff tool should not need one. A tool that requires it
    says so in its own output rather than failing the turn.
    """

    tenant_id: uuid.UUID
    conversation_id: uuid.UUID
    session: AsyncSession
    embeddings: EmbeddingsClient | None = None
    #: What a knowledge search may do (G9): the workspace's resolved switches and
    #: the agent's knowledge scope (RQ-18). None: the locked defaults, the
    #: whole workspace.
    retrieval: RetrievalPolicy | None = None
    #: The optional re-rank model (RQ-16), present only when re-rank is on.
    reranker: LlmReranker | None = None
    #: Query vectors kept per workspace and space (RQ-26), when enabled.
    query_cache: QueryEmbeddingCache | None = None
    #: Whether an empty search may be recorded in the gap report (RQ-27):
    #: false for pre-retrieval, whose query is the customer's own message.
    record_gaps: bool = True
    #: Every search this turn ran, in order: what the grounding guard checks a
    #: reply's numbers against (RQ-19), and what pre-retrieval reads its tier
    #: from (RQ-20). Appended by the knowledge tool; never read by a model.
    searches: list[Retrieval] = field(default_factory=list)


ToolHandler = Callable[[ToolContext, dict[str, Any]], Awaitable[str]]


@dataclass(frozen=True, slots=True)
class ToolParameter:
    """One argument a tool accepts.

    `description` is prompt text: it is the only explanation the model gets, so
    it is part of the contract rather than a comment.

    The bounds are declared once and used twice, exactly as the type is: they
    become `minimum`/`maximum`/`minLength`/`maxLength`/`pattern` in the schema
    the provider is given, and they are what `validate_arguments` enforces. A
    bound present in one and absent from the other is the drift this class
    exists to prevent (TOOL-16).
    """

    name: str
    type: ParameterType
    description: str
    required: bool = True
    choices: tuple[str, ...] | None = None
    #: Inclusive bounds for `integer` and `number`.
    minimum: int | float | None = None
    maximum: int | float | None = None
    #: Inclusive bounds on the length of a `string`, in characters.
    min_length: int | None = None
    max_length: int | None = None
    #: A regular expression the whole string must match. JSON Schema's `pattern`
    #: is a search rather than a full match, so every pattern used here anchors
    #: itself and `re.fullmatch` is what enforces it.
    pattern: str | None = None

    def constraints(self) -> dict[str, Any]:
        """The bounds as JSON Schema spells them."""
        schema: dict[str, Any] = {}
        if self.minimum is not None:
            schema["minimum"] = self.minimum
        if self.maximum is not None:
            schema["maximum"] = self.maximum
        if self.min_length is not None:
            schema["minLength"] = self.min_length
        if self.max_length is not None:
            schema["maxLength"] = self.max_length
        if self.pattern is not None:
            schema["pattern"] = self.pattern
        return schema


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """A tool the platform implements."""

    name: str
    description: str
    parameters: tuple[ToolParameter, ...]
    handler: ToolHandler
    #: Whether this tool ends the turn by itself. A terminal tool is the one
    #: thing still worth doing when the model can no longer read a result, so it
    #: alone runs on the final round (PD-TOOLS-05), and it stops the rest of its
    #: own response (PD-TOOLS-02).
    terminal: bool = False
    #: Whether the handler hands the session's connection back while it calls
    #: somebody else's API. A tool that does must not be wrapped in a savepoint
    #: by the executor: releasing commits, and a savepoint open across the
    #: release would defeat it (TOOL-09, ADR-080). Such a tool contains its own
    #: database failures, which `search_knowledge` has always done.
    releases_session: bool = False
    #: How the tool is described on a given channel, where its advice or bounds
    #: depend on the channel's rules (OMNI-039). None: the same everywhere.
    for_channel: Callable[[ToolDefinition, ChannelPolicy], ToolDefinition] | None = None

    def json_schema(self) -> dict[str, Any]:
        """The parameters as the provider expects to see them."""
        properties: dict[str, dict[str, Any]] = {}
        required: list[str] = []

        for parameter in self.parameters:
            schema: dict[str, Any] = {
                "type": parameter.type,
                "description": parameter.description,
            }
            if parameter.choices:
                schema["enum"] = list(parameter.choices)
            # Published, not merely described. A limit a model is told in prose
            # is violated more often than one it is told in schema, and every
            # violation is a wasted round at best (TOOL-16).
            schema.update(parameter.constraints())
            properties[parameter.name] = schema
            if parameter.required:
                required.append(parameter.name)

        return {
            "type": "object",
            "properties": properties,
            "required": required,
            # Refused rather than ignored: an invented argument means the
            # description is unclear, and silence would hide that.
            "additionalProperties": False,
        }

    def to_spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.name,
            description=self.description,
            parameters=self.json_schema(),
        )


def validate_arguments(
    definition: ToolDefinition,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Check arguments against a definition, returning the usable ones.

    Every message raised here is written for the model to read: it is fed back
    as the tool's output, and a vague message produces the same mistake again.
    """
    expected = {parameter.name: parameter for parameter in definition.parameters}

    unexpected = sorted(set(arguments) - set(expected))
    if unexpected:
        raise ToolArgumentError("Unexpected arguments: " + ", ".join(unexpected) + ".")

    cleaned: dict[str, Any] = {}
    for name, parameter in expected.items():
        value = arguments.get(name)
        if value is None:
            if parameter.required:
                raise ToolArgumentError(f"Argument {name} is required.")
            continue
        cleaned[name] = _checked_value(parameter, value)
    return cleaned


def _checked_value(parameter: ToolParameter, value: Any) -> Any:
    if parameter.type == "boolean":
        if not isinstance(value, bool):
            raise ToolArgumentError(f"Argument {parameter.name} must be true or false.")
        return value

    if parameter.type == "integer":
        # bool is an int in Python, but a model sending true here meant a
        # boolean, so accepting it would hide the mistake.
        if isinstance(value, bool) or not isinstance(value, int):
            raise ToolArgumentError(f"Argument {parameter.name} must be a whole number.")
        _checked_range(parameter, value)
        return value

    if parameter.type == "number":
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ToolArgumentError(f"Argument {parameter.name} must be a number.")
        _checked_range(parameter, value)
        return float(value)

    if not isinstance(value, str):
        raise ToolArgumentError(f"Argument {parameter.name} must be text.")
    if parameter.choices and value not in parameter.choices:
        allowed = ", ".join(parameter.choices)
        raise ToolArgumentError(f"Argument {parameter.name} must be one of: {allowed}.")
    return _checked_text(parameter, value)


def _checked_range(parameter: ToolParameter, value: int | float) -> None:
    """Refuse a number outside the bound the schema publishes.

    **Before the value is used for anything**, which is the whole point. The
    follow-up service bounded a delay at thirty days and did it by building
    `timedelta(minutes=…)` and adding it to `now` - so 10^15 minutes raised
    `OverflowError` on the way to the check that would have refused it, and the
    customer's turn died (TOOL-01). A bound applied after the value has been
    converted is not a bound.
    """
    if parameter.minimum is not None and value < parameter.minimum:
        raise ToolArgumentError(
            f"Argument {parameter.name} must be at least {parameter.minimum}.",
            reason=ToolExecutionReason.RANGE_VIOLATION,
        )
    if parameter.maximum is not None and value > parameter.maximum:
        raise ToolArgumentError(
            f"Argument {parameter.name} must be at most {parameter.maximum}.",
            reason=ToolExecutionReason.RANGE_VIOLATION,
        )


def _checked_text(parameter: ToolParameter, value: str) -> str:
    """Refuse text the server cannot store, or that breaks a published bound.

    Storability first, because it is the failure that used to escape: a NUL or a
    lone surrogate is legal JSON, legal in a Python string, and refused by
    PostgreSQL at flush - after the tool had already staged its write (TOOL-01).
    Refused here it is an ordinary tool rejection the model reads and corrects.

    Nothing is stripped or repaired. A model that wrote a NUL is told so, for
    the same reason the upload path tells an API client rather than quietly
    sanitising what somebody submitted. Ordinary Unicode is untouched: Arabic,
    RTL marks and emoji are all storable text and all pass.
    """
    problem = storable_problem(value)
    if problem is not None:
        raise ToolArgumentError(
            f"Argument {parameter.name} {problem}.",
            reason=ToolExecutionReason.UNSAFE_TEXT,
        )
    if parameter.min_length is not None and len(value) < parameter.min_length:
        raise ToolArgumentError(
            f"Argument {parameter.name} must be at least " f"{parameter.min_length} characters.",
            reason=ToolExecutionReason.RANGE_VIOLATION,
        )
    if parameter.max_length is not None and len(value) > parameter.max_length:
        raise ToolArgumentError(
            f"Argument {parameter.name} must be at most {parameter.max_length} characters.",
            reason=ToolExecutionReason.RANGE_VIOLATION,
        )
    if parameter.pattern is not None and not re.fullmatch(parameter.pattern, value):
        raise ToolArgumentError(
            f"Argument {parameter.name} is not in the expected format.",
            reason=ToolExecutionReason.RANGE_VIOLATION,
        )
    return value


class ToolRegistry:
    """The tools this deployment implements.

    A workspace grants tools by name, so the registry is the only thing that
    decides what those names actually do.
    """

    def __init__(self) -> None:
        self._definitions: dict[str, ToolDefinition] = {}

    def register(self, definition: ToolDefinition) -> None:
        if definition.name in self._definitions:
            raise ValueError(f"The tool {definition.name} is already registered.")
        self._definitions[definition.name] = definition

    def get(self, name: str) -> ToolDefinition | None:
        return self._definitions.get(name)

    def knows(self, name: str) -> bool:
        return name in self._definitions

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._definitions))

    def specs(self, names: Iterable[str], *, policy: ChannelPolicy | None = None) -> list[ToolSpec]:
        """Describe the named tools to the model, skipping any it cannot call.

        An unknown name is logged and dropped rather than raised. Grants outlive
        code: removing a tool must not stop every agent that was granted it.
        """
        specs: list[ToolSpec] = []
        for name in names:
            definition = self._definitions.get(name)
            if definition is None:
                logger.warning("agent.tool_not_implemented", extra={"tool": name})
                continue
            if policy is not None and definition.for_channel is not None:
                definition = definition.for_channel(definition, policy)
            specs.append(definition.to_spec())
        return specs

    async def run(
        self,
        *,
        name: str,
        arguments: dict[str, Any],
        context: ToolContext,
    ) -> str:
        """Validate and run one call, returning output for the model."""
        definition = self._definitions.get(name)
        if definition is None:
            raise ToolArgumentError(f"There is no tool named {name}.")
        return await definition.handler(context, validate_arguments(definition, arguments))
