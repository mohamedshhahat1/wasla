"""Data access for plans and subscriptions.

The split mirrors usage. A workspace reads exactly one subscription - its own -
through a tenant-scoped repository that cannot express any other query; the
platform reads across every workspace through a separate class that is obviously
not scoped. Making the cross-tenant reader a different type is what keeps the
exception visible.

Plans are not tenant-owned at all. They are the platform's catalogue, read by
everyone, so their repository takes no tenant.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select

from app.modules.billing.models.billing import (
    SERVING_STATUSES,
    BillingAdjustment,
    BillingAdjustmentKind,
    Plan,
    PlanPrice,
    PlanScope,
    PlanVersion,
    PlanVersionMigration,
    Subscription,
    SubscriptionStatus,
)
from app.modules.workspaces.models.tenant import Tenant
from app.shared.database.repository import BaseRepository, TenantScopedRepository


@dataclass(frozen=True, slots=True)
class SubscriptionCount:
    """How many workspaces are in one subscription state."""

    status: SubscriptionStatus
    count: int


class PlanRepository(BaseRepository[Plan]):
    """The platform's catalogue.

    Not tenant-scoped by nature: every workspace reads the same rows, and a plan
    belongs to nobody in particular.
    """

    model = Plan

    async def get_by_id(self, plan_id: uuid.UUID) -> Plan | None:
        return await self._first(self._select().where(Plan.id == plan_id))

    async def get_by_code(self, code: str) -> Plan | None:
        return await self._first(self._select().where(Plan.code == code.strip().lower()))

    async def list_plans(
        self,
        *,
        public_only: bool = True,
        active_only: bool = True,
        for_tenant: uuid.UUID | None = None,
    ) -> list[Plan]:
        """The catalogue, in the order a pricing page shows it.

        `public_only` excludes plans written for one customer. `active_only`
        excludes retired ones - which are kept rather than deleted, because
        subscriptions still point at them and their history has to keep meaning
        what it meant.

        `for_tenant` adds that one workspace's own custom plans to a public
        listing (ADR-113). Another workspace's custom plan is never included:
        the filter is on the plan's owner, not on anything the caller sends.
        """
        statement = self._select()
        if public_only:
            visible: ColumnElement[bool] = Plan.is_public.is_(True)
            if for_tenant is not None:
                visible = or_(
                    visible,
                    and_(Plan.scope == PlanScope.TENANT, Plan.tenant_id == for_tenant),
                )
            statement = statement.where(visible)
        if active_only:
            statement = statement.where(Plan.is_active.is_(True))
        return await self._all(statement.order_by(Plan.sort_order, Plan.price, Plan.name))


class SubscriptionRepository(TenantScopedRepository[Subscription]):
    """One workspace's subscription.

    Every read is scoped, including the one that fetches "the" subscription:
    the unique index guarantees there is at most one, and the tenant filter
    guarantees it is this workspace's.
    """

    model = Subscription

    def _tenant_filter(self) -> ColumnElement[bool]:
        return Subscription.tenant_id == self.tenant_id

    async def get(self) -> Subscription | None:
        return await self._first(self._select())

    async def lock(self) -> Subscription | None:
        """This workspace's subscription, row-locked and re-read.

        The last lock settlement takes before the offer or top-up it may
        grant (see `InvoiceSettlement.lock`). `FOR NO KEY UPDATE`, so an
        invoice being opened for this subscription elsewhere - whose foreign
        key takes a key-share lock on this row - is never blocked by it.
        """
        return await self._first(
            self._select().with_for_update(key_share=True).execution_options(populate_existing=True)
        )

    def create(
        self,
        *,
        plan_id: uuid.UUID,
        status: SubscriptionStatus,
        current_period_start: datetime,
        current_period_end: datetime,
        trial_ends_at: datetime | None = None,
        usage_period_end: datetime | None = None,
    ) -> Subscription:
        """A new subscription whose first usage cycle opens with its term.

        `usage_period_end` is the end of that first cycle - one month into a
        yearly term. Omitted, the cycle is the whole term, which is what a
        monthly term and a free plan's month are (ADR-116).
        """
        return self.add(
            Subscription(
                tenant_id=self.tenant_id,
                plan_id=plan_id,
                status=status,
                current_period_start=current_period_start,
                current_period_end=current_period_end,
                usage_period_start=current_period_start,
                usage_period_end=(
                    usage_period_end if usage_period_end is not None else current_period_end
                ),
                trial_ends_at=trial_ends_at,
            )
        )


class PlatformSubscriptionRepository(BaseRepository[Subscription]):
    """Subscriptions across every workspace, for platform reporting and sweeps.

    Deliberately not scoped, and deliberately a separate class. Nothing
    constructs it except the platform layer and the billing worker.
    """

    model = Subscription

    async def counts(self) -> list[SubscriptionCount]:
        """How many subscriptions are in each status, in `SubscriptionStatus` order.

        Sorted here rather than by `ORDER BY status`: a PostgreSQL enum sorts
        by the order its labels were added, which is history, not
        presentation (DB-015).
        """
        result = await self.session.execute(
            select(Subscription.status, func.count()).group_by(Subscription.status)
        )
        order = list(SubscriptionStatus)
        rows = sorted(result.all(), key=lambda row: order.index(row[0]))
        return [SubscriptionCount(status=row[0], count=int(row[1])) for row in rows]

    async def with_scheduled_change(self, *, limit: int) -> list[Subscription]:
        """Serving subscriptions with a plan change scheduled, for the owners' notices."""
        return await self._all(
            self._select()
            .where(
                Subscription.scheduled_plan_version_id.is_not(None),
                Subscription.status.in_([status.value for status in SERVING_STATUSES]),
            )
            .order_by(Subscription.current_period_end, Subscription.id)
            .limit(limit)
        )

    async def get_by_id(self, subscription_id: uuid.UUID | None) -> Subscription | None:
        """One subscription by its own id, across every workspace.

        Read by the dunning sweep, which starts from an invoice and needs the
        subscription behind it. Unscoped like the rest of this class, and
        reached only from the worker; a request-scoped caller uses
        `SubscriptionRepository`, which is bound to one tenant.

        Accepts None because `Invoice.subscription_id` is nullable - an invoice
        outlives the subscription it came from.
        """
        if subscription_id is None:
            return None
        return await self._first(self._select().where(Subscription.id == subscription_id))

    async def claim_by_id(
        self,
        subscription_id: uuid.UUID,
        *,
        now: datetime,
    ) -> Subscription | None:
        """Claim one still-due subscription, or find that somebody else has.

        The eligibility predicate is repeated here rather than trusted from the
        batch that produced the id. Between the batch and this call another
        worker may have rolled the row, and a roll moves `current_period_end`
        past `now` - so re-asking is what makes acting on it safe rather than a
        second roll of the same period (ADR-082).

        `SKIP LOCKED` and not a plain `FOR UPDATE`: a row somebody is already
        holding is somebody else's work, and waiting for it only to discover
        that is the lock convoy this design exists to avoid.
        """
        return await self._first(
            self._select()
            .where(Subscription.id == subscription_id)
            .where(Subscription.current_period_end <= now)
            .where(
                Subscription.status.in_(
                    [
                        SubscriptionStatus.TRIALING,
                        SubscriptionStatus.ACTIVE,
                        SubscriptionStatus.PAST_DUE,
                    ]
                )
            )
            .with_for_update(skip_locked=True)
        )

    async def claim_due(self, *, now: datetime, limit: int = 100) -> Sequence[Subscription]:
        """Claim subscriptions whose period has run out, for this worker alone.

        Terminal ones are excluded: a cancelled subscription's period ending is
        not an event, it is the past. The caller decides what "attention" means
        - ending a trial, rolling a period over - because those are different
        decisions and both are reached by the same query.

        **`FOR UPDATE ... SKIP LOCKED` is what makes a second billing worker
        useful rather than dangerous** (ADR-082). The subscription row is the
        consistency owner for everything a sweep does to a workspace - the
        invoice is one per `(tenant_id, period_start)`, the dunning transitions
        are columns on this row - so holding it is holding the right thing.
        Locked rows are skipped rather than waited for, which is the difference
        between two workers dividing a cohort and two workers taking turns.

        The lock lives until the caller's transaction ends, so a caller commits
        per claim. Holding a batch across a whole pass would put every claimed
        row behind the slowest one in it.

        Ordered by the oldest period end, so a backlog drains in the order
        customers have been waiting rather than in whatever order the planner
        finds convenient - and so a workspace cannot be perpetually last.

        **A deleted workspace is excluded here as well as at deletion time**,
        and the redundancy is the point. `WorkspaceLifecycle.delete` cancels the
        subscription, so in the ordinary case this filter never fires; it exists
        because "the customer must never be charged for a workspace they closed"
        is an invariant rather than a step, and a step can be missed. A row
        tombstoned by an operator's SQL, by a restore from an older backup, or
        by a future deletion path that forgets to cancel would otherwise keep
        rolling periods over and issuing invoices against a workspace nobody can
        open. The join costs one index lookup per claimed row on a sweep that
        runs every ten minutes.
        """
        statement = (
            self._select()
            .join(Tenant, Tenant.id == Subscription.tenant_id)
            .where(Tenant.deleted_at.is_(None))
            .where(Subscription.current_period_end <= now)
            .where(
                Subscription.status.in_(
                    [
                        SubscriptionStatus.TRIALING,
                        SubscriptionStatus.ACTIVE,
                        SubscriptionStatus.PAST_DUE,
                    ]
                )
            )
            .order_by(Subscription.current_period_end, Subscription.id)
            .limit(limit)
            .with_for_update(skip_locked=True, of=Subscription)
        )
        return await self._all(statement)

    @staticmethod
    def _usage_due(statement: Any, *, now: datetime) -> Any:
        """A usage cycle has ended inside a billing term that has not (ADR-116).

        Only inside the term: at the term's end the roll-over opens the next
        term *and* its first cycle, and a usage sweep acting there would open
        a cycle nobody has paid for. Serving statuses only - a suspended or
        ended workspace has no allowance to reset.
        """
        return (
            statement.where(Subscription.usage_period_end <= now)
            .where(Subscription.current_period_end > now)
            .where(Subscription.ended_at.is_(None))
            .where(
                Subscription.status.in_(
                    [
                        SubscriptionStatus.TRIALING,
                        SubscriptionStatus.ACTIVE,
                        SubscriptionStatus.PAST_DUE,
                    ]
                )
            )
        )

    async def claim_usage_due(self, *, now: datetime, limit: int = 100) -> Sequence[Subscription]:
        """Claim subscriptions whose monthly usage cycle has run out mid-term.

        The same `SKIP LOCKED` contract as `claim_due`, and the same subscription
        row, so a usage roll and a billing roll of one workspace serialise on it
        and each re-decides under the lock (ADR-082).
        """
        statement = self._usage_due(
            self._select()
            .join(Tenant, Tenant.id == Subscription.tenant_id)
            .where(Tenant.deleted_at.is_(None)),
            now=now,
        )
        return await self._all(
            statement.order_by(Subscription.usage_period_end, Subscription.id)
            .limit(limit)
            .with_for_update(skip_locked=True, of=Subscription)
        )

    async def claim_usage_by_id(
        self, subscription_id: uuid.UUID, *, now: datetime
    ) -> Subscription | None:
        """Re-claim one subscription whose usage cycle is still due, or nothing."""
        return await self._first(
            self._usage_due(
                self._select().where(Subscription.id == subscription_id), now=now
            ).with_for_update(skip_locked=True)
        )


