"""The operator's view of the queues, and the only way back out of one.

A command rather than an HTTP endpoint, and that is the decision rather than an
omission (ADR-071). Replay puts work back on a queue; on the agent queue that
work ends in a message to somebody's customer. An endpoint for it would need a
platform role, a rate limit, an audit trail and a story about what a tenant may
replay, and none of that is worth building before anybody has needed it once.
A command reachable only by whoever can already exec into the worker container
has exactly the audience this should have.

    docker compose exec worker python -m app.workers.queues status
    docker compose exec worker python -m app.workers.queues dead-letters agent
    docker compose exec worker python -m app.workers.queues replay ingestion
    docker compose exec worker python -m app.workers.queues replay agent --force --dry-run
    docker compose exec worker python -m app.workers.queues unprocessed-inbound
    docker compose exec worker python -m app.workers.queues unindexed-documents
    docker compose exec worker python -m app.workers.queues failed-documents
    docker compose exec worker python -m app.workers.queues stale-embeddings
    docker compose exec worker python -m app.workers.queues reindex-stale-embeddings --dry-run
    docker compose exec worker python -m app.workers.queues reindex-document <workspace> <document>
    docker compose exec worker python -m app.workers.queues backfill-normalised-content --dry-run
    docker compose exec worker python -m app.workers.queues backfill-source-keys --dry-run
    docker compose exec worker python -m app.workers.queues reindex-all --rate 5 [--after <id>]
    docker compose exec worker python -m app.workers.queues embedding-switch status
    docker compose exec worker python -m app.workers.queues unresolved-sends

The database-backed commands are here because this is where an operator already
looks when work is not moving. Each answers a question the deployment previously
had no way to ask: what inbound did we store and never process, what did somebody
upload that is still not searchable - and why (RAG-01) - which documents are
served from an embedding model this deployment no longer queries with (RAG-06),
and what did we send that we cannot account for. The two re-index commands are
the only writers among them, and re-indexing never takes knowledge away: a
document keeps serving its current generation until the new one publishes.

**Replay is never automatic, and never bulk by default.** A dead-lettered job
is one the system decided it could not finish; putting it back is a judgement
about why it failed, and a loop that made that judgement on its own would turn
a provider outage into the same jobs failing round and round for ever.

**Replay refuses the agent queue unless forced.** Ingestion and media are
idempotent - re-running replaces a document's chunks, and a file already read
is not read again - so replaying one costs a round trip. An agent turn is not,
so `--force` exists because an operator who has read the conversation may know
better, and it says so out loud.

**And an uncertain record is never replayed by default, on any queue.** The
queue gate above asks whether this *queue* is safe; it cannot ask whether a
particular *record* is, and a dead-letter list mixing ordinary `provider_error`
failures with `uncertain_delivery` ones used to be replayable only as a whole.
That is the worst possible moment for it - a long mixed list is what a provider
outage produces - and `uncertain_delivery` means precisely "a customer may
already have this reply" (WQ-06). Recovering the ordinary failures no longer
takes the uncertain ones with them:

    replay agent --force --dry-run          # look first
    replay agent --force                    # the ordinary ones
    replay agent --force --include-uncertain --job-id <id>   # one, deliberately
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

import app.db.models  # noqa: F401 - registers every table
from app.bootstrap.wiring import install as install_ports
from app.modules.channels.repositories.whatsapp_repository import InboundEventSweep
from app.modules.conversations.repositories.conversation_repository import (
    UnresolvedOutboundDirectory,
)
from app.modules.rag.ingestion.generation_terms import TRIGGER_REINDEX, TRIGGER_STALE_EMBEDDING
from app.modules.rag.ingestion.queue import IngestionQueue
from app.modules.rag.models import (
    EMBEDDING_DIMENSIONS,
    Document,
    DocumentIndexGeneration,
    DocumentSource,
    GenerationState,
)
from app.modules.rag.repository import IndexingSweep
from app.modules.workspaces.models.enums import TenantStatus
from app.modules.workspaces.models.tenant import Tenant
from app.shared.config.settings import Settings, get_settings
from app.shared.database.keyset_pages import encode_cursor
from app.shared.database.session import Database
from app.shared.jobs.queue import QUEUES, ReliableQueue
from app.shared.jobs.retry import FailureCategory
from app.shared.observability.logging import configure_logging, get_logger
from app.shared.openai.embedding_space import OPENAI_PROVIDER, EmbeddingSpace
from app.shared.redis import RedisClient
from app.workflows.inbound_messages.recovery_worker import unprocessed_since

if TYPE_CHECKING:
    from app.modules.knowledge.services.knowledge_service import DocumentView

logger = get_logger(__name__)

# The queues whose jobs may be replayed without an argument about it, because
# re-running one changes nothing a customer can see. Mirrors the retry policy
# each worker carries: the queues that take `IDEMPOTENT_RETRY` are the queues
# that are safe to replay.
IDEMPOTENT_QUEUES = frozenset({"ingestion", "media"})

# The one category that is never replayed by default, on any queue. A job
# dead-lettered as `uncertain_delivery` engaged a provider and then stopped,
# so the customer may already have the reply it was about to send - which is
# the exact harm the engagement barrier exists to prevent (ADR-074). Read
# from the taxonomy rather than written as a literal, so the two cannot
# drift apart.
UNCERTAIN_DELIVERY = str(FailureCategory.UNCERTAIN_DELIVERY)


async def status(redis: RedisClient) -> int:
    """Every queue's depths, and how long its oldest job has waited."""
    now = datetime.now(UTC)
    header = f"{'queue':<12}{'pending':>9}{'inflight':>10}{'delayed':>9}{'dead':>7}{'oldest':>10}"
    print(header)  # noqa: T201 - an operator command's output is its purpose
    print("-" * len(header))  # noqa: T201
    for name, namespace in QUEUES.items():
        queue = ReliableQueue(redis.client, namespace=namespace)
        age = await queue.oldest_pending_age_seconds(now=now)
        age_text = "-" if age is None else f"{age:.0f}s"
        print(  # noqa: T201
            f"{name:<12}{await queue.depth():>9}{await queue.inflight_depth():>10}"
            f"{await queue.delayed_depth():>9}{await queue.failed_depth():>7}{age_text:>10}"
        )
    return 0


