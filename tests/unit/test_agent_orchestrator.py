"""The orchestrator loop, with a stubbed provider and fake repositories.

No database, no Redis, no HTTP. The orchestrator was deliberately given a client
and a registry rather than building its own, and this is what that buys.
"""

import itertools
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.models.agent import DEFAULT_MAX_OUTPUT_TOKENS, Agent, AgentStatus
from app.modules.agents.models.agent_turn import TurnOutcome
from app.modules.agents.models.tool_execution import ToolExecution as ToolExecutionRecord
from app.modules.agents.tool_catalogue import (
    ToolContext,
    ToolDefinition,
    ToolHandler,
    ToolParameter,
    ToolRegistry,
)
from app.modules.agents.tool_names import HANDOFF_TOOL, SEARCH_KNOWLEDGE_TOOL
from app.modules.channels.contracts import MessageKind, MessageOrigin, MessageStatus
from app.modules.conversations.models.conversation import (
    Conversation,
    ConversationMode,
    Message,
    MessageDirection,
)
from app.modules.conversations.models.mood import SentimentLabel
from app.modules.conversations.services.messaging_service import WHATSAPP_TEXT_MAX_CHARS
from app.modules.media.models.media import MediaStatus, MessageMedia
from app.shared.channel import Channel
from app.shared.exceptions import ConflictError
from app.shared.openai.types import AgentReply, TokenUsage, ToolCall
from app.workflows.agent_turn import orchestrator as orchestrator_module
from app.workflows.agent_turn.escalation import SentimentOutcome
from app.workflows.agent_turn.lifecycle import ServingState
from app.workflows.agent_turn.orchestrator import AgentOrchestrator
from app.workflows.agent_turn.tools import build_default_registry
from tests.fakes import as_embeddings, as_http_client, as_responses, as_sentiment, as_session

TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")
CONVERSATION = uuid.UUID("22222222-2222-2222-2222-222222222222")
SENT_AT = datetime(2026, 8, 21, 12, 0, tzinfo=UTC)
_POSITIONS = itertools.count(1)


class StubClient:
    """Hands out queued replies and records how it was asked."""

    def __init__(
        self,
        replies: Sequence[AgentReply],
        *,
        timeline: list[str] | None = None,
    ) -> None:
        self._replies = list(replies)
        self.calls: list[dict[str, Any]] = []
        # Shared with FakeSession, so a test can assert that the connection was
        # handed back *before* the call rather than merely at some point.
        self._timeline = timeline if timeline is not None else []

    async def respond(self, **kwargs: Any) -> AgentReply:
        self._timeline.append("respond")
        self.calls.append(kwargs)
        if not self._replies:
            raise AssertionError("The orchestrator asked for more replies than were queued.")
        return self._replies.pop(0)


class FakeSavepoint:
    """What `begin_nested` hands back: a scope the tool's work is undone to.

    Records whether it was left by an exception, because "the failed tool's
    rows were rolled back and the turn's were not" is the property the savepoint
    exists for (TOOL-01, TOOL-02).
    """

    def __init__(self, owner: "FakeSession") -> None:
        self._owner = owner

    async def __aenter__(self) -> "FakeSavepoint":
        self._owner.savepoints += 1
        self._owner.timeline.append("savepoint")
        return self

    async def __aexit__(self, kind: object, value: object, trace: object) -> bool:
        self._owner.timeline.append("savepoint_rollback" if kind else "savepoint_release")
        if kind:
            self._owner.savepoint_rollbacks += 1
        return False


