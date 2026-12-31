"""What the inbox is told when a follow-up changes."""

from __future__ import annotations

from typing import Any

from app.shared.realtime import _changed, _loaded, _stage_for


def _follow_up_changed(_mapper: Any, _connection: Any, target: Any) -> None:
    status = _loaded(target, "status")
    _stage_for(
        target,
        "follow_up.updated",
        {
            "conversation_id": str(_loaded(target, "conversation_id")),
            "state": getattr(status, "value", status),
        },
    )


def _follow_up_updated(mapper: Any, connection: Any, target: Any) -> None:
    if _changed(target, "status", "scheduled_at"):
        _follow_up_changed(mapper, connection, target)
