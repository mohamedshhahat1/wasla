"""The roles platform staff hold, apart from any workspace."""

from __future__ import annotations

from enum import StrEnum

from app.shared.database.enum_types import _enum_type


class PlatformRole(StrEnum):
    """Roles that act across every tenant. Reserved for platform staff.

    Customers never hold a platform role; their permissions live on a
    membership and are therefore always scoped to one tenant.
    """

    PLATFORM_OWNER = "platform_owner"
    PLATFORM_ADMIN = "platform_admin"


PLATFORM_ROLE_TYPE = _enum_type(PlatformRole, name="platform_role")
