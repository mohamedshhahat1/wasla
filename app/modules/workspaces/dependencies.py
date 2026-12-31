"""Which workspace a request acts on, and as what.

The tenant a request acts on is read from the signed access token, never from a
path, query or body parameter. There is therefore no request field a caller
could forge to aim a route at another workspace's data.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends

from app.modules.identity.dependencies import VerifiedUserDep
from app.modules.identity.models.user import User
from app.modules.workspaces.models.enums import TenantRole, TenantStatus
from app.modules.workspaces.models.membership import Membership
from app.modules.workspaces.models.tenant import Tenant
from app.modules.workspaces.repositories.membership_repository import MembershipRepository
from app.modules.workspaces.repositories.tenant_repository import TenantRepository
from app.modules.workspaces.services.invitation_service import InvitationService
from app.modules.workspaces.services.membership_service import MembershipService
from app.modules.workspaces.services.workspace_service import WorkspaceService
from app.shared.exceptions import PermissionDeniedError
from app.shared.http.dependencies import SessionDep, SettingsDep


def get_workspace_service(settings: SettingsDep, session: SessionDep) -> WorkspaceService:
    """Workspace lifecycle operations.

    Deliberately **not** built from `ActiveWorkspaceDep`, unlike
    `get_membership_service`. Two of its operations are platform authority over
    an arbitrary workspace and a third creates the workspace it acts on, so
    there is no tenant to bind here for most of the surface - and a provider
    that bound one would have to be duplicated for the routes that cannot use
    it.

    The tenant is therefore an argument at each call site, and every call site
    takes it from an `ActiveWorkspace` or is guarded by `PlatformStaffDep`.
    That is checked by reading the routes rather than enforced by the type, so
    it is worth stating plainly: **no route may pass this service a tenant id
    that came from a request body.**
    """
    return WorkspaceService(session, settings=settings)


WorkspaceServiceDep = Annotated[WorkspaceService, Depends(get_workspace_service)]


def get_invitation_service(
    settings: SettingsDep,
    session: SessionDep,
) -> InvitationService:
    """Built with settings because issuing an invitation queues its email.

    Delivery is an outbox row on this request's session (ADR-042), not a call
    to a provider, so the service still reaches nothing outside PostgreSQL.
    """
    return InvitationService(session=session, settings=settings)


InvitationServiceDep = Annotated[InvitationService, Depends(get_invitation_service)]


@dataclass(frozen=True, slots=True)
class ActiveWorkspace:
    """The workspace a request is scoped to, and the caller's standing in it."""

    user: User
    membership: Membership
    tenant: Tenant

    @property
    def role(self) -> TenantRole:
        return self.membership.role


async def get_workspace_membership(
    current_user: VerifiedUserDep,
    session: SessionDep,
) -> ActiveWorkspace:
    """Resolve the workspace named by the token and the caller's live membership in it.

    The one place membership is decided (ADR-038, ADR-194). The membership is
    loaded on every request rather than trusted from the token, and only an
    *active* one authorises, so withdrawing someone's access takes effect at once
    instead of whenever their access token happens to expire. That is what makes
    revocation immediate without touching the token estate - which matters,
    because a token bump would sign the person out of every other workspace they
    belong to as well.

    Three different callers meet three different answers (FEB-07, WG-03):

    - an active member gets the workspace, suspended or not - a suspended
      workspace is refused one step later, by `get_active_workspace`, so that
      the one route a suspended workspace's banner needs can still answer;
    - somebody whose membership *here* was withdrawn is told so, 403
      `membership_revoked`: they knew the workspace, and "not found" would
      only make them think something broke;
    - somebody who never belonged gets the same 404 as a random id, so the
      answer says nothing about whether the workspace exists - and so does
      everybody once the workspace is deleted, which withdraws every membership.

    The revoked lookup runs only on the refusal path, so a member's request
    costs the one query it always did.
    """
    tenant_id = current_user.claims.tenant_id
    if tenant_id is None:
        raise PermissionDeniedError("No workspace is selected for this session.")

    memberships = MembershipRepository(session, tenant_id=tenant_id)
    tenants = TenantRepository(session)
    membership = await memberships.get_for_user(current_user.user.id)
    if membership is None:
        withdrawn = await memberships.get_any_for_user(current_user.user.id)
        if withdrawn is not None:
            # Deleting a workspace withdraws every membership in it; a deleted
            # workspace keeps the generic 404 it always answered - the person
            # was not removed, the workspace is gone.
            remaining = await tenants.get_by_id(tenant_id)
            if remaining is not None and remaining.deleted_at is None:
                raise PermissionDeniedError(
                    "You no longer have access to this workspace.",
                    error_code="membership_revoked",
                )
        # Exactly what every other scoped miss answers (`_require`): the
        # generic 404, logged the same way.
        membership = await memberships.require_for_user(current_user.user.id)

    tenant = await tenants.get_by_id(tenant_id)
    if tenant is None or tenant.deleted_at is not None:
        raise PermissionDeniedError("This workspace is not available.")
    return ActiveWorkspace(
        user=current_user.user,
        membership=membership,
        tenant=tenant,
    )


WorkspaceMembershipDep = Annotated[ActiveWorkspace, Depends(get_workspace_membership)]


async def get_active_workspace(workspace: WorkspaceMembershipDep) -> ActiveWorkspace:
    """The workspace a request may work in: a live membership in a workspace that is not suspended.

    Every workspace-scoped route resolves this. A suspended workspace answers
    403 `workspace_suspended` with the sentence it always had, so a client can
    tell "this workspace is paused" from "you may not do that" (FEB-07, WG-02).
    """
    if not workspace.tenant.is_active:
        raise PermissionDeniedError(
            "This workspace is not available.",
            error_code=(
                "workspace_suspended" if workspace.tenant.status is TenantStatus.SUSPENDED else None
            ),
        )
    return workspace


ActiveWorkspaceDep = Annotated[ActiveWorkspace, Depends(get_active_workspace)]


def get_membership_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> MembershipService:
    """Workspace-scoped, so no route can name a tenant of its own choosing.

    The role rules for removal are not expressible as a dependency - they depend
    on who the *target* is - so they live in the service. What is expressible is
    the workspace, and that is fixed here from the authenticated context.
    """
    return MembershipService(session=session, tenant_id=workspace.tenant.id)


MembershipServiceDep = Annotated[MembershipService, Depends(get_membership_service)]


def require_tenant_roles(*roles: TenantRole) -> Callable[[ActiveWorkspace], ActiveWorkspace]:
    """Build a dependency that admits only these workspace roles.

    Authorization is a dependency rather than a check inside the handler, so a
    route cannot be written that forgets it.
    """
    allowed = frozenset(roles)

    def guard(workspace: ActiveWorkspaceDep) -> ActiveWorkspace:
        if workspace.role not in allowed:
            raise PermissionDeniedError("This action requires a different role in this workspace.")
        return workspace

    return guard


TenantOwnerDep = Annotated[
    ActiveWorkspace,
    Depends(require_tenant_roles(TenantRole.TENANT_OWNER)),
]
TenantAdminDep = Annotated[
    ActiveWorkspace,
    Depends(require_tenant_roles(TenantRole.TENANT_OWNER, TenantRole.TENANT_ADMIN)),
]
