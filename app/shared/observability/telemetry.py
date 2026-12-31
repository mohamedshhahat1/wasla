"""Every operational signal this application emits, and where each one lives.

Two mechanisms, and which one a signal uses follows from one question: does
the process that produces it also serve HTTP?

**In-process counters, for the API's own request path.** HTTP rate, latency
and dependency health are recorded in `app.shared.observability.metrics.REGISTRY` and read
straight off it. Each API replica is its own scrape target, which is the
ordinary Prometheus model, and a request must not pay a Redis round trip to be
counted.

**Redis counters, for everything the worker produces.** The worker deliberately
serves no HTTP — its health probe is a *command* for exactly that reason
(`app/workers/health.py`) — so giving it a metrics listener would hand it an
attack surface it does not currently have, on a container that holds the Meta
token and the OpenAI key. Redis is already the cross-process channel for
heartbeats and queues, so job outcomes and provider calls go there and the API
renders them at scrape time (ADR-069). A provider call already costs an HTTP
request to somebody else; one `HINCRBY` beside it is not the expensive part.

**Nothing here may fail a request.** Every public function in this module
swallows. A metric is an observation of the work, never a participant in it, so
a Redis outage, a label mistake or a full keyspace loses a sample and changes
nothing else. `app.shared.observability.metrics` raises so the guards are testable; this module
is where that raising stops.
"""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from time import perf_counter, time_ns
from typing import Any, Final, cast

from redis.asyncio import Redis

from app.shared.observability.logging import get_logger
from app.shared.observability.metrics import (
    PROVIDER_LATENCY_BUCKETS,
    REGISTRY,
    HistogramSample,
    bucket_for,
)
from app.shared.observability.tracing import (
    PROVIDER,
    PROVIDER_OPERATION,
    PROVIDER_OUTCOME,
    SpanKind,
    record_span,
)

logger = get_logger(__name__)

# One Redis hash per metric, field per label combination. A hash rather than a
# key per series keeps the keyspace at one entry per metric no matter how the
# labels multiply, and makes a scrape one `HGETALL` instead of a scan.
COUNTER_PREFIX: Final = "metrics:counter"
# The same arrangement for a distribution: one hash per metric, and one field
# per (label combination, bucket). See `_observe` for why an observation
# touches two fields rather than eleven.
HISTOGRAM_PREFIX: Final = "metrics:histogram"
# What separates a label combination from the part of the field that says which
# bucket. Chosen because no label value in this application contains it: every
# one is an enum member, a short operation constant or a process role.
BUCKET_SEPARATOR: Final = "|"
# The field holding the sum of every observation for one label combination.
SUM_FIELD: Final = "sum"


class Provider(StrEnum):
    """The external systems worth counting separately."""

    OPENAI = "openai"
    WHATSAPP = "whatsapp"
    PAYMOB = "paymob"
    EMAIL = "email"


class CallOutcome(StrEnum):
    """How a call to somebody else ended.

    Four values, and no more. The provider's own error catalogue is not a
    label domain — it is unbounded, it changes without notice, and its text
    can echo the request. `failure` plus a log line is the honest pairing.
    """

    SUCCESS = "success"
    FAILURE = "failure"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"


class JobOutcome(StrEnum):
    """How one attempt at a queued job ended.

    The last two are the crash-recovery pair, and they are separate because an
    operator reads them differently: `recovered` is the system healing itself
    after a worker died, and `quarantined` is a job it refused to heal because
    doing so might send somebody a second message.
    """

    SUCCEEDED = "succeeded"
    RETRIED = "retried"
    DEAD_LETTERED = "dead_lettered"
    RECOVERED = "recovered"
    QUARANTINED = "quarantined"


# ------------------------------------------------------ in-process (API only)

HTTP_REQUESTS = REGISTRY.counter(
    "wasla_http_requests_total",
    "HTTP requests served, by method, route template and status class.",
    ("method", "route", "status"),
)

HTTP_LATENCY = REGISTRY.histogram(
    "wasla_http_request_duration_seconds",
    "How long a handler took, by method and route template.",
    ("method", "route"),
)

HTTP_IN_FLIGHT = REGISTRY.gauge(
    "wasla_http_requests_in_flight",
    "Requests currently being handled by this process.",
)

EVENT_STREAMS_OPEN = REGISTRY.gauge(
    "wasla_events_streams_open",
    "Inbox event streams currently open on this process (ADR-155).",
)

DEPENDENCY_UP = REGISTRY.gauge(
    "wasla_dependency_up",
    "Whether a readiness dependency answered its last probe (1) or did not (0).",
    ("dependency",),
)

DEPENDENCY_FAILURES = REGISTRY.counter(
    "wasla_dependency_check_failures_total",
    "Readiness probes that found a dependency unavailable.",
    ("dependency",),
)

UNHANDLED_ERRORS = REGISTRY.counter(
    "wasla_unhandled_errors_total",
    "Exceptions that reached the last-resort handler and became a 500.",
)

AUTH_SECURITY_EVENTS = REGISTRY.counter(
    "wasla_auth_security_events_total",
    "Authentication and account-security outcomes with bounded privacy-safe labels.",
    ("event", "outcome", "reason"),
)


LIFECYCLE_EVENTS = REGISTRY.counter(
    "wasla_lifecycle_operations_total",
    "Account and workspace lifecycle operations by outcome.",
    ("operation", "outcome"),
)

#: Why a signed client-IP forward was or was not believed (FEB-01, ADR-190).
#: Restated here rather than imported, so this module depends on nothing it
#: counts; `tests/unit/test_client_ip_forward.py` holds it equal to
#: `app.shared.http.client_ip_forward.ForwardResult`.
CLIENT_IP_FORWARD_RESULTS: Final[frozenset[str]] = frozenset(
    {"valid", "absent", "disabled", "bad_signature", "stale", "malformed"}
)

CLIENT_IP_FORWARD = REGISTRY.counter(
    "wasla_client_ip_forward_total",
    "Signed client-IP forwards from the frontend tier, by result. Never the address.",
    ("result",),
)


def observe_http(*, method: str, route: str, status_code: int, duration_seconds: float) -> None:
    """Record one served request.

    `route` must be the matched route *template* — `/api/v1/leads/{lead_id}` —
    never the requested path, or every identifier in every URL becomes its own
    time series. The middleware reads it off the resolved route for exactly
    that reason, and the label guard refuses a UUID if it ever stops.
    """
    status_class = f"{status_code // 100}xx"
    try:
        HTTP_REQUESTS.increment(method=method, route=route, status=status_class)
        HTTP_LATENCY.observe(duration_seconds, method=method, route=route)
    except Exception:
        logger.warning("metrics.record_failed", extra={"event": "metrics.record_failed"})


def observe_dependency(name: str, *, healthy: bool) -> None:
    try:
        DEPENDENCY_UP.set(1.0 if healthy else 0.0, dependency=name)
        if not healthy:
            DEPENDENCY_FAILURES.increment(dependency=name)
    except Exception:
        logger.warning("metrics.record_failed", extra={"event": "metrics.record_failed"})


def observe_unhandled_error() -> None:
    # A counter with no labels has nothing to reject, so this cannot realistically
    # fail - but it runs on the path that is already handling an exception, and
    # raising a second one there would replace the error an operator needs to see.
    with contextlib.suppress(Exception):
        UNHANDLED_ERRORS.increment()


def observe_auth_event(*, event: str, outcome: str, reason: str) -> None:
    """Count one auth/security event without identities or caller input."""
    try:
        AUTH_SECURITY_EVENTS.increment(event=event, outcome=outcome, reason=reason)
    except Exception:
        logger.warning("metrics.record_failed", extra={"event": "metrics.record_failed"})


def observe_client_ip_forward(result: str) -> None:
    """Count one forward outcome; a word outside the closed domain counts as `malformed`."""
    label = result if result in CLIENT_IP_FORWARD_RESULTS else "malformed"
    try:
        CLIENT_IP_FORWARD.increment(result=label)
    except Exception:
        logger.warning("metrics.record_failed", extra={"event": "metrics.record_failed"})


def observe_lifecycle_event(*, operation: str, outcome: str) -> None:
    """Count one account or workspace lifecycle operation.

    **Both labels come from module constants, never from a request.** The
    operation is one of a fixed list written down at the call sites, and the
    outcome is one of three words. That is the whole cardinality of this metric
    and it cannot grow with traffic - no user id, no tenant id, no slug, no
    email. A workspace identifier here would mean a time series per customer,
    which is how a metrics backend is taken down by a successful product.

    Recorded for the *decided* outcomes only. A refusal the caller caused is
    `conflict`; work that completed is `success`; an unexpected failure is
    `error`, and is also already counted by `wasla_unhandled_errors_total` and
    by the 5xx class on `wasla_http_requests_total` - which is what an alert on
    "the lifecycle endpoints are failing" should actually fire on, because it
    catches a failure that never reached a call site here at all.
    """
    try:
        LIFECYCLE_EVENTS.increment(operation=operation, outcome=outcome)
    except Exception:
        logger.warning("metrics.record_failed", extra={"event": "metrics.record_failed"})


# ------------------------------------------------- cross-process (via Redis)

