"""The channel labels a plan, a top-up or a grant may name."""

from __future__ import annotations

from fastapi import APIRouter

from app.modules.audit.dependencies import PlatformAccessAuditDep
from app.modules.billing.schemas.platform_entitlements import ChannelTypeRead
from app.modules.channels.dependencies import ChannelRegistryDep
from app.modules.channels.gateway.policy import ChannelState
from app.modules.identity.dependencies import PlatformStaffDep
from app.shared.channel import Channel
from app.shared.http.route import CommittingRoute

router = APIRouter(route_class=CommittingRoute, prefix="/platform/billing", tags=["platform"])


@router.get("/channel-types", response_model=list[ChannelTypeRead])
async def list_channel_types(
    staff: PlatformStaffDep, access: PlatformAccessAuditDep, channels: ChannelRegistryDep
) -> list[ChannelTypeRead]:
    """Every channel label a plan, a top-up or a grant may name, and which are operable (PLAT-G5).

    `operable`: this deployment registered an adapter, so a workspace can
    connect one. The rest can be written into a plan, a product or a grant
    today and become usable when their adapter ships.
    """
    result = [
        ChannelTypeRead(
            channel=channel,
            operable=channels.state_for(channel) is not ChannelState.UNAVAILABLE,
            state=channels.state_for(channel),
        )
        for channel in Channel
    ]
    access.billing_read(actor=staff.user, resource="channel_types", returned=len(result))
    return result
