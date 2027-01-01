"""Cancelling follow-ups: by a person, and by everything that makes one pointless.

**A reply cancels it.** The nudge exists because the customer went quiet; the
moment they answer, its reason is gone. Cancellation runs on the inbound path,
before anything else has a chance to send it.

A takeover, a disabled connection, a removed colleague and a workspace that stops
being served each cancel the nudges they make wrong, in their own transaction.

**A follow-up has one honest ending.** Once its send intent has committed it can
no longer be cancelled, and the caller is told so instead of being told
"cancelled" about a message on the customer's phone (CRM-09, CRM-10).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.follow_ups.models.follow_up import (
    DISPATCH_IN_PROGRESS,
    MEMBER_REVOKED_REASON,
    FollowUp,
    FollowUpStatus,
    bounded_reason,
)
from app.modules.follow_ups.repository import FollowUpRepository
from app.modules.leads.public import ActorKind
from app.shared.exceptions import (
    ConflictError,
)
from app.shared.observability.logging import get_logger

logger = get_logger(__name__)

#: `cancelled_reason` for the nudges of a connection that was disabled - by a
#: person or by a capacity reduction (ENT-14).
CONNECTION_DISABLED_REASON: Final = "connection_disabled"


class FollowUpCancelling:
    """Stops one workspace's waiting follow-ups. Needs nothing but its rows."""

    def __init__(self, *, session: AsyncSession, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._follow_ups = FollowUpRepository(session, tenant_id=tenant_id)

    async def cancel(
        self,
        *,
        follow_up_id: uuid.UUID,
        reason: str | None = None,
    ) -> FollowUp:
        """Cancel one follow-up by id, if it can still be stopped.

        A conditional transition on the row as committed (CRM-10). The cancel
        used to write `CANCELLED` over whatever it had read, so a cancel racing
        the sweep answered "cancelled" while the customer received the message,
        and the row ended `CANCELLED` naming a sent message.

        - Pending and not yet sent: cancelled, and the sweep's claim with it,
          so a worker holding the claim finds nothing to send.
        - Its send intent already committed: a 409, because the customer may
          have it and "cancelled" would be false. The dispatch ends it `SENT`
          or `FAILED`, and that is what the caller sees next.
        - Already finished: returned untouched. The status in the response is
          the truth - `sent` says the nudge went - and there is nothing for the
          caller to retry.
        """
        follow_up = await self._follow_ups.lock_by_id(follow_up_id)
        if not follow_up.is_pending:
            return follow_up
        if follow_up.is_in_flight:
            raise ConflictError(
                "This follow-up is already being sent and can no longer be cancelled.",
                error_code=DISPATCH_IN_PROGRESS,
            )
        return self._cancel(follow_up, reason=reason)

    async def cancel_for_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        reason: str = "The customer replied.",
    ) -> int:
        """Cancel whatever is waiting on this conversation. Returns how many.

        Called from the inbound path. The nudge existed because the customer had
        gone quiet, so their reply removes its reason — sending it anyway would
        read as a system talking over someone who is already talking.
        """
        pending = [
            follow_up
            for follow_up in await self._follow_ups.list_pending_for_conversation(conversation_id)
            if not follow_up.is_in_flight
        ]
        for follow_up in pending:
            self._cancel(follow_up, reason=reason)
        if pending:
            logger.info(
                "follow_up.cancelled_on_reply",
                extra={"conversation_id": str(conversation_id), "cancelled": len(pending)},
            )
        return len(pending)

    async def cancel_agent_follow_ups_for_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        reason: str,
    ) -> int:
        """Cancel the agent's waiting nudges on one conversation. Returns how many.

        Called by a takeover. Only an agent's: the AI stops when a person takes
        over, and a colleague's own reminder is a person's, which the takeover
        must not discard (PD-CRM-1). A nudge whose send has already committed
        is left to finish - it cannot be recalled, and marking it cancelled
        would be false.
        """
        pending = [
            follow_up
            for follow_up in await self._follow_ups.list_pending_for_conversation(conversation_id)
            if follow_up.created_by_kind is ActorKind.AGENT and not follow_up.is_in_flight
        ]
        for follow_up in pending:
            self._cancel(follow_up, reason=reason)
        return len(pending)

    async def cancel_for_connection(
        self,
        *,
        connection_id: uuid.UUID,
        reason: str = CONNECTION_DISABLED_REASON,
    ) -> int:
        """Cancel the nudges waiting on a connection being disabled. Returns how many.

        Inside the disable's transaction, whoever disabled it - a person, or a
        capacity reduction (ENT-14). A disabled connection sends nothing, so a
        nudge left pending would only fail at dispatch and sit there; it is
        cancelled instead, whoever scheduled it. A send already committed is
        left to finish: it cannot be recalled.
        """
        pending = [
            follow_up
            for follow_up in await self._follow_ups.lock_pending_on_connection(connection_id)
            if not follow_up.is_in_flight
        ]
        for follow_up in pending:
            self._cancel(follow_up, reason=reason)
        if pending:
            # Flushed with the disable that caused it, so nothing read later in
            # the transaction can see the connection disabled and its nudges
            # still waiting.
            await self._session.flush()
            logger.info(
                "follow_up.cancelled_on_disable",
                extra={
                    "event": "follow_up.cancelled_on_disable",
                    "tenant_id": str(self._tenant_id),
                    "cancelled": len(pending),
                },
            )
        return len(pending)

    async def cancel_member_follow_ups(self, *, user_id: uuid.UUID) -> int:
        """Cancel the waiting reminders of a colleague who is leaving. Returns how many.

        Inside the removal's transaction (PD-CRM-8). A reminder is a person's
        intention to say something to a customer, and once that person has
        left the workspace nobody intends it any more - sending it would be a
        message from somebody who is gone. What already went out is history
        and is untouched, as is a send already committed, which cannot be
        recalled; dispatch re-checks the creator for anything that slips past.
        """
        pending = [
            follow_up
            for follow_up in await self._follow_ups.lock_pending_created_by(user_id)
            if not follow_up.is_in_flight
        ]
        for follow_up in pending:
            self._cancel(follow_up, reason=MEMBER_REVOKED_REASON)
        return len(pending)

    async def cancel_agent_follow_ups(self, *, reason: str) -> int:
        """Cancel every pending nudge an agent scheduled. Returns how many.

        Called when a workspace stops being served (PD-TOOLS-06). The dispatch
        gate above is what guarantees nothing is sent; this is what stops the
        rows waiting, so a colleague looking at a suspended workspace sees no
        AI messages queued against their customers and a restore does not have
        to reason about a backlog.

        Only agent-created nudges. A colleague's own scheduled follow-up is
        their work, and a suspension that silently discarded it would lose
        something a person did rather than something a model decided.
        """
        pending = [
            follow_up
            for follow_up in await self._follow_ups.list_pending_by_actor(ActorKind.AGENT)
            if not follow_up.is_in_flight
        ]
        for follow_up in pending:
            self._cancel(follow_up, reason=reason)
        if pending:
            logger.info(
                "follow_up.cancelled_on_workspace_change",
                extra={
                    "event": "follow_up.cancelled_on_workspace_change",
                    "tenant_id": str(self._tenant_id),
                    "cancelled": len(pending),
                },
            )
        return len(pending)

    def _cancel(self, follow_up: FollowUp, *, reason: str | None) -> FollowUp:
        follow_up.release_claim()
        follow_up.status = FollowUpStatus.CANCELLED
        follow_up.cancelled_at = datetime.now(UTC)
        follow_up.cancelled_reason = bounded_reason(reason)
        return follow_up


__all__ = ["CONNECTION_DISABLED_REASON", "FollowUpCancelling"]