# Declared here so the scrape knows what to read and the exposition can carry
# HELP text for a metric this process never increments itself.
REDIS_COUNTERS: Final[dict[str, tuple[str, tuple[str, ...]]]] = {
    "wasla_jobs_total": (
        "Queued jobs by how the attempt ended.",
        ("queue", "outcome"),
    ),
    "wasla_job_failures_total": (
        "Failed job attempts by failure category.",
        ("queue", "category"),
    ),
    "wasla_provider_requests_total": (
        "Calls to an external provider, by provider, operation and outcome.",
        ("provider", "operation", "outcome"),
    ),
    # Every HTTP attempt inside a provider call, retries included (AI-09). The
    # counter above records one final outcome per call, so a call that took two
    # 429s and then succeeded read as one success, and throttling the retry had
    # absorbed was invisible - exactly what a rate-limit alert exists to catch.
    # The same labels and the same four-value outcome domain.
    "wasla_provider_attempts_total": (
        "Individual attempts at an external provider, retries included, by outcome.",
        ("provider", "operation", "outcome"),
    ),
    # How agent turns ended (AI-09). `outcome` is one of `TurnOutcome`'s twelve
    # fixed values and nothing else: no workspace, conversation or message id,
    # so the cardinality of this metric is twelve for ever. The silent endings
    # the AI audit found - an allowance refused, an empty answer, a reply
    # suppressed - each have a series here instead of a warning line.
    "wasla_agent_turn_outcomes_total": (
        "Agent turns by how they ended.",
        ("outcome",),
    ),
    # Turns owed a customer whose job was lost, and what the sweep did (ARCH-02).
    # `outcome` is one of three fixed values.
    "wasla_agent_turn_recovery_total": (
        "Agent turns found with no live job: republished, handed_over or publish_failed.",
        ("outcome",),
    ),
    # Times a provider's circuit opened (ARCH-15). `provider` is one of the
    # three circuits: openai, openai_embeddings, whatsapp.
    "wasla_provider_circuit_opened_total": (
        "Times calls to a provider were stopped because it was not answering.",
        ("provider",),
    ),
    # What the tool executor did, by tool and by closed outcome (TOOL-11).
    # There was no tool series at all: a crashed turn caused by a tool, an
    # authorization denial and a duplicate suppression were visible only as a
    # generic worker failure or a log line, so a grant being abused or one
    # workspace's tool failing could not be seen, graphed or alerted on.
    #
    # Both labels are closed. `tool` is a name from the deployment's own
    # registry - four values today, and a name the model invented is counted as
    # `unknown` rather than becoming a label of its own, because a label domain
    # a stranger's message can extend is a cardinality leak. `outcome` is the
    # six terminal states. No tenant, conversation, turn or call id appears
    # anywhere near this metric.
    "wasla_agent_tool_executions_total": (
        "Agent tool calls by tool and by how the execution ended.",
        ("tool", "outcome"),
    ),
    # Retention (ADR-078). One label with three fixed values, and no tenant,
    # media id, filename or storage key anywhere near it - the cardinality of
    # this metric is three, for ever.
    #
    # `pending` is the one worth alerting on. `purged` and `failed` are rates
    # and a bad day in either is visible; a store that has been refusing
    # deletions is invisible in both, because the rows are claimed, the sweep
    # reports itself as having run, and the volume simply does not shrink.
    "wasla_media_retention_total": (
        "Stored files the retention sweep removed, failed to remove, or is still holding.",
        ("outcome",),
    ),
    # Raw webhook payload retention (DB-011). Two fixed values: `redacted`
    # (cleared this pass) and `pending` (processed events past their window
    # still holding a payload - a level written as a counter, as above). A
    # `pending` that keeps growing is a sweep that has stopped keeping up.
    "wasla_webhook_payload_retention_total": (
        "Processed WhatsApp webhook payloads the retention sweep cleared, or still holds.",
        ("outcome",),
    ),
    # Upload reconciliation (ADR-087). One label again, six fixed values, and
    # nothing that identifies a workspace, a file or an object: no tenant, no
    # media id, no storage key, no filename, no hash, no bucket. The cardinality
    # of this metric is six, for ever.
    #
    # `mismatched` is the one that means a person is needed - an object at a key
    # Wasla owns whose contents are not what Wasla wrote - and it is expected to
    # be zero always rather than usually. `pending` is the level to watch: a
    # number that does not come back down across passes is a store accepting
    # neither writes nor questions about them.
    "wasla_media_upload_reconciliation_total": (
        "Interrupted object writes by how reconciliation settled them.",
        ("outcome",),
    ),
    # Payment reconciliation (ADR-088), and the compensating control that ADR
    # names for an accepted risk: an attempt that can never be resolved keeps a
    # workspace served indefinitely, and that is only acceptable because the
    # backlog is alertable on its age. It was written to Redis and absent from
    # this dictionary, so the hash accumulated and the scrape never read it -
    # while `docs/OBSERVABILITY.md`, `docs/BILLING.md` and `docs/RUNBOOK.md` all
    # told operators to watch it.
    #
    # One label, seven fixed values, and no identifier among them: no workspace,
    # no invoice, no payment, no provider reference, no amount. `pending` is the
    # level to watch and `unreachable` is the one that must never be read as
    # `not_found` - see the reconciler. The age of the oldest unresolved attempt
    # is the histogram beside this, because summing ages is meaningless.
    "wasla_payment_reconciliation_total": (
        "Unresolved collection attempts by how reconciliation settled them.",
        ("outcome",),
    ),
    # Commercial billing outcomes (BILL-14). Before these, a checkout started, a
    # payment that succeeded, a renewal that failed and a callback that was
    # refused were each a log line and nothing an alert could fire on. Every
    # label is one closed word from `BILLING_OUTCOMES` - never a workspace, an
    # invoice, a payment, a provider reference, an amount or an e-mail - so the
    # cardinality of each series is fixed for ever.
    "wasla_billing_checkouts_total": (
        "Hosted checkouts by lifecycle step: created, settled, failed.",
        ("outcome",),
    ),
    "wasla_billing_payments_total": (
        "Payment outcomes as settlement decided them.",
        ("outcome",),
    ),
    "wasla_billing_renewals_total": (
        "Automatic renewal steps by outcome.",
        ("outcome",),
    ),
    "wasla_billing_callbacks_total": (
        "Payment provider callbacks by what settlement did with them.",
        ("outcome",),
    ),
    "wasla_billing_refunds_total": (
        "Refunds by stage: requested, refused, confirmed, review_requested.",
        ("outcome",),
    ),
    "wasla_billing_hosted_reconciliation_total": (
        "Pending hosted-checkout payments by what a provider inquiry found.",
        ("outcome",),
    ),
    # Every durable billing incident as it is raised: duplicate payments,
    # mismatched and unknown callbacks, permanent provider refusals. `kind` is
    # `BillingIncidentKind`, thirteen values.
    "wasla_billing_incidents_total": (
        "Billing incidents raised, by kind.",
        ("kind",),
    ),
    # Top-ups and custom plans (ADR-113). `entitlement` is one of the seven
    # top-up keys, `source` purchase or platform_grant, and the other labels
    # closed words from `BILLING_LABEL_DOMAINS` - never a workspace, a product,
    # an invoice, a payment or an amount.
    "wasla_billing_topup_checkout_total": (
        "Top-up checkouts by entitlement and outcome: created, refused, failed.",
        ("entitlement", "outcome"),
    ),
    "wasla_billing_topup_grant_total": (
        "Top-up grants by entitlement, source and outcome: granted, not_granted.",
        ("entitlement", "source", "outcome"),
    ),
    "wasla_billing_topup_purchase_total": (
        "Top-up purchase lifecycle steps by entitlement and outcome.",
        ("entitlement", "outcome"),
    ),
    "wasla_billing_custom_plan_total": (
        "Custom-plan operations by operation and outcome.",
        ("operation", "outcome"),
    ),
    # How ingestion jobs ended (RAG-05). `outcome` is one of `IndexingOutcome`'s
    # seven fixed values - published, retry scheduled, failed, exhausted, stale,
    # suspended, skipped - and nothing identifying: no workspace, no document,
    # no failure code. Which document failed and why is on its generation row.
    "wasla_rag_ingestion_outcomes_total": (
        "Document indexing jobs by how they ended.",
        ("outcome",),
    ),
    # Knowledge searches by what they found (RAG-05). Three values: `found`,
    # `empty`, `failed`. `failed` is the one that used to be invisible - an
    # embedding outage made every agent say it had no information, with every
    # alert green - and `empty` is kept apart from it because a knowledge base
    # with nothing on a subject is an answer, not an incident.
    "wasla_rag_retrievals_total": (
        "Knowledge searches by outcome.",
        ("outcome",),
    ),
    # Why a search's candidate did not reach the model (RV-26): `threshold`
    # (farther than the cut-off), `duplicate` (the same text as a higher-ranked
    # passage, RQ-08) or `validity` (outside its document's effective dates,
    # RQ-24). Closed words; no workspace, no text.
    "wasla_rag_passages_dropped_total": (
        "Search candidates dropped before reaching the model, by reason.",
        ("reason",),
    ),
    # Candidates each retrieval channel produced (RQ-15): `vector` or `lexical`.
    "wasla_rag_retrieval_candidates_total": (
        "Knowledge search candidates by the channel that found them.",
        ("channel",),
    ),
    # How strong a search's best match was (RQ-13): `strong`, `partial`, `none`.
    # Counted only while tiers are enabled, so its absence means "not enabled".
    "wasla_rag_confidence_tier_total": (
        "Knowledge searches by confidence tier, when tiers are enabled.",
        ("tier",),
    ),
    # The optional re-rank call (RQ-16): `ok`, `timeout`, `error`, `disabled`.
    "wasla_rag_rerank_total": (
        "Knowledge search re-rank attempts by outcome.",
        ("outcome",),
    ),
    # Currency amounts and percentages in replies checked against what the turn
    # retrieved (RQ-19): `grounded`, `ungrounded`, `corrected`, `handed_off`.
    "wasla_rag_number_grounding_total": (
        "Numbers in agent replies by grounding outcome.",
        ("outcome",),
    ),
    # Searches made before the first round (RQ-20): `injected`, `weak` (ran,
    # not injected), `skipped` (message not worth a search), `refused`.
    "wasla_rag_preretrieval_total": (
        "Pre-retrieval attempts by outcome.",
        ("outcome",),
    ),
    # Lines an extraction flagged as possibly re-ordered (RQ-04): one of
    # `EXTRACTION_WARNING_CODES`, counted per line.
    "wasla_knowledge_extraction_warnings_total": (
        "Extracted lines flagged as possibly re-ordered, by warning code.",
        ("code",),
    ),
    # Document replacements (RQ-06): published, failed, cancelled (a newer
    # replacement took its place before it ran), metadata_only (same text).
    "wasla_knowledge_replacements_total": (
        "Document content replacements by outcome.",
        ("outcome",),
    ),
    # Generations published, by the document's format (RQ-21): one of
    # `DocumentSource`'s seven values. No workspace, no document.
    "wasla_knowledge_ingested_total": (
        "Document generations published, by source format.",
        ("source",),
    ),
    # Uploads refused while being read (RQ-21), by format and a closed reason:
    # `limit` (rows, columns, cells, size, archive, time), `format_mismatch`
    # (the bytes are another format), `unreadable`.
    "wasla_knowledge_format_refusals_total": (
        "Document uploads refused while being read, by source format and reason.",
        ("source", "reason"),
    ),
    # Query embeddings served from the tenant-scoped cache (RQ-26): `hit`,
    # `miss`, `error` (Redis unavailable; the provider was asked instead).
    "wasla_rag_query_embedding_cache_total": (
        "Query-embedding cache lookups by outcome.",
        ("outcome",),
    ),
    # Searches recorded in the knowledge-gap report (RQ-27). Counted only while
    # the report is enabled, so its absence means "not enabled".
    "wasla_knowledge_gap_searches_total": (
        "Empty or weak knowledge searches recorded for the gap report.",
        (),
    ),
    # Input tokens the provider served from its prompt cache (FX-1.13). No
    # labels: the share is this over `wasla_ai_input_tokens_total`-style totals
    # already on the usage rows.
    "wasla_ai_cached_input_tokens_total": (
        "Input tokens the model provider reported as served from its prompt cache.",
        (),
    ),
    # How each inbound attachment ended (MEDIA-15). `outcome` is `ready` or one
    # of the media reason tokens - a closed vocabulary of about two dozen,
    # enforced by `MEDIA_OUTCOMES` below - and nothing identifying: no
    # workspace, file, key, URL or filename. The download failure classes are
    # the subset `unavailable`, `credential_refused`, `credential_unavailable`,
    # `host_refused`, `malformed_descriptor`, `rate_limited`,
    # `download_failed` and `timeout`.
    "wasla_media_outcomes_total": (
        "Inbound attachments by how processing ended.",
        ("outcome",),
    ),
    # What the media recovery sweep did with files no attempt was finishing
    # (MEDIA-03): put back on the queue, given up on, an owed agent turn the
    # queue refused (still owed, retried), or an owed turn republished after
    # nobody took it up. Four values.
    "wasla_media_recovery_total": (
        "Stranded attachments and owed agent turns the media recovery sweep handled.",
        ("outcome",),
    ),
    # Object deletes a workspace purge owed, by how the attempt went
    # (MEDIA-07). `failed` is a store refusing; the owed level is the gauge
    # `wasla_media_purge_deletes_owed`.
    "wasla_media_purge_objects_total": (
        "Purged workspaces' object deletes, by whether the store accepted them.",
        ("outcome",),
    ),
    # What an adapter refused in a webhook delivery, by channel and reason
    # (OMNI-010, OMNI-021). The signal the audit found missing: a delivery
    # whose every entry was dropped still counted as a successful inbound
    # call, so a WhatsApp username's message could be lost with every alert
    # green. Both labels are closed - `channel` is `Channel`, `reason` is
    # `RefusalReason` - and nothing identifying ever reaches them: no
    # connection, number, sender, message or workspace.
    "wasla_inbound_entries_refused_total": (
        "Inbound webhook entries an adapter refused, by channel and reason.",
        ("channel", "reason"),
    ),
    # What became of the events an adapter accepted, by channel and closed
    # outcome: stored, a duplicate, an echo, a provider-id collision, an
    # unknown or paused connection, no owner, refused by the database, an
    # identity pairing that would have merged two contacts.
    "wasla_inbound_events_total": (
        "Inbound events by channel and what ingestion made of them.",
        ("channel", "outcome"),
    ),
    # Opt-outs recorded, by the evidence they arrived by (OMNI-030, OMNI-046):
    # a stop word, a tapped button, the provider's preference record, a
    # provider refusal, a replay of retained evidence, a colleague. Closed
    # domain (`OptOutVia`); no contact, phone or workspace.
    "wasla_opt_outs_total": (
        "Marketing opt-outs recorded, by the evidence they arrived by.",
        ("via",),
    ),
    # Request bodies refused by the size limit before any route saw them
    # (OMNI-034). A 413 used to be a log line and nothing else, so a Meta
    # delivery refused on every retry for seven days lost its messages with
    # every alert green. `route_group` is closed - `webhook` or `api` - and is
    # never a path, which a caller chooses.
    # Refused provider requests by what they tell a sender to do (OMNI-035):
    # throttled, a refused credential, a connection that cannot send, or one
    # message declined. Classified by the provider's own code, the status only
    # as a fallback. Both labels closed.
    "wasla_provider_errors_total": (
        "Refused provider requests by provider and error class.",
        ("provider", "class"),
    ),
    # Campaign recipients by how their send ended (CMP-23): sent, skipped by
    # policy, failed, abandoned because the outcome could not be known, or
    # deferred (pair rate limit, CMP-18). Closed; no campaign or contact.
    "wasla_campaign_sends_total": (
        "Campaign recipients by how their send ended.",
        ("outcome",),
    ),
    # Campaigns stopped - paused or failed by the system, or paused by an
    # admin - by `status_reason` (CMP-02, CMP-07, CMP-20). Closed vocabulary
    # (`CampaignStopReason`).
    "wasla_campaign_stops_total": (
        "Campaigns paused or failed, by the reason recorded on the campaign.",
        ("reason",),
    ),
    # The two-worker guards (CMP-01): a lease re-taken after it ran out, a
    # worker that found its lease gone and stopped, and a recipient the
    # per-recipient claim refused because another worker owned it. In normal
    # operation all three stay near zero; a rising `recipient_owned_elsewhere`
    # is two workers overlapping on one campaign, which the claim made safe
    # and which is still worth knowing about.
    "wasla_campaign_events_total": (
        "Campaign ownership events: lease takeovers, leases lost, recipients owned elsewhere.",
        ("event",),
    ),
    # A live campaign that began waiting by itself (TZ-03, LIM-04, FREQ-01):
    # quiet hours, the portfolio's daily share used, the per-contact cap, or a
    # messaging limit never read. Once per transition into a wait, never per
    # sweep. Closed vocabulary (`CampaignWaitReason`).
    "wasla_campaign_waits_total": (
        "Campaigns that began waiting by themselves, by reason.",
        ("reason",),
    ),
    # A business portfolio's messaging limit Meta stated in a value Wasla does
    # not recognise (LIM-01): treated as the lowest level, 250, never guessed
    # upward. Unlabelled; any increase is alerted (MessagingLimitUnknown).
    "wasla_campaign_messaging_limit_unknown_total": (
        "Messaging limit values Meta stated that Wasla did not recognise.",
        (),
    ),
    # Meta's `account_alerts`, by the documented limit-increase alert types
    # and `other` (LIM-01).
    "wasla_messaging_limit_alerts_total": (
        "Account alerts from Meta, by alert type.",
        ("alert_type",),
    ),
    # Template registry status changes, by what reported them (CMP-10,
    # CMQ-05): a refused send, a provider `failed` status, or Meta's
    # template status webhook.
    "wasla_template_status_updates_total": (
        "Template registry status changes, by the source that reported them.",
        ("source",),
    ),
    "wasla_http_body_too_large_total": (
        "Request bodies refused for size before reaching a route, by route group.",
        ("route_group",),
    ),
    # Entitlements (ADR-131). Every label closed - the keys, reasons, outcomes,
    # causes and actors below and nothing else; no workspace, connection,
    # contact, product, invoice or amount, so each metric's cardinality is
    # fixed for ever.
    #
    # An action the entitlements refused: a connection over capacity or of a
    # type the plan does not include (409), or an AI turn with no allowance
    # left (handed to a person).
    "wasla_entitlement_refusals_total": (
        "Actions the entitlements refused, by key and reason.",
        ("key", "reason"),
    ),
    # Each AI turn's hold and how it settled (ENT-02, ENT-03): `held` at
    # engagement, then `charged` or `released`; `hold_expired` when the sweep
    # released one nobody settled within its TTL, and `late_charge` when a
    # settle arrived after that and charged anyway. A rising `late_charge`
    # says the TTL is shorter than real turns.
    "wasla_ai_turn_charge_total": (
        "AI turn holds, and whether each was charged, released or expired.",
        ("outcome",),
    ),
    # Automatic follow-up steps (FUS-04 .. FUS-06): `sent`, `skipped` or
    # `cancelled` with the closed reason, and `not_scheduled` (reason
    # `window_closing`) for a step the window left no room for.
    "wasla_follow_up_sequence_steps_total": (
        "Automatic follow-up steps, by outcome and closed reason.",
        ("outcome", "reason"),
    ),
    # A due follow-up that waited instead of being sent (FLIM-01, FQH-01).
    "wasla_follow_up_defers_total": (
        "Follow-ups that waited for Meta's limit or the workspace's quiet hours.",
        ("reason",),
    ),
    # A step's model call that failed (FUS-04): each failure, so the one retry
    # shows as two.
    # A template header file uploaded to Meta (HMR-02, HMT-02): for a
    # campaign, a person's template or a follow-up template.
    "wasla_template_header_uploads_total": (
        "Template header files uploaded to Meta, by what they were for.",
        ("origin",),
    ),
    # Realtime hints (RT-03, RT-05): published by type; publishes that failed
    # (the business write committed anyway); streams closed, by why.
    "wasla_events_published_total": (
        "Realtime hints published to a workspace's stream, by type.",
        ("type",),
    ),
    "wasla_events_publish_failed_total": (
        "Realtime hints that could not be published; their writes committed.",
        (),
    ),
    "wasla_events_stream_closed_total": (
        "Open event streams closed by the server, by reason.",
        ("reason",),
    ),
    "wasla_follow_up_ai_failures_total": (
        "Follow-up steps whose model call failed or answered outside the shape.",
        (),
    ),
    # Capacity reductions (ENT-14, ENT-15): `opened` at a boundary, then how
    # each ended - an owner's choice, the automatic fallback, or capacity back.
    "wasla_channel_capacity_reductions_total": (
        "Channel capacity reductions opened and resolved, by cause and resolution.",
        ("cause", "resolution"),
    ),
    # Connections a reduction disabled, by who chose: an owner, or the system
    # at the grace end. Never released, never deleted.
    "wasla_channel_capacity_reduction_disables_total": (
        "Channel connections a capacity reduction disabled, by who chose.",
        ("actor",),
    ),
    # Platform grants staff withdrew before they ended (PLAT-G1), by the key
    # each raised. A capacity the withdrawal leaves short shows up as a
    # `grant_withdrawn` reduction above, never as a disable of its own.
    "wasla_platform_grant_withdrawals_total": (
        "Platform grants withdrawn by staff before they ended, by entitlement key.",
        ("key",),
    ),
}

