"""A Redis stand-in that actually keeps the lists, sets and hashes.

The queue tests used to hand each queue a fake that recorded the commands it
received and answered every `lrem` with 1. That was enough while a job had two
outcomes, and it is not enough now: dead-letter deduplication is *defined* as
"the second `lrem` removes nothing", so a fake that always says it removed
something cannot tell the working implementation from the broken one.

This keeps real state. It implements only the commands the queues issue, and
it implements them the way Redis does - `lrem` returns how many it removed,
`zrem` returns how many it took, `blmove` returns None on an empty list - so a
test that passes here is testing the semantics the production code relies on.
"""

from __future__ import annotations

from typing import Any


class FakeQueueRedis:
    """Lists, one sorted set per key, and hashes. Nothing else."""

    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        # Counter hashes (HINCRBY) and string hashes (HSET) are kept apart,
        # because real Redis would refuse to mix them on one key and a fake
        # that allowed it could hide that.
        self.hashes: dict[str, dict[str, float]] = {}
        self.strings: dict[str, dict[str, str]] = {}
        # Every command issued, for the few assertions that care about the
        # shape of the conversation rather than its result.
        self.calls: list[tuple[str, ...]] = []

    # ------------------------------------------------------------- lists

    async def rpush(self, key: str, value: str) -> int:
        self.calls.append(("rpush", key, value))
        queue = self.lists.setdefault(key, [])
        queue.append(value)
        return len(queue)

    async def lpush(self, key: str, value: str) -> int:
        queue = self.lists.setdefault(key, [])
        queue.insert(0, value)
        return len(queue)

    # ASYNC109 wants asyncio.timeout, but this mirrors redis-py's own
    # signature: the fake has to accept what the queue actually passes.
    async def blmove(
        self,
        source: str,
        destination: str,
        timeout: int,  # noqa: ASYNC109 - redis-py's own signature, which the queue calls
    ) -> str | None:
        self.calls.append(("blmove", source, destination, str(timeout)))
        queue = self.lists.get(source) or []
        if not queue:
            return None
        value = queue.pop(0)
        self.lists.setdefault(destination, []).append(value)
        return value

    async def lrem(self, key: str, count: int, value: str) -> int:
        self.calls.append(("lrem", key, str(count), value))
        queue = self.lists.get(key)
        if not queue or value not in queue:
            return 0
        removed = 0
        limit = count or len(queue)
        while value in queue and removed < limit:
            queue.remove(value)
            removed += 1
        return removed

    async def llen(self, key: str) -> int:
        return len(self.lists.get(key) or [])

    async def lindex(self, key: str, index: int) -> str | None:
        queue = self.lists.get(key) or []
        try:
            return queue[index]
        except IndexError:
            return None

    async def lrange(self, key: str, start: int, end: int) -> list[str]:
        queue = self.lists.get(key) or []
        if end == -1:
            return queue[start:]
        return queue[start : end + 1]

    async def ltrim(self, key: str, start: int, end: int) -> bool:
        queue = self.lists.get(key)
        if queue is None:
            return True
        self.lists[key] = queue[start:] if end == -1 else queue[start : end + 1]
        return True

    # -------------------------------------------------------- sorted set

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        self.calls.append(("zadd", key))
        members = self.zsets.setdefault(key, {})
        added = sum(1 for member in mapping if member not in members)
        members.update(mapping)
        return added

    async def zrangebyscore(
        self,
        key: str,
        minimum: Any,
        maximum: Any,
        start: int = 0,
        num: int | None = None,
    ) -> list[str]:
        members = self.zsets.get(key) or {}
        low = float("-inf") if minimum in {"-inf", b"-inf"} else float(minimum)
        high = float("inf") if maximum in {"+inf", b"+inf"} else float(maximum)
        ordered = sorted(
            (member for member, score in members.items() if low <= score <= high),
            key=lambda member: members[member],
        )
        window = ordered[start:]
        return window[:num] if num is not None else window

    async def zrem(self, key: str, member: str) -> int:
        members = self.zsets.get(key) or {}
        return 1 if members.pop(member, None) is not None else 0

    async def zcard(self, key: str) -> int:
        return len(self.zsets.get(key) or {})

    async def zscore(self, key: str, member: str) -> float | None:
        return (self.zsets.get(key) or {}).get(member)

    # ------------------------------------------------------------ hashes

    async def hset(self, key: str, field: str, value: str) -> int:
        fields = self.strings.setdefault(key, {})
        added = 0 if field in fields else 1
        fields[field] = value
        return added

    async def hget(self, key: str, field: str) -> str | None:
        return (self.strings.get(key) or {}).get(field)

    async def hdel(self, key: str, field: str) -> int:
        fields = self.strings.get(key)
        if not fields or field not in fields:
            return 0
        del fields[field]
        return 1

    async def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        fields = self.hashes.setdefault(key, {})
        fields[field] = fields.get(field, 0) + amount
        return int(fields[field])

    async def hincrbyfloat(self, key: str, field: str, amount: float = 1.0) -> float:
        """The same hash, a fractional amount.

        On the same store as `hincrby`, because Redis keeps one hash per key
        however its fields were incremented - a histogram's bucket counts and
        its sum live side by side, and a fake that split them would hide a
        collision the real store would suffer.
        """
        fields = self.hashes.setdefault(key, {})
        fields[field] = fields.get(field, 0) + amount
        return float(fields[field])

    async def hgetall(self, key: str) -> dict[str, float]:
        return dict(self.hashes.get(key) or {})

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        """Buffered commands, applied on `execute`.

        redis-py's pipeline queues *synchronously* and awaits only the
        `execute`, which is why the methods below are not coroutines. Getting
        that backwards in a fake would let production code compile against a
        shape the real client does not have.
        """
        return FakePipeline(self)

    # ------------------------------------------------------------- misc

    async def exists(self, key: str) -> int:
        return 1 if key in self.lists or key in self.zsets or key in self.hashes else 0

    async def flushdb(self) -> bool:
        """Everything Redis held is gone - a restore, or somebody's mistake."""
        self.lists.clear()
        self.zsets.clear()
        self.hashes.clear()
        self.strings.clear()
        return True

    def register_script(self, source: str) -> FakeScript:
        """A callable standing in for a server-side script.

        Emulated rather than interpreted, for the same reason every other
        command here is: this file keeps real state so the semantics the
        production code relies on are the semantics under test, and a Lua
        interpreter would be a much larger thing to keep true than four
        operations applied together.

        What it must preserve is the property the script exists for -
        all-or-nothing - and it does: nothing here awaits, so no other
        coroutine can observe a half-applied transition. The *real* script is
        exercised against a real Redis in
        `tests/integration/test_dead_letter_atomicity.py`, which is where an
        error in the Lua itself would be caught.
        """
        return FakeScript(self, source)


