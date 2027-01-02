"""What follow-ups ask of the deployment they run in."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

from app.shared.ports import Port

#: How long before the service window closes a reminder is last sent.
window_margin: Port[Callable[[], timedelta]] = Port("follow_ups.window_margin")
