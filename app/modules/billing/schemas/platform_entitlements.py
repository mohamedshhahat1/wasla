"""What platform staff read about entitlements across workspaces (PLAT-G2, PLAT-G5).

The capacity-reduction queue - every workspace in a grace, and when each ends -
and the channel vocabulary a staff form offers. A workspace's own channel
capacity and connections are read with the tenant's schemas
(`ChannelCapacityRead`, `ChannelConnectionRead`), never a platform copy of them.
"""

from __future__ import annotations

from pydantic import BaseModel

from app.modules.channels.gateway.policy import ChannelState
from app.shared.channel import Channel


class ChannelTypeRead(BaseModel):
    """One label of the channel vocabulary (PLAT-G5).

    `operable` is whether this deployment registered an adapter for it: only
    then can a workspace connect one. `state` says more - an operable channel
    may be paused. A plan, a top-up or a grant may still name a channel that
    is not operable yet; nothing can be connected on it until it is.
    """

    channel: Channel
    operable: bool
    state: ChannelState


__all__ = [
    "ChannelTypeRead",
]
