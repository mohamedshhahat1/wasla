"""Workspace invitations."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditAction, AuditActorKind
from app.modules.audit.recorder import AuditTrail
from app.modules.identity.access import (
    create_user,
    find_user_by_email,
    find_user_by_email_including_deleted,
    users_by_id,
)
from app.modules.identity.models.user import User
from app.modules.notifications.services.email_outbox import EmailOutbox
from app.modules.notifications.services.email_templates import EmailTemplate
from app.modules.workspaces.models.enums import MembershipStatus, TenantRole
from app.modules.workspaces.models.invitation import TenantInvitation
from app.modules.workspaces.models.membership import Membership
from app.modules.workspaces.models.tenant import Tenant
from app.modules.workspaces.repositories.invitation_repository import (
    InvitationRepository,
    InvitationTokenRepository,
)
from app.modules.workspaces.repositories.membership_repository import MembershipRepository
from app.modules.workspaces.repositories.tenant_repository import TenantRepository
from app.shared.config.settings import Settings, get_settings
from app.shared.exceptions import (
    AuthenticationError,
    ConflictError,
    PermissionDeniedError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import observe_auth_event
from app.shared.security.security import (
    generate_invitation_token,
    hash_invitation_token,
    hash_password,
    validate_password_strength,
)

logger = get_logger(__name__)

INVITATION_TTL_DAYS: Final = 7
# Unknown, spent, revoked and expired invitations all answer this way, so the
# endpoint cannot be used to probe which tokens once existed.
INVALID_INVITATION: Final = "That invitation is not valid."


@dataclass(frozen=True, slots=True)
class AcceptedInvitation:
    """What acceptance produced: an account and its new membership."""

    user: User
    membership: Membership
    tenant: Tenant


class InvitationService:
    """Issuing, revoking and accepting workspace invitations.

    Accepting prepares the account and the membership but mints no session.
    Signing in stays a separate step, so a leaked invitation link cannot by
    itself hand out a live session.

    Invitations and revocation (ADR-038) interact in exactly one place, and it
    is deliberate that there is only one. Revoking a membership leaves any
    invitation alone: there cannot be a pending one for an active member, since
    `issue` refuses that, and an invitation issued *after* a removal is how
    somebody is asked back. Acceptance then reactivates the existing membership
    row rather than adding a second one.

    Delivery goes through the outbox on the caller's session (ADR-042), so an
    invitation and the email announcing it commit together or not at all. This
    service never reaches a provider.
    """

    def __init__(
        self,
        *,
        session: AsyncSession,
        settings: Settings | None = None,
    ) -> None:
        self._session = session
        # Defaulted rather than required so existing construction sites keep
        # working; the request-scoped provider passes the real settings in.
        self._settings = settings if settings is not None else get_settings()
        self._tenants = TenantRepository(session)
        self._tokens = InvitationTokenRepository(session)
        self._outbox = EmailOutbox(session, self._settings)

    async def issue(
        self,
        *,
        tenant_id: uuid.UUID,
        inviter: User,
        inviter_role: TenantRole,
        email: str,
        role: TenantRole,
        locale: str | None = None,
    ) -> tuple[TenantInvitation, str]:
        """Create an invitation, queue its email, and return the one-time token.

        The email is queued on this session rather than sent, so a caller whose
        transaction rolls back later - a seat check, an integrity error - does
        not leave an invitation announced to somebody who cannot accept it.
        """
        if role is TenantRole.TENANT_OWNER and inviter_role is not TenantRole.TENANT_OWNER:
            # Otherwise the boundary between admin and owner is decorative: any
            # administrator could mint themselves a peer with full authority.
            raise PermissionDeniedError("Only a workspace owner can invite another owner.")

        existing = await find_user_by_email(self._session, email)
        if existing is not None:
            memberships = MembershipRepository(self._session, tenant_id=tenant_id)
            if await memberships.get_for_user(existing.id) is not None:
                raise ConflictError(
                    "That person is already a member of this workspace.",
                    error_code="already_member",
                )

        raw_token, token_hash = generate_invitation_token()
        invitations = InvitationRepository(self._session, tenant_id=tenant_id)
        invitation = await invitations.create(
            email=email,
            role=role,
            token_hash=token_hash,
            expires_at=datetime.now(UTC) + timedelta(days=INVITATION_TTL_DAYS),
            invited_by_id=inviter.id,
            locale=locale,
        )
        await self._session.flush()
        # The database stamps the time; read it now, because the answer reports
        # when the invitation was sent (FEB-44) and an expired attribute cannot
        # be loaded lazily under an async session.
        await self._session.refresh(invitation, ["created_at"])

        tenant = await self._tenants.get_by_id(tenant_id)
        # Keyed to the invitation row, so re-issuing against the same row cannot
        # produce a second message however often the request is repeated. The
        # workspace name is read from the tenant row rather than taken from the
        # request, and it is the only caller-influenced value in the template.
        await self._outbox.enqueue(
            template=EmailTemplate.WORKSPACE_INVITATION,
            recipient=invitation.email,
            idempotency_key=f"invitation:{invitation.id}",
            context={
                "workspace_name": tenant.name if tenant is not None else "a workspace",
                "token": raw_token,
            },
            tenant_id=tenant_id,
            user_id=existing.id if existing is not None else None,
            # The inviter's choice, not the invitee's account (LC-03).
            locale=invitation.locale,
        )

        AuditTrail(self._session, tenant_id=tenant_id).record(
            AuditAction.MEMBER_INVITED,
            actor=inviter,
            # Deliberately as a USER even when the inviter holds a platform
            # role: they are acting inside a workspace they belong to, and the
            # log should say so.
            actor_kind=AuditActorKind.USER,
            target_type="invitation",
            target_id=invitation.id,
            target_label=email,
            meta={"role": role.value},
        )

        logger.info(
            "invitation.issued",
            extra={
                "event": "invitation.issued",
                "tenant_id": str(tenant_id),
                "user_id": str(inviter.id),
                "role": role.value,
            },
        )
        return invitation, raw_token

    async def list_pending(self, *, tenant_id: uuid.UUID) -> list[TenantInvitation]:
        invitations = InvitationRepository(self._session, tenant_id=tenant_id)
        return await invitations.list_pending()

    async def senders(self, invitations: list[TenantInvitation]) -> dict[uuid.UUID, User]:
        """Who sent each invitation, in one statement whatever the list's size.

        Keyed by user id. A sender whose account was closed is absent, so the
        tombstone's address is never read back (FEB-44). Membership is not a
        condition: somebody who sent an invitation and later left still sent it.
        """
        ids = {invitation.invited_by_id for invitation in invitations}
        return await users_by_id(self._session, [user_id for user_id in ids if user_id is not None])

    async def revoke(
        self,
        *,
        tenant_id: uuid.UUID,
        invitation_id: uuid.UUID,
        actor: User,
    ) -> TenantInvitation:
        """Withdraw a pending invitation, and record who withdrew it.

        `actor` is required rather than optional. Revocation is an
        administrator's decision about somebody else's access, and an entry
        that could not say whose decision it was would answer none of the
        questions the trail is read for.
        """
        invitations = InvitationRepository(self._session, tenant_id=tenant_id)
        # Preserve tenant-resource non-disclosure: a missing invitation and an
        # invitation owned by another workspace both answer 404.  The
        # conditional UPDATE below remains the concurrency control; this read
        # only distinguishes absence from a same-tenant state conflict.
        await invitations.require_by_id(invitation_id)
        invitation = await invitations.revoke_pending(invitation_id)
        if invitation is None:
            raise ConflictError(
                "That invitation is no longer pending.", error_code="invitation_not_pending"
            )
        await self._session.flush()

        # Written only here, past the conditional UPDATE that actually changed
        # the row. An invitation that does not exist, belongs to another
        # workspace, or had already been accepted or revoked leaves this method
        # by an exception above, so the trail cannot report a revocation that
        # did not happen. The token is never recorded - only which invitation,
        # to which address, at what role.
        AuditTrail(self._session, tenant_id=tenant_id).record(
            AuditAction.INVITATION_REVOKED,
            actor=actor,
            # As a member of this workspace even if they hold a platform role:
            # they are acting inside a workspace they belong to, the same
            # reading `issue` takes.
            actor_kind=AuditActorKind.USER,
            target_type="invitation",
            target_id=invitation.id,
            target_label=invitation.email,
            meta={"role": invitation.role.value},
        )
        # Deliberately no email. Revoking an invitation the person may never
        # have seen, to a workspace they were never in, would be telling a
        # stranger they had been un-invited - and if the outbox row is still
        # pending, revocation does not unsend it: the token it carries is dead
        # either way, which is what makes an undelivered revocation harmless.
        logger.info(
            "invitation.revoked",
            extra={
                "event": "invitation.revoked",
                "tenant_id": str(tenant_id),
            },
        )
        return invitation

    async def accept(
        self,
        *,
        raw_token: str,
        password: str | None = None,
        full_name: str | None = None,
    ) -> AcceptedInvitation:
        """Turn a valid invitation into a membership.

        The lookup is by hash, so a stolen database yields no usable
        invitation.
        """
        token_hash = hash_invitation_token(raw_token)
        invitation = await self._tokens.get_by_token_hash(token_hash)
        now = datetime.now(UTC)
        if invitation is None or not invitation.is_open(now=now):
            observe_auth_event(
                event="invitation_accept",
                outcome="failure",
                reason="invalid_or_replayed",
            )
            raise AuthenticationError(INVALID_INVITATION)

        tenant = await self._tenants.get_by_id(invitation.tenant_id)
        if tenant is None or not tenant.is_active:
            raise PermissionDeniedError("That workspace is not available.")

        # Read tombstones explicitly so an invitation can never create a new
        # identity over a deleted account's retained email.
        user = await find_user_by_email_including_deleted(self._session, invitation.email)
        if user is not None and user.deleted_at is not None:
            observe_auth_event(
                event="invitation_accept",
                outcome="blocked",
                reason="account_deleted",
            )
            raise AuthenticationError(INVALID_INVITATION)

        if user is None and password is None:
            raise ValidationError("A password is required to create the account.")
        if user is None:
            validate_password_strength(password or "")

        # Claim after all non-mutating validation and before any identity or
        # membership write. Exactly one concurrent caller proceeds beyond it.
        invitation = await self._tokens.claim(token_hash=token_hash, now=now)
        if invitation is None:
            observe_auth_event(
                event="invitation_accept",
                outcome="failure",
                reason="lost_claim",
            )
            raise AuthenticationError(INVALID_INVITATION)

        if user is None:
            # The only branch that may set a password, because it is the only
            # branch that creates the account it sets one on.
            user = await create_user(
                self._session,
                email=invitation.email,
                full_name=full_name,
                hashed_password=hash_password(password or ""),
            )
            await self._session.flush()
        else:
            # The account already existed, so this invitation does not own it.
            #
            # A supplied password is ignored rather than refused, and neither
            # the password nor any other global-account state is touched. What
            # an invitation grants is a membership; it is a workspace's
            # statement about somebody, not a claim on their identity.
            #
            # This replaces a branch that set a password whenever the account
            # had none, on the reasoning that passwordlessness meant "created
            # by an earlier invitation that was never completed". Google
            # sign-in made that inference false: `GoogleAuthService._enrol`
            # creates accounts with `hashed_password=None` on purpose, so the
            # branch had become a way for anyone who could issue an invitation
            # to write a password onto a stranger's Google-only account and
            # then sign in as them (ADR-057). The argument is ignored rather
            # than rejected for the reason every other answer on this endpoint
            # is uniform: a distinct error would tell whoever holds the token
            # whether that address already has an account.
            #
            # Somebody who signed up with Google and wants a password now has a
            # route of their own - `POST /auth/password/set`, which proves
            # control with a session rather than with an invitation.
            if password is not None:
                logger.info(
                    "invitation.password_ignored_for_existing_account",
                    extra={
                        "event": "invitation.password_ignored_for_existing_account",
                        "tenant_id": str(invitation.tenant_id),
                        "user_id": str(user.id),
                    },
                )

        memberships = MembershipRepository(self._session, tenant_id=invitation.tenant_id)
        # Deliberately the read that sees revoked rows. Somebody removed from a
        # workspace and invited back has a membership already, and the unique
        # constraint on `(user_id, tenant_id)` means a second one cannot be
        # inserted - so an invitation that ignored the old row would fail at
        # flush with an integrity error instead of readmitting them (ADR-038).
        membership = await memberships.get_any_for_user(user.id)
        if membership is None:
            membership = await memberships.add_member(user_id=user.id, role=invitation.role)
        elif not membership.is_active:
            # Readmission. The invitation's role wins over the one they held
            # before: whoever issued it decided what they are coming back as.
            membership.status = MembershipStatus.ACTIVE
            membership.role = invitation.role
            membership.revoked_at = None
            membership.revoked_by_id = None

        await self._session.flush()

        # The security-relevant event, and the one the trail was missing:
        # `member_invited` said somebody was asked, and nothing said anybody
        # arrived. Written past the claim and past the membership write, so a
        # caller that lost the race for the token or was refused earlier leaves
        # no row.
        #
        # The raw token is never recorded. It is a live credential until the
        # claim above spends it, and an audit entry is read by people and kept
        # for years - so what goes in is which invitation, which address, which
        # account and what they came in as.
        AuditTrail(self._session, tenant_id=invitation.tenant_id).record(
            AuditAction.INVITATION_ACCEPTED,
            actor=user,
            actor_kind=AuditActorKind.USER,
            target_type="invitation",
            target_id=invitation.id,
            target_label=invitation.email,
            meta={"role": membership.role.value, "user_id": str(user.id)},
        )

        logger.info(
            "invitation.accepted",
            extra={
                "event": "invitation.accepted",
                "tenant_id": str(invitation.tenant_id),
                "user_id": str(user.id),
            },
        )
        observe_auth_event(event="invitation_accept", outcome="success", reason="claimed")
        return AcceptedInvitation(user=user, membership=membership, tenant=tenant)
