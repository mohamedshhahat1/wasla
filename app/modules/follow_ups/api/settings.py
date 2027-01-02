"""The workspace's own reminders: whether, when and how often."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Response

from app.modules.follow_ups.services.follow_up_settings_service import (
    FollowUpSettingsService,
    SequenceSettings,
    Step,
    clean_guidance,
)
from app.modules.workspaces.dependencies import ActiveWorkspaceDep, TenantAdminDep
from app.modules.workspaces.rate_limits import WorkspaceRateLimit
from app.modules.workspaces.schemas.workspace import (
    FollowUpSettingsRead,
    FollowUpSettingsSummary,
    FollowUpSettingsUpdateRequest,
    FollowUpStepRead,
)
from app.shared.exceptions import ValidationError
from app.shared.http.dependencies import SessionDep, SettingsDep
from app.shared.http.route import CommittingRoute

router = APIRouter(route_class=CommittingRoute, tags=["Workspace"])


def _settings_version(if_match: str) -> int:
    raw = if_match.strip().removeprefix("W/").strip('"')
    if not raw.isdigit():
        raise ValidationError(
            'If-Match carries the settings\' version, for example "3".',
            error_code="follow_up_settings_version_required",
        )
    return int(raw)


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


@router.get(
    "/workspace/follow-up-settings",
    response_model=FollowUpSettingsRead,
    summary="This workspace's automatic follow-ups",
)
async def read_follow_up_settings(
    workspace: ActiveWorkspaceDep,
    session: SessionDep,
    response: Response,
    deployment: SettingsDep,
    limit: WorkspaceRateLimit,
) -> FollowUpSettingsRead:
    """Any member. The reminders the AI sends a customer who stopped answering (FUS-01)."""
    service = FollowUpSettingsService(
        session,
        tenant_id=workspace.tenant.id,
        most_steps=deployment.follow_up_sequence_max_steps,
    )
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
    deployment: SettingsDep,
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
    service = FollowUpSettingsService(
        session,
        tenant_id=workspace.tenant.id,
        most_steps=deployment.follow_up_sequence_max_steps,
    )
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
