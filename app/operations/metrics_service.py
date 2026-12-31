"""The exposition an operator's scraper reads.

Three sources, assembled here because a scraper wants one document:

1. **This process's own registry** — HTTP rate and latency, dependency
   readiness, unhandled errors. Ordinary in-process counters.
2. **Redis counters** — job outcomes and provider calls, written by whichever
   process did the work. The worker serves no HTTP by design, so this is how
   its numbers reach a scrape (ADR-069).
3. **Redis state, read live** — queue depth, in-flight, delayed, dead-letter
   depth, the age of the oldest waiting job, and whether each worker kind has
   beaten recently. These are *gauges of what is true now*, so reading them at
   scrape time is both simpler and more honest than having a worker publish
   them on a timer.

**Redis being down must not empty the page.** A scrape that answers 503 during
the exact outage an operator is investigating is worse than one that answers
with the half it can still see, so a failure collecting the Redis half is
logged and dropped, and the in-process half is served regardless. The absence
of the queue gauges is itself the signal - a scraper alerting on
`absent(wasla_queue_pending_jobs)` learns that Redis is unreachable, which is
the same thing it needed to know.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.pool import QueuePool

from app.modules.agents.repositories.agent_turn_repository import (
    STRANDED_TURN_AFTER,
    EngagedTurnSweep,
    ExpiredHoldSweep,
    LostTurnSweep,
    OwedReleaseSweep,
)
from app.modules.billing.entitlements.entitlement_service import DEFAULT_AI_TURN_HOLD_TTL
from app.modules.campaigns.repositories.campaign_repository import DueCampaignClaim
from app.modules.channels.gateway.policy import ChannelState
from app.modules.channels.gateway.registry import default_registry
from app.modules.channels.repositories.capacity_census import ChannelCapacityCensus
from app.modules.channels.repositories.channel_capacity_repository import (
    PlatformCapacityReductionRepository,
)
from app.modules.channels.repositories.channel_event_repository import InboundEventSweep
from app.modules.channels.repositories.channel_repository import ConnectionHealthCensus
from app.modules.channels.services.business_initiated_ledger import utilisation_census
from app.modules.conversations.repositories.conversation_repository import (
    UnresolvedOutboundDirectory,
)
from app.modules.media.repositories.media_purge_repository import MediaPurgeLedger
from app.modules.media.repositories.media_repository import PlatformMediaRepository
from app.modules.media.rules.media_horizons import claim_lease, release_horizon, unclaimed_horizon
from app.modules.rag.repository import IndexingBacklog, IndexingSweep
from app.modules.rag.workers.ingestion_recovery import unindexed_since
from app.operations.backup_status import read_backup_status
from app.shared.channel import Channel
from app.shared.config.settings import Settings
from app.shared.database.session import Database
from app.shared.jobs.heartbeat import heartbeat_key
from app.shared.jobs.queue import QUEUES, ReliableQueue
from app.shared.observability.logging import get_logger
from app.shared.observability.metrics import (
    REGISTRY,
    MetricsRegistry,
    render_gauge_lines,
    render_histogram_lines,
)
from app.shared.observability.telemetry import (
    REDIS_COUNTERS,
    REDIS_HISTOGRAMS,
    read_redis_counters,
    read_redis_histograms,
)
from app.shared.openai.embedding_space import EmbeddingSpace
from app.workers.runner import ALL_KINDS
from app.workflows.inbound_messages.recovery_worker import unprocessed_since

logger = get_logger(__name__)

# The four depth gauges, as (metric, help, the `QueueSnapshot` field it reads).
# A table rather than four near-identical blocks: the only thing that differs
# between them is which number is being published.
DEPTH_GAUGES: tuple[tuple[str, str, str], ...] = (
    ("wasla_queue_pending_jobs", "Jobs waiting to be reserved.", "pending"),
    (
        "wasla_queue_inflight_jobs",
        "Jobs a worker has claimed and not yet finished.",
        "inflight",
    ),
    ("wasla_queue_delayed_jobs", "Jobs waiting for a retry to come due.", "delayed"),
    (
        "wasla_queue_dead_letter_jobs",
        "Jobs that stopped being retried and are waiting for an operator.",
        "dead_lettered",
    ),
    (
        "wasla_queue_expired_reservations",
        "In-flight jobs whose worker has stopped renewing their lease.",
        "expired",
    ),
)


# Which process's pool a sample describes. Two values, ever.
#
# The label exists because this metric would otherwise lie by omission. `/metrics`
# is served by the API, and `AsyncEngine.pool` is a *process-local* object: the
# API can see its own pool and has no way at all to see the worker's. A series
# named `wasla_db_pool_checked_out` with no label reads as "the deployment's
# database pool", which is the one thing it is not. With the role on it, the
# absence of `process_role="worker"` is visible rather than implied, and the
# worker's samples can be added later without renaming anything (ADR-069 puts
# the worker's numbers in Redis, but a pool is a level rather than a total and
# a stale level is worse than a missing one). See ADR-085.
API_ROLE: Final = "api"

# How long a live campaign may stay due before it counts as stuck (CMP-23):
# a sweep runs every fifteen seconds, and a lease is five minutes.
STUCK_CAMPAIGN_AFTER: Final = timedelta(minutes=15)

# `pool.overflow()` is deliberately not published. Its value is
# `open_connections - pool_size`, so it reads `-5` on a cold pool of five and
# an operator alerting on "overflow above zero" would be alerting on warmth.
# What saturation actually needs is `checked_out` against `size + max_overflow`,
# and all three of those are published below.
POOL_GAUGES: Final[tuple[tuple[str, str], ...]] = (
    (
        "wasla_db_pool_checked_out",
        "Pooled database connections currently held by application code.",
    ),
    (
        "wasla_db_pool_checked_in",
        "Pooled database connections open and idle.",
    ),
    (
        "wasla_db_pool_size",
        "Connections this process's pool keeps before it overflows.",
    ),
    (
        "wasla_db_pool_max_overflow",
        "Connections this process may open beyond the pool size.",
    ),
)


@dataclass(frozen=True, slots=True)
class QueueSnapshot:
    """What one queue looks like at this instant."""

    name: str
    pending: int
    inflight: int
    delayed: int
    dead_lettered: int
    expired: int
    oldest_pending_age_seconds: float | None


class MetricsService:
    """Collects and renders the operational exposition."""

    def __init__(
        self,
        redis: Redis | None,
        *,
        registry: MetricsRegistry = REGISTRY,
        backup_status_path: str | None = None,
        database: Database | None = None,
        space: EmbeddingSpace | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._redis = redis
        # For the horizons the stranded-media gauge measures against, which are
        # derived from this deployment's own timeouts (`media_horizons`).
        self._settings = settings
        # The space this deployment queries in, so documents embedded in any
        # other one can be counted as needing a re-index (RAG-06).
        self._space = space
        self._registry = registry
        self._backup_status_path = backup_status_path
        self._database = database

    async def render(self, *, now: datetime | None = None) -> str:
        lines = await self._external(now=now)
        lines.extend(self._pool_lines())
        lines.extend(self._backup_lines(now=now))
        lines.extend(await self._database_health_lines())
        lines.extend(await self._consistency_lines())
        lines.extend(await self._messaging_lines(now=now))
        lines.extend(await self._media_lines(now=now))
        lines.extend(await self._entitlement_lines(now=now))
        lines.extend(await self._campaign_lines(now=now))
        return self._registry.render(extra=lines)

    async def _campaign_lines(self, *, now: datetime | None) -> list[str]:
        """Campaigns that should be sending and are not (CMP-23).

        A scheduled or running campaign whose moment came more than
        `STUCK_CAMPAIGN_AFTER` ago and that no sweep has taken since - its
        `next_send_at` (or, never claimed, `scheduled_at`) stays in the past.
        A sweep that runs moves it forward at once, to a lease or to the rate's
        next slot; a reading above zero is a campaign worker that is not
        running or cannot claim. `CampaignsStuck` alerts on it.

        No labels: which campaign is the database's question.
        """
        database = self._database
        if database is None:
            return []
        moment = now or datetime.now(UTC)
        try:
            async with database.session() as session:
                count, oldest = await DueCampaignClaim(session).stuck(
                    before=moment - STUCK_CAMPAIGN_AFTER, now=moment
                )
                utilisation = await utilisation_census(session, at=moment)
        except Exception:
            logger.warning(
                "metrics.campaign_read_failed",
                extra={"event": "metrics.campaign_read_failed"},
            )
            return []
        lines: list[str] = []
        for name, help_text, value in (
            (
                "wasla_campaigns_stuck",
                "Scheduled or running campaigns overdue for a sweep by more than fifteen minutes.",
                float(count),
            ),
            (
                "wasla_campaigns_stuck_oldest_age_seconds",
                "How long the most overdue campaign has waited for a sweep.",
                oldest,
            ),
        ):
            lines.extend(render_gauge_lines(name, help_text, [({}, value)]))
        # How full the business portfolios' moving 24 hours are (LIM-07): a
        # count of portfolios per bucket, never a portfolio's identity.
        # `PortfolioLimitReached` alerts on the `>=100` bucket.
        lines.extend(
            render_gauge_lines(
                "wasla_portfolio_limit_utilisation",
                "Business portfolios by the share of Meta's messaging limit their last day used.",
                [({"bucket": bucket}, float(count)) for bucket, count in utilisation.items()],
            )
        )
        return lines

    async def _entitlement_lines(self, *, now: datetime | None) -> list[str]:
        """AI turn holds and channel capacity across the deployment (ADR-131).

        **Open holds, and those past their TTL.** A hold is spoken-for
        allowance; one older than `AI_TURN_HOLD_TTL_SECONDS` has stopped
        counting by the clock and the billing sweep should have released it.
        Any that stay open past the TTL say the sweep is not running -
        `AITurnHoldsStuck`.

        **Workspaces over their channel capacity**, from the capacity census
        (`ChannelCapacityCensus`): a reduction in its grace, a suspended
        workspace on the default plan (ENT-16), or - if neither explains it -
        a defect the invariants name. **Open reductions**, in their grace.

        No labels: which workspace is the operator's question, answered by the
        platform summary. Failures are swallowed like every database gauge.
        """
        database = self._database
        if database is None:
            return []
        moment = now or datetime.now(UTC)
        default_plan_code = self._settings.default_plan_code if self._settings else None
        ttl = timedelta(
            seconds=(
                self._settings.ai_turn_hold_ttl_seconds
                if self._settings
                else DEFAULT_AI_TURN_HOLD_TTL.total_seconds()
            )
        )
        try:
            async with database.session() as session:
                holds, stale = await ExpiredHoldSweep(session).open_holds(now=moment, ttl=ttl)
                over = await ChannelCapacityCensus(
                    session, default_plan_code=default_plan_code
                ).over_limit_workspaces(now=moment)
                reductions = await PlatformCapacityReductionRepository(session).open_count()
        except Exception:
            logger.warning(
                "metrics.entitlement_read_failed",
                extra={"event": "metrics.entitlement_read_failed"},
            )
            return []
        lines: list[str] = []
        for name, help_text, value in (
            ("wasla_ai_turn_holds_open", "AI turns holding the allowance now.", float(holds)),
            (
                "wasla_ai_turn_holds_past_ttl",
                "Open AI turn holds older than their TTL, which the billing sweep releases.",
                float(stale),
            ),
            (
                "wasla_channel_capacity_over_limit_workspaces",
                "Workspaces holding more channel connections than their capacity in force.",
                float(over),
            ),
            (
                "wasla_channel_capacity_reductions_open",
                "Channel capacity reductions in their grace.",
                float(reductions),
            ),
        ):
            lines.extend(render_gauge_lines(name, help_text, [({}, value)]))
        return lines

    async def _media_lines(self, *, now: datetime | None) -> list[str]:
        """The two media backlogs that must drain to zero (MEDIA-15).

        **Stranded attachments** - unresolved past the horizon an attempt, or a
        queued job, can legitimately take (MEDIA-03). The recovery sweep
        finishes these within a minute, so a reading that stays above zero is
        a sweep that is not running or cannot finish, and every such file is a
        conversation whose reply is held.

        **Agent turns the media release owed that nobody took up**. Every file
        is final, the turn is recorded, and no agent worker has adopted it
        within the release horizon - Redis refused the job, or a process died
        before publishing it. The recovery sweep republishes these each pass,
        so a reading that stays above zero is a queue still refusing, or no
        agent worker consuming, and each is a conversation whose reply is held.

        **Object deletes a workspace purge still owes** (MEDIA-07). A key is
        owed until the store confirms the object is gone; the age of the
        oldest is what says a store has been refusing deletes, as against a
        key merely waiting out its in-flight grace.

        No labels, for the reason every gauge here has none: *which* workspace
        is a question for the database, not a time series per customer.
        """
        database = self._database
        if database is None:
            return []
        moment = now or datetime.now(UTC)
        lines: list[str] = []
        try:
            async with database.session() as session:
                owed, owed_age = await MediaPurgeLedger(session).backlog(now=moment)
                stranded: tuple[int, float] | None = None
                releases: tuple[int, float] | None = None
                if self._settings is not None:
                    stranded = await PlatformMediaRepository(session).stranded_backlog(
                        claimed_before=moment - claim_lease(self._settings),
                        created_before=moment - unclaimed_horizon(self._settings),
                        now=moment,
                    )
                    releases = await OwedReleaseSweep(session).backlog(
                        older_than=moment - release_horizon(self._settings), now=moment
                    )
        except Exception:
            logger.warning(
                "metrics.media_read_failed",
                extra={"event": "metrics.media_read_failed"},
            )
            return []

        gauges: list[tuple[str, str, float]] = [
            (
                "wasla_media_purge_deletes_owed",
                "Object deletes a workspace purge recorded and the store has not yet confirmed.",
                float(owed),
            ),
            (
                "wasla_media_purge_deletes_oldest_age_seconds",
                "Age of the oldest object delete a workspace purge still owes.",
                owed_age,
            ),
        ]
        if stranded is not None:
            gauges.extend(
                [
                    (
                        "wasla_media_stranded",
                        "Unresolved attachments past the longest a live attempt or job can take.",
                        float(stranded[0]),
                    ),
                    (
                        "wasla_media_stranded_oldest_age_seconds",
                        "How long the oldest stranded attachment has gone without an attempt.",
                        stranded[1],
                    ),
                ]
            )
        if releases is not None:
            gauges.extend(
                [
                    (
                        "wasla_media_release_owed",
                        "Agent turns released by media that no agent worker took up in time.",
                        float(releases[0]),
                    ),
                    (
                        "wasla_media_release_owed_oldest_age_seconds",
                        "How long ago the oldest of those turns was released.",
                        releases[1],
                    ),
                ]
            )
        for name, help_text, value in gauges:
            lines.extend(render_gauge_lines(name, help_text, [({}, value)]))
        return lines

    async def _messaging_lines(self, *, now: datetime | None) -> list[str]:
        """The two messaging backlogs nobody could previously see.

        **Inbound events still owing work.** A webhook that could not reach
        Redis stored the message, answered `200` and told nothing to answer it,
        and no number anywhere said how many of those there were (MSG-02). The
        cutoff is the sweeper's own, imported rather than restated, so an
        operator alerting on a backlog and a sweeper draining one are looking
        at the same set - two independently chosen thresholds would make the
        alert fire on work the sweeper considers in flight.

        **Outbound sends whose outcome is unknown.** `docs/WHATSAPP.md`
        promised these were "shown to a person"; nothing showed them to anybody
        (MSG-11). They are deliberately never resolved automatically, which is
        exactly why they have to be counted: a design that refuses to guess is
        only honest if somebody is told there is something to decide.

        No labels on any of the four. A tenant id here would be one time series
        per customer, and *which* workspace is a question for the operator
        command and the database - the alert fires on whether there is a
        backlog at all.

        **By channel, and by connection health** (OMNI-021). The inbound
        backlog is also split by `channel`, and connections are counted by
        `channel`, `status` and `health` - every label a closed enum value, so
        the cardinality is fixed however many workspaces connect. A connection
        whose credential the provider refused reads `health="auth_failed"`
        until a send succeeds on it again.

        Failures are swallowed and logged, like every other database-backed
        gauge here: losing the whole scrape because one count timed out is a
        worse outcome than losing this one, and during the outage that produced
        the backlog it is the most likely thing to time out.
        """
        database = self._database
        if database is None:
            return []
        moment = now or datetime.now(UTC)
        try:
            async with database.session() as session:
                inbound, inbound_age = await InboundEventSweep(session).backlog(
                    older_than=unprocessed_since(moment)
                )
                inbound_by_channel = await InboundEventSweep(session).backlog_by_channel(
                    older_than=unprocessed_since(moment)
                )
                connections = await ConnectionHealthCensus(session).counts()
                outbound, outbound_age = await UnresolvedOutboundDirectory(session).backlog()
                indexing: IndexingBacklog = await IndexingSweep(session).backlog(
                    now=moment,
                    unindexed_before=unindexed_since(moment),
                    space=self._space,
                )
                stranded, stranded_age = await EngagedTurnSweep(session).backlog(
                    older_than=moment - STRANDED_TURN_AFTER
                )
                unclaimed: tuple[int, float] | None = None
                if self._settings is not None:
                    unclaimed = await LostTurnSweep(session).backlog(
                        older_than=moment - release_horizon(self._settings), now=moment
                    )
        except Exception:
            logger.warning(
                "metrics.messaging_read_failed",
                extra={"event": "metrics.messaging_read_failed"},
            )
            return []

        lines: list[str] = []
        if unclaimed is not None:
            # Customer messages owed a turn that no worker has taken up (ARCH-02).
            for name, help_text, value in (
                (
                    "wasla_agent_turns_unclaimed",
                    "Agent turns owed to customers that no agent worker took up in time.",
                    float(unclaimed[0]),
                ),
                (
                    "wasla_agent_turns_unclaimed_oldest_age_seconds",
                    "How long the oldest of those customers has been waiting.",
                    unclaimed[1],
                ),
            ):
                lines.extend(render_gauge_lines(name, help_text, [({}, value)]))
        for name, help_text, value in (
            (
                "wasla_unprocessed_inbound_events",
                "Stored inbound events whose agent or media handoff never reached a queue.",
                float(inbound),
            ),
            (
                "wasla_unprocessed_inbound_oldest_age_seconds",
                "Age of the oldest inbound event still owing work.",
                inbound_age,
            ),
            (
                "wasla_unresolved_outbound_messages",
                "Sends Meta may have delivered, whose outcome is unknown.",
                float(outbound),
            ),
            (
                "wasla_oldest_unresolved_outbound_age_seconds",
                "Age of the oldest send whose outcome is unknown.",
                outbound_age,
            ),
            (
                "wasla_pending_documents",
                "Uploaded documents that are committed and not yet searchable.",
                float(indexing.unindexed),
            ),
            (
                "wasla_oldest_pending_document_age_seconds",
                "Age of the oldest document still waiting to be indexed.",
                indexing.oldest_unindexed_seconds,
            ),
            # The indexing state machine, whole (RAG-05). Generations a worker
            # holds, and how long the oldest has been held: a claim is renewed
            # every batch, so one held far past its lease is a worker that died
            # and a sweep that is not reclaiming it.
            (
                "wasla_documents_processing",
                "Document indexing attempts a worker currently holds.",
                float(indexing.processing),
            ),
            (
                "wasla_oldest_processing_document_age_seconds",
                "How long the longest-held indexing attempt has gone since its claim was renewed.",
                indexing.oldest_processing_seconds,
            ),
            (
                "wasla_documents_retry_waiting",
                "Documents waiting out the backoff after a transient indexing failure.",
                float(indexing.retry_waiting),
            ),
            (
                "wasla_documents_serving",
                "Documents with an active, searchable generation.",
                float(indexing.serving),
            ),
            # Terminal, and split, because an operator does different things
            # about each: a permanent failure is a key, a model or a document to
            # fix; an exhausted one is an outage that outlasted the budget.
            (
                "wasla_documents_indexing_failed",
                "Documents whose latest indexing attempt failed permanently.",
                float(indexing.failed),
            ),
            (
                "wasla_documents_indexing_exhausted",
                "Documents whose latest indexing attempt spent its retry budget.",
                float(indexing.exhausted),
            ),
            (
                "wasla_documents_stale_embedding",
                "Documents served from an embedding space other than the configured one.",
                float(indexing.stale_embedding),
            ),
            (
                "wasla_knowledge_duplicate_documents",
                "Ready documents whose exact text another ready document of the workspace holds.",
                float(indexing.duplicate_documents),
            ),
            (
                "wasla_knowledge_unreachable_workspaces",
                "Workspaces with ready documents and no answering agent able to search them.",
                float(indexing.unreachable_workspaces),
            ),
            # Customer messages an agent engaged a provider for and never
            # finished - never retried, because a reply may already be out
            # (AI-09). Counted only past the longest a healthy turn takes, so a
            # turn in flight right now is not an alert.
            (
                "wasla_agent_turns_engaged_unfinished",
                "Agent turns engaged longer than any healthy turn takes, and never finished.",
                float(stranded),
            ),
            (
                "wasla_oldest_engaged_agent_turn_age_seconds",
                "Age of the oldest agent turn engaged past that threshold.",
                stranded_age,
            ),
            # An embedding-model switch (RQ-25): across every workspace with one
            # under way, ready documents holding a shadow of their current text
            # over ready documents. 1 when none is under way. Tenant-free.
            (
                "wasla_rag_space_coverage_ratio",
                "Share of ready documents with a shadow, across workspaces mid-switch.",
                indexing.switch_coverage,
            ),
            # Ready documents whose PDF extraction flagged lines it may have
            # re-ordered (RQ-04, FX-4.4): re-upload candidates.
            (
                "wasla_knowledge_bidi_warning_documents",
                "Ready documents whose extraction flagged possibly re-ordered lines.",
                float(indexing.bidi_warning_documents),
            ),
        ):
            lines.extend(render_gauge_lines(name, help_text, [({}, value)]))
        lines.extend(
            render_gauge_lines(
                "wasla_rag_shadow_generations",
                "Shadow generations of embedding-model switches, by state.",
                [
                    ({"state": state}, float(indexing.shadow_generations.get(state, 0)))
                    for state in ("pending", "processing", "shadow", "failed")
                ],
            )
        )
        lines.extend(
            render_gauge_lines(
                "wasla_unprocessed_inbound_events_by_channel",
                "Stored inbound events still owing work, by channel.",
                [
                    ({"channel": channel}, float(count))
                    for channel, count in inbound_by_channel.items()
                ],
            )
        )
        lines.extend(
            render_gauge_lines(
                "wasla_channel_connections",
                "Connections by channel, status and provider health.",
                [
                    ({"channel": channel, "status": status, "health": health}, float(count))
                    for channel, status, health, count in connections
                ],
            )
        )
        # Whether each channel the model knows is operational, paused or has no
        # adapter (OMNI-031): a pause is configuration, and an operator should
        # see it without reading the environment. One series per channel.
        registry = default_registry()
        lines.extend(
            render_gauge_lines(
                "wasla_channel_state",
                "Whether each channel is operational, paused or unavailable (1 = current state).",
                [
                    (
                        {"channel": channel.value, "state": state.value},
                        float(registry.state_for(channel) is state),
                    )
                    for channel in Channel
                    for state in ChannelState
                ],
            )
        )
        return lines

    async def _consistency_lines(self) -> list[str]:
        """Invariants counted at scrape time, so a violation is alertable.

        One today: **active workspaces with no active owner**. Every code path
        that could produce one is supposed to prevent it - the tenant lock in
        `WorkspaceService`, the last-owner refusals in `MembershipService`, the
        automatic suspension in `AccountService._withdraw_memberships` - and
        this is what notices when one of them stops working, or when somebody
        produces the state with SQL.

        Counted rather than derived from an event, and that is the point: an
        event tells you a path you instrumented was taken, and a count tells you
        the state of the world however it got there. A defect nobody thought of
        does not emit an event.

        No labels at all. The number of offending workspaces is what an alert
        fires on; *which* ones is a question for the audit log and the database,
        where an identifier is appropriate. A tenant id here would be a time
        series per customer.

        Failures are swallowed and logged. A scrape that raises publishes
        nothing, and losing every other metric because one consistency query
        timed out is a worse outcome than losing this one.
        """
        database = self._database
        if database is None:
            return []
        try:
            async with database.session() as session:
                offenders = await session.scalar(text("""
                        SELECT count(*) FROM tenants t
                        WHERE t.status = 'active'
                          AND t.deleted_at IS NULL
                          AND NOT EXISTS (
                              SELECT 1 FROM memberships m
                              WHERE m.tenant_id = t.id
                                AND m.status = 'active'
                                AND m.role = 'tenant_owner'
                          )
                        """))
        except Exception:
            logger.warning(
                "metrics.consistency_read_failed",
                extra={"event": "metrics.consistency_read_failed"},
            )
            return []

        return render_gauge_lines(
            "wasla_orphaned_workspaces",
            "Active workspaces with no active owner. Should always be zero.",
            [({}, float(offenders or 0))],
        )

    async def _database_health_lines(self) -> list[str]:
        """The server's own view of this database, read at the moment of the scrape.

        The pool gauges say how this process uses its connections; these say
        what PostgreSQL is doing with all of them (DB-023): how many sessions
        are open against `max_connections`, how many are waiting on a lock, how
        old the oldest open transaction is, how many deadlocks it has broken,
        and how large the database and the dead tuples of its busiest tables
        have grown. Read through the application's own pool and identity - no
        exporter, no second credential. The runtime role sees every session's
        existence, and the state and wait of the sessions it owns, which are
        the application's; `docs/OBSERVABILITY.md` says what a deployment that
        also wants the migration and backup sessions grants.

        `table` is a fixed list of five, not whatever tables exist.
        """
        database = self._database
        if database is None:
            return []
        try:
            async with database.session() as session:
                activity = (await session.execute(text(DATABASE_ACTIVITY_SQL))).one()
                database_row = (await session.execute(text(DATABASE_TOTALS_SQL))).one()
                dead = (
                    await session.execute(
                        text(DEAD_TUPLES_SQL), {"tables": list(DEAD_TUPLE_TABLES)}
                    )
                ).all()
        except Exception:
            logger.warning(
                "metrics.database_health_read_failed",
                extra={"event": "metrics.database_health_read_failed"},
            )
            return []

        total, active, idle_in_transaction, lock_waiting, oldest, maximum = activity
        deadlocks, size = database_row
        lines: list[str] = []
        lines.extend(
            render_gauge_lines(
                "wasla_db_connections",
                "Sessions open against this database, by state.",
                [
                    ({"state": "all"}, float(total)),
                    ({"state": "active"}, float(active)),
                    ({"state": "idle_in_transaction"}, float(idle_in_transaction)),
                ],
            )
        )
        for name, help_text, value in (
            (
                "wasla_db_max_connections",
                "The server's max_connections, the ceiling wasla_db_connections approaches.",
                float(maximum),
            ),
            (
                "wasla_db_lock_waiting_sessions",
                "Sessions currently waiting to acquire a lock.",
                float(lock_waiting),
            ),
            (
                "wasla_db_oldest_transaction_age_seconds",
                "Age of the oldest open transaction in this database.",
                float(oldest),
            ),
            ("wasla_db_size_bytes", "Size of this database on disk.", float(size)),
        ):
            lines.extend(render_gauge_lines(name, help_text, [({}, value)]))
        lines.extend(
            _counter(
                "wasla_db_deadlocks_total",
                "Deadlocks PostgreSQL detected and broke in this database since stats reset.",
                [({}, float(deadlocks))],
            )
        )
        lines.extend(
            render_gauge_lines(
                "wasla_db_dead_tuples",
                "Dead row versions awaiting vacuum, on the busiest tables.",
                [({"table": str(table)}, float(count)) for table, count in dead],
            )
        )
        return lines

    def _pool_lines(self) -> list[str]:
        """This process's connection pool, read at the moment of the scrape.

        A level rather than a total, so it is read live like the queue depths
        above rather than published on a timer. The numbers come from
        `QueuePool`'s documented methods - `checkedout`, `checkedin`, `size` -
        and nothing here reaches into the pool's internals; a pool class that
        does not offer them (a `NullPool` under a test, a `StaticPool`) simply
        publishes nothing, which is the honest answer to "how full is a pool
        that does not queue".

        `max_overflow` comes from the application's own settings rather than
        from the pool, because `QueuePool` keeps it private and the deployment
        is where the number was decided anyway.
        """
        database = self._database
        if database is None:
            return []
        try:
            pool = database.engine.pool
            if not isinstance(pool, QueuePool):
                return []
            values = {
                "wasla_db_pool_checked_out": float(pool.checkedout()),
                "wasla_db_pool_checked_in": float(pool.checkedin()),
                "wasla_db_pool_size": float(pool.size()),
                "wasla_db_pool_max_overflow": float(database.max_overflow),
            }
        except Exception:
            logger.warning(
                "metrics.pool_read_failed",
                extra={"event": "metrics.pool_read_failed"},
            )
            return []

        lines: list[str] = []
        for name, help_text in POOL_GAUGES:
            lines.extend(
                render_gauge_lines(name, help_text, [({"process_role": API_ROLE}, values[name])])
            )
        return lines

    def _backup_lines(self, *, now: datetime | None) -> list[str]:
        """What the backup process last wrote down, if this deployment mounts it.

        Synchronous and file-backed rather than a counter, because the process
        that knows the answer has already exited by the time anybody scrapes -
        see `app/operations/backup_status.py`. Absent when no path is configured
        or no status has been written: a missing series says "this deployment
        cannot tell you", which is a truer alert than a zero.
        """
        if not self._backup_status_path:
            return []
        status = read_backup_status(self._backup_status_path)
        if status is None:
            return []

        lines: list[str] = []
        age = status.age_seconds(now=now)
        if status.last_success_at is not None:
            lines.extend(
                render_gauge_lines(
                    "wasla_backup_last_success_timestamp_seconds",
                    "When a backup last reached its off-host destination.",
                    [({}, status.last_success_at.timestamp())],
                )
            )
        if age is not None:
            lines.extend(
                render_gauge_lines(
                    "wasla_backup_age_seconds",
                    "How long since a backup last reached its off-host destination.",
                    [({}, age)],
                )
            )
        lines.extend(
            _counter(
                "wasla_backup_failures_total",
                "Backup runs that did not produce a durable off-host copy.",
                # `stage` is a bounded set the script chooses: dump, validate,
                # upload, retention. Never a message, never a bucket name.
                [({"stage": status.failed_stage or "none"}, float(status.failures_total))],
            )
        )
        return lines

    async def snapshot(self, *, now: datetime | None = None) -> list[QueueSnapshot]:
        """Every queue's depths, for the exposition and for an operator command."""
        redis = self._redis
        if redis is None:
            return []
        moment = now or datetime.now(UTC)
        snapshots: list[QueueSnapshot] = []
        for name, namespace in QUEUES.items():
            queue = ReliableQueue(redis, namespace=namespace)
            snapshots.append(
                QueueSnapshot(
                    name=name,
                    pending=await queue.depth(),
                    inflight=await queue.inflight_depth(),
                    delayed=await queue.delayed_depth(),
                    dead_lettered=await queue.failed_depth(),
                    expired=await queue.expired_depth(now=moment),
                    oldest_pending_age_seconds=await queue.oldest_pending_age_seconds(now=moment),
                )
            )
        return snapshots

    async def _external(self, *, now: datetime | None) -> list[str]:
        redis = self._redis
        if redis is None:
            return []
        lines: list[str] = []
        try:
            lines.extend(await self._counter_lines(redis))
            lines.extend(await self._histogram_lines(redis))
            lines.extend(await self._queue_lines(now=now))
            lines.extend(await self._heartbeat_lines(redis))
        except Exception:
            # Deliberately broad, and deliberately not re-raised. See the
            # module docstring: half an exposition beats a 503 during an
            # incident, and an absent series is itself alertable.
            logger.warning(
                "metrics.collection_failed",
                extra={"event": "metrics.collection_failed"},
            )
        return lines

    async def _counter_lines(self, redis: Redis) -> list[str]:
        collected = await read_redis_counters(redis)
        lines: list[str] = []
        for metric, (help_text, _) in REDIS_COUNTERS.items():
            lines.extend(_counter(metric, help_text, collected.get(metric, [])))
        return lines

    async def _histogram_lines(self, redis: Redis) -> list[str]:
        """Provider latency, counted by whichever process made the call.

        Rendered even when empty, so the exposition carries the `# HELP` and
        `# TYPE` for a distribution this process may never have observed - a
        deployment whose API has taken no payment still publishes the metric
        the worker fills in.
        """
        collected = await read_redis_histograms(redis)
        lines: list[str] = []
        for metric, (help_text, _, bounds) in REDIS_HISTOGRAMS.items():
            lines.extend(
                render_histogram_lines(metric, help_text, bounds, collected.get(metric, []))
            )
        return lines

    async def _queue_lines(self, *, now: datetime | None) -> list[str]:
        snapshots = await self.snapshot(now=now)
        lines: list[str] = []
        for name, help_text, field in DEPTH_GAUGES:
            lines.extend(
                render_gauge_lines(
                    name,
                    help_text,
                    [({"queue": item.name}, float(getattr(item, field))) for item in snapshots],
                )
            )
        # Only the queues that have something waiting. An empty queue has no
        # oldest job, and publishing zero for one would read as "nothing has
        # been waiting long" - a claim about latency rather than about
        # emptiness, and the one an alert would act on.
        lines.extend(
            render_gauge_lines(
                "wasla_queue_oldest_pending_age_seconds",
                "How long the job at the head of the queue has been waiting.",
                [
                    ({"queue": item.name}, item.oldest_pending_age_seconds)
                    for item in snapshots
                    if item.oldest_pending_age_seconds is not None
                ],
            )
        )
        return lines

    async def _heartbeat_lines(self, redis: Redis) -> list[str]:
        """Whether each worker kind has beaten inside its expiry.

        Read from the same keys `worker-health` reads, deliberately: a second
        heartbeat system would be a second thing to keep true, and the point of
        publishing this is that the container probe and the alert agree.
        """
        samples: list[tuple[dict[str, str], float]] = []
        for kind in ALL_KINDS:
            alive = await redis.exists(heartbeat_key(kind))
            samples.append(({"kind": kind}, 1.0 if alive else 0.0))
        return render_gauge_lines(
            "wasla_worker_heartbeat_alive",
            "Whether a worker kind has refreshed its liveness key inside its expiry.",
            samples,
        )