class FakeSession:
    """Enough of an AsyncSession for what the orchestrator asks it directly.

    Everything that goes through a repository is monkeypatched. What the
    orchestrator reaches for on the session itself is: `released` committing to
    hand the connection back before a provider call, `_taken_over` reading the
    conversation mode again afterwards, and - since the executor began keeping
    durable execution records - staging and flushing those records and wrapping
    each tool handler in a savepoint.

    All of it is recorded. The commit count is how a test knows a release
    happened per round, and the shared timeline is how it knows the release came
    first.
    """

    def __init__(
        self,
        *,
        mode: ConversationMode = ConversationMode.AI,
        timeline: list[str] | None = None,
    ) -> None:
        self.mode = mode
        self.commits = 0
        self.mode_reads = 0
        self.flushes = 0
        self.rollbacks = 0
        self.savepoints = 0
        self.savepoint_rollbacks = 0
        self.added: list[object] = []
        self.timeline = timeline if timeline is not None else []

    async def commit(self) -> None:
        self.commits += 1
        self.timeline.append("commit")

    async def scalar(self, statement: object) -> ConversationMode:
        self.mode_reads += 1
        self.timeline.append("mode")
        return self.mode

    def add(self, entity: object) -> None:
        self.added.append(entity)

    async def flush(self) -> None:
        self.flushes += 1

    async def rollback(self) -> None:
        self.rollbacks += 1

    def begin_nested(self) -> FakeSavepoint:
        return FakeSavepoint(self)

    @property
    def executions(self) -> list[Any]:
        """The tool execution records this turn staged, in order."""
        return [entity for entity in self.added if isinstance(entity, ToolExecutionRecord)]


class FakeConversations:
    def __init__(self, conversation: Conversation) -> None:
        self._conversation = conversation

    async def require_by_id(self, conversation_id: uuid.UUID) -> Conversation:
        return self._conversation


class FakeAgents:
    def __init__(self, agent: Agent | None) -> None:
        self._agent = agent

    async def get_answering_default(self) -> Agent | None:
        return self._agent

    async def get_by_id(self, agent_id: uuid.UUID) -> Agent | None:
        return self._agent


class FakeGrants:
    """The agent's tool grants, answering both questions the executor asks.

    `list_for_agent` decides what the model is *offered* at turn start;
    `get` is the re-read the executor makes immediately before every call,
    because a snapshot is not authorization (PD-TOOLS-07).
    """

    def __init__(self, names: Sequence[str], *, disabled: Sequence[str] = ()) -> None:
        self._names = tuple(names)
        self._disabled = frozenset(disabled)

    async def list_for_agent(
        self,
        *,
        agent_id: uuid.UUID,
        enabled_only: bool = True,
    ) -> list[SimpleNamespace]:
        return [SimpleNamespace(name=name) for name in self._names]

    async def get(
        self,
        *,
        agent_id: uuid.UUID,
        name: str,
        populate_existing: bool = False,
    ) -> SimpleNamespace | None:
        if name not in self._names:
            return None
        return SimpleNamespace(name=name, enabled=name not in self._disabled)


class FakeMessages:
    def __init__(self, messages: Sequence[Message]) -> None:
        self._messages = list(messages)

    async def list_for_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        limit: int,
    ) -> list[Message]:
        return self._messages


class FakeMedia:
    """The attachments on a conversation, keyed by message id.

    Empty by default: most of these tests are about text, and a conversation
    with no files must render exactly as it did before media existed.
    """

    def __init__(
        self,
        attachments: Mapping[uuid.UUID, MessageMedia] | None = None,
    ) -> None:
        self._attachments = attachments or {}

    async def map_all_for_messages(
        self,
        message_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, list[MessageMedia]]:
        return {
            message_id: [self._attachments[message_id]]
            for message_id in message_ids
            if message_id in self._attachments
        }


class FakeSentiment:
    """Stands in for the assessor and records the threshold it was given."""

    def __init__(self, *, escalates: bool = False) -> None:
        self._escalates = escalates
        self.thresholds: list[object] = []
        self.subjects: list[Message | None] = []

    async def assess(
        self,
        *,
        conversation_id: uuid.UUID,
        escalation_sentiment: object,
        subject: Message | None = None,
    ) -> SentimentOutcome:
        self.thresholds.append(escalation_sentiment)
        self.subjects.append(subject)
        return SentimentOutcome(escalated=self._escalates)


