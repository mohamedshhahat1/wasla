# Wasla Architecture

Technical source of truth for the current system architecture. Every section carries an explicit status. Sections marked **Planned** describe the intended design only; no code exists for them yet.

| Legend | Meaning |
| --- | --- |
| Implemented | Exists in the repository and is exercised by tests |
| In Progress | Partially present, actively being built |
| Planned | Designed, not yet built |
| Blocked | Cannot proceed until a dependency is resolved |

## 1. System overview

**Status: In Progress** — identity, tenancy, authorization, the WhatsApp transport, conversations, the agent orchestrator with its queue and worker, tenant-scoped knowledge retrieval, lead management, scheduled follow-ups, media understanding, sentiment and escalation, campaigns with an approved-template registry, usage metering with tenant and platform analytics, plans, subscriptions and enforced entitlements, and billing — invoices, hosted checkout through Paymob, signed callbacks, refunds, saved cards, saved-card renewals, reconciliation by transaction inquiry and dunning — all exist. What has never run is a production deployment: the pipeline builds, scans, publishes and can deploy an image, and no host has received one.

Wasla is an API-first, multi-tenant backend. A business (tenant) connects one or more WhatsApp Business phone numbers. Inbound customer messages arrive as Meta webhooks, are resolved to a tenant, persisted, and queued for asynchronous AI processing. An agent orchestrator loads the conversation, retrieves tenant-scoped knowledge, calls the OpenAI Responses API with a controlled tool set, and replies through the WhatsApp Cloud API.

The whole of that pipeline is built, and a worker process runs the thirteen loops that feed it — media, agent, ingestion, follow-up, campaign, billing, email, recovery, inbound_recovery, ingestion_recovery, retention, purge and uploads, selected by `WORKER_KINDS`. Everything it does is metered in the transaction that did it, reported back through tenant and platform analytics, and bounded by the plan the workspace is on. Money changes hands too: a workspace buys a plan through a hosted Paymob checkout, the settlement arrives on a signed callback, and refunds, saved cards, automatic renewals and dunning follow from there.

```
WhatsApp
    |
Webhook (fast, idempotent)
    |
Tenant Resolver (phone_number_id -> tenant)
    |
Message Service (persist + update conversation)
    |
Redis Queue
    |
Agent Orchestrator
    |-- Conversation memory
    |-- RAG (pgvector, tenant-filtered)
    |-- Business tools
    +-- OpenAI Responses API
    |
WhatsApp Client (outbound)
    |
Persistence + Usage + Analytics
```

## 2. Project structure

**Status: In Progress** — directories marked *(planned)* are created by the phase that needs them.

```
wasla/
|-- app/
|   |-- main.py              application factory
|   |-- shared/              what every module may use and that knows none of them: channel;
|   |                         exceptions; realtime; redis; config/ (settings, meta_versions);
|   |                         database/ (engine and sessions, declarative base, mixins, repository
|   |                         base, cursors, locks); documents/ (the text of an untrusted file);
|   |                         http/ (request dependencies, limits, middleware, uploads, the error
|   |                         envelope); jobs/ (queues, retries, worker heartbeats); observability/
|   |                         (logging, metrics, telemetry, tracing); openai/ (client, embeddings,
|   |                         transcription); resilience/ (circuit breaker); security/ (tokens, safe
|   |                         outbound addresses, rate limits); storage/ (where files are kept);
|   |                         text/ (file names, languages, time zones)
|   |-- bootstrap/           puts the parts together when a process starts
|   |-- modules/             the business modules, each with its own routes, services, repositories
|   |                         and tables: analytics, audit, usage, notifications, identity,
|   |                         workspaces, rag, knowledge, billing, channels, media, contacts,
|   |                         conversations, agents, leads, follow_ups, campaigns, realtime,
|   |                         reporting, platform
|   |-- workflows/           work that several modules share: inbound_messages, inbound_media,
|   |                         agent_turn, whatsapp_coexistence, workspace_lifecycle
|   |-- operations/          health checks, backup status and metrics, as an operator reads them
|   |-- db/                  the table registry
|   |-- api/                 health and metrics routes, the platform guard; v1/ (the list of
|   |                         routers)
|   |-- workers/             runner process and thirteen loops: agent, ingestion and media on Redis
|   |                         queues; follow-up, campaign, billing, email, retention and upload
|   |                         recovery polling PostgreSQL; and the lease reaper. A loop that belongs
|   |                         to one module lives in it
|   +-- platform/            roles.py, the operator's command for platform roles
|-- alembic/                 migrations
|-- tests/                   unit, integration, e2e
|-- nginx/                   reverse proxy example
|-- scripts/                 container entrypoint
+-- .github/workflows/       CI and security pipelines
```

**How one module uses another.** Through these files and no others; `tests/architecture` refuses the rest (rules R5 and R6).

| File of the module | What it is for | Who may import it |
| --- | --- | --- |
| `public.py` | The names it offers, listed in `__all__`. It builds nothing. Its docstring lists the tables others may name in a read query | Any module or workflow |
| `ports.py` | The questions it asks of modules above it; `app/bootstrap/wiring.py` connects the answers | Any module or workflow |
| `contracts`, `gateway` (only in `channels`) | The neutral message shapes, and the way out to a provider | Any module or workflow |
| `dependencies.py`, `schemas.py`, `rate_limits.py` | What its routes depend on and answer with | The routes, schemas and dependencies of other modules |
| `models.py`, `rules/` | Its tables and pure rules | Other modules' files of tables, so the table registry does not load every service |

A repository is used only inside its own module. What others need from it is a function in the module's `access.py`, which `public.py` re-exports. The places where a process starts (`app/api`, `app/workers`, `app/bootstrap`, `app/operations`) may import any file.

**A table is written only by the module that owns it** (rule R7). The owner is the module whose folder holds the table's model. Another module, or a workflow, calls one of its functions, and the function runs on the caller's session and ends no transaction - so what one request or job changes across several modules still commits together or not at all. A document and its indexing generations are written by `rag` (`document_registry.py` and the indexer); `knowledge` decides what an upload is and calls it.

## 3. Application layers

**Status: Implemented** — the layering and dependency injection are established and exercised by the health, authentication, invitation, WhatsApp and conversation subsystems.

| Layer | Responsibility | Rule |
| --- | --- | --- |
| API routers | HTTP contract, validation, auth dependencies | Thin, no business logic |
| Services / use cases | Business logic, orchestration, transactions | No raw HTTP; new queries go in a repository (see below) |
| Repositories | Data access via SQLAlchemy | Tenant-scoped, except the few reads that span workspaces by design |
| Integrations | External providers (Meta, OpenAI) behind interfaces | No provider calls elsewhere |
| Models | SQLAlchemy 2.0 declarative entities | Own no business rules |

Dependencies point inwards: API -> services -> repositories/integrations -> models. Dependency injection is used for sessions, clients, and settings so the orchestrator is testable without FastAPI, Meta, or OpenAI. Infrastructure is created once per process in the application lifespan, stored on application state, and injected as typed dependencies; the health service receives its probes as injected callables, which is why the endpoint tests need no real database or cache.

In a request, the session is request-scoped and commits when the request succeeds, so a partially completed operation cannot be left behind; repositories stage writes and never commit. A worker opens its own sessions, because it has no request to borrow one from. Some services commit too, and must: an operation that calls a provider ends its transaction before the call and writes the answer in a second one, so no lock is held while waiting (ADR-115, point 4).

**Where the code does not follow this yet.** A number of services run SQL themselves rather than through a repository, so the tenant filter there is the author's to write, not the base class's. The rule for when that is acceptable, and its enforcement on new code, are wave 2 of the architecture audit (ARCH-11). Until then, read such a query for its tenant filter.

Workspace-scoped services take their tenant id from the injected active workspace, not from a route argument, so no endpoint can choose which workspace it operates on.

## 4. Request flow

**Status: Implemented** — middleware, routing, centralised error handling, and the authentication and workspace dependencies all exist and are tested.

`Request -> middleware (request_id, log context, timing) -> router -> auth dependency -> workspace + role dependency -> service -> repository -> PostgreSQL -> response schema -> structured access log`

Every request carries a request ID, taken from the configured header or generated, bound to the log context, and returned on the response. Errors raise domain exceptions that centralised handlers map to a stable envelope:

```json
{ "error": { "code": "not_found", "message": "...", "request_id": "..." } }
```

Stack traces are never exposed in production responses. Cross-tenant access is reported as `not_found` so error codes cannot be used to probe another tenant's data.

## 5. WhatsApp webhook flow

**Status: Implemented** — verification, signature checking, parsing, tenant resolution, idempotent event storage, projection into conversations, and enqueueing for the agent.

1. `GET /api/v1/webhooks/whatsapp` verifies the Meta challenge token with a constant-time comparison. **Implemented**
2. `POST /api/v1/webhooks/whatsapp` verifies the `X-Hub-Signature-256` signature over the payload. **Implemented**
3. The WhatsApp adapter parses the payload into neutral `InboundEvent`s, refusing - and counting - another product's `object` or an unhandled `field` (ADR-121); `phone_number_id` plus the event's own timestamp resolve which workspace **held that connection when the event happened** (ADR-101). The tenant is never inferred from the customer's phone number or business-scoped id, and never from who holds the number now. **Implemented**
4. Message and status events are persisted idempotently, keyed per connection on the provider's event ID (ADR-011, ADR-120). **Implemented**
5. The sender's identifiers resolve to a contact through `contact_identities`; the conversation (pinned to that identity) and the message are created or updated from the stored event - only if it is this customer's new message (ADR-118 to ADR-120). **Implemented**
6. One job per conversation that received a message is enqueued to Redis, the event is marked with whether that handoff landed (ADR-102), and the endpoint returns. **Implemented**

No AI or media processing happens inside the webhook request.

Four properties of the endpoint are deliberate and should not be "tidied" later:

- **The signature is computed over the raw request body**, before parsing. Verifying a re-serialised payload would verify Wasla's own serialisation rather than the bytes Meta signed.
- **Anything unactionable still answers 200.** Meta retries non-2xx deliveries and eventually disables the subscription, so returning an error for a payload that will never become valid — an unparseable body, an unknown `phone_number_id`, a disabled account — turns one bad message into an outage. Only a failed signature answers 403.
- **`phone_number_id` is unique among live claims**, not per workspace, which is what makes step 3 trustworthy for current traffic: a number can never be held by two workspaces at once. What makes it trustworthy for *late* traffic is the tenure interval on the account row — Meta retries for up to seven days, so an event arriving after a number has changed hands must be attributed to who held it then, or dropped (ADR-101).
- **A queue failure is logged and swallowed.** The messages are already stored, so failing the delivery would make Meta resend traffic that landed, to fix a problem retrying cannot fix. The event is left saying it still owes work, and `InboundRecoveryWorker` finishes it (ADR-102) — swallowing the failure is only defensible with that half in place.

