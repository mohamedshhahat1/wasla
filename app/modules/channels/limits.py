"""What connections take of a plan's slots: the answer to billing's port."""

from __future__ import annotations

from app.modules.channels.repositories.channel_capacity_repository import active_connections

__all__ = ["active_connections"]
