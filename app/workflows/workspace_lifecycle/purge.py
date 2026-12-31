"""Erasing a deleted workspace's data once its retention window has passed.

Deletion is a tombstone: access stops and the rows stay. That is the right
*access-control* answer and it is not erasure, and calling it erasure is the
claim docs/SECURITY.md exists to avoid making. This is the other half - the
thing that makes "deleted" eventually mean "gone".

## The classification

Twenty-nine tables carry a `tenant_id`, and they do not all get the same
treatment. Sorting them is the whole design; the code below is the sorting made
executable.

**Erased.** The customer's business data - what the workspace was *for*.
Conversations and their messages, media rows, sentiment, contacts, leads and
their notes and activities, follow-ups, campaigns and their recipients, agents
and their tool grants, knowledge bases with their documents and chunks,
WhatsApp accounts, templates and inbound events, outbound email rows, and the
invitations that were never accepted. None of it answers a question anybody is
entitled to ask after the customer has gone and the window has passed.

**Kept, for ever.** `invoices`, `payments` - and `payment_events`, which hangs
off payments rather than off the tenant. These are accounting records. A tax
authority, a chargeback, a reconciliation against the processor's own ledger and
a dispute all arrive after a customer leaves, and all of them need the row. A
purge that took them would be destroying financial history to satisfy a
retention policy that nobody wrote down as requiring it.

`audit_logs` is kept for the same class of reason and a different one: it is the
record of who did what, including who deleted this workspace, and a purge that
erased it would erase its own justification. `subscriptions` stays because the
invoices reference it and an invoice whose plan cannot be resolved is a worse
record than one that can.

**Revoked, not merely deleted.** `payment_methods` holds a provider card token.
It is already revoked at deletion time by `WorkspaceLifecycle._wind_down_billing`,
which is the point at which it stops being usable; the rows are erased here.
`whatsapp_accounts` holds an encrypted access token and goes with the rest.

**Erased, after an anonymisation design was tried and rejected.**
`usage_events` and `analytics_events` are aggregate counters that also feed
platform-wide reporting, and the appealing idea is to detach them - set
`tenant_id` to NULL, keep the totals, lose the customer. Both columns are
`NOT NULL`, so that would need a migration making them nullable, and it would
buy a dashboard's historical continuity at the price of the invariant tenant
isolation actually rests on: *every tenant-scoped row has a tenant*. Two of the
highest-volume tables in the schema would gain a state in which a row belongs to
nobody, and every query over them would acquire a case it has never had to
handle. That is a bad trade for a reporting nicety, so the rows are erased with
the rest.

**The honest consequence**: platform-wide historical totals shift downward when
a purge runs, because the purged workspace's contribution goes with it. An
operator comparing last quarter's message count before and after a purge sees
different numbers. Recorded here rather than discovered later - if that matters
to the product, the fix is a periodic roll-up into a table with no `tenant_id`
at all, not a nullable one on these.

**Left alone.** `memberships` - already revoked at deletion, and the row is what
records who was in the workspace and when they were removed. It carries no
customer content.

## What this is not

It is not a right-to-erasure implementation for a *person*: that is an account
question, not a workspace one, and the two have different scopes. And it is not
a legal opinion. The retention window is a **product default**; whether it
satisfies any particular regulation is a question for somebody qualified to
answer it, and this module deliberately makes the policy configurable rather
than asserting that thirty days is correct.

## Idempotency

`tenants.purged_at` is the record. It is set in the same transaction as the
deletes, so a worker that dies halfway leaves the row unpurged and the whole
pass runs again - every statement here is a `DELETE ... WHERE tenant_id = ...`,
which is naturally idempotent, so re-running is safe rather than merely
tolerable.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditAction, AuditActorKind
from app.modules.audit.recorder import AuditTrail
from app.modules.workspaces.models.tenant import Tenant
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import observe_lifecycle_event

logger = get_logger(__name__)

# The default for `in_flight_grace`, matching `MEDIA_UPLOAD_GRACE_SECONDS`.
DEFAULT_IN_FLIGHT_GRACE = timedelta(seconds=900)

# Erased outright, in this order. Children before parents: these are real
# foreign keys, and most of them cascade - but relying on a cascade to erase
# customer data means the policy lives in the schema where nobody reviewing a
# retention question would look for it. Naming every table is what makes the
# classification auditable.
PURGED_TABLES: tuple[str, ...] = (
    # What an agent's tools were asked to do inside those turns (TOOL-12). It
    # carries no argument value - only which fields a call supplied - but it is
    # a statement about a workspace's own customers and conversations, and it
    # goes with them. Before `agent_turns` and `conversations`, both of which it
    # names.
    "tool_executions",
    # A record that an agent answered one customer message. It carries no
    # message text - only the id of the message it answered - but it is a
    # statement about what a workspace's customers said and when, and a
    # workspace exercising erasure is entitled to have that go with the
    # conversation rather than outlive it. Before `conversations`, which it
    # references.
    "agent_turns",
    "message_sentiments",
    "message_media",
    # Before `messages` and `conversations`, which they name with SET NULL
    # keys: deleted first, the actions the parents' deletes fire find nothing
    # to update (DB-002). Their lookups are indexed as well (migration 0075),
    # so the order is a saving, not the fix.
    # A campaign's test sends (PG-09): they name the test message (SET NULL),
    # the campaign and the contact. Before `messages`, like the recipients.
    "campaign_test_sends",
    "campaign_recipients",
    "follow_ups",
    # Runs of the automatic reminders (FUS-02): after the steps that name
    # them, before `conversations`, which each one names.
    "follow_up_sequence_runs",
    "messages",
    "conversations",
    # Meta's ids for template header files (HMR-02, HMT-02): they name a
    # campaign, a file and a connection, so before all three.
    "template_header_uploads",
    # The drafts an Idempotency-Key made (PG-08). Before `campaigns`, which
    # each one names.
    "campaign_create_keys",
    "campaigns",
    # Saved audience rules (PG-06). After `campaigns`, which name a segment
    # without a cascade; before `whatsapp_accounts`, which a segment may name.
    "campaign_segments",
    # A campaign's header files (HM-07): after `campaigns`, which name them,
    # and through the ledger like `message_media`, so their objects are
    # deleted once the rows are.
    "campaign_header_media",
    "lead_activities",
    "lead_notes",
    "leads",
    # How providers address a workspace's customers: phone numbers and
    # business-scoped ids today (ADR-118). Personal data, erased with the
    # contacts it belongs to. After `conversations` and `campaign_recipients`,
    # which name one; before `contacts`, which each one names.
    "contact_identities",
    # The history of that consent (FEB-19): who opted out or was re-admitted,
    # when and by whose hand. Personal data, erased with the contact and
    # before it.
    "contact_consent_events",
    # A person's marketing consent on each channel (ENT-19): personal data,
    # erased with the contact it belongs to and before it.
    "contact_channel_consents",
    "contacts",
    "document_chunks",
    # The knowledge-gap report (RQ-27): queries the model wrote from customers'
    # questions.
    "knowledge_search_gaps",
    # Indexing attempts, their errors and embedding identity. Between the chunks
    # that reference them and the documents they reference.
    "document_index_generations",
    "documents",
    "knowledge_bases",
    # The space the workspace's knowledge is queried in, and any embedding-model
    # switch under way (RQ-25). Names no other row.
    "workspace_embedding_spaces",
    "agent_tools",
    "agents",
    # The workspace's automatic follow-up reminders (FUS-01): a reminder's
    # instruction to the AI is the business's own wording, erased with it.
    "follow_up_settings",
    "whatsapp_events",
    "whatsapp_templates",
    "whatsapp_accounts",
    # An owner's choice of connections to keep at a capacity boundary, and the
    # reductions that disabled the others (ENT-14, ENT-15). Both name the
    # connections erased next; the audit trail keeps what was decided. Before
    # `channel_connections`.
    "channel_capacity_preselections",
    "channel_capacity_reductions",
    # The workspace's connections (ADR-117). A WhatsApp number's connection
    # goes with the number, by trigger; this is every other channel's, and the
    # statement that proves none is left.
    "channel_connections",
    "payment_methods",
    "tenant_invitations",
    "email_messages",
    # Aggregate counters. See the classification above for why these are erased
    # rather than detached from the workspace.
    "usage_events",
    "analytics_events",
)

# Named so the test that guards this classification can assert the partition is
# total: every tenant-scoped table is either purged or deliberately kept, and a
# table added later belongs to one list or the other before it can ship.
RETAINED_TABLES: frozenset[str] = frozenset(
    {
        "invoices",
        "payments",
        "subscriptions",
        # Financial records beside the invoices (BILL-15): a complimentary
        # grant or a waiver explains an invoice that was never paid, and an
        # incident is the record of a duplicate charge or a refused callback -
        # both are what a later dispute needs.
        "billing_adjustments",
        "billing_incidents",
        # Custom plans and top-ups (ADR-113). A custom plan is the terms its
        # subscription and invoices were sold at; a top-up product and every
        # purchase or grant of it are part of the same financial record.
        "plans",
        # A custom plan offer is the record of terms a customer was offered and
        # paid for (ADR-114).
        "custom_plan_offers",
        "topup_products",
        "topup_purchases",
        "audit_logs",
        "memberships",
        # Not erased by the purge because it *is* the purge's record of what it
        # still owes the object store: one row per customer file whose delete
        # has not yet been confirmed (MEDIA-07). Each row is removed once its
        # object is gone, so a fully purged workspace has none.
        "media_purge_objects",
        # The platform's count of Meta's moving 24-hour window per business
        # portfolio (LIM-03, ADR-146). A portfolio may be shared with other
        # workspaces, and erasing a purged workspace's last day would make
        # the shared window look emptier than Meta counts it. It holds only the
        # number a template went to, and the retention sweep deletes every row
        # after 48 hours, so a purged workspace keeps none past that.
        "business_initiated_sends",
    }
)

# What a purge may take, in place of the application's per-session bounds. A
# lock wait still ends - a purge blocked behind somebody else's transaction
# retries on the next pass rather than holding everything it has deleted.
PURGE_SESSION_BOUNDS: dict[str, str] = {
    "statement_timeout": "15min",
    "lock_timeout": "30s",
}

# The tables whose deletion also records what they leave in the object store.
MEDIA_TABLE = "message_media"
MEDIA_TABLES: frozenset[str] = frozenset({MEDIA_TABLE, "campaign_header_media"})

# Each of `MEDIA_TABLES` is deleted by this statement rather than the generic
# one, so the keys it held are recorded in the same transaction - taken from the
# rows the DELETE actually removed, not from a read beforehand that an upload
# could commit between. A key whose upload was still in flight is not deleted
# before `:deferred`; see `app.modules.media.models.media_purge`. `{table}` is one of
# `MEDIA_TABLES`, never a caller's value.
_MEDIA_WITH_LEDGER = """
    WITH gone AS (
        DELETE FROM {table} WHERE tenant_id = :tenant_id
        RETURNING storage_key, storage_state
    ),
    recorded AS (
        INSERT INTO media_purge_objects
            (id, tenant_id, storage_key, not_before, attempts, created_at, updated_at)
        SELECT gen_random_uuid(), CAST(:tenant_id AS uuid), storage_key,
               CASE WHEN storage_state = 'pending'
                    THEN CAST(:deferred AS timestamptz)
                    ELSE CAST(:now AS timestamptz) END,
               0, CAST(:now AS timestamptz), CAST(:now AS timestamptz)
        FROM gone
        WHERE storage_key IS NOT NULL
        ON CONFLICT (storage_key) DO NOTHING
        RETURNING 1
    )
    SELECT (SELECT count(*) FROM gone), (SELECT count(*) FROM recorded)
    """


# A knowledge document's uploaded originals (RQ-23) are named by its index
# generations, and owed a delete the same way: captured from the rows the
# DELETE removed. Written whole, so nothing in a write path is pending.
ORIGINALS_TABLE = "document_index_generations"
_ORIGINALS_WITH_LEDGER = """
    WITH gone AS (
        DELETE FROM document_index_generations WHERE tenant_id = :tenant_id
        RETURNING original_object_key
    ),
    recorded AS (
        INSERT INTO media_purge_objects
            (id, tenant_id, storage_key, not_before, attempts, created_at, updated_at)
        SELECT gen_random_uuid(), CAST(:tenant_id AS uuid), original_object_key,
               CAST(:now AS timestamptz), 0, CAST(:now AS timestamptz), CAST(:now AS timestamptz)
        FROM gone
        WHERE original_object_key IS NOT NULL
        ON CONFLICT (storage_key) DO NOTHING
        RETURNING 1
    )
    SELECT (SELECT count(*) FROM gone), (SELECT count(*) FROM recorded)
    """


@dataclass(frozen=True, slots=True)
class PurgeOutcome:
    """What one workspace's purge removed."""

    tenant_id: uuid.UUID
    rows_deleted: int
    objects_recorded: int = 0