### 5.1 Outbound

**Status: Implemented** — text, media, templates and read receipts, behind `app/modules/channels/providers/whatsapp/client.py`. The client also has `send_location`, `send_buttons` and `send_list`, which nothing calls: interactive messaging is not a product capability, and `docs/WHATSAPP.md` says so rather than letting a reader infer one from a method list.

Retries are deliberately narrow: HTTP 429 and connection errors only, never 5xx and never read timeouts, because the Meta send endpoint accepts no idempotency key and an ambiguous retry duplicates a message in a real customer's chat (ADR-010). A `2xx` whose body carries no message id is an *unknown* rather than a failure, for the same reason: a `2xx` is Meta saying it accepted the message, and recording that as failed is the one classification that licenses a second send. Sending uses the workspace's own encrypted credential where it has one and the platform credential otherwise (ADR-034).

Because the send endpoint has no idempotency key, callers supply the missing structure themselves: a campaign recipient and a follow-up through their `link`-and-abandon invariant (ADR-093), an agent turn through the queue's engagement barrier (ADR-074), and the manual API through an explicit `Idempotency-Key` header (ADR-103).

A send writes its message row before calling Meta and records a rejection on that row rather than raising, so an attempt always survives as evidence; the API therefore answers `201` with a `failed` status instead of an error code (ADR-013).

A template send is recorded as `MessageKind.TEMPLATE` with `template_name` and `template_language`, and with **no body**. Meta renders an approved template from its own copy, so the text the customer read is not something Wasla holds; writing a reconstruction into the transcript would put words there that were never sent. The name and language are columns rather than a formatted string in `body`, because follow-ups and campaigns both need to ask which template went out without parsing it back out of prose. Templates are also the one message kind exempt from the 24-hour service window (ADR-012), which is precisely what they exist for.

### 5.2 Conversation projection

**Status: Implemented** — `app/modules/conversations/services/projection_service.py`, exercised against PostgreSQL by `tests/integration/test_conversation_projection.py`.

Storing an event and interpreting it are two services, not one. The webhook's storage path must not fail because a projection rule is wrong, and a projection bug must be fixable by replaying the stored event log rather than by asking Meta to resend traffic it already delivered.

Four rules govern the projection:

- **Only newly stored events project.** A replayed delivery — the normal case, since Meta retries until it sees a 200 — stops at the idempotency check, so it cannot duplicate a message or re-advance a status.
- **A status never moves a message backwards.** Meta does not guarantee ordering, so `delivered` arriving after `read` must not undo the read. Statuses are ranked, and only a higher rank changes the message state; the observed timestamp is still recorded either way.
- **An unrecognised message type is stored, not dropped.** It becomes `UNSUPPORTED` and keeps its raw payload, so a type Meta ships tomorrow can be replayed once it is understood.
- **The customer profile name comes from the delivery's `contacts` block**, which is the only place Meta sends it. Without it an inbox can only show a phone number.

The same customer writing to two workspaces produces two contacts and two conversations. That is the intended consequence of `tenant_id` isolation: a person is a customer of a business, not of the platform.

### 5.3 Paging the inbox

**Status: Implemented** — `app/shared/database/pagination.py`, exercised against PostgreSQL by `tests/integration/test_pagination.py`.

Conversations and messages are paged by keyset, not offset. An inbox is read while it is being written to, and an offset shifts under every insert: a conversation arriving between page one and page two pushes a row across the boundary, so the reader sees it twice or misses it. A cursor names the last row seen and asks for what follows, which is stable under concurrent writes.

Two details make the ordering total, and both matter:

- **The row id is the tiebreaker.** Conversations order by `last_message_at DESC, id DESC`; messages by `created_at DESC, id DESC`. Two rows can share a timestamp to the microsecond, and without a second key the page boundary between them is arbitrary — which is another way of saying a row can fall through it.
- **Nulls sort last, with their own keyset.** A conversation that has never carried a message has a null `last_message_at`, and a plain descending sort would put it *first*, ahead of live traffic. It is ordered `NULLS LAST`, and because null is not comparable, the block is paged by id alone once the cursor reaches it.

The cursor is opaque by construction rather than by obfuscation. It carries nothing not already visible in the page it came from, and it is only ever applied inside a tenant-scoped query — so a cursor taken from another workspace is a position, not an authorisation, and can widen nothing. Encoding it keeps clients from building cursors by hand against a sort key that is ours to change. Every malformed cursor is one `422`; none may become a `500`, because cursors arrive in query strings and therefore arrive truncated, re-encoded and fuzzed.

### 5.4 The omnichannel foundation

**Status: Implemented for WhatsApp; no second channel is implemented.** What
exists is the *omnichannel foundation*: the primitives and seams a second
customer channel plugs into without copying the business layer
(ADR-117 to ADR-123). Instagram and Messenger are names in the `Channel`
vocabulary only - there is no adapter, route, connect flow or credential for
either, and every path that would act on one refuses (`ChannelUnavailableError`).

```
Provider webhook (one route per product; Meta signature shared)
      |
Provider adapter: parse -> InboundEvent (refusals counted by reason)
      |
ChannelIngestionService: owner at event time -> event log -> screen
      |
channel_connections  +  contact_identities  ->  contacts
      |
conversations (connection + pinned participant identity)
      |
messages (provider id unique per connection) / message_media (ordered, located)
      |
AgentTurn, orchestrator, tools, InboxService, CRM, follow-ups, analytics  (unchanged)

API / AI / follow-up / campaign
      |
MessagingService._dispatch  (ADR-093 delivery protocol, ADR-103 idempotency)
      |
conversation -> connection -> ChannelPolicy -> participant identity -> adapter.sender
```

| Concern | Neutral, shared by every channel | Stays WhatsApp's, behind its adapter |
| --- | --- | --- |
| Connections | `channel_connections`: workspace, tenure, live claim, health, send allowance | `whatsapp_accounts` (same id): phone number id, WABA, ownership proof, token, templates |
| Customers | `contact_identities` scoped by workspace, provider account or connection | BSUID scoping by WABA; `to` vs `recipient` addressing |
| Inbound | `InboundEvent`, `ChannelIngestionService`, the event log, recovery, payload retention | the parser, `object`/`field` discrimination, Meta type and status maps |
| Outbound | `_dispatch`, the outcome taxonomy (`app.modules.channels.gateway.outcomes`), metering per decided meter | the Graph client, retry policy, template registry and withdrawal |
| Policy | `ChannelPolicy` / `ChannelCapabilities`: who may send what now, text limit **and its unit**, agent instructions, follow-up decision, `reply_policy` | the 24-hour window with the template escape; 4,096 characters |
| Media | the pipeline: claim, bounds, hash, sniffed type, storage, reading, retention; `UrlMediaFetcher` | the two-step handle fetch and Meta's host roots |

**The seam after the final remediation (ADR-120/121 amended, ADR-124 to ADR-130).**

- **Inbound.** A `MESSAGE` or `ECHO` event's `event_id` *is* its provider
  message id, refused at construction otherwise, because recovery and the media
  sweep find the message from the event. A tap travels as
  `InboundEvent.action` (`ReplyAction`: source, id or payload, title) and is
  stored on the message; a postback is a message with an action. A
  `PREFERENCE` event carries a provider-side marketing stop or resume. An event
  the legacy workspace-wide key refuses is kept as failed evidence on its own
  connection. Conversation anchors only move forward (`GREATEST`). An unmatched
  echo is an outbound message with origin `external` and hands the conversation
  to a person.
- **Channel state.** A channel is operational, paused (`PAUSED_CHANNELS`) or
  unavailable. Acting goes through `ChannelRegistry.adapter_for` /
  `policy_for`, which refuse anything but operational; describing goes through
  `known_policy`, so the inbox renders every state.
- **Outbound.** `policy.may_send` returns a `SendDecision` with a
  `SendMechanism` (`standard_window`, `template`, `human_agent_tag`; only a
  person, only inside the tag window, ever gets the last). The adapter gets
  `prepare(content, media_url=...) -> PreparedContent` (an upload id or a
  short-lived single-object URL) and `send(recipient, prepared,
  SendContext(origin, mechanism))`. Per-family media limits and the text limit
  in its unit are checked before anything is staged. On a channel whose
  capabilities say `disclosure_required`, an AI reply carries the automation
  disclosure when it is due, inside the same message.
- **Provider errors** are classified by Meta's code (throttled, credential,
  connection, per-message) in one table for every Meta product; the connection's
  health records the last two kinds of refusal.

**Compatibility window.** Lifecycle is still written on `whatsapp_accounts` and
mirrored to `channel_connections` by trigger; `contacts.wa_id` is kept equal to the
contact's WhatsApp phone identity by trigger; `wa_message_id` and `wa_id` stay in
the API beside `provider_message_id` and `identities`; the workspace-wide message
and event uniques stay beside the per-connection ones. The cleanup that removes
them (O8) waits until the neutral path has run a release, consumers have moved,
and a restore of the pre-cleanup schema has been rehearsed.

**Proved by** the contract suites (`tests/unit/test_channel_*_contract.py`), the
status, concurrency, oracle and second-channel suites (a synthetic adapter never
registered in the application), `scripts/omnichannel_invariants.py` and the
mutation campaign `scripts/run_omnichannel_mutations.py`.

## 6. AI agent flow

**Status: In Progress** — configuration, memory, tools, orchestration, the queue and the worker are Implemented, as are the knowledge-search, lead-capture and follow-up tools. Usage recording (Phase 12) is not.

```
Enqueued job -> worker reserves it -> open one session
  -> load conversation -> HUMAN mode? stop
  -> resolve agent (requested, or the workspace's active default)
  -> build token-aware memory window -> collect granted tools
  -> Responses API -> validated tool calls -> feed results back (max 3 rounds)
  -> reply text -> send via the messaging service -> commit
```

