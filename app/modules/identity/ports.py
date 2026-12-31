"""What signing in asks of the module that owns workspaces and memberships."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.ports import Port


class Standing(Protocol):
    """A person's active membership of one workspace."""

    @property
    def tenant_id(self) -> uuid.UUID: ...
    @property
    def role(self) -> str: ...


class Workspace(Protocol):
    """What a session says of the workspace it is for, and whether it may open."""

    @property
    def id(self) -> uuid.UUID: ...
    @property
    def name(self) -> str: ...
    @property
    def slug(self) -> str: ...
    @property
    def status(self) -> str: ...
    @property
    def deleted_at(self) -> datetime | None: ...
    @property
    def is_active(self) -> bool: ...
    @property
    def is_suspended(self) -> bool: ...


class WorkspaceDirectory(Protocol):
    """Which workspaces a person belongs to.

    Every read of a membership is keyed by the person's own id. A workspace
    found by id or slug says nothing of whether they are in it: the caller
    checks that.
    """

    async def standings(self, user_id: uuid.UUID) -> Sequence[Standing]:
        """Active memberships only, the oldest first."""
        ...

    async def was_withdrawn(self, user_id: uuid.UUID, tenant_id: uuid.UUID) -> bool:
        """Whether they held a membership of that workspace that is no longer active."""
        ...

    async def workspace(self, tenant_id: uuid.UUID) -> Workspace | None: ...

    async def workspaces(self, tenant_ids: list[uuid.UUID]) -> Mapping[uuid.UUID, Workspace]:
        """By id, in one statement."""
        ...

    async def workspace_at(self, slug: str) -> Workspace | None:
        """By address, a deleted one included."""
        ...


workspace_directory: Port[Callable[[AsyncSession], WorkspaceDirectory]] = Port(
    "identity.workspace_directory"
)