async def dead_letters(redis: RedisClient, *, queue_name: str, limit: int) -> int:
    """The most recent dead-letter records, newest first.

    Printed as the JSON they are stored as. They carry a failure *category*
    rather than an exception, and no message content - see `DeadLetterRecord`
    for what is deliberately absent and why.
    """
    namespace = QUEUES.get(queue_name)
    if namespace is None:
        print(f"unknown queue: {queue_name}", file=sys.stderr)  # noqa: T201
        return 2
    entries = await ReliableQueue(redis.client, namespace=namespace).dead_letters(limit=limit)
    if not entries:
        print(f"{queue_name}: no dead-lettered jobs")  # noqa: T201
        return 0
    for entry in entries:
        try:
            print(json.dumps(json.loads(entry), indent=2, sort_keys=True))  # noqa: T201
        except ValueError:
            print(entry)  # noqa: T201
    return 0


async def replay(
    redis: RedisClient,
    *,
    queue_name: str,
    limit: int,
    force: bool,
    include_uncertain: bool = False,
    job_id: str | None = None,
    dry_run: bool = False,
) -> int:
    """Put dead-lettered jobs back on the queue, as fresh first attempts.

    Fresh attempts, not continuations: the attempt count is what said the job
    had run out of budget, and an operator replaying it has decided the reason
    for that budget being spent is gone. Carrying the old count forward would
    dead-letter it again on the first failure without giving it the retry the
    operator was asking for.

    Records are taken from the *newest* end, matching what `dead-letters`
    prints, so an operator who has just read a record and decided to replay it
    gets that record rather than one from a fortnight ago.

    **Two gates, not one, and the second is the one that was missing.** The
    queue gate (`--force`) asks whether this *queue* is safe to replay at all.
    It is correct and it stays. What it could not ask is whether a particular
    *record* is safe, and `--force` took the whole batch - so an operator
    recovering from a provider outage, which is exactly when the list is long
    and mixed, replayed the `uncertain_delivery` records sitting alongside the
    ordinary ones. `uncertain_delivery` means precisely "a customer may already
    have this reply": it is the harm the engagement barrier exists to prevent,
    reintroduced at the operator's own hand (WQ-06).

    So an uncertain record is skipped by default, on every queue, whatever
    `--force` says. `--include-uncertain` exists because an operator who has
    read the conversation may know the reply never arrived - but it has to be
    asked for separately from "replay this queue", because those are different
    decisions about different risks.

    `--job-id` narrows to one record, and `--dry-run` prints what would happen
    without doing it. Both exist for the same reason: the safe way to recover a
    mixed list is to look first and act narrowly, and until now the only
    available action was the widest one.
    """
    namespace = QUEUES.get(queue_name)
    if namespace is None:
        print(f"unknown queue: {queue_name}", file=sys.stderr)  # noqa: T201
        return 2

    if queue_name not in IDEMPOTENT_QUEUES and not force and not dry_run:
        print(  # noqa: T201
            f"refusing to replay {queue_name}: an agent turn is not idempotent, so a "
            "replayed job can send a customer a second reply to a question that "
            "already has one.\nRead the conversation first, then pass --force if "
            "answering it again is genuinely what should happen.",
            file=sys.stderr,
        )
        return 3

    queue = ReliableQueue(redis.client, namespace=namespace)
    entries = await queue.dead_letters(limit=limit)
    if not entries:
        print(f"{queue_name}: nothing to replay")  # noqa: T201
        return 0

    replayed = 0
    protected = 0
    skipped = 0
    header = f"{'age':>10}  {'category':<22}  {'attempts':>8}  {'workspace':<36}  job"
    print(header)  # noqa: T201
    print("-" * len(header))  # noqa: T201
    now = datetime.now(UTC)

    for entry in entries:
        try:
            record = json.loads(entry)
            body = record["body"]
        except (ValueError, KeyError, TypeError):
            print(f"skipping an unreadable dead-letter record in {queue_name}")  # noqa: T201
            skipped += 1
            continue
        if not isinstance(body, str) or not isinstance(record, dict):
            print(f"skipping a dead-letter record with no payload in {queue_name}")  # noqa: T201
            skipped += 1
            continue

        identifier = record.get("job_id")
        if job_id is not None and identifier != job_id:
            continue

        category = record.get("category")
        age = _record_age(record, now=now)
        # Identifiers, a category, a count and an age. No message content and no
        # credentials, for the same reason the record itself carries none: this
        # is printed into a terminal scrollback and a shell history.
        line = (
            f"{age:>10}  {category!s:<22}  {record.get('attempts', '?')!s:>8}  "
            f"{record.get('tenant_id') or '-'!s:<36}  {identifier or '-'}"
        )

        if category == UNCERTAIN_DELIVERY and not include_uncertain:
            print(f"{line}   PROTECTED - not replayed")  # noqa: T201
            protected += 1
            continue

        if dry_run:
            print(f"{line}   would replay")  # noqa: T201
            replayed += 1
            continue

        await queue.enqueue_body(body)
        print(f"{line}   replayed")  # noqa: T201
        replayed += 1

    # The records are left where they are. A replayed job that fails again
    # writes a *new* record, and an operator comparing the two learns whether
    # the replay helped - which deleting the original would take away.
    if not dry_run:
        logger.warning(
            "worker.dead_letters_replayed",
            extra={
                "event": "worker.dead_letters_replayed",
                "queue": queue_name,
                "replayed": replayed,
                "protected": protected,
                "forced": force,
                "included_uncertain": include_uncertain,
            },
        )

    verb = "would re-queue" if dry_run else "re-queued"
    print()  # noqa: T201
    print(  # noqa: T201
        f"{queue_name}: {verb} {replayed} job(s); {protected} left alone as "
        f"{UNCERTAIN_DELIVERY}; {skipped} unreadable."
    )
    if protected:
        print(  # noqa: T201
            f"An {UNCERTAIN_DELIVERY} record means the customer may already have that "
            "reply. Read the conversation; replay one only with --include-uncertain, "
            "and preferably with --job-id so it is the only one."
        )
    if not dry_run:
        print(  # noqa: T201
            "The dead-letter records are kept; clear them once the replay has worked."
        )
    return 0


