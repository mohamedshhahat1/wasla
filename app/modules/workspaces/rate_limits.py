"""Request budgets counted by workspace; `app.shared.http.rate_limits` says why."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request

from app.modules.workspaces.dependencies import (
    ActiveWorkspace,
    ActiveWorkspaceDep,
    WorkspaceMembershipDep,
)
from app.shared.config.settings import Settings
from app.shared.http.dependencies import SettingsDep
from app.shared.http.rate_limits import (
    WORKSPACE_BUCKET,
    RateLimiterDep,
    _charged_after_etag,
    _deferred,
)
from app.shared.security.rate_limit import RateLimitDecision, RateLimiter, RateLimitPolicy


def _limit_by_workspace(
    name: str, per_minute: Callable[[SettingsDep], int]
) -> Callable[..., Awaitable[RateLimitDecision | None]]:
    """Build a dependency limiting by workspace.

    Resolving the workspace runs the whole authentication chain first, which is
    correct: an unauthenticated request should be refused for being
    unauthenticated, not for being frequent.
    """

    async def guard(
        request: Request,
        workspace: ActiveWorkspaceDep,
        settings: SettingsDep,
        limiter: RateLimiterDep,
    ) -> RateLimitDecision | None:
        return await _charge_workspace(name, per_minute, request, workspace, settings, limiter)

    return guard


async def _charge_workspace(
    name: str,
    per_minute: Callable[[SettingsDep], int],
    request: Request,
    workspace: ActiveWorkspace,
    settings: Settings,
    limiter: RateLimiter,
) -> RateLimitDecision | None:
    if not settings.rate_limit_enabled:
        return None
    charges = [(name, per_minute(settings), str(workspace.tenant.id))]
    if name == WORKSPACE_BUCKET:
        # The person first: past their own budget, they spend none of the team's.
        person = f"{workspace.tenant.id}:{workspace.user.id}"
        charges.insert(0, ("user", settings.rate_limit_user_per_minute, person))
    decision: RateLimitDecision | None = None
    for bucket, limit, identity in charges:
        policy = RateLimitPolicy(name=bucket, limit=limit, window_seconds=60)
        if name in _charged_after_etag(request):
            # A conditional poll of a route that charges this bucket only for
            # an answer that changed (RT-07): the handler decides, after its
            # ETag check, with `charge_deferred`. A 304 costs nothing here.
            _deferred(request)[bucket] = (limiter, policy, identity)
        else:
            decision = await limiter.enforce(policy, identity)
    return decision


async def workspace_gates_rate_limit(
    request: Request,
    workspace: WorkspaceMembershipDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> RateLimitDecision | None:
    """The workspace budget for the one route a suspended workspace still answers (FEB-07).

    The same bucket as every other workspace route - a suspended workspace's
    banner polling it is not a new budget - but resolved through the membership
    alone, because `ActiveWorkspaceDep` refuses the suspension this route exists
    to report.
    """
    return await _charge_workspace(
        WORKSPACE_BUCKET,
        lambda settings: settings.rate_limit_workspace_per_minute,
        request,
        workspace,
        settings,
        limiter,
    )


workspace_rate_limit = _limit_by_workspace(
    WORKSPACE_BUCKET,
    lambda settings: settings.rate_limit_workspace_per_minute,
)
campaign_rate_limit = _limit_by_workspace(
    "campaign",
    lambda settings: settings.rate_limit_campaign_per_minute,
)


WorkspaceRateLimit = Annotated[RateLimitDecision | None, Depends(workspace_rate_limit)]
WorkspaceGatesRateLimit = Annotated[RateLimitDecision | None, Depends(workspace_gates_rate_limit)]


CampaignRateLimit = Annotated[RateLimitDecision | None, Depends(campaign_rate_limit)]


__all__ = [
    "CampaignRateLimit",
    "WorkspaceGatesRateLimit",
    "WorkspaceRateLimit",
    "campaign_rate_limit",
    "workspace_gates_rate_limit",
    "workspace_rate_limit",
]