def _asks(answer: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """A fake's method, as the function its module offers the others."""

    async def ask(session: object, *args: Any, tenant_id: uuid.UUID, **kwargs: Any) -> Any:
        return await answer(*args, **kwargs)

    return ask


def _returns[T](instance: T) -> Callable[..., T]:
    def build(*args: object, **kwargs: object) -> T:
        return instance

    return build


async def _found(context: ToolContext, arguments: dict[str, Any]) -> str:
    return "found it"


async def _handed_over(context: ToolContext, arguments: dict[str, Any]) -> str:
    return "handed over"


async def _empty_search(context: ToolContext, arguments: dict[str, Any]) -> str:
    """What the real tool returns when the knowledge base holds nothing."""
    return (
        "No information about this was found in the company's knowledge base. "
        "Tell the customer you do not have that information rather than guessing, "
        "and offer to pass the question to a colleague."
    )


def _agent(**overrides: Any) -> Agent:
    values = {
        "id": uuid.uuid4(),
        "name": "Sales",
        "status": AgentStatus.ACTIVE,
        "model": "gpt-4.1-mini",
        "system_prompt": "Be helpful.",
        "temperature": 0.3,
        "max_output_tokens": None,
        "memory_message_limit": 20,
        "memory_token_budget": 4000,
        "is_default": True,
    }
    values.update(overrides)
    return Agent(**values)


def _inbound(body: str) -> Message:
    return Message(
        direction=MessageDirection.INBOUND,
        status=MessageStatus.RECEIVED,
        kind=MessageKind.TEXT,
        body=body,
        created_at=SENT_AT,
        # The database assigns this in production. Every message here shares
        # one instant, exactly as a webhook batch does, so position is the
        # only thing that orders them.
        sequence=next(_POSITIONS),
    )


def _reply(
    text: str | None = None,
    tool_calls: Sequence[ToolCall] = (),
    tokens: int = 10,
) -> AgentReply:
    return AgentReply(
        text=text,
        tool_calls=tuple(tool_calls),
        usage=TokenUsage(
            input_tokens=tokens,
            output_tokens=tokens,
            total_tokens=tokens * 2,
        ),
        response_id="resp_1",
    )


def _call(name: str, arguments: dict[str, Any] | None = None) -> ToolCall:
    return ToolCall(
        call_id="call_1",
        name=name,
        arguments=arguments if arguments is not None else {},
        arguments_json="{}",
    )


def _registry_with(
    name: str,
    parameters: tuple[ToolParameter, ...] = (),
    handler: ToolHandler | None = None,
) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name=name,
            description="A tool.",
            parameters=parameters,
            handler=handler if handler is not None else _found,
        )
    )
    return registry