def _record_age(record: dict[str, Any], *, now: datetime) -> str:
    """How long ago this job was given up on, or `-` if the record cannot say."""
    stamp = record.get("dead_lettered_at")
    if not isinstance(stamp, str):
        return "-"
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return "-"
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return f"{(now - moment).total_seconds():.0f}s"


async def unprocessed_inbound(database: Database, *, limit: int) -> int:
    """Inbound events that were stored and never finished.

    A row here is a customer message sitting in somebody's inbox that no worker
    was ever told to answer - almost always because Redis was unavailable when
    the webhook arrived (MSG-02). `InboundRecoveryWorker` drains these on its
    own; this command exists so a person can see the backlog, see whether it is
    shrinking, and see the reason each event is stuck on.

    No message bodies. The workspace and conversation are enough to find the
    conversation in the product, and printing customer text into a terminal
    scrollback and a shell history is not something an operator asked for.
    """
    async with database.session() as session:
        events = await InboundEventSweep(session).claim_unprocessed(
            older_than=unprocessed_since(datetime.now(UTC)),
            limit=limit,
        )
        if not events:
            print("no unprocessed inbound events")  # noqa: T201
            return 0
        header = f"{'age':>10}  {'kind':<8}  {'workspace':<36}  {'reason':<24}  event"
        print(header)  # noqa: T201
        print("-" * len(header))  # noqa: T201
        now = datetime.now(UTC)
        for event in events:
            age = f"{(now - event.created_at).total_seconds():.0f}s"
            print(  # noqa: T201
                f"{age:>10}  {event.kind.value:<8}  {event.tenant_id!s:<36}  "
                f"{(event.error or '-'):<24}  {event.event_id}"
            )
    # The claim's transaction ends here without marking anything, so the rows
    # are released exactly as they were found. Reading the backlog must not
    # change it.
    return 0


