"""A circuit breaker per provider, shared by every process (ARCH-15).

A provider that is down answers each call with a full timeout, three times over.
While that lasts, the worker that is waiting serves nobody else. After
`FAILURE_THRESHOLD` failures with no success between them the circuit opens: for
`COOLDOWN_SECONDS` calls are refused here, at once, and the caller takes the
path it already has for a provider it cannot reach. Then one call is let
through; its answer closes the circuit or opens it again.

The state is in Redis, because one process learning a provider is down should
spare the others finding out the same slow way.

**It fails open.** No store, or a store that does not answer, allows the call:
losing the breaker costs time, and refusing on its account would cost replies.

Only what says "the provider is not answering" counts as a failure. A refusal -
a bad request, a rate limit - is an answer.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any, Final, cast

from redis.asyncio import Redis

from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import record_circuit_opened

logger = get_logger(__name__)

#: More than one call's three attempts, so one request a provider chokes on
#: cannot close it to everybody else.
FAILURE_THRESHOLD: Final = 5
#: How long a failure is remembered. Longer than the five sixty-second timeouts
#: a single quiet worker needs to notice a provider that hangs.
FAILURE_WINDOW_SECONDS: Final = 600
COOLDOWN_SECONDS: Final = 30
#: How long the one call let through may take before another is.
PROBE_SECONDS: Final = 75
#: How long after opening a single failure is enough to open it again.
TRIPPED_SECONDS: Final = 600

KEY_PREFIX: Final = "wasla:circuit"

# KEYS: open, tripped, probe. ARGV: probe seconds. 1 to go ahead.
_ALLOW: Final = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
if redis.call('EXISTS', KEYS[2]) == 0 then return 1 end
if redis.call('SET', KEYS[3], '1', 'NX', 'EX', ARGV[1]) then return 1 end
return 0
"""

# KEYS: open, tripped, probe, failures. ARGV: threshold, window, cooldown,
# tripped seconds. 1 if this failure opened the circuit.
_FAIL: Final = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
if redis.call('EXISTS', KEYS[2]) == 0 then
  local failures = redis.call('INCR', KEYS[4])
  redis.call('EXPIRE', KEYS[4], ARGV[2])
  if failures < tonumber(ARGV[1]) then return 0 end
end
redis.call('SET', KEYS[1], '1', 'EX', ARGV[3])
redis.call('SET', KEYS[2], '1', 'EX', ARGV[4])
redis.call('DEL', KEYS[3], KEYS[4])
return 1
"""

_store: Redis | None = None


def set_circuit_store(redis: Redis | None) -> None:
    """Share this process's circuits through `redis`, or stop breaking them."""
    global _store
    _store = redis


class CircuitBreaker:
    """One provider's circuit. Holds no state of its own.

    `part` splits a provider whose parts fail apart - an OpenAI model that is
    down while the classifier's answers, whose successes would otherwise keep
    the circuit closed. It is a key, never a metric label.
    """

    def __init__(self, provider: str, part: str = "") -> None:
        self._provider = provider
        name = f"{provider}/{part}" if part else provider
        self._open, self._tripped, self._probe, self._failures = (
            f"{KEY_PREFIX}:{name}:{state}" for state in ("open", "tripped", "probe", "failures")
        )

    async def allows(self) -> bool:
        """Whether a call may be made now."""
        store = _store
        if store is None:
            return True
        answer = await self._run(
            store.eval(_ALLOW, 3, self._open, self._tripped, self._probe, str(PROBE_SECONDS))
        )
        return answer is None or bool(answer)

    async def failed(self) -> None:
        """The provider did not answer."""
        store = _store
        if store is None:
            return
        opened = await self._run(
            store.eval(
                _FAIL,
                4,
                self._open,
                self._tripped,
                self._probe,
                self._failures,
                str(FAILURE_THRESHOLD),
                str(FAILURE_WINDOW_SECONDS),
                str(COOLDOWN_SECONDS),
                str(TRIPPED_SECONDS),
            )
        )
        if opened:
            logger.warning(
                "provider.circuit_opened",
                extra={"event": "provider.circuit_opened", "provider": self._provider},
            )
            await record_circuit_opened(self._provider)

    async def answered(self) -> None:
        """The provider answered, whatever it said."""
        store = _store
        if store is None:
            return
        await self._run(store.delete(self._open, self._tripped, self._probe, self._failures))

    async def _run(self, command: Awaitable[Any] | Any) -> Any:
        """The command's answer, or None if the store could not give one."""
        try:
            return await cast("Awaitable[Any]", command)
        except Exception as error:
            logger.warning(
                "provider.circuit_unavailable",
                extra={
                    "event": "provider.circuit_unavailable",
                    "provider": self._provider,
                    "reason": type(error).__name__,
                },
            )
            return None


__all__ = [
    "COOLDOWN_SECONDS",
    "FAILURE_THRESHOLD",
    "KEY_PREFIX",
    "CircuitBreaker",
    "set_circuit_store",
]
