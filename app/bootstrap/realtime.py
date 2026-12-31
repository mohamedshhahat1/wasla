"""Connects the realtime hints to the tables they watch."""

from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.modules.campaigns.realtime_hints import _campaign_updated
from app.modules.conversations.realtime_hints import (
    _conversation_updated,
    _message_created,
    _message_updated,
)
from app.modules.follow_ups.realtime_hints import _follow_up_changed, _follow_up_updated
from app.shared.realtime import _after_commit, _after_rollback


def install() -> None:
    """Register the collectors and the commit hooks once per process."""
    if getattr(install, "_done", False):
        return
    from app.modules.campaigns.models.campaign import Campaign
    from app.modules.conversations.models.conversation import Conversation, Message
    from app.modules.follow_ups.models.follow_up import FollowUp

    event.listen(Message, "after_insert", _message_created)
    event.listen(Message, "after_update", _message_updated)
    event.listen(Conversation, "after_update", _conversation_updated)
    event.listen(FollowUp, "after_insert", _follow_up_changed)
    event.listen(FollowUp, "after_update", _follow_up_updated)
    event.listen(Campaign, "after_update", _campaign_updated)
    event.listen(Session, "after_commit", _after_commit)
    event.listen(Session, "after_rollback", _after_rollback)
    install._done = True  # type: ignore[attr-defined]


__all__ = ["install"]