async def unindexed_documents(database: Database, *, limit: int) -> int:
    """Indexing attempts outstanding: waiting for a worker, backing off, or held.

    A row here is a document somebody uploaded, or asked to re-index, whose
    attempt has not finished. `IngestionRecoveryWorker` hands these on by itself;
    this command exists so a person can see the backlog, its age, how many
    attempts each has spent and the code of the last failure - which is what
    tells a Redis outage (`-`, never tried) from a provider rejecting the key
    (`provider_unauthorized`).

    A plain read that takes no locks, so running it during recovery changes
    nothing. No document contents, no titles and no filenames: the workspace and
    document ids are enough to find it in the product.
    """
    now = datetime.now(UTC)
    async with database.session() as session:
        generations = await IndexingSweep(session).list_outstanding(limit=limit)
        if not generations:
            print("no unindexed documents")  # noqa: T201
            return 0
        _print_generations(generations, now=now)
    return 0


async def failed_documents(database: Database, *, limit: int) -> int:
    """Documents whose latest indexing attempt ended terminally, and why.

    Never retried automatically. `reindex-document` retries one once its cause -
    shown here as a code - is fixed; so does the workspace's own re-index action.
    """
    now = datetime.now(UTC)
    async with database.session() as session:
        rows = await session.scalars(
            select(DocumentIndexGeneration)
            .where(DocumentIndexGeneration.state == GenerationState.FAILED)
            .order_by(
                DocumentIndexGeneration.last_error_at.desc(), DocumentIndexGeneration.id.desc()
            )
            .limit(limit)
        )
        generations = list(rows)
        if not generations:
            print("no failed documents")  # noqa: T201
            return 0
        _print_generations(generations, now=now)
    return 0


async def stale_embeddings(database: Database, *, space: EmbeddingSpace, limit: int) -> int:
    """Documents served from a different embedding space than the configured one.

    Retrieval does not search these (RAG-06): a query embedded with the
    configured model is not comparable with their vectors. They are listed so
    they can be re-indexed, not merely noticed.
    """
    now = datetime.now(UTC)
    async with database.session() as session:
        generations = await IndexingSweep(session).list_stale(space=space, limit=limit)
        if not generations:
            print(f"no documents outside {space.describe()}")  # noqa: T201
            return 0
        print(f"configured space: {space.describe()}")  # noqa: T201
        _print_generations(generations, now=now, with_space=True)
    return 0


async def reindex_stale_embeddings(
    database: Database,
    redis: RedisClient,
    *,
    space: EmbeddingSpace,
    limit: int,
    dry_run: bool,
    after: str | None = None,
) -> int:
    """Ask for a re-index of every document served from another space.

    Coalesced per document like any re-index, so running it twice queues
    nothing twice, and each document keeps serving what it serves until its new
    generation publishes. Bounded by `--limit`: a document already being
    re-indexed, or whose re-index failed, is not selected again, and the cursor
    printed at the end is where `--after` continues (RV-12).
    """
    async with database.session() as session:
        generations = await IndexingSweep(session).list_stale(space=space, limit=limit, after=after)
        stale = [(generation.tenant_id, generation.document_id) for generation in generations]
        last = generations[-1] if generations else None
    if not stale:
        print(f"no documents outside {space.describe()}")  # noqa: T201
        return 0
    verb = "would re-index" if dry_run else "re-index"
    for tenant_id, document_id in stale:
        print(f"{verb}  {tenant_id}  {document_id}")  # noqa: T201
        if not dry_run:
            await _reindex(database, redis, tenant_id, document_id, trigger=TRIGGER_STALE_EMBEDDING)
    if last is not None and last.published_at is not None and len(stale) == limit:
        print(f"next page: --after {encode_cursor(last.published_at, last.id)}")  # noqa: T201
    return 0


