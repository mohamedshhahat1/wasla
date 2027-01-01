"""Authentication and session issuance."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.modules.audit.models import AuditAction, AuditActorKind
from app.modules.audit.recorder import AuditTrail
from app.modules.billing.services.subscription_service import bootstrap_default_subscription
from app.modules.follow_ups.services.follow_up_settings_service import default_settings_row
from app.modules.identity.models.identity import IdentityProvider
from app.modules.identity.models.user import User
from app.modules.identity.repositories.identity_repository import FederatedIdentityRepository
from app.modules.identity.repositories.user_repository import UserRepository
from app.modules.identity.services.email_verification_service import EmailVerificationService
from app.modules.identity.sessions.token_store import RefreshTokenStore
from app.modules.notifications.services.email_outbox import EmailOutbox
from app.modules.notifications.services.email_templates import EmailTemplate
from app.modules.workspaces.models.enums import TenantRole, TenantStatus
from app.modules.workspaces.models.membership import Membership
from app.modules.workspaces.models.tenant import Tenant
from app.modules.workspaces.repositories.membership_repository import (
    MembershipRepository,
    UserMembershipRepository,
)
from app.modules.workspaces.repositories.tenant_repository import TenantRepository
from app.shared.config.settings import Settings
from app.shared.exceptions import (
    AuthenticationError,
    ConflictError,
    PermissionDeniedError,
    TenantIsolationError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import observe_auth_event
from app.shared.security.rate_limit import (
    LOGIN_ACCOUNT_POLICY,
    RateLimiter,
    RateLimitPolicy,
    account_identity,
)
from app.shared.security.security import (
    TokenClaims,
    TokenType,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    password_needs_rehash,
    spend_verification_time,
    validate_password_strength,
    verify_password,
)
from app.shared.text.timezones import validated as validated_timezone

logger = get_logger(__name__)

# One answer for every credential failure. Which half was wrong is not
# something an unauthenticated caller may learn.
INVALID_CREDENTIALS: Final = "The email address or password is incorrect."
USER_EMAIL_CONSTRAINT: Final = "uq_users_email"
TENANT_SLUG_CONSTRAINT: Final = "uq_tenants_slug"


class EmailAlreadyRegisteredError(ConflictError):
    """Internal distinction used to keep the public signup answer generic."""

    message = "An account with that email address already exists."


@dataclass(frozen=True, slots=True)
class WorkspaceContext:
    """A workspace and the caller's standing in it."""

    membership: Membership
    tenant: Tenant


@dataclass(frozen=True, slots=True)
class AuthenticatedSession:
    """Result of a successful registration, login or refresh."""

    user: User
    access_token: str
    refresh_token: str
    expires_in: int
    workspace: WorkspaceContext | None = None


@dataclass(frozen=True, slots=True)
class WorkspaceAccess:
    """A fresh access token scoped to another workspace."""

    access_token: str
    expires_in: int
    workspace: WorkspaceContext


class _Unresolved:
    """The refresh's workspace has not been read yet."""


_UNRESOLVED: Final = _Unresolved()