# Closed domains of the two inbound counters. `app.core` imports nothing from
# `app.modules.channels.gateway`, so they are restated here; a test holds them equal to
# `Channel` and `RefusalReason`. Anything else is counted as `other`.
INBOUND_CHANNELS: Final = frozenset({"whatsapp", "instagram", "messenger"})
INBOUND_REFUSAL_REASONS: Final = frozenset(
    {
        "foreign_object",
        "unsupported_field",
        "missing_connection",
        "missing_event_id",
        "missing_sender",
        "identifier_too_long",
        "missing_status",
        "malformed",
    }
)
INBOUND_OUTCOMES: Final = frozenset(
    {
        "stored",
        "duplicate",
        "echo",
        "external_echo",
        "collision",
        "unknown_connection",
        "inactive_connection",
        "unowned",
        "rejected",
        "identity_conflict",
    }
)
# `OptOutVia`, restated for the same reason; a test holds them equal.
OPT_OUT_VIAS: Final = frozenset(
    {
        "message",
        "reply_action",
        "provider_preference",
        "provider_refusal",
        "provider_status",
        "replay",
        "team",
    }
)

# The closed label domain of `wasla_media_outcomes_total`: `ready` and the
# media reason tokens (`app.modules.media.rules.media_outcomes.MediaReason`), restated here
# because `core` imports nothing from `services`; a test holds the two equal.
# Anything else is counted as `unknown`, so no caller can widen the domain.
MEDIA_OUTCOMES: Final = frozenset(
    {
        "ready",
        "no_file",
        "oversize",
        "unsupported_type",
        "type_mismatch",
        "capacity",
        "unavailable",
        "nothing_stored",
        "unreadable",
        "workspace_suspended",
        "workspace_deleted",
        "channel_unavailable",
        "credential_refused",
        "credential_unavailable",
        "host_refused",
        "malformed_descriptor",
        "rate_limited",
        "download_failed",
        "timeout",
        "storage_failed",
        "upload_conflict",
        "provider_failed",
        "reader_failed",
        "abandoned",
    }
)