async def reindex_document(
    database: Database,
    redis: RedisClient,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
) -> int:
    """Retry one document, after its failure's cause has been fixed."""
    view = await _reindex(database, redis, tenant_id, document_id, trigger=TRIGGER_REINDEX)
    latest = view.latest
    print(  # noqa: T201
        f"{document_id}: status={view.document.status} "
        f"generation={latest.number if latest else '-'} "
        f"state={latest.state if latest else '-'}"
    )
    return 0


async def _reindex(
    database: Database,
    redis: RedisClient,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    *,
    trigger: str,
) -> DocumentView:
    # Imported here: the service pulls in the indexing pipeline, which the
    # queue-only commands have no reason to load.
    from app.modules.knowledge.services.knowledge_service import KnowledgeService

    async with database.session() as session:
        knowledge = KnowledgeService(
            session=session, tenant_id=tenant_id, queue=IngestionQueue(redis.client)
        )
        return await knowledge.reindex(document_id, trigger=trigger)


def _print_generations(
    generations: Sequence[DocumentIndexGeneration],
    *,
    now: datetime,
    with_space: bool = False,
) -> None:
    header = (
        f"{'age':>9}  {'state':<10}  {'gen':>4}  {'tries':>5}  {'last error':<28}  "
        f"{'workspace':<36}  document"
    )
    if with_space:
        header += "  space"
    print(header)  # noqa: T201
    print("-" * len(header))  # noqa: T201
    for generation in generations:
        age = f"{(now - generation.created_at).total_seconds():.0f}s"
        line = (
            f"{age:>9}  {generation.state!s:<10}  {generation.number:>4}  "
            f"{generation.attempts:>5}  {(generation.last_error_code or '-'):<28}  "
            f"{generation.tenant_id!s:<36}  {generation.document_id}"
        )
        if with_space:
            line += (
                f"  {generation.embedding_provider}/{generation.embedding_model}/"
                f"{generation.embedding_dimensions}d/v{generation.embedding_schema_version}"
            )
        print(line)  # noqa: T201


async def source_keys_command(database: Database, *, dry_run: bool) -> int:
    """Key documents by filename where unique; list the ones the operator must decide."""
    from app.modules.knowledge.repair import backfill_source_keys

    report = await backfill_source_keys(database, dry_run=dry_run)
    verb = "would key" if dry_run else "keyed"
    print(f"{verb} {report.keyed} document(s)")  # noqa: T201
    for documents in report.collisions:
        listed = "  ".join(str(document_id) for document_id in documents)
        print(f"same filename, left unkeyed  {listed}")  # noqa: T201
    return 0


async def backfill_command(database: Database, *, dry_run: bool) -> int:
    """Run the normalisation back-fill and print what the operator must do next."""
    from app.modules.knowledge.repair import backfill_normalised_content

    report = await backfill_normalised_content(database, dry_run=dry_run)
    verb = "would update" if dry_run else "updated"
    print(f"examined {report.examined}, {verb} {report.updated}")  # noqa: T201
    for keep, drop in report.collisions:
        print(f"collision  keep {keep}  delete {drop}  then run the back-fill again")  # noqa: T201
    for document_id in report.reupload:
        print(f"re-upload  {document_id}  lines may be re-ordered")  # noqa: T201
    return 1 if report.collisions else 0


async def reindex_all_command(
    database: Database,
    redis: RedisClient,
    *,
    workspace: uuid.UUID | None,
    source: DocumentSource | None,
    rate: float,
    after: uuid.UUID | None,
    limit: int | None,
    dry_run: bool,
) -> int:
    """Run `reindex-all` and print the cursor to resume from."""
    from app.modules.knowledge.repair import reindex_all

    report = await reindex_all(
        database,
        IngestionQueue(redis.client),
        workspace=workspace,
        source=source,
        rate=rate,
        after=after,
        limit=limit,
        dry_run=dry_run,
    )
    verb = "would re-index" if dry_run else "re-index requested for"
    print(f"{verb} {report.requested} document(s)")  # noqa: T201
    for document_id in report.skipped_failed:
        print(f"skipped (failed)  {document_id}  retry with reindex-document")  # noqa: T201
    if report.next_after is not None:
        print(f"resume with  --after {report.next_after}")  # noqa: T201
    else:
        print("done: every document was visited")  # noqa: T201
    return 0


