"""What a customer gets while a provider is down (ARCH-03, ARCH-15).

A failed generation used to end in the dead letter with the conversation still
the AI's: no reply, no handoff, nobody told. It ends in a holding line and a
colleague now, and once a provider has shown it is down nobody waits for it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable
from typing import cast

import httpx
import pytest
from redis.asyncio import Redis

from app.modules.agents.models.agent_turn import TurnOutcome
from app.modules.agents.rules.reply import ARABIC_FALLBACK
from app.modules.channels.gateway.outcomes import ProviderUnreachableError
from app.modules.channels.providers.whatsapp.client import WhatsAppClient
from app.modules.conversations.models.conversation import ConversationMode
from app.shared.exceptions import ExternalServiceError
from app.shared.openai.client import ResponsesClient
from app.shared.openai.types import Turn
from app.shared.resilience import circuit
from app.shared.resilience.circuit import FAILURE_THRESHOLD, CircuitBreaker, set_circuit_store
from app.workflows.agent_turn.worker import PROVIDER_FAILED_HANDOFF_REASON, AgentWorker
from tests.integration.ai_harness import (  # noqa: F401
    FakeProviders,
    JsonObject,
    TurnRunner,
    ai_providers,
    ai_turns,
)
from tests.redis_url import redis_url_for

pytestmark = pytest.mark.integration


async def _down(_request: JsonObject) -> httpx.Response:
    return httpx.Response(503, json={"error": {"code": "server_error"}})


async def _dead_letters(turns: TurnRunner) -> int:
    return await cast("Awaitable[int]", turns.redis.llen(f"{turns.namespace}:failed"))


@pytest.fixture
async def circuits() -> AsyncIterator[Redis]:
    """The breaker switched on, over a store of its own."""
    redis = Redis.from_url(redis_url_for(9), decode_responses=True)
    await redis.flushdb()
    set_circuit_store(redis)
    try:
        yield redis
    finally:
        set_circuit_store(None)
        await redis.flushdb()
        await redis.aclose()


# --------------------------------------------------------- ARCH-03: the handoff


async def test_a_provider_failure_tells_the_customer_and_asks_a_colleague(
    ai_turns: TurnRunner,  # noqa: F811
    ai_providers: FakeProviders,  # noqa: F811
) -> None:
    workspace = await ai_turns.workspace()
    ai_providers.agent = _down
    conversation_id, ids = await ai_turns.write(workspace, ["عندكم مواعيد بكرة؟"])

    await ai_turns.answer(workspace, conversation_id, ids[0])

    [sent] = ai_providers.sends
    assert sent["text"]["body"] == ARABIC_FALLBACK
    conversation = await ai_turns.conversation(conversation_id)
    assert conversation.mode is ConversationMode.HUMAN
    assert conversation.handoff_reason == PROVIDER_FAILED_HANDOFF_REASON
    assert await ai_turns.turn_outcomes(workspace.tenant_id) == [TurnOutcome.HANDED_OFF.value]
    assert await ai_turns.turn_states(workspace.tenant_id) == ["completed"]
    # Dealt with, so not left for an operator to find and answer by hand.
    assert await _dead_letters(ai_turns) == 0


async def test_the_handoff_survives_a_channel_that_is_down_too(
    ai_turns: TurnRunner,  # noqa: F811
    ai_providers: FakeProviders,  # noqa: F811
) -> None:
    workspace = await ai_turns.workspace()
    ai_providers.agent = _down
    ai_providers.meta_status = 503
    conversation_id, ids = await ai_turns.write(workspace, ["hello"])

    await ai_turns.answer(workspace, conversation_id, ids[0])

    conversation = await ai_turns.conversation(conversation_id)
    assert conversation.mode is ConversationMode.HUMAN
    assert conversation.handoff_reason == PROVIDER_FAILED_HANDOFF_REASON


async def test_a_colleague_who_took_over_meanwhile_is_not_talked_over(
    ai_turns: TurnRunner,  # noqa: F811
    ai_providers: FakeProviders,  # noqa: F811
) -> None:
    from sqlalchemy import update

    from app.modules.conversations.models.conversation import Conversation

    workspace = await ai_turns.workspace()
    conversation_id, ids = await ai_turns.write(workspace, ["hello"])

    async def taken_over_then_down(request: JsonObject) -> httpx.Response:
        await ai_turns.execute(
            update(Conversation)
            .where(Conversation.id == conversation_id)
            .values(mode=ConversationMode.HUMAN, handoff_reason="I have this one")
        )
        return await _down(request)

    ai_providers.agent = taken_over_then_down
    await ai_turns.answer(workspace, conversation_id, ids[0])

    assert ai_providers.sends == []
    assert (await ai_turns.conversation(conversation_id)).handoff_reason == "I have this one"
    assert await ai_turns.turn_outcomes(workspace.tenant_id) == [TurnOutcome.SUPPRESSED_HUMAN.value]


async def test_a_bug_of_ours_is_handed_over_and_still_reaches_the_dead_letter(
    ai_turns: TurnRunner,  # noqa: F811
    ai_providers: FakeProviders,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = await ai_turns.workspace()

    async def broken(*_args: object, **_kwargs: object) -> None:
        raise KeyError("a bug")

    monkeypatch.setattr(AgentWorker, "_generate", broken)
    conversation_id, ids = await ai_turns.write(workspace, ["hello"])
    await ai_turns.answer(workspace, conversation_id, ids[0])

    assert len(ai_providers.sends) == 1
    assert (await ai_turns.conversation(conversation_id)).mode is ConversationMode.HUMAN
    assert await _dead_letters(ai_turns) == 1


# --------------------------------------------------------- ARCH-15: the breaker


async def test_once_a_provider_is_known_down_customers_stop_waiting_for_it(
    ai_turns: TurnRunner,  # noqa: F811
    ai_providers: FakeProviders,  # noqa: F811
    circuits: Redis,
) -> None:
    """Each customer still gets the holding line; the provider gets no more calls."""
    workspace = await ai_turns.workspace()
    ai_providers.agent = _down
    # Every call the provider gets fails, the classifier's included.
    for index in range(4):
        conversation_id, ids = await ai_turns.write(
            workspace, ["hello"], wa_id=f"2015550{index:05d}"
        )
        await ai_turns.answer(workspace, conversation_id, ids[0])
        assert (await ai_turns.conversation(conversation_id)).mode is ConversationMode.HUMAN

    assert ai_providers.inference < 4 * 3
    assert len(ai_providers.sends) == 4


async def test_the_circuit_opens_lets_one_call_through_and_closes_on_an_answer(
    circuits: Redis,
) -> None:
    one, two = CircuitBreaker("probe"), CircuitBreaker("probe")
    for _ in range(FAILURE_THRESHOLD - 1):
        await one.failed()
    assert await two.allows()

    # Another process's failure completes the count, and both are stopped.
    await two.failed()
    assert not await one.allows()
    assert not await two.allows()
    assert await CircuitBreaker("another").allows()

    # The cooldown passes. One call goes through, not everybody's.
    await circuits.delete(f"{circuit.KEY_PREFIX}:probe:open")
    assert [await one.allows(), await two.allows()] == [True, False]
    # It fails: one failure is enough to open it again.
    await one.failed()
    assert not await one.allows()

    await circuits.delete(f"{circuit.KEY_PREFIX}:probe:open")
    assert await two.allows()
    await two.answered()
    assert await one.allows()
    assert await two.allows()
    assert await circuits.keys("*") == []


async def test_a_success_between_failures_keeps_the_circuit_closed(circuits: Redis) -> None:
    breaker = CircuitBreaker("steady")
    for _ in range(3):
        for _ in range(FAILURE_THRESHOLD - 1):
            await breaker.failed()
        await breaker.answered()
    assert await breaker.allows()


async def test_every_circuit_key_expires(circuits: Redis) -> None:
    """Nothing here may outlive an outage nobody resolved."""
    breaker = CircuitBreaker("ttl")
    await breaker.failed()
    for _ in range(FAILURE_THRESHOLD - 1):
        await breaker.failed()
    await circuits.delete(f"{circuit.KEY_PREFIX}:ttl:open")
    await breaker.allows()
    await breaker.failed()
    keys = await circuits.keys("*")
    assert keys
    for key in keys:
        assert await circuits.ttl(key) > 0


async def test_a_store_that_does_not_answer_never_stops_a_call() -> None:
    dead: Redis = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2, retry=None)
    set_circuit_store(dead)
    try:
        breaker = CircuitBreaker("dark")
        await breaker.failed()
        assert await breaker.allows()
        await breaker.answered()
    finally:
        set_circuit_store(None)
        await dead.aclose()


@pytest.mark.parametrize(("status", "opens"), [(503, True), (429, False), (400, False)])
async def test_only_a_provider_that_is_not_answering_opens_openais_circuit(
    circuits: Redis, status: int, opens: bool
) -> None:
    calls = 0

    def answer(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        client = ResponsesClient(http=http, api_key="k", max_attempts=1)
        for _ in range(FAILURE_THRESHOLD + 2):
            with pytest.raises(Exception):  # noqa: B017 - which one is another test's
                await client.respond(
                    model="m", instructions="", turns=[Turn(role="user", text="hi")]
                )
    assert calls == (FAILURE_THRESHOLD if opens else FAILURE_THRESHOLD + 2)


@pytest.mark.parametrize(("status", "opens"), [(503, True), (500, False), (400, False)])
async def test_an_open_whatsapp_circuit_says_nothing_was_sent(
    circuits: Redis, status: int, opens: bool
) -> None:
    """A 500 is often about one account, and one account must not stop the rest."""
    calls = 0

    def answer(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={"error": {"code": 131000}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        client = WhatsAppClient(http=http, access_token="t")
        last: BaseException | None = None
        for _ in range(FAILURE_THRESHOLD + 1):
            with pytest.raises(ExternalServiceError) as caught:
                await client.send_text(phone_number_id="1", to="2", body="hi")
            last = caught.value
    assert calls == (FAILURE_THRESHOLD if opens else FAILURE_THRESHOLD + 1)
    # The type a campaign waits on, instead of spending a recipient's attempt.
    assert isinstance(last, ProviderUnreachableError) is opens


def test_the_worker_and_the_api_share_their_circuits() -> None:
    """Neither process entry point may forget to switch the breaker on."""
    from pathlib import Path

    for entry in ("app/main.py", "app/workers/runner.py"):
        assert Path(entry).read_text(encoding="utf-8").count("set_circuit_store(") == 2, entry