The orchestrator decides; the worker sends. `answer()` returns an outcome — reply text, whether a handoff was requested, which tools ran, token usage, rounds taken — and performs no I/O beyond the provider call and its own reads. That is what makes it testable with no WhatsApp account, no Redis and no database, and it means a defect in sending cannot be reached from a defect in reasoning.

The transaction belongs to the worker, which is the one component here with no request to borrow a session from. It opens one session per job, and the outbound message row and the conversation's timestamps land together or not at all.

**The provider call happens with no connection held** (ADR-080). The orchestrator commits and returns the connection to the pool before every inference and before every per-round meter write, so the number of turns a worker can run at once is the depth of the queue rather than `pool_size + max_overflow`. A turn is therefore not one transaction: each round commits what the previous round's tools finished, which is the better direction for a queue that does not retry after the provider is engaged. And because a commit ends a snapshot, the workspace's status and deletion, the agent's status, the conversation's mode and status and the number are deliberately read again, as column values, before a reply is sent — a colleague who took the conversation over, closed it or disabled the agent while the model was composing, or an operator who suspended the workspace, gets no AI answer arriving underneath them (ADR-105). The WhatsApp send stays inside a transaction, which is a different boundary: the message row is flushed before the call so an attempt exists as a row whatever happens next (ADR-074).

Four rules bound a turn. `HUMAN` mode stops it before any cost. A workspace with no active default answers nothing rather than falling back to a built-in prompt. The tool loop runs at most three rounds. And a tool that rejects its arguments or raises a domain error becomes output the model can read and retry against, not an exception — only the unexpected reaches the worker, which dead-letters the job.

Agent memory is a window over the conversation's own messages, bounded by both a message count and an estimated token budget, with failed outbound messages skipped: a message Meta rejected was never seen, so replaying it would make the agent reason about a conversation that never happened. Details, including why the token count is a character-ratio estimate rather than a tokeniser, are in [docs/AI_AGENTS.md](docs/AI_AGENTS.md).

## 7. RAG flow

**Status: Implemented** — ingestion in indexing generations, tenant-scoped retrieval over active generations in the configured embedding space, and the `search_knowledge` tool, exercised against real PostgreSQL with pgvector. PDF extraction runs in a killable child process, and an approximate vector index is measured.

```
Upload (202)                           Question
    |                                      |
Document + generation (pending)        embed + validate the question
    |                                      |
Redis: knowledge:ingestion             tenant-filtered pgvector search over
    |                                  active generations in the query's space
IngestionWorker                            |
    |-- claim (short tx)               distance threshold, server-owned top-k
    |-- chunk, check limits                |
    |-- embed batches (no tx open)     JSON passages, or an explicit "nothing found"
    +-- publish (short tx, atomic swap)    |  (a failed search is a failed tool call)
    |                                  Agent orchestrator -> Responses API -> answer
Generation ACTIVE, document READY
```

Ingestion never happens in the request that submitted the document. Submitting writes the document and its first `pending` generation, enqueues, and answers `202`. It has its own queue and worker rather than sharing the agent's (ADR-019), so a bulk upload cannot sit in front of a customer waiting for a reply.

Properties that are load-bearing, each with a test:

- **Retrieval is hybrid and fused** (RAG remediation Part 2). A search embeds the model's standalone query and an optional query in the documents' language in one request, runs a vector and an exact-word (GIN `tsvector`) query for each, fuses them by Reciprocal Rank Fusion, keeps a far candidate only for an exact identifier hit, drops repeats, defers a document's fourth passage, merges and expands neighbours, and packs the result into a token budget; optional re-rank, confidence tiers, number grounding, pre-retrieval and parallel sentiment are per-workspace switches. `docs/RAG.md` describes each.
- **Cross-tenant retrieval is structurally impossible.** Every knowledge query applies one predicate list, `DocumentChunkRepository.served_predicates`, with the tenant predicate on the chunk, its generation and its document; composite foreign keys make a cross-tenant parent impossible at the database. The tenant id comes from the tool's context, never from an argument the model produced.
- **Only an active generation answers, and the last good one keeps answering** (ADR-106). A re-index builds a new generation beside the served one and replaces it in one short transaction; a failed re-index leaves the old one serving. At most one active and one in-flight generation per document are database constraints.
- **Every indexing attempt ends bounded.** A claim token fences out late workers; permanent failures are terminal after one attempt, transient ones back off and end `retry_exhausted` after five; the recovery sweep re-queues only what is owed an attempt, in served workspaces. No transaction is held across an embedding call.
- **The embedding model changes per workspace through shadow generations** (ADR-181): each workspace has a query space; shadows are built in the target space and never served; a workspace flips in one transaction only when every ready document has one, so no search is empty during a switch. Changing the setting directly still excludes old vectors.
- **Every format is one pipeline** (ADR-179, ADR-180): text, Markdown, PDF, CSV, XLSX, DOCX and HTML, base64 or multipart, go through the same sandboxed extraction (PDF, XLSX, DOCX, HTML in a child process), the same normalisation, the row- and pair-aware chunker and the same generation path.
- **Query vectors are cached, results are not** (ADR-182): the cache key carries the workspace and the space; passages always come from the database.
- **Isolation is enforced in the application, not by row-level security** (ADR-185): the cross-tenant sweeps share the runtime role, so policies are deferred to a change of the role model.
- **Parsing and size are bounded before cost** (ADR-108): pages, extracted characters, time, chunks and passage characters each have a ceiling, and a PDF over the page limit is refused rather than truncated.
- **A failed search never costs the customer their reply** (ADR-109), and nothing found is said, not implied.
- **Text is stored as the letters a customer types and matched as the customer types them** (ADR-158): `for_storage` (NFKC, no invisible or bidi controls) for what is stored and hashed, `for_matching` (no tatweel or diacritics, ASCII digits) for what is embedded and queried.
- **A chunk never splits a word, a number, a line or a heading from its section** (ADR-160), and carries its heading path.
- **An updated document is replaced through a generation snapshot, never duplicated** (ADR-161): the old version serves until the new one publishes, the swap copies the snapshot onto the document in the same transaction, and a replacement takes no plan slot. Source keys and a workspace-wide content check stop a second copy at upload (ADR-162).
- **An upload holds no lock and no pooled connection while it extracts** (ADR-163): text is extracted, normalised and hashed first; the plan slot is reserved only when a new document is created.

Embedding width is fixed in the column at 1536 rather than being configurable (ADR-018). `ix_document_chunks_embedding_hnsw` is an HNSW index over `vector_cosine_ops`, matching the `<=>` the retrieval query orders by (ADR-079, migration `0039`). PostgreSQL chooses between it and an exact scan per query; two GUCs are set per search and the index is worse than useless without them. `docs/RAG.md` carries the measurements, the limits and the failure semantics.

## 8. Human handoff flow

**Status: Implemented** — mode, handoff reason, assignment, an agent's own request for a human, and automatic escalation on sentiment.

Every conversation carries a mode, `AI` or `HUMAN`, and a nullable handoff reason. Switching to `HUMAN` records the reason; returning to `AI` clears it, because a stale explanation left attached to an AI-handled conversation misleads whoever reads it next. Assignment names a member of the workspace, and that membership is verified through the repository rather than trusted from the request body, so a conversation cannot be assigned to an outsider whose id a caller happens to know.

An agent can hand over on its own. `request_human_handoff` is the one tool implemented in the registry: it records a reason of at most 200 characters, ends the tool loop, and suppresses the reply, because a conversation being handed to a person should not also receive a parting message from the agent. The orchestrator then refuses that conversation on every later turn, which is the `HUMAN`-mode guard reading `Conversation.is_ai_handled`.

Automatic handoff arrives from the other direction: not from the agent asking, but from the classifier deciding before the agent is asked anything. See §12 below.

## 9. CRM / lead flow

**Status: Implemented** — leads, notes, the activity timeline, the `record_lead_details` tool and the administration API, exercised against real PostgreSQL. Follow-ups (Phase 8), scoring rules (Phase 10) and lead merging are not.

```
Customer says something about themselves
    |
Agent calls record_lead_details (no lead id - it cannot name one)
    |
Resolve the conversation -> HUMAN mode? refuse
    |
Find the contact's OPEN lead        -- partial unique index: at most one
    |                                       |
  none                                   exists
    |                                       |
create (source=AGENT)              drop fields a human verified
    |                                       |
    +---------------+-----------------------+
                    |
        validate; drop what will not parse
                    |
        write LeadActivity (actor, before -> after)
```

Three properties are load-bearing, and each has a test.

**One open lead per customer, guaranteed by the database.** A partial unique index on `(tenant_id, contact_id)` covers only non-terminal statuses (ADR-020). A service-level check would lose the race — Meta retries webhooks and the queue can hand the same conversation to two workers, so "look, then create" has a window in which both callers find nothing. Partial rather than total is what keeps the rule right in the other direction: a closed lead releases the slot so a returning customer starts a fresh record, and hand-entered leads carry no contact and would otherwise all collide on a null.

**The model cannot name a lead.** It reports what it heard; the service resolves which lead that is from the conversation's own contact. An identifier the model chooses is one it can choose wrongly, and wrongly here reaches another customer's record. It also makes the tool idempotent by construction: called five times in a conversation, it updates one lead five times.

**A human edit outranks an inference.** Fields a person sets are recorded in `human_verified_fields` and extraction skips them, so the AI fills blanks and revises its own guesses but never overwrites what someone confirmed — including a field deliberately cleared, because "this customer has no email" is knowledge (ADR-021). Extraction is confined to contact details and stated interest; status, score, assignment and tags are decisions, not things to infer from one message.

Budgets arrive as plain numbers or not at all. `"500k"` is refused rather than guessed, because it reads as 500,000 to a person and 500 to a parser that gives up, and a wrong budget silently reorders a real sales pipeline. A model's value that fails validation is dropped so the rest of the capture still lands; a person's is reported, because someone typing into a form deserves to be told.

`lead_activities` is append-only — there is no service method and no route that edits or deletes an entry. An audit trail the application can rewrite does not answer the question it exists to answer, and the question here is "why does this lead say the budget is half a million".

Follow-ups are covered in the next section.

## 10. Follow-up flow

**Status: Implemented** — the model, scheduling, cancellation on reply, window and template compliance, the polling worker and the `schedule_follow_up` tool, exercised against real PostgreSQL.

