"""What billing asks of the modules above it.

* **How much of a plan is in use.** Asked for as SQL rather than as a number
  where it is compared with something: two reads would leave a moment between
  them for a turn to be charged in neither (ENT-03).
* **What follows when a workspace's channel capacity moves** (ENT-14, ENT-15).
  Billing knows that it moved and why; which connections that touches, the
  grace and the choice are the channels module's.
* **What stops when service is withheld** for an unpaid invoice (CMQ-11).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import ScalarSelect
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.rules.capacity_reduction import (
    CapacityReductionCause,
    CapacityReductionStatus,
)
from app.modules.workspaces.public import OwnerNotices
from app.shared.channel import Channel
from app.shared.ports import Port

# ------------------------------------------------------------- what is in use

#: How much of one resource a workspace holds now.
InUse = Callable[[uuid.UUID], ScalarSelect[Any]]

#: A workspace's connections that take a slot, by channel.
ActiveConnections = Callable[[AsyncSession, uuid.UUID], Awaitable[dict[Channel, int]]]


class AITurnsHeld(Protocol):
    """AI turns engaged and not settled, taken in a usage cycle and since `newer_than`."""

    def __call__(
        self, tenant_id: uuid.UUID, *, since: datetime, until: datetime, newer_than: datetime
    ) -> ScalarSelect[Any]: ...


class ReleaseExpiredHolds(Protocol):
    """Let go of one batch of holds taken by `held_before`; the workspace of each."""

    async def __call__(
        self, session: AsyncSession, *, held_before: datetime, now: datetime, limit: int
    ) -> list[uuid.UUID]: ...


agents_in_use: Port[InUse] = Port("billing.agents_in_use")
storage_in_use: Port[InUse] = Port("billing.storage_in_use")
active_connections: Port[ActiveConnections] = Port("billing.active_connections")
ai_turns_held: Port[AITurnsHeld] = Port("billing.ai_turns_held")
release_expired_holds: Port[ReleaseExpiredHolds] = Port("billing.release_expired_holds")


# ---------------------------------------------------- when the capacity moves


class CapacityReduction(Protocol):
    """A workspace's obligation to come down to fewer connections, as billing is told of it."""

    @property
    def id(self) -> uuid.UUID: ...
    @property
    def cause(self) -> CapacityReductionCause: ...
    @property
    def status(self) -> CapacityReductionStatus: ...
    @property
    def effective_at(self) -> datetime: ...
    @property
    def grace_ends_at(self) -> datetime: ...
    @property
    def target_general(self) -> int: ...
    @property
    def target_typed(self) -> Mapping[str, int]: ...
    @property
    def target_allowed_types(self) -> Sequence[str]: ...
    @property
    def resolved_at(self) -> datetime | None: ...
    @property
    def kept_connection_ids(self) -> Sequence[uuid.UUID] | None: ...
    @property
    def disabled_connection_ids(self) -> Sequence[uuid.UUID] | None: ...
    @property
    def revision(self) -> int: ...


class CapacityReductions(Protocol):
    """One workspace's reductions, in the transaction that moved its capacity."""

    async def boundary(
        self,
        *,
        cause: CapacityReductionCause,
        now: datetime | None = None,
        topup_purchase_id: uuid.UUID | None = None,
    ) -> CapacityReduction | None:
        """The capacity moved for `cause`; the reduction now open, if one had to be."""

    async def capacity_returned(self, *, now: datetime | None = None) -> CapacityReduction | None:
        """Slots were added; the reduction that closes, if everything fits again."""

    async def resolve_automatically(
        self, reduction_id: uuid.UUID, *, now: datetime | None = None
    ) -> CapacityReduction | None:
        """The grace ended with nobody choosing."""


class CapacityReductionsOf(Protocol):
    def __call__(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        default_plan_code: str | None = None,
        grace: timedelta | None = None,
    ) -> CapacityReductions:
        """`grace` is this deployment's own unless one is given."""


class DueReductions(Protocol):
    """(reduction, workspace) for one batch whose grace has ended."""

    async def __call__(
        self, session: AsyncSession, *, now: datetime, limit: int
    ) -> list[tuple[uuid.UUID, uuid.UUID]]: ...


@dataclass(frozen=True, slots=True)
class ReductionNotice:
    """One thing a workspace's owners are now to be told about a reduction, once.

    `nearly_over`: the warning before the automatic fallback; otherwise that
    the grace began.
    """

    reduction_id: uuid.UUID
    tenant_id: uuid.UUID
    nearly_over: bool
    grace_ends_at: datetime
    capacity: int
    active: int


class ClaimReductionNotices(Protocol):
    """Mark one batch of notices as given, in the transaction that queues them."""

    async def __call__(
        self, session: AsyncSession, *, now: datetime, warn_ahead: timedelta, limit: int
    ) -> list[ReductionNotice]: ...


capacity_reductions: Port[CapacityReductionsOf] = Port("billing.capacity_reductions")
due_reductions: Port[DueReductions] = Port("billing.due_reductions")
claim_reduction_notices: Port[ClaimReductionNotices] = Port("billing.claim_reduction_notices")


# ------------------------------------------------ when service is withheld


#: What tells a workspace's owners what happened to its subscription.
owner_notices: Port[Callable[[AsyncSession], OwnerNotices]] = Port("billing.owner_notices")

#: Pause a workspace's live campaigns because its subscription is suspended; how many.
PauseCampaigns = Callable[[AsyncSession, uuid.UUID], Awaitable[int]]

pause_campaigns: Port[PauseCampaigns] = Port("billing.pause_campaigns")
