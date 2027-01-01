"""Opening, suspending, restoring and deleting a workspace.

Each of these reaches past the workspace: a creation starts a subscription, and
a workspace leaving service stops its campaigns and follow-ups and, when it is
deleted, the money. `WorkspaceService` keeps what only the workspace knows - its
rows, its owners, its lock.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditAction, AuditActorKind
from app.modules.audit.recorder import AuditTrail
from app.modules.billing.entitlements.workspace_allowance import WorkspaceEntitlementService
from app.modules.billing.models.payment_method import PaymentMethodStatus
from app.modules.billing.repositories.billing_repository import SubscriptionRepository
from app.modules.billing.repositories.payment_method_repository import PaymentMethodRepository
from app.modules.billing.services.subscription_service import (
    SubscriptionService,
    bootstrap_default_subscription,
)
from app.modules.campaigns.models.campaign import CampaignStopReason
from app.modules.campaigns.services.campaign_service import CampaignService
from app.modules.follow_ups.services.follow_up_service import FollowUpService
from app.modules.follow_ups.services.follow_up_settings_service import default_settings_row
from app.modules.identity.models.user import User
from app.modules.workspaces.access import find_active_membership, workspace_members
from app.modules.workspaces.models.enums import MembershipStatus, TenantRole, TenantStatus
from app.modules.workspaces.models.tenant import Tenant
from app.modules.workspaces.services.workspace_service import (
    WORKSPACE_DELETED,
    WorkspaceCreation,
    WorkspaceService,
)
from app.shared.config.settings import Settings
from app.shared.database import advisory_locks
from app.shared.exceptions import ConflictError, PermissionDeniedError
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import observe_lifecycle_event

logger = get_logger(__name__)

TENANT_SLUG_CONSTRAINT = "uq_tenants_slug"

# The advisory lock that serialises workspace creation per account, in its own
# namespace (`app.shared.database.advisory_locks`).
_WORKSPACE_CREATION_LOCK_NAMESPACE = advisory_locks.WORKSPACE_CREATION

# Stable machine-readable codes a client acts on, as `workspace_service`'s are.
WORKSPACE_ALREADY_SUSPENDED = "workspace_already_suspended"
WORKSPACE_NOT_SUSPENDED = "workspace_not_suspended"
WORKSPACE_LIMIT_REACHED = "workspace_limit_reached"
WORKSPACE_CONFIRMATION_INVALID = "workspace_confirmation_invalid"
# The workspace has no active owner. Raised by `restore`, which refuses to
# put an unadministrable workspace back into service, and answered by
# `repair_ownership`.
WORKSPACE_ORPHANED = "workspace_orphaned"


class WorkspaceLifecycle:
    """What happens around a workspace when it opens, pauses or closes.

    Not tenant-scoped at construction, and owns no transaction, both for
    `WorkspaceService`'s reasons. **No method here takes a tenant id from a
    request body**, and none should be given one.
    """

    def __init__(self, session: AsyncSession, *, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._workspaces = WorkspaceService(session, settings=settings)

    async def create(
        self, *, owner: User, name: str, slug: str, timezone: str
    ) -> WorkspaceCreation:
        """Open a new workspace with this person as its owner.

        The operation registration always performed and nothing else could, and
        the absence is what stranded Google-first accounts: `_enrol` creates an
        account with no workspace on purpose - Google supplies no business name
        and a slug invented from a display name is a trap - and until now the
        only route that created a workspace also created an account, so such a
        person held a valid session, an empty workspace list and no way out
        except being invited somewhere (ADR-047). This is the way out.

        **Three rows or none.** The tenant, the owner membership and the
        subscription are one unit of work inside a savepoint. A workspace
        without its owner membership is the unrecoverable state this whole
        module exists to prevent, and creating one and then failing would
        manufacture it.

        The savepoint is what makes the slug race answerable. A failed statement
        aborts its transaction in PostgreSQL, so without one the conflict could
        not be returned - the session would already be poisoned. Only the slug
        constraint is translated; any other integrity error stays a 500 and
        therefore stays visible as a defect.

        How many workspaces this account may own comes from its plan; see
        :meth:`_require_workspace_allowance`.
        """
        await self._require_workspace_allowance(owner)

        try:
            async with self._session.begin_nested():
                creation = await self._create(owner=owner, name=name, slug=slug, timezone=timezone)
        except IntegrityError as error:
            if TENANT_SLUG_CONSTRAINT in str(error.orig):
                observe_lifecycle_event(operation="workspace_create", outcome="conflict")
                raise ConflictError("That workspace address is already in use.") from error
            raise

        observe_lifecycle_event(operation="workspace_create", outcome="success")
        return creation

    async def _create(
        self, *, owner: User, name: str, slug: str, timezone: str
    ) -> WorkspaceCreation:
        creation = await self._workspaces.open(owner=owner, name=name, slug=slug, timezone=timezone)
        tenant = creation.tenant
        # The owner's follow-up card opens on, WhatsApp, one reminder after
        # five minutes (FUS-01).
        self._session.add(default_settings_row(tenant.id))
        await self._session.flush()

        await bootstrap_default_subscription(
            self._session,
            tenant_id=tenant.id,
            settings=self._settings,
        )

        AuditTrail(self._session, tenant_id=tenant.id).record(
            AuditAction.WORKSPACE_CREATED,
            actor=owner,
            actor_kind=AuditActorKind.USER,
            target_type="tenant",
            target_id=tenant.id,
            target_label=tenant.slug,
            meta={"slug": tenant.slug},
        )
        logger.info(
            "workspace.created",
            extra={
                "event": "workspace.created",
                "tenant_id": str(tenant.id),
                "user_id": str(owner.id),
            },
        )
        return creation

    async def _require_workspace_allowance(self, owner: User) -> None:
        """Refuse a creation the account's plan does not allow.

        Two ceilings, and they are different kinds of thing. The **plan limit**
        is what the product sells, resolved across every workspace this person
        owns by `WorkspaceEntitlementService`. The **safety limit** is a
        technical backstop against an empty catalogue or a plan edited to
        unlimited by mistake; a customer should never meet it, and one who does
        has found a defect rather than an upsell.

        **The lock, not the count, is what stops a concurrent bypass.** Two
        simultaneous creations both read "four owned, limit five" and both
        proceed, which is the classic check-then-act, and no amount of care in
        the count fixes it. Serialising on the *account* is what does: an
        advisory lock keyed by the owner's id, held until this request commits,
        so the second creation reads the state the first one left. It is keyed
        on the user rather than on a tenant because the limit is the user's -
        there is no tenant yet to lock, which is the whole difficulty with
        enforcing a per-account limit at creation time.

        `pg_advisory_xact_lock` rather than a row lock: `users` is the row that
        would otherwise be locked, and locking a user row for the duration of a
        workspace creation would serialise it against every other write to that
        account. The advisory lock namespaces the contention to exactly this
        operation, and PostgreSQL releases it at commit or rollback with no
        cleanup path to get wrong.
        """
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(:namespace, :key)"),
            {
                # A fixed namespace so this lock cannot collide with another
                # advisory lock in the system, and the low 31 bits of the user
                # id as the key. A collision between two *different* accounts
                # costs one of them a short wait and nothing else, which is why
                # a truncated id is acceptable here and would not be if the
                # lock were protecting correctness between them.
                "namespace": _WORKSPACE_CREATION_LOCK_NAMESPACE,
                "key": owner.id.int & 0x7FFFFFFF,
            },
        )

        allowance = await WorkspaceEntitlementService(
            self._session,
            settings=self._settings,
        ).allowance(user=owner)

        if not allowance.allowed:
            observe_lifecycle_event(operation="workspace_create", outcome="conflict")
            logger.info(
                "workspace.entitlement_refused",
                extra={
                    "event": "workspace.entitlement_refused",
                    "user_id": str(owner.id),
                    "owned": allowance.owned,
                    "limit": allowance.limit,
                    "plan_code": allowance.plan_code,
                },
            )
            raise ConflictError(
                "This account's plan does not allow another workspace.",
                error_code=WORKSPACE_LIMIT_REACHED,
                # The two numbers a client needs to render the message, and
                # nothing else about the subscription: what a person pays, when
                # they renew and which provider holds their card are not this
                # endpoint's to disclose.
                details={"limit": allowance.limit, "owned": allowance.owned},
            )

        ceiling = self._settings.absolute_workspace_safety_limit
        if allowance.owned >= ceiling:
            observe_lifecycle_event(operation="workspace_create", outcome="conflict")
            logger.warning(
                # Warning, not info: a customer reaching this means either an
                # abuse pattern or a plan limit that is not doing its job.
                "workspace.safety_ceiling_reached",
                extra={
                    "event": "workspace.safety_ceiling_reached",
                    "user_id": str(owner.id),
                    "owned": allowance.owned,
                },
            )
            raise ConflictError(
                "This account cannot create further workspaces.",
                error_code=WORKSPACE_LIMIT_REACHED,
                details={"limit": ceiling, "owned": allowance.owned},
            )

    async def delete(
        self,
        *,
        tenant_id: uuid.UUID,
        actor: User,
        confirmation: str,
    ) -> Tenant:
        """Tombstone a workspace at its owner's request.

        **Soft, not hard, and the foreign keys are the argument.** Twenty-nine
        tables reference `tenants` and twenty-eight of them cascade, so a
        ``DELETE FROM tenants`` would take the invoices and the payments with
        it. Destroying financial records to satisfy a button is not a trade
        anybody would authorise if asked, and nobody would be asked - it would
        simply happen. `deleted_at` keeps every row addressable for the
        accounting, tax and dispute questions that arrive after a customer
        leaves, and `Tenant.is_active` already treats a tombstoned workspace as
        dead, so access stops at the same instant either way.

        **Access ends immediately.** `get_active_workspace` refuses a tenant
        that is not active on the very next request, and the memberships are
        revoked here as well - belt and braces, and it is what makes the
        workspace disappear from everybody's switcher rather than lingering as
        an entry that 403s.

        **Nobody's account is touched.** Not the owner's, not any member's.
        Sessions are left alone deliberately: a colleague signed in to three
        workspaces should not be signed out of the other two because this one
        closed, and there is nothing to revoke - authorization re-reads the
        tenant on every request, so the tokens simply stop opening this door.

        **Erasure follows, on a schedule.** `purge_due_at` is stamped here from
        `WORKSPACE_DELETION_RETENTION_DAYS`, and `PurgeWorker` erases the
        operational data once that deadline passes - conversations, messages,
        contacts, agents, knowledge, campaigns and the objects behind them.
        Invoices, payments and the audit trail are deliberately kept; see
        `WorkspacePurgeService` for the classification and its reasoning.

        Between the two the workspace is unreachable and its data is intact,
        which is the window in which somebody who deleted the wrong workspace
        can be helped (docs/RUNBOOK.md).

        The confirmation is checked here rather than in the schema, because the
        value it must equal is the workspace's own slug and a schema cannot see
        the workspace. A frontend modal is not a control: this route is
        reachable with curl.
        """
        tenant = await self._workspaces.lock_live(tenant_id)

        if confirmation.strip().lower() != tenant.slug:
            # Same shape whichever way it is wrong, and never echoing what was
            # sent. It is not a secret - the caller can read the slug from
            # `/auth/me` - but reflecting caller input into an error message is
            # a habit worth not having.
            raise ConflictError(
                "The confirmation does not match this workspace's address.",
                error_code=WORKSPACE_CONFIRMATION_INVALID,
            )

        actor_membership = await find_active_membership(
            self._session, actor.id, tenant_id=tenant.id
        )
        if actor_membership is None or actor_membership.role is not TenantRole.TENANT_OWNER:
            raise PermissionDeniedError("Only a workspace owner can delete it.")

        moment = datetime.now(UTC)

        # Billing first, and inside the same transaction as the tombstone. The
        # ordering matters in one direction only: if the cancellation fails the
        # whole request rolls back and the workspace is still open, which is the
        # safe failure. A tombstone that committed while the subscription stayed
        # live would be the unsafe one - a workspace nobody can open, still
        # renewing.
        billing = await self._wind_down_billing(tenant=tenant, actor=actor, now=moment)

        tenant.deleted_at = moment
        # Stamped now rather than computed at purge time, so the retention a
        # customer was promised on the day they left is the one they get, and
        # an operator shortening the setting cannot retroactively erase data
        # sooner than it was due.
        tenant.purge_due_at = moment + timedelta(
            days=self._settings.workspace_deletion_retention_days
        )
        for membership in await workspace_members(
            self._session, include_revoked=False, tenant_id=tenant.id
        ):
            membership.status = MembershipStatus.REVOKED
            membership.revoked_at = moment
            membership.revoked_by_id = actor.id
        await self._stop_automated_messages(
            tenant_id=tenant.id,
            reason="The workspace was deleted.",
            campaign_reason=CampaignStopReason.WORKSPACE_DELETED,
            actor=actor,
            actor_kind=AuditActorKind.USER,
        )
        await self._session.flush()

        AuditTrail(self._session, tenant_id=tenant.id).record(
            AuditAction.WORKSPACE_DELETED,
            actor=actor,
            actor_kind=AuditActorKind.USER,
            target_type="tenant",
            target_id=tenant.id,
            # The slug, because `audit_logs.tenant_id` is `SET NULL` on delete
            # and this entry has to stay readable if the row ever does go.
            target_label=tenant.slug,
            meta={"slug": tenant.slug, **billing},
        )
        observe_lifecycle_event(operation="workspace_delete", outcome="success")
        logger.info(
            "workspace.deleted",
            extra={
                "event": "workspace.deleted",
                "tenant_id": str(tenant.id),
                "user_id": str(actor.id),
            },
        )
        return tenant

    async def _wind_down_billing(
        self,
        *,
        tenant: Tenant,
        actor: User,
        now: datetime,
    ) -> dict[str, Any]:
        """Stop the money before the workspace goes, and say what was stopped.

        **The invariant**: a customer is never charged for a renewal belonging
        to a workspace they closed. Two things enforce it, and both are here
        because either alone is a single point of failure.

        **Cancel the subscription, immediately.** Not `cancel_at_period_end`,
        which is the right default when somebody merely stops wanting a plan -
        they keep what they paid for and the workspace stays open until the
        period ends. Deletion is different: access ends *now*, so leaving the
        subscription serving until the period boundary would mean a live
        subscription attached to a workspace nobody can open, and the sweep
        would roll it over on schedule. `immediately=True` sets
        `current_period_end` to this moment, which is also what stops usage
        counting against an allowance the workspace no longer has.

        **Revoke every saved card.** This is the part that reaches outside the
        subscription row, and it is worth being exact about what "the provider"
        means here, because the shape is not the one a Stripe-shaped system has.
        **There is no provider-side subscription object in this architecture**:
        `Subscription.provider_reference` is declared and never written by any
        code path, and the Paymob client exposes checkout, a saved-card charge,
        an inquiry and a refund - no subscription resource and no cancellation
        endpoint. Wasla *is* the recurring engine: the sweep issues an invoice
        and `RecurringService` debits a stored token. So the thing that can
        still take money after this request is the token, and revoking it is
        the cancellation - there is no remote object to call `DELETE` on, and a
        method here that pretended to make one would be inventing an API.

        Revocation is local and therefore cannot fail halfway or time out,
        which is why there is no cancellation-pending state: the ambiguous
        outcome that state exists to represent cannot arise. If a provider that
        does hold its own subscriptions is added later, this is the seam - it
        becomes an await, it can fail, and *then* it needs a pending state and
        a retry. Until then, one would be a mechanism with nothing to do.

        Returns what happened, for the audit entry. A workspace on the free
        plan and a workspace on a paid one both delete successfully, and an
        operator reading the trail afterwards needs to know which this was.
        """
        summary: dict[str, Any] = {
            "subscription_cancelled": False,
            "payment_methods_revoked": 0,
        }

        subscriptions = SubscriptionRepository(self._session, tenant_id=tenant.id)
        subscription = await subscriptions.get()
        if subscription is not None and not subscription.is_terminal:
            # `SubscriptionService.cancel` refuses a terminal subscription, and
            # refusing here would mean a workspace whose plan had already
            # expired could not be deleted at all. Already-cancelled is the
            # outcome this wants, so it is not an error to find it.
            await SubscriptionService(
                self._session,
                tenant_id=tenant.id,
                settings=self._settings,
            ).cancel(immediately=True, now=now, actor=actor)
            summary["subscription_cancelled"] = True
            summary["subscription_status_was"] = subscription.status.value

        revoked = 0
        for method in await PaymentMethodRepository(
            self._session, tenant_id=tenant.id
        ).list_active():
            method.status = PaymentMethodStatus.REVOKED
            method.revoked_at = now
            method.is_default = False
            revoked += 1
        summary["payment_methods_revoked"] = revoked
        await self._session.flush()

        observe_lifecycle_event(
            operation="workspace_billing_wind_down",
            outcome="success",
        )
        logger.info(
            "workspace.billing_wound_down",
            extra={
                "event": "workspace.billing_wound_down",
                "tenant_id": str(tenant.id),
                "subscription_cancelled": summary["subscription_cancelled"],
                "payment_methods_revoked": revoked,
            },
        )
        return summary

    async def suspend(
        self,
        *,
        tenant_id: uuid.UUID,
        actor: User,
        reason: str | None = None,
    ) -> Tenant:
        """Stop serving a workspace, reversibly. Platform staff only.

        `TenantStatus.SUSPENDED` has existed since the first tenancy migration
        and nothing has ever written it, so the state was declared and
        unreachable. This is what reaches it.

        The customer's data, memberships, subscription and number claims are all
        left exactly as they are. Suspension says "we have stopped serving this
        workspace", which is what an operator needs during an abuse
        investigation or a payment dispute, and it says nothing else - undoing
        it with :meth:`restore` returns the workspace to precisely the state it
        was in.

        Sessions are deliberately **not** revoked. A membership in a suspended
        workspace stops authorising on the next request because
        `get_active_workspace` reads `Tenant.is_active`, so nothing has to
        expire - and bumping `token_version` would sign those people out of
        every *other* workspace they belong to, which is a punishment aimed at
        the wrong people. The account remains usable; only this workspace stops.
        """
        tenant = await self._workspaces.require(tenant_id)
        if tenant.deleted_at is not None:
            raise ConflictError(
                "That workspace has been deleted.",
                error_code=WORKSPACE_DELETED,
            )
        if tenant.status is TenantStatus.SUSPENDED:
            raise ConflictError(
                "That workspace is already suspended.",
                error_code=WORKSPACE_ALREADY_SUSPENDED,
            )

        tenant.status = TenantStatus.SUSPENDED
        await self._stop_automated_messages(
            tenant_id=tenant.id,
            reason="The workspace was suspended.",
            campaign_reason=CampaignStopReason.WORKSPACE_SUSPENDED,
            actor=actor,
            actor_kind=AuditActorKind.PLATFORM_STAFF,
        )
        await self._session.flush()

        AuditTrail(self._session, tenant_id=tenant.id).record(
            AuditAction.WORKSPACE_SUSPENDED,
            actor=actor,
            actor_kind=AuditActorKind.PLATFORM_STAFF,
            target_type="tenant",
            target_id=tenant.id,
            target_label=tenant.slug,
            # An operator's own words about why. Bounded by the schema, and it
            # is the one field here a person types - so it is recorded as given
            # and never interpreted.
            meta={"reason": reason} if reason else None,
        )
        observe_lifecycle_event(operation="workspace_suspend", outcome="success")
        logger.info(
            "workspace.suspended",
            extra={
                "event": "workspace.suspended",
                "tenant_id": str(tenant.id),
                "actor_id": str(actor.id),
            },
        )
        return tenant

    async def _stop_automated_messages(
        self,
        *,
        tenant_id: uuid.UUID,
        reason: str,
        campaign_reason: CampaignStopReason,
        actor: User,
        actor_kind: AuditActorKind,
    ) -> None:
        """Stop the automated messages a workspace leaving service still holds.

        **Campaigns are paused**, in this same transaction, with the reason and
        one audit entry each naming who changed the workspace (CMP-02). They
        stay paused if the workspace is restored: an admin reschedules them.
        The campaign worker re-reads the workspace before every recipient and
        is the authoritative guard, as the follow-up dispatch is below.

        The first of two guards (PD-TOOLS-06). A follow-up an agent scheduled is
        a WhatsApp message to a real customer, waiting on a timer, and a
        workspace the platform has stopped serving must not send one. Cancelling
        here is what stops the rows waiting; `FollowUpService.dispatch` re-reads
        the workspace immediately before every send and is the authoritative
        guard, because a transition landing after the sweep has claimed a row
        cannot be seen by this one.

        Only what an agent scheduled. A colleague's own follow-up is their work
        and is not a decision this should take for them.
        """
        await CampaignService(session=self._session, tenant_id=tenant_id).pause_unserved_campaigns(
            reason=campaign_reason, actor=actor, actor_kind=actor_kind
        )
        cancelled = await FollowUpService(
            session=self._session,
            tenant_id=tenant_id,
        ).cancel_agent_follow_ups(reason=reason)
        if cancelled:
            logger.info(
                "workspace.automated_messages_cancelled",
                extra={
                    "event": "workspace.automated_messages_cancelled",
                    "tenant_id": str(tenant_id),
                    "cancelled": cancelled,
                },
            )

    async def restore(self, *, tenant_id: uuid.UUID, actor: User) -> Tenant:
        """Return a suspended workspace to service. Platform staff only.

        The exact inverse of :meth:`suspend` and nothing more. It does not
        resurrect anything: no session is reinstated, because none was revoked;
        no membership is restored, because none was withdrawn. People who could
        use the workspace before can use it again on their next request, and
        anybody who lost access for a different reason - removed by an
        administrator, disabled at the platform - stays without it.

        A **deleted** workspace is not restorable here. Deletion is the
        customer's decision and this is platform tooling; undoing it would let
        staff reopen a business relationship the customer ended. Reversing a
        deletion made in error is an operator action against the database, with
        the deliberation that implies (docs/RUNBOOK.md).
        """
        tenant = await self._workspaces.require(tenant_id)
        if tenant.deleted_at is not None:
            raise ConflictError(
                "That workspace has been deleted and cannot be restored here.",
                error_code=WORKSPACE_DELETED,
            )
        if tenant.status is not TenantStatus.SUSPENDED:
            raise ConflictError(
                "That workspace is not suspended.",
                error_code=WORKSPACE_NOT_SUSPENDED,
            )

        # Restoring a workspace with no owner would put the invalid state back:
        # ACTIVE, and unadministrable, because inviting an owner, changing the
        # plan and closing the workspace are all owner-only. The suspension is
        # what represents "this needs a person before it can serve again", and
        # lifting it without one would make that representation a lie.
        #
        # Read under the lock rather than off an unlocked count: `repair_ownership`
        # takes the same lock, so an operator assigning an owner and an operator
        # restoring cannot interleave into a restore that observed the assignment
        # a moment before it was rolled back.
        owners = await self._workspaces.lock_active_owners(tenant.id)
        if not owners:
            raise ConflictError(
                "That workspace has no owner. Assign one before restoring it.",
                error_code=WORKSPACE_ORPHANED,
            )

        tenant.status = TenantStatus.ACTIVE
        await self._session.flush()

        AuditTrail(self._session, tenant_id=tenant.id).record(
            AuditAction.WORKSPACE_RESTORED,
            actor=actor,
            actor_kind=AuditActorKind.PLATFORM_STAFF,
            target_type="tenant",
            target_id=tenant.id,
            target_label=tenant.slug,
        )
        observe_lifecycle_event(operation="workspace_restore", outcome="success")
        logger.info(
            "workspace.restored",
            extra={
                "event": "workspace.restored",
                "tenant_id": str(tenant.id),
                "actor_id": str(actor.id),
            },
        )
        return tenant