```
"I'll think about it"
    |
schedule_follow_up (agent) or POST /follow-ups (person)
    |
one PENDING row per conversation  -- partial unique index
    |
    +--- customer replies ---> CANCELLED on the inbound path
    |
FollowUpWorker polls every 30s
    |
claim due rows: FOR UPDATE SKIP LOCKED   -- two replicas cannot both send
    |
inside the 24h window? --- yes ---> send free text ---> SENT
    |
    no
    |
has an approved template? -- yes --> send template ---> SENT
    |
    no
    |
  SKIPPED (recorded, never retried)
```

Unlike every other background job here, this one is **time**-triggered rather than event-triggered, so there is nothing to push and nothing to block on. It polls the database instead of holding a schedule in Redis (ADR-022): the follow-up must be a durable, cancellable, auditable row regardless, and a Redis sorted set carrying the same schedule would be a second source of truth that drifts the moment one is written without the other.

Three properties are load-bearing, and each has a test.

**A reply cancels the nudge, on the inbound path.** The follow-up exists because the customer went quiet; the moment they answer, its reason is gone. Cancellation happens in the webhook's own transaction rather than being left for the worker to notice, because the worker may sweep before that transaction's effects are visible to it — and a message that talks over someone who is already talking is exactly what a follow-up must never be. A delivery status is not a reply and cancels nothing.

**Two replicas cannot send the same message twice.** `SKIP LOCKED` settles it in the database. The sweep is bounded per claim so a backlog drains in batches rather than under one long-held lock.

**Not sending is a recorded outcome.** Outside the 24-hour window Meta accepts approved templates only, so a follow-up with no template is `SKIPPED` — distinct from `FAILED`, and never retried. `FAILED` means an attempt broke and may work later; `SKIPPED` means policy forbade it and the window will not reopen on its own. Collapsing the two would create a retry loop against a wall. The reason is written to the row, so a workspace can see why its nudge never went.

A rejected send is retried with a widening backoff until the attempt limit, then left `FAILED` with the reason. Scheduling twice on one conversation reschedules rather than queueing a second message: an agent that decides to follow up on every turn would otherwise stack notifications on one customer's phone.

**Closed in Phase 11.** The template registry now answers whether Meta has approved a template, and a follow-up asks it twice: when the nudge is scheduled, where a person is present to fix the problem, and again before the send, because Meta pauses a template without warning and hours pass between the two moments. A refusal at dispatch is `SKIPPED`, like any other policy outcome. A template the registry has never heard of is still allowed through — see `docs/CAMPAIGNS.md` for why that asymmetry is deliberate.

## 11. Media flow

**Status: Implemented** — descriptor parsing, storage, download, image description, transcription, document extraction, the media worker and outbound attachments, exercised against real PostgreSQL.

```
photograph arrives
    |
message stored; caption becomes the body
    |
message_media row, PENDING          -- one per message, enforced
    |
media job enqueued                  -- NOT an agent job
    |
MediaWorker:
    probe size ---- over the cap ---> SKIPPED
    |
    download ------ Meta failed ----> FAILED (retried)
    |
    store bytes                      -- key generated, tenant-prefixed
    |
    read: vision | transcription | extraction
    |         |
    |     nothing to read ---------> SKIPPED
    |
    READY, transcript on the row
    |
lock the conversation row
    |
anything still unread here? -- yes --> stop; the sibling job will release
    |
    no
    |
agent job enqueued ---> agent answers, seeing the transcript
```

The webhook does none of this. It stores the event, notes the attachment, enqueues and returns, exactly as it does for text.

Four things carry weight here.

**The media job replaces the agent job rather than racing it.** A photograph is a question, and an agent asked to answer before anyone has looked at the picture replies about nothing — which is precisely what happened before this phase, when memory rendered every attachment as the literal string `[image]`.

**Two attachments produce one reply.** One delivery can carry two photographs, which become two jobs on two workers; each finishes and asks whether anything is still unread, and if both ask at once, both see nothing and both ask an agent to answer. An agent turn is not idempotent, so that is two answers to one question. `ConversationMediaGate` takes a row lock on the conversation before counting, which turns the race into a queue.

**A caption is not a transcript.** The customer's words go in `messages.body`; what Wasla concluded the file says goes in `message_media.transcript`, and memory labels the second. A stored conversation in which an inference is indistinguishable from what somebody actually said cannot answer the question it exists to answer.

**Not reading a file is a recorded outcome.** `SKIPPED` — over the cap, an unreadable type, a silent recording, a scanned page — is a decision no retry changes. `FAILED` is an attempt that broke. The same distinction follow-ups draw, for the same reason. Both count as resolved, because the customer is still owed an answer and an agent that says it could not open the attachment beats one that never speaks.

Bytes live behind a `MediaStorage` interface on local disk (ADR-023), never in PostgreSQL. Keys are generated by the store under a tenant prefix and never derived from a customer-supplied filename. The local implementation requires the API and worker to share a volume, which is a single-host constraint and the trigger for writing the object-store implementation.

**Known gaps.** No OCR, so a scanned document is reported unreadable rather than read. Video is stored but not understood. Nothing streams, and nothing sweeps stored files.

## 12. Sentiment and escalation flow

**Status: Implemented** — reading, storage, priority, automatic handoff and the manual reset, exercised against real PostgreSQL. Detail in `docs/SENTIMENT.md`; the decision is ADR-024.

```
agent job claimed
    |
conversation loaded ------ HUMAN mode -----> nothing to do
    |
agent resolved ----------- not active ------> nothing to do
    |
newest inbound message; customer's words only
    |                     (body + voice transcript; never an image description)
already read? --- yes ---> reuse the stored reading, pay nothing
    |
    no
    |
classify ---- provider failed ----> logged, the turn continues unassessed
    |
store one reading; conversation state updated; priority raised, never lowered
    |
severe enough AND confident enough?
    |                       |
   yes                     no
    |                       |
mode = HUMAN            agent replies as usual, conversation flagged
agent stays silent
```

The order is the feature. Classification happens before a word is composed, because a reply that has been sent cannot be recalled and the tools that ran during that turn have already acted. There is no separate queue: the agent job already arrives once per conversation and already runs before any reply, so the classification rides on it.

Two tables carry the result. `conversations` holds the current reading — what an inbox sorts and filters on. `message_sentiments` holds one row per analysed message, uniquely keyed on `message_id`, which is at once the audit trail, the time series Phase 12 will count, and the idempotency key that stops a retried job paying twice.

Priority rises on a bad reading and never falls on a good one; a person gives it back through `POST /conversations/{id}/priority`. Handoff fires above a per-agent threshold (`Agent.escalation_sentiment`, default `angry`, null to disable) and above a fixed confidence floor — a doubtful reading raises the flag but never silences the agent.

## 13. Campaign flow

**Status: Implemented** — the template registry, campaign composition and targeting, the rate-limited worker, delivery statistics and marketing opt-out, exercised against real PostgreSQL. Detail in `docs/CAMPAIGNS.md`; the decisions are ADR-025 and ADR-026, and the campaigns remediation's ADR-134..143.

