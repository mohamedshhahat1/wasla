"""Who is asking: the signed-in person, and the platform's own roles."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.modules.identity.models.enums import PlatformRole
from app.modules.identity.models.user import User
from app.modules.identity.repositories.user_repository import UserRepository
from app.modules.identity.services.account_service import AccountService
from app.modules.identity.services.auth_service import AuthService
from app.modules.identity.services.platform_authority import require_platform_authority_over
from app.modules.identity.sessions.reauth import ReauthProofStore
from app.modules.identity.sessions.token_store import RefreshTokenStore
from app.shared.exceptions import AuthenticationError, NotFoundError, PermissionDeniedError
from app.shared.http.dependencies import RedisDep, SessionDep, SettingsDep
from app.shared.observability.telemetry import observe_auth_event
from app.shared.security.rate_limit import RateLimiter
from app.shared.security.security import TokenClaims, TokenType, decode_token

# auto_error is off so a missing header raises the same domain error as a bad
# one, and every failure leaves through the same response envelope.
bearer_scheme = HTTPBearer(auto_error=False, description="Access token")

BearerDep = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]


def get_auth_service(
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
) -> AuthService:
    """Built with a limiter as well as a token store.

    The limiter is for the per-account login budget, which the service applies
    rather than the route: the account it counts by is inside the request body,
    and a dependency that read the body to find it would consume the stream
    before the handler saw it.
    """
    return AuthService(
        session=session,
        settings=settings,
        token_store=RefreshTokenStore(redis),
        limiter=RateLimiter(redis),
    )


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def get_account_service(
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
) -> AccountService:
    """Account lifecycle and session revocation (ADR-036).

    Not workspace-scoped, and deliberately: an account is a global identity,
    so the authority to suspend one is the platform's rather than any
    workspace's. The routes decide who may call it.

    Settings are supplied because every state change here queues a notice to
    the account holder. That is an outbox row on this request's session
    (ADR-042), not a call to a provider, so the service still reaches nothing
    outside PostgreSQL.
    """
    # The proof store is wired here rather than left to the service to build,
    # so the one route that closes an account cannot be the one that forgot.
    return AccountService(session, settings=settings, reauth=ReauthProofStore(redis))


AccountServiceDep = Annotated[AccountService, Depends(get_account_service)]


@dataclass(frozen=True, slots=True)
class CurrentUser:
    """The authenticated caller and the token they presented."""

    user: User
    claims: TokenClaims


async def get_current_user(
    settings: SettingsDep,
    session: SessionDep,
    credentials: BearerDep,
) -> CurrentUser:
    if credentials is None or not credentials.credentials:
        raise AuthenticationError("Authentication is required.")

    claims = decode_token(
        credentials.credentials,
        settings=settings,
        expected_type=TokenType.ACCESS,
    )
    user = await UserRepository(session).get_by_id(claims.subject)
    if user is None or not user.is_active:
        # The token is still signed and unexpired, but the account behind it is
        # gone or disabled, so it stops working now rather than at expiry.
        including_deleted = await UserRepository(session).get_by_id_including_deleted(
            claims.subject
        )
        reason = (
            "account_deleted"
            if including_deleted is not None and including_deleted.deleted_at is not None
            else "account_inactive"
        )
        observe_auth_event(event="access_token", outcome="blocked", reason=reason)
        raise AuthenticationError("The credentials are not valid.")
    if claims.token_version != user.token_version:
        # Revocation (ADR-036). The row is already loaded to check `is_active`
        # above, so this comparison costs no extra query - which is the whole
        # reason revocation can be immediate rather than waiting out the access
        # token's fifteen minutes.
        #
        # A token minted before the column existed carries no version at all and
        # lands here too, which is correct: it cannot be shown to be current.
        raise AuthenticationError("The credentials are not valid.")
    return CurrentUser(user=user, claims=claims)


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]


def require_verified_user(current_user: CurrentUserDep) -> CurrentUser:
    """Allow account/recovery actions but gate material business authority."""
    if current_user.user.email_verified_at is None:
        observe_auth_event(
            event="business_access",
            outcome="blocked",
            reason="email_unverified",
        )
        raise PermissionDeniedError(
            "Verify your email address before using workspace features.",
            error_code="email_verification_required",
        )
    return current_user


VerifiedUserDep = Annotated[CurrentUser, Depends(require_verified_user)]


def require_platform_roles(*roles: PlatformRole) -> Callable[[CurrentUser], CurrentUser]:
    """Build a dependency for platform administration.

    Platform authority is deliberately separate from workspace roles: owning a
    workspace grants nothing across the platform.
    """
    allowed = frozenset(roles)

    def guard(current_user: VerifiedUserDep) -> CurrentUser:
        if current_user.user.platform_role not in allowed:
            raise PermissionDeniedError("This action requires platform administration rights.")
        return current_user

    return guard


PlatformStaffDep = Annotated[
    CurrentUser,
    Depends(require_platform_roles(PlatformRole.PLATFORM_OWNER, PlatformRole.PLATFORM_ADMIN)),
]
PlatformOwnerDep = Annotated[
    CurrentUser,
    Depends(require_platform_roles(PlatformRole.PLATFORM_OWNER)),
]


async def require_platform_authority(
    user_id: uuid.UUID,
    staff: PlatformStaffDep,
    session: SessionDep,
) -> CurrentUser:
    """Platform staff, and the hierarchy checked against *this* target.

    The route half of AUTHZ-01. `PlatformStaffDep` alone asks only whether the
    caller is staff, which is why a platform admin could tombstone every
    platform owner on the installation - the target's own standing was never
    part of the question.

    Deliberately not `PlatformOwnerDep`. Making the destructive routes
    owner-only would fix the finding by removing the job: shutting down an
    abusive or compromised customer account *now* is ordinary platform
    administration, and an installation whose owner is asleep should not have to
    wait. The distinction that actually matters is not who is calling, it is who
    is being called about - so that is what this asks.

    Runs before the route body, and the service checks again. Not belt and
    braces for its own sake: this protects the routes it is attached to, and
    `AccountService` protects itself against the caller that has not been
    written yet - a second route, a worker, an operator command. The finding
    reached HTTP precisely because the only guard lived at one of those layers
    and the other was assumed.
    """
    target = await UserRepository(session).get_by_id(user_id)
    if target is None:
        # The same refusal the service gives, raised here so the two layers
        # cannot disagree about what a missing account looks like.
        raise NotFoundError("No account matches that identifier.")
    require_platform_authority_over(actor=staff.user, target=target)
    return staff


PlatformAccountTargetDep = Annotated[CurrentUser, Depends(require_platform_authority)]
