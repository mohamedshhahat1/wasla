"""Opening a workspace, and closing one."""

from __future__ import annotations

from fastapi import APIRouter, status

from app.modules.identity.dependencies import VerifiedUserDep
from app.modules.workspaces.api.workspaces import _read
from app.modules.workspaces.dependencies import TenantOwnerDep
from app.modules.workspaces.rate_limits import WorkspaceRateLimit
from app.modules.workspaces.schemas.workspace import (
    WorkspaceCreatedResponse,
    WorkspaceCreateRequest,
    WorkspaceDeleteRequest,
    WorkspaceRead,
)
from app.shared.http.rate_limits import AuthRateLimit
from app.shared.http.route import CommittingRoute
from app.workflows.workspace_lifecycle.dependencies import WorkspaceLifecycleDep

router = APIRouter(route_class=CommittingRoute, tags=["Workspace"])


@router.post(
    "/workspaces",
    response_model=WorkspaceCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a workspace and become its owner",
    responses={
        409: {"description": "The address is taken, or this account owns too many."},
    },
)
async def create_workspace(
    payload: WorkspaceCreateRequest,
    current_user: VerifiedUserDep,
    service: WorkspaceLifecycleDep,
    # Counted per client address, like the rest of the unscoped authenticated
    # surface. The workspace-scoped limiter cannot be used here: it counts by
    # workspace, and this is the request that creates one.
    limit: AuthRateLimit,
) -> WorkspaceCreatedResponse:
    """Open a new workspace. Any verified account may, up to a configured ceiling.

    **This is the route that unblocks Google-first onboarding.** Signing in with
    Google creates an account and no workspace - Google supplies no business
    name, and a slug invented from a display name is a trap, because
    `SLUG_PATTERN` is strict ASCII and a great many real names are not
    (ADR-047). Until now the only code that created a workspace also created an
    account, so such a person held a valid session, an empty workspace list and
    no way forward except waiting to be invited somewhere. Now the client asks
    them for a business name and calls this.

    It is not only for Google accounts. A person who registered with a password
    can open a second workspace here too, which is what the multi-workspace
    membership model has always described and no route has ever offered.

    `VerifiedUserDep`, not `CurrentUserDep`: creating a workspace is a material
    business action and the shared rule is that those wait for a proven address.
    A Google account whose domain Google is authoritative for is already
    verified at enrolment and passes straight through.

    The response carries no token. Selecting the new workspace is
    `POST /auth/workspace`, which re-checks membership and mints an access token
    with the new `tid` - one issuance path, which is what stops a second and
    subtly different one from existing (ADR-058).
    """
    created = await service.create(
        owner=current_user.user,
        name=payload.name,
        slug=payload.slug,
        timezone=payload.timezone,
    )
    return WorkspaceCreatedResponse(
        workspace=_read(created.tenant),
        role=created.membership.role,
    )


@router.delete(
    "/workspace",
    response_model=WorkspaceRead,
    summary="Close this workspace",
    responses={
        403: {"description": "Only an owner may delete a workspace."},
        409: {"description": "The confirmation does not match, or it is already deleted."},
    },
)
async def delete_workspace(
    payload: WorkspaceDeleteRequest,
    workspace: TenantOwnerDep,
    service: WorkspaceLifecycleDep,
    limit: WorkspaceRateLimit,
) -> WorkspaceRead:
    """Owner only, and the address must be typed to confirm.

    **What it does.** The workspace is tombstoned and every membership in it is
    withdrawn. Access ends on the next request for everybody - authorization
    re-reads the tenant each time - and the workspace disappears from their
    workspace switcher rather than lingering as an entry that refuses.

    **What it does not do.** It deletes nobody's account, including the owner's,
    and signs nobody out of anything else. It also does not erase data:
    twenty-eight tables cascade from `tenants`, invoices and payments among
    them, so a hard delete would destroy financial records to satisfy a button.
    The rows stay addressable for the accounting and dispute questions that
    arrive after a customer leaves.

    **What is not implemented** is a scheduled purge, and it is not pretended:
    there is no deferred-job infrastructure here that could run one reliably.
    Erasure is an operator step, in docs/RUNBOOK.md.

    Restoring a deleted workspace is not an API operation. Suspension is the
    reversible state and belongs to platform staff; this one is the customer
    ending the relationship.
    """
    tenant = await service.delete(
        tenant_id=workspace.tenant.id,
        actor=workspace.user,
        confirmation=payload.confirmation,
    )
    return _read(tenant)
