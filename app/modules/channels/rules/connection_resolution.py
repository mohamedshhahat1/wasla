"""Whose connection a provider event belongs to, or why it is nobody's."""

from __future__ import annotations

from dataclasses import dataclass

from app.modules.channels.models.channel import ChannelConnection

UNKNOWN_CONNECTION = "unknown_number"
LATE_UNOWNED = "historical_owner_unknown"
AMBIGUOUS_OWNERSHIP = "ambiguous_ownership"


@dataclass(frozen=True, slots=True)
class ConnectionResolution:
    """Which workspace's connection an event belongs to, or why none does.

    The three failures stay apart for the reason `OwnershipResolution` keeps
    them apart: not ours, ours but nobody's at that instant, and a broken
    invariant are three different things for an operator.
    """

    connection: ChannelConnection | None
    reason: str | None = None

    @classmethod
    def held_by(cls, connection: ChannelConnection) -> ConnectionResolution:
        return cls(connection=connection)

    @classmethod
    def unresolved(cls, reason: str) -> ConnectionResolution:
        return cls(connection=None, reason=reason)


__all__ = ["AMBIGUOUS_OWNERSHIP", "LATE_UNOWNED", "UNKNOWN_CONNECTION", "ConnectionResolution"]
