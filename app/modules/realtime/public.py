"""What `realtime` offers the other modules. Everything else here is its own business."""

from __future__ import annotations

from app.modules.realtime.streams import open_streams

__all__ = [
    "open_streams",
]
