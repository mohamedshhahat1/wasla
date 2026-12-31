"""Why a workspace has to come down to fewer channel connections, and where that stands."""

from __future__ import annotations

from enum import StrEnum


class CapacityReductionCause(StrEnum):
    """What brought the capacity in force below the active connections (ENT-15)."""

    DOWNGRADE = "downgrade"
    TOPUP_EXPIRED = "topup_expired"
    TOPUP_WITHDRAWN = "topup_withdrawn"
    GRANT_EXPIRED = "grant_expired"
    MIGRATION = "migration"
    # Staff withdrew a platform grant before it ended (PLAT-G1); the reduction
    # names the grant in `topup_purchase_id`. Appended, as ADD VALUE appends.
    GRANT_WITHDRAWN = "grant_withdrawn"


class CapacityReductionStatus(StrEnum):
    """Where one reduction stands; only ``PENDING_SELECTION`` is open."""

    PENDING_SELECTION = "pending_selection"
    RESOLVED_BY_OWNER = "resolved_by_owner"
    RESOLVED_AUTOMATICALLY = "resolved_automatically"
    NO_LONGER_NEEDED = "no_longer_needed"


__all__ = ["CapacityReductionCause", "CapacityReductionStatus"]