class WorkspacePurgeService:
    """Erases the operational data of one already-deleted workspace."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        in_flight_grace: timedelta = DEFAULT_IN_FLIGHT_GRACE,
    ) -> None:
        self._session = session
        # How long a key whose upload was mid-write at the purge is left before
        # its delete: the upload grace reconciliation uses (ADR-087).
        self._in_flight_grace = in_flight_grace

    async def claim_due(self, *, now: datetime, limit: int = 20) -> list[Tenant]:
        """Workspaces whose retention has run out and that are not yet purged.

        `FOR UPDATE SKIP LOCKED`, matching every other sweep in this codebase:
        two workers divide the cohort rather than taking turns, and a row one is
        already erasing is skipped rather than waited for.

        The three predicates are the whole eligibility rule, and each is load
        bearing. `deleted_at IS NOT NULL` - only tombstoned workspaces are ever
        touched, so a live workspace cannot be reached by this code path
        whatever the other columns say. `purge_due_at <= now` - the retention
        window has passed. `purged_at IS NULL` - it has not already been done,
        which is the idempotency guard.
        """
        statement = (
            select(Tenant)
            .where(Tenant.deleted_at.is_not(None))
            .where(Tenant.purged_at.is_(None))
            .where(Tenant.purge_due_at.is_not(None))
            .where(Tenant.purge_due_at <= now)
            .order_by(Tenant.purge_due_at, Tenant.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self._session.execute(statement)).scalars())

    async def purge(self, tenant: Tenant, *, now: datetime | None = None) -> PurgeOutcome:
        """Erase one workspace's operational data.

        **Refuses anything that is not due**, and does so loudly rather than
        returning an empty outcome. Being asked to purge a live workspace is a
        defect in the caller, and the safe response to "erase this thing I
        should not be able to reach" is to refuse, not to do nothing quietly and
        let the next caller try again.

        Everything happens in the caller's transaction, `purged_at` included, so
        a crash halfway leaves the workspace unpurged and the pass repeats. Each
        statement is keyed on `tenant_id`, so a repeat is a no-op rather than an
        error, and no statement here can reach another workspace's rows.
        """
        moment = now if now is not None else datetime.now(UTC)
        if tenant.deleted_at is None:
            raise ValueError("Refusing to purge a workspace that is not deleted.")
        if tenant.purged_at is not None:
            # Already done. Not an error - two workers can legitimately reach
            # the same row through a race the lock resolves - but nothing to do.
            return PurgeOutcome(tenant_id=tenant.id, rows_deleted=0)
        if tenant.purge_due_at is None or tenant.purge_due_at > moment:
            raise ValueError("Refusing to purge a workspace before its retention has passed.")

        # The one unit of work allowed to outlast the application's session
        # bounds (DB-007): it erases a whole workspace in one transaction, which
        # is linear in what the workspace holds (DB-002) and so may take
        # minutes for a large one. `SET LOCAL` ends with this transaction.
        for setting, value in PURGE_SESSION_BOUNDS.items():
            await self._session.execute(text(f"SET LOCAL {setting} = '{value}'"))
        deleted = 0
        recorded = 0
        for table in PURGED_TABLES:
            if table == ORIGINALS_TABLE:
                gone, kept = (
                    await self._session.execute(
                        text(_ORIGINALS_WITH_LEDGER), {"tenant_id": tenant.id, "now": moment}
                    )
                ).one()
                deleted += int(gone)
                recorded += int(kept)
                continue
            if table in MEDIA_TABLES:
                gone, kept = (
                    await self._session.execute(
                        text(_MEDIA_WITH_LEDGER.format(table=table)),
                        {
                            "tenant_id": tenant.id,
                            "now": moment,
                            "deferred": moment + self._in_flight_grace,
                        },
                    )
                ).one()
                deleted += int(gone)
                recorded += int(kept)
                continue
            # Table names come from the module-level tuple above and never from
            # a caller, so the interpolation reaches only names written in this
            # file. The tenant id is bound.
            result = await self._session.execute(
                text(f"DELETE FROM {table} WHERE tenant_id = :tenant_id"),  # noqa: S608
                {"tenant_id": tenant.id},
            )
            # `CursorResult.rowcount`, which `Result` does not declare - a raw
            # `text()` DELETE always returns the cursor variant, and counting
            # what was erased is worth the narrowing.
            deleted += cast("CursorResult[Any]", result).rowcount or 0

        tenant.purged_at = moment
        AuditTrail(self._session).record(
            AuditAction.WORKSPACE_PURGED,
            actor=None,
            actor_kind=AuditActorKind.SYSTEM,
            target_type="tenant",
            target_id=tenant.id,
            # The slug, because this entry outlives everything that could be
            # joined to. Recorded with no `tenant_id` of its own: the workspace
            # it names has just had its data erased, and filing the record of
            # that erasure inside the workspace's own trail would be filing it
            # in the thing being erased.
            target_label=tenant.slug,
            meta={"rows_deleted": deleted, "objects_recorded": recorded},
        )
        await self._session.flush()

        observe_lifecycle_event(operation="workspace_purge", outcome="success")
        logger.info(
            "workspace.purged",
            extra={
                "event": "workspace.purged",
                "tenant_id": str(tenant.id),
                "rows_deleted": deleted,
            },
        )
        return PurgeOutcome(tenant_id=tenant.id, rows_deleted=deleted, objects_recorded=recorded)
