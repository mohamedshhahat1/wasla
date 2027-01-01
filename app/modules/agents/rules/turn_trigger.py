"""What may be answered: the refusal a turn is claimed or owed with."""

from __future__ import annotations

from app.shared.exceptions import ValidationError


class TriggerNotAnswerableError(ValidationError):
    """A turn's trigger is not a customer's inbound message of its conversation (OMNI-005).

    The backstop behind ingestion: whatever produced the job - a regression
    upstream, a replayed envelope, a hand-built one - a turn is only ever
    claimed for a message a customer sent, in the conversation being answered,
    in this workspace. Wasla's own reply, a campaign or follow-up send, another
    conversation's message and another workspace's are all refused here, before
    anything is charged, engaged or sent. At the audit's HEAD a turn was queued
    and claimed with Wasla's own outbound message as its trigger (probe Y1).
    """

    message = "This turn's trigger is not a customer message of its conversation."


__all__ = ["TriggerNotAnswerableError"]