class PlanVersionRepository(BaseRepository[PlanVersion]):
    """The immutable commercial terms of every plan (BILL-12).

    Platform-owned like `PlanRepository`: a version belongs to a plan, not to a
    workspace. Rows are inserted and read; nothing here updates one, and the
    table's trigger would refuse it if anything tried.
    """

    model = PlanVersion

    async def get_by_id(self, version_id: uuid.UUID) -> PlanVersion | None:
        return await self._first(self._select().where(PlanVersion.id == version_id))

    async def list_for_plan(self, plan_id: uuid.UUID) -> list[PlanVersion]:
        """Every version of one plan, newest first."""
        return await self._all(
            self._select()
            .where(PlanVersion.plan_id == plan_id)
            .order_by(PlanVersion.version.desc())
        )

    async def latest(self, plan_id: uuid.UUID) -> PlanVersion | None:
        """The highest-numbered version, whether or not it is in effect yet."""
        return await self._first(
            self._select()
            .where(PlanVersion.plan_id == plan_id)
            .order_by(PlanVersion.version.desc())
        )

    async def effective(self, plan_id: uuid.UUID, *, at: datetime) -> PlanVersion | None:
        """The version a *new* customer gets at `at`: the newest already in effect."""
        return await self._first(
            self._select()
            .where(PlanVersion.plan_id == plan_id)
            .where(PlanVersion.effective_at <= at)
            .order_by(PlanVersion.version.desc())
        )

    async def count_subscribers(self) -> dict[uuid.UUID, int]:
        """How many subscriptions each version governs, for the catalogue view."""
        result = await self.session.execute(
            select(Subscription.plan_version_id, func.count())
            .where(Subscription.plan_version_id.is_not(None))
            .group_by(Subscription.plan_version_id)
        )
        return {row[0]: int(row[1]) for row in result.all()}