def _print_coverage(coverage: Any) -> None:
    target = coverage.target_space.describe() if coverage.target_space else "-"
    print(  # noqa: T201
        f"{coverage.tenant_id}  query {coverage.query_space.describe()}  target {target}  "
        f"covered {coverage.covered}/{coverage.ready} ({coverage.ratio:.0%})  "
        f"building {coverage.building}  owed {coverage.owed}  blocked {len(coverage.blocked)}  "
        f"retiring chunks {coverage.retiring_chunks}"
    )
    for blocked in coverage.blocked:
        print(f"    blocked  {blocked.document_id}  {blocked.code}")  # noqa: T201


async def embedding_switch_command(
    database: Database,
    redis: RedisClient,
    settings: Settings,
    *,
    action: str,
    workspace: uuid.UUID | None,
    every: bool,
    rate: float,
    limit: int | None,
    until_complete: bool,
    flip: bool,
    retry_blocked: bool = False,
) -> int:
    """`embedding-switch start|status|build|flip|retire|cancel` (RQ-25, FX-4.1).

    The supported way to change the embedding model (RV-11); see
    `docs/RUNBOOK.md` "Changing the embedding model".
    """
    from app.modules.rag.embeddings.embedding_switch import (
        EmbeddingSwitch,
        SwitchError,
        build,
        retire_all,
        switching_workspaces,
    )

    default = EmbeddingSpace(
        provider=OPENAI_PROVIDER,
        model=settings.openai_embedding_model,
        dimensions=EMBEDDING_DIMENSIONS,
    )
    queue = IngestionQueue(redis.client)

    async def targets() -> list[uuid.UUID]:
        if workspace is not None:
            return [workspace]
        async with database.session() as session:
            if action == "start" and every:
                rows = await session.scalars(
                    select(Tenant.id)
                    .where(
                        Tenant.status == TenantStatus.ACTIVE,
                        Tenant.deleted_at.is_(None),
                        select(Document.id).where(Document.tenant_id == Tenant.id).exists(),
                    )
                    .order_by(Tenant.id)
                )
                return list(rows)
            return await switching_workspaces(session)

    if action == "build":
        report = await build(
            database,
            default_space=default,
            queue=queue,
            rate_per_minute=rate,
            workspace=workspace,
            limit=limit,
            flip_when_complete=flip,
            until_complete=until_complete,
            retry_blocked=retry_blocked,
        )
        print(f"shadows requested {report.requested}, queued {report.queued}")  # noqa: T201
        for coverage in report.coverage.values():
            _print_coverage(coverage)
        for tenant_id in report.flipped:
            print(f"flipped  {tenant_id}")  # noqa: T201
        return 0

    tenants = await targets()
    if action == "start" and not settings.openai_embedding_model_next:
        print("OPENAI_EMBEDDING_MODEL_NEXT is not set")  # noqa: T201
        return 2
    if not tenants:
        print("no workspace to act on (name one with --workspace)")  # noqa: T201
        return 0
    refused = 0
    for tenant_id in tenants:
        try:
            if action == "start":
                async with database.session() as session:
                    await EmbeddingSwitch(
                        session, tenant_id=tenant_id, default_space=default
                    ).start(
                        EmbeddingSpace(
                            provider=OPENAI_PROVIDER,
                            model=settings.openai_embedding_model_next or "",
                            dimensions=EMBEDDING_DIMENSIONS,
                        )
                    )
            elif action == "flip":
                async with database.session() as session:
                    await EmbeddingSwitch(
                        session, tenant_id=tenant_id, default_space=default
                    ).flip()
            elif action == "cancel":
                async with database.session() as session:
                    await EmbeddingSwitch(
                        session, tenant_id=tenant_id, default_space=default
                    ).cancel()
        except SwitchError as error:
            refused += 1
            print(f"refused  {tenant_id}  {error.message}")  # noqa: T201
            continue
        if action in ("flip", "retire", "cancel"):
            deleted = await retire_all(database, tenant_id=tenant_id, default_space=default)
            print(f"{action}  {tenant_id}  old chunks deleted {deleted}")  # noqa: T201
        async with database.session() as session:
            _print_coverage(
                await EmbeddingSwitch(
                    session, tenant_id=tenant_id, default_space=default
                ).coverage()
            )
    return 1 if refused else 0


