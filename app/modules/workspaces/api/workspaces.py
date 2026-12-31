"""Workspace lifecycle endpoints.

Two prefixes, and the split is about what the request is scoped to rather than
about tidiness.

``POST /workspaces`` is **not** workspace-scoped. It is how a workspace comes
into existence, so there is no `tid` on the token and no membership to check;
the only authority it needs is a verified account. That is why it is plural and
alone.

``/workspace`` is the workspace the caller's token already names, resolved by
`ActiveWorkspaceDep` from the signed `tid` and re-checked against a live
membership on every request. Nothing on this router takes a tenant id from a
request body, so a forged one has nowhere to go - which is the property that
makes the whole tenancy model hold, and it is preserved here by having no
parameter that could carry it.

Suspension and restoration are absent from both, deliberately. They are platform
authority over somebody else's workspace, so they live on the platform router
with the rest of it.

**Rate limits are declared per route here rather than on the router**, which is
the rule `app/api/v1/__init__.py` states for exactly this shape. The workspace
limiter counts by workspace and resolves `ActiveWorkspaceDep` to find one, so
attaching it to the whole router would make creating a workspace require a
workspace - and the first request of Google-first onboarding would answer "No
workspace is selected for this session", which is the dead end this router
exists to close. The scoped routes carry it individually; creation carries the
per-address limit instead.
"""

from __future__ import annotations

from datetime import UTC, datetime, time
from typing import Annotated

from fastapi import APIRouter, Header, Query, Response, status

from app.modules.identity.dependencies import VerifiedUserDep
from app.modules.workspaces.dependencies import (
    ActiveWorkspaceDep,
    TenantAdminDep,
    TenantOwnerDep,
    WorkspaceMembershipDep,
    WorkspaceServiceDep,
)
from app.modules.workspaces.models.tenant import Tenant
from app.modules.workspaces.rate_limits import WorkspaceGatesRateLimit, WorkspaceRateLimit
from app.modules.workspaces.schemas.workspace import (
    CampaignSettingsRead,
    CampaignSettingsUpdateRequest,
    FollowUpSettingsRead,
    FollowUpSettingsSummary,
    FollowUpSettingsUpdateRequest,
    FollowUpStepRead,
    LocalTimeRead,
    OwnershipTransferRequest,
    OwnershipTransferResponse,
    WorkspaceCreatedResponse,
    WorkspaceCreateRequest,
    WorkspaceDeleteRequest,
    WorkspaceRead,
    WorkspaceUpdateRequest,
)
from app.modules.workspaces.services.quiet_hours_settings import (
    CampaignSettings,
    CampaignSettingsService,
)
from app.schemas.workspace_gates import WorkspaceGates
from app.services import workspace_gates_service
from app.services.follow_up_settings_service import (
    FollowUpSettingsService,
    SequenceSettings,
    Step,
    clean_guidance,
)
from app.shared.exceptions import ValidationError
from app.shared.http.dependencies import SessionDep, SettingsDep
from app.shared.http.rate_limits import AuthRateLimit
from app.shared.http.route import CommittingRoute
from app.shared.text.timezones import format_offset, offset_of, parse_wall_time, resolve_wall_time

router = APIRouter(route_class=CommittingRoute, tags=["Workspace"])


def _read(tenant: Tenant) -> WorkspaceRead:
    return WorkspaceRead.from_tenant(tenant)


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
    service: WorkspaceServiceDep,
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


@router.get(
    "/workspace",
    response_model=WorkspaceRead,
    summary="Describe the workspace this session is using",
)
async def read_workspace(
    workspace: ActiveWorkspaceDep,
    limit: WorkspaceRateLimit,
) -> WorkspaceRead:
    """Open to any member. Knowing which workspace you are in is not privileged."""
    return _read(workspace.tenant)


@router.get(
    "/workspace/gates",
    response_model=WorkspaceGates,
    summary="What every member may know to draw the workspace's banners",
)
async def read_workspace_gates(
    workspace: WorkspaceMembershipDep,
    session: SessionDep,
    settings: SettingsDep,
    response: Response,
    limit: WorkspaceGatesRateLimit,
) -> WorkspaceGates:
    """Open to any member, and answers for a suspended workspace too (FEB-07, ADR-194).

    Status, whether a renewal is owed, the subscription's status, the trial's
    end and two channel-capacity flags - and nothing a member may not see: no
    amount, price, invoice, card or limit. It is the one workspace route a
    suspended workspace still answers, because it is the call the suspended
    banner needs; it reads, and writes nothing.

    A revoked member gets 403 `membership_revoked`; somebody who never belonged,
    404.
    """
    response.headers["Cache-Control"] = "no-store"
    return await workspace_gates_service.read_workspace_gates(
        session, tenant=workspace.tenant, settings=settings
    )


