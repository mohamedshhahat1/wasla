"""What every platform route owes on top of the role it asks for itself (ARCH-08)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import Request

from app.modules.identity.dependencies import PlatformStaffDep
from app.shared.exceptions import RecentSignInRequiredError
from app.shared.http.dependencies import SettingsDep
from app.shared.http.rate_limits import RateLimiterDep
from app.shared.security.rate_limit import RateLimitPolicy

#: Methods that change nothing.
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


async def platform_guard(
    request: Request,
    staff: PlatformStaffDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> None:
    """What every platform route owes (ARCH-08).

    A budget per member of staff, with the process-local fallback of the
    credential routes: these accounts reach every company. And, for anything
    that is not a read, a recent sign-in - decided by method for the whole
    surface, so a route added later is covered without anybody remembering to.
    """
    if settings.rate_limit_enabled:
        await limiter.enforce(
            RateLimitPolicy(
                name="platform",
                limit=settings.rate_limit_platform_per_minute,
                window_seconds=60,
                local_fallback=True,
            ),
            str(staff.user.id),
        )
    if request.method in READ_METHODS:
        return
    signed_in = staff.claims.authenticated_at
    window = timedelta(seconds=settings.platform_recent_sign_in_seconds)
    if signed_in is None or datetime.now(UTC) - signed_in > window:
        raise RecentSignInRequiredError()


__all__ = ["platform_guard"]
