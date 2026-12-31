"""What opening a workspace gives its creator."""

from __future__ import annotations

from dataclasses import dataclass

from app.modules.workspaces.models.membership import Membership
from app.modules.workspaces.models.tenant import Tenant


@dataclass(frozen=True, slots=True)
class WorkspaceCreation:
    """A new workspace and the ownership its creator was given."""

    tenant: Tenant
    membership: Membership