@router.patch(
    "/workspace",
    response_model=WorkspaceRead,
    summary="Change this workspace's name or address",
    responses={
        403: {"description": "Only an owner may change the address."},
        409: {"description": "That address is already in use."},
    },
)
async def update_workspace(
    payload: WorkspaceUpdateRequest,
    workspace: TenantAdminDep,
    service: WorkspaceServiceDep,
    limit: WorkspaceRateLimit,
) -> WorkspaceRead:
    """Administrators may rename; only an owner may change the address.

    The dependency admits owners and administrators, and the service refuses an
    administrator who tries to change the slug. That split is not arbitrary: a
    name is a label, while the address is what invitation links, bookmarks and
    support tickets name, so changing it redirects all of them and frees the old
    one for somebody else to claim.
    """
    tenant = await service.update(
        tenant=workspace.tenant,
        actor=workspace.user,
        actor_role=workspace.role,
        name=payload.name,
        slug=payload.slug,
        automation_disclosure=(
            payload.automation_disclosure.model_dump(exclude_none=True)
            if payload.automation_disclosure is not None
            else None
        ),
        timezone=payload.timezone,
    )
    return _read(tenant)


def _settings_read(settings: CampaignSettings) -> CampaignSettingsRead:
    return CampaignSettingsRead(
        quiet_hours_enabled=settings.quiet_hours_enabled,
        quiet_hours_start=settings.quiet_hours_start.strftime("%H:%M"),
        quiet_hours_end=settings.quiet_hours_end.strftime("%H:%M"),
        timezone=settings.timezone,
        utc_offset=format_offset(offset_of(settings.timezone, datetime.now(UTC))),
    )


def _clock(value: str) -> time:
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


@router.get(
    "/workspace/campaign-settings",
    response_model=CampaignSettingsRead,
    summary="This workspace's quiet hours",
)
async def read_campaign_settings(
    workspace: ActiveWorkspaceDep,
    session: SessionDep,
    limit: WorkspaceRateLimit,
) -> CampaignSettingsRead:
    """Any member. The window campaigns do not write in, in the workspace's own zone (TZ-03)."""
    return _settings_read(CampaignSettingsService(session, tenant=workspace.tenant).read())


@router.put(
    "/workspace/campaign-settings",
    response_model=CampaignSettingsRead,
    summary="Change this workspace's quiet hours",
    responses={422: {"description": "quiet_hours_empty_window: the start equals the end."}},
)
async def update_campaign_settings(
    payload: CampaignSettingsUpdateRequest,
    workspace: TenantAdminDep,
    session: SessionDep,
    limit: WorkspaceRateLimit,
) -> CampaignSettingsRead:
    """Owner or administrator; audited, old and new (TZ-03).

    Takes effect at each campaign's next batch. A window crossing midnight -
    22:00 to 09:00 - is the normal case; a start equal to the end is refused.
    Quiet hours bind every campaign send, never a reply, a follow-up or a test
    send.
    """
    settings = await CampaignSettingsService(session, tenant=workspace.tenant).update(
        actor=workspace.user,
        actor_role=workspace.role,
        quiet_hours_enabled=payload.quiet_hours_enabled,
        quiet_hours_start=_clock(payload.quiet_hours_start),
        quiet_hours_end=_clock(payload.quiet_hours_end),
    )
    return _settings_read(settings)


def _follow_up_settings_read(
    settings: SequenceSettings, available: tuple[str, ...]
) -> FollowUpSettingsRead:
    return FollowUpSettingsRead(
        enabled=settings.enabled,
        channel_types=list(settings.channel_types),
        available_channel_types=list(available),
        steps=[
            FollowUpStepRead(delay_minutes=step.delay_minutes, guidance=step.guidance)
            for step in settings.steps
        ],
        summary=FollowUpSettingsSummary(enabled=settings.enabled, steps_count=len(settings.steps)),
        version=settings.version,
        updated_at=settings.updated_at,
        updated_by=settings.updated_by_id,
    )


def _settings_version(if_match: str) -> int:
    raw = if_match.strip().removeprefix("W/").strip('"')
    if not raw.isdigit():
        raise ValidationError(
            'If-Match carries the settings\' version, for example "3".',
            error_code="follow_up_settings_version_required",
        )
    return int(raw)


@router.get(
    "/workspace/follow-up-settings",
    response_model=FollowUpSettingsRead,
    summary="This workspace's automatic follow-ups",
)
async def read_follow_up_settings(
    workspace: ActiveWorkspaceDep,
    session: SessionDep,
    response: Response,
    limit: WorkspaceRateLimit,
) -> FollowUpSettingsRead:
    """Any member. The reminders the AI sends a customer who stopped answering (FUS-01)."""
    service = FollowUpSettingsService(session, tenant_id=workspace.tenant.id)
    settings = await service.read()
    response.headers["ETag"] = f'"{settings.version}"'
    return _follow_up_settings_read(settings, service.available_channel_types())