class FakeScript:
    """The scripts the queues register, applied against the fake's own state.

    Which transition this is comes from the source, because the two differ only
    in their last step - a record pushed onto a list, or an envelope scored into
    a sorted set - and everything before that is identical.
    """

    def __init__(self, redis: FakeQueueRedis, source: str) -> None:
        self._redis = redis
        self._source = source

    async def __call__(self, *, keys: list[str], args: list[Any]) -> int:
        if "ZRANGEBYSCORE" in self._source:
            delayed, pending = keys
            due = await self._redis.zrangebyscore(delayed, "-inf", args[0], 0, args[1])
            for raw in due:
                self._redis.zsets[delayed].pop(raw)
                self._redis.lists.setdefault(pending, []).append(raw)
            return len(due)

        inflight, reservations, destination = keys
        raw, payload, third = args[0], args[1], args[2]

        entries = self._redis.lists.get(inflight)
        if not entries or raw not in entries:
            # `LREM` removed nothing: somebody else owns this entry, and the
            # early return is what makes the outcome exactly-once.
            return 0
        entries.remove(raw)

        fields = self._redis.strings.get(reservations)
        if fields:
            fields.pop(raw, None)

        if "ZADD" in self._source:
            self._redis.zsets.setdefault(destination, {})[payload] = float(third)
            return 1

        records = self._redis.lists.setdefault(destination, [])
        records.append(payload)
        limit = int(third)
        if limit and len(records) > limit:
            del records[: len(records) - limit]
        return 1


class FailingRedis(FakeQueueRedis):
    """Refuses whichever commands a test names, to prove nothing depends on them.

    Used for the guarantee that a metrics failure cannot break the work being
    measured: a `hincrby` that raises must lose a sample and nothing else.
    """

    def __init__(self, *, failing: frozenset[str] = frozenset()) -> None:
        super().__init__()
        self.failing = failing

    async def hset(self, key: str, field: str, value: str) -> int:
        fields = self.strings.setdefault(key, {})
        added = 0 if field in fields else 1
        fields[field] = value
        return added

    async def hget(self, key: str, field: str) -> str | None:
        return (self.strings.get(key) or {}).get(field)

    async def hdel(self, key: str, field: str) -> int:
        fields = self.strings.get(key)
        if not fields or field not in fields:
            return 0
        del fields[field]
        return 1

    async def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        if "hincrby" in self.failing:
            raise RuntimeError("Redis said no")
        return await super().hincrby(key, field, amount)

    async def hincrbyfloat(self, key: str, field: str, amount: float = 1.0) -> float:
        if "hincrbyfloat" in self.failing:
            raise RuntimeError("Redis said no")
        return await super().hincrbyfloat(key, field, amount)

    async def hgetall(self, key: str) -> dict[str, float]:
        if "hgetall" in self.failing:
            raise RuntimeError("Redis said no")
        return await super().hgetall(key)


class FakePipeline:
    """What `FakeQueueRedis.pipeline` hands back.

    Applies on `execute` rather than as each command is queued, so a test that
    inspects the store mid-pipeline sees what Redis would show: nothing yet.
    A failing member raises out of `execute`, which is where redis-py surfaces
    one too.
    """

    def __init__(self, redis: FakeQueueRedis) -> None:
        self._redis = redis
        self._queued: list[tuple[str, tuple[Any, ...]]] = []

    def hincrby(self, key: str, field: str, amount: int = 1) -> FakePipeline:
        self._queued.append(("hincrby", (key, field, amount)))
        return self

    def hincrbyfloat(self, key: str, field: str, amount: float = 1.0) -> FakePipeline:
        self._queued.append(("hincrbyfloat", (key, field, amount)))
        return self

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for name, arguments in self._queued:
            results.append(await getattr(self._redis, name)(*arguments))
        self._queued.clear()
        return results


__all__ = ["FailingRedis", "FakePipeline", "FakeQueueRedis"]