# Distributions written across processes, by metric name: help text, the labels
# a sample must carry, and the bucket bounds this release declares.
#
# One entry, and the labels are deliberately the *pair* the counter beside it
# already uses minus the outcome. A duration is recorded whether the call
# succeeded or failed - a provider timing out after twenty seconds is the most
# important latency this metric can hold - and splitting the distribution by
# outcome would quadruple the series to answer a question `..._requests_total`
# already answers. An operator asks "how slow is OpenAI" and "how often does it
# fail" separately, and gets each from the metric shaped for it.
# How old the oldest unanswered collection attempt is when a reconciliation
# pass runs (ADR-088). Spread over minutes to days rather than the sub-second
# spacing latency wants: everything under five minutes is inside the grace
# period and uninteresting, and the buckets an operator actually alerts on are
# the last two - an attempt outstanding for an hour means callbacks are not
# arriving, and one outstanding for a day means an invoice nobody can collect
# and possibly a customer who has already paid.
PENDING_PAYMENT_AGE_BUCKETS: Final[tuple[float, ...]] = (
    300.0,
    900.0,
    3_600.0,
    21_600.0,
    86_400.0,
    259_200.0,
)

# One indexed lookup on the database: a millisecond is normal, ten is a
# warning, a hundred is the sequential scan OMNI-029 removed coming back.
STATUS_RESOLUTION_BUCKETS: Final[tuple[float, ...]] = (
    0.0005,
    0.001,
    0.0025,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    1.0,
)

# Cosine distance runs 0 (identical) to 2 (opposite); the interesting band for
# a cut-off is 0.2 .. 1.0, so it is resolved finely there.
DISTANCE_BUCKETS: Final[tuple[float, ...]] = (
    0.1,
    0.2,
    0.3,
    0.4,
    0.5,
    0.55,
    0.6,
    0.65,
    0.7,
    0.75,
    0.8,
    0.85,
    0.9,
    1.0,
    1.2,
    2.0,
)
CONTEXT_CHARACTER_BUCKETS: Final[tuple[float, ...]] = (
    0.0,
    500.0,
    1_000.0,
    2_000.0,
    3_000.0,
    4_000.0,
    5_000.0,
    6_000.0,
    8_000.0,
)
CONTEXT_TOKEN_BUCKETS: Final[tuple[float, ...]] = (
    0.0,
    250.0,
    500.0,
    1_000.0,
    1_500.0,
    2_000.0,
    2_500.0,
    3_300.0,
)
STAGES: Final = frozenset({"sentiment", "round", "embedding", "sql", "rerank"})
DROP_REASONS: Final = frozenset(
    {"threshold", "duplicate", "validity", "budget", "scope", "margin", "document_cap"}
)
RETRIEVAL_CHANNELS: Final = frozenset({"vector", "lexical"})
CONFIDENCE_TIERS: Final = frozenset({"strong", "partial", "none"})
RERANK_OUTCOMES: Final = frozenset({"ok", "timeout", "error", "disabled"})
GROUNDING_OUTCOMES: Final = frozenset({"grounded", "ungrounded", "corrected", "handed_off"})
PRERETRIEVAL_OUTCOMES: Final = frozenset({"injected", "weak", "skipped", "refused"})
REPLACEMENT_OUTCOMES: Final = frozenset({"published", "failed", "cancelled", "metadata_only"})
DOCUMENT_SOURCES: Final = frozenset({"text", "markdown", "pdf", "csv", "xlsx", "docx", "html"})
FORMAT_REFUSAL_REASONS: Final = frozenset({"limit", "format_mismatch", "unreadable"})
QUERY_CACHE_OUTCOMES: Final = frozenset({"hit", "miss", "error"})
# Seconds, from a fast text upload to an hour-long backlog.
TIME_TO_READY_BUCKETS: Final[tuple[float, ...]] = (
    1.0,
    5.0,
    15.0,
    30.0,
    60.0,
    120.0,
    300.0,
    600.0,
    1_800.0,
    3_600.0,
)

# Passages per search, one bucket per possible count up to the top-k ceiling.
RETRIEVED_PASSAGE_BUCKETS: Final[tuple[float, ...]] = (0.0, 1.0, 2.0, 3.0, 4.0, 6.0, 8.0, 10.0)

REDIS_HISTOGRAMS: Final[dict[str, tuple[str, tuple[str, ...], tuple[float, ...]]]] = {
    "wasla_provider_request_duration_seconds": (
        "How long a call to an external provider took, whether or not it succeeded.",
        ("provider", "operation"),
        PROVIDER_LATENCY_BUCKETS,
    ),
    "wasla_oldest_pending_payment_age_seconds": (
        "Age of the oldest collection attempt whose provider outcome is unknown.",
        (),
        PENDING_PAYMENT_AGE_BUCKETS,
    ),
    # The hosted-checkout half of the same question (BILL-09, BILL-14): a
    # customer who paid on a Paymob page whose callback never arrived. Observed
    # by each reconciliation pass; an hour-old value means callbacks are not
    # reaching the deployment.
    "wasla_oldest_pending_hosted_payment_age_seconds": (
        "Age of the oldest hosted-checkout payment still pending past the grace period.",
        (),
        PENDING_PAYMENT_AGE_BUCKETS,
    ),
    # A whole knowledge search - query embedding and vector query - whatever it
    # ended in. No labels: the outcome split is the counter above.
    "wasla_rag_retrieval_duration_seconds": (
        "How long a knowledge search took, embedding included.",
        (),
        PROVIDER_LATENCY_BUCKETS,
    ),
    # The closest candidate of every search, before any threshold (RV-26): the
    # distribution a cut-off is calibrated from. Labelled by the embedding model,
    # a deployment setting, because distances from two models are not one
    # distribution.
    "wasla_rag_best_distance": (
        "Cosine distance of the closest candidate of each knowledge search.",
        ("model",),
        DISTANCE_BUCKETS,
    ),
    # From asking for an index to the generation being searchable (FX-4.8): a
    # generation's creation to its publish, whatever triggered it.
    "wasla_knowledge_time_to_ready_seconds": (
        "Seconds from a generation being requested to it being published.",
        (),
        TIME_TO_READY_BUCKETS,
    ),
    # Characters of serialized context a search handed the model.
    "wasla_rag_context_characters": (
        "Characters of knowledge context a search returned to the model.",
        (),
        CONTEXT_CHARACTER_BUCKETS,
    ),
    # Estimated tokens of context a search handed the model (RQ-12): the unit
    # the budget is now counted in. Beside the characters histogram, which is
    # kept so a dashboard built on it does not go blank.
    "wasla_rag_context_tokens": (
        "Estimated tokens of knowledge context a search returned to the model.",
        (),
        CONTEXT_TOKEN_BUCKETS,
    ),
    # Each retrieval channel's database time (RQ-15): `vector`, `lexical`.
    "wasla_rag_search_seconds": (
        "How long one retrieval channel's query took.",
        ("channel",),
        PROVIDER_LATENCY_BUCKETS,
    ),
    # One stage of an agent turn (FX-1.13): `sentiment`, `round` (each model
    # round), `embedding` and `sql` (a knowledge search's two halves).
    "wasla_ai_stage_seconds": (
        "How long one stage of an agent turn took.",
        ("stage",),
        PROVIDER_LATENCY_BUCKETS,
    ),
    # How many passages a search handed the model. Bounded by the top-k ceiling,
    # so the buckets are the whole domain.
    "wasla_rag_retrieved_passages": (
        "Passages a knowledge search returned after the relevance threshold.",
        (),
        RETRIEVED_PASSAGE_BUCKETS,
    ),
    # How long one tool call took, from the executor taking it up to its
    # terminal state (TOOL-11). Labelled by tool alone: the outcome split is the
    # counter above, and crossing the two would multiply the series for a
    # question nobody asks. Provider-latency buckets, because the one tool that
    # calls anybody else dominates the distribution.
    # How long resolving a delivery status to the message it names took
    # (OMNI-029). Every status webhook takes this path - WhatsApp reports three
    # per message - and it was a sequential scan of `messages` until the
    # workspaces joined the predicate; this is how a regression would show.
    # Labelled by channel alone, a closed domain.
    "wasla_status_resolution_duration_seconds": (
        "How long resolving a delivery status to its message took.",
        ("channel",),
        STATUS_RESOLUTION_BUCKETS,
    ),
    "wasla_agent_tool_execution_duration_seconds": (
        "How long an agent tool call took, refusals included.",
        ("tool",),
        PROVIDER_LATENCY_BUCKETS,
    ),
}


def _field(labels: Mapping[str, str]) -> str:
    """The hash field one label combination occupies.

    Sorted, so the same combination always lands on the same field however the
    call site spelled it.
    """
    return ",".join(f"{key}={labels[key]}" for key in sorted(labels))


def _parse_field(field: str) -> dict[str, str] | None:
    """Labels back out of a hash field, or None if the field does not parse.

    **An empty field is an answer rather than a failure.** A metric with no
    labels occupies exactly one hash field, and `_field({})` spells that field
    as the empty string - so reading it as unparseable meant every sample of an
    unlabelled cross-process metric was written to Redis and then dropped on
    the way out. `wasla_oldest_pending_payment_age_seconds` is the only one, and
    it is the metric ADR-088 nominates as the alerting signal for an attempt
    nobody can resolve: the exposition carried its HELP and TYPE and never a
    single bucket, so the alert written against it could not fire.

    None is still returned for a field that is genuinely malformed - a part
    with no `=`, or an empty key - which is what keeps a field written by an
    older release from being read as a label combination it is not.
    """
    if not field:
        return {}
    labels: dict[str, str] = {}
    for part in field.split(","):
        key, separator, value = part.partition("=")
        if not separator or not key:
            return None
        labels[key] = value
    return labels


# Where cross-process counters are written, set once per process at start-up.
#
# Module-level, like `REGISTRY` above and for the same reason: a counter
# belongs to the code that emits it, not to a request. The alternative was
# threading a Redis handle through `WhatsAppClient`, `ResponsesClient` and
# every Paymob provider - none of which has one, all of which would then take
# an argument they use for nothing but counting. That is instrumentation
# owning the code it observes, which is the thing this whole module is
# supposed to avoid.
#
# Unset is the ordinary state in a test and in any process that has not opted
# in, and it makes every `record_*` call below a no-op rather than an error.
_sink: Redis | None = None


def set_counter_sink(redis: Redis | None) -> None:
    """Point cross-process counters at this process's Redis client."""
    global _sink
    _sink = redis


def counter_sink() -> Redis | None:
    return _sink


async def _increment(metric: str, labels: Mapping[str, str]) -> None:
    await _increment_by(metric, labels, 1)


async def _increment_by(metric: str, labels: Mapping[str, str], amount: int) -> None:
    redis = _sink
    if redis is None:
        return
    try:
        await cast("Any", redis.hincrby(f"{COUNTER_PREFIX}:{metric}", _field(labels), amount))
    except Exception:
        # A counter that cannot be written is a sample lost, and losing a
        # sample is not a reason to fail the work being sampled.
        logger.warning(
            "metrics.record_failed",
            extra={"event": "metrics.record_failed", "metric": metric},
        )