@router.put(
    "/workspace/follow-up-settings",
    response_model=FollowUpSettingsRead,
    summary="Change this workspace's automatic follow-ups",
    responses={
        409: {"description": "follow_up_settings_changed: If-Match is not the current version."},
        422: {
            "description": (
                "follow_up_steps_required, follow_up_channels_required, "
                "channel_type_unavailable, follow_up_delay_out_of_range, "
                "follow_up_too_many_steps, follow_up_guidance_too_long, "
                "follow_up_settings_version_required."
            )
        },
    },
)
async def update_follow_up_settings(
    payload: FollowUpSettingsUpdateRequest,
    workspace: TenantAdminDep,
    session: SessionDep,
    response: Response,
    limit: WorkspaceRateLimit,
    if_match: Annotated[str | None, Header(alias="If-Match", max_length=32)] = None,
) -> FollowUpSettingsRead:
    """Owner or administrator; If-Match the version read; audited, old and new (FUS-01).

    Every field, every time. Reminders wait 5 minutes to 23 hours, at most 5;
    `enabled` needs a reminder and a platform. Switching off, removing a
    platform or deleting a reminder cancels the steps waiting on it in this
    request (FUS-06).
    """
    if if_match is None:
        raise ValidationError(
            "Send the version you edited as If-Match.",
            error_code="follow_up_settings_version_required",
        )
    service = FollowUpSettingsService(session, tenant_id=workspace.tenant.id)
    settings = await service.update(
        actor=workspace.user,
        enabled=payload.enabled,
        channel_types=payload.channel_types,
        steps=[
            Step(delay_minutes=step.delay_minutes, guidance=clean_guidance(step.guidance))
            for step in payload.steps
        ],
        version=_settings_version(if_match),
    )
    response.headers["ETag"] = f'"{settings.version}"'
    return _follow_up_settings_read(settings, service.available_channel_types())


@router.get(
    "/workspace/local-time",
    response_model=LocalTimeRead,
    summary="Resolve a wall time in this workspace's zone",
    responses={422: {"description": "local_time_invalid: not YYYY-MM-DDTHH:MM without an offset."}},
)
async def resolve_local_time(
    workspace: ActiveWorkspaceDep,
    limit: WorkspaceRateLimit,
    at: Annotated[str, Query(max_length=32, description="A wall time, YYYY-MM-DDTHH:MM.")],
) -> LocalTimeRead:
    """Any member. The instant a wall time names here, daylight saving included (TZ-08).

    A page that lets a person pick a date and a time resolves it here and sends
    the returned `at_local` to `POST /campaigns/{id}/schedule`, so no browser
    computes an offset with its own zone or a stale one.
    """
    name = workspace.tenant.timezone
    resolved = resolve_wall_time(parse_wall_time(at), name)
    offset = resolved.at.utcoffset()
    return LocalTimeRead(
        at_local=resolved.at,
        at_utc=resolved.at.astimezone(UTC),
        timezone=name,
        offset=format_offset(offset) if offset is not None else "+00:00",
        ambiguous=resolved.ambiguous,
        nonexistent=resolved.nonexistent,
        alternatives=list(resolved.alternatives),
    )


@router.post(
    "/workspace/ownership",
    response_model=OwnershipTransferResponse,
    summary="Hand ownership to another member",
    responses={
        403: {"description": "Only an owner may transfer ownership."},
        409: {"description": "The target is not an eligible active member."},
    },
)
async def transfer_ownership(
    payload: OwnershipTransferRequest,
    workspace: TenantOwnerDep,
    service: WorkspaceServiceDep,
    limit: WorkspaceRateLimit,
) -> OwnershipTransferResponse:
    """The target becomes owner; the caller becomes an administrator.

    A transfer, not a promotion. The membership model supports several owners at
    once and this does not change that - a workspace with three owners still has
    three - but the thing people press this for is handing the workspace over,
    and a route that only added an owner would be a role-granting endpoint under
    a misleading name.

    The caller keeps administrator access rather than being ejected: somebody
    transferring ownership before going on leave should not lose the ability to
    do their job. Leaving entirely is `DELETE /workspace/members/{user_id}`.

    Serialised on the workspace row, so two owners transferring at the same
    moment cannot both step down against a snapshot in which the other is still
    an owner.
    """
    transfer = await service.transfer_ownership(
        tenant_id=workspace.tenant.id,
        actor=workspace.user,
        target_user_id=payload.user_id,
    )
    return OwnershipTransferResponse(
        workspace=_read(transfer.tenant),
        previous_owner_id=transfer.previous_owner.user_id,
        previous_owner_role=transfer.previous_owner.role,
        new_owner_id=transfer.new_owner.user_id,
        new_owner_role=transfer.new_owner.role,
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
    service: WorkspaceServiceDep,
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