async def unresolved_sends(database: Database, *, limit: int) -> int:
    """Sends Meta may already have delivered, whose outcome is unknown.

    **Nothing here may be sent again automatically, and this command will not
    do it.** A `requested` row means the send intent was committed, Meta was
    asked, and no usable answer came back - so the message may be on the
    customer's phone. There is no idempotency key on Meta's send endpoint and
    no lookup keyed on anything this system generated, which is why the state
    is terminal by construction (ADR-093). The only thing that settles one of
    these is a person reading the conversation.

    See `docs/RUNBOOK.md` for what to do with what this prints.
    """
    async with database.session() as session:
        rows = await UnresolvedOutboundDirectory(session).list_unresolved(limit=limit)
        if not rows:
            print("no unresolved outbound sends")  # noqa: T201
            return 0
        header = (
            f"{'age':>10}  {'workspace':<36}  {'conversation':<36}  {'provider id':<24}  message"
        )
        print(header)  # noqa: T201
        print("-" * len(header))  # noqa: T201
        now = datetime.now(UTC)
        for row in rows:
            age = f"{(now - row.created_at).total_seconds():.0f}s"
            print(  # noqa: T201
                f"{age:>10}  {row.tenant_id!s:<36}  {row.conversation_id!s:<36}  "
                f"{(row.wa_message_id or '-'):<24}  {row.id}"
            )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.workers.queues",
        description="Inspect the job queues and replay dead-lettered work.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="queue depths and the age of the oldest job")

    listing = commands.add_parser("dead-letters", help="print recent dead-letter records")
    listing.add_argument("queue", choices=sorted(QUEUES))
    listing.add_argument("--limit", type=int, default=20)

    again = commands.add_parser("replay", help="re-queue dead-lettered jobs")
    again.add_argument("queue", choices=sorted(QUEUES))
    again.add_argument("--limit", type=int, default=20)
    again.add_argument(
        "--force",
        action="store_true",
        help="replay a queue whose jobs are not idempotent (agent)",
    )
    again.add_argument(
        "--include-uncertain",
        action="store_true",
        help=(
            "also replay records whose failure was uncertain_delivery - the "
            "customer may already have that reply"
        ),
    )
    again.add_argument(
        "--job-id",
        help="replay only the record for this job id",
    )
    again.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would be replayed without replaying anything",
    )

    stuck = commands.add_parser(
        "unprocessed-inbound",
        help="inbound events that were stored and never handed to a worker",
    )
    stuck.add_argument("--limit", type=int, default=50)

    unindexed = commands.add_parser(
        "unindexed-documents",
        help="documents that were uploaded and never handed to a worker",
    )
    unindexed.add_argument("--limit", type=int, default=50)

    failed = commands.add_parser(
        "failed-documents",
        help="documents whose latest indexing attempt failed, with the failure code",
    )
    failed.add_argument("--limit", type=int, default=50)

    stale = commands.add_parser(
        "stale-embeddings",
        help="documents served from an embedding model other than the configured one",
    )
    stale.add_argument("--limit", type=int, default=50)

    restale = commands.add_parser(
        "reindex-stale-embeddings",
        help="re-index documents served from another embedding model (coalesced)",
    )
    restale.add_argument("--limit", type=int, default=100)
    restale.add_argument("--dry-run", action="store_true")
    restale.add_argument("--after", default=None, help="the cursor a previous run printed")

    one = commands.add_parser("reindex-document", help="retry indexing one document")
    one.add_argument("tenant_id", type=uuid.UUID)
    one.add_argument("document_id", type=uuid.UUID)

    backfill = commands.add_parser(
        "backfill-normalised-content",
        help="store every document as normalised text with its true hash (RAG repair)",
    )
    backfill.add_argument("--dry-run", action="store_true")

    keys = commands.add_parser(
        "backfill-source-keys",
        help="key documents uploaded before source keys by filename, where unique (RQ-07)",
    )
    keys.add_argument("--dry-run", action="store_true")

    everything = commands.add_parser(
        "reindex-all",
        help="re-index every document through the normal path, at a bounded rate (resumable)",
    )
    everything.add_argument("--workspace", type=uuid.UUID, default=None)
    everything.add_argument("--source", choices=[str(s) for s in DocumentSource], default=None)
    everything.add_argument("--rate", type=float, default=5.0, help="documents per second")
    everything.add_argument("--after", type=uuid.UUID, default=None, help="resume after this id")
    everything.add_argument("--limit", type=int, default=None)
    everything.add_argument("--dry-run", action="store_true")

    switch = commands.add_parser(
        "embedding-switch",
        help="change the embedding model through shadow generations, one workspace at a time",
    )
    switch.add_argument("action", choices=["start", "status", "build", "flip", "retire", "cancel"])
    switch.add_argument("--workspace", type=uuid.UUID, default=None)
    switch.add_argument("--all", dest="every", action="store_true", help="start: every workspace")
    switch.add_argument("--rate", type=float, default=120.0, help="build: shadows per minute")
    switch.add_argument("--limit", type=int, default=None, help="build: at most this many")
    switch.add_argument("--until-complete", action="store_true", help="build: keep going")
    switch.add_argument("--flip", action="store_true", help="build: flip each workspace at 100%%")
    switch.add_argument(
        "--retry-blocked",
        action="store_true",
        help="build: rebuild shadows that failed, once their cause is fixed",
    )

    open_sends = commands.add_parser(
        "unresolved-sends",
        help="sends whose outcome WhatsApp never confirmed (never resent automatically)",
    )
    open_sends.add_argument("--limit", type=int, default=50)
    return parser