async def _observe(
    metric: str,
    labels: Mapping[str, str],
    value: float,
    bounds: tuple[float, ...],
) -> None:
    """Add one observation to a cross-process distribution.

    **Two commands, not eleven.** A Prometheus histogram is cumulative, so the
    obvious implementation increments every bucket at or above the observed
    value. Written to Redis that would be one command per bucket on a path that
    runs beside every provider call. Instead the bucket the value *lands in* is
    incremented, and `render_histogram_lines` accumulates at scrape time -
    which produces exactly the same exposition, and moves the cost from the
    thousands of calls to the handful of scrapes.

    Pipelined without a transaction: the two fields are independent, and a
    crash between them loses the tail of one sample rather than corrupting
    anything. Not worth a `MULTI` on the request path.
    """
    redis = _sink
    if redis is None:
        return
    bound = bucket_for(value, bounds)
    suffix = "le=+Inf" if bound is None else f"le={bound!r}"
    prefix = _field(labels)
    try:
        pipeline = redis.pipeline(transaction=False)
        pipeline.hincrby(f"{HISTOGRAM_PREFIX}:{metric}", f"{prefix}{BUCKET_SEPARATOR}{suffix}", 1)
        pipeline.hincrbyfloat(
            f"{HISTOGRAM_PREFIX}:{metric}",
            f"{prefix}{BUCKET_SEPARATOR}{SUM_FIELD}",
            value,
        )
        await cast("Any", pipeline.execute())
    except Exception:
        logger.warning(
            "metrics.record_failed",
            extra={"event": "metrics.record_failed", "metric": metric},
        )


async def record_job_outcome(
    *,
    queue: str,
    outcome: JobOutcome,
    category: str | None = None,
) -> None:
    """One finished attempt at a queued job.

    `category` is a `FailureCategory` member for anything that did not
    succeed. It is passed as a string rather than the enum so this module
    stays free of an import from `app.workers`, which imports the application
    the way a leaf should not.
    """
    await _increment("wasla_jobs_total", {"queue": queue, "outcome": str(outcome)})
    if category is not None:
        await _increment("wasla_job_failures_total", {"queue": queue, "category": category})


async def record_provider_call(
    *,
    provider: Provider,
    operation: str,
    outcome: CallOutcome,
    duration_seconds: float | None = None,
) -> None:
    """One call to somebody else's API.

    `operation` is a short constant chosen at the call site — `send_message`,
    `respond`, `create_intention` — and never anything derived from the
    request. A handful per provider is the intended domain.

    `duration_seconds` is how long the whole operation took, including any
    retries the client made inside it, because that is the number the work
    waited on. It is optional for the one call that is not an outbound request
    at all: an inbound WhatsApp delivery is counted here so an operator can see
    Meta has stopped calling, and it has no duration this process could
    measure.
    """
    await _increment(
        "wasla_provider_requests_total",
        {"provider": str(provider), "operation": operation, "outcome": str(outcome)},
    )
    if duration_seconds is not None:
        metric = "wasla_provider_request_duration_seconds"
        await _observe(
            metric,
            {"provider": str(provider), "operation": operation},
            duration_seconds,
            REDIS_HISTOGRAMS[metric][2],
        )


async def record_provider_attempt(
    *,
    provider: Provider,
    operation: str,
    outcome: CallOutcome,
) -> None:
    """One HTTP attempt inside a provider call, whether or not it is retried.

    Recorded beside `record_provider_call` rather than instead of it: the call's
    final outcome is what a turn experienced, and the attempts are what the
    provider did. A rate limit the retry absorbed shows up only here.
    """
    await _increment(
        "wasla_provider_attempts_total",
        {"provider": str(provider), "operation": operation, "outcome": str(outcome)},
    )


async def record_ingestion_outcome(outcome: str) -> None:
    """One ingestion job, by how it ended (an `IndexingOutcome` value)."""
    await _increment("wasla_rag_ingestion_outcomes_total", {"outcome": outcome})


async def record_retrieval(
    *,
    outcome: str,
    duration_seconds: float,
    passages: int,
    model: str | None = None,
    best_distance: float | None = None,
    dropped: Mapping[str, int] | None = None,
    context_characters: int | None = None,
    context_tokens: int | None = None,
    candidates: Mapping[str, int] | None = None,
    channel_seconds: Mapping[str, float] | None = None,
    tier: str | None = None,
) -> None:
    """One knowledge search: `found`, `empty` or `failed`, how long, how many kept.

    And, for a search that reached the database, what it saw (RV-26): the
    closest distance before any threshold, how many candidates were dropped and
    why, and how much context it returned - never which workspace, never text.
    """
    await _increment("wasla_rag_retrievals_total", {"outcome": outcome})
    await _observe(
        "wasla_rag_retrieval_duration_seconds", {}, duration_seconds, PROVIDER_LATENCY_BUCKETS
    )
    await _observe("wasla_rag_retrieved_passages", {}, float(passages), RETRIEVED_PASSAGE_BUCKETS)
    if best_distance is not None and model is not None:
        await _observe("wasla_rag_best_distance", {"model": model}, best_distance, DISTANCE_BUCKETS)
    for reason, count in (dropped or {}).items():
        if count and reason in DROP_REASONS:
            await _increment_by("wasla_rag_passages_dropped_total", {"reason": reason}, count)
    if context_characters is not None:
        await _observe(
            "wasla_rag_context_characters", {}, float(context_characters), CONTEXT_CHARACTER_BUCKETS
        )
    if context_tokens is not None:
        await _observe("wasla_rag_context_tokens", {}, float(context_tokens), CONTEXT_TOKEN_BUCKETS)
    for channel, count in (candidates or {}).items():
        if count and channel in RETRIEVAL_CHANNELS:
            await _increment_by("wasla_rag_retrieval_candidates_total", {"channel": channel}, count)
    for channel, seconds in (channel_seconds or {}).items():
        if channel in RETRIEVAL_CHANNELS:
            await _observe(
                "wasla_rag_search_seconds", {"channel": channel}, seconds, PROVIDER_LATENCY_BUCKETS
            )
    if tier is not None and tier in CONFIDENCE_TIERS:
        await _increment("wasla_rag_confidence_tier_total", {"tier": tier})


async def record_rerank(outcome: str) -> None:
    """One re-rank attempt (RQ-16), by closed outcome."""
    if outcome in RERANK_OUTCOMES:
        await _increment("wasla_rag_rerank_total", {"outcome": outcome})


async def record_number_grounding(outcome: str, count: int = 1) -> None:
    """Numbers of a reply checked against what the turn retrieved (RQ-19)."""
    if count and outcome in GROUNDING_OUTCOMES:
        await _increment_by("wasla_rag_number_grounding_total", {"outcome": outcome}, count)


async def record_preretrieval(outcome: str) -> None:
    """One pre-retrieval decision (RQ-20), by closed outcome."""
    if outcome in PRERETRIEVAL_OUTCOMES:
        await _increment("wasla_rag_preretrieval_total", {"outcome": outcome})


async def record_ai_stage(stage: str, duration_seconds: float) -> None:
    """How long one stage of an agent turn took (FX-1.13). `stage` is one of `STAGES`."""
    if stage in STAGES:
        await _observe(
            "wasla_ai_stage_seconds", {"stage": stage}, duration_seconds, PROVIDER_LATENCY_BUCKETS
        )


async def record_cached_input_tokens(tokens: int) -> None:
    """Input tokens a provider response reported as served from its prompt cache."""
    if tokens > 0:
        await _increment_by("wasla_ai_cached_input_tokens_total", {}, tokens)


async def record_extraction_warnings(warnings: Mapping[str, int]) -> None:
    """Lines an extraction flagged, per warning code (RQ-04)."""
    for code, count in warnings.items():
        if count:
            await _increment_by("wasla_knowledge_extraction_warnings_total", {"code": code}, count)


async def record_replacement(outcome: str) -> None:
    """One document content replacement's outcome (RQ-06)."""
    if outcome in REPLACEMENT_OUTCOMES:
        await _increment("wasla_knowledge_replacements_total", {"outcome": outcome})


async def record_ingested(source: str, *, seconds_to_ready: float | None = None) -> None:
    """One generation published, by its document's format (RQ-21), and how long it took."""
    if source in DOCUMENT_SOURCES:
        await _increment("wasla_knowledge_ingested_total", {"source": source})
    if seconds_to_ready is not None and seconds_to_ready >= 0:
        await _observe(
            "wasla_knowledge_time_to_ready_seconds", {}, seconds_to_ready, TIME_TO_READY_BUCKETS
        )


async def record_format_refusal(source: str, reason: str) -> None:
    """One upload refused while being read (RQ-21), by format and closed reason."""
    if source in DOCUMENT_SOURCES and reason in FORMAT_REFUSAL_REASONS:
        await _increment(
            "wasla_knowledge_format_refusals_total", {"source": source, "reason": reason}
        )


async def record_query_cache(outcome: str) -> None:
    """One query-embedding cache lookup (RQ-26)."""
    if outcome in QUERY_CACHE_OUTCOMES:
        await _increment("wasla_rag_query_embedding_cache_total", {"outcome": outcome})


async def record_gap_search() -> None:
    """One search recorded in the knowledge-gap report (RQ-27)."""
    await _increment("wasla_knowledge_gap_searches_total", {})


async def record_agent_turn_outcome(outcome: str) -> None:
    """One finished agent turn, by how it ended.

    `outcome` is a `TurnOutcome` value, passed as a string so this leaf module
    does not import the models, the same arrangement `record_job_outcome` has
    with `FailureCategory`.
    """
    await _increment("wasla_agent_turn_outcomes_total", {"outcome": outcome})


async def record_circuit_opened(provider: str) -> None:
    """One provider's circuit opening (ARCH-15)."""
    await _increment("wasla_provider_circuit_opened_total", {"provider": provider})


async def record_agent_turn_recovery(
    *, republished: int, publish_failed: int, handed_over: int
) -> None:
    """One sweep over the owed turns nobody was running (ARCH-02)."""
    for outcome, count in (
        ("republished", republished),
        ("publish_failed", publish_failed),
        ("handed_over", handed_over),
    ):
        if count:
            await _increment_by("wasla_agent_turn_recovery_total", {"outcome": outcome}, count)


#: What a tool call is counted as. Six values, closed, and deliberately coarser
#: than `ToolExecutionReason`: an operator graphs "denied" and drills into the
#: reason in the table, rather than carrying eighteen reason labels in Redis.
TOOL_OUTCOMES: Final[tuple[str, ...]] = (
    "succeeded",
    "rejected",
    "denied",
    "failed",
    "duplicate",
    "ambiguous",
)

#: The label a tool this deployment does not implement is counted under. A name
#: the model invented must not become a label of its own - the conversation
#: contains text a stranger wrote, and that is the shape of a cardinality leak.
UNKNOWN_TOOL: Final = "unknown"


async def record_tool_execution(
    *,
    tool: str,
    outcome: str,
    duration_seconds: float,
) -> None:
    """One agent tool call: which tool, how it ended, how long it took.

    `tool` must already have been checked against the registry by the caller -
    see `UNKNOWN_TOOL`. `outcome` is one of `TOOL_OUTCOMES`, passed as a string
    so this leaf module does not import the models, the same arrangement
    `record_agent_turn_outcome` has with `TurnOutcome`.
    """
    await _increment("wasla_agent_tool_executions_total", {"tool": tool, "outcome": outcome})
    await _observe(
        "wasla_agent_tool_execution_duration_seconds",
        {"tool": tool},
        duration_seconds,
        PROVIDER_LATENCY_BUCKETS,
    )


