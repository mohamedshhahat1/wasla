"""The queue of conversations waiting for an agent."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Self

from redis.asyncio import Redis

from app.shared.jobs.queue import (
    DEFAULT_VISIBILITY_TIMEOUT_SECONDS,
    QUEUE_NAMESPACE,
    MalformedJobError,
    ReliableQueue,
    _decode_object,
    _identifier,
    _optional_identifier,
)


@dataclass(frozen=True, slots=True)
class AgentJob:
    """A request for an agent to look at one conversation.

    Carries identifiers only. The conversation's contents are read fresh when
    the job runs, because a queued job may wait behind others and the customer
    may have sent more in the meantime.

    `trigger_message_id` names the inbound message this turn is answering, and
    it is what makes two envelopes for one customer message one turn rather than
    two (WQ-01). Every producer derives it from the same durable row - the
    webhook from the message it has just projected, the inbound sweeper from the
    message the stored event projected onto, the media worker from the message
    the file arrived on - so a turn converges on one identity however many times,
    and by whichever route, it is published.

    Optional, and it has to be: a job enqueued by an older build is already in
    Redis when this one starts, and refusing it would leave a customer
    unanswered to protect them from a duplicate. A job without one runs without
    the durable claim, exactly as every job did before, and the send's own
    idempotency key is then the only line - which is the behaviour being
    replaced, not a new hazard.
    """

    tenant_id: uuid.UUID
    conversation_id: uuid.UUID
    agent_id: uuid.UUID | None = None
    trigger_message_id: uuid.UUID | None = None

    def encode(self) -> str:
        payload: dict[str, str] = {
            "tenant_id": str(self.tenant_id),
            "conversation_id": str(self.conversation_id),
        }
        if self.agent_id is not None:
            payload["agent_id"] = str(self.agent_id)
        if self.trigger_message_id is not None:
            payload["trigger_message_id"] = str(self.trigger_message_id)
        return json.dumps(payload, separators=(",", ":"), sort_keys=True)

    @classmethod
    def decode(cls, raw: str) -> Self:
        payload = _decode_object(raw)
        return cls(
            tenant_id=_identifier(payload, "tenant_id"),
            conversation_id=_identifier(payload, "conversation_id"),
            agent_id=_optional_identifier(payload, "agent_id"),
            trigger_message_id=_optional_identifier(payload, "trigger_message_id"),
        )


class AgentQueue(ReliableQueue):
    """Redis-backed queue of agent jobs.

    Takes a raw client rather than the wrapper, so a test can pass a fake and
    the queue stays independent of application startup.
    """

    label = "agent"

    #: An agent turn ends in a WhatsApp message that carries no idempotency
    #: key, so repeating one a customer may already have received is not free.
    #: This single flag is what makes crash recovery refuse to guess here.
    idempotent = False

    def __init__(
        self,
        redis: Redis,
        *,
        namespace: str = QUEUE_NAMESPACE,
        worker_id: str | None = None,
        visibility_timeout_seconds: float = DEFAULT_VISIBILITY_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(
            redis,
            namespace=namespace,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )

    async def enqueue(self, job: AgentJob, *, now: datetime | None = None) -> None:
        await self.enqueue_body(job.encode(), now=now)

    def identify(self, body: str) -> tuple[uuid.UUID | None, uuid.UUID | None]:
        try:
            job = AgentJob.decode(body)
        except MalformedJobError:
            return None, None
        return job.tenant_id, job.conversation_id


__all__ = ["AgentJob", "AgentQueue"]
