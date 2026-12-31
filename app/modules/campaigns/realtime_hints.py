"""What the campaigns page is told when a campaign changes."""

from __future__ import annotations

from typing import Any

from app.shared.realtime import _changed, _loaded, _stage_for


def _campaign_updated(_mapper: Any, _connection: Any, target: Any) -> None:
    # Per transition, never per recipient (RT-03).
    if _changed(target, "status", "waiting_reason"):
        _stage_for(target, "campaign.changed", {"campaign_id": str(_loaded(target, "id"))})