@dataclass(slots=True)
class ProviderCall:
    """One call to somebody else, timed from the moment it was started.

    The alternative was a `duration_seconds=` argument at every exit of every
    provider client, computed from a `perf_counter()` the call site had to
    remember to take. There are four clients and sixteen exits between them,
    each recording a different outcome, and "the one that forgot to time
    itself" is exactly the kind of omission that shows up as a metric quietly
    missing a provider rather than as a failure.

    So the clock starts when the object is made, which is the first statement
    of the operation, and every exit says only how it ended.

    `record` swallows, because everything in this module does: a call to
    somebody else's API must not fail because the observation of it did.
    """

    provider: Provider
    operation: str
    _started: float = field(default_factory=perf_counter, init=False)
    # Wall-clock beside the monotonic one, because a span is placed on a
    # timeline shared with other processes and `perf_counter` has no epoch.
    # The duration still comes from `perf_counter`, which is the clock that
    # cannot go backwards when somebody adjusts the system time mid-call.
    _started_ns: int = field(default_factory=time_ns, init=False)

    async def record(self, outcome: CallOutcome) -> None:
        """Close the call: one counter, one latency sample, one span.

        The span is written *after the fact*, with the start time this object
        recorded and the end time now. That is deliberate rather than a
        shortcut around a context manager: every provider client here is a
        retry loop with a dozen exits, and a span opened at the top would have
        to be closed on all of them. Created and ended in one statement, there
        is no path on which one is left open.

        Nothing runs inside a provider call, so nothing is lost by the span not
        being the current one while the call is in flight.
        """
        await record_provider_call(
            provider=self.provider,
            operation=self.operation,
            outcome=outcome,
            duration_seconds=perf_counter() - self._started,
        )
        record_span(
            f"provider.{self.provider}.{self.operation}",
            kind=SpanKind.CLIENT,
            started_at_ns=self._started_ns,
            attributes={
                PROVIDER: str(self.provider),
                PROVIDER_OPERATION: self.operation,
                PROVIDER_OUTCOME: str(outcome),
            },
            # The outcome enum, never the provider's own reason: their error
            # catalogue is unbounded, changes without notice, and its text can
            # echo the request.
            error=None if outcome is CallOutcome.SUCCESS else str(outcome),
        )

    async def attempt(self, outcome: CallOutcome) -> None:
        """Count one attempt inside this call (AI-09); `record` still closes it."""
        await record_provider_attempt(
            provider=self.provider,
            operation=self.operation,
            outcome=outcome,
        )


async def record_retention_pass(*, purged: int, failed: int, pending: int) -> None:
    """One retention sweep's result.

    `pending` is a level rather than a count of events, and it is written to a
    counter anyway - deliberately. The alternative was a fourth mechanism for
    cross-process gauges, and what an operator actually asks of this number is
    "is it going up?", which a monotonically-increasing sum answers as well as a
    gauge does while costing nothing new. Documented here because a counter
    named like a level is exactly the sort of thing somebody reads wrongly.
    """
    if purged:
        await _increment_by("wasla_media_retention_total", {"outcome": "purged"}, purged)
    if failed:
        await _increment_by("wasla_media_retention_total", {"outcome": "failed"}, failed)
    if pending:
        await _increment_by("wasla_media_retention_total", {"outcome": "pending"}, pending)


async def record_webhook_payload_retention(*, redacted: int, pending: int) -> None:
    """One webhook payload retention pass (DB-011). See the counter's note."""
    if redacted:
        await _increment_by(
            "wasla_webhook_payload_retention_total", {"outcome": "redacted"}, redacted
        )
    if pending:
        await _increment_by(
            "wasla_webhook_payload_retention_total", {"outcome": "pending"}, pending
        )


def _inbound_channel(channel: str) -> str:
    return channel if channel in INBOUND_CHANNELS else "other"


async def record_inbound_refusals(channel: str, refused: Mapping[str, int]) -> None:
    """Count what an adapter refused in one delivery (OMNI-021). Best-effort."""
    label = _inbound_channel(channel)
    for reason, count in refused.items():
        if count <= 0:
            continue
        await _increment_by(
            "wasla_inbound_entries_refused_total",
            {
                "channel": label,
                "reason": reason if reason in INBOUND_REFUSAL_REASONS else "other",
            },
            count,
        )


async def record_inbound_outcomes(channel: str, outcomes: Mapping[str, int]) -> None:
    """Count what ingestion made of one delivery's events, by closed outcome."""
    label = _inbound_channel(channel)
    for outcome, count in outcomes.items():
        if count <= 0:
            continue
        await _increment_by(
            "wasla_inbound_events_total",
            {"channel": label, "outcome": outcome if outcome in INBOUND_OUTCOMES else "other"},
            count,
        )


async def record_status_resolutions(channel: str, durations: Sequence[float]) -> None:
    """Observe one delivery's status lookups (OMNI-029). Best-effort."""
    label = _inbound_channel(channel)
    for seconds in durations:
        await _observe(
            "wasla_status_resolution_duration_seconds",
            {"channel": label},
            seconds,
            STATUS_RESOLUTION_BUCKETS,
        )


async def record_opt_outs(by_via: Mapping[str, int]) -> None:
    """Count opt-outs recorded, by the evidence they arrived by. Best-effort."""
    for via, count in by_via.items():
        if count <= 0:
            continue
        await _increment_by(
            "wasla_opt_outs_total", {"via": via if via in OPT_OUT_VIAS else "other"}, count
        )


#: The closed domains of the campaign counters. `app.core` imports no model,
#: so they are restated; tests hold them equal to `CampaignStopReason` and the
#: outcomes `CampaignService` records.
CAMPAIGN_SEND_OUTCOMES: Final = frozenset({"sent", "skipped", "failed", "abandoned", "deferred"})
CAMPAIGN_STOP_REASONS: Final = frozenset(
    {
        "workspace_suspended",
        "workspace_deleted",
        "subscription_suspended",
        "admin_paused",
        "template_removed",
        "template_not_approved",
        "template_withdrawn",
        "template_category",
        "template_parameters_refused",
        "connection_disabled",
        "credential_refused",
        "connection_refused",
        "provider_unreachable",
        "repeated_batch_failure",
        "header_media_unavailable",
        "header_media_refused",
        "meta_quality_review",
    }
)
CAMPAIGN_EVENTS: Final = frozenset(
    {
        "lease_taken_over",
        "lease_lost",
        "recipient_owned_elsewhere",
        # A campaign's header file uploaded to Meta: the first time, again
        # because the id was older than the refresh age, and again because a
        # send was answered "media unknown" (HM-04, HM-05, HM-06).
        "header_media_uploaded",
        "header_media_refreshed",
        "header_media_reupload_on_send",
        # The campaigns page (PG-02, PG-09, PG-14, LIM-05): a draft copied, a
        # test sent to the admin, a recipient list exported, and a schedule
        # whose plan spreads over more than one day.
        "duplicated",
        "test_sent",
        "exported",
        "plan_spread",
    }
)
CAMPAIGN_WAIT_REASONS: Final = frozenset(
    {"quiet_hours", "daily_limit", "contact_cap", "limit_unknown"}
)
TEMPLATE_STATUS_SOURCES: Final = frozenset({"send_writeback", "status_webhook", "template_webhook"})


async def record_campaign_send(outcome: str) -> None:
    """One campaign recipient's send outcome (CMP-23). Best-effort."""
    await _increment(
        "wasla_campaign_sends_total",
        {"outcome": outcome if outcome in CAMPAIGN_SEND_OUTCOMES else "other"},
    )


async def record_campaign_stop(reason: str) -> None:
    """One campaign paused or failed, by its recorded reason. Best-effort."""
    await _increment(
        "wasla_campaign_stops_total",
        {"reason": reason if reason in CAMPAIGN_STOP_REASONS else "other"},
    )


async def record_campaign_event(event: str) -> None:
    """One campaign ownership event (CMP-01). Best-effort."""
    await _increment(
        "wasla_campaign_events_total",
        {"event": event if event in CAMPAIGN_EVENTS else "other"},
    )


async def record_campaign_wait(reason: str) -> None:
    """One live campaign that began waiting by itself (TZ-03, LIM-04). Best-effort."""
    await _increment(
        "wasla_campaign_waits_total",
        {"reason": reason if reason in CAMPAIGN_WAIT_REASONS else "other"},
    )


MESSAGING_LIMIT_ALERT_TYPES: Final = frozenset(
    {
        "INCREASED_CAPABILITIES_ELIGIBILITY_DEFERRED",
        "INCREASED_CAPABILITIES_ELIGIBILITY_FAILED",
        "INCREASED_CAPABILITIES_ELIGIBILITY_NEED_MORE_INFO",
    }
)


async def record_messaging_limit_unknown() -> None:
    """One messaging limit value Wasla did not recognise (LIM-01). Best-effort."""
    await _increment("wasla_campaign_messaging_limit_unknown_total", {})


async def record_messaging_limit_alert(alert_type: str) -> None:
    """One `account_alerts` delivery, by type (LIM-01). Best-effort."""
    await _increment(
        "wasla_messaging_limit_alerts_total",
        {"alert_type": alert_type if alert_type in MESSAGING_LIMIT_ALERT_TYPES else "other"},
    )


async def record_template_status_update(source: str) -> None:
    """One template registry status change, by its source (CMP-10, CMQ-05). Best-effort."""
    await _increment(
        "wasla_template_status_updates_total",
        {"source": source if source in TEMPLATE_STATUS_SOURCES else "other"},
    )


#: The closed domain of `wasla_provider_errors_total{class}` - `MetaErrorClass`,
#: restated so `app.core` imports no integration; a test holds them equal.
PROVIDER_ERROR_CLASSES: Final = frozenset({"throttled", "credential", "connection", "per_message"})


async def record_provider_error(provider: Provider, error_class: str) -> None:
    """One provider refusal, by the class its code puts it in (OMNI-035). Best-effort."""
    await _increment(
        "wasla_provider_errors_total",
        {
            "provider": str(provider),
            "class": error_class if error_class in PROVIDER_ERROR_CLASSES else "other",
        },
    )


#: The closed domain of `wasla_http_body_too_large_total{route_group}`.
BODY_LIMIT_ROUTE_GROUPS: Final = frozenset({"webhook", "api"})


async def record_body_too_large(route_group: str) -> None:
    """One request body refused for size (OMNI-034). Best-effort."""
    await _increment(
        "wasla_http_body_too_large_total",
        {"route_group": route_group if route_group in BODY_LIMIT_ROUTE_GROUPS else "other"},
    )


async def record_media_outcome(outcome: str) -> None:
    """One attachment reached its terminal state (MEDIA-15)."""
    label = outcome if outcome in MEDIA_OUTCOMES else "unknown"
    await _increment("wasla_media_outcomes_total", {"outcome": label})


