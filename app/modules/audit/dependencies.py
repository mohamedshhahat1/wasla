"""What a route asks for: the audit trail, a workspace's or the platform's."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.audit.platform_access import PlatformAccessAudit
from app.modules.audit.repository import AuditLogRepository, PlatformAuditLogRepository
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep


def get_audit_log_repository(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> AuditLogRepository:
    """Workspace-scoped, so no route can read another workspace's trail."""
    return AuditLogRepository(session, tenant_id=workspace.tenant.id)


AuditLogRepositoryDep = Annotated[AuditLogRepository, Depends(get_audit_log_repository)]


def get_platform_audit_log_repository(session: SessionDep) -> PlatformAuditLogRepository:
    """Every entry, including the platform's own. Behind the platform role.

    The entries this exists to show are precisely the ones the people reading
    it generate, which is the point: the platform owner is not exempt.
    """
    return PlatformAuditLogRepository(session)


PlatformAuditLogRepositoryDep = Annotated[
    PlatformAuditLogRepository,
    Depends(get_platform_audit_log_repository),
]


def get_platform_access_audit(session: SessionDep) -> PlatformAccessAudit:
    """The trail platform staff leave when they read across workspaces.

    Staged in the request's own session, so `CommittingRoute` commits it before
    the response is emitted and a failure to record the access is a failure to
    serve it (ADR-095).
    """
    return PlatformAccessAudit(session)


PlatformAccessAuditDep = Annotated[PlatformAccessAudit, Depends(get_platform_access_audit)]