class AuthService:
    """Registration, login, refresh, logout and workspace selection.

    The service owns no transaction. The request-scoped session commits when the
    request succeeds, so a half-finished registration cannot be left behind.
    """

    def __init__(
        self,
        *,
        session: AsyncSession,
        settings: Settings,
        token_store: RefreshTokenStore,
        limiter: RateLimiter | None = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._token_store = token_store
        # Optional so a unit test can construct this service without Redis. When
        # absent the per-account login limit simply does not run - the route
        # always supplies one, and `tests/integration/test_auth_hardening.py`
        # asserts that it does.
        self._limiter = limiter
        self._users = UserRepository(session)
        self._tenants = TenantRepository(session)
        self._memberships = UserMembershipRepository(session)

    async def register(
        self,
        *,
        email: str,
        password: str,
        workspace_name: str,
        workspace_slug: str,
        timezone: str,
        full_name: str | None = None,
        locale: str | None = None,
    ) -> AuthenticatedSession:
        """Create an account atomically, translating only known uniqueness races.

        `timezone` is the new workspace's IANA zone (TZ-01): validated before
        anything is written, like the password.
        """
        validate_password_strength(password)
        timezone = validated_timezone(timezone)
        try:
            async with self._session.begin_nested():
                return await self._register(
                    email=email,
                    password=password,
                    workspace_name=workspace_name,
                    workspace_slug=workspace_slug,
                    timezone=timezone,
                    full_name=full_name,
                    locale=locale,
                )
        except ConflictError as error:
            if str(error) == EmailAlreadyRegisteredError.message:
                raise EmailAlreadyRegisteredError() from error
            raise
        except IntegrityError as error:
            # A failed PostgreSQL statement aborts its transaction. The
            # savepoint above contains that abort so the controlled conflict
            # can still be returned. Only the two constraints this operation
            # intentionally races are translated; every other integrity error
            # remains a 500 and therefore visible as a defect.
            constraint = str(error.orig)
            if USER_EMAIL_CONSTRAINT in constraint:
                raise EmailAlreadyRegisteredError() from error
            if TENANT_SLUG_CONSTRAINT in constraint:
                raise ConflictError("That workspace address is already in use.") from error
            raise

    async def notify_existing_registration(self, email: str) -> None:
        """Notify the mailbox owner once per day, without changing the account."""
        user = await self._users.get_by_email(email)
        if user is None:
            return
        await EmailOutbox(self._session, self._settings).enqueue(
            template=EmailTemplate.REGISTRATION_ATTEMPT,
            recipient=user.email,
            idempotency_key=f"registration-attempt:{user.id}:{datetime.now(UTC).date().isoformat()}",
            user_id=user.id,
        )

    async def _register(
        self,
        *,
        email: str,
        password: str,
        workspace_name: str,
        workspace_slug: str,
        timezone: str,
        full_name: str | None,
        locale: str | None,
    ) -> AuthenticatedSession:
        user = await self._users.create(
            email=email,
            full_name=full_name,
            hashed_password=hash_password(password),
        )
        # The sign-up form's language (FEB-09), set before the verification
        # code is queued below so the first message is already in it.
        user.locale = locale
        tenant = await self._tenants.create(
            name=workspace_name, slug=workspace_slug, timezone=timezone
        )
        # Identifiers are assigned on flush, and the membership needs both.
        await self._session.flush()
        # The owner's follow-up card opens on, WhatsApp, one reminder after
        # five minutes (FUS-01).
        self._session.add(default_settings_row(tenant.id))

        memberships = MembershipRepository(self._session, tenant_id=tenant.id)
        membership = await memberships.add_member(
            user_id=user.id,
            role=TenantRole.TENANT_OWNER,
        )
        await self._session.flush()

        await self._start_subscription(tenant_id=tenant.id)
        await self._request_email_verification(user=user)

        logger.info(
            "auth.registered",
            extra={
                "event": "auth.registered",
                "tenant_id": str(tenant.id),
                "user_id": str(user.id),
            },
        )
        workspace = WorkspaceContext(membership=membership, tenant=tenant)
        return self._issue(user=user, workspace=workspace, authenticated_at=datetime.now(UTC))

    async def _request_email_verification(self, *, user: User) -> None:
        """Issue the new account's first verification code, in this transaction.

        The challenge and its outbox row are written on the same session as the
        user, the workspace and the membership, so registration is one unit:
        a signup that rolls back leaves no challenge and mails nobody, and a
        signup that succeeds has its code already on the way. That is the whole
        transactional-outbox point (ADR-042), applied to the one message a new
        account is certain to want.

        The account is created **unverified** and stays that way until the code
        comes back. Registration still returns the limited onboarding session;
        the centralized verified-user dependency keeps it away from workspace
        business operations while leaving verification and recovery reachable.

        Rate limiting is deliberately not applied. `EmailVerificationService`
        limits the *endpoint*, where an account can ask repeatedly; this path
        runs exactly once per account, and counting it would spend part of the
        budget a person needs for the resend they are most likely to want
        seconds later. `POST /auth/register` carries its own client-address
        limit, which is what bounds signup-driven mail.

        Failures are contained for `_start_subscription`'s reason, and the same
        judgement: a signup that 500s because a verification code could not be
        queued is a worse outcome than an account whose first code has to be
        requested from the endpoint that exists for it. `ValidationError` is
        what a deployment with an out-of-range lifetime raises, and that is a
        configuration fault to log rather than a reason to refuse customers.
        """
        try:
            service = EmailVerificationService(session=self._session, settings=self._settings)
            await service.request(user=user)
        except ValidationError:
            logger.warning(
                "email_verification.registration_skipped",
                extra={
                    "event": "email_verification.registration_skipped",
                    "user_id": str(user.id),
                },
            )

    async def _start_subscription(self, *, tenant_id: uuid.UUID) -> None:
        """Put the new workspace on the default plan, if there is one.

        The policy itself lives in `bootstrap_default_subscription`, shared with
        `WorkspaceService.create`: both create a workspace, and a workspace
        created through one must not arrive on a different plan from one created
        through the other.
        """
        await bootstrap_default_subscription(
            self._session,
            tenant_id=tenant_id,
            settings=self._settings,
        )

    async def login(
        self,
        *,
        email: str,
        password: str,
        workspace_slug: str | None = None,
    ) -> AuthenticatedSession:
        # Counted before anything is looked up, so the budget is spent whether
        # or not the address exists - which is what keeps this from becoming an
        # enumeration oracle of its own - and so a password sprayer cannot buy
        # extra attempts by rotating source addresses. This is the limit that
        # survives a botnet; the per-address one counts the attacker's machines.
        await self._limit_by_account(email)

        user = await self._users.get_by_email(email)
        if user is None or user.hashed_password is None:
            # Spend the time a real verification would: response time discloses
            # whether an address is registered just as a message would.
            #
            # `hashed_password is None` is also what makes a Google-only account
            # unreachable by password without a single extra line: there is no
            # hash to verify, so the attempt is refused here, in the same breath
            # and after the same delay as an address that does not exist.
            spend_verification_time(password)
            deleted = (
                await self._users.get_by_email_including_deleted(email) if user is None else None
            )
            reason = (
                "account_deleted"
                if deleted is not None and deleted.deleted_at is not None
                else "invalid_credentials"
            )
            observe_auth_event(event="login", outcome="failure", reason=reason)
            # `user` here is an account with no password hash; `deleted` is a
            # tombstone. Either names an account, and an unknown address names
            # none - which is the whole of the rule.
            await self._record_login_failure(user if user is not None else deleted, reason=reason)
            raise AuthenticationError(INVALID_CREDENTIALS)

        if not verify_password(password=password, password_hash=user.hashed_password):
            observe_auth_event(event="login", outcome="failure", reason="invalid_credentials")
            await self._record_login_failure(user, reason="invalid_credentials")
            raise AuthenticationError(INVALID_CREDENTIALS)

        # Only after the password is proven: telling this caller that their own
        # account is disabled reveals nothing they did not already know.
        if user.deleted_at is not None or not user.is_active:
            observe_auth_event(event="login", outcome="blocked", reason="account_inactive")
            await self._record_login_failure(user, reason="account_inactive")
            raise PermissionDeniedError("This account has been disabled.")

        if password_needs_rehash(user.hashed_password):
            # Cost parameters have been raised since this hash was made.
            user.hashed_password = hash_password(password)

        workspace = await self._resolve_workspace(user=user, workspace_slug=workspace_slug)
        if workspace_slug is not None:
            await self._remember_choice(user=user, workspace=workspace)
        AuditTrail(self._session).record(
            AuditAction.LOGIN_SUCCEEDED,
            actor=user,
            actor_kind=AuditActorKind.USER,
            target_type="user",
            target_id=user.id,
            target_label=user.email,
            meta={"method": "password"},
        )
        logger.info(
            "auth.logged_in",
            extra={"event": "auth.logged_in", "user_id": str(user.id)},
        )
        observe_auth_event(event="login", outcome="success", reason="password")
        return self._issue(user=user, workspace=workspace, authenticated_at=datetime.now(UTC))

    async def _record_login_failure(self, user: User | None, *, reason: str) -> None:
        """Write a refused password login to the trail, and make it durable.

        Nothing is written for an address nobody has registered. There is no
        account to attribute it to, and this endpoint is unauthenticated, so a
        row a stranger can cause at will is a way to flood a trail people have
        to read. The rate limiter bounds what one account can attract; nothing
        would bound the other case.

        `meta` carries the reason and nothing else. Never the submitted
        password, never the hash, never a token: the audit log is read by
        people, and a log of near-misses is a log that narrows a keyspace.
        """
        if user is None:
            return
        AuditTrail(self._session).record(
            AuditAction.LOGIN_FAILED,
            actor=user,
            # The account did not do this - something presenting its address
            # did, and the whole point of the entry is that it may not be them.
            # Recorded as a system observation for the reason
            # `REFRESH_TOKEN_REUSED` is.
            actor_kind=AuditActorKind.SYSTEM,
            target_type="user",
            target_id=user.id,
            target_label=user.email,
            meta={"method": "password", "reason": reason},
        )
        await self.keep_refusal()

    async def keep_refusal(self) -> None:
        """Commit what a refused sign-in has written, before its caller raises.

        The commit is what makes it an audit entry rather than an intention.
        Every caller raises immediately afterwards, and the request's
        transaction is discarded on the way out - so a staged row is rolled
        back with the refusal it describes, which is why a `GOOGLE_LOGIN_FAILED`
        was never once kept before `GoogleAuthService` came through here too.
        The same explicit commit is what `_tear_down_after_reuse` and the email
        verification service's `_reject` do for the same reason.

        It commits everything the request has staged, so a caller stages its
        entry and nothing else.
        """
        await self._session.commit()

    async def _limit_by_account(self, email: str) -> None:
        """Refuse a login that has already used up this account's attempts.

        Raises `RateLimitedError` (429) rather than an authentication error, and
        that distinction is deliberate even though it tells a caller the limit
        exists: the alternative is answering 401 to somebody whose own account
        is under attack, which would send a real user to reset a password that
        was never compromised.
        """
        if self._limiter is None or not self._settings.rate_limit_enabled:
            return
        policy = RateLimitPolicy(
            name=LOGIN_ACCOUNT_POLICY,
            limit=self._settings.rate_limit_login_per_account_per_minute,
            window_seconds=60,
            # In front of a credential, so a Redis outage must not mean
            # unlimited attempts (ADR-040).
            local_fallback=True,
        )
        await self._limiter.enforce(policy, account_identity(email))

    async def authenticate_federated(
        self,
        *,
        user: User,
        workspace_slug: str | None = None,
    ) -> AuthenticatedSession:
        """Open a session for somebody an external issuer has vouched for.

        The counterpart to :meth:`login`, and deliberately the only other public
        way into :meth:`_issue`. Everything that makes a session a session
        happens here rather than in the caller: the account-status check, the
        workspace resolution, the current ``token_version``, the same claims,
        the same issuer, the same rotation and reuse detection on the refresh
        token that comes out of it. A federated session is indistinguishable
        from a password session downstream, which is precisely what keeps every
        existing authorization dependency, tenant isolation check and membership
        rule applicable without any of them being taught that this exists.
        Anything that had to be taught would be a place this could bypass it.

        What this method does *not* do is decide who the user is. That proof
        belongs to the caller, which is why the signature takes a ``User`` and
        not an address: there is no argument here that could be a claim from a
        stranger. Passing a user resolved from an email address in a token would
        satisfy the type and defeat the design.

        Naming the disabled account is safe for the same reason it is in
        :meth:`login` - the caller has already proven control of an identity
        linked to it, so this discloses nothing they did not know. It must not
        become reachable from the address-collision path, where the caller has
        proven control of a *mailbox* and nothing at all about the account.
        """
        if user.deleted_at is not None or not user.is_active:
            raise PermissionDeniedError("This account has been disabled.")

        workspace = await self._resolve_workspace(user=user, workspace_slug=workspace_slug)
        if workspace_slug is not None:
            await self._remember_choice(user=user, workspace=workspace)
        logger.info(
            "auth.federated_session_opened",
            extra={
                "event": "auth.federated_session_opened",
                "user_id": str(user.id),
            },
        )
        return self._issue(user=user, workspace=workspace, authenticated_at=datetime.now(UTC))

    async def refresh(
        self,
        *,
        refresh_token: str,
        workspace_slug: str | None = None,
    ) -> AuthenticatedSession:
        """Exchange a refresh token for a new pair, rotating the old one out.

        The order here is the security property, not an implementation detail
        (ADR-039).

        **The token is spent before anything else happens.** `spend` is a single
        atomic write that reports whether this caller was the first to present
        it. Checking a denylist and then writing to it is a race: two requests
        carrying the same token both read "unspent" and both get a fresh pair,
        which is exactly what a stolen token used alongside the real one looks
        like. Spending first means one of the two loses whatever the
        interleaving, and losing *is* the detection.

        **Losing tears the estate down.** A refresh token presented twice is
        either a leak being replayed or a client bug, and there is no way to
        tell which from here. Rotation alone would only spend whichever copy
        arrived - usually the victim's, since the thief is the one racing - so
        the response is to raise `token_version`, invalidating every access and
        refresh token the account holds. Both parties are signed out; the real
        person signs in again, and the thief has nothing left.
        """
        claims = decode_token(
            refresh_token,
            settings=self._settings,
            expected_type=TokenType.REFRESH,
        )

        # **A workspace that refuses is asked before the token is spent**
        # (FEF-24). A suspended workspace, or one the person no longer belongs
        # to, refuses the refresh - and a refusal that had spent the token left
        # the browser holding a spent one, so its next "Check again" was a
        # replay that tore every session of the account down. Asking first is
        # a read: it issues nothing, so the race `spend` closes is untouched -
        # two presentations that pass it still meet at `spend`, and one loses.
        # A token already spent is not answered with the workspace's refusal:
        # that is a replay, and it goes on to `spend`, which detects it.
        workspace = await self._workspace_before_spend(claims, workspace_slug=workspace_slug)

        # Spend first. Everything below this line is reached only by a caller
        # that was the first to present this token.
        first = await self._token_store.spend(
            claims.token_id,
            ttl_seconds=claims.seconds_until_expiry,
        )
        if not first:
            observe_auth_event(event="refresh", outcome="blocked", reason="replay")
            await self._tear_down_after_reuse(claims.subject)
            raise AuthenticationError(INVALID_CREDENTIALS)

        user = await self._users.get_by_id(claims.subject)
        if user is None or user.deleted_at is not None or not user.is_active:
            observe_auth_event(event="refresh", outcome="blocked", reason="account_unavailable")
            raise AuthenticationError(INVALID_CREDENTIALS)

        if claims.token_version != user.token_version:
            # Revocation (ADR-036). A version-stale token is not a replay: it is
            # a token that was valid and has since been invalidated wholesale -
            # by a password change, a sign-out-everywhere, or an earlier
            # teardown. Refusing is enough, and bumping again would punish the
            # holder of a merely old session for something already handled.
            logger.warning(
                "auth.revoked_refresh_token_presented",
                extra={
                    "event": "auth.revoked_refresh_token_presented",
                    "user_id": str(user.id),
                },
            )
            raise AuthenticationError(INVALID_CREDENTIALS)

        if isinstance(workspace, _Unresolved):
            workspace = await self._resolve_workspace(
                user=user, workspace_slug=workspace_slug, tell_withdrawn=True
            )
        # Renewed, not re-proved: the sign-in it descends from keeps its time.
        return self._issue(user=user, workspace=workspace, authenticated_at=claims.authenticated_at)

    async def _workspace_before_spend(
        self, claims: TokenClaims, *, workspace_slug: str | None
    ) -> WorkspaceContext | None | _Unresolved:
        """The refresh's workspace, read before its token is spent, or `_UNRESOLVED`.

        Unresolved when the account cannot refresh at all - the checks after
        `spend` refuse it, exactly as before. A workspace refusal is raised
        here, with the token untouched, unless the token was already spent.

        A reload names no workspace (the browser holds no token yet), so a
        person whose every workspace is suspended used to be handed a session
        with none - which no page can draw. That is refused like the named
        case, `workspace_suspended`; somebody with an active workspace still
        gets it.
        """
        user = await self._users.get_by_id(claims.subject)
        if (
            user is None
            or user.deleted_at is not None
            or not user.is_active
            or claims.token_version != user.token_version
        ):
            return _UNRESOLVED
        try:
            workspace = await self._resolve_workspace(
                user=user, workspace_slug=workspace_slug, tell_withdrawn=True
            )
            # Memberships, none of them in a workspace that may open: a deleted
            # workspace withdraws its memberships (ADR-194), so what remains is
            # suspended.
            if (
                workspace is None
                and workspace_slug is None
                and await self._memberships.list_for_user(user.id)
            ):
                raise PermissionDeniedError(
                    "This workspace is suspended.", error_code="workspace_suspended"
                )
            return workspace
        except (PermissionDeniedError, TenantIsolationError):
            if await self._token_store.is_revoked(claims.token_id):
                # Spent already: a replay, whatever the workspace says.
                return _UNRESOLVED
            raise

    async def _tear_down_after_reuse(self, user_id: uuid.UUID) -> None:
        """End every session this account holds, and record why.

        Committed here rather than left to the request, and that is the whole
        reason this method exists. The caller raises immediately afterwards, and
        an exception rolls the request's transaction back - so a teardown staged
        the ordinary way would be undone by the very refusal it accompanies. The
        revocation has to outlive the failed request, because the failed request
        is what triggered it.

        The increment is a single ``UPDATE ... RETURNING``. Two replays arriving
        together therefore raise the version twice rather than racing to write
        the same number, and neither can leave the account on a version that an
        outstanding token still matches.

        Nothing here touches token material. The audit entry names the account
        and the new version; the token that was replayed is identified nowhere,
        because an audit log is read by people and a log of credentials is a
        second copy of them.
        """
        version = await self._users.bump_token_version(user_id)
        if version is None:
            # No such account. The token was signed by us, so this is a deleted
            # user rather than a forgery - there is nothing left to revoke, and
            # nothing to record it against.
            logger.warning(
                "auth.refresh_token_reused_for_unknown_account",
                extra={"event": "auth.refresh_token_reused_for_unknown_account"},
            )
            return

        # Loaded after the update so the entry carries the address a person
        # reading the trail will recognise, and so the in-memory row does not
        # disagree with the column that was just written.
        user = await self._users.get_by_id(user_id)
        if user is not None:
            await self._session.refresh(user)
        AuditTrail(self._session).record(
            AuditAction.REFRESH_TOKEN_REUSED,
            actor=user,
            # The account did not do this; something holding its credential did.
            # Recorded as a system observation so the trail does not read as an
            # action the person took.
            actor_kind=AuditActorKind.SYSTEM,
            target_type="user",
            target_id=user_id,
            target_label=user.email if user is not None else None,
            meta={"token_version": version},
        )
        await self._session.commit()

        logger.warning(
            "auth.refresh_token_reused",
            extra={
                "event": "auth.refresh_token_reused",
                "user_id": str(user_id),
                "token_version": version,
            },
        )

    async def logout(self, *, refresh_token: str) -> None:
        """Revoke a refresh token.

        Access tokens are left to expire on their own. Logging out twice, or
        with a token that is already unusable, is not an error.
        """
        try:
            claims = decode_token(
                refresh_token,
                settings=self._settings,
                expected_type=TokenType.REFRESH,
            )
        except AuthenticationError:
            return
        await self._token_store.revoke(
            claims.token_id,
            ttl_seconds=claims.seconds_until_expiry,
        )

    async def select_workspace(
        self,
        *,
        user: User,
        workspace_slug: str,
        authenticated_at: datetime | None = None,
    ) -> WorkspaceAccess:
        """Mint an access token for another workspace this user belongs to.

        `authenticated_at` is the current session's: switching proves nothing.

        The refresh token is untouched, so moving between workspaces never
        disturbs the long-lived credential.
        """
        workspace = await self._resolve_workspace(user=user, workspace_slug=workspace_slug)
        if workspace is None:
            raise TenantIsolationError()
        await self._remember_choice(user=user, workspace=workspace)
        return WorkspaceAccess(
            access_token=self._access_token(
                user=user, workspace=workspace, authenticated_at=authenticated_at
            ),
            expires_in=self._settings.access_token_ttl_seconds,
            workspace=workspace,
        )

    async def google_connected(self, *, user: User) -> bool:
        """Whether this account has a Google identity attached (FEB-45).

        One indexed lookup on `(user_id, provider)`. A fact about the caller's
        own account, read for `/auth/me`; nothing of the identity is returned.
        """
        identity = await FederatedIdentityRepository(self._session).get_for_user(
            user_id=user.id, provider=IdentityProvider.GOOGLE
        )
        return identity is not None

    async def list_workspaces(
        self, *, user: User, include_suspended: bool = False
    ) -> list[WorkspaceContext]:
        """Every workspace this user may open, and with `include_suspended` the suspended ones too.

        Two statements whatever the number of workspaces: the memberships, then
        their tenants by id (DB-014). Only active memberships either way; a
        deleted workspace never. `GET /auth/me` passes `include_suspended` so a
        member sees a suspended workspace with its status instead of losing it
        from the list (FEB-07).
        """
        memberships = await self._memberships.list_for_user(user.id)
        tenants = await self._tenants.get_many([membership.tenant_id for membership in memberships])
        return [
            WorkspaceContext(membership=membership, tenant=tenants[membership.tenant_id])
            for membership in memberships
            if membership.tenant_id in tenants
            and (
                tenants[membership.tenant_id].is_active
                or (
                    include_suspended
                    and tenants[membership.tenant_id].status is TenantStatus.SUSPENDED
                    and tenants[membership.tenant_id].deleted_at is None
                )
            )
        ]

    async def _resolve_workspace(
        self,
        *,
        user: User,
        workspace_slug: str | None,
        tell_withdrawn: bool = False,
    ) -> WorkspaceContext | None:
        """Decide which workspace a new session opens.

        `tell_withdrawn` is the refresh's alone (FEB-34): only there is a person
        whose membership of the named workspace was withdrawn told so by its
        code. A sign-in and a switch keep the generic answer they always gave.

        A user with no membership still gets a session: platform staff and
        newly invited people exist before they belong anywhere.
        """
        memberships = await self._memberships.list_for_user(user.id)

        if workspace_slug is None:
            # The workspace this person last chose, while it is still active
            # and their membership still stands (FEB-36, the owner's rule of
            # 2026-11-17). Only active memberships are listed, so a withdrawn
            # one cannot match; `is_active` refuses a suspended or closed one.
            # Anything else falls through to the rule below, unchanged.
            if user.last_workspace_id is not None:
                last = next(
                    (entry for entry in memberships if entry.tenant_id == user.last_workspace_id),
                    None,
                )
                if last is not None:
                    tenant = await self._tenants.get_by_id(last.tenant_id)
                    if tenant is not None and tenant.is_active:
                        return WorkspaceContext(membership=last, tenant=tenant)
            # Oldest membership first: the workspace they started with. Only
            # active memberships are listed, so a withdrawn one is never the
            # workspace a refresh without a slug lands in (MR-03).
            for membership in memberships:
                tenant = await self._tenants.get_by_id(membership.tenant_id)
                if tenant is not None and tenant.is_active:
                    return WorkspaceContext(membership=membership, tenant=tenant)
            return None

        tenant = await self._tenants.get_by_slug(workspace_slug)
        # Named apart from the loop variable above: reusing that name would fix
        # this one's type as non-optional and hide the None the search can give.
        requested = next(
            (entry for entry in memberships if tenant and entry.tenant_id == tenant.id),
            None,
        )
        if tenant is None or requested is None:
            # Somebody whose membership *here* was withdrawn is told so (FEB-34),
            # with the code every workspace route already answers them (FEB-07):
            # they knew the workspace, and "not found" only made a reload look
            # broken. A deleted workspace withdraws every membership and keeps
            # the generic answer - the person was not removed, it is gone. The
            # lookup runs only on this refusal path.
            if (
                tell_withdrawn
                and tenant is not None
                and tenant.deleted_at is None
                and await self._memberships.was_withdrawn(user.id, tenant.id)
            ):
                raise PermissionDeniedError(
                    "You no longer have access to this workspace.",
                    error_code="membership_revoked",
                )
            if not memberships:
                # No membership anywhere, and never one here: a session that
                # names no workspace, as before.
                return None
            # One answer for "no such workspace" and "you are not in it".
            # Distinguishing them would let anyone map which workspaces exist.
            raise TenantIsolationError()
        if not tenant.is_active:
            # Its own code (FEB-06, FE-3): the switcher tells a suspended workspace apart from
            # a role refusal. Only a member reaches this line, so it names nothing new.
            raise PermissionDeniedError(
                "This workspace is suspended.", error_code="workspace_suspended"
            )
        return WorkspaceContext(membership=requested, tenant=tenant)

    async def _remember_choice(self, *, user: User, workspace: WorkspaceContext | None) -> None:
        """Record the workspace this person just chose, if it changed (FEB-36).

        Called only where the person named the workspace - a switch, or a
        sign-in with a slug - never for one chosen for them. One conditional
        UPDATE on the request's session, so a refused request writes nothing
        and an unchanged choice writes nothing at all. Two tabs switching at
        once: the last write wins, which is the last choice made.
        """
        if workspace is None or user.last_workspace_id == workspace.tenant.id:
            return
        await self._session.execute(
            update(User)
            .where(
                User.id == user.id,
                User.last_workspace_id.is_distinct_from(workspace.tenant.id),
            )
            .values(last_workspace_id=workspace.tenant.id)
            .execution_options(synchronize_session=False)
        )
        # The in-memory row follows the column without becoming dirty, so the
        # request's flush does not write it a second time.
        set_committed_value(user, "last_workspace_id", workspace.tenant.id)

    def _access_token(
        self,
        *,
        user: User,
        workspace: WorkspaceContext | None,
        authenticated_at: datetime | None,
    ) -> str:
        """The one place an access token is minted, for every path that mints one.

        Extracted because there used to be two, and they disagreed. `_issue`
        below passed `token_version`; `select_workspace` did not, so switching
        workspace handed back a token with no `ver` claim - and
        `get_current_user` compares that claim against `users.token_version`,
        whose default is 1. `None != 1`, so every request made with a switched
        token was refused as revoked and multi-workspace switching did not work
        at all (ADR-058).

        A second issuance site is a second policy, and a policy that exists
        twice is one that will differ again the next time a claim is added. So
        there is one function, and the ways in which the two callers differ -
        whether a workspace is selected, and whether a refresh token comes with
        it - are arguments to it rather than copies of it.
        """
        token, _ = create_access_token(
            settings=self._settings,
            subject=user.id,
            tenant_id=workspace.tenant.id if workspace else None,
            token_version=user.token_version,
            authenticated_at=authenticated_at,
        )
        return token

    def _issue(
        self,
        *,
        user: User,
        workspace: WorkspaceContext | None,
        authenticated_at: datetime | None,
    ) -> AuthenticatedSession:
        # Last-line invariant shared by password, federated, registration and
        # refresh issuance. Callers check earlier for useful error semantics;
        # this prevents a future issuance path from forgetting lifecycle state.
        if user.deleted_at is not None or not user.is_active:
            raise AuthenticationError(INVALID_CREDENTIALS)
        access_token = self._access_token(
            user=user, workspace=workspace, authenticated_at=authenticated_at
        )
        refresh_token, _ = create_refresh_token(
            settings=self._settings,
            subject=user.id,
            token_version=user.token_version,
            authenticated_at=authenticated_at,
        )
        return AuthenticatedSession(
            user=user,
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=self._settings.access_token_ttl_seconds,
            workspace=workspace,
        )