# The tables whose bloat is worth a series (DB-020, DB-011): the conversation
# row every message rewrites, the two fastest-growing logs, and the ledger.
DEAD_TUPLE_TABLES: Final = ("conversations", "messages", "whatsapp_events", "invoices", "payments")

# Every session counts towards the total, this one included - it holds a slot
# like any other. The scrape's own session is left out of the rest: it is
# always active, and its transaction is always young.
DATABASE_ACTIVITY_SQL: Final = """
    SELECT count(*),
           count(*) FILTER (WHERE state = 'active' AND pid <> pg_backend_pid()),
           count(*) FILTER (WHERE state LIKE 'idle in transaction%'),
           count(*) FILTER (WHERE wait_event_type = 'Lock'),
           coalesce(max(extract(epoch FROM clock_timestamp() - xact_start))
                    FILTER (WHERE pid <> pg_backend_pid()), 0),
           current_setting('max_connections')::int
      FROM pg_stat_activity
     WHERE datname = current_database()
"""
DATABASE_TOTALS_SQL: Final = """
    SELECT deadlocks, pg_database_size(current_database())
      FROM pg_stat_database WHERE datname = current_database()
"""
DEAD_TUPLES_SQL: Final = """
    SELECT relname, n_dead_tup FROM pg_stat_user_tables
     WHERE schemaname = current_schema() AND relname = ANY(:tables)
     ORDER BY relname
"""


def _counter(
    name: str,
    help_text: str,
    samples: list[tuple[dict[str, str], float]],
) -> list[str]:
    """Render Redis-held totals as a counter rather than a gauge.

    Separate from `render_gauge_lines` only in the `# TYPE` line, which is what
    tells a scraper it may compute a rate and expect a reset when Redis is
    flushed or restored.
    """
    lines = render_gauge_lines(name, help_text, samples)
    lines[1] = f"# TYPE {name} counter"
    return lines


__all__ = ["API_ROLE", "DEPTH_GAUGES", "POOL_GAUGES", "MetricsService", "QueueSnapshot"]
