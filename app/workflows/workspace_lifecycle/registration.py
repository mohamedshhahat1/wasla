"""Opening an account together with its first workspace.

An account, a workspace, an owner, a subscription and the first verification
code, in one transaction. Five modules' rows, so it is a workflow and not a
method of `AuthService`, which signs in the account this leaves behind.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Final

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.services.subscription_service import bootstrap_default_subscription
from app.modules.follow_ups.services.follow_up_settings_service import default_settings_row
from app.modules.identity.models.user import User
from app.modules.identity.services.account_service import AccountService
from app.modules.identity.services.auth_service import (
    AuthenticatedSession,
    AuthService,
    WorkspaceContext,
)
from app.modules.identity.services.email_verification_service import EmailVerificationService
from app.modules.workspaces.services.workspace_service import WorkspaceService
from app.shared.config.settings import Settings
from app.shared.exceptions import ConflictError, ValidationError
from app.shared.observability.logging import get_logger
from app.shared.security.security import validate_password_strength
from app.shared.text.timezones import validated as validated_timezone

logger = get_logger(__name__)

USER_EMAIL_CONSTRAINT: Final = "uq_users_email"
TENANT_SLUG_CONSTRAINT: Final = "uq_tenants_slug"


class EmailAlreadyRegisteredError(ConflictError):
    """Internal distinction used to keep the public signup answer generic."""

    message = "An account with that email address already exists."


class Registration:
    """Create an account, its workspace and everything a new customer starts with.

    Owns no transaction. The request-scoped session commits when the request
    succeeds, so a half-finished registration cannot be left behind.
    """

    def __init__(self, *, session: AsyncSession, settings: Settings, auth: AuthService) -> None:
        self._session = session
        self._settings = settings
        self._auth = auth
        self._accounts = AccountService(session, settings=settings)
        self._workspaces = WorkspaceService(session, settings=settings)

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
        user = await self._accounts.open(
            email=email, password=password, full_name=full_name, locale=locale
        )
        opened = await self._workspaces.open(
            owner=user, name=workspace_name, slug=workspace_slug, timezone=timezone
        )
        tenant, membership = opened.tenant, opened.membership
        # The owner's follow-up card opens on, WhatsApp, one reminder after
        # five minutes (FUS-01).
        self._session.add(default_settings_row(tenant.id))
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
        return self._auth.issue(user=user, workspace=workspace, authenticated_at=datetime.now(UTC))

    async def _start_subscription(self, *, tenant_id: uuid.UUID) -> None:
        """Put the new workspace on the default plan, if there is one.

        The policy itself lives in `bootstrap_default_subscription`, shared with
        `WorkspaceLifecycle.create`: both create a workspace, and a workspace
        created through one must not arrive on a different plan from one created
        through the other.
        """
        await bootstrap_default_subscription(
            self._session,
            tenant_id=tenant_id,
            settings=self._settings,
        )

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