async def run(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    settings = get_settings()
    configure_logging(settings)
    install_ports()

    # The two database-backed commands build no Redis client and the three
    # queue commands build no database pool, so neither half of the deployment
    # has to be reachable to inspect the other. During the outage that produced
    # a backlog, that is not a detail.
    space = EmbeddingSpace(
        provider=OPENAI_PROVIDER,
        model=settings.openai_embedding_model,
        dimensions=EMBEDDING_DIMENSIONS,
    )
    if arguments.command in {
        "unprocessed-inbound",
        "unindexed-documents",
        "failed-documents",
        "stale-embeddings",
        "unresolved-sends",
    }:
        database = Database(settings)
        try:
            if arguments.command == "unprocessed-inbound":
                return await unprocessed_inbound(database, limit=arguments.limit)
            if arguments.command == "unindexed-documents":
                return await unindexed_documents(database, limit=arguments.limit)
            if arguments.command == "failed-documents":
                return await failed_documents(database, limit=arguments.limit)
            if arguments.command == "stale-embeddings":
                return await stale_embeddings(database, space=space, limit=arguments.limit)
            return await unresolved_sends(database, limit=arguments.limit)
        finally:
            await database.dispose()

    if arguments.command in {"backfill-normalised-content", "backfill-source-keys"}:
        database = Database(settings)
        try:
            if arguments.command == "backfill-source-keys":
                return await source_keys_command(database, dry_run=arguments.dry_run)
            return await backfill_command(database, dry_run=arguments.dry_run)
        finally:
            await database.dispose()

    if arguments.command == "embedding-switch":
        database = Database(settings)
        redis_client = RedisClient(settings)
        try:
            return await embedding_switch_command(
                database,
                redis_client,
                settings,
                action=arguments.action,
                workspace=arguments.workspace,
                every=arguments.every,
                rate=arguments.rate,
                limit=arguments.limit,
                until_complete=arguments.until_complete,
                flip=arguments.flip,
                retry_blocked=arguments.retry_blocked,
            )
        finally:
            await redis_client.close()
            await database.dispose()

    if arguments.command in {"reindex-stale-embeddings", "reindex-document", "reindex-all"}:
        database = Database(settings)
        redis_client = RedisClient(settings)
        try:
            if arguments.command == "reindex-all":
                return await reindex_all_command(
                    database,
                    redis_client,
                    workspace=arguments.workspace,
                    source=DocumentSource(arguments.source) if arguments.source else None,
                    rate=arguments.rate,
                    after=arguments.after,
                    limit=arguments.limit,
                    dry_run=arguments.dry_run,
                )
            if arguments.command == "reindex-document":
                return await reindex_document(
                    database,
                    redis_client,
                    tenant_id=arguments.tenant_id,
                    document_id=arguments.document_id,
                )
            return await reindex_stale_embeddings(
                database,
                redis_client,
                space=space,
                limit=arguments.limit,
                dry_run=arguments.dry_run,
                after=arguments.after,
            )
        finally:
            await redis_client.close()
            await database.dispose()

    redis = RedisClient(settings)
    try:
        if arguments.command == "status":
            return await status(redis)
        if arguments.command == "dead-letters":
            return await dead_letters(redis, queue_name=arguments.queue, limit=arguments.limit)
        return await replay(
            redis,
            queue_name=arguments.queue,
            limit=arguments.limit,
            force=arguments.force,
            include_uncertain=arguments.include_uncertain,
            job_id=arguments.job_id,
            dry_run=arguments.dry_run,
        )
    finally:
        await redis.close()


def main() -> int:  # pragma: no cover - process entry point
    return asyncio.run(run())


if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(main())
