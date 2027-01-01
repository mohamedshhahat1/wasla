"""What the end of a tool call is recorded as."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.modules.agents.models.tool_execution import ToolExecutionReason, ToolExecutionState


def terminal_values(
    *,
    state: ToolExecutionState,
    reason: ToolExecutionReason | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The column values a terminal outcome sets, for an UPDATE by id.

    Used by the executor's last-resort path, where the turn's transaction has
    been lost and the record has to be closed out through a clean unit of work
    that cannot hold the ORM object.
    """
    return {
        "state": state,
        "reason_code": reason,
        "finished_at": now or datetime.now(UTC),
    }


__all__ = ["terminal_values"]