async def record_media_recovery(
    *, requeued: int, abandoned: int, release_failed: int, release_recovered: int = 0
) -> None:
    """One recovery sweep's decisions (MEDIA-03), and its owed-turn republishing."""
    if requeued:
        await _increment_by("wasla_media_recovery_total", {"outcome": "requeued"}, requeued)
    if abandoned:
        await _increment_by("wasla_media_recovery_total", {"outcome": "abandoned"}, abandoned)
    if release_failed:
        await _increment_by(
            "wasla_media_recovery_total", {"outcome": "release_failed"}, release_failed
        )
    if release_recovered:
        await _increment_by(
            "wasla_media_recovery_total", {"outcome": "release_recovered"}, release_recovered
        )


async def record_media_purge_objects(*, deleted: int, failed: int) -> None:
    """One purge drain's object deletes (MEDIA-07)."""
    if deleted:
        await _increment_by("wasla_media_purge_objects_total", {"outcome": "deleted"}, deleted)
    if failed:
        await _increment_by("wasla_media_purge_objects_total", {"outcome": "failed"}, failed)


async def record_upload_reconciliation(
    *,
    finalized: int,
    missing: int,
    mismatched: int,
    unreachable: int,
    pending: int,
    quarantined: int,
) -> None:
    """One reconciliation pass's result (ADR-087).

    `pending` and `mismatched` are levels written to a counter, for the reason
    `record_retention_pass` sets out: what an operator asks of either is "is it
    going up?", and a monotonic sum answers that as well as a gauge would
    without a fourth mechanism for cross-process gauges.

    The two are not redundant with the per-pass verdicts beside them.
    `mismatched` counts what *this* pass discovered; `quarantined` counts
    everything still in that state, which is what stays above zero until
    somebody looks at it.

    Six plain integers rather than the reconciler's own result object, so this
    module keeps importing nothing from `app.services` - `core` is underneath
    the services, and a metric writer that had to know a service's types would
    invert that.
    """
    counts = {
        "finalized": finalized,
        "missing": missing,
        "mismatched": mismatched,
        "unreachable": unreachable,
        "pending": pending,
        "quarantined": quarantined,
    }
    for label, amount in counts.items():
        if amount:
            await _increment_by(
                "wasla_media_upload_reconciliation_total", {"outcome": label}, amount
            )


async def record_payment_reconciliation(
    *,
    settled: int,
    failed: int,
    abandoned: int,
    still_pending: int,
    not_found: int,
    unreachable: int,
    pending: int,
    oldest_pending_seconds: float,
) -> None:
    """One reconciliation pass's result (ADR-088).

    One label with seven fixed values, and no identifier among them: no
    workspace, no invoice, no payment, no provider reference, no amount. A
    payment's value is exactly what a metric label domain must never be keyed
    on, and a reference is unbounded.

    `pending` is a level written to a counter, for the reason
    `record_upload_reconciliation` sets out: what an operator asks of it is "is
    it going up", and a monotonic sum answers that as well as a gauge would
    without a fourth mechanism for cross-process gauges.

    `oldest_pending_seconds` is the one figure that is not a count, and it is
    the one an alert should fire on. A backlog of one is a callback in flight;
    a backlog of one that is a day old is an invoice nobody can collect and
    possibly a customer who has already paid. It is written as its own metric
    rather than squeezed into the counter, because adding ages together is
    meaningless.
    """
    counts = {
        "settled": settled,
        "failed": failed,
        "abandoned": abandoned,
        "still_pending": still_pending,
        "not_found": not_found,
        "unreachable": unreachable,
        "pending": pending,
    }
    for label, amount in counts.items():
        if amount:
            await _increment_by("wasla_payment_reconciliation_total", {"outcome": label}, amount)
    if oldest_pending_seconds > 0:
        metric = "wasla_oldest_pending_payment_age_seconds"
        await _observe(metric, {}, oldest_pending_seconds, REDIS_HISTOGRAMS[metric][2])


# The closed label domains of the billing outcome counters (BILL-14). A value
# outside its metric's set is counted as `other`, so no caller - and nothing a
# provider sends - can widen a label domain.
BILLING_OUTCOMES: Final[dict[str, frozenset[str]]] = {
    "wasla_billing_checkouts_total": frozenset({"created", "settled", "failed"}),
    "wasla_billing_payments_total": frozenset(
        {"succeeded", "declined", "failed", "refused", "mismatched", "duplicate"}
    ),
    "wasla_billing_renewals_total": frozenset(
        {
            "invoiced",
            "charge_requested",
            "not_sent",
            "provider_refused",
            "outcome_unknown",
            "permanent_failure",
            "skipped",
        }
    ),
    "wasla_billing_callbacks_total": frozenset(
        {
            "applied",
            "duplicate",
            "unmatched",
            "mismatched",
            "no_change",
            "refused",
            "declined",
            "rejected_signature",
        }
    ),
    "wasla_billing_refunds_total": frozenset(
        {"requested", "refused", "confirmed", "review_requested"}
    ),
    "wasla_billing_hosted_reconciliation_total": frozenset(
        {"settled", "declined", "still_pending", "not_found", "unreachable", "expired", "reversed"}
    ),
    "wasla_billing_incidents_total": frozenset(
        {
            "duplicate_payment",
            "refused_settlement",
            "mismatched_callback",
            "unknown_callback",
            "permanent_provider_error",
            "recovered_by_reconciliation",
            "refund_requested",
            "topup_paid_but_not_granted",
            "topup_duplicate_payment",
            "topup_refund_after_consumption",
            "topup_entitlement_reversal_blocked",
            "topup_unknown_callback",
            "custom_plan_scope_mismatch",
        }
    ),
    "wasla_ai_turn_charge_total": frozenset(
        {"held", "charged", "released", "hold_expired", "late_charge"}
    ),
    "wasla_follow_up_defers_total": frozenset({"portfolio_limit", "quiet_hours"}),
    "wasla_template_header_uploads_total": frozenset({"campaign", "manual", "follow_up"}),
    "wasla_events_published_total": frozenset(
        {
            "message.created",
            "message.status",
            "conversation.updated",
            "follow_up.updated",
            "campaign.changed",
        }
    ),
    "wasla_events_stream_closed_total": frozenset(
        {
            "token_changed",
            "membership_revoked",
            "workspace_switched",
            "workspace_unavailable",
            "server_restart",
        }
    ),
    "wasla_channel_capacity_reduction_disables_total": frozenset({"owner", "system"}),
}


_TOPUP_ENTITLEMENTS: Final[frozenset[str]] = frozenset(
    {
        "period_messages",
        "period_ai_turns",
        "period_campaign_messages",
        "storage_bytes",
        "channel_connections",
        "team_members",
        "knowledge_documents",
    }
)

# The closed domains of the multi-label billing counters (ADR-113), per label.
# A value outside its domain is counted as `other`, exactly like
# `BILLING_OUTCOMES`: nothing a caller or a provider sends can widen a series.
BILLING_LABEL_DOMAINS: Final[dict[str, dict[str, frozenset[str]]]] = {
    "wasla_billing_topup_checkout_total": {
        "entitlement": _TOPUP_ENTITLEMENTS,
        "outcome": frozenset({"created", "refused", "failed"}),
    },
    "wasla_billing_topup_grant_total": {
        "entitlement": _TOPUP_ENTITLEMENTS,
        "source": frozenset({"purchase", "platform_grant"}),
        "outcome": frozenset({"granted", "not_granted"}),
    },
    "wasla_billing_topup_purchase_total": {
        "entitlement": _TOPUP_ENTITLEMENTS,
        "outcome": frozenset(
            {
                "settled",
                "expired",
                "cancelled",
                "refund_review",
                "kept",
                "withdrawn",
                "callback_mismatched",
                "stuck",
            }
        ),
    },
    "wasla_billing_custom_plan_total": {
        "operation": frozenset(
            {
                "create",
                "preview",
                "assign",
                "schedule",
                "version",
                # Offers (ADR-114).
                "offer",
                "offer_accept",
                "offer_decline",
                "offer_cancel",
                "offer_expire",
            }
        ),
        "outcome": frozenset({"succeeded", "refused", "failed"}),
    },
    "wasla_platform_grant_withdrawals_total": {"key": _TOPUP_ENTITLEMENTS},
    "wasla_entitlement_refusals_total": {
        "key": frozenset({"channel_connections", "allowed_channel_types", "period_ai_turns"}),
        "reason": frozenset({"capacity_exceeded", "type_not_allowed", "quota_exhausted"}),
    },
    "wasla_channel_capacity_reductions_total": {
        "cause": frozenset(
            {
                "downgrade",
                "topup_expired",
                "topup_withdrawn",
                "grant_expired",
                "migration",
                "grant_withdrawn",
            }
        ),
        "resolution": frozenset(
            {"opened", "resolved_by_owner", "resolved_automatically", "no_longer_needed"}
        ),
    },
}


def _closed(metric: str, value: str) -> str:
    """`value` if it is in the metric's closed domain, else `other`."""
    return value if value in BILLING_OUTCOMES[metric] else "other"


def _closed_labels(metric: str, labels: Mapping[str, str]) -> dict[str, str]:
    """Every label of a multi-label billing counter, each clamped to its domain."""
    domains = BILLING_LABEL_DOMAINS[metric]
    return {name: (value if value in domains[name] else "other") for name, value in labels.items()}


async def _tolerate(recording: Awaitable[None]) -> None:
    """Await a recording; a metric sink that fails loses the sample, not the caller."""
    try:
        await recording
    except Exception:
        logger.warning("metrics.record_failed", extra={"event": "metrics.record_failed"})


async def record_billing_checkout(outcome: str) -> None:
    """A hosted checkout was created, settled or failed (BILL-14)."""
    metric = "wasla_billing_checkouts_total"
    await _tolerate(_increment(metric, {"outcome": _closed(metric, outcome)}))


async def record_billing_payment(outcome: str) -> None:
    """What settlement decided about one provider payment (BILL-14)."""
    metric = "wasla_billing_payments_total"
    await _tolerate(_increment(metric, {"outcome": _closed(metric, outcome)}))


async def record_billing_renewal(outcome: str) -> None:
    """One step of automatic renewal (BILL-14)."""
    metric = "wasla_billing_renewals_total"
    await _tolerate(_increment(metric, {"outcome": _closed(metric, outcome)}))


async def record_billing_callback(outcome: str) -> None:
    """What happened to one provider callback (BILL-14)."""
    metric = "wasla_billing_callbacks_total"
    await _tolerate(_increment(metric, {"outcome": _closed(metric, outcome)}))


async def record_billing_refund(outcome: str) -> None:
    """A refund was requested, refused, confirmed or asked for review (BILL-13)."""
    metric = "wasla_billing_refunds_total"
    await _tolerate(_increment(metric, {"outcome": _closed(metric, outcome)}))


async def record_billing_incident(kind: str) -> None:
    """A durable billing incident was raised (BILL-15)."""
    metric = "wasla_billing_incidents_total"
    await _tolerate(_increment(metric, {"kind": _closed(metric, kind)}))


