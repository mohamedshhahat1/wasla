"""Closing an account for good, and what that does to the workspaces it was in.

Two routes to one tombstone: the holder's own (`delete_self`) and the platform's
(`delete`). Both withdraw every membership, release the open work the person
held in each workspace, and leave an identity nobody can sign in to again. That
reaches past the account into workspaces, conversations, leads and follow-ups,
which is why it is a workflow and not a method of `AccountService`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditAction, AuditActorKind
from app.modules.audit.recorder import AuditTrail
from app.modules.identity.models.enums import PlatformRole
from app.modules.identity.models.user import User
from app.modules.identity.services.account_service import AccountService
from app.modules.identity.services.platform_authority import (
    require_platform_authority_over,
    require_surviving_platform_owner,
)
from app.modules.identity.sessions.reauth import ReauthProofStore, ReauthPurpose
from app.modules.notifications.services.email_templates import EmailTemplate
from app.modules.workspaces.models.enums import MembershipStatus, TenantStatus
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
    DependencyUnavailableError,
    NotFoundError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import observe_lifecycle_event
from app.shared.security.security import verify_password
from app.workflows.workspace_lifecycle.member_departure import release_departing_member

logger = get_logger(__name__)

# Stable machine-readable codes for the two refusals a client has to act on
# rather than merely display. Both are 409: the request was well-formed and the
# caller was allowed to make it, and the state of the account is what refused.
# Why a workspace was suspended without anybody asking for it. Written into
# the audit entry's metadata rather than into a second tenant status: the
# state *is* suspension, and a parallel "orphaned" status would be a second
# thing every status check had to learn about for no behavioural difference.
LAST_OWNER_REMOVED_BY_PLATFORM = "last_owner_removed_by_platform"
ACCOUNT_OWNS_WORKSPACES = "account_owns_workspaces"
# No usable proof was supplied. Replaces the old `password_required`, which
# named the wrong thing once Google re-authentication became an alternative:
# an account with no password is not missing a password, it is missing a
# demonstration, and there are now two ways to give one.
REAUTHENTICATION_REQUIRED = "reauthentication_required"


class AccountClosure:
    """Tombstone an account, at its holder's request or the platform's.

    Owns no transaction, for `AccountService`'s reason: the closure, its audit
    entry and its notice commit together or not at all.
    """

    def __init__(
        self,
        session: AsyncSession,
        *,
        settings: Settings,
        reauth: ReauthProofStore | None = None,
    ) -> None:
        self._session = session
        self._accounts = AccountService(session, settings=settings)
        # No tenant: these are platform-level acts on a global identity.
        self._audit = AuditTrail(session)
        # Optional because `delete` needs none. `delete_self` refuses rather
        # than proceeding without one - a route that forgot to wire the store
        # must not turn into a route that skips the proof.
        self._reauth_store = reauth

    @property
    def _reauth(self) -> ReauthProofStore:
        """The proof store, or a refusal.

        Fails closed on purpose. A `None` store means the route did not wire
        one, and the safe reading of "I cannot check this proof" is "this proof
        is not accepted" - never "no proof was needed".
        """
        if self._reauth_store is None:  # pragma: no cover - a wiring defect
            raise DependencyUnavailableError(
                "Re-authentication is temporarily unavailable.",
                details={"dependency": "redis"},
            )
        return self._reauth_store

    async def delete(self, *, user_id: uuid.UUID, actor: User) -> User:
        """Create an irreversible authentication tombstone for an account.

        Platform lifecycle tooling, not self-service deletion. The lifecycle
        fields change in one statement so deletion cannot leave an active
        account or preserve credentials minted before the tombstone.

        **It does not refuse for owned workspaces, and `delete_self` does.**
        That asymmetry is the point rather than an inconsistency. Self-deletion
        is somebody tidying up, and there is always a way for them to hand a
        workspace over first, so refusing costs them one extra step and saves a
        workspace. This route is how an abusive or compromised account is shut
        down *now*, and a refusal here would mean the one account most worth
        removing is the one that cannot be removed - an attacker would only have
        to own a workspace to become undeletable.

        So the consequence is made visible instead of being prevented: any
        workspace left with no active owner is named in the audit entry and
        logged at warning, and docs/RUNBOOK.md tells an operator to check for
        them and promote somebody. An orphaned workspace that nobody knows about
        is the failure worth avoiding; an orphaned workspace on a checklist is a
        chore.

        Memberships are withdrawn here exactly as `delete_self` withdraws them.
        Leaving them active would make a deleted person a ghost on every roster
        they were on - unable to act, because authentication refuses them first,
        but visible to colleagues as somebody who still has access.

        **Two platform guards run before any of that**, and they are enforced
        here rather than only on the route. A route dependency protects the one
        caller wired to it; this method is a service, and the next caller - a
        second route, a worker, an operator command - inherits nothing. The
        route guard and this one are not redundancy for its own sake: they
        answer to different things going wrong.
        """
        if user_id == actor.id:
            raise ValidationError("An administrator cannot delete their own account.")

        target = await self._accounts.require(user_id)
        # AUTHZ-01: an admin may not tombstone an owner. Before the target is
        # read at all, because the whole defect was acting on a target whose
        # own standing was never looked at.
        require_platform_authority_over(actor=actor, target=target)
        if target.platform_role is PlatformRole.PLATFORM_OWNER:
            # AUTHZ-02: and no owner, however senior the caller, may be the last
            # one. Takes the advisory lock, so the count and the `UPDATE` below
            # are one critical section and a simultaneous deletion of the other
            # owner cannot slip between them.
            await require_surviving_platform_owner(self._session, target=user_id)

        # Read before the `UPDATE` clears it; the audit entry is where this
        # fact survives.
        previous_platform_role = target.platform_role

        statement = (
            update(User)
            .where(User.id == user_id, User.deleted_at.is_(None))
            .values(
                deleted_at=datetime.now(UTC),
                is_active=False,
                token_version=User.token_version + 1,
                # A tombstone holds no authority, so it should not be recorded
                # as holding a role (§7 of the remediation brief). The history
                # is not lost - the role it held goes into the audit entry
                # below, which is where a question about who used to have
                # authority belongs. Every query here filters on lifecycle
                # anyway, so this is the second lock on the same door: it makes
                # the *data* true rather than only the readers careful, and it
                # keeps tombstones written before this change readable.
                platform_role=None,
            )
            .returning(User)
        )
        result = await self._session.execute(
            statement,
            execution_options={"synchronize_session": False},
        )
        user = result.scalar_one_or_none()
        if user is None:
            raise NotFoundError("No account matches that identifier.")

        orphaned = await self._withdraw_memberships(user, actor=actor)

        # `USER_DELETED`, not `USER_DISABLED` with a flag in the metadata. The
        # old spelling was chosen to avoid a migration and cost more than it
        # saved: an irreversible tombstone filed under the reversible action is
        # invisible to anybody filtering the trail for account destruction, and
        # `USER_ENABLED` reads as its undo when nothing can undo it. The label
        # arrives with migration 0049, alongside the four this endpoint needed
        # all along.
        self._audit.record(
            AuditAction.USER_DELETED,
            actor=actor,
            actor_kind=AuditActorKind.PLATFORM_STAFF,
            target_type="user",
            target_id=user.id,
            target_label=user.email,
            meta={
                "token_version": user.token_version,
                "self_service": False,
                # Named rather than counted: an operator reading this entry has
                # to go and fix them, and a number tells them nothing about
                # where to look. Empty in the ordinary case.
                "orphaned_workspaces": orphaned,
                # Null for almost every deletion, and the reason it is recorded
                # at all is the deletions where it is not: the tombstone no
                # longer says that this account once held authority over the
                # whole platform, so the trail has to.
                "previous_platform_role": (
                    previous_platform_role.value if previous_platform_role else None
                ),
            },
        )
        if orphaned:
            # Warning, not info. This is the one outcome of the request that
            # needs somebody to do something afterwards.
            logger.warning(
                "account.deleted_orphaned_workspaces",
                extra={
                    "event": "account.deleted_orphaned_workspaces",
                    "user_id": str(user.id),
                    "actor_id": str(actor.id),
                    "workspaces": orphaned,
                },
            )
        logger.info(
            "account.deleted",
            extra={
                "event": "account.deleted",
                "user_id": str(user.id),
                "actor_id": str(actor.id),
            },
        )
        return user

    async def delete_self(
        self,
        *,
        user: User,
        current_password: str | None = None,
        reauthentication_token: str | None = None,
    ) -> User:
        """Close the caller's own account, irreversibly.

        **Only ever the caller.** The signature takes the authenticated `User`
        and there is no argument that could be somebody else's id, which is the
        difference between this and :meth:`delete`. A route that accepted a
        target would be a global user-deletion endpoint available to every
        signed-in person, whatever guard was written in front of it today.

        **Something beyond the session must be proved, and either proof will
        do.** A session is not enough: a stolen access token is a session, and
        this is the one action that cannot be undone. Two things count.

        *The current password*, for an account that has one. Verified the same
        way a login is, and refused the same way.

        *A Google re-authentication proof*, for an account with a linked Google
        identity. The person went back through Google, the callback checked the
        returned `sub` against the identity already on this account, and what
        it left behind is a short-lived single-use token this method spends
        (`app/modules/identity/sessions/reauth.py`). It was previously the case that a Google-only
        account had to set a password before it could leave, which was secure
        and a poor thing to ask of somebody on their way out; this is the
        answer that does not require acquiring a credential to discard one.

        **Either, not both.** Requiring both from an account that has both would
        be step-up MFA - a product decision nobody has made - and would mean the
        more securely configured account is the harder one to close.

        What is deliberately *not* accepted is "recent authentication" on its
        own. An access token is at most fifteen minutes old by construction, so
        requiring recency of one asserts something already true, and a refresh
        token mints fresh ones for a fortnight without anybody proving anything.

        **Owned workspaces are resolved first, not orphaned.** The caller is
        refused while they are the last active owner of any live workspace, with
        the list attached so a client can offer the two ways out: transfer
        ownership, or delete the workspace. Silently deleting the account would
        leave those workspaces with no one able to invite an owner, change a
        plan or close them - unrecoverable from inside, for people who had no
        part in the decision.

        **What it does not touch.** Other people's accounts, obviously; but also
        this person's audit trail, the messages they sent, the leads they
        recorded and the invoices their workspaces owe. Every one of those
        foreign keys is `SET NULL`, so history keeps its shape and stops naming
        them. `audit_logs.actor_label` holds the address as a copy, so the trail
        stays readable afterwards - which is the entire reason it is a copy.
        """
        await self._require_deletion_proof(
            user=user,
            current_password=current_password,
            reauthentication_token=reauthentication_token,
        )

        owned = await self._sole_ownerships(user)
        if owned:
            observe_lifecycle_event(operation="account_delete", outcome="conflict")
            raise ConflictError(
                "Transfer or delete the workspaces this account owns before closing it.",
                error_code=ACCOUNT_OWNS_WORKSPACES,
                # Only workspaces this caller is in. Nothing here discloses a
                # tenant they have no membership of.
                details={
                    "workspaces": [
                        {"id": str(tenant.id), "name": tenant.name, "slug": tenant.slug}
                        for tenant in owned
                    ]
                },
            )

        return await self._tombstone(user)

    async def _require_deletion_proof(
        self,
        *,
        user: User,
        current_password: str | None,
        reauthentication_token: str | None,
    ) -> None:
        """Establish that the caller is the account holder, or refuse.

        The proof is checked **before** the owned-workspace scan, and the order
        matters: that scan discloses which workspaces the account owns, and a
        caller who has not proved themselves is not entitled to that answer
        merely by being refused afterwards.

        The re-authentication proof is tried first when one is supplied, because
        it is the one an account may hold *instead of* a password. It is spent
        atomically - single use is a property of the `GETDEL` pipeline in the
        store, not of anything here - and then checked against this user and
        this purpose. A proof issued to somebody else, or for some other
        purpose, is refused after being consumed, which is the right way round:
        presenting a proof spends it whether or not it was yours.
        """
        if reauthentication_token is not None:
            proof = await self._reauth.spend(token=reauthentication_token)
            if (
                proof is None
                or proof.user_id != user.id
                or proof.purpose is not ReauthPurpose.DELETE_ACCOUNT
            ):
                # One answer for expired, replayed, forged, another account's,
                # and issued for something else. They are indistinguishable to
                # somebody guessing, and telling them apart helps only them.
                observe_lifecycle_event(operation="account_delete", outcome="conflict")
                logger.warning(
                    "account.reauthentication_refused",
                    extra={
                        "event": "account.reauthentication_refused",
                        "user_id": str(user.id),
                    },
                )
                raise AuthenticationError("Re-authentication is required to close this account.")
            return

        if current_password is None:
            raise ConflictError(
                "Confirm your password, or re-authenticate with Google, to close this account.",
                error_code=REAUTHENTICATION_REQUIRED,
            )

        if user.hashed_password is None:
            # No password to prove and none offered. Named as the thing to go
            # and do rather than as the thing that is absent.
            raise ConflictError(
                "Re-authenticate with Google to close this account.",
                error_code=REAUTHENTICATION_REQUIRED,
            )

        if not verify_password(password=current_password, password_hash=user.hashed_password):
            # The same shape as a failed login, and for the same reason: the
            # caller holding a session but not the password is precisely the
            # caller this is defending against.
            observe_lifecycle_event(operation="account_delete", outcome="conflict")
            raise AuthenticationError(
                "The current password is incorrect.", error_code="current_password_invalid"
            )

    async def _sole_ownerships(self, user: User) -> list[Tenant]:
        """Live workspaces this account is the last active owner of.

        Read under each workspace's own lock, because the answer is about to be
        acted on: an owner leaving concurrently would otherwise let both of them
        pass a check that was true when each looked and false by the time either
        finished. Taking the locks here also holds them for the rest of the
        request, so nothing can remove the *other* owner between this check and
        the tombstone below.

        Locks are taken in a stable order - by tenant id - so two accounts being
        closed at once queue rather than deadlocking on the workspaces they
        share.
        """
        tenants = UserMembershipRepository(self._session)
        owned = await tenants.list_owned_live_workspaces(user.id)
        stranded: list[Tenant] = []
        for _, tenant in sorted(owned, key=lambda row: row[1].id):
            locked = await TenantRepository(self._session).lock(tenant.id)
            if locked is None or locked.deleted_at is not None:
                continue
            owners = await MembershipRepository(
                self._session, tenant_id=tenant.id
            ).list_active_owners()
            if len(owners) <= 1:
                stranded.append(locked)
        return stranded

    async def _withdraw_memberships(self, user: User, *, actor: User) -> list[str]:
        """Revoke every membership, suspending any workspace left ownerless.

        Shared by both deletion paths so they cannot drift: an account closed by
        its owner and one closed by staff must leave the same shape behind.

        **Suspension is what keeps an invalid state from existing.**
        `delete_self` refuses while the caller is somebody's last owner, so on
        that path this loop finds nothing; `delete` deliberately does *not*
        refuse, because an abusive or compromised account must not become
        undeletable by owning a workspace. That leaves the platform path able to
        remove the last owner, and an ACTIVE workspace with zero owners is
        unadministrable - nobody can invite an owner, change the plan or close
        it, since all three are owner-only. So the workspace is suspended
        instead, which stops service, is audited with a reason, and is undone by
        `WorkspaceService.repair_ownership` once somebody is put back in charge.
        A workspace that was already suspended is left as it is.

        The ownership check runs *before* the revocation for each workspace,
        under that workspace's own lock, because afterwards the answer is always
        "no owners" and would be useless. The lock is held until this request
        commits, so a transfer racing this either lands first and is counted, or
        waits and finds the workspace suspended. Locks are taken in tenant-id
        order so two deletions touching the same workspaces queue rather than
        deadlock.
        """
        memberships = UserMembershipRepository(self._session)
        owned = await memberships.list_owned_live_workspaces(user.id)
        moment = datetime.now(UTC)
        orphaned: list[str] = []

        for _, tenant in sorted(owned, key=lambda row: row[1].id):
            locked = await TenantRepository(self._session).lock(tenant.id)
            if locked is None or locked.deleted_at is not None:
                continue
            owners = await MembershipRepository(
                self._session, tenant_id=tenant.id
            ).list_active_owners()
            # Under the lock, and the lock is held until this request commits -
            # so a concurrent transfer or invitation either lands before this
            # count and is seen by it, or waits and sees the suspension.
            if any(owner.user_id != user.id for owner in owners):
                continue

            orphaned.append(locked.slug)
            if locked.status is TenantStatus.ACTIVE:
                # An ACTIVE workspace with no owner is not a state the product
                # has any answer for: nobody can invite an owner, change the
                # plan, or close it, and every one of those is an owner-only
                # operation by design. Suspending it is not a punishment of the
                # colleagues still in it - it is refusing to serve a workspace
                # that has become unadministrable, and it is reversible the
                # moment ownership is repaired.
                locked.status = TenantStatus.SUSPENDED
                AuditTrail(self._session, tenant_id=locked.id).record(
                    AuditAction.WORKSPACE_SUSPENDED,
                    actor=actor,
                    actor_kind=AuditActorKind.PLATFORM_STAFF,
                    target_type="tenant",
                    target_id=locked.id,
                    target_label=locked.slug,
                    meta={"reason": LAST_OWNER_REMOVED_BY_PLATFORM},
                )
                observe_lifecycle_event(
                    operation="workspace_orphan_suspend",
                    outcome="success",
                )

        withdrawn: list[uuid.UUID] = []
        for membership in await memberships.list_all_for_user(user.id):
            if membership.status is MembershipStatus.ACTIVE:
                membership.status = MembershipStatus.REVOKED
                membership.revoked_at = moment
                membership.revoked_by_id = user.id
                withdrawn.append(membership.tenant_id)
        await self._session.flush()
        # A closed account leaves every workspace it was in, and its open work
        # is released exactly as a removal releases it (PD-CRM-2, PD-CRM-8).
        # After the flush, so each membership row is already locked against a
        # concurrent assignment to this person.
        for tenant_id in sorted(withdrawn):
            await release_departing_member(
                self._session,
                tenant_id=tenant_id,
                user_id=user.id,
                actor=actor,
            )
        return orphaned

    async def _tombstone(self, user: User) -> User:
        """Withdraw every membership, then make the identity unusable for ever.

        The order matters. Memberships go first so that a request already in
        flight for one of those workspaces cannot find an active membership
        after the account is gone, and the version bump goes last so that no
        window exists in which the account is deleted but its tokens still
        verify.

        Revoked rather than deleted, matching ADR-038: the rows keep the answer
        to "when did they leave, and why does the roster show them", and the
        unique constraint on `(user_id, tenant_id)` means a deleted row would
        make a future re-invitation indistinguishable from a first one.
        """
        # `_sole_ownerships` has already refused if any of these would be left
        # ownerless, so the list this returns is empty on this path by
        # construction - the shared helper is used for the withdrawal, not for
        # the check. `revoked_by_id` is the person themselves: nobody threw them
        # out.
        await self._withdraw_memberships(user, actor=user)

        user.deleted_at = datetime.now(UTC)
        user.is_active = False
        version = self._accounts.bump(user)
        await self._session.flush()

        self._audit.record(
            AuditAction.USER_DELETED,
            actor=user,
            actor_kind=AuditActorKind.USER,
            target_type="user",
            target_id=user.id,
            target_label=user.email,
            meta={"token_version": version, "self_service": True},
        )
        # The last message this address will get from us, and the one that
        # matters most: if the person reading it did not do this, somebody who
        # had their password just closed their account.
        await self._accounts.notify(user, EmailTemplate.ACCOUNT_DELETED, version=version)
        observe_lifecycle_event(operation="account_delete", outcome="success")
        logger.info(
            "account.self_deleted",
            extra={"event": "account.self_deleted", "user_id": str(user.id)},
        )
        return user