def _build(
    monkeypatch: pytest.MonkeyPatch,
    *,
    client: AsyncClient,
    conversation: Conversation | None = None,
    agent: Agent | None = None,
    messages: Sequence[Message] | None = None,
    grants: Sequence[str] = (),
    registry: ToolRegistry | None = None,
    max_rounds: int = 3,
    embeddings: object | None = None,
    attachments: Mapping[uuid.UUID, MessageMedia] | None = None,
    sentiment: FakeSentiment | None = None,
    session: AsyncSession | None = None,
    output_ceiling: int | None = None,
    serving: ServingState = ServingState(missing=False),
) -> AgentOrchestrator:
    subject = conversation if conversation is not None else Conversation(mode=ConversationMode.AI)
    # Stored conversations get their channel from the column default; one built
    # in memory has none until it is said.
    subject.channel = subject.channel or Channel.WHATSAPP
    fakes = {
        "AgentRepository": FakeAgents(agent),
        "AgentToolRepository": FakeGrants(grants),
    }
    said = messages if messages is not None else [_inbound("hello")]
    answers: dict[str, Callable[..., Awaitable[Any]]] = {
        "require_conversation": FakeConversations(subject).require_by_id,
        "conversation_messages": FakeMessages(said).list_for_conversation,
        "media_by_message": FakeMedia(attachments).map_all_for_messages,
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(orchestrator_module, name, _returns(fake))
    for name, answer in answers.items():
        monkeypatch.setattr(orchestrator_module, name, _asks(answer))

    # The executor re-reads the workspace, the agent, the conversation and the
    # number before every tool call (TOOL-03). That is a real query; these tests
    # drive the loop without a database, so the answer is supplied directly.
    # `serving` lets a test say the world changed mid-inference.
    async def state(*args: object, **kwargs: object) -> ServingState:
        return serving

    monkeypatch.setattr(orchestrator_module, "serving_state", state)

    return AgentOrchestrator(
        session=as_session(session if session is not None else FakeSession()),
        tenant_id=TENANT,
        client=as_responses(client),
        registry=registry,
        max_rounds=max_rounds,
        embeddings=as_embeddings(embeddings),
        sentiment=as_sentiment(sentiment) if sentiment is not None else None,
        output_ceiling=output_ceiling if output_ceiling is not None else DEFAULT_MAX_OUTPUT_TOKENS,
    )


async def test_a_conversation_a_human_owns_is_never_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = StubClient([])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        conversation=Conversation(mode=ConversationMode.HUMAN),
        agent=_agent(),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.reply is None
    assert not outcome.should_send
    assert client.calls == []


async def test_no_active_agent_means_no_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    client = StubClient([])
    orchestrator = _build(monkeypatch, client=as_http_client(client), agent=None)

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.reply is None
    assert client.calls == []


async def test_a_disabled_agent_does_not_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    client = StubClient([])
    disabled = _agent(status=AgentStatus.DISABLED)
    orchestrator = _build(monkeypatch, client=as_http_client(client), agent=disabled)

    outcome = await orchestrator.answer(conversation_id=CONVERSATION, agent=disabled)

    assert outcome.reply is None
    assert client.calls == []


async def test_an_empty_conversation_has_nothing_to_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    client = StubClient([])
    orchestrator = _build(monkeypatch, client=as_http_client(client), agent=_agent(), messages=[])

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.reply is None
    assert client.calls == []


async def test_a_plain_reply_is_returned_for_sending(monkeypatch: pytest.MonkeyPatch) -> None:
    client = StubClient([_reply(text="Hello there.")])
    orchestrator = _build(monkeypatch, client=as_http_client(client), agent=_agent())

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.reply == "Hello there."
    assert outcome.should_send
    assert outcome.rounds == 1


async def test_every_agent_is_told_what_whatsapp_will_carry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The channel's limit is appended to whatever the workspace wrote.

    A workspace cannot be expected to know Meta's body limit, and one that
    deleted the sentence would get the refusal back. Guidance rather than a
    guarantee - tokens are not characters, so no generation budget can bound a
    length in characters - which is why `MessagingService.send_text` refuses an
    over-length reply outright (MSG-25).
    """
    client = StubClient([_reply(text="Hello.")])
    agent = _agent(model="gpt-4.1", system_prompt="Be brief.", temperature=0.1)
    orchestrator = _build(monkeypatch, client=as_http_client(client), agent=agent)

    await orchestrator.answer(conversation_id=CONVERSATION)

    instructions = client.calls[0]["instructions"]
    assert str(WHATSAPP_TEXT_MAX_CHARS) in instructions
    assert "WhatsApp" in instructions


async def test_the_agent_configuration_reaches_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = StubClient([_reply(text="Hello.")])
    agent = _agent(model="gpt-4.1", system_prompt="Be brief.", temperature=0.1)
    orchestrator = _build(monkeypatch, client=as_http_client(client), agent=agent)

    await orchestrator.answer(conversation_id=CONVERSATION)

    call = client.calls[0]
    assert call["model"] == "gpt-4.1"
    # The workspace's own prompt leads, so an agent's personality is not
    # introduced by a paragraph about provider limits.
    assert call["instructions"].startswith("Be brief.")
    assert call["temperature"] == 0.1
    assert [turn.text for turn in call["turns"]] == ["hello"]


async def test_only_granted_tools_are_offered(monkeypatch: pytest.MonkeyPatch) -> None:
    client = StubClient([_reply(text="Hello.")])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=["lookup_order"],
        registry=_registry_with("lookup_order"),
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    assert [spec.name for spec in client.calls[0]["tools"]] == ["lookup_order"]


async def test_a_tool_result_is_returned_to_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    client = StubClient(
        [
            _reply(tool_calls=[_call("lookup_order")]),
            _reply(text="Your order is ready."),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=["lookup_order"],
        registry=_registry_with("lookup_order"),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.reply == "Your order is ready."
    assert outcome.tools_run == ("lookup_order",)
    assert outcome.rounds == 2
    assert client.calls[1]["tool_results"][0].output == "found it"


async def test_text_said_alongside_a_tool_call_is_carried_forward(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tool results replay the call, not the words around it."""
    client = StubClient(
        [
            _reply(text="Let me check.", tool_calls=[_call("lookup_order")]),
            _reply(text="It is ready."),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=["lookup_order"],
        registry=_registry_with("lookup_order"),
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    second_round = [turn.text for turn in client.calls[1]["turns"]]
    assert second_round == ["hello", "Let me check."]


async def test_a_rejected_argument_becomes_output_the_model_can_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = StubClient(
        [
            _reply(tool_calls=[_call("lookup_order")]),
            _reply(text="Sorry, which order?"),
        ]
    )
    registry = _registry_with(
        "lookup_order",
        parameters=(
            ToolParameter(name="reference", type="string", description="Order reference."),
        ),
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=["lookup_order"],
        registry=registry,
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert "required" in client.calls[1]["tool_results"][0].output
    assert outcome.reply == "Sorry, which order?"


async def test_a_handoff_suppresses_the_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    """The conversation belongs to a person, so an AI message must not follow."""
    client = StubClient([_reply(text="Getting someone.", tool_calls=[_call(HANDOFF_TOOL)])])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=[HANDOFF_TOOL],
        registry=_registry_with(HANDOFF_TOOL, handler=_handed_over),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.handed_off
    assert outcome.reply is None
    assert not outcome.should_send
    assert len(client.calls) == 1


async def test_the_mood_is_read_from_the_newest_customer_message_the_turn_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The subject is chosen from the history this turn loaded, by position (AI-04)."""
    first, second = _inbound("I have a question"), _inbound("this is taking forever")
    reply = Message(
        direction=MessageDirection.OUTBOUND,
        status=MessageStatus.SENT,
        kind=MessageKind.TEXT,
        body="Happy to help.",
        created_at=SENT_AT,
        sequence=next(_POSITIONS),
        origin=MessageOrigin.AGENT,
    )
    sentiment = FakeSentiment()
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(StubClient([_reply(text="Sorry for the wait.")])),
        agent=_agent(),
        # Newest first, as the repository returns them, and the newest item an
        # agent reply rather than something the customer said.
        messages=[reply, second, first],
        sentiment=sentiment,
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    assert sentiment.subjects == [second]


async def test_an_agent_with_no_ceiling_still_sends_the_deployments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A null ceiling used to omit `max_output_tokens` entirely (AI-05)."""
    client = StubClient([_reply(text="Hello.")])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(max_output_tokens=None),
        output_ceiling=1_024,
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    assert client.calls[0]["max_output_tokens"] == 1_024


async def test_an_agent_ceiling_above_the_deployments_is_held_to_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = StubClient([_reply(text="Hello.")])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(max_output_tokens=4_096),
        output_ceiling=1_024,
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    assert client.calls[0]["max_output_tokens"] == 1_024


async def test_an_agent_ceiling_below_the_deployments_is_honoured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = StubClient([_reply(text="Hello.")])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(max_output_tokens=300),
        output_ceiling=1_024,
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    assert client.calls[0]["max_output_tokens"] == 300


async def _fails(context: ToolContext, arguments: dict[str, Any]) -> str:
    raise ConflictError("The inbox could not take the conversation.")


async def test_a_handoff_the_agent_was_never_granted_does_not_silence_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused tool changes what the model is told, and nothing else (AI-03).

    Before this, the flag was set from the *name* the model emitted: an agent
    with no grants whose model mentioned the handoff sent nothing, handed over
    nothing, and completed the turn - the customer answered by silence.
    """
    client = StubClient(
        [
            _reply(text="One moment.", tool_calls=[_call(HANDOFF_TOOL, {"reason": "asked"})]),
            _reply(text="I can help you here."),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=[],
        registry=_registry_with(HANDOFF_TOOL, handler=_handed_over),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert not outcome.handed_off
    assert outcome.reply == "I can help you here."
    assert outcome.should_send
    assert len(client.calls) == 2, "the model was given a second round to answer"
    assert "not available" in client.calls[1]["tool_results"][0].output


async def test_a_handoff_with_invalid_arguments_is_not_a_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = StubClient(
        [
            _reply(text="One moment.", tool_calls=[_call(HANDOFF_TOOL)]),
            _reply(text="Could you tell me a little more?"),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=[HANDOFF_TOOL],
        registry=build_default_registry(),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert not outcome.handed_off
    assert outcome.reply == "Could you tell me a little more?"
    assert "required" in client.calls[1]["tool_results"][0].output


async def test_a_handoff_whose_handler_fails_is_not_a_handoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = StubClient(
        [
            _reply(text="One moment.", tool_calls=[_call(HANDOFF_TOOL)]),
            _reply(text="Let me try to help you myself."),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=[HANDOFF_TOOL],
        registry=_registry_with(HANDOFF_TOOL, handler=_fails),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert not outcome.handed_off
    assert outcome.reply == "Let me try to help you myself."
    assert "did not work" in client.calls[1]["tool_results"][0].output


async def test_a_tool_no_deployment_implements_does_not_suppress_the_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = StubClient(
        [
            _reply(text="Checking.", tool_calls=[_call("summon_the_manager")]),
            _reply(text="Here is what I found."),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=["summon_the_manager"],
        registry=ToolRegistry(),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert not outcome.handed_off
    assert outcome.reply == "Here is what I found."
    assert "no tool named" in client.calls[1]["tool_results"][0].output


async def test_the_round_limit_stops_the_loop_and_sends_no_preamble(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that ignores the last round's "answer now" ends the turn empty.

    This test used to assert the reply was "Still checking." - words said
    alongside a tool call that was then refused, sent as the whole answer.
    That is RV-14, so the assertion is the finding's reversal (RQ-10).
    """
    client = StubClient(
        [
            _reply(text="Checking.", tool_calls=[_call("lookup_order")]),
            _reply(text="Still checking.", tool_calls=[_call("lookup_order")]),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=["lookup_order"],
        registry=_registry_with("lookup_order"),
        max_rounds=2,
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.rounds == 2
    assert outcome.reply is None
    assert outcome.outcome is TurnOutcome.EMPTY_RESPONSE
    assert len(client.calls) == 2
    assert client.calls[1]["tool_choice"] == "none", "the last round offers no tool"


async def test_usage_is_summed_across_rounds(monkeypatch: pytest.MonkeyPatch) -> None:
    client = StubClient(
        [
            _reply(tool_calls=[_call("lookup_order")], tokens=10),
            _reply(text="Done.", tokens=5),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=["lookup_order"],
        registry=_registry_with("lookup_order"),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.usage.input_tokens == 15
    assert outcome.usage.total_tokens == 30


# --- Grounding: what the agent does with retrieved knowledge -----------------


def _search_registry(handler: ToolHandler) -> ToolRegistry:
    """A registry holding only search_knowledge, backed by `handler`."""
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name=SEARCH_KNOWLEDGE_TOOL,
            description="Search the company documents.",
            parameters=(
                ToolParameter(name="query", type="string", description="What to look up."),
            ),
            handler=handler,
        )
    )
    return registry


async def test_the_agent_can_actually_invoke_search_knowledge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole chain: a granted tool, a call, and a handler that ran."""
    searched = []

    async def fake_search(context: ToolContext, arguments: dict[str, Any]) -> str:
        searched.append(arguments)
        return "Premium finishing costs 7200 EGP per square metre."

    client = StubClient(
        [
            _reply(tool_calls=[_call(SEARCH_KNOWLEDGE_TOOL, {"query": "premium finishing"})]),
            _reply(text="Premium finishing is 7200 EGP per square metre."),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=(SEARCH_KNOWLEDGE_TOOL,),
        registry=_search_registry(fake_search),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert searched == [{"query": "premium finishing"}]
    assert outcome.tools_run == (SEARCH_KNOWLEDGE_TOOL,)
    assert outcome.reply == "Premium finishing is 7200 EGP per square metre."


async def test_a_granted_search_tool_is_offered_to_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A granted tool must reach the provider payload, or it can never be called.

    Uses the real default registry, so a tool renamed or dropped from it fails
    here rather than silently going missing from every agent.
    """
    client = StubClient([_reply(text="hello")])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=(SEARCH_KNOWLEDGE_TOOL,),
        registry=build_default_registry(),
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    assert SEARCH_KNOWLEDGE_TOOL in [spec.name for spec in client.calls[0]["tools"]]


async def test_an_agent_without_the_grant_is_never_offered_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tools are granted per agent; a booking agent need not read the price list."""
    client = StubClient([_reply(text="hello")])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=(HANDOFF_TOOL,),
        registry=build_default_registry(),
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    assert SEARCH_KNOWLEDGE_TOOL not in [spec.name for spec in client.calls[0]["tools"]]


async def test_retrieved_knowledge_reaches_the_next_provider_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retrieval is worthless if the passages never enter the model's context."""
    passage = "Economy finishing costs 4500 EGP per square metre."

    async def fake_search(context: ToolContext, arguments: dict[str, Any]) -> str:
        return passage

    client = StubClient(
        [
            _reply(tool_calls=[_call(SEARCH_KNOWLEDGE_TOOL, {"query": "economy finishing"})]),
            _reply(text="It is 4500 EGP per square metre."),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=(SEARCH_KNOWLEDGE_TOOL,),
        registry=_search_registry(fake_search),
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    outputs = [result.output for result in client.calls[1]["tool_results"]]
    assert passage in outputs


async def test_an_empty_retrieval_reaches_the_model_as_an_instruction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The agent must be told there was nothing, not handed silence.

    A model given a blank tool result fills the gap from its training data,
    which is exactly the invented answer grounding exists to prevent.
    """
    client = StubClient(
        [
            _reply(tool_calls=[_call(SEARCH_KNOWLEDGE_TOOL, {"query": "warranty"})]),
            _reply(text="I do not have that information, but I can ask a colleague."),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=(SEARCH_KNOWLEDGE_TOOL,),
        registry=_search_registry(_empty_search),
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    output = client.calls[1]["tool_results"][0].output
    assert output.strip() != ""
    assert "do not have that information" in output.lower()


async def test_a_search_without_a_provider_says_so_rather_than_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing configuration is ours, not the model's mistake.

    Saying so plainly lets it fall back to a handoff instead of retrying a tool
    that cannot work. Uses the real registry, so this exercises the real
    handler's guard.
    """
    client = StubClient(
        [
            _reply(tool_calls=[_call(SEARCH_KNOWLEDGE_TOOL, {"query": "prices"})]),
            _reply(text="Let me pass you to a colleague."),
        ]
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=(SEARCH_KNOWLEDGE_TOOL,),
        registry=build_default_registry(),
        embeddings=None,
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    output = client.calls[1]["tool_results"][0].output
    assert "cannot be searched" in output.lower()
    assert "do not guess" in output.lower()
    assert outcome.reply == "Let me pass you to a colleague."


async def test_an_image_description_reaches_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """End to end through the orchestrator, not just the renderer.

    This is the assertion the whole phase exists for: what the customer
    photographed has to arrive in the prompt. Before media understanding the
    model saw the literal string "[image]" and answered as though nothing had
    been sent.
    """
    photo = Message(
        id=uuid.uuid4(),
        direction=MessageDirection.INBOUND,
        status=MessageStatus.RECEIVED,
        kind=MessageKind.IMAGE,
        body="how much?",
        created_at=SENT_AT,
        sequence=next(_POSITIONS),
        origin=MessageOrigin.CUSTOMER,
    )
    attachment = MessageMedia(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        message_id=photo.id,
        conversation_id=CONVERSATION,
        status=MediaStatus.READY,
        transcript="A blue sofa with a price tag reading 4,500 EGP.",
        is_voice=False,
        byte_size=0,
        attempts=0,
    )

    client = StubClient([_reply("It is 4,500 EGP.")])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        messages=[photo],
        attachments={photo.id: attachment},
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.reply == "It is 4,500 EGP."
    prompt = " ".join(turn.text for turn in client.calls[0]["turns"])
    assert "4,500 EGP" in prompt
    assert "how much?" in prompt


async def test_an_escalated_conversation_is_never_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole point of assessing before composing.

    The provider is not called at all - not called and discarded. A reply that
    was written and then thrown away has already cost the tokens, and worse,
    anything its tools did during the turn would have happened too.
    """
    client = StubClient([])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        sentiment=FakeSentiment(escalates=True),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.escalated is True
    assert outcome.handed_off is True
    assert outcome.should_send is False
    assert client.calls == []


async def test_a_calm_conversation_is_answered_as_usual(monkeypatch: pytest.MonkeyPatch) -> None:
    client = StubClient([_reply("Of course, here you go.")])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        sentiment=FakeSentiment(escalates=False),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.reply == "Of course, here you go."
    assert outcome.escalated is False
    assert len(client.calls) == 1


async def test_the_answering_agent_decides_the_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    """Not a global setting: the agent that will reply is the one whose rules apply."""
    sentiment = FakeSentiment()
    client = StubClient([_reply("hello")])
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(escalation_sentiment=SentimentLabel.NEGATIVE),
        sentiment=sentiment,
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    assert sentiment.thresholds == [SentimentLabel.NEGATIVE]


async def test_an_agent_that_cannot_answer_is_never_assessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No reply to stop, so nothing worth paying a provider to judge."""
    sentiment = FakeSentiment(escalates=True)
    disabled = _agent(status=AgentStatus.DISABLED)
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(StubClient([])),
        agent=disabled,
        sentiment=sentiment,
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION, agent=disabled)

    assert outcome.escalated is False
    assert sentiment.thresholds == []


# ------------------------------------------- the connection is not held (ADR-080)


async def test_the_session_is_released_before_every_provider_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One release per round, and each one before its inference.

    The ordering is the whole assertion. A commit that happened *after* the
    call would satisfy a count and prove nothing: the connection would still
    have been checked out for the length of the wait.
    """
    timeline: list[Any] = []
    session = FakeSession(timeline=timeline)
    client = StubClient(
        [
            _reply(None, tool_calls=[_call(HANDOFF_TOOL)]),
            _reply("done"),
        ],
        timeline=timeline,
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=(HANDOFF_TOOL,),
        # A handoff that genuinely runs. The default registry would refuse this
        # argument-less call, and a refused handoff is not a handoff (AI-03).
        registry=_registry_with(HANDOFF_TOOL, handler=_handed_over),
        session=as_session(session),
    )

    await orchestrator.answer(conversation_id=CONVERSATION)

    # The handoff ends the loop, so one round and one release.
    assert timeline[:2] == ["commit", "respond"]
    assert timeline.count("respond") == 1
    assert session.commits == 1


async def test_every_round_of_a_tool_using_turn_releases_the_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two inferences, two releases, and neither inference between them."""
    timeline: list[Any] = []
    session = FakeSession(timeline=timeline)

    async def note(context: ToolContext, arguments: dict[str, Any]) -> str:
        return "noted"

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="note",
            description="Write a note.",
            parameters=(ToolParameter(name="body", type="string", description="What to note."),),
            handler=note,
        )
    )
    client = StubClient(
        [
            _reply(None, tool_calls=[_call("note", {"body": "hi"})]),
            _reply("all done"),
        ],
        timeline=timeline,
    )
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(client),
        agent=_agent(),
        grants=("note",),
        registry=registry,
        session=as_session(session),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.reply == "all done"
    assert session.commits == 2
    # Interleaved, not batched: a release, a call, a release, a call.
    assert [step for step in timeline if step in {"commit", "respond"}] == [
        "commit",
        "respond",
        "commit",
        "respond",
    ]


async def test_a_conversation_taken_over_during_the_turn_is_not_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A colleague opened it while the model was composing.

    The mode was AI when the turn started - the repository fake says so - and
    HUMAN when the session is asked again, which is exactly the window the
    release opens. The reply is discarded rather than sent to a customer who is
    now talking to a person.
    """
    session = FakeSession(mode=ConversationMode.HUMAN)
    client = StubClient([_reply("here is your answer")])
    orchestrator = _build(
        monkeypatch, client=as_http_client(client), agent=_agent(), session=as_session(session)
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert client.calls, "the provider should have been called before anyone took over"
    assert outcome.reply is None
    assert outcome.handed_off is True
    assert outcome.should_send is False
    # Still metered: the inference happened and the workspace pays for it.
    assert outcome.usage.total_tokens > 0
    assert session.mode_reads == 1


async def test_a_conversation_still_in_ai_mode_is_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    """The companion to the above, so the re-read is not just always refusing."""
    session = FakeSession(mode=ConversationMode.AI)
    orchestrator = _build(
        monkeypatch,
        client=as_http_client(StubClient([_reply("here is your answer")])),
        agent=_agent(),
        session=as_session(session),
    )

    outcome = await orchestrator.answer(conversation_id=CONVERSATION)

    assert outcome.reply == "here is your answer"
    assert outcome.should_send is True
    assert session.mode_reads == 1