The send path, per recipient: `hold` (the campaign is live and still carries this worker's lease token; the lease is renewed) → the served gate (`workspace_serving`, the follow-up gate's own predicate, plus a suspended subscription) → `take` (the recipient is still pending and nobody else's, locked and re-read) → consent on the campaign's channel → the ADR-093 protocol with every template component the stored spec needs. Any "no" stops or skips without a send.

```
template approved in the WhatsApp Business Manager
    |
POST /templates/sync ----> registry mirrors what Meta says
    |
POST /campaigns ---------> draft; template must be approved and on this number
    |
POST /campaigns/{id}/audience
    |     contacts with a conversation on this number, minus anyone opted out
    |     materialised now: one row per person, UNIQUE(campaign_id, contact_id)
    |
POST /campaigns/{id}/schedule ----> now, or a moment in the future
    |
worker claims it (SKIP LOCKED)
    |
number disabled? template withdrawn? -- yes --> FAILED, reason recorded
    |
claim a batch of recipients (SKIP LOCKED)
    |
opted out since? -- yes --> SKIPPED, never retried
    |
send the approved template; record the message
    |
next_send_at = now + batch / messages_per_minute
    |
nobody left? -- yes --> COMPLETED
```

Three rules define what a campaign is, and each is checked when it is composed and again before every batch — a campaign scheduled last night is one whose number may since have been disabled and whose template Meta may since have paused.

**Only an approved template.** There is no free-text body on a campaign and never will be: outside the 24-hour service window Meta accepts approved templates only, and a campaign is by definition to people outside it.

**Only people who wrote first.** The audience is built from conversations on the sending number. No route uploads a phone number, and that absence is the anti-spam boundary rather than a missing feature (ADR-025).

**Never faster than the number can bear.** The rate limit is a timestamp on the campaign row, advanced as batches go out. A sleep would hold the lock, would not survive a restart, and would not compose across replicas (ADR-026).

Opt-out lives in the base population of `AudienceRepository` rather than as a filter a caller passes, and is re-checked at send time. A customer whose entire message is a stop word is opted out on the inbound path, in the same transaction that stores the message — that closes the window in which a sweep could write to somebody who has already said no. It does not silence the agent: refusing marketing is not refusing an answer.

## 14. Background jobs and Redis usage

**Status: Implemented** — the Redis client, its health probe, the refresh-token denylist, the agent, ingestion and media job queues with leased reservations and crash recovery, and thirteen worker kinds, all run by one worker process.

All thirteen worker kinds run in **one container**, concurrently in one event loop, selected by `WORKER_KINDS` (empty means all). Each is I/O-bound — waiting on Redis, PostgreSQL, OpenAI or Meta — so they interleave rather than compete, and one process is markedly simpler to deploy and watch than thirteen. Splitting them apart later is an environment variable, not another image; `campaign` is the one that most often wants a replica of its own, because a workspace mid-broadcast is bandwidth against Meta rather than inference.

Each loop publishes a heartbeat to Redis — one key per kind, short expiry, refreshed on a timer — and the container's health check (`scripts/entrypoint.sh worker-health`) exits non-zero unless every loop this container is configured to run has beaten recently. Before this the image's HEALTHCHECK curled the API's liveness endpoint, which a process serving no HTTP could never answer, so the worker reported unhealthy for its entire life; both compose files disabled it rather than fake it.

What the heartbeat proves is that the process is up and its event loop is scheduling: the beat is an ordinary task, so a crash, a hang or a blocking call in async code stops it. What it does not prove is that any loop is making progress — a worker waiting on a query that never returns keeps beating. Queue depth, the age of the oldest waiting job and the count of expired reservations are what answer that, and they are published beside it.

The heartbeat is also **alerted on**, which it was not until recently. It is the only signal that can say a worker kind has stopped: workers serve no HTTP and are deliberately not a scrape target, so `ScrapeTargetDown` cannot see them, and every other rule fires on a symptom that needs work to be waiting. `WorkerLoopNotBeating` reads it per kind, and the exposition publishes a zero for a kind that has never beaten — so a loop nobody deployed is a zero rather than an absent series. The worst case it covers is `recovery`: when that stops, the deployment has no crash recovery at all while every queue keeps draining normally (WQ-05).

SIGTERM asks each loop to stop and each finishes the job in its hand before returning, so a deploy does not dead-letter work that was about to succeed. The production compose gives the worker a longer `stop_grace_period` than the API: a worker mid-inference holds an HTTP call, and the reply and usage it will write afterwards are worth the wait.

One constraint binds the two together and is easy to get wrong. redis-py applies `socket_timeout` to *every* read, including the blocking `BLMOVE` a reserve is deliberately waiting on, so the read timeout has to outlast the block or an idle worker dies on its own patience. `MAX_BLOCKING_SECONDS` lives in `app/shared/redis.py` beside the client that sizes its timeout around it, and the queues take their block duration from there.

Redis provides job queues, caching, rate limiting and temporary state. The three *time*-triggered workers — follow-ups, campaigns and billing — poll PostgreSQL instead (ADR-022): their work is a durable row a person can see and cancel, and a schedule held in Redis as well would be a second source of truth that drifts from the first the moment one is written without the other.

There are three queues, not one, and the separation is deliberate (ADR-019). An agent job is a customer waiting for a reply; an ingestion job is a document that will be searchable in a minute; a media job is a customer waiting whose reply cannot even be composed yet. Sharing one list would let a bulk upload of a hundred documents sit in front of somebody's question, and a worker pool sized for downloading is the wrong shape for one doing inference.

Each queue is four lists, a sorted set and a hash — for the agent queue,
`agent:jobs:pending`, `:inflight`, `:delayed`, `:failed` and `:reservations`. A
worker reserves with a blocking `BLMOVE` into the in-flight list, removes the
exact payload on success, schedules a retry into the delayed set on a transient
failure, and writes a dead-letter *record* when the budget runs out (ADR-015,
ADR-068). Payloads are compact JSON with sorted keys, because removal matches
by exact value.

### Surviving the worker

Being visible is not the same as being recovered. A job whose worker died sat
on the in-flight list for ever — no owner to ask about, no moment to measure
staleness from, and nothing to say how far it had got. `:reservations` records
all three per in-flight payload (ADR-074).

**The lease is renewed rather than merely long.** A holding process extends its
leases every third of `QUEUE_VISIBILITY_TIMEOUT_SECONDS`, so a job that
legitimately takes ten minutes is never stolen from the process still working
on it, and one whose process died is reclaimable within a couple of minutes
rather than one worst-case-job-duration. The `recovery` loop reclaims what has
expired; `LREM` returning 1 for exactly one caller is the whole of the mutual
exclusion, so running it in every replica is expected rather than hazardous.

**`inbound_recovery` is a different loop for a different failure**, and the two
are named apart deliberately. `recovery` reclaims jobs a dead worker was
*holding*; `inbound_recovery` finishes inbound events whose agent or media
handoff never reached Redis at all, so there was never a reservation to reclaim
(ADR-102). A deployment running neither has two distinct silent failures, and a
single name would let an operator believe one loop covered both.

**What it does with a reclaimed job depends on how far the job got.** The
reservation carries a stage, and the agent worker writes `engaged` to Redis
immediately *before* the HTTP client is built — so a crash cannot take that
knowledge with it. A turn that had not engaged goes back for another attempt; a
turn that had is dead-lettered as `uncertain_delivery`, because whether Meta
accepted the message is unknowable from here and the one action that must not
follow is another send. Ingestion and media declare themselves idempotent and
are recovered at any stage.

A crash spends an attempt, so a job that kills a worker every time exhausts its
budget rather than looping for ever.

### One customer message, one turn

The queue delivers at least once, deliberately: a producer that published and then failed to
commit leaves a job behind, and `InboundRecoveryWorker` re-derives the same work from the durable
event rather than leaving a customer unanswered. What neither can say is whether two envelopes
naming one conversation are two customers speaking or one customer's message arriving twice, and
the answer used to be two of everything — two sentiment calls, two inferences, two tool loops, two
replies on the phone, and a workspace billed for all of it (WQ-01).

`agent_turns` is that identity. A turn is keyed on the inbound message it answers — not the
conversation, because two messages are two turns and both are owed an answer — and every producer
derives the key from the same row, so the webhook's job and the sweeper's job for one message are
one turn. `UNIQUE(tenant_id, trigger_message_id)` decides it.

The claim happens **before** the sentiment call, not at the send. An idempotency key on the reply
alone would stop the second message and still pay for the second turn that produced it; the
deterministic `agent-turn:<message>` key is kept as well, as the second line. Its three states
draw the same distinction the reservation stages do: `claimed` carries a lease, because nothing
has left the process and a worker that died before reaching a provider must hand its turn on;
`engaged` carries none and is refused for ever.

### What is recoverable, and what an operator decides

Every producer whose Redis publish can fail now has something that re-derives the work from
durable state. `inbound_recovery` covers agent and media work from `whatsapp_events`;
`ingestion_recovery` covers documents from their own `pending` row, which was the one committed
customer action that could require a job and then lose it permanently (WQ-03). That is also what
makes `appendfsync everysec` an acceptable trade rather than a gap — see below.

Requeueing an *agent* job remains an operator decision, because re-running one can produce a
second reply. Ingestion and media jobs are genuinely idempotent — a stored file is not fetched
again and a read one is not read again — so replaying those is safe. An `uncertain_delivery`
record is never replayed by default on any queue, `--force` included: it means the customer may
already have that reply, and recovering ordinary provider failures must not take it along (WQ-06).

### Two decisions taken deliberately, not defects

**Global FIFO, with no per-tenant fairness.** One workspace enqueuing a thousand turns puts every
other workspace behind all of them: measured at 1,001 jobs, the quiet workspace was served at
position 1,001. At real inference speed that is roughly an hour of delay for somebody else's
customer. This is a product judgement rather than a reliability defect, and it is left as it is
(WQ-09): plan limits bound how large a backlog can get, and `wasla_queue_oldest_pending_age_seconds`
makes it visible. The first step if it ever bites is a **per-tenant concurrency cap** rather than a
fairness scheduler — far less machinery, and it addresses the actual harm, which is one workspace
occupying every worker at once.

**`appendfsync everysec` on the queue store.** An unclean *host* crash can lose up to a second of
Redis writes; a container restart flushes and loses nothing, which was measured. `always` would
close that window at a throughput cost on every single write, and it is not worth paying: a lost
ingestion, media or agent job is found again from durable database state and queued once more, so
the second that could be lost converges rather than disappearing (WQ-10). For agent jobs that has
been true only since a reply is recorded as owed in the transaction that stores the customer's
message (ADR-205); an owed reply older than an hour goes to a colleague instead of being sent
late. The decision depends on the recovery sweepers.

## 15. Database architecture

**Status: In Progress** — engine, session scope, declarative base, shared mixins, migration tooling, and the identity, tenancy, WhatsApp, conversation, agent, knowledge, CRM, follow-up, media, sentiment, template, campaign, usage, analytics, plan and subscription tables are Implemented; invoices and payment records arrive with a provider.

PostgreSQL with SQLAlchemy 2.0 async sessions and Alembic migrations. The declarative base fixes an explicit constraint naming convention so autogenerated migrations stay stable and reviewable. Shared mixins provide UUID primary keys, `created_at`/`updated_at` timestamps, optional soft deletion, and the tenant foreign key plus index for tenant-owned tables. Migration `0001` enables the `pgcrypto` and `vector` extensions so every environment is provisioned identically; migration `0002` creates `tenants`, `users`, `memberships`, and `tenant_invitations`; migration `0003` creates `whatsapp_accounts` and `whatsapp_events`; migration `0004` creates `contacts`, `conversations`, and `messages`; migration `0005` creates `agents` and `agent_tools`; `0006` records template messages; `0007` creates the knowledge tables; `0008` the lead tables; `0009` the follow-up table; `0010` creates `message_media`; `0011` the sentiment tables and escalation columns; `0012` the WhatsApp template registry; `0013` the campaign tables and contact opt-out; `0014` creates `usage_events`; `0015` creates `analytics_events`; and `0016` creates `plans` and `subscriptions`, seeding the documented catalogue.

Sessions are request-scoped and commit on success or roll back on failure. Connections use pre-ping, bounded pooling, recycling, and an explicit connect timeout.

Primary keys are generated in Python and applied at insert time, so a newly added row has no id until the session is flushed. Code that creates a parent and then references it — the projection creating a contact before its conversation, the agent service returning a created agent — must flush in between. This is a deliberate trade for portable, application-visible identifiers rather than database-generated ones.

Enum columns are native PostgreSQL types. Tables deliberately carry no `server_default` for enum and boolean columns — defaults are applied in the application — so that `alembic check` compares like with like and stays trustworthy as a drift gate.

One pitfall is recorded here because it already produced a defect. A model that declares `__table_args__` in its own class body **replaces** the value contributed by `TenantScopedMixin` instead of extending it, and so loses its `tenant_id` index with no error anywhere. Both WhatsApp models did exactly that, leaving the model metadata without two indexes that migration `0003` creates — a difference `alembic check` exists to fail on. `tests/unit/test_whatsapp_models.py` now asserts that every mapped table carrying a `tenant_id` column also declares `ix_<table>_tenant_id`, so a tenant-scoped model added in a later phase cannot reintroduce it quietly. The conversation and agent models each restate their own tenant index for the same reason.

The schema carries one deliberate denormalisation. `conversations.last_inbound_at` duplicates the timestamp of the customer's most recent message, which could be derived from the `messages` table instead. It is stored because the 24-hour service window is checked on every outbound send and returned on every conversation read, so deriving it would make that the most frequent query in the system. The projection is the only writer.

Indexes exist on `memberships (tenant_id)`, `memberships (user_id)`, `UNIQUE(user_id, tenant_id)`, `tenant_invitations (tenant_id)`, `tenant_invitations (tenant_id, email)`, the unique invitation token hash, `whatsapp_accounts (tenant_id)`, `UNIQUE(phone_number_id) WHERE released_at IS NULL` (unique among live claims; a released number may be claimed again, ADR-101), `whatsapp_events (tenant_id)`, `whatsapp_events (account_id)`, `whatsapp_events (tenant_id, state)`, `UNIQUE(tenant_id, event_id)`, `contacts (tenant_id)`, `UNIQUE(tenant_id, wa_id)`, `conversations (tenant_id)`, `conversations (tenant_id, status)`, `conversations (tenant_id, last_message_at)`, `conversations (contact_id)`, `UNIQUE(tenant_id, contact_id, account_id)`, `messages (tenant_id)`, `messages (conversation_id, created_at)`, `UNIQUE(tenant_id, wa_message_id)`, `agents (tenant_id)`, `agents (tenant_id, status)`, `UNIQUE(tenant_id, name)` on agents, `agent_tools (tenant_id)`, `agent_tools (agent_id)`, and `UNIQUE(tenant_id, agent_id, name)`. Media adds `message_media (tenant_id)`, `message_media (tenant_id, status)`, `message_media (conversation_id)` and `UNIQUE(message_id, position)` (ordered files per message, ADR-117). The conversation index is not an optimisation: before an agent is allowed to answer, the worker asks whether anything on the conversation is still unread, and it asks once per file that arrives. The unique constraint is what makes a webhook replay a no-op and the download job safe to retry.

Migration `0019` closed a gap phase 12 left. Every tenant analytics figure is "this workspace, this window", and `conversations`, `messages`, `message_sentiments` and `campaign_recipients` each had a `(tenant_id)` index carrying no timestamp — so the workspace's rows were found and then most of them discarded by filter. The waste grew with how long a workspace had existed, making the dashboard slowest for the longest-paying customers. Measured on fifty workspaces and fifty thousand messages, the message count went from a bitmap heap scan touching 772 buffers and discarding 850 of 1,000 rows to an index-only scan touching 6 with no heap fetches at all. `leads` already had the index, which is why the lead figures were the only ones that were fast.

Usage adds four indexes to `usage_events`, and they are the three queries that exist rather than a guess: `(tenant_id, occurred_at)` for a workspace's dashboard summary, `(tenant_id, event_type, occurred_at)` for one meter at a time — a plan limit, a chart series — `(occurred_at)` for the platform total, which spans every workspace and can use no tenant-leading index at all, and `(tenant_id)` for the tenant scope every workspace-owned table carries. That table will be the largest in the schema, so its row is deliberately narrow and it carries no `updated_at`: nothing updates a usage row, and a correction is another row. Analytics indexes arrive with the analytics table.

## 16. Multi-tenancy

**Status: Implemented** — enforced in the repository layer and tested against a real database.

Shared PostgreSQL infrastructure with `tenant_id` isolation (see ADR-001). Users are global identities; the authoritative link to a company is `User -> Membership -> Tenant` (see ADR-002). Roles are scoped to the membership, never to the user. A request executes in exactly one active workspace, taken from the signed access token and re-verified against a live membership on every request.

Isolation is structural rather than a habit: `TenantScopedRepository` takes its tenant id once from the authenticated context, fixes it for the repository's lifetime, and applies it in the single method every read starts from. A subclass that fails to declare its tenant predicate cannot be instantiated. Queries that must cross workspaces — resolving which workspaces a user belongs to, resolving an invitation by its token hash before any workspace is known, and resolving a WhatsApp `phone_number_id` to its account, since inbound traffic has no workspace until that lookup succeeds — are isolated in their own small classes with one method each, so the exceptions are visible instead of scattered.

A background worker has no authenticated context to take a tenant id from, so it takes one from the job it reserved and constructs its repositories with it, exactly as a request-scoped service would. A tool handler receives that same tenant id in its context rather than reading one from model output.

Cross-tenant reads answer `not_found`, never `forbidden`, so error codes cannot be used to map another tenant's data. `tests/integration/test_authorization.py`, `tests/integration/test_whatsapp_persistence.py` and `tests/integration/test_conversation_projection.py` prove this against PostgreSQL.

## 17. SaaS owner architecture

**Status: Implemented** — the platform role authorization layer, cross-workspace reporting, invoice administration (recording a payment, voiding an invoice), account enable/disable/delete, workspace suspension and restoration, the audit-log view and the operator command that grants the first platform role (ADR-094). *Force-deleting* a customer's workspace is deliberately absent; the reason is below.

Platform roles (`PLATFORM_OWNER`, `PLATFORM_ADMIN`) are separate from tenant roles (`TENANT_OWNER`, `TENANT_ADMIN`, `MEMBER`) and are never conflated: a platform role grants nothing inside a workspace, and owning a workspace grants nothing across the platform. Both directions are tested. Within the platform the two roles are ranked — an admin cannot disable, delete or demote a platform owner — and one live platform owner must always remain; `app/modules/identity/services/platform_authority.py` holds both rules and the single definition of "live" they share.

What spans workspaces has places of its own - `app/modules/reporting/platform/` for the reports, `app/modules/billing/admin/` for commercial administration, `app/modules/platform/` for the rest - rather than a few methods on existing services, and that is the point: every other query in this codebase is built so it *cannot* cross a tenant boundary, so the exception belongs somewhere a reviewer looks for it. A cross-tenant read outside them is a bug.

What it answers today, under `/api/v1/platform/*` and behind the platform-role dependency: how many workspaces exist and in what state, how many WhatsApp numbers are connected and live, what the platform consumed in a window, and what each workspace consumed — the last computed from the same counters that workspace sees, so an operator and a customer quote the same number.

What it deliberately does not answer: revenue, MRR, ARR and churn, which are questions about subscriptions that do not exist until Phase 13; and estimated AI cost, which would need per-model prices stored nowhere — token counts are real, and a cost derived from invented prices would not be. A plausible zero on a dashboard is worse than an absent field.

It is **mostly** read-only, and every exception is narrow and audited: recording a payment somebody has seen arrive, voiding an invoice that should not have been issued, disabling, restoring or deleting an account, and suspending or restoring a workspace.

`TenantStatus.SUSPENDED` existed from the first tenancy migration and nothing wrote it, so the state was declared and unreachable; `POST /platform/tenants/{id}/suspend` is what reaches it. Suspension stops every workspace-scoped route at once — enforcement is centralised in `get_active_workspace`, which reads `Tenant.is_active` on every request, so no route had to be changed and none can forget. It revokes no sessions, touches no memberships and touches no billing, which is what makes `restore` an exact inverse rather than an approximation.

**Force-deleting a customer's workspace remains absent, and now deliberately.** Ending the business relationship is the customer's decision (`DELETE /workspace`, owner-only, with the address typed to confirm). Staff who genuinely must remove one are doing something that deserves a runbook rather than a button. The earlier reason recorded here — that the product had no answer for a suspended workspace's in-flight conversations — has been answered: a suspended workspace serves no requests, its workers see an inactive tenant, and nothing about the conversations changes, because suspension is reversible and destroying state would make it not.

The reads on this surface are themselves audited (ADR-095), which no other read in the API is. A workspace administrator reading their own inbox is looking at their own business; a platform administrator reading the estate is looking at somebody else's, and "who looked at our workspace" is a question a customer is entitled to have answered.

## 18. Authentication and authorization

**Status: Implemented** — including rate limiting on the authentication endpoints (ADR-032): per client address and, for login, per account as well, so a distributed attempt against one account is still bounded.

Argon2id password hashing with rehash-on-login, typed access and refresh tokens, rotating refresh tokens with a Redis denylist, a live-current-user dependency, verified-user gates for workspace/platform business actions, workspace resolution and switching from the token, and role dependencies for both scopes. Soft-deleted identities are tombstones: ordinary lookup excludes them and deletion atomically disables the row and raises its token version. Access tokens are intentionally not individually revocable and membership is re-verified per request; the reasoning for both, and the invitation flow, is in [docs/AUTH.md](docs/AUTH.md).

**Every access token is minted by one function**, `AuthService._access_token` (ADR-058). Login, registration, refresh, a federated session and a workspace switch differ in what they pass it — whether a workspace is selected, and whether a refresh token accompanies it — never in how the token is built. A second issuance site is a second policy, and the one that existed omitted `token_version`, so switching workspace returned a token every later request refused as revoked.

**An invitation grants a membership, never an identity** (ADR-057). Acceptance may set a password only on an account it created in that same call; for an address that already has one it adds or reinstates the membership and changes nothing else. A passwordless account — which today means one created by Google sign-in — acquires a password through `POST /auth/password/set`, where the proof is the session rather than an invitation.

Conversation routes are open to every workspace member rather than to admins only, because restricting them would exclude the people who staff an inbox. Reading agent configuration is open for the same reason. Role gates stay on administrative actions: connecting a number, inviting a colleague, revoking an invitation, and changing what an agent says to customers.

## 19. Usage metering and billing

**Status: In Progress** — usage metering (migration `0014`, ADR-027), plans, subscriptions and enforced entitlements (migration `0016`, ADR-029, ADR-030), invoices with payment records behind a provider boundary (migration `0017`, ADR-031), Paymob checkout, refunds and saved-card renewals (ADR-044, ADR-045), and dunning (ADR-061) are Implemented — as is the durable collection attempt that makes a renewal safe to retry after a crash (ADR-088). A payment taken from a live merchant account and overage pricing are Planned.

**A priced plan is granted by settlement, never by asking** (ADR-059). `SubscriptionService` refuses a plan with a price to a self-service caller, answering 402; `InvoiceSettlement.settle` applies `invoice.plan_code` when a signed provider callback says the invoice is paid. The plan comes from a row this system wrote before the provider was called, so the callback contributes one fact — that the money arrived — and a declined, unsigned, mismatched or replayed one grants nothing.

**And an unpaid one stops being served** (ADR-061). The billing worker moves a `PAST_DUE` subscription to `SUSPENDED` once its invoice has gone unpaid for `BILLING_SUSPEND_AFTER_DAYS` from `issued_at`; `SUSPENDED` is outside `SERVING_STATUSES`, so `EntitlementService` stops resolving the paid plan and the workspace falls back to `DEFAULT_PLAN_CODE` rather than being locked out. The worker changes state and the entitlement service interprets it - there is no plan resolution in the worker and no dunning arithmetic in the entitlement service. A settled payment lifts a suspension, and only a suspension: a cancellation and an expiry are decisions somebody made, and paying an old invoice does not undo one.

    ACTIVE ──(invoice unpaid, BILLING_PAST_DUE_DAYS)──▶ PAST_DUE ──(BILLING_SUSPEND_AFTER_DAYS)──▶ SUSPENDED
       ▲                                                   │                                          │
       └──────────── settled payment ──────────────────────┴──────────────────────────────────────────┘


Metering came first because entitlements read it: a period limit is a sum over `usage_events` between the subscription's period bounds, which is what makes "1,000 messages a month" reset rather than accumulate forever. Resource limits — numbers, agents, colleagues, documents — are counted from the rows themselves.

Where a limit is enforced is a decision recorded in ADR-030, and the short version is: refuse the person who chose, never the customer who wrote. Creating something answers 402 from a dependency in the route signature; scheduling a campaign is checked for its whole audience at once; an agent turn with no AI turn left makes no provider call and is handed to a person without failing its job; and the inbound webhook path carries no check at all, because those words belong to a customer who owes us nothing and a non-2xx to Meta eventually disables the integration.

```
period ends
    |
billing worker claims the subscription
    |
invoice the period that is closing  <- before the roll: afterwards the row
    |                                  describes the next month
roll over: cancel, expire, or open the next period
```

An invoice is a record rather than a calculation (ADR-031): the plan code and the amounts are copied at issue time, so a repricing cannot rewrite last month, and an issued invoice is voided rather than edited. Usage lines carry a quantity and no amount, because no per-unit price is stored anywhere and inventing one would put a number on a bill nothing stands behind. `UNIQUE(tenant_id, period_start)` makes double-billing a period impossible across replicas.

**"Claims" in that diagram is literal** (ADR-082). Every phase of the sweep takes its rows with `FOR UPDATE ... SKIP LOCKED` and commits per claim, so two billing workers divide a cohort rather than racing to bill it — the unique constraint above is the floor, not the mechanism, and it used to fire *after* the work rather than instead of it. `CLAIM_LIMIT` is a batch size and a phase drains until it finds nothing, so a first-of-the-month cohort finishes in one pass instead of at 200 every ten minutes.

The payment provider boundary is a single `charge` method. Subscriptions, plans and periods stay Wasla's, because a service that knows what a "payment intent" is belongs to that processor. The shipped `ManualProvider` records that an invoice awaits payment and never claims to have collected; a workspace reads its own invoices, and only platform staff record a payment or void one.

Usage is a first-class subsystem of append-only rows in `usage_events` (`tenant_id`, `event_type`, `quantity`, `unit`, `metadata`, `occurred_at`), aggregated on read rather than maintained as counters.

```
service consuming something (send, agent turn, retrieval, ingestion)
    |
UsageRecorder.record(...)          <- session.add, no I/O, no await
    |
the caller's transaction
    |
commit ------> the work and its meter are the same commit
rollback ----> neither survives
```

Three properties are load-bearing, and each is a failure mode chosen against (ADR-027):

**The meter shares the caller's transaction.** A rolled-back agent turn is not billed, and a message that committed is always counted. A meter on its own connection would survive the rollback of the work it measured, which is the failure a customer notices on an invoice.

**The unit belongs to the event type, not to the caller.** `EVENT_UNITS` maps every meter to `count`, `token`, `byte` or `second`, and the recorder applies it. A caller that could pass a unit is a caller that can put seconds into a token total, and no aggregate afterwards can tell that happened.

**Exactly-once comes from upstream.** Nothing deduplicates here. Every metered path already has an idempotency key — the WhatsApp event id, the message row, the media row, `UNIQUE(campaign_id, contact_id)` — so a retry that skips the work skips the meter, and a retry that redoes the work counts it because it consumed something.

Where each meter fires, and what it is careful about:

| Meter | Written by | The mistake it avoids |
| --- | --- | --- |
| `whatsapp_message_received`, `conversation_created` | The conversation projection | Counted on the *message*, not the delivery: one webhook can carry several, and a replay never reaches here because the event id already deduplicated it |
| `whatsapp_message_sent` | The messaging service, after Meta accepts | A refused send is not counted. The failed row still records that the attempt happened |
| `ai_turn` | The agent worker, in the transaction that engages the turn | What a plan's AI allowance counts (ADR-104). Charged once per turn whatever it cost in provider calls, never by a duplicate job that lost the claim, and never for a turn the AI will not take |
| `ai_request` | The agent worker, one row before each inference round | Provider cost, not entitlement: nothing checks it against a limit. `meta.purpose = agent`. A crash between recording and calling records a request that did not happen, which is the cheaper mistake |
| `ai_input_token`, `ai_output_token` | The agent worker, once the inference is done, committed before any send is attempted | A reply that could not be sent still used the tokens, so they are durable before the send can fail |
| `ai_request` (again) | The sentiment service | The classification is a provider call of its own, on its own model, `meta.purpose = sentiment`. The caller never sees it, so the caller cannot count it — and it never spends the customer's turn |
| `rag_query` | The retrieval service | Counted once the embedding is paid for, whether or not anything was found |
| `media_processing`, `voice_transcription` | The media service, when a file is read | A file already read is not read again, so a retried job does not pay twice. Transcription is a count of recordings, not seconds — see below |
| `storage_used` | The media service, when bytes are written | Written on the write, not by sweeping the store: a sweep reports a level, and a level cannot be billed for a period that has closed |
| `lead_created` | The lead service | Only the branch that created one. An extraction that updated an existing lead has captured nothing new |
| `campaign_message` | The campaign dispatcher | Deliberately alongside `whatsapp_message_sent`: an allowance is spent by every message, and a broadcast's own cost is a separate question. The recipient row moving to `sent` in the same transaction is what keeps the pair from double counting |

Two meters are declared and deliberately unwritten. `voice_transcription` counts recordings rather than seconds, because the configured transcription models report no duration and the verbose format that carries one is refused by them — a number inferred from a compressed byte count would be a fabrication in a bill. `api_request` waits for a plan that prices requests, since a row per HTTP request on the largest table in the schema buys nothing until something reads it.

Reads are aggregates only. `UsageService` returns named counters for a half-open window `[since, until)` and a daily series for charts; `PlatformUsageRepository` is the one reader that deliberately spans workspaces, and it is constructed only by the platform layer. The half-open window is what makes two adjacent months sum to the pair.

Plans and limits will be stored and configurable, enforced through a central entitlement service reading these aggregates. Billing models are provider-agnostic behind an abstraction (Phase 13).

## 19a. Analytics

**Status: In Progress** — the analytics event table, handoff recording and the tenant reporting APIs are Implemented (migration `0015`, ADR-028); the platform surface follows in this phase.

Analytics are **derived from the domain tables**, not from a parallel event stream. Messages, conversations, leads, lead activities, sentiment readings and campaign recipients are already timestamped and tenant-scoped, so a count is a grouped query over rows that exist rather than a second write that can drift from them. Deriving is also retroactive: a metric defined next month can be computed for last month.

`analytics_events` exists for what the domain does not record — currently the handoff:

```
conversation moves to a person
    |
    +-- an agent asked          -> source = agent
    +-- a reading escalated it  -> source = sentiment
    +-- a colleague took it     -> source = user, actor_id = them
    |
analytics_events (append-only, staged in the same transaction)
```

`conversations.mode` is a current state: it cannot say when a conversation moved, how often, or who decided, and those three causes are indistinguishable afterwards while being the most important distinction on the dashboard. Only a real change is recorded — setting `human` on a conversation a colleague already owns is somebody editing a reason. Events and distinct conversations are counted separately, because a conversation handed over three times is three handoffs and one conversation.

Reporting is `TenantMetricsRepository`: one grouped query per metric family, each an indexed range scan over one workspace's rows. Several queries rather than one, deliberately — a single statement joining messages to leads to sentiment produces a plan nobody can read and a cartesian product somebody eventually has to debug. `AnalyticsService` composes them into one report over the same half-open window usage uses.

Two definitions carry the numbers and are written down beside the queries, because a metric whose definition is unwritten is one two people will read differently. **Average response time** measures from a customer message that started a burst to the next business message: a customer who sends four messages in a row waited once, and measuring each would divide the same wait by four exactly when service is worst. **AI resolution rate** counts conversations, not handoff events, so one conversation bounced between agent and colleague three times is one conversation the AI did not resolve.

`GET /usage` is administrators only and `GET /analytics` is open to every member. That line is the product's, not an accident: usage is the input to a bill, while analytics is how the inbox is doing, and restricting the second would hide the team's own work from the team.

The two tables have deliberately opposite policies. `usage_events` must be reproducible exactly as recorded, because it is billing input; analytics should reflect what the data says now.

## 19b. Email

The one channel Wasla speaks that is not WhatsApp, and the only one addressed
to a *user* rather than a customer contact. Full detail in
[docs/EMAIL.md](docs/EMAIL.md); the decision is ADR-042.

```
domain action (invitation, reset, security change, invoice)
        |
        v
EmailOutbox.enqueue  ---- writes on the CALLER'S session
        |
        v
email_messages (pending)        <-- commits with the action, or not at all
        |
        v
email worker: claim (FOR UPDATE SKIP LOCKED) -> commit
        |
        v
per message, in its own transaction: render -> provider -> record
        |
        v
Resend  ------ delivery event ------> POST /api/v1/webhooks/email
                                              |
                                    Svix HMAC over the raw bytes
                                              |
                                  status, and suppression of the
                                  address OUR OWN ROW recorded
```

Four properties carry it:

**Nothing sends inside a request.** The action that decides an email should
exist writes a row on its own session, so an invitation that rolled back was
never announced and a provider outage delays delivery instead of failing the
action.

**Idempotency is a unique constraint.** Every business email is keyed to the
domain row that caused it, so racing callers produce one row rather than two.

**Delivery is at-least-once, and the window is one message.** The claim
commits before any network call; each message is then delivered in its own
transaction. Exactly-once would need PostgreSQL and an HTTP API to commit
together, which nothing offers, so the duplicate is accepted and stated
rather than denied.

**A verified webhook proves the delivery, not the payload.** The only field
taken from an event is the provider's message id, looked up against a row we
issued. The address suppressed is the one that row recorded — never one from
the event body — so a forged bounce naming a stranger's mailbox suppresses
nothing. Suppression is a mail-delivery fact: it never disables an account.

The provider is behind one method (`EmailProvider.send`). No service,
template or outbox row names Resend, and there is no SDK — one endpoint and
one JSON POST does not justify a supply-chain entry.

## 20. Observability

**Status: Implemented** — structured logging, request IDs, health endpoints, a metrics endpoint and OpenTelemetry tracing (ADR-083) exist and are tested. An error-monitoring provider remains Planned; the reasoning for not adding one is in [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md).

Structured JSON logs carry `request_id`, and where applicable `tenant_id`, `user_id`, and `conversation_id`, propagated through context variables so async work keeps its correlation. Fields whose names suggest secrets (password, token, secret, key, authorization, cookie, signature, credential) are redacted recursively before serialisation, so tokens and API keys cannot reach the logs. A console formatter is used locally and JSON in deployed environments.

Health endpoints separate liveness from readiness:

| Endpoint | Checks | Purpose |
| --- | --- | --- |
| `GET /health` | none | Service identity and status |
| `GET /health/live` | none | Process liveness; never depends on PostgreSQL or Redis |
| `GET /health/ready` | PostgreSQL, Redis | Can this instance serve traffic; `503` when degraded |

Readiness probes run concurrently, are timeout-bounded, and contain their failures: a dependency outage degrades the report instead of raising, and driver internals are never returned to callers.

Events that are expected but worth counting are logged rather than raised: an unmapped delivery status, a status for a message Wasla never sent — normal for a template sent from Meta's own console — and a queue push that failed while the message itself was stored.

An agent turn logs one summary event carrying the rounds taken, the tools run, whether it handed off, the estimated and actual token counts, and how many history turns were dropped, which is what makes a bad prompt or an over-tight budget diagnosable after the fact. Provider failures log the status, the attempt count and the provider's error `code` and `type` — never its prose, because that prose can quote the request and the request contains a customer's conversation.

### Metrics

`GET /metrics` serves Prometheus text exposition 0.0.4. The registry is written in `app/shared/observability/metrics.py` rather than pulled in, and the reason is the label guard (ADR-072): a metrics library will accept `tenant_id` as a label, and the resulting cardinality explosion is silent, delayed by weeks, and untraceable to the line that caused it. `_reject_unbounded` refuses an identifier-shaped value — a UUID in any spelling, anything containing `@`, a phone-shaped run of digits, anything longer than 96 characters — at the moment a sample is recorded, and label names are fixed at declaration. It raises; every call site reaches it through `app/shared/observability/telemetry.py`, which swallows, so the guard is testable and instrumentation can never fail a request.

Signals come from two places, and which one follows from whether the producing process serves HTTP (ADR-069). The API records its own request path in process, so each replica is an ordinary scrape target. The worker serves no HTTP — its health probe is a command for that reason — so it writes job outcomes and provider call results into Redis and the API renders them; queue depths, retry depths, dead-letter depths and heartbeat freshness are read live from Redis at scrape time, because they are gauges of what is true now. Giving the worker a listener would hand an attack surface to the container holding the Meta token, the OpenAI key and the Paymob secret.

| Group | Signals |
| --- | --- |
| HTTP | request count by method, route template and status class; latency histogram; in-flight; unhandled errors |
| Dependencies | `wasla_dependency_up` and a failure counter per dependency, written by the readiness probe |
| Queues | pending, in-flight, delayed, dead-lettered, expired reservations, and the age of the oldest waiting job, per queue |
| Workers | `wasla_worker_heartbeat_alive` per loop, read from the keys the container's own probe reads |
| Jobs | outcomes by queue (`succeeded`, `retried`, `dead_lettered`, `recovered`, `quarantined`) and failures by bounded category |
| Providers | OpenAI, WhatsApp, Paymob and email calls by operation and outcome |
| Backups | age of the last backup that reached off-host storage, and failures by stage — read from a status file the backup container writes, because that process has exited by the time anybody scrapes (ADR-075) |

The `route` label is the matched route *template*, never the requested path, and a request matching no route becomes `__unmatched__` so a scanner cannot name a series. AI spend and message counts are deliberately absent: they are metered into `usage_events`, which is what a bill is computed from, and a second tally would be a second number to reconcile.

The endpoint carries no authentication (ADR-070). The API container publishes no port, `nginx.conf` answers 404 for `/metrics` on the public listener rather than proxying it, and `METRICS_ENABLED=false` removes it. A shared bearer token would protect a document that by construction carries nothing worth stealing, while adding one more secret to rotate.

[docs/OBSERVABILITY.md](docs/OBSERVABILITY.md) has the full catalogue and a set of alert expressions. Nothing here ships a *configured* alert.

## 21. CI/CD and production deployment

**Status: Implemented** — with the honest caveat that no production deployment exists: the pipeline is written and gated on secrets that are not set, so it fails rather than pretending to ship.

GitHub Actions runs three jobs: quality (Ruff, Black, MyPy), tests (pytest with coverage against PostgreSQL with pgvector and Redis service containers, including authorization, tenant-isolation, model-metadata parity, conversation projection, and agent memory, registry, orchestrator and queue tests that need neither a database nor a provider, plus an application startup check, migration upgrade/downgrade/upgrade validation, and model drift detection via `alembic check`), and a Docker build that boots the runtime image and asserts it answers liveness. A separate security workflow scans dependencies (`pip-audit`, including the development extra, since build and test tooling is part of the supply chain that produces the image) and the repository history for secrets. It also runs weekly on a cron, because advisories are published without this repository changing — which is the gate that keeps the pinned versions below from quietly rotting (ADR-016, ADR-017). Starlette is declared as a direct dependency rather than inherited from FastAPI, so the ASGI layer serving the webhook carries a security floor this repository controls.

The lint, format and type tools are pinned to exact versions in `pyproject.toml` rather than ranged (ADR-016). They gate the pipeline on style and typing, so a new release that changes a default turns CI red without a commit touching the project - which is precisely what happened before the pinning: Ruff, Black, MyPy and FastAPI had each drifted past the version the code was written against, and the resulting failures accumulated unseen behind a suite that could not collect at all.

PostgreSQL-backed tests build the schema once per session and run each test inside a transaction that is rolled back at teardown, rather than dropping and recreating the schema per test. That is a 27x reduction in suite runtime (2507s to 94s on the same 451 tests) and no reduction in isolation, which `tests/integration/test_fixture_isolation.py` exists to demonstrate. Two details carry it: no async fixture is session-scoped, because pytest-asyncio would give one a different event loop from the tests and an asyncpg connection cannot cross loops — the one-time schema build therefore runs in a synchronous fixture that opens and closes its own loop; and the session joins the outer transaction with `join_transaction_mode="create_savepoint"`, so a test that calls `commit()` releases a savepoint rather than committing and is still undone by the rollback. Runtime was itself a correctness problem: a forty-minute run is long enough to be interrupted by an unrelated infrastructure failure, and one such run was lost that way.

`tests/`, `tests/unit/` and `tests/integration/` are Python packages. Two test modules may otherwise share a basename - the conversation projection has both a pure-logic and a PostgreSQL-backed module - and without a package name to qualify them the second import collides with the first and *the entire suite fails to collect*. That failure mode is silent in the sense that matters: it reports one collection error rather than a test failure, and nothing else runs.

The runtime image is multi-stage and runs as a non-root user with a liveness-based container health check. It carries OCI labels naming the commit, version and build time it was produced from, and the revision is also an environment variable inside the container — so an operator can answer "what is running" from `docker inspect` without the deployment pipeline's help. Migrations are opt-in through `RUN_MIGRATIONS` so a release applies them once as an explicit step rather than racing across replicas. Production runs the API and the workers behind Nginx with health checks, restart policies, resource limits, an isolated network, and persistent volumes.

Releases follow one path (ADR-035). CI concluding successfully on `main` triggers a publish job, which checks out **the commit CI verified** rather than the branch head — between the two runs `main` can move, and building the newer commit would ship something no test ever saw — builds it, pushes it to GitHub Container Registry tagged `sha-<commit>`, and scans it. The scan runs *after* the push on purpose: blocking the push would mean a critical CVE in a base image also destroys the ability to publish the commit that fixes it. Deployment consumes the image **by digest**, never by a tag, so a rollback names exactly one set of bytes and the thing scanned is provably the thing deployed. Migrations run as their own step before the new version serves, and the job finishes by checking readiness — a deployment is finished when what it started answers, not when the command that started it exits zero.

The registry credential is the workflow's own token, so there is no registry secret to rotate. The deploy job's target is a set of repository secrets; with none configured it exits non-zero and names what is missing, because a workflow that succeeds without touching a server is read as "it shipped".

The workflows are themselves under test (`tests/unit/test_delivery_pipeline.py`): they are the one part of the repository that is neither imported nor typed, and a mistake in them surfaces as a broken release rather than a failing build. The tests pin rules — deployment waits on CI, the image is a digest, the host key is pinned, migrations precede serving — rather than step names, so ordinary edits do not break them.

TLS is documented rather than shipped, because a certificate is issued to a domain this repository does not know and a self-signed one would look like TLS while failing every client that checks. `nginx/nginx.conf` contains the HTTP listener with the ACME challenge served *before* the redirect to HTTPS — a redirect to a certificate that does not yet exist cannot be verified, which is the deadlock a first issuance runs into — and a complete TLS server block, commented out so that `nginx -t` fails loudly if it is enabled before certificates exist rather than silently serving plaintext.

Details in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md); what to do when it goes wrong is in [docs/RUNBOOK.md](docs/RUNBOOK.md).

## The request's unit of work

One request is one transaction, and **the commit happens inside the handler
chain rather than in the session dependency's teardown**.

That distinction is not stylistic. A `yield` dependency's teardown runs after
the response has reached the client, so committing there means the API answers
before the write is durable — measured at 25-75 ms against a containerised
PostgreSQL, long enough that a token from `POST /auth/register` was rejected by
the client's very next call. Worse than the timing: a commit that fails
afterwards leaves the caller holding a success for something that never
happened.

`app/shared/http/route.py` holds `CommittingRoute`, which every router declares.
`app/shared/http/dependencies.get_session` parks the session on the request and does
not commit; `app/shared/database/session.Database.session` keeps the rollback, because an
exception should unwind past the handler rather than be interpreted by it. The
workers use `Database.session` directly, where its commit *is* the unit of work.

It cannot be observed through the in-process ASGI transport the test suite
otherwise uses, so `tests/integration/test_commit_boundary.py` runs a real
socket.
