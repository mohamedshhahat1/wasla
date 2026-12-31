"""A workspace's own rows: who owns it, what it is called, and its lock.

What reaches past them - a plan, campaigns, follow-ups, money - is
`app.workflows.workspace_lifecycle`. Both turn on the same invariant: **an
active workspace always has at least one active owner.**
A workspace with no owner cannot invite one, cannot change its own plan and
cannot be deleted by anybody who is in it; it is unrecoverable from the inside,
and the person who caused it never meant to.

The invariant is not enforceable by a constraint. It is a property of a *set* of
membership rows, and PostgreSQL has no way to say "at least one row in this
group satisfies a predicate" without a trigger or a materialised counter. So it
is enforced the other way round: every operation that could break it takes the
tenant row under ``FOR UPDATE`` first, and reads the owner set inside that lock
(``TenantRepository.lock`` argues the choice of row). Two owners leaving at the
same instant queue instead of racing, and the second one sees the state the
first one left rather than the state they both started from.

Three separations are load-bearing, and each one exists because collapsing it
would hand somebody authority they should not have.

**Removing a member is not deleting an account.** A membership is what one
workspace says about a person; an account is that person. A workspace
administrator can withdraw the first and can never touch the second - which is
`MembershipService`'s job, not this module's, and the reason those two live
apart.

**Deleting a workspace is not deleting its members.** The tombstone here reaches
the tenant and its memberships and nothing else. Everybody who was in it keeps
their account, their other workspaces and their sessions; a colleague at a
company that closed does not lose the login they use at a different one.

**Suspending is not deleting.** Suspension is the platform stopping service and
is reversible by the platform; deletion is the customer ending the relationship
and is not reversible at all. They are different states, different authorities
and different audit actions, and `TenantStatus.SUSPENDED` existing while nothing
could write it is what made that worth saying out loud.

What deletion does *not* do is erase data, and that is a decision rather than an
omission - see :meth:`WorkspaceLifecycle.delete`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditAction, AuditActorKind
from app.modules.audit.recorder import AuditTrail
from app.modules.campaigns.reactions import release_quiet_waits
from app.modules.follow_ups.reactions import release_follow_up_quiet_waits
from app.modules.identity.models.user import User
from app.modules.identity.repositories.user_repository import UserRepository
from app.modules.workspaces.models.enums import MembershipStatus, TenantRole
from app.modules.workspaces.models.membership import Membership
from app.modules.workspaces.models.tenant import Tenant
from app.modules.workspaces.repositories.membership_repository import (
    MembershipRepository,
    UserMembershipRepository,
)
from app.modules.workspaces.repositories.tenant_repository import TenantRepository, normalise_slug
from app.shared.config.settings import Settings, get_settings
from app.shared.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import observe_lifecycle_event
from app.shared.text.timezones import validated as validated_timezone

logger = get_logger(__name__)


# Stable machine-readable codes for the lifecycle conflicts a client has to be
# able to act on. Every one of them is a 409: the request was well-formed and
# the caller was allowed to make it, and the state of the workspace is what
# refused. A client shows a different screen for each, which is why they are
# codes and not a shared "conflict".
LAST_WORKSPACE_OWNER = "last_workspace_owner"
OWNERSHIP_TRANSFER_INVALID = "ownership_transfer_invalid"
WORKSPACE_DELETED = "workspace_deleted"
WORKSPACE_HAS_OWNER = "workspace_has_owner"
WORKSPACE_OWNER_REQUIRED = "workspace_owner_required"


@dataclass(frozen=True, slots=True)
class WorkspaceCreation:
    """A new workspace and the ownership its creator was given."""

    tenant: Tenant
    membership: Membership


@dataclass(frozen=True, slots=True)
class OwnershipTransfer:
    """Both sides of a transfer, after it has happened."""

    tenant: Tenant
    previous_owner: Membership
    new_owner: Membership


class WorkspaceService:
    """Open, update, transfer and repair workspaces.

    Deliberately **not** tenant-scoped at construction, unlike
    `MembershipService`. Two of these operations are platform actions on an
    arbitrary workspace and one creates the workspace it acts on, so there is no
    tenant to bind at construction time for at least half the surface.

    That puts the burden on the routes, and it is a burden they already carry:
    every tenant id reaching this service comes from an `ActiveWorkspace`, which
    is resolved from the signed token's `tid` and re-checked against a live
    membership on every request, or from a `PlatformStaffDep`, whose authority
    is deliberately not scoped to a workspace. **No method here takes a tenant
    id from a request body**, and none should be given one.

    Owns no transaction. The request-scoped session commits when the request
    succeeds, which matters here more than usual: an audit entry describing a
    transfer that rolled back is a record of something that did not happen.
    """

    def __init__(self, session: AsyncSession, *, settings: Settings | None = None) -> None:
        self._session = session
        self._settings = settings if settings is not None else get_settings()
        self._tenants = TenantRepository(session)
        self._users = UserRepository(session)
        self._memberships = UserMembershipRepository(session)

    # ------------------------------------------------------------- creation

    async def open(self, *, owner: User, name: str, slug: str, timezone: str) -> WorkspaceCreation:
        """The workspace's own rows: the tenant and its owner's membership.

        Two rows or none, in the caller's savepoint. What else a new workspace
        starts with - a plan, follow-up settings - is
        `app.workflows.workspace_lifecycle`'s to add.
        """
        tenant = await self._tenants.create(name=name, slug=slug, timezone=timezone)
        # Identifiers are assigned on flush, and the membership needs both.
        await self._session.flush()
        memberships = MembershipRepository(self._session, tenant_id=tenant.id)
        membership = await memberships.add_member(user_id=owner.id, role=TenantRole.TENANT_OWNER)
        await self._session.flush()
        return WorkspaceCreation(tenant=tenant, membership=membership)

    # --------------------------------------------------------------- update

    async def update(
        self,
        *,
        tenant: Tenant,
        actor: User,
        actor_role: TenantRole,
        name: str | None = None,
        slug: str | None = None,
        automation_disclosure: dict[str, str] | None = None,
        timezone: str | None = None,
    ) -> Tenant:
        """Change a workspace's name, disclosure wording and time zone - and, for an owner, address.

        The two fields are split by authority rather than lumped together, and
        the split is the point. A name is a label: an administrator renaming the
        workspace inconveniences nobody and is not audited. A **slug is an
        identifier** - it is what invitation links, saved bookmarks and support
        tickets name - so changing it silently redirects every one of those and
        frees the old address for somebody else to take. That is an owner's
        decision, and it is recorded.

        **The time zone** (TZ-01) is an owner's or an administrator's, and is
        recorded too - the old and the new name only. It moves where quiet
        hours fall from the next batch on; it never moves a scheduled
        campaign's `scheduled_at`, which is an absolute instant.
        """
        if actor_role not in (TenantRole.TENANT_OWNER, TenantRole.TENANT_ADMIN):
            raise PermissionDeniedError("This action requires a different role in this workspace.")
        if name is None and slug is None and automation_disclosure is None and timezone is None:
            raise ValidationError("Nothing to update.")

        if automation_disclosure is not None:
            # Only the wording, by language; `{}` restores Wasla's (OMNI-041).
            tenant.automation_disclosure = dict(automation_disclosure) or None

        changed: dict[str, str] = {}
        if name is not None:
            cleaned = name.strip()
            if not cleaned:
                raise ValidationError("A workspace name cannot be blank.")
            tenant.name = cleaned

        if slug is not None:
            if actor_role is not TenantRole.TENANT_OWNER:
                raise PermissionDeniedError("Only a workspace owner can change its address.")
            normalised = normalise_slug(slug)
            if normalised != tenant.slug:
                existing = await self._tenants.get_by_slug(normalised)
                if existing is not None:
                    raise ConflictError(
                        "That workspace address is already in use.",
                        error_code="workspace_slug_taken",
                    )
                changed = {"previous_slug": tenant.slug, "slug": normalised}
                tenant.slug = normalised

        if timezone is not None:
            chosen = validated_timezone(timezone)
            if chosen != tenant.timezone:
                changed["previous_timezone"] = tenant.timezone
                changed["timezone"] = chosen
                tenant.timezone = chosen

        await self._session.flush()

        if "timezone" in changed:
            # Quiet hours move with the zone; a campaign waiting for the old
            # window's end asks the new one at its next batch (TZ-01, TZ-03),
            # and so does a template follow-up (FQH-03).
            await release_quiet_waits(self._session, tenant.id)
            await release_follow_up_quiet_waits(self._session, tenant.id)

        if changed:
            # The address and the time zone leave a trail. Auditing a rename
            # would add rows nobody filters on and bury the entries that matter.
            AuditTrail(self._session, tenant_id=tenant.id).record(
                AuditAction.WORKSPACE_UPDATED,
                actor=actor,
                actor_kind=AuditActorKind.USER,
                target_type="tenant",
                target_id=tenant.id,
                target_label=tenant.slug,
                meta=changed,
            )
        logger.info(
            "workspace.updated",
            extra={
                "event": "workspace.updated",
                "tenant_id": str(tenant.id),
                "user_id": str(actor.id),
                "address_changed": "slug" in changed,
                "timezone_changed": "timezone" in changed,
            },
        )
        return tenant

    # ------------------------------------------------------------ ownership

    async def transfer_ownership(
        self,
        *,
        tenant_id: uuid.UUID,
        actor: User,
        target_user_id: uuid.UUID,
    ) -> OwnershipTransfer:
        """Hand ownership to another active member, stepping down in the process.

        **What transfer means here.** The target becomes `TENANT_OWNER` and the
        caller becomes `TENANT_ADMIN`, atomically. It is not "add an owner": the
        membership model supports several owners at once and this method does
        not change that - a workspace that already has three owners still has
        three afterwards - but a route that merely *promoted* somebody would be
        a role-granting endpoint wearing a transfer's name, and the thing people
        press "transfer ownership" for is handing the workspace over on their
        way out.

        The caller keeps administrator access rather than being ejected, because
        the alternative surprises people: somebody handing over ownership before
        going on leave should not lose the ability to do their job. Leaving
        entirely is `DELETE /workspace/members/{id}` and is a separate decision.

        **Under the tenant lock**, because the invariant is about the owner set:
        two owners transferring to each other at the same moment would otherwise
        both step down against a snapshot showing the other still in place, and
        the workspace would end with none.
        """
        tenant = await self.lock_live(tenant_id)
        memberships = MembershipRepository(self._session, tenant_id=tenant.id)

        actor_membership = await memberships.get_for_user(actor.id)
        if actor_membership is None or actor_membership.role is not TenantRole.TENANT_OWNER:
            raise PermissionDeniedError("Only a workspace owner can transfer ownership.")

        if target_user_id == actor.id:
            raise ConflictError(
                "Ownership is already held by this account.",
                error_code=OWNERSHIP_TRANSFER_INVALID,
            )

        target = await memberships.get_for_user(target_user_id)
        if target is None:
            # Not a 404 about the *user*: whether that account exists elsewhere
            # on the platform is not something this endpoint discloses.
            raise ConflictError(
                "That person is not an active member of this workspace.",
                error_code=OWNERSHIP_TRANSFER_INVALID,
            )

        target_user = await self._users.get_by_id(target_user_id)
        if target_user is None or not target_user.is_active:
            # A disabled account cannot be handed a workspace: it would satisfy
            # the "has an owner" invariant while being unable to act on it,
            # which is the unrecoverable state wearing a disguise.
            raise ConflictError(
                "That account cannot take ownership.",
                error_code=OWNERSHIP_TRANSFER_INVALID,
            )

        target.role = TenantRole.TENANT_OWNER
        actor_membership.role = TenantRole.TENANT_ADMIN
        await self._session.flush()

        AuditTrail(self._session, tenant_id=tenant.id).record(
            AuditAction.WORKSPACE_OWNERSHIP_TRANSFERRED,
            actor=actor,
            actor_kind=AuditActorKind.USER,
            target_type="tenant",
            target_id=tenant.id,
            target_label=tenant.slug,
            # Both parties by address as well as by id, so the entry stays
            # readable after either account is closed.
            meta={
                "from_user_id": str(actor.id),
                "from_user": actor.email,
                "to_user_id": str(target_user.id),
                "to_user": target_user.email,
            },
        )
        observe_lifecycle_event(operation="ownership_transfer", outcome="success")
        logger.info(
            "workspace.ownership_transferred",
            extra={
                "event": "workspace.ownership_transferred",
                "tenant_id": str(tenant.id),
                "user_id": str(actor.id),
            },
        )
        return OwnershipTransfer(
            tenant=tenant,
            previous_owner=actor_membership,
            new_owner=target,
        )

    # ----------------------------------------------------- platform control

    async def repair_ownership(
        self,
        *,
        tenant_id: uuid.UUID,
        actor: User,
        user_id: uuid.UUID,
    ) -> Membership:
        """Give an ownerless workspace an owner again. Platform staff only.

        The smallest operation that makes the suspension in
        `AccountClosure._withdraw_memberships` recoverable, and deliberately no
        larger. Platform staff acquire exactly one new power here - putting a
        workspace back under somebody's control - and specifically **not** a
        general ability to edit memberships, add themselves to a customer's
        workspace, or change anybody's role in a workspace that is functioning.

        Three guards express that, and each one closes a way this could become
        the general power it must not be:

        - **Only a workspace with no active owner.** A workspace that still has
          one is administrable by its own people, and staff have no business in
          its roster. A workspace with an owner is refused, not silently
          ignored.
        - **Only somebody who is already a member.** This promotes; it does not
          admit. Staff cannot add an account - their own included - to a
          customer's workspace, which is the escalation this endpoint would
          otherwise be. A revoked membership is eligible: the usual cause of an
          orphan is the owner's account being closed, and the colleagues left
          behind are frequently the ones who were removed alongside them.
        - **Only an account that can actually use it.** A disabled or deleted
          account would satisfy "has an owner" while leaving the workspace
          exactly as unadministrable as before.

        The workspace is left **suspended**. Restoring it is a second,
        deliberate act by a person who can see that ownership is now sound -
        and `restore` re-reads the owner set under the same lock, so the two
        cannot be interleaved into a restore of something still ownerless.
        """
        tenant = await self.lock_live(tenant_id)
        memberships = MembershipRepository(self._session, tenant_id=tenant.id)

        if await memberships.list_active_owners():
            raise ConflictError(
                "That workspace already has an owner.",
                error_code=WORKSPACE_HAS_OWNER,
            )

        membership = await memberships.get_any_for_user(user_id)
        if membership is None:
            raise ConflictError(
                "That person has never been a member of this workspace.",
                error_code=WORKSPACE_OWNER_REQUIRED,
            )

        target = await self._users.get_by_id(user_id)
        if target is None or not target.is_active:
            raise ConflictError(
                "That account cannot take ownership.",
                error_code=WORKSPACE_OWNER_REQUIRED,
            )

        membership.status = MembershipStatus.ACTIVE
        membership.role = TenantRole.TENANT_OWNER
        membership.revoked_at = None
        membership.revoked_by_id = None
        await self._session.flush()

        AuditTrail(self._session, tenant_id=tenant.id).record(
            AuditAction.WORKSPACE_OWNERSHIP_REPAIRED,
            actor=actor,
            actor_kind=AuditActorKind.PLATFORM_STAFF,
            target_type="tenant",
            target_id=tenant.id,
            target_label=tenant.slug,
            meta={"to_user_id": str(target.id), "to_user": target.email},
        )
        observe_lifecycle_event(operation="workspace_ownership_repair", outcome="success")
        logger.warning(
            # Warning rather than info: staff reaching into a customer's roster
            # is rare and worth seeing in a log search without a filter.
            "workspace.ownership_repaired",
            extra={
                "event": "workspace.ownership_repaired",
                "tenant_id": str(tenant.id),
                "user_id": str(target.id),
                "actor_id": str(actor.id),
            },
        )
        return membership

    # ------------------------------------------------------------- internals

    async def require(self, tenant_id: uuid.UUID) -> Tenant:
        tenant = await self._tenants.get_by_id(tenant_id)
        if tenant is None:
            raise NotFoundError("No workspace matches that identifier.")
        return tenant

    async def lock_live(self, tenant_id: uuid.UUID) -> Tenant:
        """The workspace, locked, provided it is still alive.

        Every caller of this is about to read the owner set and act on it, so
        the lock is taken before the read rather than around the write. The
        liveness check is *inside* the lock for the same reason: a workspace
        deleted by the request that is currently holding this row must not be
        transferred or deleted again by the one waiting behind it.
        """
        tenant = await self._tenants.lock(tenant_id)
        if tenant is None:
            raise NotFoundError("No workspace matches that identifier.")
        if tenant.deleted_at is not None:
            raise ConflictError(
                "That workspace has been deleted.",
                error_code=WORKSPACE_DELETED,
            )
        return tenant

    async def lock_active_owners(self, tenant_id: uuid.UUID) -> list[Membership]:
        """The workspace's active owners, read under its lock."""
        if await self._tenants.lock(tenant_id) is None:
            raise NotFoundError("No workspace matches that identifier.")
        return await MembershipRepository(self._session, tenant_id=tenant_id).list_active_owners()
