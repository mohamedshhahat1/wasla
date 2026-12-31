"""What the inbox is told when a message or a conversation changes."""

from __future__ import annotations

from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import object_session

from app.shared.realtime import _changed, _iso, _loaded, _stage_for


def _channel_of(connection: Any, target: Any) -> str | None:
    """The message's channel: its conversation's, from the session if loaded, else one read
    on the flush's own connection."""
    from app.modules.conversations.models.conversation import Conversation

    conversation_id = _loaded(target, "conversation_id")
    session = object_session(target)
    if session is not None:
        for held in session.identity_map.values():
            if isinstance(held, Conversation) and _loaded(held, "id") == conversation_id:
                channel = _loaded(held, "channel")
                if channel is not None:
                    return str(getattr(channel, "value", channel))
    channel = connection.execute(
        select(Conversation.channel).where(Conversation.id == conversation_id)
    ).scalar()
    return None if channel is None else str(getattr(channel, "value", channel))


def _message_created(_mapper: Any, connection: Any, target: Any) -> None:
    direction = _loaded(target, "direction")
    _stage_for(
        target,
        "message.created",
        {
            "conversation_id": str(_loaded(target, "conversation_id")),
            "message_id": str(_loaded(target, "id")),
            "direction": getattr(direction, "value", direction),
            "channel_type": _channel_of(connection, target),
            "created_at": _iso(_loaded(target, "created_at")),
        },
    )


def _message_updated(_mapper: Any, _connection: Any, target: Any) -> None:
    if _changed(target, "status"):
        status = _loaded(target, "status")
        _stage_for(
            target,
            "message.status",
            {
                "conversation_id": str(_loaded(target, "conversation_id")),
                "message_id": str(_loaded(target, "id")),
                "status": getattr(status, "value", status),
            },
        )
    if _changed(target, "edited_at", "revoked_at"):
        _stage_for(
            target,
            "message.revised",
            {
                "conversation_id": str(_loaded(target, "conversation_id")),
                "message_id": str(_loaded(target, "id")),
            },
        )


#: Which conversation columns a client cares about, under the name it shows.
_CONVERSATION_FIELDS: Final[dict[str, str]] = {
    "status": "status",
    "mode": "owner",
    "assigned_to_id": "assignee",
    "priority": "priority",
    # Every move of the team's read position writes `last_read_at` (UR-07).
    "last_read_at": "read",
}


def _conversation_updated(_mapper: Any, _connection: Any, target: Any) -> None:
    fields = {_CONVERSATION_FIELDS[name] for name in _changed(target, *_CONVERSATION_FIELDS)}
    if fields:
        _stage_for(
            target,
            "conversation.updated",
            {"conversation_id": str(_loaded(target, "id")), "fields": sorted(fields)},
        )