async def record_topup_checkout(entitlement: str, outcome: str) -> None:
    """A top-up checkout was opened, refused or could not be created (ADR-113)."""
    metric = "wasla_billing_topup_checkout_total"
    labels = _closed_labels(metric, {"entitlement": entitlement, "outcome": outcome})
    await _tolerate(_increment(metric, labels))


async def record_topup_grant(entitlement: str, source: str, outcome: str) -> None:
    """A top-up was granted, or paid and not granted (ADR-113)."""
    metric = "wasla_billing_topup_grant_total"
    labels = _closed_labels(
        metric, {"entitlement": entitlement, "source": source, "outcome": outcome}
    )
    await _tolerate(_increment(metric, labels))


async def record_topup_purchase(entitlement: str, outcome: str, *, amount: int = 1) -> None:
    """A top-up purchase moved through its lifecycle (ADR-113)."""
    metric = "wasla_billing_topup_purchase_total"
    labels = _closed_labels(metric, {"entitlement": entitlement, "outcome": outcome})
    if amount > 0:
        await _tolerate(_increment_by(metric, labels, amount))


async def record_custom_plan(operation: str, outcome: str) -> None:
    """A platform custom-plan operation succeeded, was refused or failed (ADR-113)."""
    metric = "wasla_billing_custom_plan_total"
    labels = _closed_labels(metric, {"operation": operation, "outcome": outcome})
    await _tolerate(_increment(metric, labels))


async def record_entitlement_refusal(key: str, reason: str) -> None:
    """An action the entitlements refused (ADR-131)."""
    metric = "wasla_entitlement_refusals_total"
    labels = _closed_labels(metric, {"key": key, "reason": reason})
    await _tolerate(_increment(metric, labels))


async def record_ai_turn_charge(outcome: str, *, amount: int = 1) -> None:
    """An AI turn's hold was taken, charged, released or expired (ENT-02, ENT-03)."""
    metric = "wasla_ai_turn_charge_total"
    if amount > 0:
        await _tolerate(_increment_by(metric, {"outcome": _closed(metric, outcome)}, amount))


#: The closed domains of `wasla_follow_up_sequence_steps_total`.
STEP_OUTCOMES: Final[frozenset[str]] = frozenset({"sent", "skipped", "cancelled", "not_scheduled"})
STEP_REASONS: Final[frozenset[str]] = frozenset(
    {
        "none",
        "concluded",
        "purchased",
        "declined",
        "waiting_on_business",
        "inappropriate",
        "other",
        "guardrail",
        "window_closed",
        "window_closing",
        "ai_unavailable",
        "allowance_exhausted",
        "not_served",
        "human_took_over",
        "conversation_closed",
        "opted_out",
        "lead_closed",
        "channel_unavailable",
        "customer_replied",
        "settings_changed",
        "sequence_restarted",
        "replaced_by_person",
        "stopped_by_person",
    }
)


async def record_follow_up_step(outcome: str, reason: str | None = None) -> None:
    """A step was sent, skipped, cancelled, or never scheduled (FUS-04 .. FUS-06)."""
    metric = "wasla_follow_up_sequence_steps_total"
    labels = {
        "outcome": outcome if outcome in STEP_OUTCOMES else "other",
        "reason": (reason or "none") if (reason or "none") in STEP_REASONS else "other",
    }
    await _tolerate(_increment(metric, labels))


async def record_follow_up_defer(reason: str) -> None:
    """A due follow-up waited for Meta's limit or quiet hours (FLIM-01, FQH-01)."""
    metric = "wasla_follow_up_defers_total"
    await _tolerate(_increment(metric, {"reason": _closed(metric, reason)}))


async def record_template_header_upload(origin: str) -> None:
    """A template header file went to Meta (HMR-02, HMT-02)."""
    metric = "wasla_template_header_uploads_total"
    await _tolerate(_increment(metric, {"origin": _closed(metric, origin)}))


async def record_events_published(event_type: str) -> None:
    metric = "wasla_events_published_total"
    await _tolerate(_increment(metric, {"type": _closed(metric, event_type)}))


async def record_events_publish_failed() -> None:
    await _tolerate(_increment("wasla_events_publish_failed_total", {}))


async def record_events_stream_closed(reason: str) -> None:
    metric = "wasla_events_stream_closed_total"
    await _tolerate(_increment(metric, {"reason": _closed(metric, reason)}))


async def record_follow_up_ai_failure() -> None:
    """A step's model call failed (FUS-04)."""
    await _tolerate(_increment("wasla_follow_up_ai_failures_total", {}))


async def record_capacity_reduction(cause: str, resolution: str) -> None:
    """A capacity reduction opened or resolved (ENT-14, ENT-15)."""
    metric = "wasla_channel_capacity_reductions_total"
    labels = _closed_labels(metric, {"cause": cause, "resolution": resolution})
    await _tolerate(_increment(metric, labels))


async def record_grant_withdrawal(key: str) -> None:
    """Staff withdrew a platform grant before it ended (PLAT-G1)."""
    metric = "wasla_platform_grant_withdrawals_total"
    await _tolerate(_increment(metric, _closed_labels(metric, {"key": key})))


async def record_capacity_disables(actor: str, amount: int) -> None:
    """Connections a capacity reduction disabled, by who chose (ENT-14)."""
    metric = "wasla_channel_capacity_reduction_disables_total"
    if amount > 0:
        await _tolerate(_increment_by(metric, {"actor": _closed(metric, actor)}, amount))


async def record_hosted_reconciliation(
    outcomes: dict[str, int],
    *,
    oldest_pending_seconds: float,
) -> None:
    """One hosted-checkout reconciliation pass (BILL-09)."""
    metric = "wasla_billing_hosted_reconciliation_total"
    for label, amount in outcomes.items():
        if amount:
            await _tolerate(_increment_by(metric, {"outcome": _closed(metric, label)}, amount))
    if oldest_pending_seconds > 0:
        name = "wasla_oldest_pending_hosted_payment_age_seconds"
        await _tolerate(_observe(name, {}, oldest_pending_seconds, REDIS_HISTOGRAMS[name][2]))


async def read_redis_counters(redis: Redis) -> dict[str, list[tuple[dict[str, str], float]]]:
    """Every cross-process counter, ready to render.

    Fields the guard would refuse, or that no longer parse, are dropped rather
    than raised on: this reads whatever is in Redis, including whatever an
    older release wrote, and one unreadable field must not cost the scrape
    every other sample.
    """
    collected: dict[str, list[tuple[dict[str, str], float]]] = {}
    for metric, (_, expected) in REDIS_COUNTERS.items():
        try:
            raw = await cast("Any", redis.hgetall(f"{COUNTER_PREFIX}:{metric}"))
        except Exception:
            logger.warning(
                "metrics.read_failed",
                extra={"event": "metrics.read_failed", "metric": metric},
            )
            continue
        samples: list[tuple[dict[str, str], float]] = []
        for raw_field, value in (raw or {}).items():
            labels = _parse_field(raw_field)
            if labels is None or set(labels) != set(expected):
                continue
            try:
                samples.append((labels, float(value)))
            except (TypeError, ValueError):
                continue
        collected[metric] = samples
    return collected


async def read_redis_histograms(redis: Redis) -> dict[str, list[HistogramSample]]:
    """Every cross-process distribution, ready to render.

    Reads whatever is in Redis, including whatever an older release wrote, and
    drops what it cannot make sense of rather than raising: a field whose
    labels no longer match the declaration, a bound this release does not
    declare, a value that will not parse. One unreadable field must not cost
    the scrape every other sample.

    A label combination with observations but no `sum` field still renders -
    the sum reads as zero, the buckets are right, and a scrape mid-write is the
    only way to reach that state. The reverse (a sum with no buckets) renders
    as an empty distribution, which is what it is.
    """
    collected: dict[str, list[HistogramSample]] = {}
    for metric, (_, expected, bounds) in REDIS_HISTOGRAMS.items():
        try:
            raw = await cast("Any", redis.hgetall(f"{HISTOGRAM_PREFIX}:{metric}"))
        except Exception:
            logger.warning(
                "metrics.read_failed",
                extra={"event": "metrics.read_failed", "metric": metric},
            )
            continue
        collected[metric] = _histogram_samples(raw or {}, expected=expected, bounds=bounds)
    return collected


def _histogram_samples(
    raw: Mapping[str, str],
    *,
    expected: tuple[str, ...],
    bounds: tuple[float, ...],
) -> list[HistogramSample]:
    """Group `<labels>|<bucket>` fields back into one sample per combination."""
    buckets: dict[tuple[tuple[str, str], ...], dict[float, float]] = {}
    overflow: dict[tuple[tuple[str, str], ...], float] = {}
    totals: dict[tuple[tuple[str, str], ...], float] = {}
    seen: dict[tuple[tuple[str, str], ...], dict[str, str]] = {}

    for raw_field, raw_value in raw.items():
        prefix, separator, suffix = raw_field.rpartition(BUCKET_SEPARATOR)
        if not separator:
            continue
        labels = _parse_field(prefix)
        if labels is None or set(labels) != set(expected):
            continue
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            continue
        key = tuple(sorted(labels.items()))
        seen[key] = labels
        if suffix == SUM_FIELD:
            totals[key] = value
        elif suffix == "le=+Inf":
            overflow[key] = value
        elif suffix.startswith("le="):
            try:
                bound = float(suffix[3:])
            except ValueError:
                continue
            if bound not in bounds:
                # A bound this release no longer declares. Dropped rather than
                # folded into a neighbour: quietly moving observations between
                # buckets would make a quantile computed across a bucket change
                # look like an answer.
                continue
            buckets.setdefault(key, {})[bound] = value

    return [
        HistogramSample(
            labels=labels,
            buckets=buckets.get(key, {}),
            overflow=overflow.get(key, 0.0),
            total=totals.get(key, 0.0),
        )
        for key, labels in sorted(seen.items())
    ]


__all__ = [
    "BUCKET_SEPARATOR",
    "COUNTER_PREFIX",
    "DEPENDENCY_FAILURES",
    "DEPENDENCY_UP",
    "EVENT_STREAMS_OPEN",
    "HISTOGRAM_PREFIX",
    "HTTP_IN_FLIGHT",
    "HTTP_LATENCY",
    "HTTP_REQUESTS",
    "REDIS_COUNTERS",
    "REDIS_HISTOGRAMS",
    "TOOL_OUTCOMES",
    "UNHANDLED_ERRORS",
    "UNKNOWN_TOOL",
    "CallOutcome",
    "JobOutcome",
    "Provider",
    "ProviderCall",
    "counter_sink",
    "observe_auth_event",
    "observe_dependency",
    "observe_http",
    "observe_unhandled_error",
    "read_redis_counters",
    "read_redis_histograms",
    "record_job_outcome",
    "record_payment_reconciliation",
    "record_provider_call",
    "record_retention_pass",
    "record_tool_execution",
    "record_upload_reconciliation",
    "set_counter_sink",
]