class PlanPriceRepository(BaseRepository[PlanPrice]):
    """The prices of every plan version (ADR-116).

    Platform-owned like the versions they belong to. Rows are inserted and
    retired; their terms are never updated, and the table's trigger refuses it.
    """

    model = PlanPrice

    async def get_by_id(self, price_id: uuid.UUID) -> PlanPrice | None:
        return await self._first(self._select().where(PlanPrice.id == price_id))

    async def lock(self, price_id: uuid.UUID) -> PlanPrice | None:
        """One price, row-locked and re-read, for retiring it."""
        return await self._first(
            self._select()
            .where(PlanPrice.id == price_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def for_version(
        self, version_id: uuid.UUID, *, active_only: bool = False
    ) -> list[PlanPrice]:
        """A version's prices: shortest term first, then oldest first."""
        statement = self._select().where(PlanPrice.plan_version_id == version_id)
        if active_only:
            statement = statement.where(PlanPrice.retired_at.is_(None))
        return await self._all(
            statement.order_by(
                PlanPrice.billing_interval,
                PlanPrice.interval_count,
                PlanPrice.created_at,
                PlanPrice.id,
            )
        )

    async def for_versions(self, version_ids: Sequence[uuid.UUID]) -> list[PlanPrice]:
        """Every price of several versions at once, for a catalogue page."""
        if not version_ids:
            return []
        return await self._all(
            self._select()
            .where(PlanPrice.plan_version_id.in_(list(version_ids)))
            .order_by(
                PlanPrice.billing_interval,
                PlanPrice.interval_count,
                PlanPrice.created_at,
                PlanPrice.id,
            )
        )

    async def active_for_slot(
        self,
        version_id: uuid.UUID,
        *,
        interval: object,
        interval_count: int,
        currency: str,
    ) -> PlanPrice | None:
        """The one active price in a commercial slot, if there is one."""
        return await self._first(
            self._select()
            .where(PlanPrice.plan_version_id == version_id)
            .where(PlanPrice.billing_interval == interval)
            .where(PlanPrice.interval_count == interval_count)
            .where(PlanPrice.currency == currency)
            .where(PlanPrice.retired_at.is_(None))
        )

    async def references(self, price_id: uuid.UUID) -> dict[str, int]:
        """What still names a price: subscribers, scheduled changes, invoices, offers."""
        from app.modules.billing.models.custom_plan_offer import CustomPlanOffer
        from app.modules.billing.models.invoice import Invoice

        async def count(statement: object) -> int:
            return int(await self.session.scalar(statement) or 0)  # type: ignore[call-overload]

        return {
            "subscriptions": await count(
                select(func.count())
                .select_from(Subscription)
                .where(Subscription.plan_price_id == price_id)
            ),
            "scheduled_changes": await count(
                select(func.count())
                .select_from(Subscription)
                .where(Subscription.scheduled_plan_price_id == price_id)
            ),
            "invoices": await count(
                select(func.count()).select_from(Invoice).where(Invoice.plan_price_id == price_id)
            ),
            "offers": await count(
                select(func.count())
                .select_from(CustomPlanOffer)
                .where(CustomPlanOffer.plan_price_id == price_id)
            ),
        }


class PlanVersionMigrationRepository(BaseRepository[PlanVersionMigration]):
    """Cohort migrations between plan versions, applied at each renewal."""

    model = PlanVersionMigration

    async def live_from(self, version_id: uuid.UUID) -> PlanVersionMigration | None:
        """The migration still waiting to move subscribers off this version."""
        return await self._first(
            self._select()
            .where(PlanVersionMigration.from_version_id == version_id)
            .where(PlanVersionMigration.cancelled_at.is_(None))
        )

    async def list_for_plan(self, plan_id: uuid.UUID) -> list[PlanVersionMigration]:
        return await self._all(
            self._select()
            .where(PlanVersionMigration.plan_id == plan_id)
            .order_by(PlanVersionMigration.created_at.desc(), PlanVersionMigration.id.desc())
        )


class BillingAdjustmentRepository(BaseRepository[BillingAdjustment]):
    """Operator grants and waivers - service given without money, on record."""

    model = BillingAdjustment

    async def covering(
        self,
        *,
        subscription_id: uuid.UUID,
        at: datetime,
    ) -> BillingAdjustment | None:
        """A complimentary grant whose window contains `at`, if there is one."""
        return await self._first(
            self._select()
            .where(BillingAdjustment.subscription_id == subscription_id)
            .where(BillingAdjustment.kind == BillingAdjustmentKind.COMPLIMENTARY_GRANT)
            .where(BillingAdjustment.starts_at <= at)
            .where((BillingAdjustment.ends_at.is_(None)) | (BillingAdjustment.ends_at > at))
            .order_by(BillingAdjustment.starts_at.desc(), BillingAdjustment.id.desc())
        )
