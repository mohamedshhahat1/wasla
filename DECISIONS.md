# Architecture Decisions

Records significant architectural decisions only. Trivial implementation details are not recorded here.

## ADR-001 — Multi-Tenancy Strategy

Date:
2026-08-21

Status:
Accepted

Decision:
Use shared PostgreSQL infrastructure with `tenant_id` isolation enforced in the repository and service layers.

Context:
Wasla is a multi-tenant SaaS platform expected to serve many businesses, each owning conversations, contacts, leads, knowledge, agents, usage, and billing data.

Reason:
A shared schema keeps operations, migrations, and connection pooling simple at this stage, while still allowing a move to schema-per-tenant or database-per-tenant for large customers later. Row-level security can be layered on top without changing the data model.

Consequences:
Every tenant-owned table carries `tenant_id` with an index. Every repository query must filter by tenant. Tenant isolation must be covered by explicit tests, because a single missing filter becomes a data-leak bug.

## ADR-002 — Global Users with Tenant Memberships

Date:
2026-08-21

Status:
Accepted

Decision:
A User is a global platform identity. Company access is expressed as `User -> Membership -> Tenant`, with roles scoped to the membership and `UNIQUE(user_id, tenant_id)` enforced. `user.tenant_id` is never used as the authoritative relationship.

Context:
One person may own one company, administer another, and be a member of a third, and must be able to create and switch companies from a single account.

Reason:
Membership-scoped roles are the only model that supports multi-workspace users without duplicate accounts, and it makes the authorization chain explicit: user, membership, tenant, role, resource.

Consequences:
Requests carry an active workspace context. A client-provided tenant identifier is only trusted after membership verification. Invitations, suspension, and removal operate on memberships rather than users.

## ADR-003 — Platform Roles Separated from Tenant Roles

Date:
2026-08-21

Status:
Accepted

Decision:
Maintain two distinct role scopes: platform (`PLATFORM_OWNER`, `PLATFORM_ADMIN`) and tenant (`TENANT_OWNER`, `TENANT_ADMIN`, `MEMBER`), with a dedicated platform administration layer under `app/platform/` and `/api/v1/platform/*`.

Context:
The Wasla SaaS operator needs cross-tenant visibility for support, billing, and analytics, which is a fundamentally different permission domain from a customer company owner.

Reason:
Mixing the two scopes is a common source of privilege-escalation bugs. Separate roles, routers, and services make the boundary auditable.

Consequences:
Platform endpoints never reuse tenant authorization dependencies. Platform actions do not bypass audit logging.

## ADR-004 — Clean Architecture with Service and Repository Layers

Date:
2026-08-21

Status:
Accepted

Decision:
Routes stay thin; business logic lives in services/use cases; database access lives in repositories; external providers sit behind integration clients injected through dependency injection.

Context:
The platform must remain testable without live Meta or OpenAI credentials and must absorb new channels and providers without rewrites.

Reason:
Explicit layering keeps the agent orchestrator testable outside FastAPI and prevents provider details from leaking into business logic.

Consequences:
More files and interfaces than a flat layout, and a standing rule against business logic in route handlers. Abstractions are added when a real seam exists, not speculatively.

## ADR-005 — Async SQLAlchemy 2.0 with Alembic Migrations

Date:
2026-08-21

Status:
Accepted

Decision:
Use SQLAlchemy 2.0 declarative models with `AsyncSession` and manage all schema changes through Alembic migrations.

Context:
The workload is I/O-bound: webhooks, database calls, Redis, Meta and OpenAI HTTP requests.

Reason:
Async sessions match FastAPI's concurrency model, and migration-only schema evolution is mandatory for a production SaaS.

Consequences:
Blocking drivers and libraries must be avoided or run in worker threads. Schema is never mutated outside migrations. CI validates that migrations apply cleanly.

## ADR-006 — Redis for Queues, Cache, and Scheduling

Date:
2026-08-21

Status:
Accepted

Decision:
Use Redis as the queue, cache, rate-limit, and follow-up scheduling backend, with idempotent workers consuming queued jobs.

Context:
WhatsApp webhooks must return immediately while AI, media, ingestion, campaign, and follow-up work happens asynchronously. Meta retries webhook deliveries.

Reason:
Redis is already required for caching and rate limiting, so reusing it avoids introducing a separate broker before the scale justifies it.

Consequences:
Jobs must be idempotent and keyed on WhatsApp event IDs. Durability guarantees are weaker than a dedicated broker, so a migration path to a stronger queue is kept open behind the queue abstraction.

## ADR-007 — OpenAI Responses API Behind an Integration Layer

Date:
2026-08-21

Status:
Accepted

Decision:
Use the current official OpenAI Responses API for agent inference, accessed only through `app/integrations/openai/`, with configurable models per agent. Deprecated OpenAI APIs are not used.

Context:
Agents need tool calling, structured outputs, conversation context, and token accounting, and model choice must be configurable per tenant agent.

Reason:
A single integration boundary keeps SDK details out of services, enables deterministic tests with fakes, and centralises retries, timeouts, and token usage recording.

Consequences:
Services depend on internal request/response types rather than SDK objects. Provider changes are absorbed in one module. API keys are configuration-only and never logged.

## ADR-008 — pgvector for Tenant-Scoped RAG

Date:
2026-08-21

Status:
Accepted

Decision:
Store document chunk embeddings in PostgreSQL using the pgvector extension, with every similarity query filtered by `tenant_id`.

Context:
Each tenant has an isolated knowledge base, and retrieval must never cross tenants.

Reason:
Keeping vectors in the primary database avoids a second datastore, keeps chunks transactionally consistent with their documents, and lets tenant filtering be expressed as an ordinary SQL predicate.

Consequences:
The PostgreSQL image must ship pgvector, enabled via migration. Index strategy and embedding dimensions must be reviewed as volume grows; a dedicated vector database remains an option behind the retrieval service.

## ADR-009 — No Meta Credentials Stored at Rest

Date:
2026-08-21

Status:
Superseded by ADR-034 (2026-08-23), which adds the encryption at rest and key
management this record made a precondition. The reasoning below is why the
column did not exist for thirteen phases, and it still explains the shape of
what replaced it.

Decision:
The `whatsapp_accounts` row stores no Meta access token or app secret. Outbound calls use the platform credential held in configuration. Per-workspace credentials are deferred until encryption at rest exists (Phase 14).

Context:
Each workspace connects its own WhatsApp Business number, and the obvious multi-tenant design is a token column on the account row. A workspace also cannot be onboarded without some credential being available to send on its behalf.

Reason:
A plaintext token column places a live, customer-visible sending capability into every database dump, backup, and read replica, and into the blast radius of any SQL injection or over-broad support query. Configuration is a narrower surface: it is not dumped, not queryable, and already redacted from logs. Deferring the column is cheaper than adding it now and retrofitting encryption and key rotation around it later.

Consequences:
All workspaces currently send through one platform Meta app, so per-workspace sender identity and per-workspace rate limits are not yet available. The account row remains a pointer to Meta identifiers only. `tests/unit/test_whatsapp_models.py` asserts that no column on the account table is named like a credential, so the decision cannot erode by accident. Lifting this requires the Phase 14 encryption-at-rest and key-management work first.

## ADR-010 — Conservative Outbound Retry Policy

Date:
2026-08-21

Status:
Accepted

Decision:
Retry an outbound WhatsApp send only on HTTP 429 and on connection errors, for at most three attempts with a fixed short backoff. Never retry a 5xx response or a read timeout. Requests are bounded by a 10 second timeout.

Context:
The Meta Cloud API send endpoint accepts no idempotency key, so the caller cannot make a retry provably safe. A retry that duplicates a send produces a duplicate message in a real customer's chat.

Reason:
The two retried cases are the ones where the request demonstrably did not reach the send handler: a 429 is a refusal to process, and a connection error means no request was ever established. A 5xx or a read timeout is ambiguous — the message may have been accepted and only the response lost — and in an ambiguous case a duplicate customer-visible message is worse than a failure the system can observe and act on deliberately.

Consequences:
Transient upstream 5xx errors surface as failures instead of being absorbed, which makes the failure rate visible rather than hidden in retries. Failures are logged with structured send events and left for the Phase 8 queue to retry with business context, where a decision about duplicates can be made with the conversation in view. If Meta later supports an idempotency key, this decision should be revisited, since the ambiguity is the only reason for the restriction.

## ADR-011 — Workspace-Scoped Webhook Idempotency Keys

Date:
2026-08-21

Status:
Accepted

Decision:
Inbound event de-duplication is enforced by `UNIQUE(tenant_id, event_id)` rather than a global unique event id. Status events are keyed by the message id joined to the status, not by the message id alone.

Context:
Meta retries webhook deliveries until it receives a 2xx, so the same event arrives more than once. Delivery statuses for one message arrive as separate events that all carry the same message id.

Reason:
A globally unique event id would let one workspace's traffic suppress another's: an id collision across tenants, whether accidental or induced, would silently discard a real message. Scoping the constraint by workspace makes that impossible. Keying status events on the message id alone would store `sent` and then discard `delivered` and `read` as duplicates, losing the delivery timeline.

Consequences:
The same event id may legitimately exist once per workspace, so no query may assume event ids are globally unique. The composed status key must stay stable, because changing its shape would make previously stored statuses look like new events. The uniqueness constraint, not the repository's existence check, is the actual guarantee: concurrent deliveries can both pass the check, and the database rejects the loser.

## ADR-012 — Service Window Enforced on Free Text Only

Date:
2026-08-21

Status:
Accepted

Decision:
Enforce Meta's 24-hour service window on free-text sends only; approved templates bypass the check deliberately. The window is measured from `conversations.last_inbound_at`, a stored copy of the customer's most recent message timestamp, and `service_window_open` is returned on every conversation read.

Context:
Meta accepts free-form messages for 24 hours after the customer's last message. Outside that window it accepts approved templates only. A conversation the customer has never written in has no open window at all.

Reason:
Checking the rule locally turns a provider rejection into an explainable `422` before a network call, and returning the window state on reads lets a client disable its composer rather than discover the rule by failing a send. Templates must not be subject to the check, because they are the sanctioned way to write outside the window; a single shared guard would have made the one legitimate escape route impossible. The timestamp is stored rather than derived because it is read on every send and every conversation read, which would otherwise make it the most frequent query in the system.

Consequences:
The projection is the only writer of `last_inbound_at`, so a projection defect would silently close windows that should be open; the PostgreSQL-backed projection tests assert it is set on arrival. The stored value is a denormalisation and can drift from the `messages` table, so it must be recomputed rather than trusted if the projection is ever changed. Template sends are unrestricted by Wasla and rely on Meta's own approval process as the control.

## ADR-013 — Failed Sends Are Recorded, Not Raised

Date:
2026-08-21

Status:
Accepted

Decision:
An outbound message row is written and flushed before Meta is called. If Meta rejects the send, the row is marked failed with a reason and returned, and the endpoint answers `201` with a `failed` status rather than an error code. A missing platform credential still raises `503`.

Context:
The database session is request-scoped and commits only when the request succeeds. Raising after recording a failure therefore rolls back the very row that recorded it, leaving no trace that an attempt was ever made.

Reason:
An attempt to message a customer is a business event worth keeping even when it fails, and it is the only record an operator can act on afterwards. Losing it to preserve conventional status-code semantics is the wrong trade. A missing credential is different: nothing was attempted, so there is nothing to preserve, and a `503` correctly names it as our misconfiguration rather than the caller's mistake.

Consequences:
Callers must read the returned `status` rather than relying on the HTTP code, which is documented in `docs/API.md`. A `201` never meant delivered in any case, since delivery arrives later as a webhook status. When the Phase 8 queue takes over sending, this behaviour moves to the worker and the endpoint becomes an accepted-for-send acknowledgement, at which point the response contract should be revisited.

## ADR-014 — OpenAI Spoken Over HTTP, Conversation State Kept in PostgreSQL

Date:
2026-08-21

Status:
Accepted

Decision:
Call the Responses API directly with `httpx` from `app/integrations/openai/`, with no `openai` package dependency and hand-written request and response types. Every request sets `store: false`, and provider-side threading is not used: the client has no parameter through which a `previous_response_id` could be passed. Conversation memory is assembled from the workspace's own `messages` rows on every turn.

Context:
ADR-007 settled which API is used and that it sits behind an integration boundary. It did not settle how that boundary is implemented, nor who holds the conversation between turns. The API can thread turns itself from a stored response id, which is the shortest path to a working agent and the one most examples take.

Reason:
One endpoint does not justify a large transitive dependency on its own release cadence, and the parts actually worth controlling are ours already: the retry table, the timeout, and the mapping from provider failures onto domain errors. ADR-010 is the precedent — a retry policy is a judgement about customer-visible duplication, not a library default.

On state, the decisive question is where customer conversations live. Rebuilding the window from our own tables keeps them in one tenant-scoped, backed-up, replayable place, and makes the memory window testable with no provider at all. Provider-side threading would put the same content in a second store with different retention, outside any tenant boundary of ours, in exchange for saving a database read we are performing anyway to decide whether to answer.

Consequences:
The payload and the parser are hand-written, so an API change lands in this module: the parser ignores output item types it does not recognise rather than failing a reply, and unparseable tool arguments become an empty object for the registry to reject. No SDK conveniences are available, and streaming will need explicit work when it is wanted. Every turn resends the whole window, so token cost grows with the window rather than being amortised by the provider — that is precisely what `memory_message_limit` and `memory_token_budget` exist to bound. `store: false` is sent explicitly on every call rather than relied on as a default, because a silent change of default would begin retaining customer conversations. The retry table is deliberately the inverse of the WhatsApp client's: a duplicated inference costs tokens and reaches nobody, because the orchestrator decides what is sent.

## ADR-015 — Reliable Redis Queue, and the Provider Call Inside the Session

Date:
2026-08-21

Status:
Accepted

Decision:
Agent jobs move through three Redis lists: `agent:jobs:pending`, `agent:jobs:inflight`, and `agent:jobs:failed`. A worker reserves with a blocking `BLMOVE` into the in-flight list, removes the exact payload with `LREM` on success, and moves it to the failed list on error or on a payload it cannot decode. Payloads are compact JSON with sorted keys. The worker opens one database session per job and makes the provider call inside it.

Context:
ADR-006 chose Redis as the queue. The obvious implementation is a blocking pop, which hands the job to the worker and forgets it. If that worker then dies — a deploy, an OOM kill, a lost node — the job is gone, and what is gone is a customer waiting for a reply.

Reason:
The in-flight list is the difference between losing work silently and losing it visibly. A job a worker took and never finished is still in `agent:jobs:inflight` where it can be seen and requeued, whereas a popped job vanishes with the process that held it. Sorted-key compact encoding is not cosmetic: `LREM` matches by exact value, so the byte string a worker removes must be reproducible from the job it decoded.

Dead-lettering rather than endless retry follows from the failures being mostly deterministic. A malformed payload or a conversation that no longer exists will fail identically forever, and a job cycling forever hides the failures worth acting on.

Holding the database session across the provider call is the uncomfortable part, and it is deliberate. A connection is pinned for as long as an inference takes, which at scale is the first thing to change. It is accepted because the alternative — close the session, call the provider, reopen — takes away the one thing that makes tools useful: a tool runs inside the same transaction the reply will be written to, so what it reads and what it writes cannot disagree. The exposure is bounded by the client's 60 second timeout, and the remedy when it starts to hurt is a separate pool sized for workers, not a different transaction shape.

Consequences:
Nothing reaps the in-flight list yet, so a stalled worker leaves entries behind; `depth()` and `failed_depth()` exist for monitoring, and a reaper belongs with the Phase 8 worker service. Requeueing is an operator decision rather than an automatic one, because re-running a job produces a second reply to the customer — the job is repeatable, not idempotent. Enqueueing happens inside the web request, before its transaction commits, so a rolled-back transaction can leave a job naming a conversation that does not exist; the worker dead-letters it, which is the cheaper of the two orderings. The queue stays a thin wrapper over lists, so ADR-006's escape hatch to a real broker remains behind `AgentQueue`.

## ADR-016 — Developer Toolchain Pinned Exactly

Date:
2026-08-21

Status:
Accepted

Decision:
Pin `pytest`, `pytest-asyncio`, `pytest-cov`, `ruff`, `black` and `mypy` to exact versions in the `dev` extra, rather than to compatible ranges.

Context:
The dev extra previously carried ranges (`ruff>=0.8,<0.13`, `black>=24.10,<26`, `mypy>=1.13,<2`). CI resolves the newest version in range on every run, so the tools that decide whether the pipeline is green changed underneath the project without any commit. By the time this was noticed four independent failures had accumulated on `main`: Ruff had gained rules the code predated, Black 25 reformatted eleven files, MyPy 1.20 reported twenty-five errors, and FastAPI 0.116.2 stopped resolving `-> None` under postponed annotations and refused to build the two `204` routes, so the application would not start at all.

Reason:
A linter or formatter release is not a change to this project, and should not be able to fail this project's pipeline. Style and typing gates only mean something if the standard they enforce is fixed; a moving standard produces failures that carry no information about the commit under test. Pinning makes a toolchain upgrade a deliberate change with its own diff and its own review, which is where the churn belongs.

Consequences:
Upgrades become explicit work: bump the pin, run the gates, fix what the new version finds, commit that as its own change. The pins must be revisited periodically or they rot — a stale MyPy stops catching what a current one would. Runtime dependencies stay ranged and upper-bounded; this decision covers the tools that gate CI, not the libraries the product runs on. The FastAPI incident is a live argument for extending the same treatment to runtime dependencies, and that remains open.

**Amended.** The rot warning above proved true in the very next push: the `pytest` and `black` versions pinned here were themselves carrying advisories, and the dependency audit failed. Pinning is therefore only half a policy — the other half is a gate that notices, which is the weekly `pip-audit` run in the security workflow. Pins are safe precisely because something forces them to be revisited. See ADR-017.

## ADR-017 — Security-Critical Transitive Dependencies Are Declared Directly

Date:
2026-08-21

Status:
Accepted

Decision:
Declare Starlette as a direct dependency with an explicit lower bound, rather than accepting whatever FastAPI resolves. Treat the `pip-audit` job as the mechanism that forces every pin and floor in `pyproject.toml` to be revisited.

Context:
The dependency audit failed on the first push after the toolchain was pinned. Three packages were implicated. `pytest` and `black` were pins introduced by the pinning commit itself. The third was Starlette 0.48.0, carrying five advisories including CVE-2026-48710, and nothing in this repository named it: it arrived through FastAPI, which asks only for `starlette>=0.46.0`. An undeclared dependency has no floor anyone can raise, and Starlette is not incidental here — it is the ASGI layer serving the Meta webhook, and the application imports `Request` and the middleware base from it directly.

Reason:
A dependency the application imports is a direct dependency whether or not it is declared, and only a declared one can carry a security floor. Leaving it implicit meant the version serving customer traffic was decided by FastAPI's loosest acceptable bound. Pinning without an audit gate is worse than ranges, because a pin freezes a known-vulnerable version indefinitely and nothing complains; the audit is what converts a pin from a liability into a deliberate choice with an expiry.

Consequences:
Upgrading FastAPI now requires checking the Starlette bound too, since the two are coupled more tightly than either declares. The FastAPI bound was narrowed to a single minor (`>=0.141.1,<0.142`) because its 0.x minors have broken this project before — 0.116.2 stopped resolving `-> None` under postponed annotations and refused to build the two `204` routes. The weekly cron on the security workflow means new advisories surface without a commit, and a failing audit is the signal to bump. Any dependency whose behaviour the application relies on directly should be declared the same way when it is next touched; `anyio` and `h11` are the obvious remaining candidates, reached only through Starlette and httpx today.

## ADR-018 — Embedding Width Fixed in the Column, Not in Configuration

Date:
2026-08-21

Status:
Accepted

Decision:
Declare `document_chunks.embedding` as `vector(1536)` — the width of `text-embedding-3-small` — as a constant in the model and the migration, and request that width explicitly on every embedding call. Changing the embedding model to one of a different width is a migration.

Context:
pgvector columns carry a fixed dimension. The embedding model is already configurable (`OPENAI_EMBEDDING_MODEL`), which invites making the width configurable alongside it, and the OpenAI `text-embedding-3-*` models can be asked to truncate to an arbitrary width.

Reason:
A configurable width would be a setting that silently corrupts a knowledge base. Changing it does not re-embed anything: the existing rows keep vectors of the old width, new rows get the new one, and cosine distance between them is meaningless — so retrieval degrades quietly rather than failing. Making the width a schema fact means the database refuses the mismatch instead. Requesting the width on each call is the same argument one layer out: the provider cannot hand back a vector the column will not take.

Consequences:
Moving to a different embedding model means a migration that alters the column and a re-ingestion of every document, which is the honest cost — the vectors would have to be recomputed anyway. The client checks the returned width and fails the batch rather than writing a partial document. Two models of the same width can be swapped by configuration alone, and that is safe only because their vectors are at least comparable in shape; the documents still want re-ingesting for the results to mean anything.

## ADR-019 — Ingestion Has Its Own Queue

Date:
2026-08-21

Status:
Accepted

Decision:
Run document ingestion through a separate Redis queue (`knowledge:ingestion`) with its own worker, rather than adding a job type to the agent queue.

Context:
Both are background work driven by the same reliable-queue mechanics (ADR-015). Sharing one list and one worker pool would be less code.

Reason:
The two have different urgency and different idempotency. An agent job is a customer waiting for a reply, measured in seconds; an ingestion job is a document that will be searchable in a minute. On a shared list, one bulk upload of a hundred documents sits in front of every question asked while it drains. They also differ in what a repeat costs: re-running ingestion replaces the document's chunks and changes nothing, so requeueing is safe, while re-running an agent turn sends the customer a second reply — which is why the agent queue leaves requeueing to an operator and this one does not have to.

Consequences:
Two workers to deploy rather than one, and two dead-letter lists to watch. The queues share their encoding and reservation logic, so a fix to one applies to both. A stranded document — enqueued while Redis was unavailable — stays `PENDING` and is findable through `DocumentRepository.list_pending`; a sweeper for those belongs with the Phase 8 worker service.

## ADR-020 — One Open Lead per Customer, Enforced by a Partial Unique Index

Date:
2026-08-22

Status:
Accepted

Decision:
Allow at most one lead per contact whose status is not `won` or `lost`, enforced by a partial unique index on `(tenant_id, contact_id)`. An agent capturing details from a conversation resolves the lead from the conversation's contact rather than being given a lead identifier.

Context:
An AI agent calls `record_lead_details` whenever it learns something, which across one conversation is several times. Something has to decide whether each call opens a new opportunity or updates the existing one, and a customer who buys and returns a year later genuinely is a new opportunity.

Reason:
A service-level check would lose the race. Two webhook deliveries can be in flight at once — Meta retries, and the queue can hand the same conversation to two workers — so "look for an open lead, then create one if there is none" has a window between the two statements in which both callers find nothing. Only a constraint settles that. Making it *partial* is what keeps the rule from being wrong in the other direction: a closed lead releases the slot, so a returning customer starts a fresh record instead of having their old, closed deal reopened and overwritten, and leads entered by hand carry no contact at all and would otherwise all collide on a null.

Resolving the lead from the conversation rather than from a model-supplied identifier follows from the same reasoning one layer up. An identifier the model chooses is an identifier it can choose wrongly, and "wrongly" here reaches another customer's record. Since the tool cannot name a lead, calling it five times updates one lead five times, which makes the tool idempotent by construction rather than by convention.

Consequences:
Creating a second open lead answers 409 rather than silently splitting one opportunity's history across two records. A workspace that genuinely wants two concurrent opportunities for the same customer cannot have them today; that is a real limitation, and the alternative — an unbounded number of leads per customer with no way to tell which the agent should update — is worse. Merging duplicate leads is not implemented, because this design is what stops the duplicates arising.

## ADR-021 — Human-Entered Lead Fields Are Protected from AI Overwrite

Date:
2026-08-22

Status:
Accepted

Decision:
Record on each lead the set of fields a person has set (`human_verified_fields`). Extraction skips every field in that set, and can only write the fields in `AGENT_WRITABLE_FIELDS` — contact details and stated interest — never status, score, assignment or tags. Every change writes a `LeadActivity` row naming the actor and carrying the previous value.

Context:
Two kinds of caller write to a lead and they are not equally reliable. A person using the API states a fact: they typed the customer's name. A model infers one from a sentence written in passing, and is frequently right and occasionally confidently wrong. Without a rule, whichever wrote last wins.

Reason:
The asymmetry is the whole point: a model correcting its own earlier guess is an improvement, and a model overwriting what a colleague typed is data loss that nobody notices until the call goes to the wrong number. Storing provenance per field rather than per row is what allows both — the AI fills blanks and revises its own inferences while what a person confirmed stays put. A field a person deliberately *cleared* is protected too, because "this customer has no email" is knowledge rather than an empty slot to fill.

Keeping status and score outside the writable set is a separate judgement. Those are decisions about an opportunity, not facts a customer stated, and inferring "qualified" from one enthusiastic message would let the pipeline be reordered by the model's mood.

The activity log carries the previous value because the protection is not sufficient on its own: someone still has to be able to answer "why does this lead say the budget is half a million", and a lead row alone cannot.

Consequences:
An extra array column and an activity row per change — the log grows faster than the leads do, which is the expected cost of an audit trail. A person who typed a value wrongly must correct it themselves; the AI will not fix it for them. Extraction that is refused is recorded rather than silent, so the skip is visible in the timeline instead of looking like the model never tried.

Addendum (2026-09-19, CRM-06, PD-CRM-7):
The rule held in sequence and not under concurrency. An extraction applied over a correction a colleague committed while the tool was running, and two colleagues editing different fields each rewrote `human_verified_fields` whole, so one field lost its protection and the next extraction overwrote it. Both paths now take the lead's row lock and re-read the lead before applying anything: the model's values are composed with no lock held and applied against the lead as committed, and a person's verified fields are a union with the committed list. Human verification permanently outranks AI until a person changes or clears the field. See ADR-111.

## ADR-022 — Follow-ups Are Polled From PostgreSQL, Not Queued in Redis

Date:
2026-08-22

Status:
Accepted

Decision:
Store each follow-up as a row in `follow_ups` and have a worker poll for rows whose `scheduled_at` has passed, claiming them with `SELECT ... FOR UPDATE SKIP LOCKED`. Do not put the schedule in Redis.

Context:
Every other background job in Wasla is event-triggered and arrives through a reliable Redis queue (ADR-015, ADR-019). A follow-up is different: it is triggered by *time*, and its due moment may be days after it was scheduled. Redis can express that — a sorted set keyed on the due timestamp is the standard trick — so the consistent-looking choice was to use one.

Reason:
The follow-up has to be a durable row regardless. A person must be able to see what is scheduled, cancel it, and read afterwards why it was or was not sent; a customer's reply has to cancel it; and the whole thing must survive a restart. Once that row exists, a Redis sorted set holding the same schedule is a second source of truth, and the two drift the moment one is written without the other — a cancellation that updates the row but not the set sends a message the business explicitly stopped.

Polling costs one indexed query per interval, against a partial index covering only pending rows, which stays cheap as finished follow-ups accumulate. `SKIP LOCKED` gives the property the Redis queue was wanted for: two replicas sweeping at the same instant do not both send the same nudge, because the second steps over the rows the first has locked rather than blocking on them.

Consequences:
Precision is bounded by the poll interval — a follow-up fires within one interval of its due time rather than at it. For a nudge measured in half-hours that is not a meaningful difference, and buying exactness would mean a scheduler holding in-memory state that a restart loses. The claim is bounded per sweep so a backlog drains in batches rather than under one long-held lock. The worker is the only component in the codebase that queries across tenants; it does so through `DueFollowUpClaim`, a separate unscoped repository class named so that reaching for it is deliberate and visible in review, and every row it returns is handed to a `FollowUpService` scoped to that row's own tenant.

## ADR-023 — Media Bytes Live Behind a Storage Interface, on Local Disk for Now

Date:
2026-08-22

Status:
Accepted

Decision:
Store downloaded and sent files through a `MediaStorage` protocol, with `LocalMediaStorage` as the only implementation. Keys are produced by the store from a generated UUID under a tenant prefix, never by a caller and never from anything a customer supplied. Do not put file bytes in PostgreSQL.

Context:
Phase 9 needs somewhere to put a customer's photograph between the worker that downloads it and the request that serves it back. Three options existed: a `bytea` column, an object store, or the local filesystem. An interface with a single implementation is normally a smell, and this project's rules say not to abstract prematurely.

Reason:
PostgreSQL is out on its own merits (claude.md §26). A voice note is a megabyte and a video is fifteen; in rows they are carried by every backup, every replica and every dump, and the database is the one component that cannot be scaled by adding disks.

The interface is not premature because *where files live is a deployment decision that has already changed once and will change again*. Local disk is right for development and for a single host; object storage is right the moment there are two. Without a named boundary that change means rewriting every service that had opened a file. With one it is a new class and a changed dependency. The one implementation that exists is the one that runs today, not a placeholder.

Keys are the store's own business because they are the only thing between a store and the rest of the host's filesystem. A filename arriving from a stranger's phone is untrusted input, and `../../etc/passwd` is a request rather than an accident, so the customer's filename is recorded for display and never consulted when building a path. Keys are validated on the way out as well as in: one read back from a database row is still input, whatever wrote it.

Consequences:
The local implementation requires the API and worker containers to share a volume — one writes the file, the other serves it back — which both compose files now configure. That is a genuine single-host constraint, and it is the trigger for writing the object-store implementation rather than a detail to discover during an incident. Deleting a workspace's files is a prefix operation because the tenant id leads the key. Nothing streams: a file is read into memory whole, which is bounded by the download cap and by a separate, smaller cap on the upload endpoint, since that one is holding the bytes inside an API process rather than a worker.

## ADR-024 — Sentiment Is Read Before the Agent Replies, Not After

Date:
2026-08-22

Status:
Accepted; amended by ADR-178 (an opt-in parallel mode, sending still gated)

Decision:
Classify the newest inbound message inside the agent turn, after the agent is resolved and before any reply is composed. Store one reading per message, keyed uniquely on `message_id`. Let a reading raise a conversation's priority and never lower it. Escalate to a human only above a per-agent threshold and above a fixed confidence floor.

Context:
Phase 10 needs sentiment to do something rather than merely be recorded. Three placements were available: after the reply (cheapest to build, since the turn is untouched), in parallel with it, or before it. A fourth option — a queue of its own, as media has — was also on the table.

Reason:
Only "before" works. An escalation that lands after the reply means the agent has already answered an angry customer, and the reply cannot be recalled: it is on the customer's phone. Worse, the tools that ran during that turn have already created the lead, scheduled the follow-up or searched the knowledge base. A system that escalates correctly and one message too late helps nobody.

A separate queue was rejected because the ordering problem it would create is the one Phase 9 had to solve with a conversation lock. The agent job already exists, already arrives once per conversation, and already runs before any reply — putting the classification inside it costs one small call and no new coordination.

Priority rises and never falls because the failure modes are not symmetric. A conversation wrongly left at `urgent` is looked at by a person who finds nothing wrong. A conversation quietly demoted out of the queue somebody is working is never looked at again. The first wastes a minute; the second loses a customer. Lowering it is therefore a person's decision, made explicitly through the API.

The confidence floor exists for the same asymmetry one level down. Raising a flag on a doubtful reading costs nothing, so the flag goes up regardless. Silencing an agent on a doubtful reading leaves the customer waiting on a colleague who was told nothing, so that requires the model to be sure. The model's own confidence is weakly calibrated and is used as a floor, never as evidence.

Consequences:
Every customer message now costs one extra small inference, on the path that a customer is waiting on. That is the price of the ordering, and it is why the model is configurable separately from the answering model.

A reading is stored per message and reused, which makes a retried job free and — less obviously — stops a conversation that a colleague deliberately handed back to the AI from re-escalating on words already read.

Escalation leaves the customer with silence until a person arrives. That is deliberate for now: an agent's parting words to an angry customer are the words most likely to make things worse. A holding message needs per-workspace wording and waits for templates in Phase 11.

Existing agents escalate by default, because the migration adds `escalation_sentiment` with a server default of `angry` rather than a null. A workspace that never touches its configuration still gets an angry customer in front of a person; one that does not want that sets the column to null.

---

## ADR-025 — A Campaign Can Only Reach Someone Who Wrote First

Date:
2026-08-23

Status:
Accepted

Decision:
Build every campaign audience from contacts that already have a conversation on the sending number, minus anyone who has opted out. Provide no route that uploads phone numbers, imports a list, or otherwise creates a recipient who is not already a contact of the workspace.

Context:
Phase 11 adds broadcast messaging. The obvious shape — the one every bulk-messaging tool has — is an audience built from an uploaded CSV, because that is what a business asks for on day one. The alternative is to derive the audience from what the platform already knows about who has talked to this business.

Reason:
The upload is the feature that turns a customer engagement platform into a spam tool, and it does so without any further decision by anybody. Once a list can be pasted in, the platform's compliance story rests entirely on the promise that the business collected consent somewhere else — a promise nothing here can check, and one that WhatsApp will hold the *number* responsible for rather than the claim.

Deriving the audience from conversations makes consent structural instead of asserted. Somebody who wrote to this business chose to start a conversation with it; that is a weaker signal than a signed marketing opt-in, and it is a real one that exists in the data rather than in a policy document. It also has the property that matters operationally: a workspace cannot exceed it by accident, because there is no input that would let it.

The cost is that a business with an existing customer list cannot message it through Wasla on day one. That is the intended trade. Importing is a decision to be made deliberately later, with whatever consent evidence a compliance review demands — not a text field that ships by default.

Opt-out sits inside the same rule rather than beside it. It is part of the base population in `AudienceRepository`, not a filter a caller passes, so no future endpoint can construct an audience that omits the check. It is then re-checked at send time, because a campaign may run for hours and somebody who says stop in the middle of one must not receive the rest of it.

Consequences:
There is no bulk import, and adding one later means answering the consent question rather than adding a parser.

An audience is bounded by the workspace's own conversation history, so a new workspace's first campaign is small. That is the honest size of its permission.

`AudienceRepository` is the single place the rule lives. A second query written elsewhere would bypass it, which is why the audience is materialised through this one path and campaigns store the filter they used.

---

## ADR-026 — Campaign Rate Limits Live in the Database, Not in the Worker

Date:
2026-08-23

Status:
Accepted

Decision:
Send a campaign in batches, and after each batch write the next permitted moment onto the campaign row (`next_send_at`). Claim due campaigns with `FOR UPDATE SKIP LOCKED` and claim the recipients inside them the same way. Never sleep to pace a campaign.

Context:
A campaign must not write to ten thousand people as fast as the network allows. Meta's own throughput limit is far higher than what is safe: a number that suddenly broadcasts collects blocks, and a blocked number takes the whole business down rather than one campaign. Some mechanism has to pace the send. The obvious one is to sleep between messages in the worker.

Reason:
A sleep is wrong in three separate ways here, and each is enough on its own.

It holds the lock. The campaign row is claimed for the duration of the batch, so a worker sleeping through a minute is a worker keeping every other replica off that campaign for a minute while doing nothing.

It does not survive a restart. A process killed mid-sleep loses its knowledge of when it was allowed to resume, and the replacement starts by sending immediately — precisely at the moment a deployment is rolling, which is when several replicas are starting at once.

It does not compose across replicas. Two workers each sleeping their own way through their own idea of the rate produce twice the rate, and neither is wrong about its own arithmetic.

A timestamp on the row has none of those properties. It is durable, it is shared, and the claim query reads it, so a campaign that has used its allowance is simply not claimed until the moment arrives. The pacing then holds however many replicas are running, including zero.

`SKIP LOCKED` at both levels is what makes concurrency safe rather than merely fast. Without it on recipients, two replicas working one campaign would read the same pending rows and send the same person the same message twice — the one failure a broadcast must never have, because there is no way to take it back.

Consequences:
Precision is bounded by the poll interval: a campaign sends at or slightly under its configured rate, never above it. Under is the right direction to err.

The worker holds no campaign state at all, so scaling `WORKER_KINDS=campaign` across replicas needs no coordination beyond what PostgreSQL already provides.

The rate is per campaign rather than per number. Two campaigns running at once on the same number can therefore exceed either one's rate. That is recorded as a limit rather than solved: a per-number budget needs a shared counter, and the workspace that runs two simultaneous broadcasts on one number has made a decision this system can surface but should not silently override.

## ADR-027 — Usage Is Metered in the Transaction That Consumed It

Date:
2026-08-23

Status:
Accepted

Decision:
Record usage as append-only rows in `usage_events`, staged through the same `AsyncSession` — and therefore the same transaction — as the work being measured. No worker, no queue, no second connection, no `updated_at`. The unit of each meter is a property of its event type rather than an argument a caller passes, and exactly-once comes from the idempotency keys each metered path already has.

Context:
Usage is the input to billing and to plan limits, so two failures matter more than throughput: charging for work that never happened, and under-counting work that did. Every metered path already runs inside a transaction — the webhook's, the agent worker's, the campaign worker's — and each of those transactions can roll back after the point where the meter would fire.

The alternatives were a fire-and-forget write on its own connection, a Redis counter flushed periodically, or an event stream consumed by an aggregation worker. All three decouple the meter from the work.

Reason:
Decoupling is exactly what must not happen here. A usage row written on its own connection survives the rollback of the turn it measured: the customer never got a reply, and the bill says they did. A Redis counter loses whatever was in it when the process dies, which is under-counting with no record that it happened. An event stream has both properties and adds a component that has to be running for the bill to be right.

Sharing the caller's transaction makes the invariant structural rather than procedural: the metered work and its meter are the same commit. A rolled-back agent turn is not billed because the row went with it, and a message that committed is always counted because the row could not have been left behind.

The cost is that a metering bug can fail a request that would otherwise have succeeded. That is the right direction to fail. Staging performs no I/O — `session.add` is in-memory — so the realistic failure is a constraint violation at flush, which means the row was wrong and the alternative was a wrong bill.

Aggregation is a `GROUP BY` over an indexed range, not a maintained counter. Counters drift, and a drifted counter cannot be recomputed from anything; a sum over rows can be re-run for any window, which is what makes a disputed invoice answerable months later. When aggregation becomes the bottleneck, rollups are added *beside* the rows rather than instead of them.

Consequences:
`usage_events` becomes the largest table in the schema. Its indexes are chosen for the three queries that exist — one workspace over a window, one meter over a window, and the platform total — and the row is deliberately narrow.

There is no `updated_at`, because nothing updates a row. A correction is a new row, which is what keeps last month's figure reproducible after the fact.

Deduplication is not attempted here. Every metered path has an idempotency key upstream — the WhatsApp event id, the message row, the media row, `UNIQUE(campaign_id, contact_id)` — so a retry that skips the work also skips the meter. A retry that genuinely re-does the work is genuinely counted, because it genuinely consumed something.

Retention is not solved. Nothing sweeps old rows, and nothing should until a billing period is closed and the figures for it are stored somewhere a sweep cannot change. That belongs with Phase 13.

## ADR-028 — Analytics Are Derived From the Domain, Except What It Forgets

Date:
2026-08-23

Status:
Accepted

Decision:
Compute tenant analytics from the domain tables that already hold the facts — `messages`, `conversations`, `leads`, `lead_activities`, `message_sentiments`, `campaign_recipients` — and record analytics events only for occurrences that leave no other trace. Today that is exactly one thing: a handoff, in `analytics_events`, with the source that decided it.

Context:
The product specification lists a dozen analytics events: `message_received`, `message_sent`, `conversation_created`, `lead_created`, `lead_qualified`, `handoff`, `follow_up_sent`, `agent_response`, `customer_angry`, `campaign_sent`, `campaign_delivered`. The obvious reading is a table with a row per occurrence, written alongside the domain write.

Every one of those except the handoff is already a timestamped, tenant-scoped row. A message received is a row in `messages`. A lead qualified is a row in `lead_activities`. An angry customer is a row in `message_sentiments`, carrying the label, the score and whether it escalated. A campaign delivered is a recipient row joined to its message's status.

Reason:
A second copy of a fact is a second thing to keep true. Two writes in one transaction can still diverge — one path updated and the other not, a backfill applied to one shape, a bug fixed in one query — and when they diverge there is no way to tell which number is right, because both were derived from the same event and only one was wrong. Every count in this system would then have two possible answers.

Deriving is also *retroactive*, and that matters more than it sounds. A metric defined next month can be computed for last month, because the rows it reads have been there all along. An event stream can only answer questions somebody thought to emit an event for.

The objection to deriving is cost: aggregating raw rows is slower than reading a counter. That is true and not yet relevant. These are indexed range scans over one workspace's rows for a bounded window, and when they stop being fast enough the answer is a rollup built *from* the rows — which is only possible because the rows exist.

The handoff is the exception that proves the rule. `conversations.mode` is a current state, not a history: it cannot say when a conversation moved, how many times, or who decided. And the three causes — an agent giving up, a classifier judging a customer angry, a colleague taking over — are indistinguishable afterwards, while being the most important distinction on the dashboard. A business whose agents hand over half their conversations has a different problem from one whose staff take them over by hand.

Consequences:
`analytics_events` starts with two event types and will grow slowly, by the same test each time: does anything else record this? A member added to mirror a count that `messages` already answers is a bug, not a feature.

Analytics reads are a handful of grouped queries rather than one scan of an event table. They are written in the repository layer like every other query, and they are tenant-scoped by the same mechanism.

Metrics have to be *defined*, not merely counted, and the definitions live with the queries: average response time means the first business reply to a customer message that started a burst; AI resolution rate means conversations created in the window that were never handed to a person. Both are stated in the code and in `docs/ANALYTICS.md`, because a number whose definition is unwritten is a number two people will read differently.

`usage_events` remains a separate table with the opposite policy (ADR-027), and the difference is deliberate. Usage is billing input: it must be reproducible exactly as it was recorded, even after the domain rows it describes are edited or deleted. Analytics is reporting: it should reflect what the data says now.

## ADR-029 — Plan Limits Are Data With a Closed Vocabulary, and Absent Means Unlimited

Date:
2026-08-23

Status:
Accepted

Decision:
Store a plan's limits as JSONB on the `plans` row, keyed by a closed vocabulary (`LimitKey`), with an absent key meaning *unlimited*. Give every workspace at most one subscription, enforced by a unique index. Where a workspace has no subscription, entitle it to a configured default plan; where that plan is missing too, do not enforce limits at all and log it.

Context:
Plan limits appear in three shapes across the specification — a marketing table, a check before an action, and a figure on a settings page — and the requirement is explicit that they must not be hardcoded. The obvious implementations are a column per limit, a `plan_limits` child table, or a JSON document.

Reason:
A column per limit is the wrong unit of change. The set of things worth limiting grows with the product — documents arrived with the knowledge base, campaign messages with broadcasts — and a schema migration per pricing idea is a tax on exactly the experiments a SaaS needs to run. A child table avoids the migrations but buys a join and a second thing to keep referentially tidy for what is, in practice, a dictionary of at most a dozen small integers read as a unit.

JSONB carries the obvious risk that a typo becomes a silently missing limit. `LimitKey` is what removes it: keys are validated against the enum at the service boundary, a limit is only ever read through `Plan.limit_for`, and nothing outside the entitlement service reads the dictionary at all. A key nobody recognises therefore cannot grant an allowance; it simply is not a limit.

Absent-means-unlimited is the load-bearing convention, and the alternatives are all worse. A magic sentinel (`-1`, `999999`) is a number somebody eventually compares, sums or displays. A nullable column per limit is the column-per-limit problem with extra steps. And "unlimited" is not an edge case here — it is the definition of the Enterprise plan, so the encoding for it should be the simplest thing in the file. A malformed value is read as unlimited for the same reason: a plan edited badly must not lock a paying customer out of their own product, and zero is never what a broken row was trying to say.

One subscription per workspace is a unique index rather than a service rule because two subscriptions give two answers to "what am I allowed to do" and there is no correct way to choose between them. A workspace on bespoke terms gets its own plan row, not an override on its subscription, so there is exactly one place that answers the question.

The fallback matters more than it looks. Every workspace that existed before this phase has no subscription, and a limit check that refused them would take a working product away from paying customers on deployment day. Falling back to the configured default plan keeps limits meaningful for them. If that plan is missing as well — a fresh database, a mistyped code — limits are not enforced and a warning is logged, because a catalogue row failing to exist should not be able to take a deployment offline.

Consequences:
Adding a limit is a new `LimitKey` member, a branch in the entitlement service saying how to count it, and an edit to the plans that use it. No migration.

Limits cannot be queried in SQL as conveniently as columns — "which plans allow more than 10 agents" is a JSONB expression rather than a comparison. That query is a platform reporting question about a handful of rows, and it is not on any hot path.

Because limits are data, a plan edited in the database changes what a workspace may do immediately, with no deploy. That is the point, and it is also the risk: there is no approval workflow around a plan edit, which is acceptable while only platform staff can reach the rows, and becomes a real requirement the moment plans are editable through an API.

## ADR-030 — Limits Are Enforced Where Somebody Chooses, Never on the Inbound Path

Date:
2026-08-23

Status:
Accepted

Decision:
Enforce plan limits as a route dependency on the actions that *create* something a plan counts — an agent, a number, a colleague, a document — and inside the service for the one action whose cost depends on its size, scheduling a campaign. Check the AI allowance in the agent worker and stop quietly when it is gone. Enforce nothing on the inbound webhook path, on any read, or on a message a person sends by hand.

Context:
Once limits exist, the tempting rule is "check everywhere something is consumed". Usage is metered at nine places (ADR-027), and each is a candidate for a check. But a limit is a refusal, and a refusal has a victim: the question is always *who* is stopped, and whether they are the person with the billing problem.

Reason:
Three groups, and they need three different answers.

**Somebody in the workspace choosing to add something.** Creating an agent, connecting a number, inviting a colleague, uploading a document. The person acting is the person who can fix it, the refusal is immediate and comprehensible, and nothing is half-done. These get a hard 402. The check is a dependency in the route signature rather than a call inside the handler, exactly like the role guard: a check written in a body is a check the next handler forgets, and a declared one cannot be skipped without deleting it.

**A customer writing to the business.** The inbound webhook carries no limit check at all, and that is the most important line in this record. The words belong to a customer who owes us nothing; refusing them would lose a message a business needed. Worse, refusing means a non-2xx to Meta, which retries and eventually disables the subscription — so a billing problem would become a permanently broken integration. Inbound messages are metered and counted against the allowance; they are never rejected because of it.

**Work a worker was already asked to do.** An agent job whose workspace is out of AI requests returns without composing a reply, and does not raise. Raising would dead-letter the job, which loses the customer's turn permanently for a problem that will be fixed by a card being updated. The message is stored, the conversation is waiting for a person, and a warning is logged. Silence from the agent is the honest outcome of an exhausted allowance; a lost message is not.

Campaigns sit between the first and the third and are checked for the whole audience at once, at scheduling, in the service. The limit depends on how many people it will reach, so no static route guard can express it — and checking per recipient in the worker would refuse a broadcast halfway, leaving a workspace having written to some of its customers and not others. That is worse than refusing it outright.

Reads are never refused, including reads of usage and of the entitlements themselves. Locking somebody out of their own data over a bill is not a limit; it is a hostage, and it removes the very screens that explain the charge.

Consequences:
A workspace can exceed a period limit, and by design: the inbound messages that push it over are never refused, and a person's own reply is never blocked. The overage is visible in usage and is the platform's to price or to chase, which is a commercial decision rather than an engineering one.

A workspace that downgrades keeps every resource it already has. Its limits stop it adding more; nothing deletes an agent or disconnects a number, because a plan change is not a reason to destroy somebody's work.

The dependency guards are static, one per limit key, so a route that creates something new must declare the right one. Nothing detects a route that forgets — the same gap the role guards have — and `tests/integration/test_plan_enforcement.py` is where each is pinned.

## ADR-031 — An Invoice Is a Record, and the Provider Boundary Is One Method

Date:
2026-08-23

Status:
Accepted

Decision:
Store issued invoices with their amounts **copied**, never joined for, and never edit one after it is issued — a mistake is voided, not corrected. Record every payment attempt as its own row. Reduce the payment provider interface to a single operation, `charge`, and ship a `ManualProvider` that records what a human collected rather than pretending to collect anything.

Context:
Two designs were available for invoicing. One computes a bill on demand from the plan, the subscription and the usage rows — no invoice table, no duplication, always consistent with configuration. The other writes the figures down at the end of a period and never touches them again.

For the provider, the pull is the opposite: processors have large APIs (customers, payment methods, intents, captures, webhooks, disputes), and adopting their vocabulary is the fastest way to get billing working.

Reason:
Computing a bill on demand fails the only question anybody asks about an invoice, which is "why was I charged this in March". A figure derived from today's configuration cannot answer it: the plan may have been repriced, the workspace may have changed plans, the limits may have moved. Worse, the answer would silently *change* — a customer looking at the same invoice twice would see two numbers, and the second one would be indefensible. So amounts and the plan code are copied onto the row at issue time, and a test asserts that repricing the plan afterwards leaves the invoice alone.

Never editing follows from the same place. The customer has seen it. A bill that quietly changes is worse than one visibly withdrawn, so a mistake is voided and reissued, and a paid invoice cannot be voided at all — that is a refund, a different operation and a different conversation.

Payments are rows rather than a status on the invoice because a failed attempt is not forgotten when a later one succeeds. The history is precisely what a dispute, a chargeback and an angry email turn on, and a status field keeps only the last thing that happened.

On the provider: the moment a service knows what a payment intent is, the system belongs to that processor. So the interface is one method that takes an amount, a currency, an idempotency key and a description, and returns an outcome. Subscriptions, plans, periods and entitlements stay Wasla's, because they are what the product *means* and every processor models them slightly differently. A decline is an outcome rather than an exception, since it is an ordinary answer that produces a row and a message for the customer; only an unreachable provider raises.

`ManualProvider` is not a stub. A great deal of business-to-business SaaS is invoiced and paid by bank transfer weeks later, and this models that honestly: `charge` returns `PENDING`, and only a person who has seen the money marks the invoice paid. A provider that reported success would put a paid invoice in front of a finance team that has not paid, which is worse than no billing at all — and it is the same reason the platform overview still shows no revenue figures it cannot substantiate.

Consequences:
Usage lines on an invoice carry a quantity and **no amount**. Nothing stores a per-unit overage price, and inventing one would put a number on a bill that no pricing decision stands behind. When overage pricing exists, those lines gain amounts and nothing else changes.

`UNIQUE(tenant_id, period_start)` makes billing a period twice impossible rather than unlikely, which matters because the caller is a sweep that may run on two replicas. `UNIQUE(provider, provider_reference)` does the same for a processor's idempotency key.

Adding a real processor means writing one class and choosing it in configuration. What it cannot do is change the meaning of a subscription, because it is never asked about one.

Refunds, credits, proration and tax are all absent, and each is absent for the same reason as the rest of this record: they are decisions about money that nobody has made yet, and a system that guesses at them produces numbers a customer is asked to pay.

## ADR-032 — Rate Limits Fail Open, and Never Touch the Webhook

Date:
2026-08-23

Status:
Accepted

Decision:
Limit requests with a fixed window counted in Redis, applied as router-level dependencies. Count authentication by client address and everything a workspace does by workspace. **Allow the request when Redis is unavailable**, and apply **no limit at all** to the WhatsApp webhook.

Context:
The product has three kinds of caller with genuinely different risks: somebody trying passwords, a signed-in workspace making ordinary requests, and Meta delivering webhooks. A single limiter over all of them is either too loose to stop the first or tight enough to break the third.

Reason:
**The webhook is the important one.** Meta retries anything that is not a 2xx and eventually disables a subscription that keeps failing. A 429 there does not shed load — it loses a customer's message, and if the condition persists it removes the integration entirely. So the webhook routers carry no limiter, and a test asserts that twenty consecutive deliveries all get the same answer. The webhook is protected instead by the things that actually bound its cost: signature verification, idempotency on the event id, and doing no inference on the request path.

**Failing open is the same argument in a different place.** A limiter that refuses when Redis is down converts a cache outage into a total outage of a product whose critical path — storing an inbound message — does not need Redis at all. The exception is caught inside the limiter, so no caller has to remember.

**Authentication counts by address** because the caller has no identity yet; that is what they are trying to establish. It is the weakest identity in this system and it is still the right one, because the traffic being stopped is a script and a script has an address. It limits attempts rather than authorising anything, so trusting `X-Forwarded-For` here is a bounded risk rather than a hole.

**Workspace traffic counts by workspace, not by user.** The limit protects shared platform resources, and a workspace with fifty colleagues legitimately generates fifty times the load of one with a single person. Counting per user would let a large customer exhaust the platform while every individual stayed politely under their own limit.

A fixed window rather than a sliding one or a token bucket: both alternatives smooth bursts better and both need a sorted set per caller or a Lua script to stay atomic. A fixed window is `INCR` plus `EXPIRE`, is obviously correct under concurrency, and its worst case — twice the limit across a boundary — is not a failure mode that matters for logins or dashboard traffic.

Consequences:
Limits are attached to routers rather than routes, so `app/api/v1/__init__.py` is the one place that answers "what is limited". A router must therefore be uniformly scoped: mixing workspace routes and platform routes on one router breaks under a workspace-scoped guard, which is exactly what happened to the invoice routes and is why recording a payment and voiding a bill moved to `/platform/invoices/*` — where the authority they need was always visible in the path anyway.

A refusal carries `Retry-After`, because a client told to back off without being told for how long retries immediately. `WaslaError` grew an optional `headers` for it.

Limiting is off in the test suite by default. A limiter counting across a file makes every test in it order-dependent, and the eleventh login failing for a reason the test never mentions is a debugging session nobody should have to have. It has its own tests, which switch it on.

Platform administration is unlimited: it is a handful of staff, and a limit there would first bite during an incident, which is when it is least welcome.

## ADR-033 — The Audit Trail Copies What Was True, and the Platform Is Not Exempt

Date:
2026-08-23

Status:
Accepted

Decision:
Record deliberate acts in an append-only `audit_logs` table, staged in the same transaction as the act. Copy the actor's and target's labels onto the row rather than joining for them. Make `tenant_id` nullable so a platform action is recorded the same way a workspace one is, and record a platform action *against* a workspace in that workspace's own trail. Offer no update or delete path anywhere.

Context:
An audit log is read when somebody is asking a hostile question: who disconnected that number, who let this person in, who marked that invoice paid. The specification requires that platform actions are always logged and that the platform owner cannot bypass it (claude.md §8).

The tempting implementation is a normalised one: foreign keys to the actor and the target, joined at read time, with a generic `entity_type`/`entity_id` pair.

Reason:
Joining fails at exactly the moment the log matters. The interesting entries are about accounts that have since been deleted, workspaces that have been closed and leads that were merged away — a join produces a blank column for precisely the row somebody is asking about, and `actor_id 8f3c… did something to 91ab…` answers nothing. So the email and a human label are copied at write time, and `actor_id` is `SET NULL` rather than `CASCADE`: deleting an account must not erase what that account did, which is exactly what somebody would do if it worked.

Staging in the caller's transaction is the same argument the usage recorder makes (ADR-027), with the sign flipped. There, an over-count is the danger; here it is a *claim*: an entry that survives the rollback of the thing it describes says somebody did something they did not do, which is worse than no log because it is believed. And nothing swallows an exception on the way in — if we cannot record who disconnected the number, we do not disconnect it.

A closed `AuditAction` vocabulary rather than free text, because an audit log is read by filtering. Free-text actions become a dozen spellings of one event and a search that silently misses half of them. The vocabulary is deliberately narrow: only acts somebody could be asked about later. Reads are not audited — that would bury the entries that matter under a million that do not, and it is the wrong tool for that question anyway.

A platform action taken against a workspace is written to *that workspace's* trail, attributed to the staff member. The customer is entitled to see who marked their invoice paid; hiding it in a platform-only log would make the trail a tool for the platform's convenience rather than a record.

Consequences:
There is no route, repository method or service call that edits or deletes an entry. Handing somebody the ability to rewrite the record of what they did defeats the point, so the capability does not exist to be misused.

`audit_logs` grows without bound and nothing prunes it. That is correct for now: retention is a legal question rather than a storage one, and deleting audit history to save disk is the decision most likely to be regretted.

This is not an analytics event. `analytics_events` counts things for a dashboard and is derived from the domain where possible (ADR-028); this records deliberate acts by people, is never derived, and is kept after the thing it describes is gone.

The guard asserting every tenant-scoped table has a tenant index was refined here rather than satisfied. It demanded an index *named* `ix_<table>_tenant_id`; it now demands an index whose first column is `tenant_id`, which is the property that actually makes a workspace's rows findable — `audit_logs` leads with `(tenant_id, occurred_at)`, and adding a redundant bare index alongside it would cost every write for nothing.

## ADR-034 — Per-Workspace Credentials, Encrypted and Bound to Their Workspace

Date:
2026-08-23

Status:
Accepted (supersedes ADR-009)

Decision:
Store a workspace's own Meta token on the account row, encrypted with AES-256-GCM under a key ring, with the workspace id as additional authenticated data. Resolve the token per send: a workspace that supplied one sends as itself, one that did not sends through the platform credential. Refuse to store a credential at all when no encryption key is configured, and never fall back to the platform token when a stored credential cannot be read.

Context:
ADR-009 refused this column outright — a plaintext token puts a live, customer-visible sending capability into every backup, read replica and over-broad support query — and was explicit that lifting the ban required encryption at rest and key management first. This is that work. Until now every workspace sent through one platform Meta app, so no workspace had its own sender identity or its own rate limits.

Reason:
**GCM rather than an unauthenticated mode**, because the threat is not only reading the column but writing to it. Authenticated encryption makes a tampered ciphertext fail rather than decrypt into attacker-chosen bytes that are then used as a bearer token against Meta.

**The workspace is authenticated data.** Once a column of tokens exists, the obvious attack is not breaking the cipher — it is copying one row's ciphertext into another row. Binding the tenant id into the encryption makes those bytes useless anywhere but where they were written, and costs one string.

**A key ring rather than a key.** Rotation is the half of "encryption at rest" that gets deferred and then cannot be added, because there is nowhere to record which key encrypted what. The envelope names its key by digest — not by position, so reordering configuration cannot orphan every ciphertext — and `needs_rotation` exists so a sweep can find the stragglers even though nothing sweeps yet.

**No key configured is a supported state, storing plaintext is not.** A deployment without a key connects numbers and sends through the platform token exactly as before; an attempt to store a workspace credential is refused with an explanation. "Store it in the clear for now" is precisely how a plaintext token column comes to exist, and ADR-009 spent thirteen phases refusing it.

**An unreadable credential does not fall back.** Sending as the platform when a workspace asked to send as itself is a different act with a different sender identity, and doing it silently because a key was rotated badly is the kind of failure nobody notices until a customer does. The send fails loudly and a person re-enters the token.

Consequences:
The plaintext exists only inside a single call: it arrives in a request, is encrypted, and is discarded; it is decrypted at the moment a send needs it. No response model contains it — a caller can learn only *whether* a number has its own credential — and `ResolvedCredential.__repr__` hides it so a traceback or a debugger cannot print one.

`cryptography` is now a declared dependency rather than one that happened to be installed. An undeclared import is a deployment that works until whatever pulled it in is removed.

The guard from ADR-009 survives the change rather than being deleted with it. It asserted that no column looked like a credential; it now asserts that the only column which does is the encrypted one, so a plaintext `access_token` cannot be added later without a test failing.

Key management stops at the process boundary: keys come from configuration, which means they are in the environment of every API and worker container. That is a real limit — a KMS or a secret manager would be better — and it is the same limit `JWT_SECRET` already has, so it is not a new class of exposure.

Rotation is possible but not automated. Prepending a key makes new credentials use it; old ones keep working until somebody rewrites them, and nothing does that yet.

---

## ADR-035 — A Release Is a Digest, and CI Is the Gate Rather Than a Second Opinion

Date:
2026-08-23

Status:
Accepted

Decision:
Publish every commit on `main` to GitHub Container Registry as an image tagged `sha-<commit>`, triggered by the CI workflow *concluding successfully* rather than by the push itself. Deploy by digest, never by tag. Scan the published image after the push, not before it. Build the commit CI verified, not the branch head.

Context:
Phase 15 is the first time this project ships anything anywhere. Everything before it ran on a developer's machine or in a CI runner that threw itself away afterwards. The decisions here are cheap now and expensive to reverse once a deployment exists that people depend on.

Reason:
**`workflow_run` rather than a duplicated test job.** "Do not deploy if tests fail" can be expressed as a dependency or as a copy of the test suite inside the deploy workflow. The copy drifts: someone adds a check to CI and not to deploy, and the release path is quietly weaker than the pull-request path. Waiting on the CI workflow's conclusion means there is exactly one definition of "passing".

**The commit CI verified, not the branch head.** Between CI finishing and the publish job starting, `main` can move. Checking out `main` would build a commit no test ever saw while reporting the green tick of the one that was tested. `workflow_run.head_sha` is the commit that was actually verified.

**A digest, not a tag.** `latest` and `main` are conveniences for a human reading a registry listing. A digest names exactly one set of bytes and cannot be moved, so "roll back to what was running yesterday" is an exact instruction rather than a hope that nobody re-pushed the tag. This is also what makes the scan meaningful: the thing scanned and the thing deployed are provably the same image.

**Scan after the push, not before.** Blocking the push on a scan sounds stricter and is worse. A critical CVE published against the base image would then mean nothing can be published *at all* — including the commit that fixes it. Publishing first and failing the job second leaves the image available (for a rollback, for inspection) while making the finding visible and stopping the deploy job that depends on it. The pull-request scan in the security workflow is the one that catches this earlier, and it deliberately ignores unfixed findings so that a gate nobody can pass does not become a gate people learn to bypass.

**A missing deployment target fails the job.** A workflow that "succeeds" without touching a server is worse than one that fails, because a green tick is read as "it shipped". With no `DEPLOY_HOST` configured the job exits non-zero and names what is missing.

**Migrations are a step, not a container's startup.** `RUN_MIGRATIONS` already exists so a release applies them once instead of racing across replicas; the deploy job runs `migrate` as its own command and only then starts the new version. Rolling *back* deliberately does not run it — that is in the runbook, because `alembic downgrade` over live data drops columns.

Consequences:
The registry is GitHub's, and the credential is the workflow's own token. No registry secret exists to leak or rotate. Moving to another registry is a change to two `env` values and a login step.

Every image carries OCI labels naming its commit, version and build time, and the revision is also an environment variable inside the container — so `docker inspect` answers "what is running" without the pipeline's help, and so can a log line.

The deploy job is written and has never run against a real host. It is gated on secrets that do not exist yet, so it fails rather than pretending; what it does is documented in `docs/DEPLOYMENT.md` and what to do when it goes wrong is in `docs/RUNBOOK.md`. Both say plainly that no production deployment exists.

The workflows themselves are now under test (`tests/unit/test_delivery_pipeline.py`). YAML is the one part of this repository nothing else checks — it is not imported and not typed — and the failure mode is a broken release rather than a red build. The tests assert rules rather than contents, so renaming a step does not break them.

**TLS is documented and not shipped.** A certificate is issued to a domain this repository does not know. The nginx configuration contains the HTTP listener, the ACME challenge path served *before* the redirect (a redirect to a certificate that does not exist yet cannot be verified — that deadlock is the usual first-issuance failure), and a complete but commented TLS server block. A self-signed certificate shipped here would be worse than none: it would look like TLS while failing every client that checks.

---

## ADR-036 — Revocation Is a Version on the User, Checked on a Row Already Loaded

Date:
2026-08-23

Status:
Accepted

Decision:
Add `users.token_version`, an integer stamped into every access and refresh token as a `ver` claim and compared against the row on use. Raising it by one ends every session that person holds. Bump it when an account is disabled, when it is re-enabled, when the person revokes their sessions, and when they change their password. Do **not** introduce a session table.

Context:
Session revocation did not exist. `users.is_active` was checked on every request by `get_current_user`, but the only write to it anywhere in the application was `is_active=True` in `UserRepository.create` — so the check guarded a column no code path could change. There was no member-removal API, no password reset, and no password change. Refresh tokens live fourteen days.

Rotation was already in place and does not help: it spends the token that is *presented*, which is the victim's, never the thief's. A stolen refresh token could therefore be exchanged indefinitely, and the victim's own activity would not disturb it.

That left exactly one lever: rotating `JWT_SECRET`. It works, and it signs out every user of every tenant at once. That is an outage, not a revocation, and `docs/RUNBOOK.md` already said so.

Reason:
**The check is free, which is what makes it immediate.** `get_current_user` already loads the user row on every request to check `is_active`. Comparing an integer on a row that is already in hand costs no additional query, so revocation does not have to wait out the access token's fifteen minutes — it takes effect on the next request. Had the lookup not already existed, the honest choice would have been to accept a bounded window rather than add a per-request query solely for revocation.

**Per-user, not per-session, and that is a real limitation.** Bumping the version signs out every device that person has. "Sign the stolen laptop out and leave the phone alone" is not expressible. Getting that needs a row per refresh token, which means a write on every rotation, a cleanup job for expired rows, and a new failure mode when that table is unavailable — capability built for a device-management surface this product does not have. The threat that actually exists is "a token leaked and I need it dead now", and the coarse lever closes it completely. If per-session revocation is ever needed, this column survives beside it as the "everything" lever rather than being replaced.

**Re-enabling bumps too, and this is the part that is easy to get wrong.** A token minted before a suspension is still signed and may still be inside its lifetime. If only `disable` bumped, restoring the account would hand that token its authority back — so a disable/enable cycle would resurrect precisely the credentials the disable existed to kill. Somebody returning from suspension signs in again.

**Authority follows the object.** An account is a global identity: one person reaches every workspace they belong to through it. Disabling one is therefore a platform action, because a tenant administrator able to do it could evict somebody from workspaces that administrator has nothing to do with. What a person does to their own account — revoke my sessions, change my password — needs no administrator at all. Removing a person from *one* workspace is a different operation against a different object, and it is still missing.

**A token with no version is refused.** Tokens minted before the column existed carry no `ver` claim, so the comparison fails and they stop working. Every session open at deploy time therefore ends and everybody signs in once. That is the correct direction to fail: treating an unversioned token as current would leave exactly the tokens this mechanism exists to revoke permanently exempt from it. The migration says so in its docstring.

Consequences:
Revocation is one `UPDATE`. `POST /auth/logout-all` and `POST /auth/password` are self-service; `POST /platform/users/{id}/disable` and `/enable` are platform-authorized and audited with the resulting version in the entry, so a revocation is provable afterwards. The version is a counter rather than a secret — it discloses nothing about any token — which is why it is safe in an audit entry and in a response body.

The refresh denylist in Redis stays. It handles the ordinary rotation case within a session; this column handles the case where somebody needs a whole estate gone. Neither replaces the other, and the denylist failing open on a Redis outage no longer means revocation is impossible, because this check reads PostgreSQL.

One deploy-time cost, stated plainly: applying migration `0021` signs out every existing session.

**Password reset remains absent, and is deferred rather than faked** — see `docs/SECURITY.md`. A reset serves somebody who cannot sign in, so its token has to reach an address they control, and this repository has no email delivery of any kind. The invitation flow returns its token through the API because an administrator is already trusted to hold it; doing the same for a reset would let anybody request a token for any address and read it out of the response, which is account takeover with extra steps. A password *change* is shipped instead, because the current password is proof enough and needs nobody's help to deliver.

## ADR-037 — A Number Is Claimed by Proving Control of It, Not by Naming It

Date:
2026-08-23

Status:
Accepted

Decision:
Require a Meta access token on `POST /whatsapp/accounts` and verify it against the Graph API for the `phone_number_id` being claimed before writing anything. Take the owning business account, the display number and the verified name from Meta's answer rather than from the request. Never accept the platform credential as proof. Change the platform-wide uniqueness of `phone_number_id` from a `UNIQUE` constraint to a partial unique index over live claims, and add a `release` operation that gives a number up without deleting its history.

Context:
`phone_number_id` was unique platform-wide, and that uniqueness was the only thing standing between a workspace and somebody else's number. The connect endpoint validated shape and role and wrote the row.

A unique constraint answers "has anybody claimed this?" It does not answer "may *you* claim it?", and those are different questions. The identifier is not secret: it appears in every webhook payload, in Meta's dashboard, and in support threads. A workspace that knew a competitor's `phone_number_id` could claim it first, and from that moment every inbound message for that number resolved to the attacker's tenant — conversations, contacts, leads, the lot. That is the product's isolation boundary defeated by typing a published number, and it was reachable by any workspace administrator through ordinary use. It is the finding recorded as W-02 / M-01.

The `waba_id` on the request was worse than useless: it was stored and then used to read the account's message templates from Meta, so a workspace could name a business account it had nothing to do with and have the *platform* credential fetch that account's template list.

Reason:
**The credential is the proof, because nothing else is.** A Meta access token that can read a phone number node is a token the owning business issued; no other party can read it. So the check is: read `GET /{phone_number_id}` with the caller's token, and require the node that comes back to be the node that was asked for. Everything else — a challenge code sent to the number, a DNS record, a support ticket — is either something Meta does not offer or something that costs a person a day.

**The platform token can never be the proof, and removing that path was the point.** It can read every number the platform is connected to, so a claim verified with it would succeed for every workspace and prove nothing about any of them. The connect service is therefore built with a verifier that holds no credential of its own and has no access to settings; the bypass is closed structurally rather than by a condition somebody could invert later.

**Nothing user-supplied survives as an identifier.** The business account, display number and verified name are overwritten with Meta's answer. A supplied `waba_id` is treated as an assertion to check — a mismatch is a refusal, not a correction, because a mismatch means the person connecting believes something untrue about where the number sits.

**Every failure is the same failure.** A wrong id, a revoked token, a Graph outage, a malformed reply and a timeout all raise one error with one message. Distinguishing them would turn the endpoint into an oracle for mapping which numbers exist and which credentials reach them. Meta's own error text is logged with its numeric code and never returned: provider error strings quote the request back, and this request carries a live credential.

**A verification that did not complete did not succeed.** The timeout case is the one it would be most tempting to answer optimistically, and answering it optimistically would make an outage at Meta into an open claim window.

**Proof and storage are separate questions with separate answers.** Verification needs the plaintext for the length of one call; storing it needs a configured encryption key (ADR-034). A deployment without a key still connects numbers — proof happens, the plaintext is discarded, and sending falls back to the platform credential as before. Refusing to store a secret we do not need to keep is not a reason to refuse the claim.

**Uniqueness became a partial index so that a number can move.** A plain `UNIQUE(phone_number_id)` forces a choice between never letting a number change hands and deleting the row — which cascades to every conversation and message the workspace ever had on it. Neither is acceptable. `released_at IS NULL` in the index predicate means a released row keeps its history while no longer occupying the number, and the same column takes it out of inbound resolution, out of `is_active`, and out of the plan's number count.

**Releasing is not reversible from inside.** Taking a number back means proving control of it again, at the bar anybody else has to clear. Otherwise "release" becomes a way to hold a number in reserve without holding it.

**The read check stays, and the index is the guarantee.** Two claims arriving together both see the number free, both insert, and one loses at flush. That loss is translated to the same 409 the read produces, on the same index, so the racing callers get one success and one conflict in either order — rather than a 500 for a situation that is neither internal nor an error.

Consequences:
Connecting a number now requires a workspace access token with permission to read it, and the API contract changed: `access_token` is required, `waba_id` is optional and checked, `display_phone_number` is no longer accepted at all. `ownership_verified_at` and `verified_name` are recorded on the row and returned by the API.

Rows claimed before this existed have a null `ownership_verified_at`. They are left alone rather than back-dated, because that null is exactly the list an operator needs in order to re-verify them, and inventing a timestamp would erase it. They are not refused at send time: breaking every existing deployment's traffic to close a claim-time hole would be a worse outage than the hole.

A deployment whose verifier cannot be constructed answers 503 to a connect rather than accepting an unproven claim.

## ADR-038 — Membership Revocation Is a Status, Enforced Where the Membership Is Loaded

Date:
2026-08-23

Status:
Accepted

Decision:
Add `memberships.status` with `revoked_at` and `revoked_by_id`. Filter every membership read to active rows by default, with two explicitly named exceptions for administration. Enforce revocation in `get_active_workspace`, which every workspace-scoped route already resolves. Do not delete the row, and do not touch `users.token_version`.

Context:
A workspace could invite people and could not remove them. `memberships` had no status column and there was no members router at all. Since ADR-036 platform staff could disable a whole *account* and a person could end their own sessions, but a workspace owner had no way to withdraw one colleague's access to one workspace — the ordinary case, and the one that comes up the day somebody leaves.

Reason:
**A status, not a delete.** Deleting the row works and takes three things with it: who removed whom and when, the difference between a re-invitation and a first invitation, and any way back from a mistake. A revoked membership is kept and ignored.

**Not a token bump.** Raising `token_version` would end every session that person holds — including the ones for other workspaces they belong to, and their own account. Being removed from one company is not a reason to be signed out of another. The status is per-membership, so the blast radius matches the act.

**One enforcement point, and it was already there.** `get_active_workspace` re-reads the membership on every request rather than trusting the token, so filtering that read to active rows makes revocation take effect on the next request with no new query, no token operation and nothing to expire. The dependency graph was walked mechanically to confirm that every workspace-scoped route resolves it; the test that proves it walks the graph too, so a route added later is covered without anybody remembering.

**The default read hides revoked rows; the exceptions are named.** `get_for_user` and `list_members` are the access decisions and see only active rows. `get_any_for_user` and `list_members(include_revoked=True)` exist for administration and readmission and are named so they cannot be reached for by accident.

**The rules are about not stranding a workspace.** Leaving needs no permission — a member may remove themselves. Removing somebody else needs owner or admin, or the role boundary is decorative. Only an owner may remove an owner, or an administrator promotes themselves by subtraction. The last active owner cannot be removed, by anybody including themselves: a workspace with no owner has nobody who can invite one, it is not recoverable from inside, and the person who did it usually did not mean to.

**Readmission reuses the row.** `UNIQUE(user_id, tenant_id)` requires it, and a second grant would give authorization two rows to rank. Both the invitation path and the explicit reinstate endpoint reactivate the existing membership; the role on the new invitation wins, because whoever issued it decided what the person is coming back as.

**A revoked member does not occupy a seat.** The plan's team-member count reads active memberships. Counting revoked ones would make removal a one-way door: a workspace on a two-seat plan that removed a colleague could never hire a replacement, and the only fix would be paying for capacity nobody is using.

**The removal route is not behind the admin guard, deliberately.** A dependency is evaluated before the path parameter is bound, so it cannot tell "remove my colleague" from "leave". The role rules therefore live in the service, where the target is known, and the route carries only the workspace guard.

Consequences:
`GET /workspace/members`, `DELETE /workspace/members/{user_id}` and `POST /workspace/members/{user_id}/reinstate`. Removals and departures are separate audit actions, because "who threw them out" and "they walked" are different answers to the same question.

Revocation is immediate and scoped: the person keeps their account, their other workspaces and their sessions. What they lose is one workspace, at the next request.

## ADR-039 — A Replayed Refresh Token Tears Down the Whole Session Estate

Date:
2026-08-23

Status:
Accepted

Decision:
Spend a refresh token with a single atomic `SET NX` rather than a denylist read followed by a write. Losing that race *is* the detection: raise `users.token_version` with one `UPDATE ... RETURNING`, record a `refresh_token_reused` audit entry, commit that before raising, and return the ordinary credential failure.

Context:
Reuse was detected and the presented token refused — and nothing else happened. A thief who had refreshed once held an independent chain that the victim's own activity never disturbed, so the refusal punished whichever party arrived second, usually the victim. ADR-036 built the lever that kills a whole estate; it was simply not pulled here. Recorded as W-10.

Reason:
**Detection depends on atomicity, and the read-then-write version cannot detect the thing it exists for.** Two requests carrying the same token both read "unspent", both write, and both are issued a fresh pair. That interleaving is precisely what a stolen token used alongside the real one looks like. `SET NX` lets exactly one caller win no matter how the two requests interleave, and whether the key already existed is the answer.

**The response has to be heavy, because a light one leaves the thief holding a live chain.** Rotation spends only the copy that is presented. Raising the version invalidates every access and refresh token the account holds, so both parties are signed out; the real person signs in again with a password the thief does not have, and the thief has nothing. There is no way from inside the request to tell a leak from a client bug, and the cost of being wrong is one sign-in.

**The teardown commits before the refusal is raised.** The caller raises immediately afterwards and an exception rolls the request's transaction back, so a revocation staged the ordinary way would be undone by the very refusal that accompanies it — leaving an audit entry describing something that did not happen and an estate still live.

**The increment is a single statement.** `token_version += 1` in Python reads a value and writes it back, so simultaneous teardowns would collapse into one and could leave the account on a version an outstanding token still matches. `UPDATE ... RETURNING` makes concurrent replays compose.

**A version-stale token is not a replay.** It is a token that was valid and has since been invalidated wholesale — by a password change, a sign-out-everywhere, or an earlier teardown. Refusing is enough; bumping again would punish the holder of a merely old session for something already handled.

**Signature verification happens first.** An unsigned string never reaches the teardown, so this cannot be turned into a denial-of-service against any account whose id an attacker can guess.

**The refusal says nothing.** A caller replaying a token learns only that it did not work. Naming the teardown would tell a thief to move faster. Nothing here logs or records token material: the audit entry names the account and the new version, and the token that was replayed is identified nowhere, because an audit log is read by people and a log of credentials is a second copy of them.

Consequences:
Logging out and then refreshing with the same token is treated as a replay, because it is one by the same definition — the token is on the denylist. The account's other sessions end. That is the right answer for a client that is either confused or not the client.

`RefreshTokenStore.spend` is the refresh path's primitive; `revoke` remains for logout, where "it was already revoked" is not an error and there is nothing to detect. `is_revoked` stays as a read for callers that only want to know.

The audit entry is platform-level, with no tenant: an account is a global identity, and a leak is not one workspace's business.

## ADR-040 — A Degraded Dependency Degrades the Limit, It Does Not Remove It

Date:
2026-08-23

Status:
Accepted

Decision:
Split rate-limit policies by what they protect. A limit on shared capacity keeps failing open when Redis is unreachable. A limit in front of a credential falls back to a bounded process-local counter. Pin every outbound HTTP connection to an address that was validated, rather than validating a name and connecting to it. Rate-limit `POST /auth/logout` instead of authenticating it. Accept registration enumeration as a bounded, documented leak.

Context:
Four of the residual findings from the previous pass turned out to share one question — *what should happen when the control cannot be applied?* — and the honest answer differs by control, so they are recorded together.

**DNS rebinding was real, not theoretical.** `validate_outbound_url` resolved a host, refused private addresses, and then handed the *name* to httpx, which resolved it again when it opened the socket. Reproduced against this codebase with a resolver answering public once and loopback afterwards: the validator allowed the URL and the connection returned the body of a service on 127.0.0.1.

**The rate limiter failed open on every Redis failure** — connection refused, timeout and authentication failure alike, all measured. That included the two policies in front of `/auth/login`, which are the only anti-automation controls the product has.

**`/auth/logout` was unauthenticated and unlimited.** **Registration answers 409 for a taken address**, which is an enumeration oracle.

Reason:
**A name is not a destination, so the connection must be pinned.** Validating a hostname proves something about a lookup, not about a socket. `GuardedTransport` resolves once, judges every address the name answers with, and rewrites the request to an address literal — which anyio connects to directly. The decisive property is not that a rebind is refused but that **there is no second resolution to poison**, and that is what the regression test asserts: zero resolutions at the connection layer.

**Pinning the route must not weaken the identity check.** The `Host` header keeps the original authority and `sni_hostname` keeps the original server name, so the certificate is still verified against the host the caller asked for. A transport that connected to an IP and verified against that IP would have traded one hole for a larger one.

**Every outbound client is guarded, not only the one that needs it.** Only the WhatsApp media fetch uses a URL this application did not build. The others are guarded anyway so that "which of our clients can be aimed at the deployment network?" has the answer "none" rather than a list that goes stale the first time somebody adds an integration.

**Fail-open and fail-closed are both wrong answers to "Redis is down"; the right one depends on the control.** A workspace throughput limit protects shared capacity, and refusing a paying customer's colleagues in order to protect capacity that is not currently contended *is* the outage. A login limit protects a credential, and allowing it means unlimited password attempts for the duration. Failing closed on the credential path was considered and rejected twice over: it makes signing in impossible whenever the cache is down, and it is *attacker-triggerable* — anyone able to degrade Redis would convert that into a denial of service against authentication.

**So the credential policies count in-process instead.** It is not a distributed limit and does not pretend to be: with N API processes an attacker gets N budgets. What it does is turn "unlimited until somebody notices" into a small bounded number, and it can never cause an outage of its own because it refuses nothing the policy would not already refuse. The store is capacity-bounded and prunes expired windows before live ones, so it cannot become a memory-exhaustion primitive.

**Refresh-token spending stays fail-closed, and that asymmetry is the point.** Reuse detection *is* the atomic write, so when Redis cannot answer, whether a token has been spent is unknowable — and issuing a fresh pair on an unknown is precisely the case ADR-039 exists to catch. It raises, the request becomes a 5xx, and nothing is issued.

**Logout is limited rather than authenticated.** Requiring an access token would break it exactly when it is used: the access token has expired, which is why somebody is signing out. And it would add nothing against the adversary it appears to guard — somebody holding a victim's refresh token can exchange it for a live session, which is strictly worse than revoking it. What was actually missing is a budget, because the endpoint verifies a JWT signature for any caller.

**Registration enumeration is accepted, and merging the error messages was rejected as theatre.** The attacker chooses the workspace slug, so a unique slug makes a 409 mean "that address exists" whatever the wording says — while a merged message would leave a real person unable to tell which of their two fields was wrong. The only real fix is to stop creating the account synchronously and confirm through the address instead, which needs a delivery channel this deployment does not have (see ADR-036 on password reset, for the same reason). Security theatre that costs usability is worse than an honest bounded leak.

Consequences:
The exposure that remains on registration is bounded by the client-address limit, and since this ADR that bound survives a Redis outage too. It discloses account *existence* and nothing else — no tenant data, no identifiers — and a test pins the blast radius so it cannot silently widen.

Login and invitation acceptance were measured and are not enumerable: identical status, code and message, and a timing gap of 0.76 ms against a 58 ms verification, because a miss spends the same Argon2 work against a dummy hash.

`docs/SECURITY.md` carries the final policy table. The one operational note is that the local fallback is per process, so the effective budget during a Redis outage scales with the number of API processes — deliberate, and preferable to either alternative.

## ADR-041 — A Number Already Held Is Proven In Place, Never By Giving It Up

Date:
2026-08-23

Status:
Accepted

Decision:
Add `POST /whatsapp/accounts/{id}/verify`, which proves control of a number the workspace already holds and stamps `ownership_verified_at`. The number comes from the row rather than from the request. Expose `ownership_verified` on the API. Do not refuse unverified numbers at send time.

Context:
ADR-037 made a claim on a number require proof, and migration 0022 left every row claimed before it with `ownership_verified_at IS NULL`. Those rows were deliberately not back-dated — a manufactured timestamp would erase exactly the list an operator needs — and deliberately not refused, because breaking every existing deployment's traffic to close a claim-time hole is the worse outage.

Walking every path such a row can take turned up the gap. It can send, it can receive, and no other workspace can claim it — all correct. But `connect` refuses a number that is already claimed, so **there was no way to attach proof to it at all**. The only route was to release the number and claim it again, which frees it to the entire platform in between and hands anybody watching a race worth running.

That is the worst shape a migration story can have: the safe-looking action is the dangerous one, and the administrator doing the right thing is the one exposed.

Reason:
**The number is not a parameter, and that is what keeps this from being a second way in.** It is read from the row being verified, so an administrator proving control of a number they hold can never move a claim the way `connect` grants one. A `verify` that accepted a `phone_number_id` would be `connect` with the uniqueness check removed.

**Meta's answer overwrites what is stored, exactly as at claim time.** For a legacy row the business account was typed in when nothing checked it, so Meta's reply is the first trustworthy value that row has ever had. The audit entry records the previous value and whether it changed — on a legacy row that usually means the typed value was simply wrong; on an already-proven one it means the number moved, which somebody should know about.

**The stored business account is not passed as an assertion to check.** Doing so would refuse precisely the rows this exists to rescue.

**Released numbers cannot be verified.** Proof on a row that no longer entitles the workspace to anything is meaningless, and if somebody else now holds the number it would be a claim about their traffic.

**It is not only a migration tool.** Re-proving is also how an operator establishes that a number they still hold is still theirs at Meta, and it is the only path by which a legacy row can acquire a stored credential — there is no update-credential endpoint, and `connect` refuses an already-claimed number.

**The state is exposed as a boolean, not left as a null timestamp.** The security state of a number is not something an operator should have to deduce, and the set of unverified rows is the migration list.

Consequences:
An unverified number keeps working. That is the deliberate half, and a test pins it so nobody "fixes" it into an outage: the migration path is re-verification, not amputation.

Ownership is still proven at a point in time rather than continuously. A number that moves at Meta after the fact is not noticed, and re-verification on a schedule remains the obvious next step — it is now cheap to build, because the mechanism exists and only the trigger is missing.

## ADR-042 — Email Is an Outbox Row, Delivered At Least Once, and Events Are Believed About Nothing But Delivery

Date:
2026-08-24

Status:
Accepted

Decision:
Send transactional email through a provider abstraction (`EmailProvider`) with Resend behind it, spoken to over plain HTTPS with no SDK. Never send inside a request or a domain transaction: the action that decides an email should exist writes a row to `email_messages` on its own session, and a separate email worker claims and delivers it. Delivery is **at least once**, stated rather than discovered. Verify Resend's Svix-signed delivery events, and let a verified event change exactly two things — the status of the row it names, and the suppression of the address *that row* recorded. Store password reset tokens only as SHA-256 hashes. Do not implement email verification.

Context:
Four things needed email before this existed: invitations carried a token nobody could deliver, password reset was deferred in `docs/SECURITY.md` for exactly that reason, account security changes told the audit trail but never the person, and billing events reached no one.

The obvious implementation — call the provider from the handler — fails in both directions. A provider outage becomes a failed invitation. A transaction that rolls back after the call has already sent the mail, and mail cannot be rolled back.

Reason:
**The outbox row commits with the action or not at all.** That is the whole guarantee, and it is why `EmailOutbox.enqueue` takes the caller's session and writes nothing else. An invitation that rolled back was never announced; an announced invitation exists.

**The idempotency key is a unique constraint, not a convention.** Every business email is keyed to the domain row that caused it — `invitation:{id}`, `security-password_changed:{user}:{version}`. Two racing callers both see no row, and the constraint rather than the check decides which one wins.

**At-least-once, and the window is one message.** Nothing lets PostgreSQL and a provider commit together, so a duplicate is possible by construction. The claim is committed *before* any network call, and each message is then delivered in its own transaction — so a worker killed mid-batch re-sends one message rather than the batch. Exactly-once is not on offer and is not claimed anywhere.

**A verified webhook proves the delivery, not the payload.** This is the load-bearing distinction. An address inside a bounce event could be anybody's, including a mailbox an attacker wants this platform to stop writing to. So the only field taken from an event is the provider's message id, looked up against a row we issued; the address suppressed is the one *our* row recorded. A forged event about a stranger's mailbox suppresses nothing.

**Suppression is a mail-delivery fact and nothing else.** It never touches `is_active`, never bumps `token_version`, and never denies a sign-in. An account that could be disabled by bouncing its mail would be an account anybody could disable.

**Opens and clicks are dropped rather than stored.** An image proxy fetches pixels and a scanner follows links, so neither is evidence a person read anything — and anything stored is eventually treated as proof.

**No SDK.** One endpoint and one JSON POST does not justify a supply-chain entry the scanner must watch (ADR-017's reasoning, applied in the other direction). The API key appears only in an `Authorization` header, and provider error bodies are truncated before they reach a log or a row, because provider errors quote the credentialed request back.

**Every emailed link is `APP_PUBLIC_URL` plus a literal path.** No variable is ever a URL, so no template value can redirect a link; the origin is configuration and never derived from a request `Host`. The scheme is checked against an allowlist at startup, because whatever it holds is what a recipient clicks.

**Email verification is deliberately not implemented.** Nothing in the authorization model reads a verified flag: a membership decides what a user may do, an invitation proves inbox control before it grants anything, and a reset proves it again. Adding a flag no decision consults would be ceremony. The residual risk is account squatting — registering an address one does not own — and the mitigation is that a reset by the real owner bumps `token_version`, ending every session the squatter holds. The day an unverified address grants a capability, this decision has to be revisited, and that is the trigger to watch for.

Consequences:
Duplicate mail is possible and accepted. Every template is written so a second copy is an annoyance rather than a harm, and no template says anything that is only true once.

Production fails closed on a half-configured email setup: no sender, no public URL, an unusable sender address, a dangerous scheme, the fake provider, or a missing webhook secret each refuse the boot. A deployment with `EMAIL_ENABLED=false` sends nothing at all — and password reset silently does nothing, which is the cost of the no-op and is documented in `docs/EMAIL.md` rather than hidden.

Bounce and complaint handling depends on the webhook actually being configured at Resend. Until it is, suppression never populates and the platform keeps writing to dead addresses — which is why the secret is required in production rather than optional.

The provider boundary is one method. Swapping Resend for another provider is a new adapter and a configuration value; nothing in the services, templates or outbox names a provider.

## ADR-043 — Email Verification Is a Six-Digit Code That Proves an Inbox and Grants Nothing

Date:
2026-08-27

Status:
Accepted. Supersedes the "do not implement email verification" clause of ADR-042; every other part of ADR-042 stands.

Decision:
Prove control of the address on an account with a six-digit code, delivered through the existing outbox and Resend adapter, stored only as an Argon2 verifier, single-use, superseded on reissue, capped at a configurable number of attempts, and expiring in ten minutes by default. Record the result in `users.email_verified_at` as a nullable timestamp. Make **both** endpoints authenticated and act only on the calling account. Let verification grant, revoke and gate **nothing**.

Context:
ADR-042 decided against verification and named the trigger to revisit it: "the day an unverified address grants a capability". That day has not arrived — nothing in the authorization model reads a verified flag, and this ADR does not add one. What arrived instead is the weaker but real problem ADR-042 also named: **account squatting**. Registration is self-service and takes any syntactically valid address, so an account can exist on an address its holder cannot read. Nothing detected that, and nothing recorded which accounts were affected.

The mitigation ADR-042 relied on — a reset by the real owner bumps `token_version` and ends the squatter's sessions — is real and remains true. It is also entirely reactive: it fires only if the real owner happens to try. A verified-at column is what lets the question "which accounts have proven their address" be asked at all, and that is worth building before, not after, a product rule needs the answer.

Reason:
**A code, not a link, and this is the one place this repository diverges from its own habit.** Every other secret-bearing template builds a URL from `APP_PUBLIC_URL` plus a literal path. A verification link would be a fourth. It was rejected because a code in a URL is a code in browser history, in a `Referer` header, and in whatever proxy logged the request — and because a link verifies whoever *clicks* it, which on a shared or forwarded mailbox is not necessarily the account holder. A code has to be carried back into an authenticated session by hand, which binds the proof to the person holding the account rather than to the person holding the mail.

**Argon2, where the reset token uses SHA-256.** The reset token is 256 bits of randomness: there is nothing to brute-force, and a slow hash would only tax the lookup. Six digits inverts every part of that. A million candidates is not a keyspace, it is a list — a leaked table of SHA-256 digests would be a leaked table of live codes. Argon2 makes each candidate cost real work. The price is that a code cannot be a lookup key, since every hash is salted; the challenge is found by account instead, which is the right shape anyway because verification acts on the authenticated caller.

**Both endpoints are authenticated, which removes the enumeration surface instead of mitigating it.** An unauthenticated send endpoint would have to answer identically for an unknown address, a registered unverified one and an already-verified one — achievable, and permanently one careless change away from becoming an oracle. There is no such endpoint. Neither route accepts an address or an account id: the recipient is the session's own row. There is nothing to probe, and no way to make the platform mail a stranger.

This is possible only because registration already returns a session. An account is authenticated from the moment it exists, so requiring a session to verify locks nobody out. A product that gated sign-in on verification could not make this choice, which is a second reason not to gate sign-in on verification.

**Three independent bounds on guessing, because one is not enough.** The keyspace is a million values; `attempts` is capped per challenge, after which the challenge is dead even for the correct code; and the endpoint is limited to ten attempts per fifteen minutes per account. The attempt is counted *before* the code is compared, so concurrent guesses cannot slip between a read and an increment, and the consuming UPDATE re-checks every precondition — including the ceiling — because the Argon2 comparison happens in Python and the row can move underneath it.

**Keying the limits by account is safe only because neither limit locks anything.** A per-account budget that could be spent by a stranger would be an account lockout anybody could trigger. Nothing here can be: the routes require a session for the account being limited, so only the account holder can spend its budget, and the budget refuses for a window rather than ending anything.

**A challenge records the address it was issued for.** Binding by `user_id` alone leaves a code valid across an email change, which is a genuine bypass: request a code at an address you control, change the account's address to somebody else's, submit the code, and the account claims a verified address its owner never proved. There is no email-change flow in this repository today — this is defence for the one that will exist, enforced by the data rather than by whoever writes it remembering to invalidate anything.

**The plaintext code lives in the outbox context, and that is stated rather than hidden.** The worker renders the message, so the code has to reach it; this is the same arrangement the reset link already uses, and the same bound applies — terminal transitions clear the context, so the exposure is the life of the send rather than the life of the row. No endpoint reads that table, and no log line carries the value.

**Redis degradation follows ADR-040 unchanged.** Both policies stand in front of a guessable secret, so both carry the process-local fallback. An outage makes the limit weaker; it never makes it absent, and it never makes verification impossible — fail-closed here would be attacker-triggerable by anyone who can degrade the cache.

**Verification grants nothing, and that is a decision rather than an omission.** No route reads `email_verified_at`, no permission depends on it, no entitlement consults it. Workspace access is a membership row, platform authority is `platform_role`, and plan limits are a subscription; a verified address is an input to none of them. Wiring it into authorization now would invent a product rule nobody has asked for and would lock out every account created before the column existed. A test asserts that an unverified account can use the application, so the property is enforced rather than merely intended.

Consequences:
Every account that predates this migration is unverified, and unverified is an ordinary state. There is no backfill, because backfilling them as verified would record a proof that never happened.

The audit vocabulary gains three actions. Unlike password reset — where only completion is recorded, because the request is unauthenticated and would let anyone write into a stranger's trail — the request half is audited here, since sending requires a session. Failures share one action with the reason in `meta`, because "why did verification not work" is one question and a burst of them against one account is the signal worth alerting on whatever the reason says.

**Every refusal commits before it raises**, and this turned out to be load-bearing rather than tidy. `confirm` raises on failure, and an exception unwinds the request's transaction — so a failure recorded the ordinary way is discarded by the very refusal that records it. The consequence is not a missing log line: `attempts` is what ends a challenge, so a counter that rolls back is an attempt cap that does not exist, leaving guessing bounded only by the rate limit. It was found by driving a container over HTTP (seven wrong codes, `attempts` still zero) and was invisible to every service-level test, because those run on a session nobody rolls back. Rate-limit refusals go through the same path.

Delivery is at-least-once, so somebody may receive the same code twice. That is harmless — it is one challenge — and the template says nothing that is only true once.

Nothing sweeps dead challenges. They are small, they carry no usable secret once superseded, and a cleanup job would be operational work this repository does not otherwise have.

Delivery through Resend was observed on 2026-08-27 rather than assumed: a code was mailed to a real mailbox, reported `delivered` by Resend's API, and accepted by the endpoint. The send half of ADR-042 is therefore no longer a claim about code. The *receive* half still is — no webhook event has ever arrived from Resend's infrastructure, so the trust boundary this ADR inherits remains exercised only against synthesised payloads.

## ADR-044 — Money Arrives Through a Hosted Checkout and Is Believed Only From a Signed Callback

Date:
2026-08-27

Status:
Accepted. Extends ADR-031's provider boundary rather than replacing it; `ManualProvider` is untouched and remains the default.

Decision:
Collect card payments through Paymob's Intention API and Unified Checkout. Add a second provider protocol, `CheckoutProvider`, alongside the existing `PaymentProvider` rather than widening it. Settle an invoice only from a callback whose HMAC verifies, never from the customer's redirect. Make idempotency a unique constraint on `payment_events` rather than a check. Keep `manual` the default provider, so a deployment that configures nothing bills exactly as it did before.

Context:
The billing domain was complete and had never taken a payment. `PaymentProvider` existed with one implementation — `ManualProvider`, which records what is owed and waits for a person to confirm a bank transfer — and `Invoice`, `Payment`, `Subscription` and `Entitlement` were all wired to it. What was missing was a way for a customer to pay by card without anybody being involved.

Two defects surfaced while reading that domain, and both are fixed in the commit before this one because payment integration makes them worse rather than because they were found here: a cancelled subscription still granted its plan's entitlements, and a private plan could be self-selected by posting its code. The first decides what somebody keeps after they stop paying; the second decides what they can put themselves on before they pay at all.

Reason:
**A hosted checkout is a different shape from a charge, so it gets a different protocol.** `PaymentProvider.charge` models a pull: hand a processor an amount, get an outcome in the same call. That is right for a stored card and for the manual provider. A hosted checkout inverts it — nothing is collected during the call we make, and the answer arrives later on a connection the provider opens to us. Forcing it into `charge` would mean returning `PENDING`, a value meaning "ask again later" with no later to ask in. `ManualProvider` cannot host a checkout and should not have to raise `NotImplementedError` to say so, so a provider implements whichever shapes it actually has.

**Redirection rather than an embedded form.** Wasla is a backend; there is deliberately no frontend to embed a card field into, and `docs/PRODUCT.md` keeps it that way. Redirecting also means no card data ever touches this infrastructure: the callback carries the last four digits Paymob puts in `source_data.pan` and nothing else, and even those are not persisted. Pixel would buy a smoother checkout at the price of a PCI surface this product has no reason to take on.

**The browser is never believed.** The request names a plan code; the price, the currency and the workspace come from the database and the authenticated session. Paymob also redirects the customer back with the transaction in the query string, and that redirect settles nothing — anybody can visit a URL. There is deliberately no endpoint that reads it. The server-to-server callback is the authoritative signal, and four refusals stand between a verified one and a paid invoice: it must be new, name a payment we issued by a reference we generated, belong to the workspace that owns that payment, and report the amount and currency we asked for.

**Idempotency is a constraint, not a check.** Every processor retries a callback it did not get a 2xx for, and processing a retry twice settles an invoice twice and extends a billing period twice. `payment_events` carries `UNIQUE(provider, provider_event_id)` and the *insert is the claim*: whoever writes the row owns the event, whoever collides knows somebody already does, and there is no window between a check and a write because there is no check. The id is Paymob's transaction id, which is stable across retries of one notification and different for a later refund — so a refund is a new event rather than a duplicate of the payment it reverses. Hashing the body was rejected: a payload differing by one whitespace character would hash differently and be processed again.

**The signature is pinned to the vendor's own worked example.** A signature test that signs with our function and verifies with our function passes for any consistent field order, including a wrong one, and a wrong order is not discovered until a live callback fails — at which point the tempting fix is to stop verifying. Paymob publishes a sample transaction and the exact concatenated string it produces; that string is asserted verbatim. Twenty fields, SHA-512, hex, booleans spelled as JSON spells them, compared with `hmac.compare_digest`.

**Fail closed everywhere it matters.** A deployment with `BILLING_PROVIDER=paymob` and any credential missing refuses to boot — in every environment, not only production, because a staging deployment taking real payments with no HMAC secret would answer 503 to every callback while transactions completed at Paymob. A callback arriving when no provider is configured gets 503 rather than 200, so the provider retries: answering 200 would report a payment as recorded when nothing was, and it would never be sent again. That is the worst failure this subsystem has, because the customer has already been charged.

Consequences:
`manual` remains the default, so nothing changes for a deployment that does not configure Paymob — including every test and every local run. The checkout endpoint refuses in that state rather than the dependency failing to resolve; reading an invoice must not 404 because nobody configured a processor.

Recurring billing is **not** implemented. Paymob documents a Subscription API and card tokenisation, and whether either is available depends on merchant configuration that cannot be inspected without an account. A customer today pays per invoice through a checkout; nothing renews itself. That is written down in `docs/BILLING.md` rather than approximated.

Refunds are **not** implemented, and were not before this. Paymob documents Refund, Void and Capture endpoints; Wasla has `PaymentStatus.REFUNDED` and no flow that produces it, and inventing a refund subsystem to match a provider capability would be building for a product decision nobody has made. The provider seam is where one goes.

The `payments` table gains one column, `provider_intent_reference`, holding the provider's id for an *intended* payment — distinct from `provider_reference`, which is the transaction that settled it and does not exist when a customer is sent to a payment page. It is nullable with no backfill, because no payment predating hosted checkout ever had one.

Nothing has been verified against a live Paymob account. Every claim here is a claim about code checked against published documentation, and the HTTP boundary is exercised against a mock transport. The first real transaction still has to be walked through with merchant credentials.

## ADR-045 — A Payment May Only Move Where the Rules Allow, and a Reversal Is a Second Event

Date:
2026-08-29

Status:
Accepted. Completes ADR-044 rather than replacing it; the provider boundary, the redirection model and the callback-as-authority rule are all unchanged.

Decision:
Enforce explicit transition tables for payments and invoices, so a status arriving from a processor is checked against what we already believe rather than applied because it was signed. Key provider events on the transaction *paired with the state reported*, so one transaction can produce several events without any of them being mistaken for a duplicate. Add refunds as request-then-confirm, with the amount computed server-side and `refunded_amount` written only by a callback. Let a checkout collect an invoice that already exists, and mark a workspace `past_due` when a renewal goes unpaid past a grace period. Do not build automatic card debits.

Context:
ADR-044 left the domain able to take one payment for one plan. Three things were missing before it was a billing cycle, and one thing was quietly wrong.

The wrong thing: `payment_events` recorded every callback with an outcome of `applied`, whatever was actually decided. An event naming an unknown payment, or reporting an amount that disagreed with the invoice, was refused and then filed as a success — so the one table an operator would read to find out why a customer's payment never landed said that it had.

The missing things: a renewal invoice could be issued and never collected, because the only way to open a payment page was to choose a plan; nothing ever looked at whether a renewal was paid, so a workspace that stopped paying stayed `active` for ever and kept its whole plan; and there was no way to give anybody their money back.

Reason:
**A signed callback is authenticated, not true.** The signature proves who sent it and says nothing about whether what it claims is possible. A late delivery, an out-of-order retry, or a compromised secret can all produce a perfectly valid callback saying a refunded payment succeeded — which would settle the invoice a second time and leave a customer with their money back and a paid invoice. The transition tables are the check that a statement about state is a state this row can reach. `refunded → succeeded` and `failed → succeeded` are the two that matter; both are written down and both are tested.

**One transaction is not one event.** This is the correction that mattered most, and it was not visible from ADR-044. Paymob sends a callback per *thing that happened*: in flight, then collected, then — if somebody refunds it — collected-and-refunded, and the documentation is explicit that the refund notification arrives on the **parent** transaction carrying `is_refunded: true`. Keying idempotency on `obj.id` alone therefore files every callback after the first as a duplicate of it. A 3-D Secure payment that reported `pending` before `success` would settle nothing at all, and a refund would be silently swallowed. So `provider_event_id` is `{transaction}:{state}` — deterministic, so a genuine retry still deduplicates, and distinct, so a progression is not lost. The raw id keeps its own column, because that is the number the provider's dashboard uses.

**A refund is requested here and confirmed elsewhere.** A 200 from a refund API means the reversal was accepted, not that a customer has their money. Writing `refunded_amount` on that response would tell somebody their money is back before it is — and would make the callback that says it *is* look like a duplicate. So the request records `refund_requested_at` and the reversal's reference, and exactly one piece of code writes `refunded_amount`: the callback handler, which is also where a refund issued from Paymob's own dashboard arrives. The gap between the two is a findable state, and it is the state that means the callback URL is wrong and a customer is waiting.

**The refund amount is never asked for.** It is the payment's own unreturned balance. That removes the field somebody would send to be refunded more than they paid, and it settles the partial-refund question honestly: Wasla has no credit notes and no way to render "half of March" on an invoice, so full-remainder semantics is what the model can actually express. Inventing partial refunds to match a provider capability would be building a concept no invoice could show.

**A refund reopens the invoice.** `amount_paid` records money we *hold*, so giving it back leaves an invoice its payments no longer cover, and an invoice that is not covered is not paid. Voiding it afterwards — because the customer is leaving — stays a separate deliberate act rather than something inferred from a reversal.

**Checkout idempotency refuses rather than replays.** A replay would have to return the same URL, and that URL carries the provider's client secret, which ADR-044 decided not to store. Paymob also documents `special_reference` as unique, so the page cannot be re-fetched under the same reference. Refusing with a conflict tells the caller its first request was accepted and points it at the payment's status, which is the thing it wanted; creating a second intention would leave two live payment pages for one invoice and no way to say which one a customer should use. The guarantee is `UNIQUE(tenant_id, idempotency_key)`; the read that produces the good message is a courtesy, and the constraint is what decides two simultaneous retries.

**Dunning is `past_due`, not disconnection.** `PAST_DUE` is in `SERVING_STATUSES` deliberately: a failed payment is a conversation to have, and cutting somebody off over a first expired card is how a relationship ends over an administrative detail. The grace runs from `issued_at` rather than from the period boundary, so a customer gets seven days from being *asked* — and a sweep that had been down for a fortnight does not mark every one of its customers behind the moment it comes back.

Consequences:
Automatic card debits are **not** built, and that is a decision rather than a gap. Paymob documents a Subscription API and CIT/MIT tokenisation; using either requires a MOTO integration id that Paymob enables per merchant, a Bearer auth token from the older `/api/auth/tokens` flow needing a fourth credential, and a billing frequency expressed as a fixed number of days — 7, 15, 30, 60, 90, 180, 360 — where Wasla bills on calendar months. A Paymob subscription on `30` drifts away from the period this system charges for and the two would disagree about what a customer owes within a year. Writing that adapter against a payload shape nobody here can exercise would be an unverifiable subsystem built to match a provider capability. The remaining dependency is *merchant must enable a MOTO integration and issue an API key*, not missing code.

Void is available at the provider seam and through Paymob's dashboard, and is not wired to an endpoint. Choosing between void and refund needs error semantics this integration has never seen, and guessing at them would mean a reversal that silently does nothing.

`payment_events.processed_at` becomes nullable. The row is claimed before the decision is made — which is what makes two simultaneous deliveries safe — so between the claim and the decision there genuinely is no processing time, and a crash in that window should leave a row that says so.

Nothing here has been verified against a live Paymob account. The refund endpoint, the reversal callbacks and the intention call are exercised against `httpx.MockTransport`; the signature is pinned to the vendor's published worked example. The first real transaction still has to be walked through with merchant credentials.

## ADR-046 — A Renewal May Be Taken From a Saved Card, and Almost Never Is

Date:
2026-08-29

Status:
Accepted. Extends ADR-045; the settlement path, the transition tables and the callback-as-authority rule are all unchanged.

Decision:
Store saved cards as provider tokens in their own table, add a merchant-initiated charge behind a third provider protocol, and let the billing sweep collect a due renewal from a workspace's default card. Gate the whole thing on a capability flag the provider answers, so a deployment without it bills exactly as it did before. Never charge a subscription that is not being served, and bound the attempts.

Context:
ADR-045 left recurring billing as: issue an invoice at each period end, email it, and wait. That is a renewal cycle a person completes. What was missing is the half where nobody is present.

Two Paymob paths lead there, and the current documentation was read for both rather than trusting an earlier note. The Subscriptions Module creates a plan and attaches subscriptions to intentions; MIT charges a card the customer previously saved. **Both require a Moto integration id**, which the documentation states explicitly in each case, and which the account's own dashboard cannot create - its integration types are PAYPAL, MIGS, UIG, CAGG and CASH. Paymob's overview says as much in general terms: "Not all payment methods are enabled by default. Availability depends on your merchant account setup."

Reason:
**MIT rather than the Subscriptions Module.** Both are gated identically, so the choice is on fit rather than availability. Paymob's subscription plans bill on a fixed number of days - 7, 15, 30, 60, 90, 180, 360 - and Wasla bills on calendar months. A plan on `30` drifts away from the period this system charges for and the two disagree about what a customer owes within a year. It would also mean mirroring the plan catalogue into Paymob and keeping it in step through `change_plan` and `cancel`, which is a second source of truth for pricing. MIT leaves the schedule here, where the product already decides it, and asks the processor only to move money.

**A capability, not an exception.** `can_charge_saved_methods` is a property the caller reads before doing anything, rather than an error it catches afterwards. Without a Moto integration this is not a failure to handle - it is a deployment that collects renewals by invoicing, which is a supported and previously the only way this product billed. Making it an exception would have meant every renewal producing a stack trace on a perfectly healthy system.

**A cancelled workspace is never charged.** This is the single most important line in the subsystem and it has its own guard, its own test, and a mutation check proving the test fails without it. Every other billing mistake here is recoverable with a refund and an apology; debiting somebody who has left is the one customers do not forgive, and it is the failure a scheme treats as unauthorised.

**Attempts are counted before the provider is called, and bounded at three.** Counting afterwards would let a request that timed out be retried for ever, and a timeout is exactly the case where the charge may already have happened. Three because a decline is usually a fact about the card rather than a moment - expired, blocked, empty - and a merchant that retries indefinitely is one a processor's risk team looks at. The claim is a payment row keyed `auto:{invoice}:{attempt}`, so two sweeps racing cannot both charge: one inserts and the other loses on `UNIQUE(tenant_id, idempotency_key)`.

**The charge settles nothing.** It returns a provider reference and no outcome. Money moving is decided by the same signed callback a customer-initiated payment produces, so an automatic renewal and somebody clicking a link converge on one settlement path with one set of rules - and there is no second place where an invoice can be marked paid.

**Saved cards get their own table and their own signature scheme.** A card belongs to a workspace rather than to a subscription: it outlives the subscription it was added for, a workspace may have several, and replacing one must not lose the record of what paid last month. Paymob signs card-token callbacks over eight fields rather than the transaction's twenty, so verification is separate - checking a token callback against the transaction field list would be computing a digest over the wrong string, which is not a weaker check but no check.

Consequences:
`payment_methods` stores an opaque token, the provider's id for it, the masked last four digits and the scheme name. **There is no column for a card number, an expiry or a security code**, and there is no code path that could populate one: the customer types those into the provider's page and what returns is a token. A schema with nowhere to put card data is a better guarantee than a rule saying not to store it.

The webhook endpoint now dispatches on the callback's declared `type`. That declaration is trusted for nothing - a body claiming to be a card token is still checked against the card-token signature, so lying about the type only changes which way it is refused.

The first card a workspace saves becomes its default; later ones do not. Silently moving renewals onto a card somebody used for a single payment is a surprise, and the API has an explicit call for changing it.

**Automatic charging has not been exercised against Paymob.** The account this was built against has no Moto integration, so `charge_saved_method` has never run against the live API - only against a mock transport shaped from the documented request and response. Everything up to the charge, including the card-token signature, is pinned to Paymob's published worked examples. The remaining dependency is a merchant capability, not code.

---

## ADR-047 — Wasla Is a Confidential Client and Uses PKCE Anyway, and the Callback Is a POST From the Frontend

Date:
2026-08-30

Status:
Accepted.

Decision:
Add Google as a second issuer that may open a session. Use the authorization code flow with a client secret held server-side, and add PKCE on top of it. Initiate with a `POST` that writes a single-use flow record, and have Google redirect the browser to a **frontend** route which posts `code` and `state` to the API, rather than redirecting to the API itself.

Context:
This API is cookieless: it returns access and refresh tokens in response bodies. That single fact decides the shape of the callback. A conventional `GET` callback reached by top-level navigation would have to render a document containing a refresh token — unreadable by the single-page application that needs it, and visible to anything that can see the page, including the browser history and any referrer.

Reason:
**PKCE despite the secret.** A confidential client is not required to use PKCE, and the client secret already stops a stolen code being exchanged by somebody else. PKCE costs one hash and closes the case where the code leaks *and* the secret has leaked separately — a defence in depth that is nearly free.

**Initiation is a `POST`.** It writes server state, and a `GET` that writes state is one a browser prefetch or a link preview will fetch on its own, filling the store with flows nobody started.

**The frontend owns the redirect URI.** `GOOGLE_REDIRECT_URI` is still fixed configuration that Google exact-matches, the code is still exchanged server-side with the client secret and the PKCE verifier, and the frontend never sees a Google token. Only the two opaque values `code` and `state` pass through it.

Consequences:
The residual gap is disclosed rather than papered over: without a cookie, the state is unpredictable, single-use, short-lived and server-side, but it cannot prove that the browser finishing a flow is the one that started it. For linking, the binding is strong regardless, because the flow record holds the initiating account and a caller cannot influence it.

Deployments must register the frontend route in the Google console, not the API. A mismatch is refused by Google before Wasla is reached.

---

## ADR-048 — Identity Lives in Its Own Table Keyed on the Subject, and the Profile Lives on the Account

Date:
2026-08-30

Status:
Accepted.

Decision:
Store federated identities in `user_identities`, keyed on `(provider, provider_subject)` and unique also on `(user_id, provider)`. Store no attributes on that table and no provider-shaped columns on `users`. Keep the account's display fields — `full_name`, `avatar_url` — on `users`, and refresh them from Google on every login.

Context:
An account is not "a Google account". It is an account that Google is willing to vouch for, and over its life it may be vouched for by more than one issuer, or by none.

Reason:
**Keyed on the subject and nothing else.** Google's `sub` is stable for the life of the account and is the only claim documented as such. An email address is not: people change them, corporate domains change hands, and a Workspace administrator can reassign one to a different human being. Keying on anything else means an address change silently orphans an account, or — far worse — an address reassignment silently hands one over.

**A table rather than `users.google_sub`.** A column models "a user has at most one Google account, forever". A table models "a user has some identities", which is what becomes true the moment a second provider exists, and costs one join today. `(provider, provider_subject)` is the security-relevant constraint: it makes "one Google account cannot open two Wasla accounts" true of the data rather than of the code paths somebody remembered, and it is the race backstop for two simultaneous first logins.

**The profile is on the account, not the identity.** What an interface needs is "this person's name and picture". A field resolved by asking which issuer vouched most recently would be answering a different question, and would have to be re-answered every time a provider was added. `avatar_url` is provider-agnostic; a second issuer writes the same column.

**No credential is stored.** No ID token, access token, authorization code — and no refresh token, because the authorization request asks for `access_type=online` and Google therefore never issues one. "It is never issued" is a stronger guarantee than "do not store it", which is a rule somebody has to keep remembering.

Consequences:
`ON DELETE CASCADE` from `users`: a stranded identity row would grant access to nothing while occupying the unique slot its rightful owner needs to reconnect.

A name edited inside Wasla is overwritten at the next Google login. That is the accepted cost of following the issuer while Google is the only source, and it must be revisited the day Wasla offers profile editing of its own.

---

## ADR-049 — A Matching Email Address Never Links Anything

Date:
2026-08-30

Status:
Accepted.

Decision:
A first Google login onto an address that already has a Wasla account is refused with `409`. It is never signed in, never linked, and the existing account's password is never touched. Linking requires an authenticated request, and binds to the account recorded server-side when the flow began — never to the address in the token.

Context:
The convenient behaviour is obvious and wrong: see a verified Google address matching an existing account, attach the identity, sign them in.

Reason:
Proving control of a *mailbox* is not proof of anything about an account registered under it. The account may have been opened by whoever held that address before them — corporate addresses are reassigned, personal ones are recycled by providers. Automatic linking would mean that acquiring an address is enough to acquire every account ever registered with it.

The refusal is ordered before the account lookup for the unverified case, so that the answer cannot be turned into an oracle for which addresses have accounts.

Consequences:
A person whose Wasla account predates their Google sign-in must sign in with their password once and link deliberately. That is a real friction, accepted knowingly, and it is the only step in the flow where the product asks something a competitor might not.

`GOOGLE_LOGIN_FAILED` is recorded for this refusal because it names a real account — one of only two refusals that do. A bad signature or a stale nonce gets a log line and no audit row, so that an unauthenticated stranger cannot flood a trail colleagues have to read.

---

## ADR-050 — Google's `email_verified` Is Trusted, Because It Buys Nothing

Date:
2026-08-30

Status:
Accepted.

Decision:
Require `email_verified` to be `true` before enrolling a new account, and stamp `users.email_verified_at` from it. Compare the claim against `True` rather than evaluating truthiness.

Context:
ADR-043 built email verification as a six-digit code and gave it deliberately no authority. That decision is what makes trusting Google here cheap.

Reason:
The address arrived inside a signature this system checked against Google's published keys, which is a stronger proof than a code mailed to the address and typed back. And because verification grants nothing — no route reads the column, no permission depends on it — trusting the claim writes down a fact rather than handing out access. The blast radius of Google being wrong is a timestamp that should not be there.

The type check is not pedantry. The string `"false"` is truthy in Python, so a provider that sent one would otherwise be read as having verified the address.

Consequences:
An unverified Google address is refused enrolment rather than enrolled-and-unverified, because the address is the only identifier the new account would have.

If a future rule ever makes `email_verified_at` grant something, this ADR is one of the two places that must be revisited — the other being ADR-043 itself.

---

## ADR-051 — State and Nonce Live in Redis, and Refuse When It Is Gone

Date:
2026-08-30

Status:
Accepted.

Decision:
Keep the state, nonce and PKCE verifier for an in-flight authorization in Redis, single-use and short-lived. When Redis is unavailable, Google sign-in fails closed and becomes unavailable. Password login is unaffected.

Context:
ADR-040 established the opposite posture for the rate limiter: a degraded dependency degrades the limit rather than removing it, and a Redis outage must not lock everybody out.

Reason:
The two are not inconsistent, and the difference is what the control actually is. A degraded limiter still slows an attacker — a process-local approximation of "how many attempts per minute" is weaker but real. There is no weaker-but-real version of a *single-use* replay control: a per-process store would let the same state be spent once on every worker, which is not a degraded defence but an absent one. A replay window that opens exactly when infrastructure is unhealthy is the worst possible time for it to open.

Failing closed also keeps the failure honest. An unavailable Google sign-in is visible, alarming and quickly fixed; a silently unverified one is none of those things.

Consequences:
Google sign-in is unavailable during a Redis outage, and this is documented as a deployment dependency rather than discovered during one. Because password login does not touch this store, an outage degrades one route rather than locking every customer out — which is what makes failing closed here affordable.

The `404`-when-unconfigured behaviour is separate and deliberate: a feature nobody enabled does not exist in this deployment, which is a different statement from `503`'s "it is temporarily unwell", and it declines to tell an unauthenticated caller that the feature exists and is broken.

---

## ADR-052 — An Agent's Mutations Are Audited As the Agent, and Only After They Happen

Date:
2026-08-30

Status:
Accepted.

Decision:
Add `AuditActorKind.AGENT` and three actions — `AGENT_HANDOFF_REQUESTED`, `AGENT_LEAD_RECORDED`, `AGENT_FOLLOW_UP_SCHEDULED`. Write them from the tool handlers, after the mutation has succeeded, with the actor kind passed literally and the scope taken from `ToolContext`. Record shapes in `meta`, never customer content. Do not audit ordinary inference.

Context:
Leads already carried `ActorKind.AGENT` attribution and handoffs already emitted analytics, so an agent's work was partly reconstructable. What did not exist was a row in `audit_logs` — the artefact an incident review actually reads. After a prompt-injection report the first question is "which conversations did the agent act in, and when", and the trail could not answer it.

Reason:
**A distinct actor kind rather than `SYSTEM`.** `SYSTEM` means the scheduler acting on its own clock — a subscription the sweep expired. "An agent decided this" and "time decided this" are different answers to "who did this", and only the first is worth filtering on after an injection report. Collapsing them would have made the new rows unfindable among the billing sweep's.

**Written after the mutation, never before.** Recording at the top of a handler produces a trail full of actions that did not happen, which is worse than no trail because it is believed. Every call sits below its service call, past the branches that return early on refusal, so a refused tool, a rejected argument or a conversation a colleague had already taken over leaves nothing.

**Shapes, not content.** `meta` carries which lead fields were filled and how long a follow-up delay was. It does not carry the customer's name, their number, the follow-up body or the handoff reason. An audit log is append-only and outlives the rows it describes; copying personal data into it would create a second store with a different retention story and would survive every deletion request made against the first.

**Inference is not audited.** A row per reply would bury three real mutations in traffic and turn the log into a worse copy of the message table. Only acts that change state are recorded.

Consequences:
The model cannot influence the actor. Identity is passed as a literal by the handler and the scope comes from a context the orchestrator built from the worker's job, so there is no argument through which a compromised model could claim to be a user or write into another workspace's trail. `tests/integration/test_ai_security.py` asserts this, and mutating the actor kind to `SYSTEM` fails three of its tests.

Migration 0036 extends two enums. It has no downgrade, for the reason 0025, 0029 and 0034 record.

---

## ADR-053 — A Workspace May Only Name a Model the Deployment Will Pay For

Date:
2026-08-30

Status:
Accepted.

Decision:
Add `OPENAI_ALLOWED_MODELS` and `OPENAI_MAX_OUTPUT_TOKENS`. Validate both in `AgentService` on create and on update. An empty allowlist means no restriction; the configured `OPENAI_MODEL` is always permitted. `max_output_tokens` defaults to the configured ceiling and a request above it is refused rather than clamped.

Context:
`model` was free text bounded only by length, and `max_output_tokens` was nullable. A workspace administrator could therefore point an agent at the most expensive model a provider offers and buy unbounded output per call. The plan caps the *number* of AI requests through `PERIOD_AI_REQUESTS`; nothing capped what one request cost, so plan economics could be inverted by an authenticated customer acting entirely inside their own workspace.

Reason:
**In the service, not the schema.** A Pydantic schema cannot see configuration, and the check has to be against what *this deployment* funds rather than a constant compiled into the application. Putting it in `AgentService` also covers every caller rather than only the HTTP route.

**On the way in, not at the provider.** A refused model must be a `422` an administrator can act on. Deferring the check to the provider turns a configuration mistake into a failed inference that a customer waits for and that surfaces as "the agent stopped answering".

**Refused, not clamped.** An administrator who asked for 8,192 output tokens and silently got 2,048 would believe something false about what they configured. The same reasoning as the email-verification bounds in ADR-043.

**Empty means unrestricted.** A developer's container should not need a curated list to run, and a deployment paying a provider bill should not be able to forget one — so `.env.example` ships an explicit list and the documentation states the consequence of leaving it empty.

Consequences:
Neither setting is reachable from a prompt or a tool. Model choice, token ceiling, temperature and system prompt are configuration, and no tool declares an argument by any of those names; the test suite asserts that structurally over the whole registry so a tool added later cannot quietly expose one.

Per-plan model tiers were considered and not built. The entitlement system keys on countable usage rather than on configuration values, so expressing "this plan may use these models" would mean a new kind of limit rather than a new limit — a billing change rather than a security fix, and out of scope for the review that produced this. The global allowlist is the operator's control; per-plan tiers remain open.

---

## ADR-054 — An Agent Turn May Not Spend More Rounds Than the Allowance Permits

Date:
2026-08-30

Status:
Accepted, and its residual race **closed by ADR-056**. The paragraph below
recording the concurrent overshoot as unfixed was true when written and is no
longer; it is left in place because the reasoning about *why* it was not
half-fixed is what led to the general primitive.

Decision:
The AI worker reads the remaining `PERIOD_AI_REQUESTS` balance rather than a yes/no, and caps the turn's tool rounds at what remains. The concurrent-worker race is left open and documented rather than half-closed.

Context:
The worker asked "may I make one request?", then ran a turn of up to `MAX_ROUNDS` provider calls and metered all of them. A workspace on its last permitted request could therefore be billed for three, deterministically, every time.

Reason:
**Bounding the rounds rather than reserving the worst case.** Reserving three up front would refuse a turn that only needed one, leaving customers unanswered while allowance remained — a product regression in exchange for the same guarantee. Capping the budget refuses nothing that fits.

**The concurrent race is not closed, and saying so is the point.** Two workers answering one workspace both read the balance before either records against it, so *N* workers can spend *N* rounds past the limit. Closing it needs an atomic reservation, which the entitlement system has for *no* limit — messages and campaign sends share the property. Fixing it here alone would leave the same race everywhere else while implying it had been solved, which is a worse outcome than a documented bound.

Consequences:
The deterministic 3× overshoot is gone; a bounded concurrent overshoot remains, proportional to worker count rather than to traffic. It is recorded in `docs/AI_AGENTS.md` under the allowance bound, and closing it platform-wide is a separate piece of work against the entitlement system rather than against the AI subsystem.

---

## ADR-055 — What Leaves Wasla Is Documented, and Provider Retention Is Not Asserted

Date:
2026-08-30

Status:
Accepted.

Decision:
Document the complete inventory of data sent to OpenAI in `docs/AI_AGENTS.md`, including what is deliberately *not* sent. State what this application controls — `store: false`, no `previous_response_id`, no internal identifiers in any payload — and explicitly decline to assert what the provider retains beyond that.

Context:
Customer conversation text, voice transcripts, image content and retrieved knowledge-base passages all reach OpenAI, and no document said so. For a product whose tenants' end users are consumers messaging over WhatsApp, "what leaves, to whom, for how long" is the first question a tenant's legal review asks, and the repository had no answer to point at.

Reason:
**Written from the request builders, not from intent.** The inventory was produced by reading every payload construction in `app/integrations/openai/`, which is also how the negative claim was established: no `tenant_id`, `conversation_id`, `user_id` or agent id appears in any provider request.

**Retention is not asserted, deliberately.** `store: false` is a property of this code and can be stated. Whether a given OpenAI account has zero-retention eligibility, what its abuse-monitoring window is, and whether a data-processing agreement is in force are facts about an account and a contract that this repository cannot inspect. Documenting an assumption as a guarantee would be worse than documenting nothing, because a tenant would rely on it.

Consequences:
An operator running Wasla for third-party businesses must confirm the retention posture on their own provider account and record it. The documentation says so rather than implying the question is settled.

Prompts are not persisted anywhere: the memory window is rebuilt from message rows each turn and discarded. That is a deletion story worth having — there is no prompt archive to leak, and deleting a conversation removes the material a prompt would have been built from.


---

## ADR-056 — A Metered Allowance Is Reserved Atomically, For Every Limit

Date:
2026-08-30

Status:
Accepted. Closes the residual race recorded in ADR-054.

Decision:
Add `EntitlementService.consume(key, event_type, amount)`: take a PostgreSQL advisory transaction lock keyed on (workspace, limit), re-check the allowance under it, record the usage meter, and flush before the lock is released. Make it a general primitive available to every period limit rather than an AI-specific mechanism. Use it in the agent worker to reserve one AI request before each provider round, in a short transaction of its own.

Context:
ADR-054 bounded a turn's rounds by the remaining allowance, which removed a deterministic three-times overshoot. It explicitly left the concurrent case open on the grounds that it was small and platform-wide.

Measuring it showed the estimate was wrong. Ten connections reserving simultaneously against an allowance of three **all ten succeeded** — every concurrent attempt reads a total none of the others has yet written to, so the overshoot is bounded by concurrency rather than by anything small. On the path taken by every provider call this product makes, that is a real hole in plan enforcement.

Reason:
**An advisory lock rather than a counter table.** `usage_events` is append-only and is the single source of truth for what a workspace has spent (ADR-030). A counter column beside it would be a second source that can disagree with the first, and disagreeing about billing is a worse failure than serialising briefly.

**Rather than SERIALIZABLE.** That would push retry handling into every caller for a conflict that is rare, and would make correctness depend on every future caller remembering to retry.

**Keyed on (workspace, limit).** Only the workspaces actually contending serialise. Two different workspaces never wait for each other, and neither do two different limits within one workspace.

**Held briefly, and never across an inference.** The lock lives until its transaction ends, so the worker reserves on a session of its own and commits before calling the provider. Holding a workspace's lock for the length of an inference would serialise every conversation that workspace is having — trading a billing leak for a throughput collapse.

**The caller names the meter.** A key can be fed by more than one meter: `PERIOD_MESSAGES` counts sent *and* received. Incrementing every meter for a key would bill a workspace twice for one message, so `consume` takes the event type and refuses one that does not count toward the key. Resource limits — agents, numbers, seats — count rows that already exist and cannot be consumed at all; asking to is an error rather than a silent no-op.

Consequences:
The request meter moved. It is now written by the reservation before each provider call rather than by the worker after the turn, so the worker records tokens only and passes `requests=0`. A turn that is reserved and then abandoned has still spent the request: usage is append-only and there is no refund, which is the safe direction for a cost control.

A crash between reserving and calling bills a request that did not happen. That is accepted, and it is the direction to fail in.

The primitive is general and unused by the other limits so far. Adopting it for messages and campaigns is follow-on work against those call sites, not a change to this one.

## ADR-057 — An Invitation Grants a Membership, Never an Identity

Date:
2026-09-01

Status:
Accepted

Decision:
`InvitationService.accept` may set a password **only on an account it created in that same call**. For an address that already has an account it adds or reinstates the membership and touches nothing else; a supplied password is ignored. The legitimate way for a passwordless account to acquire a password is `POST /auth/password/set`, which is authenticated and self-only. The raw invitation token is no longer returned by `POST /api/v1/invitations`; it travels only in the outbox row addressed to the invited mailbox.

Context:
Acceptance contained a branch that set a password whenever the account had none:

    elif user.hashed_password is None and password is not None:
        user.hashed_password = hash_password(password)

Its comment named the case it was written for — "an account created by an earlier invitation that was never completed" — and at the time the inference held, because acceptance was the only thing that created an account without a password. Google sign-in ended that. `GoogleAuthService._enrol` creates accounts with `hashed_password=None` deliberately, which is what makes them unreachable by password. Passwordlessness stopped meaning "this invitation owns this account" and started meaning "somebody signs in with Google".

The result was a full account takeover, available to anybody who could register: registration makes its holder the owner of a workspace, an owner may invite any address, the 201 response carried the raw token, and `POST /invitations/accept` is unauthenticated. Invite a Google user, redeem the invitation with a password of your choosing, sign in as them — and with them every workspace they belong to.

Neither subsystem's tests could see it. The invitation tests never meet a Google account and the Google tests never meet an invitation.

Reason:
**The branch cannot be repaired by narrowing its condition.** Any test on the *state* of the account is a proxy for the question actually being asked, and the last proxy was true until a feature three phases away made it false. The question is "did this call create this account", which is not a property of a row; it is a fact the call knows. So it is expressed as control flow — the create branch sets a password because it is the branch that created the account, and no other branch writes one.

**A supplied password is ignored rather than refused.** Every other answer this endpoint gives is uniform, because unknown, spent, revoked and expired invitations must be indistinguishable. A distinct error for "that address already has an account" would tell whoever holds the token exactly that.

**The token stops at the outbox.** `InvitationCreatedResponse` existed because there was no mail delivery, and its docstring said the field would go once there was. There is: `issue` queues the token to the invited address (ADR-042). A 201 body reaches reverse-proxy logs, APM payloads and browser captures, so returning a credential there publishes it — and this token both joins a workspace and, until this change, could claim an identity.

**Setting a first password needs its own route, not a relaxed one.** `/auth/password` proves control with the current password, which these accounts do not have; a reset declines passwordless accounts rather than becoming an oracle. So the proof is the session, and the route refuses any account that already has a hash — it is not a second way to replace a password without knowing it. It reuses `change_password`'s policy exactly: the same strength rule, the same `token_version` bump, the same audit action, the same notice to the address on the account.

Consequences:
Accepting an invitation for an existing address no longer sets a password, and a client that relied on that was relying on the vulnerability. `POST /api/v1/invitations` no longer returns `token`; a deployment with `EMAIL_ENABLED=false` therefore has no way to deliver an invitation, which is correct — it also has no way to deliver a password reset.

A Google-first account can now set a password and afterwards disconnect Google, which is what `unlink`'s refusal message has always instructed and what ADR-049 claimed the recovery path was.

## ADR-058 — One Access Token Issuance Policy, In One Function

Date:
2026-09-01

Status:
Accepted

Decision:
Every access token this application mints is built by `AuthService._access_token`. `select_workspace` and `_issue` differ in what they pass it, not in how they build a token.

Context:
`select_workspace` called `create_access_token` directly and omitted `token_version`. A token without a `ver` claim decodes to `None`; `get_current_user` compares that claim against `users.token_version`, which defaults to 1. `None != 1`, so `POST /auth/workspace` answered 200 with a token that every subsequent request refused as revoked. Multi-workspace switching — a headline requirement of this product — did not work at all.

The endpoint's tests replaced `AuthService` with a stub returning the literal `"switched-value"`, and the one test that ran against the real service asserted only the 404 refusal. No test ever used the token that came back.

Reason:
A second issuance site is a second policy. This one differed by an omission nobody could see, and the next claim added to `_create_token` would have had to be remembered in two places. Extracting the common function makes the two callers differ only in their arguments — whether a workspace is selected, and whether a refresh token accompanies it.

Consequences:
A test that asserts on a token must spend it. A stub returning a token shape proves the route is wired, not that the token works, and the regression tests for this switch workspace and then call `/auth/me` and a workspace-scoped route with what came back.

## ADR-059 — A Priced Plan Is Granted by Settlement, Never by Asking

Date:
2026-09-01

Status:
Accepted

Decision:
`SubscriptionService.start` and `change_plan` refuse a plan with `price > 0` when `self_service=True`, answering 402 `payment_required`. A priced plan is reached through `POST /billing/checkout` and applied by `CheckoutService._settle`, from `invoice.plan_code`, when a signed provider callback says the invoice is paid. Free plans are unaffected.

Context:
Two correct-in-isolation halves with nothing between them. The money path was already strict — an HMAC over the provider's payload, a reference this system generated, amount and currency compared against the invoice, a transition table deciding legality, idempotency by unique constraint. And `change_plan` moved a workspace onto any public plan the moment an owner asked, with no reference to an invoice at all. `_settle` deliberately did not touch the plan, on the sound reasoning that paying an invoice settles an invoice.

So the entire checkout pipeline was optional decoration around a self-service upgrade that cost nothing: `POST /billing/subscription/plan {"plan_code": "business"}` and every Business limit applied. Every test passed — the billing tests exercised the money, the entitlement tests exercised the limits, and nothing exercised the sentence joining them.

Reason:
**The gate belongs on `_require_plan`**, which both doors already pass through and which already carries the `is_public` rule for the same reason: a catalogue filter was standing in for an authorization rule and had to become one. `self_service=False` already existed for the platform assigning what a customer may not choose — registration putting a new workspace on the default plan — and settlement is exactly that kind of caller.

**The grant reuses `change_plan` rather than reimplementing it.** Period arithmetic, trial clearing, the cancellation reset and the audit entry are one state machine with one owner. A second copy inside settlement would be the parallel billing machine this change exists to avoid.

**The plan comes from the invoice, not from the callback.** `invoice.plan_code` was copied from the plan the customer chose before the provider was ever called, so the grant is decided by a row this system wrote. The callback contributes one fact: the money arrived.

**402 with its own code.** `PlanLimitExceededError` is also 402, but it says the current plan does not stretch that far. This one says the plan being asked for has not been paid for, and a client rendering them alike would tell somebody to upgrade while they are trying to.

Four cases are deliberately left alone: no subscription (nothing to move, and inventing trial rules inside settlement is the parallel machine again — logged loudly instead), a renewal (the invoice names the plan already held, and the sweep owns periods), a terminal subscription (paying is not a request to resubscribe), and a retired plan code.

Consequences:
`POST /billing/subscription` and `/subscription/plan` answer 402 for a priced plan. The seeded catalogue makes starter free and pro and business priced, so downgrading remains self-service and upgrading is not.

A workspace with no subscription that pays for a plan gets a settled invoice and no plan. That state requires `DEFAULT_PLAN_CODE` to name no plan — where limits are already unenforced — and it is logged rather than guessed at.

Dunning is untouched and remains open: `PAST_DUE` still serves, and deciding when that grace runs out is a separate change.

## ADR-060 — A Trusted Proxy Is an Address or a Network, Never a Name

Date:
2026-09-01

Status:
Accepted

Decision:
`TRUSTED_PROXY_IPS` entries are parsed as IP addresses or CIDR networks, IPv4 or IPv6, and compared against the parsed peer address. A malformed entry — a hostname included — is refused at startup in every environment. `docker-compose.prod.yml` gives the internal network an explicit subnet and nginx a fixed address on it, and trusts that address.

Context:
The comparison was `peer not in trusted_proxies`, a string membership test against `request.client.host`, which is an IP address. The shipped `docker-compose.prod.yml` set `TRUSTED_PROXY_IPS=nginx` — a Docker service name, which can never equal an address. Nothing ever matched, and two controls failed together with no error anywhere:

- **Authentication rate limiting collapsed to one bucket.** Every request from the internet was counted under the nginx container's own address, so the whole world shared a ten-per-minute budget in front of `/auth/login`. That is not a weakened limit; it is an outage anybody can trigger.
- **HSTS was never emitted.** `SecurityHeadersMiddleware` decides whether to believe `X-Forwarded-Proto` from the same trust test.

`TRUSTED_PROXY_IPS` was also the one security-relevant setting absent from `.env.example`, so an operator had no prompt to set it correctly.

Reason:
**Addresses, because that is what is being compared.** `ipaddress.ip_network` with `strict=False` accepts a bare address as a single-host network, so naming one proxy is still writing one address.

**Fail-fast, because the failure was silent.** The settings module already refuses rather than clamps a lifetime out of range, on the argument that silently correcting configuration is how an operator comes to believe something is set that is not. A trust list matching nothing is the same failure with a security consequence.

**No name resolution.** Resolving a hostname would put the trust anchor for forwarding headers under whatever answers DNS, and this list exists precisely because that decision must not be influenceable from outside. A name is refused with a message saying so.

**A fixed address rather than the whole subnet.** Docker allocates bridge subnets per host, so there was no stable range to name; the compose file now declares `10.89.0.0/24` — outside Docker's default pools — and pins nginx to `10.89.0.10`. Trusting one address keeps forwarding headers believable from the proxy alone rather than from every container on the network.

Consequences:
A deployment carrying a hostname in `TRUSTED_PROXY_IPS` will not start, and says which value to fix. That is the intended migration: it was not working before, it was failing quietly.

Addresses read from forwarding headers are normalised, so one client written two ways is one rate-limit bucket rather than two.

## ADR-061 — An Unpaid Subscription Is Suspended, Not Cancelled and Not Served For Ever

Date:
2026-09-01

Status:
Accepted

Decision:
`SubscriptionStatus` gains `SUSPENDED`. The billing worker moves a `PAST_DUE`
subscription there once its invoice has been unpaid for `BILLING_SUSPEND_AFTER_DAYS`
from `issued_at`. `SUSPENDED` is outside `SERVING_STATUSES`, so `EntitlementService`
stops resolving the paid plan and the workspace falls back to `DEFAULT_PLAN_CODE`.
A settled payment lifts it back to `ACTIVE`; a cancellation and an expiry are
untouched by settlement, as before.

Context:
ADR-059 closed the *purchase*: a priced plan became unobtainable without an
authoritative payment. It said nothing about *retention*. `_chase_unpaid` marked
a workspace `PAST_DUE` after seven days and nothing moved it afterwards, and
`PAST_DUE` is a serving status — the model's own comment said the platform would
"decide separately when that grace has run out", and no such decision existed.

So a workspace that simply stopped paying kept its full paid plan indefinitely,
receiving one email per invoice. That is the same product given away by a slower
route than the one ADR-059 shut, and it made the entire billing lifecycle
advisory: buying was enforced and keeping was not.

Reason:
**A new status rather than reusing `CANCELLED`.** This enum's job is to record
*who decided and why* — its docstring already separates an expiry from a
cancellation on exactly that ground, because "nobody chose it" and "the customer
chose it" want different emails. A suspension is the platform's decision, and
writing it as a cancellation would misattribute it in the audit trail, count it
as churn on a dashboard that deliberately separates cancellations from failed
payments, and — because settlement must not revive a subscription somebody chose
to end — make recovery impossible to express. A customer who paid their overdue
bill would have settled the invoice and stayed cut off.

**`SUSPENDED` is in `TERMINAL_SUBSCRIPTION_STATUSES`.** That set means "the sweep
advances this no further", which is exactly true: no period opens, no invoice is
raised, no saved card is charged. It is not a claim that the row can never move
again, and the model now says so. `Subscription.is_suspended_for_non_payment` is
the single place the recoverable case is named, and `CheckoutService` reads a
closed two-member set rather than "any status that is not active" — so adding a
sixth status later cannot silently make it recoverable.

**Anchored on `issued_at`, like the soft threshold already was.** It is the day
the customer was asked for money rather than a period boundary they never saw,
and it is written once and never rewritten — so neither threshold can move under
a workspace while it is being chased. No new column and no new query: the same
`PlatformInvoiceRepository.overdue` serves both sweeps with different windows.

**Both thresholds are configuration, and the ordering is validated.** A hard
threshold at or before the soft one would suspend a workspace in the same sweep
that first told it anything, which is the opposite of a grace period. That is
refused in every environment including `test`, because it is an ordering rather
than a credential.

**The worker changes state; the entitlement service interprets it.** There is no
plan resolution in the worker and no dunning arithmetic in `EntitlementService`.
The degradation to the default plan is the fallback that already existed for a
workspace whose subscription is not serving.

**Chase before suspend, in one sweep.** A workspace whose invoice is already past
the hard threshold the first time the loop sees it — because the worker was down —
gets both transitions, both audit rows and both notices, rather than being cut off
having never been told.

Consequences:
Migration 0037 adds two enum labels and nothing else. Its downgrade is empty for
the reason 0025, 0029, 0034 and 0036 give, plus one of its own: a row that reached
`suspended` describes a workspace the platform stopped serving, and a downgrade
would have to invent a status for it.

Idempotency has two independent guards. The status is the claim — only one pass
can find a row in `PAST_DUE` — and the outbox key is the invoice, so a workspace
that stays suspended is told once about that bill rather than once every ten
minutes.

Dunning is now complete as a lifecycle. What remains open is commercial rather
than technical: how long a suspended workspace's data is retained, and whether a
suspension should ever become a cancellation on its own.

## ADR-062 — Deployment Configuration Is Derived From Settings, Not Maintained Beside It

Date:
2026-09-01

Status:
Accepted

Decision:
`docker-compose.prod.yml` passes every setting each process actually reads, each
as `${VAR:-}` so a feature nobody enabled cannot stop the stack starting. A test
derives the expected set from `Settings.model_fields` through a single mapping of
feature prefix to service, and fails when the two diverge.

Context:
Google sign-in, transactional email and Paymob payments were implemented, tested
and documented, and none of them could be switched on by a deployment brought up
from the shipped production Compose file: it carried no `GOOGLE_*`, no `EMAIL_*`,
no `RESEND_*`, no `PAYMOB_*`, no `BILLING_PROVIDER` and no `APP_PUBLIC_URL`.

The file was not wrong when written. It enumerates its environment explicitly,
which is the right posture for production — nothing reaches a container by
accident — and that enumeration went stale across five phases while `Settings`
grew. Nothing anywhere compared the two, so the failure was invisible: the stack
came up, served traffic, and quietly had no email, no Google and no card
payments. `docker-compose.yml` was never affected, because it forwards a
developer's whole `.env` through `env_file` and therefore cannot drift.

Reason:
**Optional at interpolation, fail-closed at validation.** The infrastructure a
deployment cannot run without — the image, the database, the signing key — stays
`${VAR:?}`. A feature is different: refusing to boot over an absent Google client
secret would make an optional integration compulsory. So every feature setting is
`${VAR:-}`, and each feature's own validator refuses a *half* configured one.
`Settings` already knew which combinations are coherent; Compose does not, and
this keeps that decision where the knowledge is.

**Split by what each process reads.** The API verifies Resend's delivery webhook
and never sends, so `RESEND_API_KEY` exists only on the worker — which is what
`Settings` already documented when it declined to require that key globally.
Nothing in the worker touches OIDC, so no `GOOGLE_*` reaches it and the client
secret lives in exactly one container. Handing each process only what it uses is
the difference between one compromised container and two.

**The guard derives rather than restates.** Three hand-maintained copies of the
same list is the original bug with extra steps. `FEATURE_SETTINGS` maps a prefix
to the services that read it and the test expands it against `Settings.model_fields`,
so a field added under a mapped prefix and not wired in fails CI. The mapping is
checked in both directions: an entry naming a field that no longer exists fails
too, which is what stops the guard rotting into a test of itself. Deliberate
omissions live in `EXPECTED_ABSENT` with their reason, so an absence is either a
recorded decision or a failure.

Consequences:
Adding a setting to an existing feature now requires wiring it into the production
file or recording why not. Adding a *new* feature requires one line in
`FEATURE_SETTINGS`; until it is there the guard says nothing about it, which is
the honest limit of a mapping-based approach and the reason the mapping is small
and reviewed rather than clever.

`.env.example` is held to the same set, because the operator who has to set these
values needs to be able to discover they exist — the failure `TRUSTED_PROXY_IPS`
demonstrated in ADR-060, where an undocumented variable was also misconfigured and
the two compounded.


## ADR-063 — A Credential Is Required By The Process That Uses It

Date:
2026-09-01

Status:
Accepted

Decision:
`RESEND_WEBHOOK_SECRET` is no longer required by `Settings`. The requirement
moved to `integrations.email.require_delivery_verification`, called from
`create_app`, so a production API with email enabled still refuses to start
without it — and the worker container no longer carries it. The drift guard was
extended to enforce deliberate *absence* as well as presence, so a secret added
to a process that does not read it fails CI.

Context:
ADR-062 split the production environment by what each process reads, and got
`RESEND_API_KEY` right: only the worker sends, `build_email_provider` validates
the key in the sending process, and the API never sees it. `Settings` documents
that choice in as many words — "requiring it globally would force a credential
into a container that never uses it".

The webhook secret is the mirror image and was handled the opposite way. Only
the API serves `POST /webhooks/email`, and `settings.resend_webhook_secret` is
read in exactly one module (`api/v1/email_webhooks.py`). But the requirement sat
in the shared production validator, keyed on `EMAIL_ENABLED` — a flag the worker
must also have, because it is what tells the worker to send. Every process
builds `Settings`, so the worker had to be handed a secret it never reads simply
to boot. `docker-compose.prod.yml` said so in a comment: "the one value in this
block that is present to satisfy a check rather than to be used."

Nothing was exploitable and nothing was broken. It was an extra copy of a
credential in an extra container, which is the kind of thing that is only ever
found by going looking.

Reason:
**A validator in a shared model is a requirement on every process.** That is the
whole mechanism. `GOOGLE_*` avoids it by accident of shape — `GOOGLE_ENABLED` is
API-only, so the Google validator never fires in the worker — while email could
not, because its enabling flag is genuinely shared. So the check has to move to
the process rather than the flag being contorted to suit the check.

**The two halves are separately damaging.** `RESEND_API_KEY` can send mail as the
platform's domain; `RESEND_WEBHOOK_SECRET` decides which delivery reports are
believed. Keeping them in different containers means taking one does not hand
over the other, and there is now a test asserting no container holds both.

**The guard only checked one direction.** `EXPECTED_ABSENT` recorded decisions
and nothing verified them, so adding `RESEND_API_KEY` back to the API — or
copying a block "to keep the two the same" — would have passed every assertion
in the file. Absence is now enforced, which is what makes the least-privilege
split a property of the repository rather than of the commit that introduced it.

Consequences:
The fail-fast guarantee is unchanged in production and now belongs to the API
process; `tests/unit/test_email_configuration_is_per_process.py` asserts both
halves, including which process fails, because a test that only asked whether
*something* refuses would have passed before and after.

Paymob is deliberately left alone. Every Paymob setting genuinely reaches both
processes: the API creates intentions and verifies callbacks, the worker charges
saved cards for renewals, and both build the same provider through
`build_checkout_provider`. `PAYMOB_HMAC_SECRET` is the one value the worker
constructs but never uses, and splitting the factory to withhold it would put a
second, partial construction path into the money code to remove a secret from a
container that already holds `PAYMOB_SECRET_KEY` — a worse trade than the one it
buys.

## ADR-064 — A Dependency Outage Is a 503 Naming the Dependency, Not a 500

Date:
2026-09-02

Status:
Accepted

Decision:
`RefreshTokenStore` catches `RedisError` on all three of its operations and
raises `DependencyUnavailableError` with `details={"dependency": "redis"}`,
which the existing handler renders as a 503. The behaviour it replaces was not
insecure — it already refused — but it refused by letting the driver exception
escape to `handle_unexpected_error`, so `/auth/refresh` and `/auth/logout`
answered 500.

Context:
The security direction was never in question. Spending a refresh token *is* the
replay check: a store that cannot answer does not know whether the token has
already been presented, and issuing a fresh pair on that unknown is precisely
the case the mechanism exists to catch. `OAuthFlowStore` already made this
argument for the OAuth state (ADR-051) and already had the right shape. The
denylist did not, and the gap was only in how the refusal was reported.

Reason:
**A 500 is a statement about us, and it is the wrong one.** It says the request
was malformed by the application, so it pages the wrong people, is not
retryable by any well-behaved client, and hides a Redis outage inside the
application's error rate. A 503 with the dependency named is the same refusal
made legible.

**Silence would have been worse than either.** `revoke` had the additional
option of returning quietly, since "already revoked" is not an error there. It
would have meant answering 204 to somebody signing out of a shared machine
while their refresh token stayed usable for a fortnight — a false statement
about a security action. There is no second authoritative record for an
individual refresh token, so an honest failure is the only available answer.

**This is the opposite call to ADR-040, deliberately.** A rate limiter meters
capacity and can be approximated in-process; the denylist meters credentials
and cannot be approximated at all, because the only thing it knows is whether
one particular token has been seen before. The two policies now sit in the same
test file so the distinction is read rather than rediscovered.

Consequences:
While Redis is unreachable nobody can refresh, so every session ends within the
access-token lifetime. That cost is stated in the module rather than left to be
discovered during an incident. What is deliberately *not* coupled: signing in
does not consult the denylist and keeps working, and `/auth/logout-all` keeps
working because bulk revocation is `users.token_version` in PostgreSQL
(ADR-036) — so the lever somebody reaches for when they believe a token has
leaked is the one that does not depend on the cache.

The exception type is recorded in the log and its message is not.
`ConnectionError` from redis-py carries the address it failed to reach, and a
configured URL may carry a password; this is also the log line most likely to
be pasted into a ticket.

## ADR-065 — An Identifier That Will Not Fit Is Refused; Decoration Is Shortened

Date:
2026-09-02

Status:
Accepted

Decision:
`GoogleIdTokenVerifier._extract` bounds every claim it returns against the
column that will store it. `sub` and `email` are **refused** when they exceed
their bound; `name` is **shortened**; `picture` already degraded to `None` and
is unchanged. The four widths are imported from the models rather than written
down again, and a test asserts each pair is equal.

Context:
Only `picture` was bounded. `name` (200), `sub` (255) and `email` (320) reached
PostgreSQL unchecked, where an over-long value raises `DataError` — which is
not `IntegrityError`, so the `except` in `_enrol` did not catch it and the
login became a 500 (SEC-11). The audit named the first two; the address is a
third instance of the same class, found by tracing the claim flow rather than
by implementing the finding as written.

None of this is reachable by an ordinary Google account, because Google
constrains these fields itself. That is a statement about Google's input
validation, not about ours: an ID token is a signed assertion of whatever the
account says, and `_safe_picture` already accepted that argument once.

Reason:
**Shortening an identifier is an authentication bypass, not a tidy-up.** The
subject is what every login looks an account up by. Two subjects agreeing on
their first 255 characters would be shortened onto one stored `provider_subject`
and resolve to one account, so the second person would sign in as the first. The
same argument covers the address: at enrolment it *is* the account, and it is
what the collision check compares. For a value we cannot store whole, declining
the token is the only answer that cannot merge two people.

**Refusing decoration would be a cost paid to prevent nothing.** Nothing is
authorized by a display name, no lookup compares one, and no column is unique
on one — so shortening cannot collide anybody. Refusing would let an unusual
Google profile name lock somebody out of a product they have paid for, which is
exactly the reasoning `_safe_picture` gives for degrading rather than raising.
Shortened rather than dropped, because a name cut to fit is still a name and
`None` is an account with nobody's name on it.

**The address is measured lower-cased.** `normalise_email` stores the
lower-cased form and `str.lower()` can lengthen a string — U+0130 maps to two
characters — so measuring the value as written would let an address inside the
bound become one outside it on the way to the column.

Consequences:
The bounds are imports, not literals. Two numbers meant to be equal and written
down separately are a latent 500: the day a column changes, a copied validator
keeps passing values the column will refuse. `MAX_PICTURE_URL_LENGTH` is now
`MAX_AVATAR_URL_LENGTH` for the same reason, which removes a coincidence that
had been holding.

The update path is covered as well as enrolment. `_refresh_profile` follows
Google's name on every login, so an existing account was a second place an
unbounded claim reached a column — and the one where the damage would land on
somebody who already had a working account.

No migration: every bound is the width the schema already has.

## ADR-066 — An OAuth State Proves the Server Issued It; a Cookie Proves Who Asked

Date:
2026-09-02

Status:
Accepted

Decision:
Both Google `authorize` routes hand the browser a 256-bit secret in a
short-lived cookie and store its SHA-256 in the flow record beside the state,
nonce and PKCE verifier. Both callback routes require a cookie that hashes to
the stored digest, checked with `compare_digest` after the state is spent and
before the code is exchanged. It is the only cookie this API sets.

Context:
ADR-047 recorded a known gap and did not close it. The state is 256-bit,
single-use, ten-minute and server-side, which establishes that *this server
issued it*; because the API is cookieless there was nothing in a callback that
established *this browser asked for it*. So an attacker could complete a Google
authorization on their own account, capture the `code` and `state`, and induce a
victim's browser to post them — signing the victim into the attacker's account
(SEC-07, CWE-352). Linking was partly protected already, because the flow record
holds the initiating account, but only partly: it bounded *whose* account an
identity could land on, not *who* could cause the landing.

Reason:
**A cookie is the only thing that answers the question.** The missing property
is "this request comes from the user agent that started the flow", and a user
agent has exactly one place to keep something across a redirect it does not
control. PKCE binds the code to this *server*, not to a browser; a header cannot
survive Google's redirect; a value in the URL is not a secret because it travels
through the attacker's hands.

**What is on the browser is a secret, not a session.** No Google token, no PKCE
verifier, no nonce, no user or tenant id. Presented without a live state it is
worth nothing, and every other route ignores it — which is what leaves SEC-18's
reasoning intact: this API has no CSRF tokens because it authenticates by bearer
token, and it stays true because this cookie authorizes nothing. It is also why
introducing a cookie does not change the CORS argument in `Settings`.

**Only the digest is stored.** A reader of the OAuth keyspace in Redis should
not come away able to finish somebody's flow. SHA-256 rather than a slow hash
for `hash_invitation_token`'s reason: 256 bits of randomness leave nothing to
brute-force.

**One secret per browser, not per flow.** A fresh value on every initiation
would mean opening Google sign-in in a second tab silently broke the first, and
the refusal the person then saw would be indistinguishable from an attack.
Reusing a well-formed cookie makes concurrent flows work; the cost is that the
secret outlives one flow, which is acceptable for an `HttpOnly`, host-only value
that expires with the flow window and that anybody able to read could only read
by already owning the browser.

**The check runs after the state is spent and before the exchange.** After,
because the flow being consumed belongs to whoever presents it — in the attack
that is the attacker, so the burn costs them and not the victim, and the
victim's own flow is untouched. Before, because a callback from the wrong
browser must not cause an outbound request to Google or spend an authorization
code.

**Cleared on success, never on failure.** Success means the secret has done its
job. Clearing on failure would hand anybody who can induce one forged callback
the ability to destroy a legitimate flow running in the victim's browser — the
defence would become a denial of service against the person it defends.

Consequences:
The concurrency behaviour is stated rather than discovered: two flows started in
one browser share its secret and both are completable until one succeeds, at
which point the other must be restarted. `authorize` mints a new secret
immediately, so this is a restart and not a lockout, and it is pinned by a test.

`SameSite=Lax` is depth, not the mechanism — the binding holds whatever a
browser does with the cookie. It does require the frontend and the API to be
same-site, which is the topology `GOOGLE_REDIRECT_URI` already assumes.

The name is `__Host-wasla_oauth` where TLS terminates and `wasla_oauth`
elsewhere, because a `__Host-` cookie without `Secure` is rejected by browsers
outright: keeping the prefix over plain HTTP would mean no cookie and no local
Google sign-in, rather than a weaker one.

A flow record with no stored binding is refused rather than treated as
unbound — a check that switches itself off when its input is missing is not a
check. The cost is that flows in flight across the deploy that introduces this
are refused; they live ten minutes and the person retries.

No migration and no new configuration: the digest goes in the existing Redis
flow record, and whether the cookie is secure is derived from `ENVIRONMENT`.

## ADR-067 — Every Outbound Client Is Guarded, and the List Is a Test

Date:
2026-09-02

Status:
Accepted

Decision:
`PaymobProvider` builds its HTTP client with `build_guarded_client`, the same
constructor OpenAI, WhatsApp and Google use. `UnsafeUrlError` is caught in
`_post` and leaves as a non-retryable `ProviderError`. The claim that every
outbound client is guarded is now an assertion over every integration in
`tests/unit/test_outbound_pinning.py` rather than a sentence in a docstring.

Context:
`app/integrations/openai/client.py` already stated the rule: the guard is used
there although the URL is a constant, "so that the answer to which clients are
guarded? is all of them rather than a list that goes stale". Paymob was the
stale entry — a bare `httpx.AsyncClient` (SEC-08). Its URLs are constants from
`REGIONS`, so nothing a caller supplies reaches the destination and the exposure
needed a hijacked or poisoned resolver for `accept.paymob.com`. It was also the
one outbound request carrying `PAYMOB_SECRET_KEY`.

Reason:
**A rule with an exception is a list, and lists go stale.** The value of the
guard is not what it stops on any given day; it is that "which clients are
guarded?" has one answer. Restoring that is most of the point, and it is why the
fix is accompanied by a test that enumerates integrations rather than by a
comment.

**A guarded client and a retrying client are different concerns.** `_post`
creates payment intentions and charges saved cards. Nothing was added that
retries, and the test that says so is not decoration: an automatic second
attempt after a timeout would turn one payment request into two financial
operations. Retryability stays a *label* on `ProviderError` for a caller holding
an idempotency key to act on.

**Redirects stay off.** `GuardedTransport` judges the request it is handed, so a
client that followed redirects itself would take the second hop inside httpx —
below the guard, unresolved and unjudged. A public Paymob URL answering
`302 Location: http://169.254.169.254/` would then reach the metadata endpoint.
Paymob's API endpoints are JSON POSTs and do not redirect; if that ever changes,
the answer is a hand-written loop of guarded requests, which is what the
WhatsApp media download already does.

**A refused destination is not retryable, and that is the difference from a
timeout.** Nothing was sent, and pointing the same request at the same refused
destination produces the same answer, because the refusal is a statement about
where the request was aimed rather than about the network. Marking it retryable
would have a caller loop on its own configuration.

**`UnsafeUrlError` had to be caught.** It is deliberately not a `WaslaError`, so
uncaught it reaches the unhandled-error handler and becomes a 500 raised from
inside a route — the wrong report for "this deployment cannot safely reach its
payment provider". `GoogleOAuthClient.exchange` makes the same catch for the
same reason.

Consequences:
The regional hosts need no allow-list. `PAYMOB_REGION` selects between four
documented API hosts and the guard judges the address each resolves to at the
time of the request, which is the thing a list of names cannot do.

Nothing about the inbound side changed. Callback HMAC verification, event
deduplication, amount and currency checks and settlement are not HTTP clients
and are untouched; their tests are part of this change's regression set for
exactly that reason.

The log line for a refused destination names neither the address nor the host.
The refusal is the thing being probed for, so a log that described it would
become the oracle it exists to prevent.

---
## ADR-068 — Retryability Belongs to the Operation, Not Only to the Failure

Date:
2026-09-02

Status:
Accepted

Context:
A job on one of the three Redis queues had two outcomes: it succeeded, or it was
dead-lettered. There was no attempt count, no backoff and no classification, so
a document whose embedding call met a 502 was thrown away as decisively as a
document nobody could parse. The audit named this: "no exponential backoff and
no per-job attempt counter on the Redis queues… nothing drains or alerts on the
dead-letter list."

The obvious fix — retry everything a few times — is wrong here, and wrong in a
way that costs a customer rather than a developer. An agent turn ends by sending
a WhatsApp message, and the Cloud API takes no idempotency key; `WhatsAppClient`
already refuses to retry a timed-out send for exactly that reason. A generic
queue-level retry would undo that decision one layer up, re-running the whole
turn and sending a second answer to a question that already has one.

Decision:
Two independent judgements, and both have to say yes.

**The failure has a category.** `FailureCategory` is eleven values covering
everything the classifier recognises, and `RETRYABLE` is four of them:
`dependency_unavailable`, `provider_error`, `rate_limited`, `timeout`. Anything
else fails identically on the next attempt.

`unknown` is deliberately *not* retryable. An exception the classifier does not
recognise is one whose safety nobody has argued, and the honest response to an
unargued failure is to stop and show an operator rather than run it four more
times. Making a new failure retryable is a line in the map, not a default.

**The operation has a policy.** `IDEMPOTENT_RETRY` — five attempts, doubling
from two seconds to a ceiling of sixty, with jitter that only ever adds — is
carried by the ingestion and media workers, because re-ingesting replaces a
document's chunks and a file already read is not read again. The agent worker
carries `AGENT_RETRY` (three attempts) and narrows it to `NO_RETRY` the instant
`_TurnProgress.engaged` is set, which happens immediately before the HTTP client
is built.

That marker is the whole of this queue's retry safety in one expression. Before
it, the turn has loaded a workspace, read an allowance and looked up an agent —
all inside a transaction that rolls back, none of it visible outside the
process, all of it safe to repeat. After it, the turn may have reserved an
allowance, called the provider and sent a message, and no failure this worker
can catch distinguishes those from one that did not.

Consequences:
A transient blip on the agent queue is now retried instead of dead-lettered, and
a failure that might have sent a message still is not. The two cases are
distinguished by *where* they happened rather than by what was raised, which is
the only distinction that can be made honestly from an `except` block.

The jitter fraction is an argument rather than a `random()` call inside the
formula, so `delay_for` is a pure function and a test pins an exact delay
without patching `random` or watching a clock. `handle_failure` draws it when
the caller does not supply one.

Delays are scheduled in a Redis sorted set and promoted at the head of every
`reserve`. The `zrem` is the claim: two workers promoting the same entry at the
same instant both see it and only the one whose removal returns 1 pushes it, so
a retry cannot land on the pending list twice.

A queued entry is now a `JobEnvelope` carrying the payload as an opaque string
plus the attempt count, the original enqueue time and the last failure category.
`decode` accepts a bare payload as attempt 1, so a deploy that happens while
jobs are sitting in a queue does not strand them.

The three queues became one `ReliableQueue` with three namespaces. Retry
scheduling, attempt counting and dead-lettering are the kind of logic that goes
subtly wrong when written out three times, and everything that actually differs
between the queues is data.

---

## ADR-069 — The Worker's Metrics Travel Through Redis, Not a Second Listener

Date:
2026-09-02

Status:
Accepted

Context:
Metrics have to leave the process that produced them. For the API that is
trivial: it already serves HTTP, so each replica is its own scrape target, which
is the ordinary Prometheus model. The worker is the problem. It serves no HTTP
at all — its health probe is a *command* (`app/workers/health.py`) precisely
because of that — and yet it produces the numbers an operator most needs: job
outcomes, provider call results, everything about whether customer work is
getting done.

Decision:
The worker writes cross-process counters into Redis, one hash per metric with a
field per label combination, and the API renders them at scrape time.

Redis is already the cross-process channel for this pair: the worker writes
heartbeats there and a separate probe process reads them. Queue depths, retry
depths, dead-letter depths and heartbeat freshness are read live at scrape time
rather than published on a timer, because they are gauges of what is true now
and reading them is one command each.

Consequences:
The worker container gains no listening socket. That matters more than it
sounds: it holds the Meta access token, the OpenAI key and the Paymob secret,
and it currently accepts no inbound connection of any kind. Adding an HTTP
server to it to publish counters would trade a real reduction in attack surface
for a mechanism Redis already provides.

Counters are totals across replicas rather than per-replica. For queue work that
is the right shape — an operator asks how many agent jobs were dead-lettered,
not how many by which container.

A flushed or restored Redis resets them. A scraper handles that natively by
noticing the value fell, so nothing here has to preserve totals.

Two mechanisms exist rather than one, and the rule for which is which is
written at the top of `app/core/telemetry.py`: in-process for the API's own
request path, Redis for anything the worker produces. An HTTP request paying a
Redis round trip to be counted would be instrumentation taking part in the work.

The sink is module-level, set once per process at start-up, like the registry
beside it. The alternative was threading a Redis handle through
`WhatsAppClient`, `ResponsesClient` and every Paymob provider — none of which
has one, all of which would then take an argument used for nothing but counting.

---

## ADR-070 — The Scrape Endpoint Is Kept Off the Public Listener, Not Behind a Token

Date:
2026-09-02

Status:
Accepted

Context:
`/metrics` publishes operational shape: route names, request rates, queue
depths, provider error counts, which worker loops are alive. It carries no
customer data — `app/core/metrics.py` refuses an identifier as a label and a
test scans the whole rendered document for anything UUID-shaped — but it is
still not something to serve to the internet.

The reflex is a bearer token. Decision:

Decision:
No authentication on the endpoint. Three things stand between it and the
internet instead:

- The API container publishes no port; in `docker-compose.prod.yml` only nginx
  is reachable from outside the `internal` network.
- `nginx.conf` answers `404` for `/metrics` on the public listener rather than
  proxying it. Without that block the catch-all `location /` would forward it.
- `METRICS_ENABLED=false` removes it entirely, answering `404` — not `403`,
  because "this deployment serves no metrics" is the true answer and a `403`
  would confirm the endpoint exists.

Consequences:
A shared bearer token was rejected on its merits. Every scraper in a deployment
would hold the same one; it would have to be distributed to whatever collects
metrics; and it would protect a document that by construction carries nothing
worth stealing. A credential whose loss costs nothing is a credential that gets
treated as if losing it costs nothing, and it would then be one more secret in
the deployment inventory to rotate and to leak.

The access control is the deployment topology, which is the same access control
everything else the API serves on port 8000 already relies on. Making that
explicit — rather than leaving `/metrics` to be caught by nginx's `location /`
— is what this decision actually buys.

The endpoint is unversioned and excluded from the OpenAPI schema. A scrape path
is part of the deployment's shape rather than of the product's API, and putting
it under `/api/v1` would place it behind the public proxy's catch-all instead of
beside the paths nginx already treats specially.

`METRICS_ENABLED` is mapped in the deployment drift guard to both processes: the
API serves the exposition and the worker writes the counters it renders, so a
deployment that set it on one would silently publish half the signals.

---

## ADR-071 — Dead-Letter Replay Is a Command, and Refuses the Agent Queue

Date:
2026-09-02

Status:
Accepted

Context:
Once jobs stop being retried they have to go somewhere an operator can see, and
there has to be a way back out. The question is what that way looks like.

Decision:
`python -m app.workers.queues`, reachable through the image's `queues`
entrypoint command: `status`, `dead-letters <queue>`, `replay <queue>`. No HTTP
endpoint, and replay is never automatic.

`replay` refuses the agent queue unless `--force` is passed.

Consequences:
An HTTP endpoint for replay would need a platform role, a rate limit, an audit
trail and an answer to "what may a tenant replay" — and none of that is worth
building before anybody has needed it once. A command reachable only by whoever
can already exec into the worker container has exactly the audience this should
have.

Automatic replay is refused for the same reason automatic retry is bounded: a
loop that decided on its own to re-run dead-lettered work would turn a provider
outage into the same jobs failing round and round for ever, which is the
behaviour the attempt ceiling exists to prevent.

The agent refusal is the same idempotency argument as ADR-068, one layer up.
Ingestion and media are safe to replay; an agent turn ends in a message that
carries no idempotency key. `--force` exists because an operator who has read
the conversation may know better than the rule, and the refusal says so rather
than pretending the operation is impossible.

Replayed jobs go back as fresh first attempts. The old attempt count is what
said the job had run out of budget, and an operator replaying it has decided
that reason is gone; carrying the count forward would dead-letter it again on
the first failure without giving it the retry that was being asked for.

Dead-letter records survive the replay. A replayed job that fails again writes a
*new* record, and comparing the two is how an operator learns whether the replay
changed anything — which deleting the original would take away.

A dead-letter record carries the job type, the workspace, the attempt count, the
first and last attempt times, and a failure *category*. Never an exception
`repr`: provider error text can echo a customer's phone number or a fragment of
the request, and a dead-letter list outlives the incident and is read by whoever
is on call rather than by whoever wrote the code.

---

## ADR-072 — The Metrics Registry Is Written Here, So the Label Guard Can Be

Date:
2026-09-02

Status:
Accepted

Context:
Wasla needed a metrics layer. The default answer is `prometheus_client`: small,
ubiquitous, well tested.

Decision:
`app/core/metrics.py` implements counters, gauges, histograms and Prometheus
text exposition 0.0.4 directly, for the same reason the OpenAI integration is
written here rather than pulled in (ADR-013): the surface actually used is
small, well specified and stable.

The deciding factor was not the dependency. It was that a metrics library will
happily accept `tenant_id` as a label.

Consequences:
`_reject_unbounded` refuses an identifier-shaped label value at the moment a
sample is recorded — a UUID in any spelling, anything containing `@`, a
phone-shaped run of digits, a value longer than 96 characters. Label *names* are
fixed at declaration, so a sample carrying one the metric did not declare is
refused too.

That guard is the whole justification. A `tenant_id` label does not leak a
workspace's data; it multiplies every series by the number of workspaces until
the scraper falls over, weeks after the line was written, with nothing pointing
back at the line. The failure is silent, delayed and expensive, which is exactly
the shape that has to be made impossible in code rather than in review.

It **raises**. Every call site in the application reaches metrics through
`app.core.telemetry`, which swallows — so the guard is provable in a test and
can never fail a request. `tests/integration/test_metrics_endpoint.py` breaks
the recorder outright and asserts the request it was measuring is still served.

The exposition format is the interoperable one: an OpenTelemetry collector,
Grafana Agent, VictoriaMetrics or Prometheus itself all read it, so nothing here
commits the deployment to a particular monitoring stack.

A real bug this bought: the first `Histogram.render` summed the bucket counts a
second time, because `observe` already increments every bucket a value falls
under. It was caught by a test asserting the cumulative-and-total invariant
rather than an example, which is the test that stays true when the buckets
change.

---

## ADR-073 — A Backup Is Not a Script, It Is a Restore That Happened

Date:
2026-09-02

Status:
Accepted

Context:
The runbook said, in as many words, that there was no backup system and that
`postgres-data` was a Docker volume. The audit listed "backups and a rehearsed
restore" as blocking a real launch, with the note that a documented drill was
required rather than a unit test.

Decision:
`scripts/backup_postgres.sh` and `scripts/restore_postgres.sh`, a one-shot
`backup` Compose service behind a profile, host-scheduled by cron, and a restore
drill executed against real PostgreSQL 16 with pgvector before any of it was
committed. `docs/BACKUP.md` records the drill, including its output.

The restore script **verifies**: the schema has tables, `vector` and `pgcrypto`
came back, `alembic_version` is populated and matches `WASLA_EXPECTED_HEAD` if
set, and representative rows can be counted. The drill goes one step further and
reads the restored database through the application's own ORM.

Consequences:
The verification step is what makes this a procedure rather than a `pg_restore`
invocation. A dump that restores into a database the application cannot query is
not a backup, it is a file — and the pgvector check is the concrete version of
that: `document_chunks.embedding` is a `vector(1536)`, and a restore that lost
the extension would fail on that table and nowhere else.

The target database is always named. There is deliberately no "restore into the
configured database" path; overwriting the database `DATABASE_URL` names needs
`WASLA_RESTORE_ALLOW_PRODUCTION=yes`, an opt-in that cannot be reached by
leaving an argument off. The one thing a restore script must never do is the
destructive thing by accident.

Retention prunes only after a successful dump, and each dump is read back with
`pg_restore --list` before it is believed. A failed run cannot delete the last
good backup, and a truncated artefact that looks like a backup is worse than no
backup.

The password never reaches a command line or the output. It is exported into the
process environment and nothing echoes it, so `ps` on a shared host shows the
host, the user and the database name and no secret. This is asserted by a test
that runs the script with a password in `DATABASE_URL` and greps both streams.

**Redis is deliberately not backed up.** Queued work is a message answered late
rather than never — the message itself is in PostgreSQL. The one entry worth
thinking about is the refresh-token denylist, whose value is entirely in being
current, and `users.token_version` in PostgreSQL is the revocation mechanism
that actually survives.

**Media is not backed up, and the gap is stated rather than papered over.**
Attachments live on one host's volume; losing it loses them, and no amount of
`pg_dump` changes that. Object storage behind the existing `MediaStorage`
protocol is the fix and it is P2.

The scripts run from the *database* image, not the application one. `pg_dump`
has to match the server's major version and the image that certainly does is the
one running the server.

---
## ADR-074 — A Reservation Has a Lease, and a Crash Has a Stage

Date:
2026-09-02

Status:
Accepted

Context:
P1-C left one gap and named it: "a job reserved by a worker that dies remains
in-flight until an operator moves it." Reproduced before anything was changed —
a reserved job was still on the in-flight list after a simulated thirty days,
invisible to `pending`, `delayed` and `failed` alike, with no method on the
queue capable of recovering it.

That is not an observability problem. A stranded job is not a failure anybody
can see; it is an absence. The queue looked healthy the whole time.

The obvious fix — expire in-flight entries by age and requeue them — is wrong
here for the same reason a blanket retry was wrong in ADR-068. An agent turn
ends in a WhatsApp send that carries no idempotency key. A worker can die at any
instruction, including the one after Meta accepted the message, and a reaper
that requeued on age alone would send a customer a second answer to a question
that already had one.

Decision:
Three pieces, and the third is the one that makes the other two safe.

**A reservation, recorded in Redis.** `<namespace>:reservations` is a hash
keyed on the in-flight payload, holding the worker that took it, when, until
when, and how far it had got. An in-flight entry used to *be* the whole
reservation, which is why nothing could be asked about it.

**A lease that is renewed, not merely long.** Two minutes, refreshed by the
holding process every third of that. A lease without renewal forces a choice
between a timeout long enough to cover the longest job anybody might run — an
hour to notice a dead worker — and one short enough to notice quickly, which
gets stolen out from under a worker still using it. Renewal removes the choice:
the timeout can be short because a living process keeps saying so.

**A stage, written before the provider is engaged.** `_TurnProgress.engaged`
already existed and was in memory, which is exactly no use to a reaper looking
at a process that no longer exists. `mark_engaged` now writes that transition
to the reservation *before* the HTTP client is built, so the fact outlives the
process that knew it. Recovery then classifies:

    stage RESERVED   -> nothing left the process   -> requeue
    stage ENGAGED    -> a message may have been sent -> quarantine
    stage UNKNOWN    -> nobody recorded it        -> quarantine

on a queue that is not idempotent, and requeues in every case on one that is —
because re-ingesting a document replaces its chunks and a file already read is
not read again. That is a per-queue `idempotent` flag rather than a list the
reaper carries, so a new queue declares its own answer.

Consequences:
**A crash spends an attempt.** A recovered job returns as `next_attempt`
carrying its history, so a job that kills a worker every time exhausts its
budget rather than looping for ever, and one already on its last attempt is
quarantined rather than given a hidden extra one. Both are tested as
properties rather than examples.

**Recovery is idempotent by the mechanism the rest of the module already
uses.** `LREM` returns 1 for exactly one caller, so two reapers looking at the
same expired entry produce one outcome between them. Proving that needed a test
that holds both *at the claim* — an earlier version paused them inside the
enumeration and proved nothing, because the first through deletes the
reservation record and the second then adopts the entry instead of racing for
it.

**An in-flight entry with no reservation is adopted, not recovered.** That is
the crash in the microseconds between `BLMOVE` and the `HSET`, and giving it a
lease starts the clock so the next pass judges it by the same rule. Recovering
it on the spot would race a worker that is reserving right now.

`recovery` is a worker kind in `ALL_KINDS`. It is the only loop that does
nothing for its own queue — it reclaims what other processes were holding — so
a deployment running it nowhere has no crash recovery at all, and leaving it
out should take a deliberate act.

**What this does not detect.** A wedged event loop keeps renewing its leases,
because renewal asserts what the heartbeat asserts: the process is up and
scheduling. Every loop here is I/O-bound async, so a blocked one is a bug
rather than a state — but it is a bug this design cannot see.

---

## ADR-075 — A Backup Is Not Done Until It Has Left the Host

Date:
2026-09-02

Status:
Accepted

Context:
ADR-073 established that a backup is a restore that happened, and proved one.
What it did not establish was whether a real deployment would ever *take* those
backups, or whether they would survive the thing they exist for. The schedule
was a documented cron line rather than a shipped unit; the destination was a
directory on the host running the database; and the freshness signal was going
to be the age of the newest file in that directory.

That last one is the trap. A deployment whose `pg_dump` succeeds nightly and
whose upload has been failing for a week has plenty of dumps and no recovery
point — and "newest file in `BACKUP_DIR`" calls it healthy.

Decision:
**A run succeeds when the artifact is verified at an off-host destination**,
and not before. `backup_postgres.sh` dumps, validates with
`pg_restore --list`, uploads through `scripts/upload_backup.sh`, has the store
confirm the object's size, and only then advances the recorded last success.
Anything that stops earlier leaves the previous success where it was.

**One backend, which is not one provider.** `aws s3` with an optional
`BACKUP_S3_ENDPOINT_URL` reaches AWS, MinIO, Cloudflare R2, Wasabi, Backblaze
B2 and Ceph, so a single implementation covers every object store a deployment
is likely to choose without this repository choosing one. `BACKUP_DESTINATION=none`
is refused rather than skipped.

**A deployment that needs something else replaces the script.** A file
boundary, deliberately, rather than a `BACKUP_UPLOAD_COMMAND` string something
would have to `eval` — nothing here ever hands attacker-influenced text to a
shell.

**The freshness signal is a file, because it has to be.** The backup runs in
its own container and exits; an in-memory counter dies with it. So it writes a
small JSON status — outcome, last success, artifact name, byte count,
destination kind, failure count, failed stage — and the API mounts that
**read-only** and publishes `wasla_backup_age_seconds` from it. Nothing in the
file is a credential or a bucket name: it is exactly the sort of thing that
gets pasted into a support ticket.

**A shipped systemd timer**, not a documented cron line. `Persistent=true`, so
a host that was down at 02:17 runs the backup when it comes back rather than
skipping the day and silently doubling the recovery window.

Consequences:
The backup runs in its own image (`Dockerfile.backup`): the `pgvector` base for
a `pg_dump` that matches the server's major version, plus `awscli` for the
upload. Putting `postgresql-client` in the application image instead would add
it to every container serving traffic for the benefit of a process that runs
once a day. The **restore** script ships in that image too — on the day
somebody needs it, the application image may not build and the repository may
not be reachable, and what certainly exists is whatever was pulled to run last
night's backup. The drill found that missing.

**Only the backup container holds object-store credentials.** A compromised API
or worker must not be able to delete the database *and* every copy of it, and
the deployment drift guard now asserts both directions of that.

Two retentions with different owners. Local staging is pruned by this script
after the upload succeeds; what the object store keeps is a lifecycle rule
there, which outlives this host, survives a bug in a shell script, and does not
require giving the uploader delete permission on the bucket.

The disaster drill destroys the staging volume before restoring, so what it
proves is the remote copy. It ran against MinIO over the S3 API — the same
client and the same protocol as a real provider, and not that provider's IAM,
TLS chain or rate limits, which `docs/BACKUP.md` says plainly.

No RPO or RTO is claimed. What the schedule *implies* is written down as an
observed fact; adopting a target means measuring a restore at production scale,
and there is no production.

## ADR-076 — A File Is What Its Bytes Are, Not What Its Sender Called It

Date:
2026-09-02

Status:
Accepted

Context:
Every media type in this system arrived as a string somebody else wrote.
`file.content_type` from a browser on the upload route, and `mime_type` from
Meta's media descriptor on the download path. Both were believed, and both
decided real behaviour: which of Meta's four attachment kinds a file was sent
as, whether the media reader handed it to a vision model or a transcriber, what
went into the `mime_type` column, and what `Content-Type` it was served back
with.

Worse, the outbound check was a family prefix. `_whatsapp_kind` read
`mime_type.split("/")[0]` and mapped `image`, `audio` and `video` straight
through, so `image/svg+xml` was an image, and so was any invented
`image/x-whatever`. Nothing anywhere opened the file (SEC-09).

The exploitable shape is narrow but real: a PDF, an HTML page or an archive
uploaded as `image/jpeg` was accepted, uploaded to Meta as an image, stored as
an image and served back to a colleague with `Content-Type: image/jpeg`. It was
kept out of the High band only by `Content-Disposition: attachment` and
`nosniff`, which are the controls that stop the *browser* acting on the lie —
not controls that stop the lie.

Decision:
**The claim is a hint. The bytes are the answer.** `app/core/media_types.py`
identifies a file from a bounded prefix of its own content and returns a
canonical type, and everything downstream uses that: what Meta is told, what
the reader routes on, what lands in the database, what is served back.

**An exact allowlist, no families.** `CANONICAL_TYPES` enumerates every type
this product supports, derived from what the reader can actually read and what
a colleague can actually send. There is no wildcard left to widen, and
`image/svg+xml` — a script that a browser will execute given half a chance — is
not in it.

**A signature table, not libmagic.** `python-magic` needs a system package in
the runtime image and a second thing to patch. The supported set here is small
and fixed, so a table for exactly those formats is smaller than the dependency,
has no deployment story, and is tested exhaustively. The cost is stated rather
than hidden: an unusual-but-valid file of a supported type whose signature the
table does not recognise is refused. That is the direction to fail in.

**Containers that genuinely carry two things narrow to two.** Matroska is audio
or video with one signature, and an OLE2 compound document is Word or Excel; in
both cases detection narrows to the pair and the *claim* picks within it. That
is the only thing a claim is allowed to do, and it can never widen the set.

**A conflict is a refusal, not a correction.** Silently relabelling a file whose
declared type contradicts its content would carry on with something that is
either a broken client or an attempt, and would throw away the evidence. On the
upload route it is a 400; on the download path it is `SKIPPED`, because no
retry turns those bytes into the announced type.

**Absent is not conflicting.** A missing header and `application/octet-stream`
say the same thing, and the bytes decide alone. Where detection narrows to a
pair there is usually no honest way to choose, and the file is refused — but
text is the exception, and the exception is the point: `text/plain` and
`text/csv` take the same route through extraction, are the same class, and are
both served as an attachment that is never rendered, so the distinction has no
consequence and picking the conservative half of it costs nothing. Refusing a
plain-text attachment for want of a header somebody's client did not send would
cost a customer their file to settle a question that changes nothing.

**The cap is enforced during the read.** `fetch_media` now takes a required
`max_bytes` and streams, abandoning the body mid-chunk when it passes. A
buffered fetch learns a file was too big only once the process is holding it,
which makes the limit a description of what already happened. The upload route
reads in chunks for the same reason.

Consequences:
Detection answers "are these bytes a supported container of a known format?".
It does **not** prove the file is harmless: a valid JPEG can carry a decoder
exploit, a valid PDF can carry JavaScript, and a polyglot can be a legitimate
JPEG and a legitimate ZIP at once. Nothing here scans for malware and nothing
here should be described as if it did. What it removes is the class where a
file is processed and served as a type it is not.

Two consequences a reader should expect. Bytes that decode as text are
`text/plain`, which means an HTML file or an SVG **can** be stored — as text,
served as text, with the disposition and `nosniff` that were always there. And
the download handler serves the stored type only if it is canonical: rows
written before this ADR hold whatever a caller claimed, and echoing one back
would keep the defect alive for every file already in the store.

Meta's own format support is narrower than this table in places. A file Meta
will not carry comes back as a recorded rejection on the message rather than as
a guess made locally, which is the same posture every other send already takes.

## ADR-077 — Media Belongs in an Object Store, Signed Here

Date:
2026-09-02

Status:
Accepted

Context:
ADR-023 named the storage boundary and shipped one implementation behind it:
local disk. That was always a stated limitation rather than a design. It
requires the API and the worker to share a volume, which means one host — and
one host is a single point at which every attachment every workspace ever
received disappears, with the PostgreSQL backup carrying none of it. The audit
called local-disk media a hard single-host ceiling and, separately, a disk-full
incident waiting to happen.

Decision:
**An S3-compatible backend behind the existing `MediaStorage` protocol**, chosen
by `MEDIA_STORAGE_BACKEND`. Local disk stays for development and is still the
default; nothing about the interface, the key format or any caller changes.

**One protocol, not one provider**, following ADR-075. AWS S3, MinIO, Cloudflare
R2, Wasabi, Backblaze B2 and Ceph all speak the S3 object API, so one
implementation reaches any of them and this repository chooses none.

**The requests are signed here rather than by `boto3`.** The SDK is synchronous,
so every `put` and `get` would cross a thread boundary in an application that is
asynchronous end to end; it is a large addition to a deliberately small runtime
image; and it brings its own retry, timeout and endpoint-resolution behaviour
that would have to be pinned to match what every other client here does. The
four operations this needs — PUT, GET, DELETE and HEAD on one object — are the
simplest possible use of SigV4: no multipart, no pagination, no session tokens.
The drill against a real MinIO is what proves it, and a signing bug is not
subtle: the store answers 403 and nothing works.

**This client is deliberately not `build_guarded_client`.** That guard exists
because integration clients fetch URLs arriving in somebody else's response, and
the worker sits inside the deployment network. An object store is not in that
class: its endpoint comes from configuration and from nowhere else, and
`http://minio:9000` is the correct value for a self-hosted stack — exactly as
`DATABASE_URL` and `REDIS_URL` point at private addresses by design. Guarding it
would break the ordinary deployment while protecting against nothing.
`tests/unit/test_outbound_pinning.py` asserts the exemption and its reason
rather than leaving it in a comment.

**Fail closed, in every environment including `test`.** Selecting `s3` with an
incomplete configuration refuses to start. A silent fall back to local disk
would give the API and the worker each their own copy on their own container,
every download would be a coin toss, and nothing anywhere would say why.

**A different credential from the backups.** `MEDIA_S3_*` rather than the
`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` pair the backup container holds.
Media storage hands the API and the worker an object-store credential for the
first time, and the property that keeps ADR-075 true is that it is a *different*
bucket under a *different* key: a compromised application container still cannot
reach the copies of the database. The deployment guard asserts both directions,
including that the backup service holds no media credential — the container
whose job is deleting old files must not have every customer attachment in its
blast radius.

**Private, with no way to ask otherwise.** No ACL header is ever sent, no
presigned URL is ever produced, and a test asserts that over the module's code
with its comments and strings stripped, because the property is "never, on any
path" and the way it stops being true is a branch nothing exercises. Bytes reach
a colleague by being streamed through the authenticated API.

Consequences:
Keys are unchanged — `{tenant}/{year}/{month}/{uuid}{ext}` from the same
`build_key` — so a key written by one backend is a key the other can read, and
migrating is copying objects rather than rewriting rows. The key is validated
against the same pattern on the way out of both, because a key read back from a
database row is input whatever wrote it.

**A key prefix is a layout, not a boundary.** Tenant isolation is the scoped
repository, and nothing about object storage changes that; the isolation tests
run against both backends for exactly that reason.

Storage errors are translated at the adapter. A caller gets `StorageError`,
whose message names no infrastructure at all; an operator gets a log line with
the operation and the status code, and never the bucket, the endpoint, the key,
the credential or the store's own error body — which a misconfigured gateway
will happily echo request headers into.

The object-store tests skip without `TEST_S3_ENDPOINT_URL`, following the
convention the PostgreSQL suite already uses. `docker compose --profile
objectstore up -d minio` is enough to make them run, and they are worth running:
mocking a `boto` call proves nothing about a signature.

## ADR-078 — Retention Deletes the File and Keeps the Record

Date:
2026-09-02

Status:
Accepted

Context:
`MediaStorage.delete` existed from the day the interface was written and no
caller ever invoked it. Nothing swept the store, so it grew monotonically — on
a single host that is a disk-full incident with no warning, and it takes the API
and the worker down together because they share the volume (BUG-006). Object
storage removes the disk-full failure and does nothing about the growth; a
bucket that only ever accumulates is a bill that only ever rises, and a set of
customer photographs that is kept for ever by accident rather than by policy.

Decision:
**The file goes, the row stays.** `message_media.transcript` holds what Wasla
concluded a photograph or a voice note said. That is conversation history: it is
what the agent was shown and what a colleague reading the thread sees, and
deleting it would silently rewrite the record of a conversation. Retention
removes the copy of the original bytes and leaves a row that says plainly there
was a file and that it was removed.

**Zero is the default, and it means "keep everything".** How long a business
keeps what its customers sent it is not a decision this code can make. Any
number here would be invented, and an invented number that deletes customer data
is worse than no sweep at all. `MEDIA_RETENTION_DAYS` is what a deployment sets
when it has decided.

**The claim is committed before the object is touched.** Removing an object and
clearing the column that points at it are writes to two systems, and no
transaction spans both. Both orders fail, and they fail differently:

- delete then commit → the commit fails and the row points confidently at a file
  that is gone, indistinguishable from a broken store;
- commit then delete → the delete fails and nothing anywhere remembers the
  object exists. A permanent orphan no query can find.

So `purge_started_at` is set and committed first. Set with `storage_key` still
present means "being removed, and may or may not still be there"; a pass that
dies anywhere leaves that state, and the next pass deletes again — a no-op on an
object already gone, in both backends — and finishes. The cost is a window in
which a row says a file is going and the file is still readable, which is the
right way round: briefly serving an attachment that was due for deletion is a
smaller failure than telling somebody a file is there when it is not.

**A reconciliation pass, separate from the age query.** A claimed row can
outlive its own eligibility: raise `MEDIA_RETENTION_DAYS` after a failed sweep
and the age query stops selecting the rows it left half-done, which would strand
them for ever with their objects still in the store. Reconciliation runs first
each pass, so work already decided is finished before more is taken on.

**A poll, not a queue.** Enqueueing one job per file would put the deletion of
customer data behind the replay command, where an operator could re-run a
dead-lettered purge weeks later against a row since re-populated. The claim in
the database is a better record of intent than a job payload, it survives Redis
entirely, and resuming after a crash is a query rather than a recovery
mechanism — the same reasoning as the billing sweep (ADR-022).

Consequences:
One nullable column and one partial index (migration 0038), reversible, and a
no-op for a deployment that never sets a retention period.

A purged file answers 404 with the reason rather than failing as a storage
error. "Deleted on purpose" and "the store is unavailable" are different
sentences, a colleague acts on them differently, and only the row can tell them
apart.

**What is deliberately not built: a bucket-listing orphan sweep.** The
reverse direction — an object with no row referencing it — cannot be found
without listing the store and deciding from age, and a sweep on that rule
eventually deletes a live file whose row it failed to read. That remains true
and is now structural rather than a resolution (ADR-087).

One narrow orphan was left open here and is **closed by ADR-087**:
`MediaService.download` wrote the object and then committed the row, so a
transaction that failed after the write left an object nothing referenced. It
was invisible to every query in this module, and closing it needed a durable
intent written *before* the object. That intent turned out to be four columns on
the row that already exists rather than the second table this paragraph
anticipated, and the failure was reproduced against a real store before it was
fixed rather than remaining one nobody had observed.

`wasla_media_retention_total` carries one label with three fixed values —
`purged`, `failed`, `pending` — and no tenant, media id, filename or key
anywhere near it. `pending` is the one to alert on: a store refusing deletions
is otherwise invisible, because the rows are claimed, the sweep reports itself
as having run, and the volume simply does not shrink.

**On a versioned bucket, deleted does not mean gone.** A delete leaves a delete
marker and the previous versions remain until the bucket's own lifecycle rule
expires them. What retention guarantees is that the object is no longer
retrievable through Wasla; making it unrecoverable is a rule on the bucket, and
`docs/MEDIA.md` says so rather than letting the word "deleted" imply more than
it should.

## ADR-079 — An Approximate Index Is Three Decisions, and Two of Them Are Not the Index

**Context.** `document_chunks.embedding` had no index. Every knowledge search
computed a cosine distance for each retrievable chunk in the workspace and
sorted the lot, which the P2 audit named as the single largest scaling blocker
on the hottest path. The obvious fix is one line of DDL.

Measured on 77,000 chunks across 36 workspaces (PostgreSQL 16.14, pgvector
0.8.6), that one line makes retrieval **worse**.

**Decision.** Build an HNSW index with `vector_cosine_ops`, and set two
PostgreSQL parameters per retrieval query without which it is not usable.

**Why HNSW and not IVFFlat.** IVFFlat trains its lists against the rows present
at build time. A knowledge base is empty when a workspace signs up and fills up
over months, so an IVFFlat index built by a migration is trained on nothing and
stays that way until somebody reindexes — and "somebody reindexes" is an
operational commitment, not a design. HNSW has no training step: it is correct
on an empty table and stays correct as one fills. Defaults for `m` and
`ef_construction` were kept because nothing measured argued for changing them,
and both cost build time on the table this system writes to most.

**Why the opclass is not a detail.** `KnowledgeRepository.search` orders by
`<=>`. An index built with `vector_l2_ops` is created, occupies the same 597MB,
appears in `pg_indexes`, and is never once considered by the planner. Retrieval
stays exactly as slow as it was and nothing anywhere says so. The suite asserts
the opclass against `pg_opclass`, and the plan test fails too when it is wrong —
which is the actual proof, because the catalogue looks the same either way.

**`hnsw.iterative_scan = strict_order`, or the index answers with silence.**
pgvector indexes one column, so the tenant, knowledge-base and READY filters
are post-filters on the approximate path. By default the scan visits
`ef_search` candidates in global distance order, discards those belonging to
other workspaces, and answers with whatever survived. For a workspace holding a
small share of the corpus that is reliably nothing: a 200-chunk workspace in a
32,000-chunk table returned **zero passages out of five**. The agent was then
told, as far as it could tell truthfully, that the knowledge base had no answer
— a query that succeeded, documents that were present, and a customer told "I
do not have that information". `strict_order` makes the scan resume until it has
the rows it was asked for, and hands them back in distance order, which is what
the query's `ORDER BY` promises. `relaxed_order` is faster and does not promise
that.

**`plan_cache_mode = force_custom_plan`, or the index is abandoned after five
queries.** The retrieval statement is prepared once per pooled connection.
PostgreSQL builds custom plans for five executions, then compares a generic plan
and keeps it if it estimates cheaper. A generic plan cannot know which workspace
is asking, so it estimates the tenant filter from the average workspace, decides
a nested loop over every document is cheap, and holds that opinion for the life
of the connection. Measured through the repository on a 45,000-chunk workspace:
searches one to five took 7ms, and every search after that took 250ms. Same
query, same connection, same data — run often enough. This trap pre-dates the
index and was costing 250ms against a 190ms exact scan; with the index available
the generic plan is worse still, because the ANN scan it declines is the one
that would have taken 8ms.

Scoped to this query rather than set on the engine. Every query in this system
filters by `tenant_id` and workspace sizes vary by two orders of magnitude, so
the same trap plausibly waits elsewhere — but "plausibly" is not a measurement,
and turning off generic plans platform-wide on a hunch is how a performance fix
becomes a performance regression somewhere nobody was looking.

**What is deliberately not built: a size threshold in the repository.** The
planner's cost crossover sits at roughly 26,000 retrievable chunks in one
workspace. Below it the exact scan is chosen, and for the 200-chunk workspace
that is right by a factor of 36 — forcing the approximate path there costs 54ms
against 1.5ms, because the scan spends its whole budget discarding other
workspaces' vectors. Above it the approximate index is chosen, and the exact
scan it replaces was growing linearly with no ceiling. Between roughly 3,000 and
26,000 chunks the planner keeps the exact scan where the approximate one would
have been faster, and that is accepted: the alternative is application code
choosing between two query shapes from a row count, where a wrong threshold is a
silent retrieval-quality regression rather than a query somebody notices is slow.

**Consequences.** Retrieval on the largest measured workspace goes from 236ms to
7.9ms. Small workspaces pay 0.7ms for the one round trip that carries both
settings, and get complete results in exchange. Recall at that scale is 1.000
against the exact answer. The index is 597MB per 77,000 chunks and takes ~14
minutes to build, so migration 0039 builds it `CONCURRENTLY` in an Alembic
autocommit block — a plain `CREATE INDEX` would block document ingestion
platform-wide for the duration. A failed concurrent build leaves an invalid
index behind, so the migration drops by name before creating: a retry must build
rather than adopt something half-finished.

## ADR-080 — A Turn Gives the Connection Back Before It Waits

**Context.** One session spanned an agent turn and the provider was called
inside it, which `app/workers/ai_worker.py` disclosed in its own module
docstring rather than hiding. A pooled connection was therefore held for the
length of an inference, so the number of turns a worker process could run at
once was `pool_size + max_overflow` — 15 by default — regardless of how deep the
queue was. The P2 audit ranked it second behind the missing vector index.

The reason it was written that way is real: tools mutate rows during the round
loop, so the session was the consistency boundary for the turn, and the stated
alternative — writing through a second session — would have let a handoff commit
while the reply explaining it did not.

**Decision.** `AgentOrchestrator` ends its transaction and hands the connection
back before every provider call, and before every per-round reservation. The
primitive is `app.db.session.released`, which is a commit and says so: SQLAlchemy
returns a connection to the pool when a transaction ends, and nothing less than
ending it releases anything.

**Why committing at those points is not the failure the old comment feared.**
The feared shape was a second session writing concurrently with the first. This
is one session, committing at boundaries where what is staged is finished work:

- Before the *first* inference nothing is staged. The phase above only reads,
  and the sentiment assessment — the one thing before it that writes — releases
  and commits its own reading, which is a unit of its own with its own paid
  provider call and its own meter.
- Before a *later* inference what is staged is the completed work of the
  previous round's tools. A tool has run and either succeeded or reported its
  failure to the model; there is no half-written state at that line.
- A handoff can never be caught mid-commit, because `handoff_to_human` breaks
  the loop. No reply is ever composed after a committed handoff, which is what
  the original concern was actually about.

**What it costs, and it is a real cost.** A turn is no longer one transaction.
A turn that dies partway now leaves the work it finished instead of none of it.
That is the better direction for this queue specifically: it is `NO_RETRY` once
the provider is engaged (ADR-068), so a rolled-back lead is a lead nobody will
ask the customer for again.

**A commit ends a snapshot, so state has to be read again.** Between the
reservation and the reply the world can move, and exactly one thing that moves
changes the right answer: a colleague taking the conversation. `_taken_over`
re-reads `conversations.mode` as a scalar column before the orchestrator offers
a reply — a scalar and not a repository fetch, because the row is already in the
identity map and a `select` returning the mapped object hands back the instance
with the attributes it was loaded with, which is the stale value the re-read
exists to avoid. The reply is discarded rather than sent, and the tokens are
still metered, because the inference happened.

The other candidates were checked and need nothing. The allowance is
re-resolved every round already: `_reservation` builds a fresh
`EntitlementService` on a fresh session per round, so a subscription suspended
mid-turn is seen by the next round — falling back to the default plan's limits
rather than to a lockout, which is the existing policy and is now tested.
Agent configuration is deliberately *not* re-read: the turn was authorised under
the configuration it loaded, and swapping a system prompt between rounds of one
conversation would be worse than using a snapshot.

**The reservation moved inside the released block, and that ordering is load-
bearing.** `consume` holds an advisory lock until its transaction ends, so it
gets a session of its own — which means two sessions want connections at the
same moment. Asking for the second while the turn still holds the first needs
two connections from a pool that may have one, and on a pool of one it
deadlocks. Releasing first makes the peak one connection instead of two.

**What is deliberately not built: a separate pool for agent turns.** It was the
audit's alternative suggestion and it treats the symptom. A dedicated pool still
holds a connection across an inference; it just holds it somewhere else, and it
adds a second pool to size, monitor and get wrong.

**Consequences.** Proved rather than argued, in
`tests/integration/test_provider_session_lifetime.py`: two turns are inside the
provider call simultaneously through a pool of exactly one connection with no
overflow, and the pool's own checkout count is zero while they wait. A control
test asserts the pool really is one connection, so the proof cannot pass
vacuously. Moving the call back inside the transaction makes that test fail with
`QueuePool limit of size 1 overflow 0 reached`, and makes a unit test fail on the
commit/respond ordering — which is the cheap version of the same guard.

The WhatsApp send is left inside the transaction on purpose. It is not the same
boundary: the message row is flushed before the call so an attempt exists as a
row whatever happens next, and that is the quarantine design ADR-074 depends on.

## ADR-081 — usage_events Got an Index, Not a Rollup, and the Reason Is a Number

**Context.** The P2 audit ranked `usage_events` fourth: append-only,
unpartitioned, and the aggregate behind every entitlement check. The obvious
answers are a rollup table or time partitioning, and both are substantial.

**Decision.** Carry `quantity` and `unit` as INCLUDE columns on
`ix_usage_events_tenant_id_event_type_occurred_at`, and build neither a rollup
nor partitions. Raw events stay the only source of truth for money.

**What was measured.** 3.9 million events across 50 workspaces over nine
months, shaped from the plans the product sells — one workspace at the Business
tier's volume, a middle cohort, a long tail. Four query shapes, taken from the
repositories rather than invented:

| query | 1.3M rows | 3.9M rows |
| --- | --- | --- |
| entitlement period check | 8.8ms | 9.4ms |
| workspace dashboard totals | 20ms | 33ms |
| workspace daily series | 63ms | 66ms |
| platform `by_tenant` | 64ms | **172ms** |

**The hottest query does not have a growth problem, and that was the surprise.**
`_period_usage` sums one meter over one workspace's current billing period, and
the number of rows in that sum is bounded by *the plan limit*, not by the size
of the table: a workspace that has spent its 25,000 AI requests stops making
them. So it scanned 26,035 rows at 1.3M and 26,035 rows at 3.9M, and the
timing barely moved. The audit's framing — "at platform scale this table
dominates" — is right about the table and wrong about this query.

What it did have was a heap visit per row, to read two narrow columns it could
have been handed: 219 index buffers and 916 heap buffers to add up numbers.
INCLUDE turns it into an `Index Only Scan` with `Heap Fetches: 0` on a
committed, vacuumed table — 9.4ms to 7.1ms, with the other three shapes flat.
That matters more than 2ms sounds like, because `consume` runs this query while
holding the workspace's advisory lock, so it is time every other conversation in
that workspace spends waiting.

There is a second reason, visible only in a cold cache. On a 1.3GB table that no
longer fits in `shared_buffers`, the same 26,035-row check measured **50ms**,
because the heap pages it needed had been evicted. Row count is bounded by the
plan; page residency is bounded by nothing. An index-only scan reads a few
hundred pages of a small hot index and is indifferent to how large the table
has grown around it.

**Why not a rollup.** The one query that grows without bound is the platform
`by_tenant` aggregate: 64ms to 172ms for a 3× table, a parallel sequential scan
because a month of a nine-month table is not selective enough for the
`occurred_at` index. That is linear in total rows and arithmetic guarantees
where it ends up. But it is a SaaS-owner dashboard measured at 172ms, and a
rollup is a table, a worker, bucket boundaries, late-arrival handling, rerun
idempotency and — the part that actually costs — a second set of numbers that
can disagree with the invoice. Building that for a query nobody is waiting on
is how money ends up depending on eventually-consistent aggregation. The
trigger is recorded instead: **when the platform usage window crosses roughly
50 million rows, or the dashboard passes a second, the answer is a daily rollup
keyed `(tenant_id, day, event_type)` with `INSERT ... ON CONFLICT DO UPDATE`,
serving dashboards only, with entitlements still reading raw.**

**Why not partitioning.** Monthly partitions would prune that platform query to
one partition and would make retention a `DROP TABLE`. They would also mean
converting the highest-write table in the system in place, plus insert routing,
future-partition creation and a maintenance job that must never fall behind —
and the query benefit is the same benefit a rollup gives more cheaply. The
prompt for this phase put it well: do not partition because a table is
append-only. Nothing measured here argues for it yet.

**A defect found by doing the measuring.** PostgreSQL puts a parallel query's
shared tuple store in `/dev/shm`, Docker gives a container 64MB of it by
default, and neither Compose file set `shm_size`. Running the platform roll-up
over four million rows produced `could not resize shared memory segment ... No
space left on device` and restarted the server into crash recovery. It is now
`shm_size: 1gb` in both files. This was not a benchmark artefact — it is what
the shipped Compose file does to a production database the first time an
aggregate is big enough to be worth parallelising.

**Consequences.** One index changed, no new tables, no new worker, and usage
accounting untouched: the same rows, the same half-open windows, the same
`occurred_at` bucket. `tests/integration/test_usage_index_only.py` asserts the
index-only total equals a total read from the table with every index refused —
across three workspaces with deliberately different quantities, on both window
boundaries, and after a late event written for a day already over. Removing the
INCLUDE columns fails the schema and plan tests and leaves the correctness tests
passing, which is the right split: it is a performance regression, not a
wrong number.

The migration drops and recreates, because PostgreSQL cannot add an INCLUDE
column to an existing index, and does both `CONCURRENTLY` — usage is written on
the path that answers customers, so an index rebuild that blocks inserts there
blocks replies.

## ADR-082 — The Billing Sweep Claims Its Work, and Two Workers Divide a Cohort

**Context.** `BillingWorker.run_once` opened one session, read up to
`CLAIM_LIMIT = 200` due subscriptions with no row locks at all, did everything
to all of them, and committed at the end. The audit called it a throughput
problem — 200 per ten-minute pass is 1,200 an hour, so a first-of-the-month
cohort takes hours. It was also a correctness problem, and that is the half
worth writing down.

Two workers on that code both read the same due subscriptions and both called
`issue_for_period`, which checks for an existing invoice and finds none because
the other worker has not committed. Both insert. The second blocks on
`uq_invoices_tenant_id_period_start` until the first commits, then raises — and
an `IntegrityError` aborts the whole PostgreSQL transaction, so every later
statement in the loser's sweep fails too. One worker's pass was lost to
discovering that another worker existed. `_claim_attempt` was already better
behaved, using a savepoint, but it still *blocked* until the winner committed,
and the winner committed at the end of a pass that included Paymob requests.

**Decision.** Every phase claims its rows with `FOR UPDATE ... SKIP LOCKED`,
each claim is processed in its own transaction, and each phase drains rather
than taking one batch.

**What is claimed, per phase, and why that row.**

The **subscription** for roll-over and invoicing. It is the consistency owner
for everything a sweep does to a workspace: the invoice is unique per
`(tenant_id, period_start)`, and the period bounds and status are columns on
this row. There is one per tenant, so holding it holds the workspace.

The **invoice** for collection. An attempt belongs to an invoice, and two
workspaces' invoices are independent work that should proceed at once.

**Both** for dunning, and that pair is the subtle one. A workspace can have
several overdue invoices, so a claim on the invoice alone lets two workers take
one each and both transition the same subscription — two audit rows, two
notices, and a race on the outbox idempotency key. The transition belongs to the
subscription, so the subscription is claimed with it.

**Why `SKIP LOCKED` rather than `FOR UPDATE`.** A row another worker holds is
another worker's work. Waiting for it means waiting to discover that, and with
one lock held per claim that is a convoy: the second worker finishes the pass
having done nothing but queue. The proof is a test — with `SKIP LOCKED` removed,
the "a row another worker holds is skipped" test stops finishing and times out.

**Why the transaction is per claim.** A lock lives until the transaction ends,
so one transaction per sweep holds every claimed row for the duration of the
whole pass, including for the length of a Paymob request made on behalf of some
other workspace. It also meant one workspace's failure discarded every other
workspace's committed work. Per claim, a failure is contained to its own
workspace and the rest of the pass stands. What still commits together is what
always had to: a status change, its audit row and its notice (ADR-042).

**One lock is deliberately held across an HTTP call, and it is the invoice's
own.** `_collect_one` claims an invoice and then reaches Paymob inside that
transaction. That is not an oversight and it is not avoidable: the lock *is* the
mutual exclusion for "one attempt reaches the provider". Releasing it before the
request would leave only the payment row's `UNIQUE(tenant_id, idempotency_key)`,
which catches a duplicate after the money has moved rather than instead of it —
demonstrated, by unlocking the re-claim and watching a charge duplicate once the
key is bypassed too. What changed is the scope: the lock is held for the length
of *that invoice's* request, where before one transaction held every claimed row
for the sum of every request in the pass, including requests made on behalf of
other workspaces.

**Why the claim is taken twice.** A batch query claims ids and commits, which
releases its locks; the transaction that acts re-claims by id with the same
eligibility predicate. Acting on a row whose lock has been released is the
duplicate this design exists to prevent, and re-asking under the lock is what
makes "one attempt reaches the provider" a property of the row rather than of a
unique key that fires after the money has moved.

**Two starvation bugs found while doing this, both pre-existing.** Neither was a
concurrency problem; both were a fixed limit meeting a predicate that processing
does not clear.

Chasing an invoice moves its *subscription* to `PAST_DUE` and leaves the invoice
exactly as overdue as it was. With the status checked in the worker, a chased
invoice stayed eligible for ever and held its place at the front of every later
batch — so a deployment with more than `CLAIM_LIMIT` already-chased invoices
never reached the ones behind them. The subscription status is now a predicate
in the claim query, so a processed row leaves the set.

An invoice whose collection attempts are spent has `next_collection_at IS NULL`,
which is indistinguishable from one nobody has tried, so it too kept a slot for
ever. `MAX_COLLECTION_ATTEMPTS` is now passed into the claim query — passed in,
not decided there, so the rule still lives in `RecurringService`.

**`CLAIM_LIMIT` is now a batch size, not a ceiling.** `_drain` keeps claiming
until a phase finds nothing, so a cohort of any size finishes in one pass. A
batch returning nothing ends the phase, and that reads correctly for both
causes: no work left, or another worker holds what remains. `MAX_BATCHES` is a
guard rather than a limit anybody should reach — every claim query excludes the
state its own processing produces, so a row cannot be claimed twice in a pass,
but that property lives in a query and a future edit that breaks it should slow
a sweep down instead of spinning one for ever.

**Fairness.** Every claim is ordered — subscriptions by the oldest period end,
invoices by `period_start` or `issued_at`. A workspace cannot be perpetually
last, and the longest-outstanding money is chased first.

**Consequences.** Proved with two workers against a committing database in
`tests/integration/test_billing_sweep_concurrency.py`: a cohort of seven against
a claim limit of two is advanced exactly once with exactly one invoice per
workspace; seven collectible invoices produce seven charges at the provider and
no duplicates; a workspace with two overdue invoices gets one transition, one
audit row and one notice; a row held by somebody else is skipped and picked up
by the next sweep; and one workspace's provider failure leaves the other six
collected — with the failed attempt still on the record, because a request whose
outcome is unknown has still been made.

Removing `SKIP LOCKED` makes the skip test hang. Unlocking the per-invoice
re-claim makes one worker do everything while the other does nothing, and
unlocking it *and* bypassing the payment idempotency key produces the duplicate
charge both layers exist to prevent.

---

## ADR-083 — A Trace Says Where the Time Went, and Nothing About Whose Time It Was

**Context.** A customer's message arrives at `/webhooks/whatsapp`, is stored,
is enqueued, and is answered some minutes later by a *different process*
reading a Redis list — which reserves an allowance, calls OpenAI, writes rows,
and sends a reply through Meta. Structured logs correlate the first leg by
`request_id` and stop dead at the queue: the worker is a different process and
carries none of it. So "why did this customer wait four minutes" had no answer
that was not four separate log searches joined by a timestamp and a guess.

The audit's recommendation was OpenTelemetry across API → queue → worker →
provider. The interesting decisions are not in the SDK.

**Decision.**

**Four span kinds, written by hand, and no auto-instrumentation.** Not
`opentelemetry-instrumentation-fastapi`, not `-httpx`, not `-sqlalchemy`. Each
is one configuration flag away from exporting exactly what the rest of this
codebase spends its effort keeping out of logs: FastAPI's records the requested
path and query string — which carry conversation, lead and media identifiers —
httpx's records full request URLs (Paymob, S3, Google's token endpoint), and
SQLAlchemy's records statement text. In every case the privacy control would be
a setting, changeable by anybody, in a package this repository does not own.
Written by hand, the attribute set is an allowlist by construction, and
`ALLOWED_ATTRIBUTES` is a frozen set a test compares every produced attribute
against.

That is the same argument ADR-013 makes about the OpenAI client and ADR-072
about the metrics registry, applied to the case where the cost of the
dependency's defaults is disclosure rather than weight.

**The queue carries W3C trace context, and it is never identity.** The job
envelope gained one field holding at most `traceparent` and `tracestate`,
sanitised on the way in and again on the way out. The envelope is what a retry,
a delay, a crash recovery and a dead-letter record all preserve, so the context
survives all four for free.

What it is deliberately *not*: the job's identity, its retry budget, or its
deduplication key. Those are the payload, `attempt`, and a unique constraint in
PostgreSQL. A missing, truncated, hostile or older-release carrier means the
attempt starts its own trace and runs exactly as it would have — which is the
whole reason extraction lives in `job_span` and not in `reserve`. Tracing has
to be able to fail without work failing with it.

A retry gets a **new span in the same trace**, tagged `wasla.job_attempt`.
Reusing one span across attempts would overwrite the history of the first;
starting a new trace per attempt would sever the link to the request that
queued the work. Neither answers the question the trace exists for.

**No inbound trace context from HTTP.** Every API request starts a new trace.
Wasla's callers are a browser frontend and Meta, Paymob and Resend webhooks:
none participates in Wasla's traces, and all are outside the trust boundary.
Honouring a `traceparent` from the internet would let a stranger choose trace
identifiers, merge unrelated requests into one trace, and write up to 512 bytes
of `tracestate` into every span they produced. The propagation that matters is
internal. Gating on `trusted_proxy_ips` was considered and rejected as
worthless here: nginx forwards the client's header, so the peer address says
nothing about who wrote it.

**Span names are route templates, for the metrics reason and one more.**
`POST /leads/{lead_id}` rather than `POST /leads/8f3c…`. A backend indexes,
groups and displays by span name, so an identifier there is both a cardinality
problem and a disclosure — the second is new, and it is why this rule is worth
restating rather than inheriting. The middleware opens the span before routing
under the same `__unmatched__` placeholder the metrics middleware uses, and
renames it on the way out.

**No exception text, anywhere.** `record_exception` and
`set_status_on_exception` both default to *true* in the SDK and both put
`str(exception)` into the exported span — a provider's error body, a database
error quoting a parameter, a validation message quoting the rejected value.
Both are off on every span this application opens; a failing span carries the
exception's *class name* as its status description and no events at all.

**A provider span is recorded after the fact.** `ProviderCall` starts a clock
at the top of a client method and the outcome is decided at one of a dozen
exits inside a retry loop. A span opened at the top would have to be closed on
all of them, and "the exit that forgot" is exactly the omission that shows up
as a silently missing span. `record_span` creates and ends the span in one
statement with the recorded start time, so no path can leave one open. Nothing
in this application runs *inside* a provider call, so nothing is lost by the
span not being current while the call is in flight.

**Off by default, and refusing to start half-configured.** The opposite default
from `METRICS_ENABLED`, because metrics are served on request and cost nothing
unscraped, whereas tracing needs a destination and most deployments have none.
Disabled, no SDK is built, no exporter is imported, no thread is started, and
every span is a no-op. Enabled without `OTEL_EXPORTER_OTLP_ENDPOINT`, the
process refuses to boot — exporting into a void is the failure a deployment
discovers during the incident the traces were for.

The switch is Wasla's (`TRACING_ENABLED`) and everything else uses
OpenTelemetry's own standard variable names, so a deployment configures this
the way it configures every other OTLP producer it runs. They are declared as
`Settings` fields all the same, because the refusal above has to be able to see
them.

**Sampling is one number, `ParentBased`, and never a function of the tenant.**
Decided once per trace and inherited downstream, so the API and the worker
cannot disagree and produce a trace missing its middle. One number for the
deployment: sampling that varied by workspace, route or payment would put two
populations in one dataset with no way to tell them apart, and would make
traces a per-tenant signal — the same mistake the metrics cardinality rule
exists to prevent.

**Consequences.**

The pool metric and the database span between them make ADR-080 *visible*: in a
traced agent turn the `db.session` spans end before `provider.openai.respond`
begins, and `wasla_db_pool_checked_out` reads zero while two turns are parked
inside a provider call. A property that was previously true and only assertable
by a test is now readable by an operator.

What a trace backend's operator can see is span names, timings and ten
attributes. What they cannot see is written down in `docs/OBSERVABILITY.md` and
held by two tests that fail from opposite directions — an allowlist check that
catches any new attribute whatever it is named, and a canary scan that catches
a leak nobody predicted the field for.

The job envelope grew a nested object, and `release` removes an in-flight entry
by *exact value*. `encode` sorts nested keys along with the rest and a test
asserts an envelope re-encodes byte for byte after a round trip, because the
cost of getting that wrong is a job that can never be released.

Three packages added: `opentelemetry-api`, `-sdk`, and the OTLP/HTTP exporter.
No collector is shipped or verified here — the spans are produced and proved
against an in-memory exporter, and whether a particular backend accepts them is
a deployment question this repository has not answered.

---

## ADR-084 — Two Audiences, and Every Old Session Ends at Deploy

**Context.** SEC-14. A Wasla JWT carried `iss`, `sub`, `typ`, `jti`, `iat`,
`exp`, and — where relevant — `tid` and `ver`. It never said who was meant to
*accept* it. That is safe for exactly as long as one verifier exists, and the
audit's recommendation was to add the claim before a second one does rather
than after.

Reproducing the current behaviour turned up something the audit wording does
not imply. The verifier passed no `audience=` to PyJWT, and PyJWT's rule when
no audience is expected is that a token *carrying* `aud` is invalid. So the old
behaviour was exactly inverted from the desired one: a token with no audience
was accepted, and a token correctly addressed to this API was refused.

**Decision.**

**Two audiences, not one.** `wasla-api` for access tokens, `wasla-auth` for
refresh tokens. The two kinds have genuinely different consumers — an access
token is presented to the API's authenticated routes, a refresh token only to
`/auth/refresh` and `/auth/logout` — so one vague `wasla` for every
cryptographic purpose would add a claim without adding a separation. `typ`
already separated them; this separates them a second time *inside the library*,
on the same call that checks the signature, so a regression in the `typ`
comparison cannot turn a fortnight-long credential into an API session.

**Code constants, not settings.** Nothing outside this process verifies a Wasla
token, so an audience is a property of the protocol rather than of a
deployment. Making it configurable would create a way for two replicas of one
service to mint tokens the other refuses, in exchange for flexibility nobody
can use. `ISSUER` is a constant for the same reason and sits three lines above.

**Set in `_create_token`.** Every token this application issues passes through
one function, and the claim goes there rather than in the two public minting
functions — which differ only in their arguments to it. ADR-058 is the reason
that matters: workspace switching once had its own issuance path and quietly
dropped `ver`, and every switched session was refused as revoked. The tests
drive login, registration, refresh and workspace switching over HTTP and assert
the claim on all of them at once, rather than one caller at a time.

**Checked by PyJWT during decode, plus one strictness the library does not
impose.** `audience=` refuses a wrong or absent claim before any claim is
parsed. Beside it, `aud` must be the exact string: PyJWT accepts an array
containing the expected value, and this application has never minted one — so
an array can only come from a second issuer holding the signing key, which is
precisely the situation the claim was added ahead of.

**Every rejection still answers "The credentials are not valid."** A wrong
audience is indistinguishable from a wrong signature or a missing `jti`, so the
verifier does not become an oracle that tells somebody probing which part of a
forgery to fix next.

**Consequences.**

**This is a hard cutover.** Every access and refresh token minted by the
previous release stops working the moment this one starts, and everybody signs
in again. There is no compatibility window and deliberately none: accepting an
absent `aud` for a period would mean the verifier still cannot tell a Wasla
token from one minted for something else, which is the whole thing being fixed.
Access tokens live fifteen minutes and refresh tokens a fortnight, so the cost
is one extra sign-in per person, once. It is recorded as a test
(`test_a_token_in_the_old_format_no_longer_opens_the_api`) rather than as a
changelog line, because a changelog line is not re-read.

Google's ID tokens are unaffected: they are verified in
`app/integrations/google/oidc.py` against Google's published keys with
`audience` set to the configured client id, and share no key material with
this.

---

## ADR-085 — A Latency Histogram With No Outcome Label, and a Pool Metric That Says Whose Pool

**Context.** P1 gave every provider call a counter keyed by outcome, which says
whether OpenAI is up and nothing about whether an agent turn takes forty
seconds. P2-B made database connection lifetime the scaling boundary for agent
turns and left pool occupancy unobservable. Both gaps are one metric each; both
metrics have a shape that is easy to get subtly wrong.

**Decision.**

**`wasla_provider_request_duration_seconds` has no `outcome` label, and records
failures.** Those two facts are one decision. A provider that timed out after
twenty seconds is the most important latency this metric can hold, and a
histogram of successes alone reports a system getting *faster* as it breaks.
Once failures are included, splitting by outcome would quadruple the series to
answer a question `wasla_provider_requests_total` already answers — so "how
slow" and "how often does it fail" come from the metric shaped for each.

**Buckets from the configured timeouts, not from the HTTP set.** 50 ms to 60 s.
The request histogram starts at 5 ms because an in-process handler can finish
in one; no call across the internet will, so three of its ten buckets would be
permanently empty. Ten buckets is this module's ceiling and spending three of
them on nothing is a real cost.

**The duration is the whole operation, retries included**, because that is what
the work waited on. `ProviderCall` starts its clock at the top of each client's
request method so no exit can forget to time itself — there are sixteen exits
across four clients, and "the one that forgot" is invisible until a dashboard
has a hole in it.

Two calls are counted and deliberately not timed. `whatsapp`/`inbound_webhook`
is Meta calling us. The email worker's suppressed-recipient and
unrenderable-template exits are counted because an operator reads them as
provider outcomes, but neither made a call, and timing a decision not to send
would put a microsecond in the same distribution as a fifteen-second timeout.

**Written to Redis non-cumulatively.** A Prometheus histogram wants buckets
that each include everything below them; written directly that is eleven
`HINCRBY`s beside every provider call. The bucket an observation lands in is
incremented instead — two commands — and the scrape accumulates. Identical
exposition, one fifth the write cost, on the path a provider call runs on. A
bound Redis holds that this release no longer declares is *dropped* at scrape
time rather than folded into a neighbour: silently moving observations between
buckets makes a quantile computed across a bucket change look like an answer.

**`wasla_db_pool_*` carries `process_role`, and the only value is `api`.**
`/metrics` is served by the API and `AsyncEngine.pool` is a process-local
object: the API can see its own pool and has no way at all to see the worker's.
Unlabelled, `wasla_db_pool_checked_out` reads as "the deployment's pool", which
is the one thing it is not. The label makes the worker's absence visible rather
than implied, and leaves room to publish it later without renaming a metric a
dashboard depends on.

Publishing the worker's pool through Redis was considered and rejected: a pool
is a *level*, and ADR-069's counter channel carries totals. A stale level is
worse than a missing one, because it looks current.

**`pool.overflow()` is not published.** SQLAlchemy defines it as
`open_connections - pool_size`, so it reads `-5` on a cold pool of five, and an
operator alerting on "overflow above zero" would be alerting on warmth. What
saturation needs is `checked_out` against `size + max_overflow`, and all three
of those are published. `max_overflow` comes from `Settings` rather than the
pool, because `QueuePool` keeps it private and the deployment is where the
number was decided.

**Consequences.**

The pool gauge is proved against the pool it names rather than against itself:
`tests/integration/test_provider_session_lifetime.py` now renders the
exposition while two agent turns are parked inside a provider call and asserts
the published number is what `checkedout()` reports at that instant — which is
also the executed proof that ADR-080 still holds. A second test holds a
connection open and watches the gauge move, so a value hard-coded to zero
cannot satisfy the first.

Only the API's pool is observable. A worker running out of connections shows up
as queue depth and job latency rather than directly, and that is written down
in `docs/OBSERVABILITY.md` rather than left for somebody to infer from an
absent series.

---

## ADR-086 — The Test Suite Is Type-Checked Too, and the Fakes Are Named

**Context.** CI ran `mypy app` — 231 modules, 51,045 lines. The code that
calls those modules is mostly somewhere else: 197 test modules and 68,760
lines, more than the application itself, where every stand-in, every fixture
and every helper calls an application API and is believed to describe it.

`pyproject.toml` carried
`[[tool.mypy.overrides]] module = ["tests.*"] disallow_untyped_defs = false`,
which is the conventional exemption, and it had the conventional effect: a test
could pass `None` to a parameter typed `uuid.UUID`, a stub could return a
narrower type than the repository it stands for, and nothing said so.

Turning the check on produced 2,107 errors.

**Decision.**

**No `tests.*` override at all, rather than the sanctioned one.** This was
settled by measurement, not preference: restoring
`disallow_untyped_defs = false` removes 47 of 739 remaining errors. The other
692 come from `disallow_incomplete_defs`, `disallow_untyped_calls` and
`check_untyped_defs`, which the override does not touch. The exemption everyone
reaches for buys 6% of the work and costs the whole guarantee, so the suite is
checked under the same strict settings as `app` with no per-module relaxation.

**One named conversion function per stand-in family, in `tests/fakes.py`,
instead of `cast(Any, ...)` at the call site.** A fake WhatsApp client handed to
a service typed against the real one needs *something* at the boundary. Scatter
`cast(Any, ...)` and there are a hundred of them, each individually invisible
and collectively a hole; the type checker is then being asked to ignore exactly
the seam that most needs checking. Twenty-one functions — `as_session`,
`as_whatsapp`, `as_embeddings`, `as_messaging` and so on — each carry a
docstring saying which protocol the stand-in is claiming to satisfy. They are
greppable, countable, and reviewable as a list, which a cast never is.

`as_table` is the exception that proves the shape is right: it is a real
narrowing, `assert isinstance(clause, Table)`, and during this work it failed
loudly on ten model tests where a rewrite had wrapped the class instead of its
`__table__`. A cast would have passed all ten and left the tests asserting
against the wrong object.

**CI runs `mypy app tests`.** Proved by mutation rather than asserted: a test
helper calling `AuthService.register(workspace_slug=12345)` fails
`mypy app tests` with an `arg-type` error and passes `mypy app` with
"Success: no issues found". The old command could not see the seam it was
supposed to be guarding.

**Consequences.** The typing pass found five tests asserting something weaker
than their names claimed — a lead "entered by a person" whose actor was `NULL`
and therefore exempt from the foreign key; a stub subscription repository that
could not represent a workspace without a subscription; a stub media reader
that could not represent a missing file; a subclass taken through a variable,
which made its base `Any` and hid every inherited return type; and a
parametrised delay whose call had been rewritten to match a wrong annotation.
None of these was a type error anyone had been shown. They are the argument for
the change, and they are why the exemption was worth removing rather than
narrowing.

The cost is real: annotating 175 files is a large diff, and future test code
must be annotated to land. That is the intended trade. A test suite is a claim
about how the application is called, and an unchecked claim is a comment.

---

## ADR-087 — The Object's Key Is Committed Before the Object Exists

**Context.** ADR-078 built media retention and stated, in the same breath, the
one failure it could not close:

> One narrow orphan remains open and is stated rather than papered over:
> `MediaService.download` writes the object and then commits the row, so a
> transaction that fails after the write leaves an object nothing references.

That is the whole of P2-D. It was reproduced against a real PostgreSQL and a
real MinIO before anything was changed:

```
PUT succeeded, transaction rolled back.
EVIDENCE 1: the object is readable from MinIO after the rollback.
EVIDENCE 2: the media row is status='pending' storage_key=None
            - it never heard of the object.
EVIDENCE 3: retention's two queries return 0 due / 0 unfinished rows,
            none of them this object. Nothing in PostgreSQL will ever
            delete it.
```

The object is real, the bucket bills for it, and no query in the system can find
it — because every query starts from a row carrying a key, and the transaction
that would have written that key rolled back.

**Decision.**

**Write the reference, then create the object.** Three phases, and the commit in
the middle is the whole design:

```
TX1   allocate the object key, record what is about to be written,
      state PENDING                                            -> COMMIT
--    write the object. No transaction, no connection held, no row lock.
TX2   re-read under a row lock, confirm it is still ours,
      state STORED                                             -> COMMIT
```

Both orders of the pair fail. Only one of them fails recoverably:

- object then commit → nothing anywhere remembers the object. Unfindable.
- commit then object → a row names an object that may not be there. Askable.

Retention already made the same choice in the other direction (ADR-078): claim
the purge, commit, *then* delete. This is that argument applied to the write.

**No bucket-listing orphan sweep, now or later.** The tempting alternative is to
enumerate the store, subtract the keys the database knows, and delete the
remainder. It is unsafe in a way that does not surface until it has destroyed
something: a PostgreSQL failure, a lagging replica, a query that timed out, a
row a process could not read for any reason — each makes a live attachment look
like an orphan, and the rule says delete it. Deletion by *absence of evidence*
cannot be made safe. `tests/unit/test_no_bucket_listing.py` makes this
structural rather than a promise: the storage protocol has four operations, each
taking one `key: str`, neither implementation has a method returning more than
one object, and no module under `app/` mentions the S3 listing API in code. A
sweep of that shape cannot be written without first changing that file, which is
where somebody has to argue for it.

**`storage_state`, because the old encoding cannot express the new state.**
`(storage_key, purge_started_at)` described the lifecycle completely while a key
could only exist at the instant its object did:

```
key NULL,  purge NULL    never downloaded
key set,   purge NULL    stored
key set,   purge set     being purged
key NULL,  purge set     purged
```

Writing the key first adds a fifth possibility — key set, object not yet proved
to exist — which is indistinguishable from "stored" in that encoding, and every
consumer would be guessing. So the state becomes a column with six values
(`absent`, `pending`, `stored`, `purging`, `purged`, `mismatched`) and a check
constraint saying what each is allowed to look like, which is what lets a
consumer trust `storage_state` instead of re-deriving the lifecycle from which
columns happen to be null.

**The existing row owns the intent; there is no second table.** A
`media_storage_intents` table would be a second row per file with its own
lifecycle, its own foreign key, its own orphans, and a join on every read — to
carry four columns that belong to the file and have no meaning apart from it.
`MessageMedia` is already one row per message, already tenant-scoped, and
already the thing every consumer loads. `content_hash` and `byte_size` already
existed and now describe what *will* be written rather than only what was, so
there is one hash column rather than an expectation and a truth that always
agree.

**`UNIQUE(storage_key)`.** Not against collision — a UUID settles that — but
against two rows coming to reference one object, which would leave
reconciliation with two owners and no way to choose. NULL repeats freely, which
is what every row that never had a file and every purged row needs.

**Allocation happens under a row lock.** The queue can deliver the same media
job twice. Two attempts each allocating a key would each write an object, of
which only one could end up on the row — recreating the orphan through the front
door. `SELECT ... FOR UPDATE` on the media row serialises the allocation: the
second attempt waits, re-reads, finds the committed key, and writes its bytes
there. The lock covers a `SELECT` and an `UPDATE` and no network call.

**Verification is a recomputed SHA-256, never a validator the store supplies.**
S3 defines the ETag as opaque; it is the MD5 of the body only for a single-part
unencrypted upload, and SSE-KMS or a different provider makes every object look
wrong. `x-amz-meta-sha256` would be a claim travelling with the object rather
than a fact about it. So reconciliation HEADs the key — which is what
distinguishes absent from unreachable — and then reads the object back and
hashes it. That costs one GET bounded by `MEDIA_MAX_BYTES`, on a path that runs
only for interrupted writes, which on a healthy deployment is never.

**Four answers from the store, not two.**

```
present + contents match    -> finalise
present + contents differ   -> quarantine. Do not serve it, do not delete it:
                               deleting destroys the only evidence of how a
                               foreign object reached our key.
absent                      -> abandon. Nothing is there, the row owns no
                               object, and a later attempt may allocate afresh.
unreachable                 -> decide nothing. Not "absent".
```

The fourth is why `MediaStorage.exists` raises rather than returning False, and
why **403 was removed from the not-found set**. S3 answers 403 for a missing key
when the caller lacks `s3:ListBucket` — and also for a wrong secret, an expired
credential and a tightened policy, indistinguishably. Wasla's own bucket
credential can always read its own bucket, so a 403 is far more likely to be the
credential; reading it as "the object is gone" would let a rotated secret
abandon every upload in flight.

**Unconditional PUT.** `If-None-Match: *` would refuse a write over an existing
object, and the S3-compatible stores this reaches do not agree on it: AWS added
it in late 2024, recent MinIO honours it, and R2, Wasabi, B2 and Ceph each
answer differently or ignore it. A guarantee that silently does nothing on half
the providers is worse than none, so replacement is *detected* — by the same
hash check — rather than prevented.

**A separate loop, not the retention sweep.** They are neighbours and were
nearly one. Two things kept them apart. Their periods differ by two orders of
magnitude: retention is a date and sweeps daily, while an unfinished upload is
an attachment a colleague cannot open, measured in minutes. And they move in
opposite directions — retention removes objects that exist, this adopts objects
that may — so sharing a pass would put "delete the file" and "the file is fine"
behind one decision, which is the kind of ambiguity that eventually deletes
something.

**It owns `storage_state` and nothing else.** `MediaStatus` is the media queue's
column, with its own bounded retries and dead-letter list. Two states, two
owners; a reconciler that also moved `MediaStatus` would be racing the worker
for it. The queue remains the primary recovery for an inbound file — a
redelivered job resumes the same intent and writes to the same key — and this
loop is the backstop for when the queue has given up, and the *only* recovery
for an outbound attachment, whose bytes arrived in a request body that no longer
exists.

**Retention's eligibility narrows to `STORED`.** It used to select every row
with a key, which now includes uploads in flight — rows that are as old as their
message the moment they exist. Deleting one of those would be retention
destroying a file nobody had finished writing.

**The conversation gate lock moved.** `MediaWorker` took it before the download
and held it across a Meta fetch, an object write and an inference. The intent
commit ends that transaction, so the lock had to move anyway — and it moved to
where it is both correct and cheap: immediately before the count it exists to
serialise, in the transaction that commits the row's final state. The
intermediate states are safe to leave unlocked because every one of them
(`PENDING`, `DOWNLOADING`, `STORED`) is unresolved, so a sibling counting
mid-download sees work outstanding and correctly declines to release the reply.
This is ADR-080's principle applied where it had been missed.

**Consequences.** One migration (0041): a column, a timestamp, a unique
constraint, a check constraint, one new partial index and one re-cut. The
backfill is a total mapping from the pair every existing row already carries;
**no existing row can be `pending`**, because the state did not exist and a row
with a key got it from a transaction that committed after its object was
written. A purged row maps to `purged` and never to `absent`, which is the P2-A
distinction this must not undo.

The outbound path now commits mid-request. That is a change in transaction
boundary and not in ordering: Meta is still called first, the store second, and
only for a send that succeeded — so it cannot produce a second message. What it
does produce is a durable record of a send that has already happened, which
today is lost along with everything else if the request fails from that point
on.

Storage is metered by whoever finalises, including reconciliation, because the
transition out of `PENDING` happens exactly once under a row lock. A recovered
object is therefore billed once rather than not at all.

`wasla_media_upload_reconciliation_total` carries one label with six fixed
values — `finalized`, `missing`, `mismatched`, `unreachable`, `pending`,
`quarantined` — and no tenant, media id, object key, filename, hash or bucket
anywhere near it. `quarantined` is expected to be zero always rather than
usually: anything above it is an object in the bucket that Wasla wrote a key for
and did not write the contents of, and it needs a person.

What is proved rather than argued: a real child process is killed with
`SIGKILL`/`TerminateProcess` between its object write and its finalisation
(`tests/integration/test_media_crash_recovery.py`), and the replacement pass
recovers the exact object and writes no second one.


## ADR-088 — The Collection Attempt Is Committed Before Paymob Can Move Money

**Context.** The repository audit found one confirmed financial defect, and it
is the same shape ADR-087 closed for object writes — running the other way
round.

Automatic collection held the payment row, the attempt counter and the Paymob
request in one transaction and committed afterwards:

```
BEGIN
  claim invoice        FOR UPDATE SKIP LOCKED
  INSERT payment       idempotency_key = auto:{invoice}:{attempt}
  invoice.collection_attempts += 1
  POST Paymob          <- money moves here
  store the reference
COMMIT                 <- everything above becomes durable only now
```

A process that stopped existing between the marked line and the commit had
taken a customer's money while PostgreSQL rolled back every record that it had.
The next claim read an invoice with `collection_attempts` unchanged and
`status = OPEN`, built the same idempotency key — which no longer collided,
because the row carrying it was rolled back — and charged the same card again.

Reproduced against real PostgreSQL before anything was changed
(`tests/integration/test_billing_crash_recovery.py`, in the commit that added
it):

```
invoice                 100.00 EGP
provider charge 1       reference 617123f5-...  attempt 1
provider charge 2       reference a8423963-...  attempt 1
money moved             200.00 EGP
payment rows recorded   1
collection_attempts     1
```

The last three lines are why this is expensive to find in production: nothing in
Wasla's own data disagrees with itself. One attempt, one row, one counter. The
only place the second charge exists is the customer's statement.

**Neither existing guard applies.** `FOR UPDATE SKIP LOCKED` protects against a
second worker, and a lock is held by a *process* — it says nothing about one
that is gone. The idempotency key lived on the row that was rolled back.
Nothing written only inside a transaction survives that transaction not
committing, which is why the fix is an ordering change rather than a stronger
lock.

**Decision.**

**Commit the attempt, then ask the provider.** Three transactions, and the
commits between them are the design:

```
TX1   claim the invoice, insert the attempt, count it,
      state CLAIMED                                        -> COMMIT
TX2   state REQUESTED                                      -> COMMIT
--    call Paymob. No transaction open, no connection held,
      no row locked.
TX3   record what came back                                -> COMMIT
```

Both orders of the pair fail. Only one of them fails recoverably:

- charge, then commit → nothing anywhere remembers the charge. Unfindable, and
  re-sent by the next sweep.
- commit, then charge → a row names a charge that may not have happened.
  Askable.

That is ADR-087's argument, applied to money instead of bytes.

**TX2 exists so that two crash windows can be told apart.** Before it commits,
a dying worker leaves an attempt nobody has been asked about — money cannot have
moved, because the request is not built until after this commit — so it may be
closed and its budget handed back. After it commits, a dying worker leaves an
attempt that may have taken money, and nothing may touch it until a callback or
a lookup says what happened. Those are opposite answers and a single `pending`
cannot carry both.

The gap TX2 leaves — dying between its commit and the socket — resolves the
safe way by construction: the row says a charge may have happened when it did
not, and reconciliation discovers that from Paymob rather than assuming it.

**`collection_state`, because `status` cannot express the new state.**
`PaymentStatus` answers "did money move", and for a merchant-initiated charge
the honest answer is "nobody knows" for as long as it takes a callback to
arrive. The question the protocol has to ask before acting is different — *may
another charge be sent for this invoice* — and four values answer it:
`claimed`, `requested`, `settled`, `abandoned`. NULL for every payment that is
not an automatic attempt, because a hosted checkout is somebody at a payment
page and none of this describes it.

**A partial unique index is the actual guarantee.**

```sql
CREATE UNIQUE INDEX uq_payments_unresolved_collection ON payments (invoice_id)
WHERE collection_state IN ('claimed', 'requested');
```

One invoice, at most one attempt whose outcome nobody knows. The claim query
excludes such invoices as well, so the ordinary path passes them over quietly
rather than colliding — but the query is the politeness and the index is the
guarantee, and a future edit that forgets the first still cannot get past the
second. `UNIQUE(tenant_id, idempotency_key)` stays and answers a different
question: one attempt *number* is claimed once.

**An uncertain outcome consumes the attempt budget; a request that provably
never left does not.** A timeout, a reset connection or a 5xx means the charge
may have landed, and a scheme reads a merchant that keeps retrying as one to
look at — so the attempt is spent. A failure while the *intention* was being
created is different: only the second Paymob request moves money, so a failure
in the first is provably not a charge. `ChargeNotSentError` carries that
distinction out of the client, and such an attempt is abandoned with its budget
returned rather than blocking the invoice behind a lookup about a request that
never happened.

**A definite refusal is not an unknown.** A 4xx is Paymob reading the request
and declining it: no money moved, the payment is `failed`, the attempt is spent.
A timeout is not, and the old code called it one — writing `failed`, which is
terminal, so the callback that eventually reported the charge Paymob had in fact
taken could never settle the invoice, because `failed -> succeeded` is not a
legal transition. A customer who had paid would have been chased and suspended.
That was a second defect inside the first and it is closed by the same
distinction.

**Reconciliation asks Paymob, by our own reference.** Paymob's published
Postman collection documents a transaction inquiry keyed on
`merchant_order_id`, which is the `special_reference` sent when the intention
was created, which is the payment id:

```
POST /api/auth/tokens                        {"api_key": ...}   -> token
POST /api/ecommerce/orders/transaction_inquiry
     Authorization: Bearer <token>           {"merchant_order_id": ...}
```

So the question is asked about an identifier this system generated and
committed before Paymob could be told about it. **No provider-side idempotency
is assumed anywhere.** Paymob is not documented to guarantee exactly-once
charging for a repeated `special_reference`, so nothing here relies on it: the
protocol is correct against a provider that would happily charge twice, because
nothing ever sends the second request.

The credential is a fourth Paymob secret — the legacy API key — and not the one
that creates intentions. A deployment may hold the second and not the first,
which is why `can_inquire` is its own question. Without it an unanswered attempt
stays unanswered, the invoice is never charged again, and the backlog is a
metric. Slow is the safe direction; guessing is not.

**A lookup and a callback are the same fact, so they take the same path.** The
inquiry response is translated by the same `_event` that reads a webhook, and
applied by `CheckoutService.apply`, whose `payment_events` insert is claimed
under `UNIQUE(provider, provider_event_id)`. Both routes build the same event id
for the same transaction state, so a callback and a reconciler racing for one
payment are decided by the unique index: one settles, the other reports
`duplicate`. One invoice paid, one plan granted, however many things noticed at
once. That is a database constraint rather than a status check, which is what
makes it hold under a real interleaving instead of the one a test happened to
produce.

**Five provider answers, and none may be merged.** `answered` (succeeded or
failed), `pending`, `not found`, `unreachable`, `unsupported`. The pair that
would be expensive to confuse is the middle two: a provider that is down and a
provider that never received the request are indistinguishable in their
silence, and reading the first as the second re-charges every card that was in
flight when the outage began. It is the same distinction `MediaStorage.exists`
raises for rather than returning False.

**"No such reference" is evidence, not a verdict.** A provider still making an
event visible answers exactly as one that never received the request, so only
elapsed time separates them. An attempt is closed as never-sent — and its budget
returned — after a full day of the same answer, never on the first one. An
attempt still in `claimed` needs none of that waiting, because the move to
`requested` commits before the request is built.

**Reconciliation never re-sends a charge.** It records what Paymob said, or
hands an attempt back so the ordinary sweep makes a *new* one with a new number
and a new reference. Nothing in the recovery path can move money.

**The lease is a committed timestamp, not a row lock.** `reconciled_at` is
written and committed before the lookup, so no lock and no pooled connection is
held across a call to somebody else's API — the property ADR-082 gave the
collection path, applied to its recovery. A second worker skips a row somebody
is already asking about, and a worker that dies mid-lookup leaves one that
becomes claimable again when the lease elapses. There is no reaper because none
is needed.

**Refunds had the same window and it is closed the same way.** The refund path
wrote `refund_requested_at` before calling the provider and *flushed* it, which
its own comment described as surviving a crash — a flush is undone by the same
rollback that loses everything else, so it did not. It is committed now, and the
refusal that stops a second reversal is keyed on the outstanding request rather
than on the reference written after the provider answers. A reversal that got no
answer refuses the next attempt; one the provider explicitly declined withdraws
the record, because that is an answer and nothing is reversing.

**Consequences.**

Saved-card renewals can be enabled in production. `PAYMOB_MOTO_INTEGRATION_ID`
was the audit's mitigation — leave it unset and the defect is unreachable — and
it is no longer the only thing standing between a crashed worker and a duplicate
charge.

An invoice can now be uncollectible for a reason that is not on the invoice. An
operator asking "why has this renewal not been taken" is answered by the *last
attempt's* state rather than by `next_collection_at`, and that is deliberate: a
due date is not a licence to charge a card whose last outcome is unknown.

**Suspension waits on the same state, and chasing does not.** The audit named
two harms and the duplicate charge was only the first; the second was a
customer whose card had been debited being cut off for non-payment because the
callback never arrived. The suspension sweep therefore skips an invoice with an
unresolved attempt. Chasing still happens - `PAST_DUE` serves, and its notice is
what gets a person to look at an attempt nobody can resolve - and being cut off
is the act that waits.

The trade is stated rather than hidden: an attempt that can never be resolved
keeps a workspace served indefinitely. That is acceptable only because the
backlog is alertable on its age, and it is the right way round - the safety
property must not depend on `PAYMOB_API_KEY`, which is optional.

A deployment without `PAYMOB_API_KEY` trades recovery for nothing else. It never
double-charges; it simply cannot resolve an attempt whose callback went missing,
and `wasla_payment_reconciliation_total{outcome="pending"}` with
`wasla_oldest_pending_payment_age_seconds` is how that becomes visible rather
than silent.

`wasla_payment_reconciliation_total` carries one label with seven fixed values —
`settled`, `failed`, `abandoned`, `still_pending`, `not_found`, `unreachable`,
`pending` — and no workspace, invoice, payment, reference or amount anywhere
near it. A payment's value is exactly what a metric label domain must never be
keyed on.

What is proved rather than argued: a real child process is killed with
`SIGKILL`/`TerminateProcess` between its Paymob charge and its finalisation
(`tests/integration/test_billing_crash_recovery.py`), and the replacement sweep
sends no second charge — where before the fix the same drill produced two.

---

## ADR-089 — A Row That Is Not Visible Yet Is Not a Row That Is Gone

**Context.** Every Redis queue in this system is fed from *inside* an
uncommitted transaction, and that is deliberate. The webhook handler stores a
message, projects a conversation, enqueues an agent job and returns;
`CommittingRoute` commits afterwards (ADR-062). The knowledge upload handler
does the same with a document. Enqueuing after the commit would trade this race
for the opposite one — a durable row that no job names — and closing *that*
needs a transactional outbox, which is a large answer to a small question.

The consequence nobody had costed: a worker blocked on `BLMOVE` can receive a
job naming a row that is real, is about to be visible, and is not visible yet.
It opens its own session, asks a tenant-scoped repository for the row, and the
repository answers `TenantIsolationError` — which `classify` names `not_found`,
correctly, because from inside that transaction there is no such row.

`not_found` is not in `RETRYABLE`, and must not be: a row that is genuinely gone
fails identically on every attempt, and retrying it spends the budget a
transient failure needs. So the job was terminal on attempt one.

Reproduced against real PostgreSQL and real Redis before anything was changed,
with the producer's transaction held open across the worker's attempt rather
than raced against it:

```
API transaction state      : open, uncommitted
enqueued                   : conversation da62a322-...
conversation visible to it : 0 rows
worker consumed the job    : True
delayed (retry) depth      : 0
dead-letter depth          : 1
  category=not_found attempts=1
API transaction state      : COMMITTED
conversation now visible   : 1 rows
jobs left to answer it     : 0

RESULT: the customer is never answered.
```

The audit found this on the agent queue. Two neighbours had it too, and one of
them was worse.

**Ingestion**, on the same shape: a document uploaded successfully was
dead-lettered on attempt one and left at `pending` for ever, with no error on
the row to explain it — because `require_by_id` raises *before* the block that
records a failure on the document.

**Media** did not dead-letter at all. It read a missing row as "the message was
deleted, or the job outlived its workspace", logged `media.row_missing` and
returned successfully, which released the job. The attachment was never
downloaded, never read, and the agent job that a finished attachment releases
was never enqueued either — so the customer's photograph went unanswered with
nothing written down anywhere. A silent loss is strictly worse than a
dead-letter record, because the dead-letter list is what an operator reads.

**Decision.** A category can be retryable *once*, and only where a queue asks
for it.

`RetryPolicy` gained one field:

```python
first_attempt_transient: frozenset[FailureCategory] = frozenset()
```

and `should_retry` gained a second, narrower door:

```
attempt >= max_attempts            -> no
category in RETRYABLE              -> yes          (the whole budget)
attempt == 1 and category in door  -> yes          (once)
otherwise                          -> no
```

`FIRST_ATTEMPT_TRANSIENT` holds exactly one category — `NOT_FOUND` — and is
carried by `AGENT_RETRY` and `IDEMPOTENT_RETRY`, the policies of the three
queues fed from inside a transaction. It is empty by default, so a policy has to
ask for the behaviour rather than inherit it, and `NO_RETRY` never acquires it.

**Why one retry is enough, as arithmetic rather than as a hope.** The producer's
commit is one round trip and one fsync after the enqueue, measured at 25–75 ms
against a containerised PostgreSQL in `test_commit_boundary.py`. The shortest
delay either policy can produce is two seconds — more than twenty-five times the
widest figure ever measured here. A row still missing after that was not
committing; either the transaction rolled back and the row will never exist, or
the request is still open, and a handler that has held its transaction for two
seconds after enqueuing has a different problem. Both make the second answer the
true one.

**Why the agent worker's lookup moved.** The retry above is worth nothing on the
agent queue by itself, because `_TurnProgress` was marked engaged *before* the
orchestrator loaded the conversation — and an engaged turn's policy is
`NO_RETRY`, correctly, because it may already have answered the customer. The
lookup therefore moved to the other side of the mark:

```
check the allowance
resolve the agent
resolve the conversation      <- moved here
mark ENGAGED
build the HTTP client
```

That is not a new line, it is the line that was already there. `ai_worker`'s
own docstring names what may be repeated safely — "loading the workspace,
reading the allowance, looking up the agent" — and a tenant-scoped read of the
conversation belongs in that list: one indexed lookup, touching nothing outside
a transaction that rolls back. The orchestrator keeps its own lookup, because
that one decides what to say and a caller that skipped it would be answering a
conversation it had not read.

**What did not change.** `not_found` is not globally retryable. A turn that has
engaged a provider is never retried, for `not_found` or for anything else — no
lookup answering "gone" afterwards can distinguish a turn that replied from one
that did not, and ADR-068 is what says so. A conversation that genuinely does
not exist now dead-letters on attempt *two* rather than attempt one: still
bounded, still well short of the three-attempt budget, and now carrying an
`attempts: 2` that says an operator's row was asked about twice.

The retry travels as an ordinary `JobEnvelope.next_attempt`, so the trace
carrier, the enqueued-at instant an operator measures customer waiting time
from, and the job's own payload — its workspace and its conversation — all
survive it unchanged.

**Alternatives weighed.** Enqueuing after the commit was considered and
rejected: it converts a job whose row is late into a row whose job never
existed, and the existing crash recovery covers reservations rather than
enqueues, so nothing would find it. A transactional outbox closes both, and is
the right answer at the point where a dispatch table is worth its own migration,
its own sweep and its own dead-letter story. Neither is worth paying for a
window two seconds of backoff already covers.

**What is proved rather than argued.**
`tests/integration/test_queue_commit_visibility.py` holds the producer's
transaction open across a real worker's real attempt on all three queues,
releases it, promotes the retry against a clock moved forward, and asserts the
turn completes with exactly one reply composed and zero dead letters — where the
same drill before the fix produced one dead letter and no reply. It also asserts
the bounded side: a conversation that never existed, and one committed in
another workspace, both dead-letter on attempt two.

---

## ADR-090 — A Dump Does Not Leave This Host Unencrypted

**Context.** The backup pipeline was already the strongest operational work in
the repository: `pg_dump -Fc`, validated by reading the archive back with
`pg_restore --list`, uploaded off-host, size-verified at the destination, and
refusing to advance the recorded last success until the artifact had actually
left the machine (ADR-075).

`BACKUP_S3_SSE` was optional, and the comment beside it argued for that: a
bucket policy might already enforce encryption, and some S3-compatible stores
reject the header.

What that leaves is a silent failure. A deployment that never set it got a green
run, a verified remote artifact and a plaintext copy of the whole database in a
bucket, with nothing anywhere saying so. And the file is not a subset of the
platform's data — it is all of it: every conversation, every phone number, every
lead, every email address, every invoice. Workspace WhatsApp credentials stay
encrypted inside the dump, because the AES key ring lives in the environment
rather than in the database (ADR-034). Nothing else does.

**Decision.** `BACKUP_S3_SSE` is required whenever `BACKUP_DESTINATION=s3`, and
the run fails closed without it.

```
BACKUP_DESTINATION=none + BACKUP_ALLOW_LOCAL_ONLY=yes
    -> returns before uploading. Nothing leaves the host, so nothing has to
       leave it encrypted.

BACKUP_DESTINATION=s3
    -> BACKUP_S3_SSE must be AES256 or aws:kms
    -> --sse is passed on the upload
    -> head-object must report that algorithm on the object
    -> only then does the run continue to retention and to success
```

There is **no environment detection in the shell scripts**, and none is needed.
The distinction that already exists — `BACKUP_ALLOW_LOCAL_ONLY`, which
production Compose never sets and a test asserts as much — is exactly the
distinction this needs, because it separates "a dump that leaves this host" from
"a dump that does not". The rule attaches to the upload rather than to an
environment name.

**Why explicit SSE rather than a verified bucket default.** A bucket default is
a reasonable way to run a bucket and a poor thing to *check*.
`GetBucketEncryption` is not implemented by every S3-compatible store this
script exists to serve, it needs a permission the backup credential does not
otherwise want, and it describes the bucket's policy rather than the object that
was just written.

Measured rather than assumed. Against a MinIO with a KMS configured and no
explicit bucket rule — a store that both can encrypt and does:

```
$ aws s3api get-bucket-encryption --bucket wasla-backup-drill --endpoint-url ...
An error occurred (ServerSideEncryptionConfigurationNotFoundError) when calling
the GetBucketEncryption operation: The server side encryption configuration was
not found
```

A contract built on that answer would refuse a correctly configured store and
would have nothing to say about the object it just wrote. So the contract is the
smaller and checkable one: ask on the request, read it back off the object.

**What is verified, and what is not.** The `head-object` that already checked
the size now asks for `[ContentLength,ServerSideEncryption]` and requires the
algorithm to equal what was asked for. One round trip, both questions, so the
guarantee costs nothing the size check was not already paying.

The KMS key id is deliberately *not* compared. The store answers with a full ARN
whatever an operator configured — a bare id, an alias, an ARN — so a string
comparison would fail on correct configurations and prove nothing about wrong
ones. That the object is encrypted under KMS is the property this can check, and
it is the one that matters here.

**No custom cryptography.** Nothing here encrypts anything itself. A dump is a
file, and the platform storing files encrypts it; inventing a key-management
story in a POSIX shell script would be a worse answer than the provider's, and
would need its own review, its own key rotation and its own restore path.
Client-side encryption remains available as future defence in depth for a
deployment whose object store is a third party it does not trust with
ciphertext-at-rest, and it is not this.

**Fail closed, and what that costs.** A store that cannot honour the request
fails the run. Drilled against a MinIO with no KMS:

```
upload failed: ... An error occurred (NotImplemented) when calling the PutObject
operation: Server side encryption specified but KMS is not configured
backup: FAILED: the dump was not stored off this host
EXIT=1

status.json  outcome=failure  failed_stage=upload
             last_success_at=2026-09-04T11:10:52Z   <- the previous good one
bucket       empty
```

That deployment now has no backups until it configures a store that can encrypt,
and it can see that it has none, which is the whole point: the alternative is a
green run over a plaintext copy of every customer's messages.

**One thing fixed alongside it.** A failed run carried `last_success_at` and
`last_success_artifact` forward and reset `last_success_bytes` to zero — so the
status file said the last good backup was an empty file, which is false and
frightening in exactly the situation somebody is reading it. The byte count now
travels with the artifact name it describes.

**Credential separation is untouched.** The backup service holds
`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` and no application process does;
the API and the worker hold `MEDIA_S3_*` and the backup service does not.
`BACKUP_S3_SSE_KMS_KEY_ID` is a key *name*, not a credential, and adds no
permission to either side. Both directions are asserted in
`tests/integration/test_deployment_configuration.py`.

**What is proved rather than argued.** The full drill ran against a real MinIO
with a real dump of the local database: refused with no `BACKUP_S3_SSE`; refused
with a value the S3 API does not define; uploaded and verified
`encrypted AES256` with it set; the object as MinIO wrote it to disk carries
`X-Minio-Internal-Server-Side-Encryption-Sealed-Key` and does not contain the
`PGDMP` magic the plaintext dump starts with; and `fetch_backup.sh` brought it
back and `pg_restore --list` read it. The store that ignores `--sse` and answers
200 — the case no real store here reproduces on demand — is covered by
`tests/integration/test_backup_upload.py`, whose stub CLI models it directly.

---

## ADR-091 — Bounded Writes, and a Storage Capacity the Rows Themselves Answer

**Context.** The audit found the one denial-of-wallet surface argument could not
close. Every other cost this platform incurs is metered and capped: AI requests
are reserved per round under an advisory lock, output tokens are hard-capped in
code, media over 25 MB is skipped without a provider call, a flooding customer
still costs one turn per conversation per delivery. Storage was metered and
capped by nothing.

Two shapes of the same problem, and they want different answers.

### Part one: fields nobody bounded

Nine request fields carried no length at all. Four mattered:
`leads.custom_fields` and `agent_tools.config` are JSONB, `campaigns.description`
is `Text`, and template components are forwarded to Meta. Between the 32 MB
request cap and 300 requests a minute, an authenticated member could write
roughly nine gigabytes an hour of database nobody is billed for.

**A `max_length` is the wrong tool for a JSON field.** `{"a":{"a":{"a":…}}}` ten
thousand deep is about sixty kilobytes and would satisfy any plausible byte
budget, and what it costs is not size — it is whatever walks it next. So
`app/schemas/bounds.py` bounds four things at once: total compact UTF-8 bytes,
entries in any one container, nesting depth, and the length of any single
string.

The walk is **iterative, with an explicit stack**, and that is not a style
preference. The value being judged may be nested past Python's recursion limit,
and a validator that raised `RecursionError` would turn a request that should be
a 422 into a 500. Size accumulates as it walks and is checked inside the loop,
so a value that has already busted the budget is refused without being
serialised and without the rest of it being visited.

The template bounds are sized against Meta's published limits — a template's
whole text is capped at 1,024 characters, a header or footer at 60, a button
title at 20, at most ten buttons — and are stated as a bound on a *request
body*, not as a claim about what Meta accepts. That is the same distinction
`MAX_TEMPLATE_VARIABLES` already draws, and it matters: Meta remains the
authority on its own contract, and what this guarantees is only that nothing
large reaches the database or the provider in order to find out.

**Nothing echoes what it refused.** The rejected value is the thing that made
the request too large to keep, and a 422 body travels — proxy logs, APM
payloads, error trackers, HAR captures. `_safe_validation_errors` already strips
`input` and `ctx`; these messages describe the constraint and never the content,
and a canary test pins it.

The rest got ordinary bounds: a campaign description at 2,000 characters, a lead
budget at the `Numeric(14, 2)` its column already is, a per-tag length restating
what the service enforces, and the refresh and invitation tokens at 4 KiB —
those two because both routes are reachable *without a session*, so an unbounded
field there hands PyJWT or SHA-256 a multi-megabyte string once per anonymous
request.

`tests/unit/test_request_field_bounds.py` asserts the property rather than the
nine fixes. It walks every request component the OpenAPI document reaches, and a
tenth unbounded field fails the build or gets an exemption somebody had to
write, with the reason and where the bound actually lives.

### Part two: storage capacity, and why `usage_events` cannot answer it

Bounding fields does nothing about the object store, and the object store is
where the real liability is. `LimitKey.STORAGE_BYTES` closes it.

**The obvious source is the wrong one.** `usage_events` is the single
authoritative record of what a workspace has consumed and is append-only by
design (ADR-030). `STORAGE_USED` is written when bytes are stored and nothing
ever subtracts when retention deletes them — so it answers "how much has this
workspace ever stored" and cannot answer "how much is it holding". A workspace
that uploaded a gigabyte and purged it has consumed a gigabyte and is holding
nothing, and a capacity limit reading that meter would refuse them for space
they gave back.

So the capacity is a `SUM` over `message_media.byte_size` for the rows whose
`storage_state` still names an object. `OCCUPYING_STORAGE_STATES` is defined by
what it excludes, which is the safer direction: `ABSENT` names no object and
`PURGED` has had its deleted and its key cleared. `MISMATCHED` counts because
that object is still in the bucket and is deliberately never deleted;
`PURGING` counts because a delete in flight is not a delete that happened.

**The committed intent is the reservation**, and that is the part that makes the
whole thing work without a second ledger. ADR-087 already commits a row naming
an object before the object can exist. `PENDING` counts toward capacity, so:

```
intent committed        -> claims its bytes
PUT succeeds, STORED    -> still claims them
PUT never lands         -> reconciler sets ABSENT, key cleared, space returned
crash after the PUT     -> reconciler sets STORED, space stays claimed
retention purges        -> PURGED, space returned
```

Every one of those is a state transition that already existed. There is no
counter to drift, nothing to reconcile, and no crash window in which the
accounting and the store disagree — the row that says an object exists is the
row that says it costs something.

**Concurrency** is the same advisory lock `consume` uses, keyed on (workspace,
limit). `EntitlementService.reserve` takes it and answers under it; the caller
writes the occupying row in the same transaction, and the lock is held until
that transaction commits. Two eight-megabyte uploads into ten megabytes of room
therefore serialise: the first commits its intent, the second counts those bytes
and is refused. Drilled on two real connections against real PostgreSQL, because
a fake cannot tell a lock that works from one that does not.

The lock is held for the length of an `UPDATE`, not for the length of a network
write — the media path commits the intent and does the object PUT outside any
transaction, which is what ADR-080 is for.

**Why `reserve` rather than `consume`.** `consume` records what it reserved into
`usage_events`. This cannot, because what occupies storage is a media row the
caller is about to write, and writing it here would put the media protocol
inside the entitlement service. So the contract is stated rather than implied,
and a caller that takes the lock and commits nothing has serialised for nothing
and granted nothing — the safe direction.

**Where it is enforced, and the asymmetry that matters.** An **inbound**
attachment is recorded `SKIPPED` with the reason on its row. A customer's
WhatsApp message is never refused for the business's billing — it is stored,
projected and answerable — and what is refused is writing another object into a
store the workspace has already filled. An **authenticated upload** is refused
with a 402 *before* Meta is asked to do anything, because that is a request
somebody made and can act on, and discovering the problem after the customer
already has the attachment leaves a choice between an unrecorded send and an
over-quota write.

**What counts as storage, stated explicitly.** Object storage — attachments,
inbound and outbound. Knowledge documents are database rows bounded by
`KNOWLEDGE_DOCUMENTS` and a 400,000-character content limit, and do not touch
the object store. Database metadata and JSON are bounded per record by part one
rather than by this quota, because an exact PostgreSQL byte-accounting system
built to count small JSONB columns would cost more than it protects.

**The number is a safety ceiling, not a price.** Migration `0043` writes the
same 50 GiB onto starter, pro and business. Inventing a tier here would be a
migration deciding pricing, and a limit a customer hits is one somebody has to
have agreed to sell them; what the platform can decide on its own is that an
authenticated workspace must not create unbounded cost. Fifty gigabytes is about
two thousand maximum-size attachments. Enterprise is left without the key,
because that is what "custom" means in this catalogue, and a deployment that has
already set its own value keeps it — the migration writes only where the key is
absent.

---

## ADR-092 — The Transcript Is Committed Before an Agent Can Be Asked to Read It

**Context.** ADR-089 closed the case where a job named a row that was not
visible yet: the worker asked for it, got nothing, and the retry policy handled
it. Auditing the other queue producers turned up the same *ordering* with a
different and worse consequence.

The media worker read a file and queued the agent turn from inside the
transaction that wrote the transcript:

```
BEGIN
  download the file, commit the object intent, finalise it   (ADR-087)
  understand it -> transcript on the row, flushed
  take the conversation gate, count what is still unresolved
  ENQUEUE the agent job          <- the queue can be read from immediately
COMMIT                           <- the transcript becomes visible only now
```

`Database.session` commits when the handler returns, so a worker blocked on
`BLMOVE` could take that job before the transcript existed for anybody else.

**Why no retry could have fixed it.** In ADR-089's race the row was missing, so
a scoped repository raised, the failure classified as `not_found`, and one
extra attempt was enough. Here the conversation is committed and visible; only
the transcript is not. Nothing raises. The turn builds a context that is
complete, well-formed and wrong:

```
media worker transaction         : OPEN, uncommitted
agent jobs already queued        : 1
conversation visible to the agent: 1 row
transcript visible to the agent  : None
agent context it would build     : How much for this?
                                   [image, not yet read]

media worker transaction         : COMMITTED
agent context it would build     : How much for this?
                                   [image] A blue three-seat sofa with a
                                           wooden frame.
```

`[image, not yet read]` is a line `memory.py` writes for exactly this state and
whose own comment said it was "not normally reached: an agent job is not
enqueued while anything on the conversation is unresolved". It was reachable,
and reaching it means the customer is answered about a photograph nobody looked
at. A delay-and-retry would be worse than nothing: there is no signal to retry
*on*, and by the time one could be invented the answer has been sent.

**Decision.** `_release_conversation` decides; it does not queue.

```
TX   read the file, resolve the row, take the gate, count siblings   -> COMMIT
--   the transcript is now visible to every other transaction
     release this job, and queue the agent turn if the release was ours
```

**The gate still decides alone.** What has to be serialised is the media row's
final state and the count that reads every sibling's, and both are still in one
transaction that commits while the lock is held. A sibling cannot commit its own
row without waiting at the gate first, so only the worker that finishes last can
see a count of zero. Moving the *queueing* out of the transaction does not move
the *decision*, which is why two attachments still produce one turn.

**The crash window this opens, and what closes it.** Committing first means a
process that stops before queueing has read a file nobody will answer. Nothing
new was built for that. The media job is still reserved, so its lease runs out,
the reaper requeues it, and the retry finds the row already `READY` — the
download and the read both return early — takes the gate, counts zero and
queues the turn. The reservation *is* the record that the release is still
owed, which is why this needs no outbox, no dispatch table and no new column.

**The release is the claim, and it is why nothing doubles.** `release` now
returns whether this call was the one that removed the in-flight entry, exactly
as `dead_letter` and `schedule_retry` already did, and the turn is queued only
if it was. Two live workers on one file — what a reclaimed lease produces — end
with one queued turn between them: the reaper took the slow worker's entry, so
its release removes nothing and it declines, leaving the replacement to queue
the turn it already queued. Before this change both would have queued one.

The residual window is the two adjacent Redis commands inside `release`
followed by the push, which is the same shape `dead_letter` and `schedule_retry`
have carried since they were written: a crash between them costs the reply and
is bounded by one visibility timeout. Closing it would need the pair to be one
scripted operation, which is a real answer to a real problem at a scale nobody
here has reached.

**Human takeover is still authoritative, and is not part of this.** Releasing a
conversation asks for a turn; it does not authorise one. The orchestrator
refuses a conversation a colleague owns before it calls a provider, and re-reads
the mode after the inference in case they took it over while the model was
composing (ADR-080). Both checks are unchanged, and both are now driven from the
media path as well.

**What is proved rather than argued.**
`tests/integration/test_media_release_ordering.py` holds the media worker's
transaction open at the moment of the decision, against real PostgreSQL and
real Redis, and asserts the agent queue is empty and the transcript invisible —
where the same drill before the fix showed one queued job and a context reading
`[image, not yet read]`. It then drives the crash after the commit, the
reclaimed lease, two attachments, an unreadable file, and a takeover in both
directions.

---

## ADR-093 — The Send Intent Is Committed Before Meta Can Deliver Anything

**Context.** `MessagingService._dispatch` staged the outbound message row,
flushed it, called Meta with the transaction still open, and committed
afterwards:

```
BEGIN
  stage the message row, FLUSH        <- staged, not durable
  POST Meta                            <- the customer's phone
  record the provider's message id
COMMIT                                 <- everything above becomes durable now
```

A flush is undone by the same rollback that loses everything else, so a process
that stopped between the send and the commit had put a message on somebody's
phone and left no record of it anywhere. Reproduced against real PostgreSQL
before anything changed:

```
=== 1. connection lifetime, pool_size=1 max_overflow=0 ===
send parked inside the Meta call : yes
database connections checked out : 1
verdict                          : HELD across the provider call

=== 2. Meta accepts, then the process stops before COMMIT ===
messages Meta accepted           : 1
outbound rows Wasla can find     : 0
RESULT: the customer has a message Wasla has no record of.
```

The second is the expensive one, and it is expensive for the reason ADR-088's
was: nothing in Wasla's own data disagrees with itself. No row, no error, no
counter. The only place the message exists is the recipient's phone — and the
follow-up or campaign that asked for it looks untouched, so the next sweep asks
again.

**Decision. Commit the intent, then ask Meta.** ADR-087's argument applied to
messages instead of bytes:

```
TX1   the send intent, and whatever the caller ties to it        -> COMMIT
--    (media only) upload the file. Provably delivers nothing.
TX2   state REQUESTED                                            -> COMMIT
--    ask Meta to deliver. No transaction, no pooled connection.
TX3   record what came back
```

Both orders fail; only one fails recoverably. Send-then-commit leaves a message
nobody can find. Commit-then-send leaves a row saying a message may have gone
out, which a person can read a conversation and settle. The gap TX2 leaves —
dying between its commit and the socket — resolves the safe way by
construction: the row overstates what happened, which costs somebody a look
rather than costing a customer a second message.

**`delivery_state`, because `status` cannot express the new state.**
`MessageStatus` answers "what happened to it" and is advanced by Meta's own
status webhooks. The question the protocol has to ask is different — *may this
message be sent to Meta now, and might Meta already have taken it* — and four
values answer it: `claimed`, `requested`, `sent`, `undelivered`. NULL on every
inbound message, because none of this describes one.

**The media path has two phases for the reason the Paymob path did.** A media
send is two Meta requests and only the second delivers anything: uploading a
file returns a handle valid for one message and reaches nobody. So the upload
runs while the state is still `claimed`, and a failure there is an ordinary
undelivered send rather than an outcome somebody has to investigate. Collapsing
the two would turn every failed upload into an unresolved message.

**There is no unique index here, and that is the difference from ADR-088.** An
invoice may be charged at most once, so a partial unique index on `invoice_id`
is the guarantee. A conversation may be written to as often as a business likes;
a second message to the same customer is the product working. What stops a
repeat is that no caller may act on a `requested` row — a rule about reading
rather than about writing.

**A definite refusal is not an unknown, and the client now says which.** Every
failure used to arrive as `ExternalServiceError`, so "Meta read this and
declined it" and "nobody knows whether Meta took it" were the same value — and
the follow-up and campaign sweeps retried both. A read timeout could therefore
put a second copy of a nudge on somebody's phone, which is precisely the
duplicate the client's own retry policy refuses to make one line lower down.
Two types now carry the distinction:

| Failure | Raises | May the caller send again? |
| --- | --- | --- |
| 429, connection error | `SendNotAttemptedError` | yes — nothing left this process |
| 4xx | `SendNotAttemptedError` | yes — Meta read it and declined |
| 5xx, read timeout | `UncertainDeliveryError` | **no** |

**There is no reconciler, and that is a statement about Meta rather than an
omission.** ADR-088 could ask Paymob what became of an attempt, because Paymob
publishes a transaction inquiry keyed on an identifier this system generated and
committed first. Meta's send endpoint takes no idempotency key and offers no
lookup on anything Wasla holds before it answers, so an unanswered request
cannot be asked about — by anyone, ever. `requested` is therefore terminal in
practice, and the honest thing to do with it is show it to a person rather than
invent a sweep that guesses. `ix_messages_unresolved_delivery` is the query that
finds them; on a healthy deployment it is empty.

**The sweeps had to change, and this is the part that is not obvious.** A row
lock ends where its transaction does. The follow-up sweep claimed a batch with
`FOR UPDATE SKIP LOCKED` and held it across every send; the campaign sweep did
the same with campaigns and with the recipients inside them. Committing
part-way through a send would have dropped every one of those locks at the first
message and let a second replica take the rows behind it — trading an
unrecorded send for a duplicated one, which is worse. So both sweeps now claim
in one short transaction, **commit a lease**, and process one row per
transaction after that:

```
TX1  claim the due rows and push their next-due time out    -> COMMIT
--   the lock is gone; the lease is what keeps others off
TXn  one transaction per row, re-claimed by id
```

The lease is a committed timestamp rather than a held lock, which is the shape
ADR-088 gave payment reconciliation. Neither sweep needed a new column: the
follow-up's is `scheduled_at`, which its claim already filters on, and the
campaign's is `next_send_at`, which is the rate limiter's own state and which
`dispatch_batch` overwrites when the batch finishes.

**A crashed send is named on the row that asked for it.** `_dispatch` takes a
`link` hook the caller uses inside TX1, so a follow-up or a campaign recipient
records *which* message was staged for it before Meta is asked. A worker that
dies mid-send therefore leaves a row that says "a message exists for me and
nobody resolved it", and the next sweep abandons it rather than sending again.
The invariant is stated where it is read: **a pending follow-up or recipient
naming a message is one whose send did not resolve** — the retryable failure
path unlinks, because a message Meta explicitly declined is a finished
undelivered send and the next attempt makes a new one.

**Consequences.**

A send no longer holds a pooled connection across a Graph API round trip. On a
pool of one with the send parked at the provider, `checkedout()` is 0 where it
was 1 — the property ADR-080 gave the agent turn, now held by the messaging
path the audit named as the exception to it.

A follow-up or a campaign recipient can now end in `FAILED` for a reason that is
not a failure: "WhatsApp did not confirm this message, so it was not sent
again". That is a real behaviour change and it is the point. The previous
behaviour was to try again, and trying again is how somebody receives the same
message twice.

A campaign batch is now one transaction per campaign rather than one per sweep,
so a broken campaign can no longer roll back the batch a different workspace
sent in the same pass.

**What is proved rather than argued.**
`tests/integration/test_outbound_delivery_protocol.py` parks a real send inside
a provider double and asserts, from a *different* transaction, that the intent
is committed and the pool is empty; kills a session after Meta accepted and
asserts the send is still findable; and drives a timeout, a rejection, a rate
limit, a template, a file and a failed upload through the same protocol.

---

## ADR-094 — Platform Authority Is Granted by a Command, and the Command Is Audited

**Context.** `users.platform_role` was nullable, defaulted to null, and **no
code path anywhere wrote it** — not a route, not a service, not a migration, not
a script. The seven `/platform/*` routes were therefore unreachable in every
deployment that has ever existed, and the only way past that was an `UPDATE`
somebody typed at a psql prompt.

Read charitably, the absence of a route that grants platform authority is a
genuine security property: there is no privilege-escalation path because there
is no path. That part is worth keeping. What is not worth keeping is the rest of
it — an undocumented manual `UPDATE` is a step somebody gets wrong at two in the
morning, it validates nothing, and it leaves no record of who took authority
over every workspace on the platform.

**Decision. A command, not an endpoint.**

```
docker compose exec api entrypoint.sh platform-role list
docker compose exec api entrypoint.sh platform-role grant ops@example.com platform_owner
docker compose exec api entrypoint.sh platform-role revoke ops@example.com
```

The audience for granting authority over every workspace is whoever can already
exec into a container, and that is exactly the audience a command has. A route
would have needed a caller who already held the role — which answers the
bootstrap question with itself — and would have put the platform's own
escalation path on the internet for an operation performed a handful of times in
a deployment's life. `app.workers.queues` made the same argument for replay
(ADR-071) and this is the same shape: argparse, an exit code, output that is the
point.

**A general grant/revoke tool rather than a one-shot bootstrap.** "Only when no
owner exists" was considered and rejected: an operator adding a second
administrator, or removing somebody who has left, would be back at the psql
prompt, which is the thing being fixed. A general tool is acceptable precisely
because every action it takes is audited, and platform authorization is
unchanged by it.

**Nothing here creates an account.** A role can only be given to a user who
already exists and signed up in the ordinary way, so the worst this command can
do is change what an existing identity is allowed to do. That is bad enough to
audit and not bad enough to need two people.

**The actor is `SYSTEM`, and that is honest rather than lazy.** The person
running this is at a shell; there is no authenticated user to attribute the act
to. Recording the *target* as the actor would say somebody granted themselves
the platform, which is worse than saying nothing. What the entry does name is
the account, the role, and the role it replaced — and `tenant_id` is null,
because a platform act belongs to no workspace and that is what makes it visible
in the platform trail.

**Matching is exact.** An email address or a full user id, no prefixes and no
"did you mean". A fuzzy match here grants platform authority to somebody who was
not named.

**Granting is idempotent, and revoking refuses the last owner.** Re-running after
a failed deploy changes nothing and writes no entry, so the trail does not fill
with acts that did not happen. And an installation with no platform owner has no
supported way back except this same command; refusing to remove the last one
stops an operator locking themselves out of the dashboard at the moment they
most need it. Revoking anyone else, once a second owner exists, is allowed.

**No token is invalidated, because none carries the role.**
`require_platform_roles` reads `user.platform_role` off the account row that
authentication already loads — the same mechanism that makes membership
revocation immediate (ADR-036). A grant takes effect on the next request and a
revocation takes effect at once, and neither needs `token_version` moved, which
would sign somebody out of every workspace to change something about the
platform.

**What is proved rather than argued.**
`tests/integration/test_platform_role_command.py` grants the first owner against
a real database and reads back the entry; drives both refusals; asserts a
partial address matches nothing; asserts the vocabulary is held by argparse so a
typo never reaches the database; and asserts that no route on the application
exposes any of it.

---

## ADR-095 — Platform Staff Reading Across Workspaces Leave a Trail

**Context.** Every platform *write* was audited — a payment recorded, an invoice
voided, an account disabled or restored. No platform *read* was.
`GET /platform/overview` and `GET /platform/tenants` returned cross-workspace
figures and a searchable list of every customer on the estate, and neither
wrote anything down.

That asymmetry was defensible on the reasoning `AuditAction` already states:
reading a page is not audited, because a row per page view buries the acts that
matter under a million that do not. And it stops being defensible at exactly the
point a customer asks *who looked at our workspace* — a question the trail was
built to answer and could not.

**Decision. Audit the reads on this router, and no other read in the API.**

What makes these different is not that they are reads. It is whose data they
are. A workspace administrator reading their own inbox is looking at their own
business. A platform administrator reading the estate is looking at somebody
else's, and there are perhaps a handful of such people making a handful of
requests a day — so the volume argument that keeps ordinary reads out of this
table simply does not reach them.

| Route | Sensitive? | Action | Target workspace | Stored in the entry |
| --- | --- | --- | --- | --- |
| `GET /platform/overview` | Aggregate only | `platform_overview_read` | none | resource, whether a window was given |
| `GET /platform/tenants` | **Names customers and their traffic** | `platform_workspaces_read` | none | resource, count returned, whether searched, whether filtered |
| `GET /platform/audit-logs` | **Another workspace's whole trail** | `platform_audit_log_read` | when narrowed to one | resource, count returned |

**The aggregate route is audited too, and that is a deliberate answer to a
question the audit left open.** The reads there name no workspace, so nothing
about a particular customer is disclosed — but "who was looking at us at all" is
part of what a privacy trail answers, and six requests a day costs nothing.
What is *not* recorded is the window boundary: a date range is a filter, and
filters are how an operator narrows to one customer.

**The entry names the class of data, never the data.** No search term — somebody
looking for one business types an address as readily as a company name, so
recording it would make the trail a copy of the thing it exists to police. No
workspace name, no filter values, no customer content. A count and a boolean say
how much was seen and whether it was narrowed, which is what an investigation
needs.

**A workspace id is the subject of an entry rather than its payload.** It is
recorded on the audit-log read, because "somebody read *your* trail" is
precisely the access a customer is entitled to be told about, and an entry that
declined to say which workspace would be unusable for the purpose it exists for.

**It fails closed by inheriting rather than by choosing.** The entry is staged in
the request's own session and `CommittingRoute` commits that transaction before
the response is emitted (ADR-062), so a failure to record the access is a
failure to serve it. That is the rule `AuditTrail` already states for writes —
"if we cannot say who disconnected the number, we do not disconnect it" — and it
needed no new machinery to hold here. Nothing swallows.

**The entry is written after the read, not in a dependency.** A request the guard
turned away is not an access. Recording in a dependency would have made every
403 look like a successful read, and a trail that cannot tell "somebody read
this" from "somebody tried" is one nobody can act on.

**The existing `audit_logs` table, not a second one.** It already carries a
nullable `tenant_id` for platform acts, an actor kind that distinguishes
platform staff, a bounded action vocabulary and a `meta` column. A separate
read-log would have split the answer to "what did this person do" across two
tables, which is the shape of an investigation nobody wants to run.

**Consequences.**

The audit log now contains entries generated by the people reading it, which was
already true of platform writes and is the point: `/platform/audit-logs` shows
its own reads, and the platform owner is not exempt.

Three actions rather than one, because they are three different amounts of
access and an investigation filters on which. The vocabulary stays bounded and
these are metric-safe names carrying no identifier.

**What is proved rather than argued.**
`tests/integration/test_platform_access_audit.py` drives the real routes with
the real guard against a real database: it asserts an entry per read, that the
workspace is named where one was, that a canary search term and a canary
workspace name reach no column and no `meta` field, that a member with no
platform role produces none, and that a refused request leaves nothing behind.
A last test enumerates the router's read routes from the OpenAPI document and
asserts each produces exactly one entry, so a route added later without one
fails here.
## ADR-099 — Platform Ownership Outranks Platform Administration, and One Owner Always Remains

**Context.** Two platform roles existed and were the same thing. All eleven
`/platform/*` routes sat behind `PlatformStaffDep`, which admits an owner or an
admin; `PlatformOwnerDep` had been written for the distinction and guarded zero
routes; and `AccountService.delete` and `.disable` asked exactly one question
about the target — *is it the caller?* — and never *what is it?*

The consequence was demonstrated at runtime. A platform admin disabled one
platform owner, tombstoned a second, tombstoned a third, and went on reading
`/platform/tenants`. Live platform owners afterwards: zero. A tombstone is
documented as never reusable, so the accounts were not recoverable; only the
*authority* was, through the operator command, by somebody with a shell on the
deployment.

Beside it sat a quieter version of the same hole. `PlatformRoleService.owners()`
was `select(User).where(User.platform_role == PLATFORM_OWNER)` — no lifecycle
filter at all. A tombstoned account keeps `platform_role`, so a deleted owner
counted as "remaining", and the guard whose stated purpose is to stop an
installation losing every platform owner could be satisfied by an owner who no
longer existed. Delete one of two owners, revoke the survivor, and the command
agrees. No attacker is involved; that is the order an operator does things in.

Neither reached customer data. A platform role grants nothing inside a
workspace, and that boundary held under everything the audit threw at it. What
was at stake was the platform's ability to administer itself.

**Decision. Rank the two roles, define "live platform owner" exactly once, and
make the count and the mutation one critical section.**

`PLATFORM_OWNER > PLATFORM_ADMIN`. An admin may not disable, delete, or revoke
the role of an account holding platform ownership. An owner may act on any
platform account, including another owner, while at least one live owner would
remain afterwards.

*Live* means `platform_role = PLATFORM_OWNER AND is_active AND deleted_at IS
NULL`, written once in `app/platform/hierarchy.py` and imported by every caller.
That single definition is the actual repair. The bug was never a wrong `WHERE`
clause somebody could have spotted in review — it was that "is a platform owner"
had two independent spellings, one in the account lifecycle and one in the role
lifecycle, and they disagreed about what a deleted account is. A second reviewer
reading either one would have found nothing wrong with it.

**Why a target-aware dependency rather than `PlatformOwnerDep`.** The obvious
fix is to put `DELETE /platform/users/{id}` behind the owner-only dependency
that already exists, and it is the wrong one: it repairs the boundary by
deleting the job. Shutting down an abusive or compromised customer account
*now* is ordinary platform administration, and an installation whose owner is
asleep should not have to wait for them. The distinction that matters is not who
is calling — it is who is being called about. So `PlatformAccountTargetDep`
resolves the target and applies the hierarchy, two routes carry it, and the
other nine keep plain staff authority. `enable` is deliberately among the nine:
it is the only account route that *restores* authority, so it cannot be the path
by which an installation loses its owners, and it is the way back if they are
ever suspended.

**Why the service checks again.** A route dependency protects the routes it is
attached to. `AccountService` is a service, and the next caller — a second
route, a worker, an operator command — inherits nothing from it. The finding
reached HTTP precisely because one layer held the only guard and the other was
assumed to, so the two layers now answer independently.

**Why a lock, and why a singleton one.** Every guard here reads a set and then
acts on it, which is check-then-act and is worth nothing unserialised: two
owners removing each other at the same instant both read "two owners, mine may
go" and both commit. `require_surviving_platform_owner` takes
`pg_advisory_xact_lock` before it counts, so the count, the decision and the
mutation are one section. An advisory lock rather than a row lock because the
invariant is about a *set* and no row represents it — and the specific race is
two transactions each locking the row it is about to remove, which serialises
nothing, because they are different rows. This is the same architectural shape
`WorkspaceService` uses for the tenant owner set via `TenantRepository.lock`;
the only difference is that a workspace has a row to lock and a platform does
not.

**Why a tombstone stops holding the role.** Deletion clears `platform_role`
while writing the tombstone, and the role the account held is recorded in the
audit entry's `previous_platform_role`. History is kept where history belongs,
and the live authority table stops asserting something untrue. This does not
replace the lifecycle filter — tombstones written before this change keep their
column, and the filter is what makes them harmless — it is the second lock on
the same door, making the data true rather than only the readers careful.

**Consequences.**

A platform admin now sees `403 permission_denied` on two routes they previously
had, against one class of target. Everything else they could do, they still can.

Four paths can take platform ownership away and all four are guarded: the two
HTTP routes, `roles revoke`, and the demotion hidden inside `roles grant <owner>
platform_admin` — a command whose name suggests it only ever adds. That last one
is the reason the invariant follows the *shape of the act* rather than the
subcommand it arrived under.

`grant` also now refuses a deleted account outright and a disabled one until it
is re-enabled. Writing authority onto a row that can never authenticate again
produces an audit entry saying somebody was made a platform owner, and no owner
at the end of it.

**What is proved rather than argued.**
`tests/integration/test_platform_hierarchy.py` drives the full actor-by-target
matrix over HTTP and checks the row after every call, because the finding *was*
a 200 that tombstoned an owner — a status code alone would not settle it. It
also covers self-delete and self-disable for both roles, which had no test at
all and whose guard a mutation had already been shown to survive silently.
`tests/integration/test_platform_owner_concurrency.py` races all four removal
paths against each other on a real database with committed transactions and a
forced lock hand-off; in each, exactly one removal lands and one live owner
remains. `tests/integration/test_platform_role_lifecycle.py` asks the "live"
definition about every lifecycle state an account can be in, in both directions,
so a guard that refused every revocation would fail as loudly as one that
allowed the last.

---

## ADR-100 — Six Parent/Child Relations Are Tenant-Agreed in the Database

**Context.** Every tenant-owned table carries `tenant_id`, and every foreign key
between two of them referenced the parent's `id` alone. PostgreSQL therefore
accepted a conversation in workspace A whose contact belonged to workspace B,
and an audit demonstrated it with a direct `INSERT`.

Nothing in the application builds such a row. Conversations and contacts are
created only by the webhook ingestion path, which derives every id from one
resolved account inside one tenant-scoped service, and a sweep of ten relational
invariants across the schema found zero violations other than the one inserted
by hand. This was never a reachable defect and is not recorded as one.

What it was is the difference between two claims that sound alike. "No code path
does this" is a property of today's call graph, and it has to be re-established
by every reviewer of every writer anybody adds. "This cannot be" is a property
of the schema, and it re-establishes itself.

**Decision. Composite foreign keys of the form `(tenant_id, parent_id) ->
parent(tenant_id, id)` on six relations, and deliberately not on the other
twenty-four.**

```
conversations    -> contacts            whose conversation this is
conversations    -> whatsapp_accounts   which number it arrived on
messages         -> conversations       the transcript itself
documents        -> knowledge_bases     the corpus a document joins
document_chunks  -> documents           what a retrieval actually reads
document_chunks  -> knowledge_bases     how a retrieval scopes itself
```

**Why these six and not all thirty.** Adding constraints mechanically is the
failure mode this decision exists to avoid. The schema's other tenant-to-tenant
relations include `usage_events`, `analytics_events` and `campaign_recipients` —
high-volume tables whose worst case under a mismatch is a wrong number on a
dashboard. These six carry customer messages and the corpus a retrieval answers
from, where a mismatch would be a confidentiality event. A rule that cannot say
why it stops is a rule that will be applied to the write path of the largest
table in the system by somebody who read it as a checklist.

`document_chunks` gets both its parents rather than one, because it is the table
a retrieval reads and `KnowledgeRepository.search` filters chunks by
`knowledge_base_id` directly — that column is a scoping field in its own right,
not a denormalised convenience, and pinning only `document_id` would leave the
row half-anchored.

**Why the parents gain a unique constraint that cannot fail.** `UNIQUE
(tenant_id, id)` on a table whose primary key is `id` is not a uniqueness claim;
a composite foreign key can only reference a uniquely constrained set of
columns, and this is the target. It is worth a comment at each site, because it
reads as redundant and removing it would silently take the constraint with it.

**Why the single-column keys were dropped rather than kept alongside.**
`(tenant_id, child_id)` referencing `(tenant_id, id)` already guarantees a
parent row with that id. Keeping `child_id -> parent.id` beside it is the same
check paid for twice on every insert into the two largest tables in the schema.
`ON DELETE CASCADE` carries over unchanged and the explicit indexes on the child
columns are untouched — they serve queries, not the constraint.

**Why the migration refuses rather than repairs.** `ALTER TABLE ... ADD FOREIGN
KEY` validates existing rows, so a deployment holding a crossed row fails on the
constraint. Migration 0053 runs the six counting queries first only so the error
names the rows instead of the constraint. It deletes and rewrites nothing: a
cross-tenant row is evidence of something worth understanding, and a migration
is the wrong place to decide what that was.

**Consequences.**

The invariant is now structural for the relations where it matters most, and
`docs/AUTHORIZATION.md` §6.19 records which those are and why the rest are not —
so the next person to ask "why only six" finds the reasoning rather than
inferring an oversight.

`tenant_id` on the constrained children now participates in more than one
foreign key, which broke a metadata test that unpacked `tenant_id.foreign_keys`
as a single value. That test now selects the key by its target table, which is
the question it always meant to ask.

**What is proved rather than argued.**
`tests/integration/test_tenant_relational_integrity.py` writes every probe as
raw SQL, deliberately: going through a repository would test the application's
tenant scoping, which is the layer this is meant to do without. Each of the six
relations is attempted with a parent from another workspace and refused by
PostgreSQL, and each is paired with the same statement using a same-workspace
parent and accepted — without that half, a constraint that rejected everything
would pass. A last test runs the migration's own six counting queries against a
populated schema, so the code that guards a deployment at three in the morning
has been executed at least once.

**Addendum (2026-09-19, CRM-01).** The premise that no API path builds a
crossed row was false for `follow_ups.lead_id`: `POST /follow-ups` stored another
workspace's lead and answered 201, and a nonexistent id answered 409 - a
cross-tenant reference and an existence oracle. Migration 0068 makes the CRM
relations composite as well (follow-up to lead and conversation, lead to contact
and conversation, note and activity to lead; `docs/AUTHORIZATION.md` §6.19), with
`ON DELETE SET NULL (column)` for the nullable ones so the tenant is never nulled
with the reference. The lesson generalises: a relation whose child id can arrive
in a request body is not "defence in depth" territory, and belongs in the set.

---

## ADR-101 — Inbound Is Attributed To Who Held The Number, Not Who Holds It

**Context.** The workspace behind an inbound WhatsApp event was resolved from
the *current* live claim on `metadata.phone_number_id`. That is the right
answer for current traffic and the wrong answer for an event that has been in
flight, and Meta retries an undelivered webhook **for up to seven days**.

So for a week after a number changes hands, a delivery can arrive carrying a
message the previous owner's customer sent — and it was projected into the new
owner's workspace. Body, customer phone number and profile name became a
`Message`, a `Contact` and a `Conversation` readable by any member of a
business that had never spoken to that person, and their agent was queued to
answer it. An audit reproduced it end to end.

Both businesses had proved control of the number to Meta. Neither did anything
wrong, and nothing about the event looks unusual, which is what makes it worse
than an attack: there is no misuse to detect and no party to hold responsible.

The same resolution silently dropped the *releasing* workspace's delivery
statuses. A status for a message A sent arrives, resolves to B, looks the
message up inside B, finds nothing, and logs — so every message A had in flight
at release time stayed `sent` with a null `delivered_at` for ever.

**Decision. A number's claim is a tenure interval, and routing asks which
interval contains the event.**

`whatsapp_accounts` gains `ownership_started_at`, set at claim time, which with
the existing `released_at` makes the half-open interval
`[ownership_started_at, released_at)`. Half-open because a release and the next
claim can share a timestamp when a number moves quickly, and a closed interval
would make that instant belong to two workspaces at once — the one answer this
must never give.

A column of its own rather than reusing `created_at`. The two coincide today
because `WhatsAppAccountRepository.connect` is this table's only writer and sets
both in one statement — but that is a fact about one call site, not an
invariant, and attributing a customer's message to a business is not a decision
to rest on a generic audit timestamp continuing to mean something specific.

**The property being protected is cross-workspace disclosure, not chronology,**
and that distinction decides the case a pure interval test gets wrong. A
provider timestamp can legitimately precede the claim it belongs to: clocks
drift, and Meta can hold a message sent moments before a claim committed.
Refusing those would drop real customer messages on numbers that have never
been handed over — which is most of them. So:

| Event timestamp | Resolved to |
| --- | --- |
| Inside a claim's tenure | That workspace |
| Outside every tenure, one workspace has ever held the number | That workspace |
| Outside every tenure, more than one has | **Nobody**; dropped and counted |
| Inside two tenures at once | **Nobody**; logged as a data-integrity error |

Row two is safe precisely because there is no other workspace the message could
belong to. Row three is where the finding lived, and dropping is the right
answer: losing a stray message costs one conversation, and handing it to a
stranger cannot be undone.

**Never fall back to the current owner.** That sentence is the ADR.

**A delivery status is resolved differently, because its identity is
different.** A status is a fact about a message that already exists, and that
message carries its own workspace — so it is resolved by `wa_message_id` first,
across the workspaces that have ever held the number, and the workspace comes
from whichever message matched. Resolving by number and *then* searching inside
one workspace is exactly the step that dropped the previous owner's statuses.

That lookup is unscoped, so it is fenced three ways: the candidate workspaces
come from `holders_of` and are therefore exactly the ones that have held the
number Meta is reporting on; an empty candidate set matches nothing rather than
searching the platform; and no API route reaches the class, which is
constructed only by the ingestion service and the inbound sweeper.

**Consequences.**

The live claim remains the fast path, and for a number that has never moved it
is the only query made — the history walk runs only for an event that predates
the live claim, which is the one case where the two answers differ.

An event on a number the workspace has since **released** is recorded in that
workspace, so its conversation history stays intact, and is deliberately not
answered: the workspace cannot send through a claim it no longer holds, so an
agent turn could only end in a refusal after paying for an inference.

`IngestionOutcome.unowned` counts what was dropped, apart from
`unknown_accounts`, because "not our number" and "our number, but not then, and
we will not guess" are different operational conditions.

**What is proved rather than argued.**
`tests/integration/test_whatsapp_number_handover.py` builds a real handover
with a gap in it and drives every row of the table above, including the two
negative controls that stop "never route to the new owner" from being satisfied
by dropping everything: current traffic still routes currently, and a slightly
early message on a number only one workspace has ever held is still delivered.
A mutation replacing the resolver with a current-owner lookup is killed by it.

---

## ADR-102 — A Stored Inbound Event Says Whether It Still Owes Work

**Context.** A webhook that cannot reach Redis stores the message, swallows the
enqueue failure, and answers `200`. Answering `200` is correct and stays
correct: a non-2xx makes Meta retry the whole delivery and eventually disable
the subscription, so a Redis outage must not become a webhook outage.

What was missing was the other half of that trade. The message sat in the inbox
looking exactly like any other; `whatsapp_events.state` was written once at
insert and never advanced, so `PROCESSED` and `FAILED` were unreachable from
any code path and every event ever stored read `received`; deduplication
discarded Meta's later redelivery without re-queueing anything; and no query,
metric or command could find any of it afterwards. `docs/RUNBOOK.md` told an
operator those conversations "wait for a person until somebody requeues them",
and there was no mechanism by which anybody could.

So a customer wrote in during an outage and was never answered, nobody knew how
many, and the documented remedy did not exist.

**Decision. `state` means what its name says, and a sweeper finishes what it
finds owing.**

| State | Meaning |
| --- | --- |
| `received` | Stored, and something it needed has not happened. |
| `processed` | Projected, **and** every handoff it needed was accepted by a queue. |
| `failed` | Permanently unprocessable. An operator's problem, not a sweeper's. |

`processed` deliberately does not mean "a row exists". A message stored with no
agent turn queued is the failure this whole record is about, and a state that
could not tell it apart from an answered message would be decoration.

`InboundRecoveryWorker` claims `received` events older than a grace period and
finishes them.

**Recovery re-derives; it does not replay.** Replaying a stored webhook as if
it were new would re-project the message, re-cancel its follow-ups and re-meter
the delivery. Each claimed event is instead asked what it is still missing — is
the message there, does its file still need reading, does its conversation
still need a turn — and only that is supplied. Which is why running it twice
produces one agent turn: the second pass finds the work already done.

**A redelivery is not a recovery mechanism.** Meta's retry of an already-stored
event stops at the duplicate check whatever state that event is in. The
tempting alternative — let a redelivery re-enqueue what the first delivery
could not — would be two paths racing to queue one turn, and the loser is
whichever the sweeper also picks up. Recovery has one owner.

**Two sweepers are expected and safe.** Events are claimed `FOR UPDATE SKIP
LOCKED` and marked in the same transaction that holds the lock. That matters
more here than anywhere else in the worker set: what is being recovered ends in
a message to somebody's customer, and recovering it twice is the duplicate
reply the whole delivery design exists to prevent.

**Consequences.**

The job is published before the transaction commits, which leaves the same
narrow window the inbound path already accepts: a commit that then fails leaves
a job whose event is still owing, and a later sweep publishes a second. The
alternative — commit first, publish after — turns a crash into permanent
silence, which is the failure this worker exists to remove. ADR-089 made that
trade on the webhook path and this follows it rather than inventing a second
answer.

`inbound_recovery` is a worker kind of its own rather than folded into
`recovery`. That one reclaims expired queue *reservations*; this one recovers
work that never got as far as a reservation. A deployment running neither has
two different silent failures, and naming them apart is what lets an operator
tell which one they are missing.

Events that owe nothing are `processed` immediately — a delivery status, a
message type Wasla cannot read, a message on a released number — because an
event the sweeper picks up on every pass is a backlog gauge that never reaches
zero.

`wasla_unprocessed_inbound_events` and `queues unprocessed-inbound` are the
operator's half. A design that recovers silently is only trustworthy if
somebody can see it recovering.

**What is proved rather than argued.**
`tests/integration/test_whatsapp_inbound_recovery.py` drives a real Redis
outage with a client pointed at a closed port — a mock that raises `RedisError`
would be a test of the mock — and asserts the message lands, the event owes
work with a bounded reason, the redelivery does not re-project, the sweep
queues exactly one turn, and a second sweep queues none. Two mutations are
killed by it: marking an event processed despite a refused enqueue, and making
the claim non-atomic.

---

## ADR-103 — A Caller Says Which Sends Are The Same Send

**Context.** The outbound API took nothing that could tell a repeat from a
second message, so a double-clicked button, a retried mobile request or a proxy
replay put two copies on a customer's phone. Meta's send endpoint offers no
idempotency key either, so it cannot be delegated.

Everything else in the outbound path was already protected against duplicates
by construction — a campaign recipient and a follow-up by their `link`-and-
abandon invariant (ADR-093), an agent turn by the queue's engagement barrier
(ADR-074). The manual API was the one producer with no such structure, because
the thing being repeated is an HTTP request rather than a job.

**Decision. An explicit `Idempotency-Key` header, scoped to the workspace, and
no content-based deduplication of any kind.**

Sending the same words twice is something people legitimately do: "are you
there?" twice is two messages. A window that suppressed a duplicate body would
silently swallow real intent — and a swallowed message is worse than a visible
duplicate, because the customer and the colleague can both see a duplicate and
neither can see an absence. The caller says which requests are the same
request, and nothing else does.

`UNIQUE(tenant_id, idempotency_key)`, mirroring `payments`. Keys are generated
by clients, so a global constraint would let one workspace's chosen key
suppress another workspace's message — a cross-tenant defect wearing an
idempotency hat.

**The constraint is the guarantee; the read is the fast path.** Two
simultaneous submissions of one key both miss the read, and the loser's insert
is wrapped in a savepoint so its failure does not poison the surrounding
transaction — without that the request could not produce a response at all —
and then re-reads the winner's row.

**A key reused for different content answers `409`.** Silently returning the
earlier message is the worst option available: it would tell a caller their new
message was sent when it was not. The comparison is on what the customer would
see and deliberately excludes `sent_by_id`, so the same key retried after a
token refresh is still the same send.

**Consequences.**

An attachment send short-circuits before doing any work rather than leaving the
replay to the dispatch, because it has work either side of it: the file is
re-read and the storage allowance re-charged on the way in, and the attachment
recorded on the way out.

The key is optional. A caller that sends none behaves exactly as before, which
keeps the header a protection a client opts into rather than a contract change.

**What is proved rather than argued.**
`tests/integration/test_whatsapp_send_idempotency.py` counts provider calls
against a real socket, so "one message" means one connection was accepted. The
concurrent case uses two transactions on two connections, because a sequential
test passes with no constraint at all, and the deliberate mutation that removes
the atomic claim is killed by it. The test that two keyless sends of identical
words produce two messages is as important as the deduplication tests: it is
where the decision not to infer is written down.

## ADR-104 — A Plan Sells AI Customer Turns; Provider Requests Are Cost

**Context.** A plan's AI allowance was `period_ai_requests`, enforced against one
`ai_request` row per provider call. A customer turn makes a sentiment
classification and then one to three inference rounds, and the classification
metered itself without ever being checked. With exactly one unit left, the
classifier spent it, the first round's reservation was refused, the turn
completed with nothing sent, and nothing retried or signalled. Four concurrent
turns against an allowance of one produced four classifications and no replies.
Every ordinary turn cost two units, so a plan advertising 100 bought roughly
fifty answered conversations (AI-02).

**Decision. The allowance counts turns. Provider requests are recorded as cost
and enforced against nothing.**

- `ai_turn` / `period_ai_turns` is what a customer buys. The worker reserves one
  per turn under `consume`'s advisory lock, in the same transaction that moves
  the turn from `claimed` to `engaged`. The charge and the point of no return
  are one commit: a duplicate job that lost the claim spends nothing, and a
  reservation that can no longer engage rolls back.
- A turn the AI will not take — a person owns the conversation, no agent may
  answer, the workspace is not being served — is decided before the charge and
  costs nothing.
- A refused turn is not silent. No provider is called; the conversation is
  handed to a person with reason `AI_QUOTA_EXHAUSTED` (analytics source
  `system`); the turn records `quota_blocked`. The customer is not told about
  the business's plan.
- `ai_request` and the token meters stay exact: one request row before each
  inference round (`purpose=agent`), one per classification
  (`purpose=sentiment`). They are the platform's cost ledger.

**Consequences.** Migration 0059 moved each plan's `period_ai_requests` value to
`period_ai_turns` unchanged. A turn costs at least one request, so no customer's
effective allowance falls and no price changed. The "allowance ran out mid-turn"
branch no longer exists, because nothing inside a turn can run out of it. This
supersedes the per-round reservation described in ADR-054 and ADR-056; the
advisory-lock primitive those introduced is unchanged and is what the turn
reservation uses.

## ADR-105 — An Agent Turn Ends In A Named Outcome, Never In Unexplained Silence

**Context.** The AI audit found one failure shape five times: a customer's
message, then no reply, no handoff, no retry, no durable reason and no signal to
anyone. The history could reach the model scrambled (AI-01); a refused tool
could silence the agent (AI-03); two turns could race a sentiment row and strand
one (AI-04); a long reply was refused after being paid for (AI-05); a suspended
or deleted workspace kept answering (AI-06); stale state after an inference
went unread (AI-07); and an empty model answer completed as a success.

**Decision.**

1. **Order is a position the database assigns.** `messages.sequence`, allocated
   by a trigger doing one atomic update of the conversation's counter, so every
   producer takes part and concurrent writers serialise on the conversation row.
2. **Decisions come from what the server did.** A handoff counts only when the
   handoff tool's handler ran to completion, never because the model named it.
3. **Writes that two turns can race are atomic, and auxiliary writes are
   contained.** A sentiment reading is one `INSERT ... ON CONFLICT DO NOTHING`;
   storing it happens in a savepoint, and failing to store it never ends the turn.
4. **What a reply depends on is read again, as columns, immediately before it is
   sent** — workspace status and deletion, agent status, conversation mode and
   status, number status — and the same gate runs before the turn is charged.
   A closed conversation is never reopened by an old turn.
5. **A reply is one bounded message.** Longer than WhatsApp allows, it is cut at
   a sentence with an offer to continue. Automatic splitting stays decided
   against (MSG-25).
6. **An empty answer is answered.** The customer is sent a holding message in
   their own language and the conversation is handed to a person.
7. **Every completed turn records its outcome** in `agent_turns.outcome`, and the
   outcomes, per-attempt provider results and stranded engaged turns are
   metrics with alerts.

**Consequences.** A turn that engaged and then failed — a provider outage past
its retries — still stays `engaged` and is not retried, because a reply may
already exist; what changed is that it is now counted and alerted on
(`AgentTurnsStranded`) and the runbook says how to settle it. Two rapid
customer messages still produce two turns that can load the same history
(AI-08); coalescing bursts is a product feature for later, and the atomic
sentiment write is what keeps that case safe meanwhile.

## ADR-106 — Documents Are Indexed In Generations, And The Last Good One Keeps Serving

**Context.** The RAG audit found `documents.status` carrying two facts that cannot share a column: whether a document serves, and whether an indexing attempt is outstanding (RAG-01). A re-index set a serving document `pending`, hiding it for the length of the re-index and permanently if it failed. The failure itself was written inside the worker's transaction that the failure rolled back, so no document ever reached `failed`, and the recovery sweep re-embedded broken documents every minute for ever. The worker also held the document's row lock across every embedding call (RAG-04), so a delete waited on the provider and a duplicate job waited and then paid again (RAG-09).

**Decision.**

1. `document_index_generations` records each indexing attempt: state, claim token and lease, attempts, next retry time, last error, embedding space, chunk count. Every chunk belongs to one generation. At most one `active` and at most one `pending`/`processing` generation per document are partial unique indexes.
2. Retrieval serves only active generations. A publish retires the previous active generation and activates the new one in one transaction; a failed attempt leaves the previous one active (PD-RAG-1).
3. Indexing is three short transactions — claim, publish, failure record — with every provider call between them and no transaction open. The claim token fences out a worker whose claim was lost, and the claim is renewed before every embedding batch.
4. Failures are classified at the source as permanent or transient. Permanent ends the attempt after one try; transient backs off (30 s doubling to 15 min, equal jitter) for at most five claims, then `retry_exhausted`. The retry budget lives on the generation, not in Redis.
5. The recovery sweep re-queues only generations owed an attempt — unenqueued past the grace period, due for retry, or holding a lapsed lease — in active, undeleted workspaces. Never a failed one.
6. Re-index requests are coalesced into the outstanding attempt.

**Consequences.** A document can show `ready` while its latest attempt `failed`; the API reports both. Stale-lease reclaim spends an attempt, so a crash loop is bounded. Superseded generation rows are kept as history, their chunks are not. The backfill in migration `0063` gives every existing document generation 1 in the state its status implied.

## ADR-107 — An Embedding's Space Is Part Of Its Identity

**Context.** ADR-018 fixed the width and allowed swapping same-width models by configuration. Two same-width models place text in unrelated spaces, and nothing recorded which model made a stored vector, so a model change silently mixed spaces and ranked noise as relevance (RAG-06).

**Decision.** Each published generation records provider, model, dimensions and an embedding schema version. A search compares its query only with active generations in the query's space. The schema version is bumped only for changes that make old vectors incomparable with new queries, never for chunking changes. Operators list and re-index documents in other spaces with `stale-embeddings` and `reindex-stale-embeddings`.

**Consequences.** Changing `OPENAI_EMBEDDING_MODEL` makes existing knowledge unsearchable until re-indexed — deliberately. This amends ADR-018's note that same-width models can be swapped by configuration alone.

**Amended by ADR-181.** The space a search compares within is now its *workspace's* query space; a model change goes through shadow generations, so it no longer hides knowledge - changing the setting directly still does.

## ADR-108 — Knowledge PDFs Are Parsed In A Killable Process Under Hard Limits, And Refused Rather Than Truncated

**Context.** A 32 KB compressed PDF, inside the submitted-size limit, extracted 7.5 million characters on the API's event loop for six minutes, producing 7,500 chunks (RAG-02); a 60-page PDF was indexed to page 40 and reported ready (RAG-08).

**Decision.** Knowledge PDF extraction runs in a separate interpreter with no secrets in its environment, an address-space and CPU limit where the platform supports one, a 20-second wall clock enforced by killing it, and at most two at a time per process. It refuses more than 40 pages before reading any, stops as soon as extracted text passes 400,000 characters, and the worker independently refuses more than 1,000 chunks or 600,000 passage characters before any embedding call. Every refusal names its limit. Text input rejects NUL, invalid Unicode and invisible-only content at the boundary. PDFs sent in conversations now use the same child and limits, and a PDF past them is stored but not read (amended by ADR-110).

**Consequences.** An upload request can wait up to the extraction deadline. Partial documents for long PDFs are a future product feature; until then a long PDF must be split.

## ADR-109 — Knowledge Search Is Optional Enrichment; Its Failure Is A Tool Failure

**Context.** A non-provider error during retrieval — a NaN query vector reaching pgvector — escaped the tool loop after the turn engaged, leaving the customer with no reply, no handoff and no outcome (RAG-03). Retrieved text rendered as `[n] From "title":` could forge extra source headers (RAG-12), and the tool path could pass a relevance threshold looser than intended (M27).

**Decision.** `RetrievalService.search` raises only `KnowledgeSearchUnavailableError`, a `WaslaError` whose fixed message the model reads as a failed tool call. The embedding response is validated element by element; the vector query runs in a savepoint so its failure is rolled back without poisoning the turn's transaction. Passages are serialized as one JSON object inside `function_call_output`, budgeted over the serialized size. Result count (1–10), relevance threshold (no looser than 0.75), query length and context size are enforced by the service regardless of caller arguments. There is no grounded-only mode.

**Consequences.** When knowledge is unavailable agents answer without it or offer a colleague, which is visible through `RAGRetrievalFailureRate` rather than through lost customers.

## ADR-110 — Every Inbound Attachment Attempt Is Claimed, Bounded And Terminal

**Context.** The media audit (`media-e5f1`) found the fetch/parse/turn path unsafe while the storage, typing and tenancy foundations held. The Meta token was re-attached to every redirect hop on any public host (MEDIA-01); a 25 KB customer PDF was parsed in-process for 170 s at 763 MB (MEDIA-02); a parser exception or a failed descriptor lookup dead-lettered the job with the row unresolved, which silenced every later attachment in the conversation because the reply waits for none to be unresolved (MEDIA-03/04); a transaction and row lock were held across the Meta download (MEDIA-11) with no wall-clock bound (MEDIA-10); suspended workspaces still paid for reads (MEDIA-08); downloads ignored workspace credentials (MEDIA-13); and a workspace purge whose deletes failed left files with nothing naming them (MEDIA-07).

**Decision.**

1. Every read hop attaches the Meta token in one place and only to hosts in `META_MEDIA_HOST_ROOTS`, matched on a label boundary; any other hop is refused. The SSRF address checks remain a separate control.
2. Customer PDFs go through `extract_pdf_bounded` with the knowledge limits unchanged (ADR-108). Over any limit: stored, `SKIPPED`, not read.
3. An attempt commits a claim (`claim_id`, `claimed_at`) before any network call and holds no transaction across Meta, the object store, vision, transcription or the parser child. Later writes check the claim is still the attempt's own; a duplicate job with a live claim stands aside.
4. Provider failures are retried only inside the client (three attempts for transient ones, none for permanent ones), then the file is terminal with a closed-vocabulary reason and a fixed Wasla sentence. There is no queue-level retry of a failed file.
5. A dead-lettered job gives its file up and releases the conversation. `MediaRecoveryWorker`, under the `media` kind, requeues files whose claim outlived the derived claim lease or which went unclaimed past the queue's retry budget, and gives them up after `MAX_ATTEMPTS`.
6. The workspace and number lifecycle is read fresh before Meta, before the object write and before any paid read; suspended, deleted and released end the file `SKIPPED` without spend. A released number's file is written terminal at the webhook and never queued.
7. The credential is the number's, through `CredentialService`, never downgraded.
8. A workspace purge writes every key it removes to `media_purge_objects` in the deleting statement; rows are removed only when the store confirms the delete, and keys whose upload was mid-write wait out the upload grace.

**Consequences.** A worker that dies mid-download delays that file until the claim lease (330 s by default) passes. A failed file stays failed; the customer is answered and can resend. PDFs over 300 KB are kept but not read. The production Meta host list is a deployment verification item (DV-1), changed by configuration rather than release.

## ADR-111 — CRM Ownership, Lead And Follow-Up Transitions Are Judged Against The Committed Row

**Context.** The CRM/handoff audit (`crm-c4h7`) found not one lock, version or
state precondition on any human CRM write. The customer-facing guarantee held -
no stale AI message reached a customer after a takeover - but the record did
not: stale automation overwrote a colleague's handoff reason and counted a
second handoff (CRM-02/03); two colleagues self-assigning were both told they
owned the customer and a stale unassign erased a newer reassignment (CRM-04);
human-verified lead data was overwritten concurrently (CRM-06); a won deal went
back into the pipeline (CRM-07); a reschedule inside the sweep's lease was sent
at the old time with the new text, and a cancel racing the send answered
"cancelled" for a delivered message (CRM-09/10); an assignment could land on a
member whose removal was committing (CRM-11); and none of the ownership changes
left an audit row (CRM-05).

**Decision.**

1. **One transition primitive per aggregate.** A conversation, lead or
   follow-up transition locks its row (`FOR NO KEY UPDATE`, so the `FOR KEY
   SHARE` every child insert takes through a foreign key never queues behind
   it), re-reads it with `populate_existing` after flushing what the session
   has staged (sessions do not autoflush), and decides from that. The loser of
   a race is judged against the winner's result.
2. **Every mode writer goes through `InboxService`.** A colleague's takeover
   (`take_over`: assigns the taker), automation (`hand_off`: sentiment, the
   handoff tool, empty response, exhausted allowance - never assigns) and the
   release. `AI -> HUMAN` happens only if the row is still `AI`; the reason is
   written by that winner only; `HUMAN -> HUMAN` changes nothing.
3. **Only the winner writes side effects** - the analytics handoff, the
   ownership audit row, the agent's handoff audit row, the follow-up
   cancellation, the `handed_off` turn outcome. A losing tool call is refused;
   a losing sentiment reading records that it escalated nothing; the turn ends
   `suppressed_human`.
4. **Ownership writes carry the expected owner** (`expected_assigned_to_id`,
   required, null a value) and a mismatch is 409 `stale_assignment`. A lead
   status move may carry `expected_status` (409 `stale_lead_status`). The
   precondition is the smallest explicit contract the API already exposed:
   `assigned_to_id` is on every read, so no ownership version column exists.
5. **Assignment and removal serialise** through the workspace row (key-share)
   and the assignee's membership (share); a removal unassigns the member's
   conversations and leads and cancels their pending reminders in its own
   transaction.
6. **A follow-up claim is its own columns** (`claim_token`, `claimed_until`). A
   worker sends only while the row carries its token; reschedule and cancel
   clear it; once the send intent is committed they are refused with 409
   `dispatch_in_progress`, so the row's final state is what happened.
7. **Ownership changes are audited** in `audit_logs` with identifiers and
   states only - never the reason text or customer content.

**Consequences.** A takeover or assignment can wait, in database time, behind
another transition on the same row; no lock is held across a provider call,
because every one goes through `released`, which commits first. The follow-up
sweep share-locks the conversation between its mode read and the send intent,
so a takeover in that window waits for the intent and then finds a committed
send. Clients must send `expected_assigned_to_id` and handle 409s; that UI
behaviour is a deployment verification item. The residual race between the
AI's last read and Meta's socket (CRM-17) is unchanged and remains accepted.

## ADR-112 — Billing Has One Commercial Model, One Settlement Engine And An Operator Control Plane

**Context.** The billing audit (`billing-03bb13b1`) found the money path strict
(signed callbacks, idempotent events, durable MIT attempts) and the commercial
model around it undefined. The free Starter plan expired after a fourteen-day
trial and a later payment granted nothing (BILL-01). A saved card could be
charged for an abandoned checkout invoice (BILL-02). The sweep invoiced the
period that had just ended, so a purchase's first month was billed twice
(BILL-03). Real TOKEN callbacks never attached a card, because the stored
reference was the intention id rather than the order id (BILL-04). Every real
MOTO renewal was refused because the billing e-mail was a placeholder, and the
refusal was retried for ever (BILL-05). Callbacks were bound only to an unsigned
merchant reference, not to Paymob's order, integration or mode (BILL-11). A
checkout whose callback was lost was never recovered (BILL-09). A checkout re-pointed an existing invoice at a new plan
(BILL-06), a decline closed a checkout that could still succeed (BILL-07), and
count limits could be exceeded by concurrent requests (BILL-08). Plans could be
changed only by SQL, and a price edit silently repriced every subscriber
(BILL-12). A manual payment, a callback and a reconciliation each settled money
differently (BILL-10, BILL-20). Tenant owners could refund themselves and keep
the plan (BILL-13). Anomalies were log lines (BILL-15), and periods drifted after
the 31st (BILL-18).

**Decision.**

1. **Commercial rules.** Free plans are permanent: no trial, no expiry
   (migration `0070`). Priced plans are billed in advance. An upgrade takes
   effect on settlement and starts a full new period, with no credit. A
   downgrade is scheduled for the period end. Cancellation is at period end by
   default.
2. **Versioned catalogue.** Commercial terms live in immutable `plan_versions`
   (enforced by a trigger). Subscriptions and invoices are pinned to a version.
   A new version applies to new checkouts only. Existing subscribers move by an
   explicit migration, applied at each subscriber's renewal and adopted only
   once that renewal is paid.
3. **Invoices have a purpose** (`checkout`, `renewal`, `manual`, `adjustment`).
   Only renewals are unique per period, and only a renewal that passes the
   strict eligibility predicate can be charged to a saved card. Every checkout
   is a new invoice that freezes the version, price, currency and interval.
4. **One settlement engine.** `InvoiceSettlement` is the only code that applies
   money to an invoice or voids one. It enforces the invoice state machine and
   turns every refusal into a durable, deduplicated `billing_incidents` row.
5. **Paymob binding.** The intention id and the order id are stored separately.
   A transaction callback must match the stored order, an allowed integration
   and the payment's test/live mode. A TOKEN callback is correlated by order
   id, and a lost one is recovered by Card Token Inquiry. MOTO charges carry
   the owner's e-mail address. Provider errors are classified as permanent,
   retryable or ambiguous, and each class has one handling rule.
6. **Concurrency.** Count-based entitlements are reserved under a per-workspace
   advisory lock held to commit. Financial rows reference their tenant with
   `ON DELETE RESTRICT`. The database checks money invariants.
7. **Operator control plane.** `/api/v1/platform/billing/*` manages plans,
   versions, migrations, subscriptions, invoices, payments, refunds,
   reconciliation and incidents, under platform RBAC, with optimistic
   concurrency and a full audit trail. A tenant's refund endpoint only files a
   request.
8. **Observability.** Closed-label billing counters and a pending-age histogram
   feed eight alert rules, each with a promtool test.

**Consequences.** A price change reaches existing subscribers only when somebody
decides it should. A customer who pays twice is never granted twice; a person
decides on the refund. Operators no longer need database access to run billing.
Trials are no longer supported for any plan; reintroducing them is a new
decision. Checkout invoices accumulate one per attempt; abandoned ones stay
`open` and are never chased, because `issued_at` is not set.

## ADR-113 — Custom Plans Are Tenant-Scoped Plan Versions; Top-Ups Are Expiring Additions To The Effective Limit

**Context.** Sales needed two things the catalogue could not express: terms
negotiated for one company, and extra allowance bought mid-period without
changing plan. Both touch the money path ADR-112 had just made strict - pinned
plan versions, one settlement engine, bound Paymob callbacks, strict MIT
eligibility - and both could undo it: a "custom plan" held on the subscription
would be a second answer to "what is this workspace allowed", a top-up stored as
a plan edit would re-price or re-limit a pinned version, and a top-up charged
like a renewal would be an unauthorised merchant-initiated charge.

**Decision.**

1. **A custom plan is a plan with `scope = tenant`.** `plans.scope` is `public`,
   `private` or `tenant`; a `tenant` plan names its workspace in
   `plans.tenant_id`, which never changes. It uses ordinary immutable plan
   versions, ordinary migrations and ordinary settlement. There is no second
   plan model.
2. **The TENANT binding is enforced twice.** `PlanCatalog.require_available` on
   every assignment path (platform error `custom_plan_not_available_for_workspace`;
   a tenant naming another's plan gets "No such plan."), and triggers on
   `subscriptions` and `invoices` so no writer - the sweep, a migration, SQL -
   can point a workspace at another's custom plan.
3. **Seven keys, and only seven,** are custom-plan terms and top-up targets:
   `period_messages`, `period_ai_turns`, `period_campaign_messages`,
   `storage_bytes`, `whatsapp_numbers`, `team_members`, `knowledge_documents`.
   A custom plan inherits every other limit from the plan the workspace holds.
4. **The effective limit is computed, never stored:** pinned version + active
   paid top-ups + active platform grants, in `EntitlementService.check`, which
   every enforcement path already reads - so existing advisory locks and
   meters apply unchanged, and no plan version is ever modified. Unlimited
   stays unlimited; zero is zero.
5. **A top-up is a frozen purchase that expires with its period.**
   `topup_products` is the catalogue; `topup_purchases` freezes key, quantity,
   price, period and expiry at checkout (a trigger refuses changes). Usage and
   capacity top-ups alike expire at the current period's end in v1, with no
   carry-over. Expiry is decided by the clock; the sweep only records it.
   Capacity expiry deletes nothing: the workspace is `over_limit` and new
   creation is refused.
6. **Buying one is an ordinary hosted checkout** through
   `CheckoutService.open_page`, a `topup` invoice purpose and
   `InvoiceSettlement`, granted exactly once under a row lock by `TopupLedger`.
   A `topup` invoice is never MIT-collectible (the sweep's predicate,
   `RecurringService`, and a trigger on `payments`), never issued and never
   dunned.
7. **A platform grant is not a sale.** It is a `topup_purchases` row with
   `source = platform_grant` and, by CHECK constraint, no invoice, payment or
   price.
8. **Refunds never subtract on their own.** Before the grant, a full refund
   cancels; after it, the purchase keeps counting in `refund_review` until an
   operator keeps or withdraws it, with an incident either way.
9. **`period_messages` stays metered, not enforced** (ADR-030). A top-up raises
   the allowance it is reported against, and the API says `enforced: false`.

**Consequences.** A company's negotiated terms cannot leak to another company
through any code path. Top-ups can never raise a renewal price, change a plan,
renew or be charged to a saved card. A refunded top-up that was used is an
operator decision, not a silent limit drop. Top-ups do not carry over and
cannot be bought for a key the plan leaves unlimited; both are v1 product
rules, and relaxing either is a new decision.

## ADR-114 — A Priced Custom Plan Is An Offer The Customer Accepts And Pays, Never An Assignment

**Context.** ADR-113 let an operator create a workspace's custom plan and, with
`financial_basis: customer_checkout`, leave the owner to buy it "at checkout" by
its plan code. Nothing told the owner an offer existed, nothing let them decline
it, and nothing tied the payment to the terms they had been shown. Worse, an
operator could schedule a priced custom plan onto a subscriber for the next
renewal with no basis at all: the renewal would then bill a price the customer
never agreed to, and with a saved card the MIT sweep would charge it.

**Decision.**

1. **A priced custom plan reaches its workspace in one of three ways:** an
   **offer** its owner accepts and pays; a manual payment an operator has seen;
   or a complimentary grant recorded as one. Creating or offering a plan grants
   nothing. Scheduling a priced custom plan the workspace does not already hold
   onto the next renewal is refused (`change_plan`, 422). Migrating a subscriber
   between versions of the custom plan it already holds stays an ordinary
   ADR-112 migration.
2. **`custom_plan_offers`** names one immutable version of the workspace's own
   custom plan and moves `offered → pending_payment → active`, or ends
   `declined`, `expired` or `cancelled`. There is no `draft`: an unoffered plan
   is simply a plan with no offer. A partial unique index keeps one open offer
   per workspace; a trigger fixes an offer's tenant, plan and version and
   refuses an offer of another workspace's plan.
3. **Accept & Pay is an ordinary hosted checkout** (`CheckoutService.start_offer`
   → `open_page`): a `CHECKOUT` invoice pinned to the offered version, priced
   from it, naming the offer through a composite foreign key onto
   `(id, tenant_id)`, with a CHECK and a trigger that it sells exactly the
   offered version. The request carries no price. Buying a custom plan by its
   code is refused with a pointer to the offer.
4. **Only settlement activates an offer.** `InvoiceSettlement` asks
   `CustomPlanOfferLedger` before granting: money for an offer declined or
   withdrawn after its page was opened is held with a `refused_settlement`
   incident; a page opened before an offer expired is honoured. After the
   grant, the offer becomes `active` once, under a row lock, audited. The
   authoritative signal is the signed Paymob callback or the transaction
   inquiry that recovers a lost one - never the browser redirect.
5. **Renewal follows the saved-card choice, which is optional.** A workspace
   that saved its card at the first checkout renews by the existing MOTO/MIT
   path at the pinned custom version's price; one that did not gets a renewal
   invoice under the ordinary grace and dunning rules, shown as
   `payment_required` in `GET /billing/summary`, and pays it at a hosted
   checkout. Top-ups remain customer-initiated hosted checkouts, never MIT.
6. **A free custom plan is not sold.** Offering one is refused; it is assigned
   with the audit naming actor, reason, workspace and version.
7. **Wasla stays the subscription engine.** No Paymob Subscription Plans are
   created for custom plans or top-ups (unchanged from ADR-046).

**Consequences.** "A paid custom plan cannot become the tenant's entitlement
until its authoritative payment succeeds" is a property of the schema and the
settlement engine, not of operator discipline. The customer sees and agrees to
exact terms before paying, can decline, and is never charged a renewal price
they did not accept. A custom offer cheaper than a pricier paid period in
progress is refused at acceptance like any downgrade (ADR-112), which is a
product limitation recorded in CUSTOM_PLANS_TOPUPS_IMPLEMENTATION.md.

## ADR-115 — The Database Enforces The Ledger; Tenancy Stays Application-Scoped Without RLS

**Context.** The PostgreSQL audit (DATABASE_AUDIT.md, score 62/100, NOT READY)
found the ledger's promises held in Python and contradicted by what PostgreSQL
would accept: two concurrent settlements of one invoice both applied (DB-001),
settlement paths took their row locks in different orders and deadlocked
(DB-003), direct SQL could bind one workspace's money to another's invoice
(DB-004) and rewrite a paid invoice (DB-005), and the runtime role could
rewrite the audit trail (DB-006). It also recorded that row-level security is
not used (DB-022) and that account deletion keeps email and name (DB-021).

**Decision.**

1. **One settlement lock order**, everywhere money is applied: payment, then
   invoice, then subscription, then the offer or top-up that depends on them,
   each `FOR NO KEY UPDATE` and re-read after locking. Callbacks,
   reconciliation, MOTO and hosted renewals, offer and top-up checkouts,
   operator and legacy manual payments and voids all take it through
   `InvoiceSettlement.lock`; the refusal of a second payment is decided on the
   locked state, and the loser is held with a `duplicate_payment` incident,
   never discarded.
2. **The database is the backstop, not the first line.** Commit-time triggers
   require an invoice's `amount_paid` to equal the net of its applied payments
   and every unapplied collected payment to be held by an incident (0074);
   composite `(tenant_id, id)` foreign keys bind every financial row to its own
   workspace, and a subscription's version to its own plan (0077); triggers
   freeze settled invoices and collected payments while allowing the documented
   refund, void and reversal transitions (0077); CHECKs and a partial unique
   index enforce period order, one active default card and one account per
   address ignoring case (0078). Every trigger function pins
   `search_path = public, pg_catalog` and runs as its caller (0080). Each rule
   was proved against direct SQL, and each migration refuses to install over
   existing rows that break it rather than repairing them.
3. **The runtime role cannot rewrite evidence.** `audit_logs` is SELECT and
   INSERT only; `billing_incidents` has no DELETE and UPDATE only on its
   resolution columns, and a trigger freezes its evidence for every role.
   Runtime sessions carry statement, lock and idle-in-transaction timeouts;
   the purge and the migration identity set their own.
4. **No transaction is held across a provider call.** Checkout commits its
   pending attempt, calls Paymob with no connection or row lock held, and binds
   the answer in a second short transaction under the settlement locks.
5. **Row-level security is not adopted (DB-022).** A single application role
   serves every workspace; RLS would add defence only with a per-request
   `SET app.tenant` that every session path, worker and sweep would have to
   carry, and a missed one fails open or closed at runtime rather than at
   review. The defence model is: tenant-scoped repositories, composite
   tenant foreign keys on most tenant-owned relations (ADR-100, ADR-111 and
   point 2; corrected 2026-12-30: this said "every", and some single-column
   keys remain, `campaigns.template_id` among them - ARCH-09), billing triggers, and the runtime role's restricted privileges.
   The cross-tenant gap the audit found was DB-004, and it is closed by keys,
   not by RLS.
6. **Account deletion stays a tombstone (DB-021).** The row, address and name
   are kept; the address stays reserved, ignoring case; re-registration is not
   supported. This records the existing policy in docs/AUTH.md; erasure is a
   product and legal decision not taken here.
7. **Recovery is held to RPO ≤ 5 minutes and RTO ≤ 2 hours** by WAL archiving or
   managed PITR (docs/BACKUP.md), with the mechanism drilled locally by
   `scripts/pitr_drill.sh`. A deployment has not verified it yet, and until
   one does its RPO is the daily dump's.

**Consequences.** Concurrent double settlement, cross-workspace financial
bindings and settled-history rewrites are refused by PostgreSQL however they are
attempted, and the application's own paths refuse them first with a proper
error and an incident. Migrations after 0073 validate constraints online
(`NOT VALID` then `VALIDATE`, concurrent indexes) and `scripts/db_preflight.py
verify` fails a deploy or restore that leaves a rule unenforced. Tenant
isolation remains a property of the repositories plus keys; a future
multi-role or externally-queried architecture would revisit RLS.

## ADR-116 — A Plan Version Is Sold At Immutable Prices; The Billing Term And The Usage Cycle Are Two Clocks

**Context.** A plan version carried one price and one interval, so selling
Business monthly and yearly meant two plans with duplicated limits, and the
subscription's one period was both what a payment covered and what usage was
counted over. A yearly price would have granted a year's allowance at once, or
counted a monthly allowance over a year.

**Decision.**

1. **`plan_prices`**: a version is sold at one or more immutable prices - an
   amount per term (`monthly`/`yearly` x `interval_count`; only `1` is sold).
   One active price per version, term and currency; a price is retired, never
   edited or deleted. A priced version publishes its own terms as its first
   price (trigger); a free version has none. `plan_versions.price` keeps two
   meanings only: `0` is free, otherwise the terms it was published with.
2. **Everything that sells names a price**: subscriptions (and scheduled
   changes), invoices (with an interval snapshot) and custom plan offers, by
   composite keys onto the version beside them. A deferred trigger refuses a
   live priced subscription without a price; a trigger makes a priced
   purchase or renewal charge exactly its price and never change it. Checkout
   takes a `plan_price_id` (a `plan_code` alone means its monthly price, for
   earlier clients) and never an amount.
3. **Two clocks on one anchor**: the billing term (`current_period_*`) is one
   price's term; the usage cycle (`usage_period_*`) is always one calendar
   month inside it, anchored on `billing_anchor_at`. Usage limits and usage
   top-ups follow the cycle; capacity top-ups and cancellation follow the term.
   Entitlements use the cycle the clock is in; the sweep records it with no
   invoice, charge or term change, in one step however late.
4. **When changes happen**: a higher tier or a longer term is a purchase now
   (full price, new term from settlement, no credit - ADR-112); a lower tier, a
   shorter term or free waits for the paid term's end at a pinned price, and a
   pinned price retired meanwhile is honoured. Migrations keep each subscriber
   on their term.
5. **Migration 0081 invents no price**: each priced version's published terms
   become its one price, everything is pinned to it, usage cycles equal billing
   periods; inconsistent history stops the migration unchanged.

**Consequences.** Annual pricing is a platform operation on an existing
version, with no plan duplicated. A published price change reaches existing
subscribers only through an explicit migration. Monthly behaviour is exactly
as before. Paymob still only collects: one hosted payment or one MOTO charge
per term, for the term's full amount.

## ADR-117 — A Connection Is Channel-Neutral; A WhatsApp Number Is Its Extension, With The Same Id

**Context.** A conversation was keyed to `whatsapp_accounts` and nothing named a
channel (OMNI-003). A Page or an Instagram account had nowhere to live except a
WhatsApp table, which would have run template sync, number verification and the
number limit against it; a parallel table would have forked the inbox.

**Decision.**

1. **`channel_connections`** holds what every connection has: the workspace that
   holds it, its `channel`, the provider's `external_account_id`, `status`, the
   tenure `[ownership_started_at, released_at)`, provider `health`,
   `credential_expires_at` and a send window (ADR-123). One live claim per
   `(channel, external_account_id)`; a tenure index answers ADR-101's "who held
   it then" for every channel.
2. **A WhatsApp number is a connection with the same id.** Migration 0082
   backfilled one row per number; every `conversations.account_id`,
   `whatsapp_events.account_id` and `campaigns.account_id` was then already a
   connection id, so 0084 re-pointed the conversation and event keys to
   `(tenant_id, id, channel)` of `channel_connections` without rewriting a row.
   What only WhatsApp has - phone number id, WABA, display number, verified
   name, ownership proof, token, templates - stays on `whatsapp_accounts`.
3. **During the compatibility window lifecycle is written on the number** and a
   trigger (`trg_whatsapp_accounts_channel_connection`) mirrors it in the same
   statement, for every writer. Health, credential expiry and the send window
   are the connection's own and the mirror never touches them.
4. **A channel label is vocabulary, not support.** `Channel` lists WhatsApp,
   Instagram and Messenger; `ChannelRegistry` operates WhatsApp only, and every
   path that would act on another channel - send, fetch, choose a policy -
   refuses with `ChannelUnavailableError` rather than falling back to WhatsApp.
5. **The workspace comes from the connection, never from the customer.**

**Consequences.** A second channel is an adapter, a connect flow that writes
connection rows, and a route. `LimitKey.WHATSAPP_NUMBERS` still counts WhatsApp
numbers only (ADR-122). The compatibility cleanup (O8) moves lifecycle writes to
the connection and drops the mirror and the duplicated columns.

## ADR-118 — Customer Identities Are Scoped Addresses, Linked Only By Provider Assertion

**Context.** The contact row was the identity: `contacts.wa_id VARCHAR(32)`,
unique per workspace, with no channel, scope or second identifier (OMNI-001).
Since April 2026 Meta sends a business-scoped user id (BSUID) on every WhatsApp
message and omits `from`/`wa_id` for a user whose phone it hides; the parser
required `from`, so such a customer's message was answered 200 and lost
(OMNI-002).

**Decision.**

1. **`contact_identities`**: one row per address a provider uses for a contact,
   unique on `(tenant_id, channel, kind, scope, scope_ref, value)` - never on the
   value alone and never per workspace alone. Scopes: `workspace` (a WhatsApp
   phone), `provider_account` (a BSUID, scoped by the WhatsApp Business Account
   it arrived through: a WABA belongs to one business portfolio, so this can
   over-split one person across WABAs and never merge two), `connection` (a
   Page- or account-scoped id). Tenant-agreed keys to contacts and connections.
2. **Backfill is deterministic**: exactly one phone identity per contact, from
   its own `wa_id` (0082). Nothing is matched by name, email, lead phone or
   display name. `contacts.wa_id` becomes nullable (a username sender has no
   phone) and a trigger keeps it equal to the contact's single WhatsApp phone
   identity for every writer; a downgrade refuses while any contact lacks one.
3. **Identities link only by provider assertion**: a phone and a BSUID named in
   one signed payload are one person (`provider_pairing`). When identifiers in
   one payload already belong to different contacts the message goes to the
   contact holding the adapter's anchor kind (the BSUID for WhatsApp, which Meta
   always sends), the conflict is counted, and nothing is merged.
4. **Races converge**: identity inserts are `ON CONFLICT DO NOTHING`, a losing
   creation is unwound in a savepoint and resolved again.
5. The parent BSUID is carried on the event and never stored as an identity;
   a BSUID regenerated by a phone change (`user_id_update`) is not processed -
   the next message from it is a new contact, never a merge.

**Consequences.** WhatsApp username senders are stored, answered and addressed by
BSUID. Manual merge/unlink (O7) and person-level erasure and export (OMNI-R21)
are the prerequisites of any cross-channel linking and are not built. Opt-out
stays person-level (ADR-122).

## ADR-119 — One Conversation Per Contact And Connection, Pinned To The Identity That Wrote

**Context.** The outbound address was read from the contact (OMNI-004). Once a
person holds a phone, a BSUID and later other channels' ids, "the person's
address" is ambiguous; "the conversation's participant" is not.

**Decision.**

1. **Separate threads, one inbox.** A conversation is one contact on one
   connection (`UNIQUE(tenant_id, contact_id, account_id)`, unchanged). The
   inbox lists every channel together and can be filtered by `channel` and
   `connection_id`; there is no merged cross-channel thread. AI memory, the reply
   window, ownership, unread order and analytics stay per thread.
2. **`conversations.participant_identity_id`** is pinned at creation to the
   identity that wrote (the adapter's preference among those the provider
   named: a WhatsApp phone when Meta names one, else the BSUID) and keyed
   `(tenant_id, contact_id, participant_identity_id, channel)` to
   `contact_identities`. A writer that names none gets the contact's only
   identity on the channel from a trigger, or a refusal - never a guess. 0083
   backfilled every existing conversation with its contact's phone identity.
3. **A send goes conversation -> connection -> policy -> participant -> adapter**
   inside `MessagingService._dispatch`. Nothing reads `contacts.wa_id` to send.
4. **Campaign recipients record the identity they are addressed to** when the
   audience is built, keyed to their own contact; a copy whose conversation is
   on another number, or no longer addresses that identity, is skipped.

**Consequences.** A reply to a username customer goes to their BSUID
(`recipient`), and a conversation opened by one identity is never answered
through another the contact later gains.

## ADR-120 — Provider Message And Event Identity Are Per Connection; Only A New Customer Message Has Consequences

**Context.** Dedup was workspace-wide and returned *any* row with the provider id -
another conversation's, an outbound one - as a harmless duplicate, then queued an
agent turn anyway (OMNI-005, probe Y1). Messenger and Instagram echoes and
WhatsApp Coexistence app sends have exactly that shape.

**Decision.**

1. `messages.connection_id`, assigned by the sequence trigger from the
   conversation and keyed to it; `UNIQUE(tenant_id, connection_id,
   wa_message_id)` is the identity the neutral path judges by. Events are unique
   per `(tenant_id, account_id, event_id)`. The workspace-wide keys stay until
   the compatibility cleanup: they are stricter, so WhatsApp loses nothing, and a
   same-id event on another connection is counted as a collision.
2. **The projection screens before anything is created**: the same customer
   message on the same connection is a duplicate; an id naming anything else -
   Wasla's own send, another connection's message - is a collision, the event is
   kept as failed evidence (`provider_id_collision`), and nothing is opened,
   touched, queued, cancelled or opted out. An `echo` event kind is stored and
   never projected.
3. **Only a newly stored customer message** hands off an agent or media job,
   cancels follow-ups, applies opt-out and is metered.
4. **The worker's backstop**: `AgentTurnRepository.claim` and `owe` refuse a
   trigger that is not an inbound customer message of the job's conversation in
   its workspace (`TriggerNotAnswerableError`); a trigger not yet visible is
   `NotFoundError`, retried as before (ADR-089). Every live job names its
   message (it did not, for plain text, from TOOL-17 until `aa11098`). The
   backstop is in the repository rather than a foreign key because a turn is
   evidence that outlives its message under retention (see `AgentTurn`).

**Consequences.** Echoes cannot become turns or open windows. The workspace-wide
uniques must be dropped (O8) before a channel whose ids are only unique per
connection can store a colliding id.

## ADR-121 — The Channel Seam: Neutral Inbound Events, One Adapter Per Provider, Policy From The Conversation's Channel

**Context.** Ingestion was a WhatsApp service feeding WhatsApp DTOs to the shared
projection (OMNI-006), the event log and recovery were WhatsApp's (OMNI-007), and
the 24-hour window, the template escape, the 4,096-character limit and "You are
replying over WhatsApp" were constants in shared services (OMNI-008).

**Decision.**

1. **`InboundEvent`** (`app.channels.inbound`): channel, connection key, kind
   (`message`/`status`/`echo`), event and message ids, provider time, the sender's
   identifiers asserted together, text, ordered attachment locators, reply-to,
   status (per message or watermark), raw evidence. A `ParsedDelivery` counts
   every refusal by a closed reason - nothing parses to silence (OMNI-010).
2. **`ChannelAdapter`** owns the provider: `parse` (never raises), identity
   scope, `address` (only its own channel's identities), a `sender` holding the
   connection's credential, a media fetcher, locator expiry. WhatsApp's adapter
   holds the parser with `object`/`field` discrimination, the Meta type and
   status maps, BSUID handling, `to`-or-`recipient` addressing, the platform
   token fallback and the Graph media fetch.
3. **`ChannelIngestionService`** is the moved, not copied, ingestion: ADR-101
   ownership, ADR-102 settlement, MEDIA-05 containment, the hand-off contract.
   The event log (`whatsapp_events`, the ORM's `ChannelEvent`) is every
   channel's, and recovery and DB-011 retention read it for all of them.
4. **`ChannelPolicy` and `ChannelCapabilities`** come from the conversation's
   channel: whether an origin may send a kind now, the follow-up decision, the
   reply window, the text limit *in its unit* (characters or UTF-8 bytes), the
   agent's channel sentence and reply budget. `service_window_open` keeps its
   WhatsApp meaning; `reply_policy` is the additive, channel-stated rule.
5. The send-outcome taxonomy lives in `app.channels.outcomes` (re-exported by
   the WhatsApp client as the same classes); Meta's webhook signature lives in
   `app.integrations.meta.signature` for every Meta route. URL-located media
   (`UrlMediaFetcher`) is fetched only through the SSRF guard and inside the
   provider's own host roots, with the byte cap enforced mid-stream.

**Consequences.** WhatsApp behaviour is what it was, pinned by its suites; a
second channel inherits ingestion, recovery, retention, the delivery protocol
and policy bounding by implementing an adapter. Contract suites
(`tests/unit/test_channel_*_contract.py`, the status, concurrency and oracle
suites) run against WhatsApp and a synthetic channel that is never registered.

## ADR-122 — Commercial And Consent Policy For Other Channels Is Not Inferred

**Context.** The audit found decisions only the product can take: whether other
channels' messages count against today's allowance, how connections are priced,
what an opt-out covers across channels, which agent answers a connection
(OMNI-013, OMNI-016, OMNI-025).

**Decision.** The foundation preserves today's semantics and refuses to guess:

1. **Meters**: only WhatsApp's are decided (`whatsapp_message_received`,
   `whatsapp_message_sent`, unchanged). `ChannelRegistry` refuses to register an
   adapter for a channel with no decided meter, so no channel can go live
   uncounted or counted under WhatsApp's name.
2. **Connection limits**: `LimitKey.WHATSAPP_NUMBERS` counts WhatsApp numbers; it
   is not reinterpreted as "all connections".
3. **Opt-out** stays person-level (`contacts.marketing_opt_out_at`) and is
   resolved from the sender's contact; the opt-out read lists every identity it
   covers. Per-channel or per-connection consent is a future decision the
   identity model can carry.
4. **Agents** keep the workspace default; no per-connection default.
5. **Continuity**: separate threads (ADR-119); identities are never linked
   automatically beyond provider assertion (ADR-118).

**Consequences.** Before a second channel ships the product must decide its
meters and quota, its connection limit and price, and its opt-out scope. Each
is an additive change the schema already allows.

## ADR-123 — A Connection's Sending Allowance Is Shared By Every Sender On It

**Context.** A provider limits a connection, not a sender. Campaigns were spaced
per campaign (ADR-026), so two campaigns on one number ran at twice the intended
rate, and replies were counted against nothing (OMNI-017).

**Decision.** `CONNECTION_SENDS_PER_MINUTE` (unset by default, which changes
nothing) is an allowance per connection held on its row: a one-minute window and
a count, taken by one conditional UPDATE before anything is staged. Every send
spends a unit; only campaigns and follow-ups are refused
(`ConnectionThrottledError`, `Retry-After`) and they wait for the window without
spending an attempt. Agent and human replies are counted and never refused.

**Consequences.** With an allowance set, concurrent senders on one connection
serialise on its row until their send intent commits; unrelated connections share
nothing. Provider quotas are not invented: the number is a deployment's choice.

## ADR-120 (amended 2026-10-02) — A Message Event Is Identified By Its Message Id; Collisions Are Kept

**Context.** The final omnichannel audit found that ingestion stores a message
under `InboundEvent.message_id` while inbound recovery and the stranded-media
sweep find it again from the stored event by `event_id` - an equality no
contract stated (OMNI-032) - and that the legacy workspace-wide
`(tenant_id, event_id)` key, which stands until O8, discarded an event another
connection of the same workspace already held (OMNI-043).

**Decision.**

1. **Option A of the remediation brief.** For `MESSAGE` and `ECHO` events
   `event_id == message_id`, refused at construction
   (`InboundEvent.__post_init__`) and pinned by the adapter contract suite. Every
   Meta product identifies a message event by its `mid`; statuses keep their
   composed `{message_id}:{status}` ids. No column is added. Option B (the
   projected message's id stored on the event row) is the route if a future
   provider composes message event ids.
2. **Nothing refused disappears.** An event the legacy key refuses is stored on
   its own connection as `failed` evidence, payload intact, under
   `collision:<connection>:<event id>` (a SHA-256 for an id too long to prefix).
   It is never projected, recovered or redacted; a replay finds it and writes
   nothing. `wasla_inbound_events_total{outcome="collision"}` still counts it.

**Consequences.** Recovery no longer depends on an unwritten assumption.
Dropping the legacy uniques remains O8, with its conditions (`docs/RUNBOOK.md`).

## ADR-121 (amended 2026-10-02) — The Send Seam Carries The Policy's Decision

**Context.** `ChannelPolicy.may_send` answered allow or refuse and
`ChannelSender.send` received only a recipient and content, so an adapter could
not know whether a person or the AI was sending, nor by which mechanism - which
Messenger and Instagram need for `HUMAN_AGENT` (OMNI-033). `prepare` modelled an
upload by mutating the sender (OMNI-040), and the provider's per-type media
limits were not capabilities (OMNI-045).

**Decision.**

1. `may_send` returns a `SendDecision(allowed, reason, mechanism)`;
   `SendMechanism` is `standard_window`, `template` or `human_agent_tag`, and
   `OutOfWindow` gains `TAG`. After the standard window only a `HUMAN` origin,
   only inside the policy's `human_tag_window`, is allowed `human_agent_tag`. An
   agent, a follow-up or a campaign never is, and the choke point refuses it
   again if a policy ever said otherwise.
2. `ChannelSender.send(recipient, prepared, context)` with
   `SendContext(origin, mechanism)`. WhatsApp's mechanisms are implicit in its
   content: its payloads are byte-identical to before (pinned), and it refuses a
   human-agent tag rather than sending free text.
3. `prepare(content, *, media_url)` returns
   `PreparedContent(content, reference, reference_kind: upload | url)` instead
   of mutating the sender.
4. `ChannelCapabilities.media_limits` (per family: max bytes, accepted types) is
   checked by `require_sendable_media` before anything is staged.
5. `reply_policy` answers per origin, additively (`free_text_mechanism`,
   `agent_free_text_allowed`), and carries the channel's `state` (ADR-126).

**Consequences.** A Messenger/Instagram adapter can render `MESSAGE_TAG` from
the context it is given and can never be asked to tag an AI reply.

## ADR-123 (amended 2026-10-02) — A Connection May Carry Its Own Allowance

**Context.** One deployment-wide `CONNECTION_SENDS_PER_MINUTE` fitted every
connection, while Meta gives a number 80 messages a second by default, up to
1,000 after an upgrade, and fixes a Coexistence number at 20 (OMNI-052).

**Decision.** `channel_connections.sends_per_minute` (nullable, `> 0`, migration
0090) overrides the deployment's value for that connection; null keeps it. The
allowance mechanics are unchanged.

**Consequences.** Setting it is an operator action today; no API writes it yet.

## ADR-124 — What A Customer Tapped Is A Neutral Reply Action

**Context.** WhatsApp delivers a template quick reply as `type: button` with
`{payload, text}` and an interactive reply as `interactive.button_reply` or
`list_reply` `{id, title}`. Both were stored with no text: the agent read
`[interactive]`, and a customer tapping "Stop promotions" under a marketing
template was never opted out (OMNI-030). Messenger's quick replies and postbacks
have the same shape.

**Decision.**

1. `InboundEvent.action: ReplyAction(source, id_or_payload, title)`; `source`
   is `button | button_reply | list_reply | quick_reply | postback`. The title is
   also the message text. An id or payload longer than Meta issues is dropped,
   never cut. `context.id` is carried.
2. Persisted as `messages.action_source / action_payload / action_title`
   (migration 0085) and exposed as `MessageRead.action`. The AI window renders a
   tap as `[tapped: <title>]`.
3. A tap opts the customer out when its words are a stop phrase
   (`app/services/opt_out.py`) or its payload is one a template on that number
   marks as the marketing opt-out (`PUT /templates/{id}/opt-out-payloads`,
   admins only). Through the one opt-out writer; `contacts.opt_out_via` records
   the evidence (`message`, `reply_action`, `provider_preference`,
   `provider_refusal`, `replay`, `team`) and `marketing_resumed_at` re-admission.
4. **An opt-out tap queues no agent turn.** A typed stop word is unchanged:
   honoured and still answered.
5. Taps the old code missed are replayed from retained raw payloads by
   `scripts.omnichannel_invariants recover-button-opt-outs` (dry run by default,
   provenance `replay`, idempotent; a newer resume wins).
6. WhatsApp's `user_preferences` stop/resume and the `131050` refusal reach the
   same writer (`provider_preference`, `provider_refusal`); a provider resume
   lifts only an opt-out the provider's own preference record made (OMNI-046).

**Consequences.** Routing reads payloads, never display text alone, where a
payload exists. The production recovery run is time-bound by the 30-day
raw-payload redaction (DB-011).

## ADR-125 — Reactions, Edits, Unsend And Postbacks

**Context.** Instagram and Messenger deliver `postback`, `reaction`,
`message_edit` and `is_deleted`; the neutral message vocabulary had none of them
(OMNI-053).

**Decision.** A **postback** is a message carrying a reply action with source
`postback` (ADR-124): its text is the title, the payload is kept for routing,
and it needs nothing new. **Reactions, edits and unsend are deferred to the
adapter stage**, with this direction recorded so it is not re-litigated: a
reaction is an annotation on the message it names (not a message, never an
agent turn); an edit replaces the stored text and keeps the original as
evidence; an unsend withdraws the message from the transcript and from AI
memory, keeping the event.

**Consequences.** The first Instagram/Messenger adapter implements the three
deferred representations before it claims those capability flags.

## ADR-126 — A Channel Is Operational, Paused Or Unavailable

**Context.** `GET /conversations` failed closed (422) for a whole page when any
conversation's channel had no adapter, and the registry was a channel's only
switch, so rolling a second channel back would have broken WhatsApp's inbox
(OMNI-031).

**Decision.** `ChannelState`: **operational** (inbound and outbound),
**paused** (`PAUSED_CHANNELS`: inbound stored and shown; sends, agent turns,
tool calls and file fetches refused; follow-ups and campaigns wait without
spending an attempt) and **unavailable** (no adapter). Presentation tolerates
every state: a non-operable conversation renders with
`service_window_open: false`, nothing sendable, and `reply_policy.state`.
Sending still refuses at the choke point (`ChannelPausedError`,
`ChannelUnavailableError`) before anything is staged. Configuration only, no
table; `wasla_channel_state` gauges it and `ChannelPausedForADay` reminds.

**Consequences.** Rollback is a configuration change and never requires removing
an adapter; the inbox renders a channel in any state.

## ADR-127 — Automation Is Disclosed Where The Channel's Policy Requires It

**Context.** Meta's Messenger and Instagram policy requires an automated chat to
disclose that it is automated at the start, after significant lapses and when a
conversation moves from a person back to automation (OMNI-041).

**Decision.** `ChannelCapabilities.disclosure_required` (off for WhatsApp; the
product may enable it later). The AI reply discloses when nothing was recorded,
after `AUTOMATION_DISCLOSURE_GAP_HOURS` (default 24) or after a hand-back
(`conversations.ai_resumed_at`), read from the columns after the inference. The
disclosure is **prepended to the same message**, counted in the channel's unit,
and the reply is bounded so both fit without splitting a character.
`conversations.automation_disclosed_at` is written only when the send reaches
`SENT`. Default wording per language (en, ar); a workspace may set its own
(`tenants.automation_disclosure`) but cannot switch the obligation off. People's
replies never carry it.

**Consequences.** Migration 0086; the invariant
`ai_reply_on_a_disclosure_channel_never_disclosed` watches it.

## ADR-128 — Outbound Media By Short-Lived Single-Object URL

**Context.** Instagram accepts video, audio and files only by URL; Wasla could
only upload (OMNI-040).

**Decision.** A store that can (`SignedUrlStorage`: the S3/MinIO backend) issues
a SigV4 query-signed GET for exactly one object: `MEDIA_SIGNED_URL_TTL_SECONDS`
(default 600), never more than an hour. `MediaUrlGrant` is built from the
outbound message's own stored file and refuses a key outside its workspace or of
the wrong shape before the store is asked. The URL goes to the adapter only:
never logged, never stored on a message or an event. WhatsApp keeps uploading.

**Privacy trade-off, accepted.** For its lifetime the URL is a bearer credential
to that one file: whoever holds it - the provider, or anyone it leaks to - can
fetch it. Bounded by one object, one method and a short expiry; no live channel
uses it yet.

## ADR-129 — An Echo Of A Reply Typed Outside Wasla Hands The Conversation To A Person

**Context.** Instagram and Messenger echo every message the business sends, and
Coexistence does for the WhatsApp Business app. Echoes were stored as evidence
only, so a colleague's reply from the provider's app was invisible and the AI
talked over them (OMNI-037).

**Decision.** An echo whose provider id names Wasla's outbound message on the
connection - or whose words match a Wasla send still in flight there - is
confirmed and changes nothing (its time becomes the message's
`provider_sent_at`). An **unmatched** echo is projected as an outbound message
with origin `external` (migration 0087) and the conversation is handed to a
person: pending agent nudges cancelled, a queued or composing agent turn
suppressed by the mode it reads. An echo never opens, extends or moves a
service window.

**Consequences.** `MessageRead.origin` gains `external` additively.

## ADR-130 — Meta Errors Are Classified By Meta's Code

**Context.** Only HTTP 429 was a rate limit and only 401/190 a credential
failure; a 400 carrying `130429` failed every campaign recipient and a revoked
permission (`10`) burned every attempt with the connection reading healthy
(OMNI-035).

**Decision.** One table for every Meta product
(`app/integrations/meta/errors.py`), code first, status as fallback:
**throttled** `4, 80007, 130429, 131056, 131057` (or a bare 429);
**credential** `0, 190` (or 401); **connection** `3, 10, 200-299, 131005, 368,
131031, 133010`; **per-message** otherwise. A throttle is undelivered with health
`rate_limited` and sweeps wait; a connection refusal is undelivered with health
`permission_missing` and sweeps stop. ADR-093 is unchanged: a 5xx, timeout or
transport failure stays uncertain and is never resent.
`wasla_provider_errors_total{provider, class}` counts each.

**Consequences.** Instagram and Messenger share the Graph error envelope and
reuse the table.

## ADR-131 — One AI Allowance Per Workspace, Channel Capacity And Channel Policy

**Context.** ADR-122 refused to guess the commercial rules a second channel
needs: which meters its messages count under, what a connection limit counts,
and what an opt-out covers. The product owner decided them (ENT-01..ENT-24), and
the AI allowance had a flaw of its own: a turn was charged at engagement, before
the provider was called, so a provider failure still cost the customer a turn
(ADR-104).

**Decision.**

1. **One AI allowance per workspace** (ENT-01). `period_ai_turns` is one meter
   whatever the channel; an `ai_turn` event carries `channel`, `connection_id`
   and `agent_turn_id` as reporting dimensions only. `GET /billing/entitlements`
   reports `used`, `held`, `remaining` and `used_by_channel`; nothing compares a
   channel's share with a limit.
2. **Held at engagement, charged on a usable outcome** (ENT-02, ENT-03). In the
   transaction that engages the turn, under the workspace's `period_ai_turns`
   advisory lock, the worker counts charges plus open holds (`charge_state =
   held`, taken inside the usage cycle in force, younger than
   `AI_TURN_HOLD_TTL_SECONDS`, 900) and either writes a hold or refuses. The
   lock is released at that commit, never held across an inference (ADR-080),
   and waited for up to 20 s; contention past that gives the claim back and
   retries the job before engagement. When generation ends the turn settles in
   one short transaction on its own row: **charged** - one `ai_turn` event,
   stamped with the hold's moment - for reply text (sent, refused by the
   channel, or withheld by a re-read after it was written) or a handoff the
   agent's tool executed; **released** for a provider error or timeout past the
   turn's retries, an empty answer, an escalation before composition. Settling
   is idempotent (row lock; a unique index on `usage_events (tenant_id,
   agent_turn_id)`). The billing sweep releases holds past their TTL; a late
   settle still charges (`late_charge`), because usage that happened is never
   refused afterwards.
3. **Exhaustion is unchanged** (ENT-04): no hold, no provider call, the
   conversation handed to a person with `AI_QUOTA_EXHAUSTED`; the customer is
   not told; no overage.
4. **Channel capacity replaces the number limit** (ENT-05..08). The key is
   `channel_connections`; `whatsapp_numbers` is retired. Versions published
   before this ADR - those with no channel types - are read with their number
   limit as their channel capacity (choice A, `entitlement_terms`, the only
   place that knows the old name); migration 0098 publishes the catalogue's
   plans again with the key (choice B). Effective capacity is general slots
   (the version's figure plus general top-ups and grants) and typed slots (top-
   ups and grants for one channel type); a set of active connections fits when
   `sum(max(0, active[T] - typed[T])) <= general`. Every connection weighs one;
   only an active, unreleased one takes a slot. `ChannelCapacityGuard` is asked
   on every activation - connect, enable, reconnect - once before any provider
   call and once under the workspace's `channel_connections` lock in the
   activating transaction; a writer of an active connection takes its
   `ChannelSlot`. Refusals are **409** `channel_capacity_exceeded` or
   `channel_type_not_allowed`, capacity judged first. Disable, release, reads,
   inbound and re-authorising an active connection are never refused.
5. **Channel types are a plan's** (ENT-09, ENT-12). `allowed_channel_types` is
   part of an immutable version, required on every new one (a trigger), a set of
   vocabulary labels, never a wildcard; unstated reads as WhatsApp alone. It is
   enforced on connect and enable, on typed top-ups (not listed, checkout and
   grant 422) and on automation; a top-up never opens a channel type.
6. **Channel top-ups are WhatsApp-number top-ups with a type** (ENT-10, ENT-11,
   ENT-13): `topup_products.channel_type` (null for a general slot),
   `topup_product_plans` (none means every plan), the type frozen in the
   purchase. Valid until the billing term ends; bought, granted once, refunded
   and expired exactly as before. A product nobody has priced is never active.
7. **A capacity reduction is resolved by its owner or, after a week, by age**
   (ENT-14, ENT-15). A scheduled downgrade refuses new connections that would
   not fit the scheduled plan. At a boundary - the downgrade or a migration
   applied, a channel top-up or grant expired (also one still in refund
   review), a refund withdrawn - connections that no longer fit open one
   `channel_capacity_reductions` row per workspace with a grace of
   `CHANNEL_CAPACITY_GRACE_DAYS` (7). An owner's pre-selection is applied at
   the boundary if it still fits; during the grace an owner selects; after it
   the billing worker disables types the plan dropped first, then the newest,
   keeping the oldest by `ownership_started_at`. Disabled, never released or
   deleted; audited with the reduction; capacity coming back closes it.
8. **Suspension, cancellation and expiry disable nothing** (ENT-16). The
   default plan applies; the workspace reads over its limit; and an AI turn,
   campaign copy or follow-up on a channel that plan does not include is
   refused as `channel_not_in_plan` and never charged. Inbound and a person's
   reply are never refused (ADR-030).
9. **Marketing consent is per channel** (ENT-19). `contact_channel_consents`
   holds one row per contact and channel; every writer records the channel the
   STOP arrived on; every reader - the audience, the campaign send guard, the
   follow-up guard, the opt-out read - checks the recipient's channel. A STOP on
   WhatsApp covers every WhatsApp number of the workspace and nothing else.
10. **Meters are channel-neutral** (ENT-22). `message_received` /
    `message_sent` carry the channel; WhatsApp keeps its two meters as their
    WhatsApp instance, 1:1, so history and analytics are unchanged;
    `period_messages` adds all four and stays unenforced. The registry still
    refuses a channel with no meter mapping; an operable channel still needs an
    adapter. Telegram and TikTok are vocabulary labels (ENT-21).
11. **Unchanged** (ENT-17, ENT-18, ENT-23): subscribers keep their version until
    an explicit migration at renewal; no limit other than AI turns, channel
    capacity and channel types is new; agents and continuity are ADR-122's
    decisions 4 and 5. Every figure is a placeholder staff edit; no code reads a
    plan's name (ENT-24).

**Supersedes** ADR-122 decisions 1 (meters), 2 (connection limits) and 3
(opt-out scope); decisions 4 and 5 stand. **Amends** ADR-104 (when a turn is
charged), ADR-113 (the key set) and ADR-117 (what a connection's lifecycle
does to capacity), each below.

**Consequences.** A second channel needs an adapter and its meter mapping, not
a commercial decision. The ledger E01-E15 in `scripts/omnichannel_invariants.py`
and an independent SQL oracle hold the data to these rules. Real prices for
the six channel top-ups and confirmation of the placeholder catalogue are an
operator's to set.

## ADR-104 (amended 2026-10-08) — A Turn Is Held At Engagement And Charged For A Usable Outcome

**Context.** ADR-104 charged a turn when it engaged, so a provider failure, an
empty answer or an escalation before composition each cost the customer a turn
nobody received (ENT-02).

**Decision.** The engagement transaction writes a **hold**, not a charge, under
the same advisory lock, counting charges and open holds together; the turn is
charged when it settles with a usable outcome and its hold is released
otherwise (ADR-131 decision 2). Refusal, the quota handoff and the cost meters
are unchanged.

**Consequences.** The allowance cannot be oversold by concurrent turns and is
never spent on a failed generation. A hold whose worker died stops counting at
its TTL.

## ADR-113 (amended 2026-10-08) — The Key Set Names Channel Connections

**Context.** ADR-113's seven top-up and custom-plan keys included
`whatsapp_numbers`, which ADR-131 retires (ENT-05).

**Decision.** The seven keys are `period_messages`, `period_ai_turns`,
`period_campaign_messages`, `storage_bytes`, `channel_connections`,
`team_members` and `knowledge_documents`. A new version, custom plan or top-up
product naming `whatsapp_numbers` is refused (schemas and triggers); purchases
made before keep it and count as typed WhatsApp slots. `allowed_channel_types`
is required beside the seven keys and is never a top-up target.

**Consequences.** Everything else in ADR-113 - effective limit, frozen
purchases, grants, refund review - is unchanged.

## ADR-117 (amended 2026-10-08) — An Active Connection Takes A Channel Slot

**Context.** A connection's status had no commercial meaning; capacity counted
WhatsApp numbers only (ENT-07).

**Decision.** A connection takes one channel slot while it is active and not
released. Disabling and releasing free it and are never refused; enabling and
reconnecting need a free slot from `ChannelCapacityGuard`. The connection
records why, when and by whom it was last disabled (`disabled_reason`:
`manual`, `capacity_reduction`, `capacity_reduction_automatic`). Nothing deletes
a connection.

**Consequences.** `ChannelConnectionService` is the neutral connect, enable,
disable and release path every adapter's connect flow uses: `precheck` before
the adapter asks its provider anything, then `connect`.

## ADR-122 (superseded in part 2026-10-08)

Decisions 1, 2 and 3 are superseded by ADR-131 (ENT-22, ENT-05, ENT-19).
Decisions 4 (the workspace default agent) and 5 (separate threads) stand.

## ADR-132 — A Refused Downgrade Changes Nothing; Staff Run Entitlements Without SQL

**Context.** Two gaps remained after ADR-131. **MIG-0091**: 0091's downgrade
dropped its index `CONCURRENTLY` in an autocommit block, which commits every
step above it; a downgrade from head that 0090 then refused stopped stamped
0091 without the index, `upgrade head` never rebuilt it, and `db_preflight
verify` printed ok. A survey found the same pattern in 0075, 0078, 0079 and
0081. **PLAT-G1..G8**: platform staff could create a grant but not take one
back, could not see which workspaces were in a capacity grace, could not read a
workspace's channel capacity or connections without its membership, and lacked
a handful of filters a staff screen needs.

**Decision.**

1. **Downgrades drop indexes in the run's transaction** (PO-01). 0075, 0078,
   0079, 0081 and 0091 now `DROP INDEX IF EXISTS` after `SET LOCAL
   lock_timeout = '15s'`, as 0094's has since 9695ec0. A refusal anywhere below
   rolls the whole run back. **This edits five existing migrations, downgrades
   only** - an explicit exception to "never rewrite a migration": their
   upgrades are byte-for-byte unchanged, so a database at head is unaffected.
   0039 and 0040 keep their concurrent drops: no downgrade below them can
   refuse. New migrations (0099, 0100) follow the rule from the start.
2. **`db_preflight verify` sees what is missing** (PO-02). It compares the
   database with every table, index, unique constraint, primary key, check
   constraint and foreign key `Base.metadata` declares, by the name the naming
   convention gives it, and exits 1 naming each one absent. The schema-parity
   suite keeps the models and migrations name-for-name identical, so nothing
   is allow-listed (`MIGRATION_ONLY_INDEXES` is empty; an entry must give a
   reason, never a pattern). Columns are not compared: a missing column fails
   the application at once, which is not the silent class this closes.
3. **Withdrawing a grant** (PO-03, PLAT-G1). `POST
   /platform/billing/topup-purchases/{id}/withdraw` (platform staff; `tenant_id`,
   `reason`, `expected_revision`) moves a live platform grant to the terminal
   `withdrawn` status and records when, by whom and why. It stops counting at
   once. `tenant_id` must name the grant's workspace - otherwise 404 - so an id
   pasted from the wrong screen withdraws nothing. Refused with 409: a paid
   purchase (refunds have their own path), a stale revision, a grant that no
   longer counts. Taken under the workspace's advisory lock for the grant's
   key, then the row lock; status, audit entry and any reduction commit
   together.
4. **A withdrawal is a capacity boundary** (amends ADR-131 decision 7). Channel
   slots it leaves short enter the reduction lifecycle through
   `ChannelCapacityReductions.boundary(cause=grant_withdrawn)`, which names the
   grant on the reduction: the same 7-day grace, owner choice, automatic
   fallback and owner notices as a downgrade. Unlike a term boundary it
   neither applies nor discards an owner's pre-selection (made for the term
   end, not for this), so **nothing is disabled in the withdrawal request**.
   A usage grant (AI turns) lowers the limit; recorded usage and open holds are
   untouched, and the next turn over the new limit is handed to a person
   (ENT-04). There is no "shorten to a date" operation.
5. **The reduction queue** (PO-04, PLAT-G2). Staff list every workspace's
   reductions (grace ending soonest first; status, cause, workspace and grace
   window filters), read one with its kept / disabled sets and, while open,
   the fallback preview the owner sees, and read a workspace's history.
   **Reads only**: whether staff may extend, shorten, resolve or cancel a
   reduction is a deferred product decision.
6. **The same channel picture the customer sees** (PO-05, PLAT-G3). The tenant's
   capacity and connection reads moved into `app/services/channel_capacity_view.py`;
   the tenant routes and `GET /platform/billing/tenants/{id}/channel-capacity`
   and `.../channel-connections` call the same functions and return the same
   schemas. No credential is exposed; staff still cannot connect, enable,
   disable or release.
7. **Filters and vocabulary** (PO-06, PLAT-G4..G8): `plan_version_id` on
   subscriptions; `code` and `search` on top-up products; `channel_type` on
   purchases; `target_type`, `target_id` and a `(occurred_at, id)` keyset
   cursor on the platform audit log (index built `CONCURRENTLY` by 0100);
   `GET /platform/billing/channel-types` with `operable` from the running
   registry; `topup_eligible` on `/features`. Plan versions and custom offers
   per tenant stay unpaginated - the lists are small.
8. **Nothing here charges, disables or bypasses** (PO-07): no platform operation
   charges a card, disables, releases or deletes a connection by hand, or
   bypasses `ChannelCapacityGuard`.

**Consequences.** The ledger gains E16 (a withdrawn grant still counting), E17
(a withdrawal without its audit entry) and E18 (a `grant_withdrawn` reduction
not naming a withdrawn grant of its workspace). Migrations 0099 (labels,
withdrawal columns, the reduction's grant reference) and 0100 (the audit-log
target index). A future staff screen needs no SQL, script or CLI for any
entitlement operation. Enum labels cannot be dropped; the downgrades leave
them.

## ADR-131 (amended 2026-10-08) — A Withdrawn Grant Is A Capacity Boundary

**Context.** ADR-131 decision 7 named four causes that open the reduction
lifecycle; staff withdrawing a platform grant (ADR-132) is a fifth.

**Decision.** `grant_withdrawn` joins `downgrade`, `topup_expired`,
`topup_withdrawn`, `grant_expired` and `migration`. It opens the same flow with
the same grace, except that the owner's pre-selection is left for the term
boundary it was made for (ADR-132 decision 4), and the reduction names the
grant (`topup_purchase_id`).

**Consequences.** E01 and E02 are explained by the open reduction from the
moment the grant stops counting: the withdrawal opens it in its own
transaction.

## ADR-131 (amended 2026-10-09) — The AI Allowance's Invariants

**Context.** The kept-data sweep (`test_ai_invariants.py`, run by CI's
`migration-parity` job over every AI-harness suite's kept data) still checked
the allowance as ADR-104 charged it: one `ai_turn` charge per engaged turn with
an outcome, and no engaged turn older than 900 s. Under decision 2 both counted
legal states - an uncharged empty answer, a released provider failure whose turn
stays `engaged`, a late charge on a turn that never completed (F-1).

**Decision.** Two checks state decision 2 as consistency between what the
application wrote, never as a second charging decision:

- **Charge consistency** ("customer turns whose charge disagrees with their
  outcome or usage"). B1 a `charged` turn has exactly one `ai_turn` event; B2 a
  turn not `charged` has none; B3 a `released` turn has a reason from the
  closed set; B4 a `charged` turn has no release reason except `hold_expired`,
  which a late charge keeps; B5 `replied` and `handed_off` are `charged`; B6
  `escalated`, `empty_response`, `nothing_to_answer`, `quota_blocked`,
  `channel_not_in_plan` - and a turn with no outcome, a provider failure - are
  not; B7 every `ai_turn` event names a turn of its own workspace, unless that
  turn went with its deleted conversation.
- **Stranded holds** ("AI turn holds nothing settled, released or expired
  within the TTL and a sweep"). A1 an open hold - or an engaged turn that wrote
  none - A2 older than `AI_TURN_HOLD_TTL_SECONDS` + the billing sweep interval
  + 60 s (1,560 s by default), A3 that no settle charged or released and no
  sweep expired.

The suppressions (`suppressed_*`) may be either: charged when reply text was
composed before a re-read withheld it, released otherwise. B1/B2 still hold
them to their own row.

**Consequences.** A dead worker's turn stays `engaged` by design and is no
longer an invariant violation once its hold has been expired; the AI-09
stranded-turn gauge and its runbook entry still report it to a person. A
worker that dies between the charge and the completion is counted under B6;
that is rare, and a person should look at it.

## ADR-133 — The Kept-Data Sweep Is A Gate Anybody Can Run (F-1)

**Context.** CI's `migration-parity` job ends with a session of its own: the
AI-harness suites with `WASLA_TEST_KEEP_AI_DATA=1`, then the AI and tool
invariants over everything they kept. The entitlements and platform-operations
stages each reported every lane green while that job failed three tests at
their head (F-1): the two allowance invariants above were stale, and
`test_an_expired_hold_and_its_late_charge_are_counted` asserted a global counter
another workspace's expired hold also moved. Nobody had run the job outside
GitHub.

**Decision.**

1. **KD-01 - update the invariants, exclude nothing.** Both invariant files and
   every AI-harness suite stay in the sweep; the selection rule in `ci.yml` is
   unchanged.
2. **KD-02 / KD-03** - the two checks of ADR-131's 2026-10-09 amendment. Each
   reports the rows it counts (`rule workspace row`, at most 20) in its failure
   message, and each rule has an injection test that proves exactly that rule
   counts one violation, plus negatives for the legal ENT-02 shapes.
3. **KD-04 - a local runner.** `python -m scripts.kept_data_sweep` runs the job:
   the same selection, `WASLA_TEST_KEEP_AI_DATA=1`, the migration-built schema,
   an explicit `TEST_DATABASE_URL`, and the job's pass rule (exit 0, no skip).
   `ci.yml` does not call it; `tests/unit/test_kept_data_sweep.py` parses the
   job out of `ci.yml` and proves the two select the same files, so a change
   on either side fails a unit test. Chosen over making `ci.yml` call the
   script so the job the merge verification ran stays byte-for-byte the job
   that lands.
4. **KD-05 - a test measures its own work.** A test that reads a process-wide
   counter asserts the increment its own action caused, read from the
   database, never a total. The hold-expiry sweep is global by design; the
   expired-hold test now writes a second workspace's dead hold so it proves
   that on every run.
5. **KD-06 - no application change.** Every counted row was classified (the
   stage's report, section 5): legal ENT-02 states or test artefacts; none
   was an application defect.
6. **Test artefacts end legal.** A test that writes a dead worker's hold runs
   the sweep's own release (`ExpiredHoldSweep.release_expired`) at the first
   moment the billing sweep would; a test that drives a late settle completes
   the turn as the worker does. Neither changes what the test asserts.
7. **KD-07 - every CI job runs locally before a stage closes**, or is recorded
   as GitHub-only with what proves it instead.

**Consequences.** The sweep catches the application breaking ENT-02, not only
hand-written rows: charging an empty answer, charging at engagement and a
sweeper that never expires are each counted by it (M-K06..M-K08,
`scripts/verification/run_kept_data_mutations.py`).

## ADR-134 — One Owner Per Campaign Recipient, Whatever The Number Of Workers (CMP-01)

**Context.** Two campaign replicas sent the same people the same campaign
(CAMPAIGNS_OUTBOUND_MESSAGING_AUDIT.md section 15: 3/40, 26/40, and 23/250
with the shipped constants). The batch's row locks end at the first send
commit (ADR-093 TX1) and the rest of the batch ran on stale snapshots
(`expire_on_commit=False`); `claim_due` ignored the lease for `scheduled`
campaigns; the lease was shorter than a worst-case sweep; and `claim_by_id`
never checked the lease was still the caller's.

**Decision.**

1. **The decisive guard is per recipient.** Before every send,
   `CampaignRecipientRepository.take` runs one `SELECT ... WHERE status =
   'pending' FOR UPDATE SKIP LOCKED` with `populate_existing`. A row another
   worker owns or finished is skipped with no send and no attempt; every later
   decision reads the row as it is. The owned marker is the existing
   `message_id` link, written in TX1 while the lock is held: after that commit
   a second worker sees the link and abandons rather than sends. No new
   recipient column was needed.
2. **A lease token** (`campaigns.lease_token`, 0101). `claim_due` writes a new
   token per claimed row; `claim_by_id` proceeds only while the row carries
   it; `CampaignRepository.hold`, before every recipient, is one conditional
   `UPDATE` that checks the campaign is `scheduled`/`running` and still this
   worker's, and renews the lease. The batch clears the token when it ends.
3. **Both branches of the claim honour the lease.**
4. **The lease outlasts one send, not a batch**: worst case 3 attempts x 10 s
   read timeout plus 2 throttle waits x (30 s `Retry-After` + 50 % jitter) =
   120 s; `CLAIM_LEASE_SECONDS` stays 300.
5. **Clocks.** Due-ness and lease expiry compare the worker's Python clock, as
   before. Skew between replicas changes only *when* a lease is re-taken; it
   cannot cause a second copy, because ownership of a person is decided by the
   row lock and the link, never by a timestamp.

**Consequences.** A worker whose lease is taken over stops at its next
recipient; the one send in flight is linked and is abandoned by the new owner,
never resent. Campaign replicas are safe. The two-, four- and eight-worker
tests in `tests/integration/test_campaign_two_workers.py` fail at 6ecbdd6 and
pass now.

## ADR-135 — A Workspace That Is Not Served Does Not Broadcast (CMP-02, CMQ-11)

**Context.** A platform-suspended or soft-deleted workspace, and one whose
subscription dunning had suspended, kept sending scheduled campaigns (audit
P03, P12: 10/10). Only agent follow-ups were stopped (TOOL-04).

**Decision.** `app/services/workspace_serving.py` holds the one "served"
predicate; the follow-up gate and the campaign gate both call it (asserted by
test). The campaign worker asks it, then whether the subscription is
`suspended`, before every batch and every recipient. Workspace suspension and
deletion and the dunning transition to `suspended` pause the workspace's
`scheduled`/`running` campaigns in their own transaction, with
`campaigns.status_reason` (`workspace_suspended`, `workspace_deleted`,
`subscription_suspended`; 0102) and one `CAMPAIGN_PAUSED` audit entry each
naming the actor. `past_due` is the grace and keeps sending. Nothing resumes by
itself: an admin reschedules, and the reservation is taken again then.

## ADR-136 — The Campaign Allowance Is Reserved From Counts Read Under Its Lock (CMP-03, CMP-04, CMP-24)

**Context.** `schedule()` evaluated "pending in other live campaigns" as a
call argument, before `reserve_period` took the advisory lock (audit P02:
40/40 concurrent pairs both accepted). `set_audience()` checked `draft` with
an unlocked read, so a wider audience could land on a scheduled campaign
(P11b: 200 pending against 10 reserved).

**Decision.** `EntitlementService.reserve_period` accepts each count as a
coroutine function and awaits it after `pg_advisory_xact_lock`. `schedule()`
and `set_audience()` lock the campaign row (`lock_by_id`) before reading it,
then take the allowance's advisory lock, in that order. `schedule()` refuses
`402 channel_not_in_plan` before reserving when the plan in force excludes the
campaign's channel; the per-batch skip remains for a later plan change.

## ADR-137 — A Template's Needs Come From Its Stored Components; Template Refusals Stop A Campaign Once (CMP-05, CMP-19)

**Context.** Composition counted only the body's placeholders and the send
carried a body component alone; Meta refused every recipient of a template
with a header or button parameter, three attempts each (P06/P07).

**Decision.**

1. The parameter spec is **derived** from `whatsapp_templates.components`
   (written unedited by every sync), not stored as a second copy that could
   drift (`app/services/template_parameters.py`). No `parameter_spec` column.
   A template with no stored components has unknown needs and is refused
   `template_not_synced`.
2. Composition requires every value the spec needs - body (positional, or
   named and sent with `parameter_name`), text header, dynamic URL suffix,
   copy code - or refuses `422 template_parameters`, naming the component.
   Values are kept in `campaigns.template_parameters` (0103).
3. **Media headers are refused at composition** (`template_unsupported`):
   sending one needs a Meta media handle per campaign that the media store
   does not produce. Deferred, not silently skipped.
4. Meta's code travels on a per-message refusal and is stored on
   `messages.failure_code` (0103). 132000/132012/131008 fail the campaign once
   (`template_parameters_refused`) without pausing the template;
   132001/132015/132016 and a registry refusal mid-batch fail it once
   (`template_withdrawn`); recipients not yet asked spend nothing.

## ADR-138 — Campaigns Send Marketing Templates Only (CMP-09)

`WhatsAppTemplate`'s docstring always said so; nothing enforced it. A campaign
is composed only on a `MARKETING` template (`422 template_category`) and fails
`template_category` if a sync recategorises it after scheduling.

## ADR-139 — Each Meta Answer Class Handled As Meta Documents It (CMP-06, CMP-07, CMP-18)

- **131049** (per-user marketing limit: wait at least 24 hours) and **131026**
  (undeliverable) fail that person at once (`marketing_limit_per_user`,
  `undeliverable`); no retry within the campaign. Re-asking after 24 hours is
  later product.
- **Meta unreachable**: `httpx.ConnectError`, `ConnectTimeout` and
  `PoolTimeout` end before a byte of the request is written, and become
  `ProviderUnreachableError` after the client's own retries; a read or write
  timeout and a reset stay uncertain (ADR-093). A campaign unlinks the
  recipient, spends no attempt, waits a minute, and is paused
  `provider_unreachable` after `CAMPAIGN_PROVIDER_UNREACHABLE_PAUSE_HOURS`.
- **131056** (pair rate limit) is about one person: the client raises
  `PairRateLimitedError` without in-client retries; a campaign defers that
  person a minute (`campaign_recipients.not_before`, 0104) and goes on; other
  senders treat it as a throttle.
- Recipients carry a closed `reason_code` (0104).

## ADR-140 — A Send That Provably Never Left Is Sent On Resume (CMP-11)

Amends ADR-093's abandon rule. A pending recipient linked to a message is
abandoned **unless that message's own delivery state is `UNDELIVERED`** -
Meta read the request and refused it, nothing reached the customer - in which
case it is unlinked and sent, attempts unchanged. Read from the message row,
never inferred from the campaign. A refused credential now clears the link at
once (invariant CR-03 counts any left). `REQUESTED` and anything else is still
abandoned, never resent.

## ADR-141 — A Marketing Template Sent By Hand Is Admin-Only And Honours Opt-Out (CMQ-02)

Decision (b). `POST /conversations/{id}/messages/template` with a template the
registry files as `MARKETING`: `403 marketing_template_admin_only` for a
member; `422 recipient_opted_out`, before staging, for a contact opted out on
the conversation's channel (the campaign's own consent read). Not counted
against `period_campaign_messages` and not paced beyond the workspace budget.
Utility and authentication templates are unchanged; a template the registry
has never heard of has no category and keeps the MSG-10 asymmetry.

## ADR-142 — Meta's Later Failed Statuses And Template Status Events Are Acted On (CMP-10, CMQ-05)

A failed status's `errors[0].code` is stored on `messages.failure_code`.
131050 on a campaign or marketing-template message records the opt-out
through `record_opt_out` on the conversation's channel, `via=provider_status`
(0105). 132001/132015/132016 write the registry back to `PAUSED` through the
same function a refused send uses. Statistics gain `failed_after_send`.
`message_template_status_update` is parsed (keyed by the business account) and
applied to every registry row for (account, name, language) through the
sync's mapping; an event older than the row's last write, an unmapped word,
or an unknown template changes nothing. Subscribing the field in the Meta App
is an operator's action. No periodic sync (unchanged).

## ADR-143 — Campaign API, Audit And Database Bounds (CMP-13, CMP-14, CMP-15, CMP-22)

Recipients are listed by keyset cursor and filtered by status and reason
code. Creating a campaign and setting its audience are audited (count and
filter summary, never contact ids or parameters); pause was audited by
ADR-135. A `scheduled_at` without a UTC offset is refused `422
scheduled_at_needs_offset`. 0106 adds `CHECK messages_per_minute BETWEEN 1 AND
600` and `(tenant_id, account_id)` -> `whatsapp_accounts (tenant_id, id)`; the
template twin needs a key `whatsapp_templates` lacks and is an accepted
residual. A batch that keeps raising is paused `repeated_batch_failure` after
`CAMPAIGN_BATCH_FAILURE_PAUSE_AFTER` (CMP-20).

## ADR-025 (amended 2026-10-15) — "Wrote First" And Meta's Opt-In Policy

Unchanged in substance. Meta's opt-in policy asks for explicit opt-in before
business-initiated messages; whether "wrote first" is enough for marketing is
CMQ-07, an open product and legal decision (Egypt PDPL 151/2020).

## ADR-026 (amended 2026-10-15) — Pacing From The End Of The Batch

"Never above it" held only when a sweep was short: `next_send_at` was dated
from the sweep's start. It is now the batch's end plus the batch's share of
the rate (CMP-20).

## ADR-093 (amended 2026-10-15) — The Re-Arm Exception

See ADR-140: a pending recipient linked to an `UNDELIVERED` message is sent
again; every other linked state is abandoned as before. ADR-134 adds the
per-recipient claim in front of TX1; the state machine is unchanged.

## ADR-123 (amended 2026-10-15) — Campaigns And The Connection Allowance

docs/CAMPAIGNS.md now names `CONNECTION_SENDS_PER_MINUTE` and the 0090
per-connection override: with either set, campaigns on one number share its
allowance.

## ADR-144 — A Campaign's Header File Is Uploaded To Meta Once Per Campaign, Under The Lease (HM-01 .. HM-08)

**Context.** Most marketing templates are approved with an IMAGE, VIDEO or
DOCUMENT header. ADR-137 refused them at composition (`template_unsupported`):
sending one needs a file Meta can use, and the media store produced none. A
business could not use those templates in a campaign at all
(CAMPAIGN_HEADER_MEDIA_IMPLEMENTATION.md).

**Decision.**

1. **Uploaded through Wasla, never a link** (HM-01). A workspace owner or
   admin uploads the file to `POST /api/v1/campaigns/header-media`; Wasla
   stores it through the media write protocol (ADR-087) and the campaign
   worker uploads the bytes to Meta (`POST /{phone-number-id}/media`). Meta
   receives a media id; no URL to the private bucket, and no URL a customer
   typed, is ever sent.
2. **Its own table** (HM-02), `campaign_header_media`, rather than a row of
   `message_media`: that table's rows require a message and a conversation
   (both NOT NULL, tenant-composite, `UNIQUE(message_id, position)`), and its
   recovery releases an agent turn on the row's conversation. Everything about
   the object is shared - `build_key`, the `storage_state` lifecycle and its
   CHECK, `UNIQUE(storage_key)`, `storage.write_object`, the `STORAGE_BYTES`
   sum (ADR-091), upload reconciliation, retention and the purge ledger. A
   campaign names one by `(tenant_id, header_media_id)`; the file is
   immutable and is fixed at composition.
3. **The bytes decide the kind** (HM-03, ADR-076): JPEG or PNG is an image
   (Meta: 5 MB), MP4 or 3GPP a video (16 MB; Meta lists 3GPP beside MP4), PDF a
   document (Wasla's 16 MB cap; Meta allows 100 MB). The kind must equal the
   template's header format, or composition is refused `422
   template_parameters` naming the header - as is a media template without a
   file and a TEXT-header template given one. LOCATION headers stay refused
   `template_unsupported` (DEFERRED), and so does GIF, a header format Meta
   documents for its Marketing Messages API, which was not refused before.
4. **Once per campaign and connection, under the lease** (HM-04). The worker
   uploads only after `hold()` succeeded with its lease token, before the
   first recipient of the batch is taken, with the session released across
   the store read and the Meta call, through the connection's own credential
   (`CredentialService`; an undecryptable token is never replaced by the
   platform's, ADR-034). Meta's id is written by one statement conditioned on
   the token (`record_header_upload`), in its own transaction, before anyone
   is sent it. A worker that lost its lease writes nothing and sends nothing;
   its upload is an unused file at Meta, which expires. Every recipient's
   header parameter carries the one id: `{"type": "image", "image": {"id"}}`,
   `video` alike, `document` with the Meta-safe `filename` the upload used.
5. **Kept fresh** (HM-05). Meta: "Media IDs returned by the API expire after
   30 days". The id is reused while it is younger than
   `CAMPAIGN_HEADER_MEDIA_REFRESH_SECONDS` (25 days) and was uploaded through
   the campaign's own number; otherwise - a long pause included - the worker
   uploads again before the batch.
6. **Every failure is the campaign's** (HM-06), and none spends a
   recipient's attempt: a stored file gone or failing its SHA-256 pauses
   `header_media_unavailable` with no request to Meta; a refused upload fails
   `header_media_refused` with Meta's code, the template left approved; an
   unreachable Meta waits and pauses `provider_unreachable` after the CMP-07
   bound; a throttled or uncertain answer (5xx, read timeout, 2xx without an
   id) records no id and the next batch uploads again - a second upload is
   harmless, a second send is not; a refused or unreadable credential fails
   `credential_refused`. Meta documents no code for an expired id; 131053
   ("Unable to upload the media used in the message") is the one it documents
   for a send that could not use its media, and is acted on: the first
   uploads again and resends **that recipient** - a 4xx proves nothing was
   delivered - the second fails the campaign `header_media_refused` after two
   sends and forgets the id.
7. **Kept while needed** (HM-07). Retention never removes a file a draft,
   scheduled, running or paused campaign names; one named only by completed,
   cancelled or failed campaigns, or by none, follows `MEDIA_RETENTION_DAYS`.
   A campaign whose file is gone pauses `header_media_unavailable`; its
   schedule is refused `header_media_not_stored`.
8. **Shown, never leaked** (HM-08). `CampaignRead.header_media` carries `{id,
   kind, mime_type, size_bytes, filename, created_at}`. Meta's id, the storage
   key and any link appear in no response, log line or audit entry.

**Consequences.** Two, four workers and a lease taken over mid-upload give one
upload (two in the takeover case, one of them never sent), one id on every
send and nobody twice (`tests/integration/test_campaign_header_media.py`).
The WhatsApp client's `upload_media` classifies every ending; all remain
`ExternalServiceError`s, so attachment sends are unchanged. Invariants CR-08
(a live media-header campaign without a matching file), CR-09 (an id uploaded
through another number) and CR-10 (another workspace's file) are in
`scripts.omnichannel_invariants`. Migration 0107. Whether Meta honours one
uploaded id across many messages for the full 30 days is EXTERNAL
VERIFICATION: its pages recommend sending by uploaded id and state the
lifetime, but none says so in as many words.

## ADR-137 (amended 2026-10-15) — Media Headers Are Sent

Decision 3 is superseded by ADR-144: IMAGE, VIDEO and DOCUMENT headers are
filled with the campaign's header file and sent; LOCATION and GIF headers are
refused `template_unsupported`. The spec is still derived from the stored
components, and a media template's needs are checked again per batch.

## ADR-134 (amended 2026-10-15) — The Header Upload Happens Under The Lease

The header file is uploaded by the worker holding the campaign's lease, after
`hold()`, and Meta's id is written only while the row still carries the
worker's token (ADR-144, HM-04) - the same rule `record_batch_failure`
follows. The per-recipient claim and the lease arithmetic are unchanged.

## ADR-145 — Every Workspace Has A Time Zone, And Campaigns Keep Its Quiet Hours (TZ-01 .. TZ-04, CMQ-04)

**Context.** A campaign scheduled for "now" at 23:00 Cairo time wrote to
customers in the night; `scheduled_at` needed an offset (CMP-15) precisely
because no workspace had a zone to read it in. The owner decided on
2026-10-16 that everything a campaign does follows the business's own time.

**Decision.**

1. **A zone per workspace, chosen at onboarding** (TZ-01). `tenants.timezone`
   is an IANA name, NOT NULL; existing workspaces were backfilled
   `Africa/Cairo` (every one was Egyptian). `POST /workspaces` and
   `POST /auth/register` require it (422 `timezone_unknown`); `PATCH
   /workspace` changes it (owner or admin, audited with the old and new name).
   Names are validated against the tzdata package the application ships
   (`tzdata` pinned), read from its own files, so Windows and Linux agree; the
   accepted set is `zone.tab` and `zone1970.tab` together - aliases (`Egypt`,
   `US/Eastern`, `Etc/*`) are refused.
2. **The list it validates against is public** (TZ-02):
   `GET /api/v1/timezones`, rate limited per client, suggested Arab-world
   zones first, each zone's current offset, an ETag over the release and the
   offsets.
3. **Quiet hours, on by default** (TZ-03): 22:00-09:00 local, editable per
   workspace (`/workspace/campaign-settings`). The worker asks before a batch
   and before every recipient; inside the window the campaign **waits** -
   status unchanged, no attempt spent, no lease kept, `waiting_reason =
   quiet_hours`, `resumes_at` the window's end computed as a local wall time
   with that date's rules (DST in Cairo is real). Quiet hours bind campaign
   sends only - not AI or human replies, follow-ups, or an admin's test.
   **A campaign stops deciding sends a minute before the window opens**
   (`SEND_LEAD`, CPF-08): between the decision and the request lie the
   person's claim, the cap, the ledger and the intent's commit, and under load
   a send decided at 21:59:59 reached Meta after 22:00. With the lead, a send
   decided outside the window reaches Meta before it unless its own
   preparation takes over a minute; the plan uses the same rule.
4. **A schedule inside the window is accepted and says so** (TZ-04): the
   plan's first send is the window's end, notice `starts_after_quiet_hours`.
   Changing the zone never moves `scheduled_at` (an instant); it moves where
   the window falls from the next batch on.

**Consequences.** Every time the page shows - `resumes_at`, the ETA, the plan,
the activity - comes in UTC and in the workspace's zone with its offset.
Migrations 0108, 0109.

## ADR-146 — Meta's Messaging Limit Is Read, Counted Per Portfolio, And Never Exceeded By Campaigns (LIM-01 .. LIM-08, CMP-17, CMQ-06)

**Context.** Meta limits how many unique people a business portfolio may
message outside a customer service window in a moving 24 hours (250 for a
new portfolio). Wasla neither read nor respected it: a 600-person campaign on
a fresh portfolio wrote to 600 in one window (the before-probe in
CAMPAIGNS_PAGE_FEATURES_IMPLEMENTATION.md). Meta documents no error code for
a send past the limit, so Wasla cannot rely on Meta refusing.

**Decision.**

1. **Read** (LIM-01): `whatsapp_business_manager_messaging_limit` on the
   phone number, with that number's own credential, on Graph API v24.0 for
   this one call (`META_MESSAGING_LIMIT_API_VERSION`; the global version stays
   v21.0) - at connect, rotation, enable, and at schedule when older than six
   hours; and from `business_capability_update` webhooks (ordered by time).
   Known values map through one table; anything else is 250, counted and
   alerted, never guessed upward. A limit never read refuses a schedule (422
   `messaging_limit_unknown`) and makes a running campaign wait.
2. **The unit is the portfolio** (LIM-02). Meta's WABA reference names no
   field for the owning portfolio, so the key is the WABA - an EXTERNAL
   VERIFICATION item: two WABAs of one portfolio could together exceed its
   limit.
3. **One ledger of business-initiated sends** (LIM-03),
   `business_initiated_sends`: every WhatsApp template to a person whose
   service window (23 hours, an hour of margin) is closed, whatever path sent
   it, reserved under `pg_advisory_xact_lock` on the portfolio in the send
   intent's transaction and deleted only when Meta provably did not accept the
   message. Platform-level: the count binds every workspace on the portfolio.
   Pruned after 48 hours by the retention sweep.
4. **Campaigns stop at 80 %** (LIM-04): `floor(CAMPAIGN_PORTFOLIO_LIMIT_SHARE
   x limit)` distinct people, every source counted. Refused, the campaign waits
   `daily_limit` until the first counted person leaves the window (+5 minutes)
   and carries on by itself, day after day. Follow-ups and manual templates are
   held to the whole limit: decided by ADR-152 (FLIM-01, FLIM-02) - a template
   follow-up waits at 100 %, a person's template is refused 409 with when.
5. **The plan** (LIM-05): one pure function replays the worker's rules and
   gives the days, the completion and the notices, for the schedule response,
   `GET /campaigns/{id}/delivery-plan` and the ETA.
6. **A deadline** (LIM-06): `send_until` skips whoever is still pending as
   `send_window_closed`.
7. **What the page may show** (LIM-07): tier, limit, share, budget, used in
   24 h, available now, next capacity - aggregates only, even when another
   workspace shares the portfolio.
8. **Pacing** (LIM-08): `held_for_quality_assessment` marks the message held;
   a dropped held message (135000) pauses its campaign `meta_quality_review`;
   131049 pushes the person's marketing slot 24 hours out.

**Consequences.** Counted at the fake Meta's transport: 600 people on 250 ->
200 a day for three days with 1, 2 and 4 workers, two campaigns, two numbers
and two workspaces on one portfolio; 40 races for the last place -> one
winner. Invariant CR-12. Migrations 0110-0112. The deploy step reads every
connection's limit before campaign workers start (docs/RUNBOOK.md).

## ADR-147 — One Marketing Message Per Customer Per Day, Per Workspace (FREQ-01, CMQ-03)

**Decision.** A contact receives at most one marketing template per moving
24 hours (`CAMPAIGN_CONTACT_MARKETING_INTERVAL_SECONDS`) per workspace, across
every campaign and every manual marketing send - claimed by one conditional
`UPDATE contacts ... RETURNING` in the send intent's transaction, so two
campaigns on two workers cannot both win. A capped campaign recipient is
deferred to its moment (+5 minutes), no attempt spent; skipped
`contact_frequency_cap` past a deadline; the campaign waits `contact_cap` when
nobody else is sendable. A manual marketing send inside the cap is 409
`contact_frequency_cap` with `available_at`. Not counted: tests, utility and
authentication templates, follow-ups, replies. A provably undelivered send
releases the claim. Stricter than any plausible value of Meta's undocumented
per-user limit; 131049 stays terminal per person.

**Consequences.** Invariant CR-11 (a pair whose later send was made under the cap, so two sends from before 0113 are not judged; migration 0120 fills the claim from the last day's sends, CPF-04). Migration 0113.

## ADR-148 — A Person's Own Values, Frozen With The Audience (PER-01 .. PER-05)

**Decision.** A body or text-header placeholder takes a constant or a field
of the contact or their active lead (display name; lead name, interest,
status label, budget; one of the workspace's custom fields), each with a
required fallback; never the phone number, never a button's value (a personal
value in a URL leaves Wasla in a link). Values are normalised to one line,
fall back when empty or past `CAMPAIGN_PARAMETER_MAX_CHARS`, and fall back
together when they would carry the body past Meta's 1,024 characters. They are
resolved once, when the audience is written, and stored on the recipient with
the contact they were resolved for (`rendered_parameters`); the send uses
exactly those, and a row resolved for someone else is skipped, never sent.
`POST /campaigns/{id}/preview-messages` renders up to five chosen people's
messages and nothing about anybody else.

**Consequences.** A copy of each person's values per recipient row joins
CMQ-08's retention question. Invariant CR-15. Migration 0114.

## ADR-149 — The Campaigns Page's Features Each Have An Endpoint That Does What The Page Claims (PG-01 .. PG-14)

**Decision.** Search by name (a literal "contains"); a versioned draft edit
(PATCH, If-Match, drafts only - replacing the 405); delete of a draft nobody
was sent; duplicate (composition and audience rules, never the list or
results); an idempotent create (`Idempotency-Key`, one savepoint, a day); the
activity log read from the audit trail through a closed vocabulary with
whitelisted metadata (the worker now audits completion and failure); saved
segments - rules, never people - copied onto a campaign and narrowed, never
widened; a contact picker on a number (keyset, custom plans, the audience's
own opt-out anti-join); a test send to the admin's own contact through the one
send path, never a recipient; replies and opt-outs after a send attributed to
the contact's latest copy within 72 hours at ingestion; a reasons breakdown;
a KPI summary by the same aggregate queries as one campaign's statistics; one
progress request for up to twenty campaigns with an ETag; a CSV export with a
BOM, local times and formula cells neutralised. Polling, not WebSockets: there
is no frontend yet, and a poll every ten seconds is six of the campaign
bucket's thirty a minute.

**Consequences.** `docs/CAMPAIGNS_PAGE_CONTRACT.md` maps every element of the
page to its route. Invariants CR-13, CR-14. Migrations 0115-0118.

## ADR-150 — Campaign Cost Is An Estimate From A Rate Card Platform Staff Entered (COST-01, COST-02)

**Decision.** Meta publishes no price API. Platform staff upload Meta's rate
card (CSV), parsed strictly into exact decimals, stored inactive with a
preview against the active card, then activated. Each card carries its
calling-code map - its own, or Meta's published regions transcribed into a
code constant (+7, undocumented between Russia and Kazakhstan, as the higher
Russia). `GET /campaigns/{id}/cost-estimate` multiplies each market's people
by its marketing rate, every one counted as delivered: an upper bound,
labelled an estimate, with no number at all when no card is active. Wasla does
not charge for messages; Meta bills the business, and the answer says so.

**Consequences.** Free entry point windows are not modelled. Migration 0119.

## ADR-025 (amended 2026-10-17) — A Test Send Stays Inside "Wrote First"

A campaign's test goes only to a contact who already has a conversation with
the campaign's number (PG-09): the admin writes to the business from their own
phone first. Segments and the contact picker narrow the base population; none
widens it.

## ADR-026 (amended 2026-10-17) — Waits Are Timestamps Too

Quiet hours, Meta's daily limit and the per-contact cap make a campaign wait by
setting `next_send_at` / `resumes_at`, never by sleeping (ADR-145, ADR-146,
ADR-147).

## ADR-134 (amended 2026-10-17) — No Lease While Waiting

A waiting campaign gives up its lease: it is not paused, spends no attempt and
re-arms nothing; the next sweep after `resumes_at` claims it like any due
campaign.

## ADR-137 (amended 2026-10-17) — Mappings Beside Constants

A placeholder's value may be a mapping to a person's field with a fallback
(ADR-148); the template's needs are still derived from its stored components,
and the count check runs on the fallbacks.

## ADR-144 (amended 2026-10-17) — A Test Uploads For Itself

A test send reuses the campaign's Meta media id only while it is fresh and
through the campaign's number; otherwise it uploads the file for the test,
before any lock, and never writes the id onto the campaign (PG-09).

## ADR-151 — The Owner's Reminders Are Automatic Follow-up Sequences, Written By The AI Per Conversation (FUS-01 .. FUS-09)

**Context.** One pending follow-up per conversation existed, scheduled only by
the agent's `schedule_follow_up` during a turn - and the agent runs only on an
inbound message, so nothing ever followed a silent customer up twice. The owner
decided on 2026-10-23 to set reminders once, per platform, in minutes and hours.

**Decision.**

1. **Settings** (`follow_up_settings`, one row per workspace, 0122): `enabled`,
   `channel_types`, `steps: [{delay_minutes, guidance}]` (5 .. 1,380 minutes, at
   most `FOLLOW_UP_SEQUENCE_MAX_STEPS` = 5, guidance at most 500 characters and
   never sent as is), `version` for `If-Match`. A table, not tenant columns: a
   list with a version and an editor. **Default ON** - `[whatsapp]`, one step of
   5 minutes - for every workspace that existed (0122) and every workspace
   created since. A workspace with no row runs nothing. Only channel types with a
   working adapter may be chosen: WhatsApp today (`422 channel_type_unavailable`
   for Messenger and Instagram, which are vocabulary only).
2. **A run** (`follow_up_sequence_runs`, 0123; one active per conversation)
   starts in the transaction that stages an AI's or a person's free-form reply
   on an AI-owned, open conversation whose channel is covered, when the customer
   has written since the previous run's anchor and no colleague's one-off is
   waiting. The anchor is that reply. Step 1 is due anchor + steps[0]; step n is
   due step n-1's `sent_at` + steps[n-1], read when step n is scheduled. A new
   reply restarts the run (`sequence_restarted`). A step is a `follow_ups` row
   (`origin = sequence`) through the one dispatch, claim and policy.
3. **The window** (FUS-05): a step is scheduled and sent only while
   `now <= last inbound + the channel policy's window - FOLLOW_UP_WINDOW_MARGIN_SECONDS`
   (1,800). Past it a step is never scheduled (`window_closing`) or is skipped at
   dispatch (`window_closed`). A step is always free-form: no template, no
   message tag (HUMAN_AGENT is for a human).
4. **Stop rules** (FUS-06), each in the transaction that causes it: a customer's
   message, a takeover or assignment to a person, closing, an opt-out on that
   channel, the lead WON or LOST, settings off / platform removed / the waiting
   reminder deleted; at dispatch also a workspace not served and an exhausted
   allowance. **Wasla records no purchase**: `purchased` is the AI's skip reason.
5. **The AI writes each step at dispatch** (FUS-04) from the conversation, the
   step number, the guidance, the time since the customer's last message and
   the channel, as `{action: send | skip, reason, text}` with no tools. The model
   call holds no transaction and no lock: the claim token protects the row, and
   a row a reply, a takeover or a restart touched meanwhile is not found again,
   so the text is discarded. A step is never shortened: over the channel's
   length, a credential shape or a phone number is `guardrail`. One retry after
   60 s, then `ai_unavailable` ends the run. A skip ends the run.
6. **The agent's tool** (FUS-03): `schedule_follow_up` is not offered while the
   conversation's channel is covered, and is refused with readable text if
   called. A person's one-off replaces the waiting step (`replaced_by_person`).
7. **Charging** (FUS-07): a step that called the model is one AI turn
   (ADR-131), sent or skipped; a step cancelled before it costs nothing.
8. **Any hour** (FUS-08): steps are not bound by quiet hours - the customer
   started the conversation inside the window.
9. **What a person sees** (FUS-09): the conversation's `follow_up` state, its
   history (`GET /conversations/{id}/follow-ups`, the text of sent steps only)
   and `DELETE /conversations/{id}/follow-up` (`stopped_by_person`, audited).

**Not documented by the platforms** (recorded): whether many automated messages
inside the window affect quality (bounded by 5 steps and every stop rule); the
exact clock of "24 hours" (the margin); any charge or limit for free-form
messages in the window (none known; steps never touch the ledger).

**Consequences.** Invariants FU-01..FU-05. Template sequences outside the
window are not supported. Messenger and Instagram are refused until an adapter
exists. Migrations 0122, 0123.

## ADR-152 — Follow-ups And A Person's Templates Respect 100 % Of Meta's Limit (FLIM-01 .. FLIM-03)

**Decision.** `Enforcement.DEFER_AT_LIMIT` for `FOLLOW_UP` and `HUMAN`: counted
against the whole portfolio limit (not the campaigns' 80 %). At or over it a
template follow-up waits until the ledger's `resumes_at` (`deferred_reason =
portfolio_limit`, no attempt, `requested_at` kept); a person's manual template
is refused `409 portfolio_limit_reached` with `available_at` and
`available_at_local`. With the limit unknown both are sent - not fail-closed -
the row records `limit_at_send` null, and the manual answer carries the notice
`messaging_limit_unknown`. Free-form messages never write a ledger row (FU-06).

**Consequences.** Closes ADR-146 section 4's open part (LIM-04).

## ADR-153 — Quiet Hours Bind Template Follow-ups, Not Free-form Ones (FQH-01 .. FQH-04)

**Decision.** A template follow-up (the customer's window is closed: the
business is starting the contact again) waits out the workspace's quiet hours,
with the campaigns' minute of lead (`deferred_reason = quiet_hours`, no
attempt). A free-form follow-up - a step or a person's one-off inside the
window - is sent at its time. Editing or disabling quiet hours, or changing the
workspace's zone, releases waiting follow-ups at the next sweep
(`release_follow_up_quiet_waits`, follow-ups only). `requested_at` (0121) is set
when a follow-up is asked for and never moved by a wait or a retry;
`deferrals` keeps every wait in order (at most 20).

**Consequences.** Invariants FU-07, FU-08. Migration 0121.

## ADR-154 — Template Header Files Are A Workspace Library: Per Recipient, Manual And Follow-up (HMT-01 .. HMT-03, HMR-01 .. HMR-03)

**Decision.**

1. **One library, nothing renamed**: `campaign_header_media` holds every
   template header file of a workspace; `/template-header-media` uploads (admin),
   lists (member) and deletes (admin, refused `409 header_media_in_use` while a
   live campaign, a recipient or a waiting follow-up names it). A deleted file
   is purged by the next sweep whatever the retention.
2. **Meta's id per file and connection** (`template_header_uploads`, 0124): a
   person's and a follow-up's templates share one id per (workspace, file,
   connection) while fresh (the 25-day refresh); a campaign's are keyed by
   campaign too. The provider id never leaves the server.
3. **Manual and follow-up templates** take `header_media_id`: raw media header
   parameters are refused `422 header_media_must_be_uploaded` (an API change; no
   client existed), a media header without a file `header_media_required`, the
   wrong kind `header_media_kind_mismatch`, another workspace's file 404.
4. **Per recipient** (0125): `campaigns.header_media_mode = per_recipient` with
   ordered rules `{when: {field, equals}, header_media_id}` on a PER-01 field,
   first match wins, the campaign's file the default; at most
   `CAMPAIGN_HEADER_MEDIA_MAX_FILES` (20) distinct files, all of the workspace and
   the template header's kind. The chosen file is frozen on the recipient at
   materialisation. Uploads happen under the campaign lease, once per (campaign,
   file, connection), at most `CAMPAIGN_HEADER_UPLOADS_PER_MINUTE` per batch; a
   refused file holds its recipients and three refusals skip them
   (`header_media_refused`) while the campaign continues.
5. **Retention** never purges a file a live campaign, any of its recipients or a
   waiting follow-up names.

**Consequences.** Invariants CR-16, CR-17. Migrations 0124, 0125. Mode
`campaign` is unchanged byte for byte.

## ADR-155 — The Inbox Learns Of Changes Through A Server-sent Event Stream Of Hints (RT-01 .. RT-08)

**Decision.**

1. **SSE, not WebSocket**: the inbox needs one-way hints; SSE is plain HTTP
   through the existing proxy, and the browser reconnects with `Last-Event-ID`
   by itself (WHATWG HTML, server-sent events).
2. **A ticket is the credential**, because `EventSource` cannot send a header:
   `POST /events/ticket` (a member, workspace bucket) issues a random, 60-second,
   single-use ticket bound to (person, workspace, token version), stored hashed
   and redeemed with `GETDEL`; never logged (nginx logs the stream's `$uri` only).
3. **Hints, never content**: `message.created` (with `channel_type`),
   `message.status`, `conversation.updated`, `follow_up.updated`,
   `campaign.changed` (per transition) carry ids; the client reads content
   through the REST routes, which authorize as before.
4. **After commit**: ORM collectors stage hints on the session; `after_commit`
   writes them to one Redis stream per workspace (`XADD MAXLEN ~`
   `RT_STREAM_MAXLEN`, trimmed to `RT_STREAM_RETENTION_SECONDS`); a rollback
   publishes nothing; a failed publish never fails the committed write and is
   counted.
5. **One reader and one checker per workspace per process**: one `XREAD BLOCK`
   fans out; one batched check per keep-alive re-validates every stream of the
   workspace (token version, membership, serving, active workspace) and closes
   those that must go with a reason. An open records the newest id before
   subscribing and catches up from it; `Last-Event-ID` replays or answers
   `resync`; a full queue answers `resync`.
6. **Limits and lifetime**: 5 streams a person, 100 a workspace, counted across
   processes in Redis (`429 stream_limit`); exempt from the request timeout and
   per-request buckets; nginx holds the stream an hour unbuffered; the exit
   signal closes every stream (`server_restart`) before uvicorn drains.
7. **Incremental reads and the polling budget**: `GET /conversations?updated_since=`
   with an ETag and `poll_after_seconds`; `messages?after=`; a 304 from
   `/campaigns/progress` costs no campaign-bucket token.

**Consequences.** Invariant RT-I01. Migration 0126 (an index; `updated_at` is
the application's `onupdate`, not a trigger). One process carried 200 streams,
p95 delivery 0.27 s.

## ADR-156 — Times Are Shown In The Workspace's Zone, Stored In UTC, And Wall Times Resolved By The Server (TZ-05 .. TZ-09)

**Decision.** Every campaign-facing time has a `_local` twin, and so do a
follow-up's `due_at` and `requested_at`. Every database connection the
application, its workers, Alembic and its scripts open runs with `TimeZone =
'UTC'` (asyncpg `server_settings`, so no statement runs before it): the usage
day buckets no longer depend on the server's zone. `GET
/workspace/local-time?at=` resolves a wall time with the pinned tzdata (the fold
`ambiguous` with both instants and the first chosen, the gap `nonexistent` with
the first valid instant); the frontend sends the returned `at_local` to the
routes that need an aware time, which are unchanged.

## ADR-157 — The API Runs In A Server That Closes Its Streams On The Exit Signal; Tests Never Depend On The Hour (FRM-03, FRM-04, SD-01 .. SD-07, HB-01 .. HB-06)

**Context.** Uvicorn registers the bound `Server.handle_exit` for SIGINT and
SIGTERM in `capture_signals()` before it imports the application, so the
class-level wrapper `create_app` installed (RT-06) never ran under the
entrypoint: on `docker stop` open streams got no `closed`, the graceful
shutdown waited out its 25 s bound and cut them (FRM-03). Separately, a stage
test swept a campaign on the real clock inside Cairo's default quiet hours and
failed from 22:00 to 09:00 (FRM-04).

**Decision.**

1. **The server, not an import-time patch**: `python -m app.serve` builds the
   same uvicorn `Config` the command line did (proxy headers off, the graceful
   bound, `WEB_CONCURRENCY` / `--workers`, `--reload`) and runs
   `StreamClosingServer`, whose `handle_exit` closes every stream of the
   process (`server_restart`) and then continues uvicorn's own exit. Every
   worker of a multi-process run is that server. Both `api` branches of the
   entrypoint exec it; uvicorn's `UVICORN_*` variables are not read (none is
   set by any shipped configuration).
2. **Visible**: the lifespan logs `events.shutdown_hook active=true|false` -
   whether SIGTERM in this process is handled by that server. Plain `uvicorn
   app.main:app` still serves, logs `active=false`, and cuts streams at the
   bound instead of closing them.
3. **Late streams**: a hub closed for shutdown closes a stream that joins
   afterwards at once.
4. **Exit 0** after a graceful shutdown, PID 1 or not: uvicorn re-raises the
   captured signal once it has stopped, and the launcher answers SIGTERM's
   with a clean exit.
5. **Proof**: `test_events_shutdown_signal` starts the entrypoint in a child
   process and sends it a real SIGTERM / SIGINT (POSIX only, Linux CI);
   `test_events_stream`'s in-process server is the same class.
6. **Hours in tests**: a test that sweeps a worker on the real clock, under the
   `quiet_hours` mark, either pins its clock (`now=`, `SimClock`), places the
   window around the real now (`sequence_harness.build`), or switches quiet
   hours off through `CampaignSettingsService` and asserts it. Outside the mark
   quiet hours never bind (TZ-03).

**Consequences.** No migration, no protocol change; `--timeout-graceful-shutdown
25` stays as the backstop for a transport that never detaches. A stop with
streams open takes about a second instead of ~27 s.

## ADR-022 (amended 2026-10-23) — Follow-up Steps Are Polled Too

A sequence step is a `follow_ups` row and is polled, claimed and dispatched
like any follow-up; its model call runs between two transactions, protected by
the claim token (ADR-151).

## ADR-131 (amended 2026-10-23) — A Follow-up Step Is An AI Turn Without An Agent Turn

A step that called the model is charged one AI turn whose usage event names
`metadata.follow_up_id` instead of an agent turn; the AI invariant that every
charge names an agent turn accepts a step of its own workspace (ADR-151).

## ADR-144 (amended 2026-10-23) — Once Per File

The campaign header upload rule is once per (campaign, file, connection) under
the lease; with one file it is ADR-144 unchanged (ADR-154).

## ADR-145 (amended 2026-10-23) — Quiet Hours Also Bind Template Follow-ups

Quiet hours stay per workspace and bind template follow-ups as well as
campaigns; free-form follow-ups are not bound (ADR-153). Every database session
runs in UTC (ADR-156).

## PD-CRM-1 (amended 2026-10-23) — A Colleague's One-off Still Survives

A takeover cancels an agent's follow-up and ends a sequence run
(`human_took_over`); a colleague's own one-off still survives it, and no run
starts on a conversation while one waits (ADR-151).

## ADR-149 (amended 2026-10-23) — Progress Polls Are Cheap, And A Stream Says When To Poll

A `304` from `GET /campaigns/progress` costs no campaign-bucket token (RT-07);
the inbox event stream (ADR-155) carries `campaign.changed` per transition, and
a page holding it polls after that hint or every 60 s. Counts still come from
the poll.

## ADR-155 (amended 2026-10-24) — The Exit Signal Is Handled By The Server The Entrypoint Runs

Point 6's "the exit signal closes every stream (`server_restart`) before
uvicorn drains" holds only under `python -m app.serve`, which the entrypoint
runs: the hook lives in `StreamClosingServer.handle_exit`, not in a patch
applied while the application is imported (ADR-157, FRM-03).

## ADR-158 — Knowledge Text Is Stored In One Form And Matched In Another (RQ-01, RQ-02, RV-01, RV-23)

**Context.** `RAG_SYSTEM_REVIEW.md` (RV-01) found an Arabic PDF produced by Chromium stored as 104 Arabic presentation-form code points: 0 of 8 words of a normally typed query were in the stored text, 8 of 8 after NFKC. Queries were not normalised either (RV-23), and NFKC does not unify Arabic-Indic digits (`٤٥٠٠`) with ASCII (`4500`).

**Decision.**

1. `app/services/text_normalisation.py`, pure functions. `for_storage`: NFKC, then NUL, zero-width characters, the BOM and bidi controls removed, then the existing whitespace normalisation. `for_matching`: `for_storage` plus tatweel and Arabic diacritics removed, Persian letter forms folded to Arabic, Arabic-Indic and Persian digits mapped to ASCII. `for_lexical`: `for_matching` plus alef, yeh and teh-marbuta folding and casefold, for the lexical channel only.
2. `documents.content` and every replacement are `for_storage` text; `content_hash` is the SHA-256 of it. Passages are embedded, and queries embedded, as `for_matching` text.
3. `EMBEDDING_SCHEMA_VERSION` is not bumped (RQ-02): passages and queries are prepared the same way, so old and new vectors stay comparable while documents are re-indexed.
4. Stored documents are repaired by the operator command `backfill-normalised-content` and `reindex-all`, never by a migration.

**Consequences.** Until the back-fill and re-index run, an old glyph-form document is still found only by glyph-form queries. The Chromium PDF's letters normalise to Persian forms (`U+06CC`, `U+06A9`, `U+06BE`), which matching folds back; storage keeps them.

## ADR-159 — pypdf Stays; Page Furniture Is Removed And Re-ordered Lines Are Flagged, Never Repaired (RQ-03 .. RQ-05, RV-04, RV-22)

**Context.** The review tested one producer. Mixed Arabic and number lines came out re-ordered (RV-04); running headers, footers and page numbers were indexed once per page and pages were joined with a paragraph break (RV-22).

**Decision.**

1. PDFs of the same sources from Chromium, Microsoft Word and WeasyPrint were extracted with pypdf and pdfminer.six. pdfminer.six was better on Arabic order for none of the three producers, so pypdf stays (RQ-03). PyMuPDF is not allowed (AGPL) - a product decision.
2. After extraction, in documents of three pages or more, a line in the first or last two lines of at least 60 % of pages is dropped; bare page numbers are dropped at page edges; a page ending without a sentence terminator is joined to the next with one newline.
3. A line where a digit run is glued to Arabic letters, or an Arabic-Indic number has a leading zero, is recorded as `extraction_warnings` (codes and counts only), shown on `DocumentRead` and counted. The stored text is never re-ordered by guesswork.

**Consequences.** Six questions of the evaluation corpus whose prices two producers' PDFs reverse or drop stay unanswered; their lines are flagged for re-upload. Documents uploaded before originals were kept can be repaired only by uploading them again.

## ADR-160 — Chunks Are Cut At Structure, Never Inside A Word, A Number Or A Line (FX-1.2, RV-05, RV-06, RV-08, RV-09)

**Context.** The chunker cut every 1,000 characters inside numbers and words (`13` | `,795 EGP`), ignored newlines, started overlaps mid-word and glued them with a blank line, measured its minimum after the overlap (a chunk of overlap plus `Page 3`), and orphaned headings; Markdown was plain text.

**Decision.** Boundaries in order of preference: heading, blank line, newline, sentence end (including `؟ ۔ ؛`), whitespace; a cut by length only inside a single token longer than a chunk, and never inside a digit run. Sizes are estimated tokens (250 per chunk, 40 of overlap) so Arabic and English compare. List and table lines are atomic, a question stays with its answer, a heading moves with its section and every chunk stores its `heading_path`. Overlap is whole trailing units or words, joined with one newline. The minimum applies to the piece; a short piece is merged into its neighbour. `chunking.py` stays pure. Not a schema-version change.

**Consequences.** More, smaller chunks for list-heavy documents; existing documents get the new chunks on `reindex-all`. `document_chunks.heading_path` is stored for the contextual prefix of Part 2.

## ADR-161 — A Document Is Replaced Through A Generation Snapshot, Never Duplicated (RQ-06, RV-02)

**Context.** There was no update path. An updated price list uploaded again became a second document, and search returned `7900 EGP` and `7200 EGP` together; re-indexing the old one rebuilt the old text, because the claim always read `documents.content`. "Delete, then upload" leaves a window serving neither and consumes a plan slot twice.

**Decision.**

1. `PUT /knowledge/documents/{id}/content` (and `?replace=true` on upload) extracts, normalises and hashes first, then creates a generation carrying a **snapshot**: content, hash, title, filename, media type, byte size, source, warnings and original key (nullable columns, migration 0128).
2. The claim reads the generation's snapshot when it has one, else `documents.content`; the publish copies the snapshot onto the document in the same transaction as the swap. This amends ADR-106: a generation may now carry its own text.
3. The same hash as the document's own is a metadata update only; another document's hash in the workspace is `409 document_content_exists`. A pending older attempt ends `failed` with code `replaced`; a processing one is fenced by clearing its claim. A replacement reserves no plan slot.
4. A re-index snapshots nothing and keeps rebuilding from the current stored text.

**Consequences.** At every moment exactly one version serves. A failed replacement leaves the previous version serving, visible on `DocumentRead.indexing`. The generation state machine gained only the `replaced` failure code (a text code, no enum change).

## ADR-162 — Documents Have A Stable Source Key, And A Text Is Held Once Per Workspace (RQ-07, RQ-08, RV-07, RV-16)

**Context.** Nothing identified "the same file again", and the same text in a second knowledge base was served twice (`7900, 7900, 7200`), because retrieval reads the whole workspace. A resubmission with a corrected title kept the old title.

**Decision.**

1. `documents.source_key`: explicit, or derived from the filename (NFC, casefold, whitespace collapsed); unique per `(tenant_id, knowledge_base_id, source_key)` where not null (migration 0129, index built concurrently). An existing key answers `409 document_source_exists` with the replace URL, or replaces with `?replace=true`. Existing rows are keyed by `backfill-source-keys` only where unique; collisions are listed, never merged.
2. An upload whose hash another knowledge base of the workspace holds answers `409 document_exists_in_other_knowledge_base`. The lookup is scoped by `tenant_id` only, so it never reveals another workspace's text (G3).
3. Retrieval drops a passage whose `for_matching` text a higher-ranked passage already carries - the safety net for copies stored before the refusal.
4. Resubmitting identical text updates a changed title, filename or media type, audited as `knowledge_document_metadata_updated`.

**Consequences.** A workspace that wants the same policy in two knowledge bases keeps one copy; per-agent knowledge scoping (Part 2) is the way to divide what agents read.

## ADR-163 — An Upload Extracts Before It Locks, And Records Its Real Size (RQ-09, RV-10, RV-17)

**Context.** `DocumentSlotDep` took the workspace's plan advisory lock before the handler, and the request held it - and a pooled connection - across PDF parsing, up to the 20-second extraction limit; a second upload to the same workspace waited past `lock_timeout`, and a burst could exhaust the pool. A PDF's `byte_size` was its base64 length.

**Decision.** Extraction, normalisation and hashing happen before the request takes the plan lock or holds a pooled connection (`release_for_extraction` hands the connection back while parsing). The document slot is reserved inside `submit`, only when a new document will be created. `byte_size` is the decoded file's size.

**Consequences.** Two uploads to one workspace during a slow parse both succeed, and no connection is checked out mid-parse (measured). A slot check now happens after extraction, so an upload at the plan limit spends the parse before it is refused.

*Amended 2026-11-05 (ADR-187, RGM-05):* the duplicate checks run under the workspace's upload lock - the lock the slot is reserved under - in the transaction that inserts. Extraction stays before it.

## ADR-164 — The Last Round Answers; Rounds Are Replayed In Order; Two Searches Per Turn (RQ-10, RV-14, RV-27)

**Context.** The last of three rounds offered every tool and then refused any call for lack of a round to read it, so a model that searched again ended the turn empty - or with "let me check", said alongside a call, sent as the whole reply. Each round's request replayed all preambles first and all tool exchanges after them.

**Decision.**

1. A last round that follows tool rounds is asked with `tool_choice: "none"`, or `allowed_tools` naming only the terminal handoff when granted, plus a closing system instruction. The tools described are unchanged, so the request prefix is.
2. Text that came with a tool call is a preamble: carried forward, never the reply. A turn whose model ignores the instruction ends `empty_response`.
3. Each `ToolResult` records how many turns preceded it; the client replays turn, then that round's calls and outputs, so every round's input begins with the previous round's.
4. `search_knowledge` runs at most twice per turn; a third is refused with a fixed message under the existing `turn_call_limit` reason. The per-response limit of 8 and per-turn limit of 12 for other tools are unchanged.

**Consequences.** One existing test asserted that the preamble was the reply - the finding itself - and now asserts its reversal. The terminal handoff and CRM-02 behaviour are unchanged.

## ADR-165 — New Agents Can Read The Knowledge Base, And Workspaces That Cannot Are Told (RQ-11, RC-7)

**Context.** An agent was created with no tools. A workspace that uploaded documents and activated it was answered from the prompt alone, and nothing said so.

**Decision.** `AgentService.create` grants `search_knowledge` (enabled, audited) unless `AGENT_DEFAULT_KNOWLEDGE_GRANT=false`; every other tool stays opt-in; no migration changes existing agents. `AgentRead.knowledge_unreachable` is true when the workspace has ready documents and its `ACTIVE` default agent holds no enabled `search_knowledge` grant - the same predicate as the `wasla_knowledge_unreachable_workspaces` gauge, the `KnowledgeUnreachable` alert and `rag_triage`.

**Consequences.** The API has no workspace readiness view to carry the flag; it is on every `AgentRead`. Existing agents without the grant are reported, not changed.

## ADR-166 — Listings Page By Cursor; Documents Have Effective Dates; Originals Are Kept (FX-2.4 .. FX-2.7, RQ-23, RQ-24, RV-13)

**Context.** Document listings were capped at 100 with no cursor, so the oldest documents - the old versions an administrator needs to find - were unreachable. Nothing said which of two conflicting sources was current, and the uploaded file was discarded after extraction.

**Decision.**

1. Knowledge bases and documents list by keyset cursor (`X-Next-Cursor`), with title, status and source filters and a cross-knowledge-base document listing; `GET /knowledge/documents/{id}/similar` finds likely older versions; knowledge bases can be renamed and deleted (`?cascade=true` while they hold documents).
2. `documents.valid_from`, `valid_until` and `supersedes_document_id` (same workspace and knowledge base, composite FK added `NOT VALID` then validated; migration 0130). Retrieval excludes a document outside its window; the tool output carries `updated_at` and the section per source, and the tool tells the model to prefer the most recent.
3. Originals of every new upload and replacement are written to the media object store under the workspace's prefix and named by their generation; deleting the document owes them a delete, and the workspace purge erases them.

**Consequences.** Documents uploaded before this have no original and can be re-extracted only by uploading again.

## ADR-167 — Measured Before Tuned: Telemetry, An Evaluation Harness, The pgvector Floor And Paged Operations (FX-1.3, FX-1.8, FX-1.9, FX-1.12, FX-1.13, FX-3.1)

**Context.** Nothing measured retrieval: no distance, no dropped passages, no cached tokens, no per-stage timing, and no labelled questions. Search needs pgvector 0.8 (`hnsw.iterative_scan`) and nothing checked. `reindex-stale-embeddings` re-selected its first batch for ever, and the recovery sweep re-queued its whole backlog every minute.

**Decision.**

1. Retrieval and turn telemetry without tenant or text labels: best distance, passages dropped by reason, context size, cached and reasoning tokens (also on usage rows), per-stage time.
2. A committed synthetic evaluation corpus and a deterministic structural harness on fake embeddings; a real-provider harness that runs only with an explicit credential.
3. A two-workspace isolation test for every new way of reading knowledge, with a mutant per predicate.
4. `db_preflight` and readiness refuse pgvector below 0.8.0, compared as numbers; the development image is pinned to the production digest.
5. `reindex-stale-embeddings` skips documents with an attempt in flight or a failed latest attempt and pages by `(published_at, id)` with `--after`; the sweep stamps `last_enqueued_at` and does not re-queue within the queue's visibility timeout.

**Consequences.** Fake-embedding numbers are structural, not semantic; calibrating the 0.75 threshold and every quality metric is external verification with the real model.

## ADR-168 — The Context Budget Is Counted In Tokens, And The Tool Promises Only What It Delivers (RQ-12, RV-15, RV-19)

**Context.** `max_results` advertised 1 to 10 passages; a 6,000-character context fitted 4 to 7 depending on the script, and packing stopped at the first passage that did not fit, so a small rank-2 passage was dropped behind a large rank-1 one. The model also read document UUIDs and chunk ordinals it had no use for.

**Decision.**

1. The budget is estimated tokens (`estimate_tokens`) over the serialised sources: `MAX_CONTEXT_TOKENS = MAX_TOP_K x PASSAGE_TOKEN_CEILING + 60 = 6 x 540 + 60 = 3,300`. 540 is the measured worst case of one source: the chunker's largest piece (250 + 40 + 10 = 300 estimated tokens), newline-heavy so escaping costs most, with title and section at their 120-character clip in Arabic (521). A unit test holds the bound.
2. `MAX_TOP_K = 6`, published in the tool schema; every advertised count is delivered for English, Arabic and multi-line passages of the largest size.
3. A passage that does not fit is skipped and the next one tried; a single oversized legacy passage is still shortened rather than answering "nothing found".
4. The model reads `source`, `title`, `section`, `updated_at`, `match` (tiers only) and `content`; document ids stay on the server-side passages for citations and the admin preview (IMP-22).

**Consequences.** A search may now hand the model more context than before (typical: ~2,000 estimated tokens for six passages, ceiling 3,300); the per-turn search cap (ADR-164) bounds it.

## ADR-169 — Confidence Tiers Exist, Off Until A Real Distribution Calibrates Them (RQ-13, FX-3.12)

**Decision.** `strong / partial / none` from the best distance, with per-embedding-model cut-offs in `RAG_CONFIDENCE_TIERS`; `RAG_CONFIDENCE_TIERS_ENABLED=false`. Enabled without cut-offs for the current model, tiers stay inert (`RetrievalPolicy.tiers_active`). With tiers on, each source carries `match` and the tool tells the model to answer cautiously on `partial`. `MAX_DISTANCE` stays 0.75; its comment no longer claims "unrelated text sits around 0.8" - that was never measured here.

**Consequences.** Pre-retrieval (ADR-178) depends on tiers and is therefore inert until calibration. Calibration is external verification.

## ADR-170 — Chunks Are Embedded With Their Document And Section (RQ-14, FX-3.2, IMP-05)

**Decision.** The embedding input is `for_matching("{title} › {sections}\n\n{chunk}")`; the stored and displayed chunk is unchanged. A title that says nothing - empty, "untitled", a bare filename like `scan_003.pdf` - is replaced by a meaningful filename stem or left out; a heading the chunk opens with is not repeated in the label. `EMBEDDING_SCHEMA_VERSION` is not bumped: queries are embedded as before, so labelled and unlabelled vectors are searched together while `reindex-all` rebuilds documents one by one.

**Consequences.** Every document needs one rebuild to gain the label; the first deploy's `reindex-all` (Part 1) does it together with the lexical columns.

## ADR-171 — Hybrid Retrieval: One Predicate Builder, RRF, And An Identifier Keep Rule (RQ-15, FX-3.3, RC-4)

**Context.** Embeddings are weak at exact tokens - SKUs, model numbers, Latin brand names inside Arabic - and the search had no other channel.

**Decision.**

1. `document_chunks.search_text` (`for_lexical`) and `search_tsv` (migration 0132, nullable, catalogue-only), written at publish; a GIN index built `CONCURRENTLY` (0133). `search_tsv` is a plain column built from lexemes Python tokenised (`retrieval_ranking.lexical_tokens`): PostgreSQL's `'simple'` parser splits `bk-35` into `bk`/`-35` and `4,500` into `4`/`500` (RR-16), and a stored generated column would rewrite the table on PostgreSQL 16.
2. `DocumentChunkRepository.served_predicates` is the one list of predicates the vector query, the exact-word query and the neighbour lookup apply.
3. Vector top-20 and lexical top-20 per query, fused by Reciprocal Rank Fusion (k = 60).
4. A candidate past the distance cut-off is kept only for an exact hit on an identifier of the query: a whole token holding a digit, or a Latin-script word of 3+ letters inside an Arabic question.
5. `RAG_HYBRID_ENABLED=true`; a workspace may switch it off.

**Consequences.** Chunks published before 0132 are found only by the vector channel until rebuilt (RR-12 counts them). The lexical query adds one indexed statement per query.

## ADR-172 — Repeats Are Dropped, Neighbours Merged, One Document Capped; Re-Rank Is Optional (RQ-16, FX-3.4, FX-3.11)

**Decision.** Always on: an exact repeat is dropped, and a near repeat (80 % of the shorter passage's three-word runs shared) unless it carries a number the kept one lacks; a document's fourth and later passages are moved behind every other document's (deferred, not dropped: a one-document workspace still gets what it asked for); the best `k` chunks are merged where they are neighbours in one generation and one section, with the chunker's overlap removed; the best two passages are joined with their ordinal ± 1 neighbours from the same served generation and section while the context fits. Off by default (`RAG_RERANK_ENABLED`): one small-model call to the provider in use scores the fused candidates under a 1.5 s timeout, falling back to the fused order on a timeout, an error or a malformed answer; metered as `knowledge_rerank`. Hosted or self-hosted re-rankers are a product decision.

**Consequences.** Near repeats are measured on word runs because, as bags of words, two rows of one price table looked like repeats and the structural evaluation lost answers to it; the number rule keeps sibling documents that differ only in a price.

## ADR-173 — The Query Contract: Standalone, With An Optional Query In The Documents' Language (RQ-17, FX-3.5, RC-5)

**Decision.** The `query` parameter asks for a short standalone query - references resolved from the conversation, the product named, no greetings - in the customer's language; optional `alternate_query` in the language the documents are written in. Both are embedded in one batched request and searched by both channels; all lists are fused by RRF. Only whether an alternate query was sent is logged, never either query.

**Consequences.** The model's translation quality and its adherence to the contract are measured only against the real provider (external verification).

## ADR-174 — An Agent's Knowledge Scope (RQ-18, FX-3.6, RC-6)

**Decision.** `agent_tools.config` for `search_knowledge` accepts `{"knowledge_base_ids": [...]}`, validated against the workspace when the grant is saved; an empty list, an unknown id and another workspace's id are refused with one 422 wording. Every other tool's config is still refused (TOOL-14). The scope reaches the repository through `ToolContext` as an `IN` predicate in `served_predicates`; a value written by hand that is not a list scopes to nothing.

**Consequences.** Only the workspace's `ACTIVE` default agent answers customers today; the scope matters for every turn once routing exists (a separate stage).

## ADR-175 — An Admin Search Preview (FX-3.9, RV-21, IMP-26)

**Decision.** `POST /knowledge/search`, administrators only, runs the answering agent's search - the workspace's switches, the agent's scope, the same budget - and returns passages with distance, channels and chunk ordinals, every candidate with its outcome, per-channel counts, drops per reason, the re-rank outcome, the tier, a duplicate-title warning and the exact model-facing JSON. Metered like a search; under the workspace rate limit like every workspace route.

## ADR-176 — A Workspace's Knowledge Switches (G9)

**Decision.** `tenants.knowledge_settings` (JSONB, nullable; migration 0134) holds a workspace's overrides of `hybrid`, `rerank`, `confidence_tiers`, `number_grounding`, `pre_retrieval` and `parallel_sentiment`, written by `PATCH /knowledge/settings` (administrators, audited `knowledge_settings_updated`); `null` returns a switch to the deployment default. Cut-offs and the re-rank model remain deployment settings. The worker resolves the switches once per turn.

## ADR-177 — Numbers In A Reply Are Checked Against What The Turn Retrieved (RQ-19, FX-3.13, IMP-14)

**Decision.** `RAG_NUMBER_GROUNDING = off | observe | correct | strict`, default `observe`. Currency amounts and percentages in the composed reply, after digit folding, must equal a number in this turn's retrieved passages, the customer's messages or the agent's instructions - or be a sum, difference or product of grounded numbers (to a fixed point, so a total built on a derived figure is grounded). `observe` counts; `correct` runs one corrective round with `tool_choice: "none"` and sends the correction if it is grounded; `strict`, or a correction still ungrounded, withholds the reply - the worker sends the fallback line and hands over with `AI_UNGROUNDED_NUMBER`. The agent's instructions are a third source, a deviation from RQ-19 recorded here: without it every fee a business writes into its prompt is a false positive.

**Consequences.** A withheld turn ends `empty_response` (no new turn-outcome label, which would be a native-enum migration); the handoff reason distinguishes it.

## ADR-178 — Pre-Retrieval And Sentiment In Parallel, Both Off (RQ-20, FX-3.14, FX-3.15) — amends ADR-024

**Decision.**

1. Pre-retrieval (`RAG_PRERETRIEVAL_ENABLED=false`): for an agent granted `search_knowledge`, a message that is not a greeting, a word or two, or only a file is searched before round one through the executor - a `tool_executions` row (round 1, ordinal 0) with every gate - and injected as the tool's call-and-output pair only for a `strong` or `partial` match. With tiers off it does nothing, not even the search. A weak result does not count against the per-turn search cap.
2. Sentiment in parallel (`RAG_PARALLEL_SENTIMENT_ENABLED=false`): `SentimentService.assess` is split into `prepare` (reads), `classify` (HTTP only) and `apply` (writes, escalation, metering). In parallel mode round one's call and `classify` run together inside the released session; `apply` runs after both return; an escalation discards round one's reply and runs none of its tool calls, a takeover meanwhile ends the turn `suppressed_human` (CRM-02). The tokens are metered; the escalated turn is not charged as composed, as in serial mode.

**Consequences.** ADR-024's ordering ("before any reply is composed") holds by default. With the flag on, a reply may be composed before the classification but is never sent and no tool runs before it - the property ADR-024 exists for.

## ADR-179 — Catalogues And Office Files Are Knowledge, Parsed In The Sandbox, One Row Per Passage (RQ-21, FX-3.17, IMP-07)

**Decision.** `document_source` gains `csv`, `xlsx`, `docx` and `html` (migration 0135). XLSX, DOCX and HTML are parsed in `office_extract_child`, the same secret-free, resource-limited, killable child process the PDFs use (RAG-02, RAG-08); openpyxl (read-only, MIT) and python-docx (MIT) are pinned. Before any parser reads XML the child checks the archive - entries (1,000), inflated bytes (30 MB), per-part compression ratio (200) - and refuses any `DOCTYPE` or `ENTITY`. CSV is parsed in-process with the standard library (UTF-16 without a BOM recognised). A catalogue (CSV, XLSX) is chunked a row at a time as `Column: value; …` with the header in every row and the sheet as breadcrumb, up to 1,000 rows (the chunk limit), 50 columns, cells of 2,000 characters, 20 sheets. A formula is stored as its text; it is never evaluated and its cached value is never read. A question with its answer is one passage in every format. Every limit lives in `knowledge_limits.py`; past one, `422 document_limit_exceeded`, never truncated; bytes that are not the declared format, `422 document_format_mismatch`.

**Consequences.** A 5,000-row catalogue is refused with the limit in the message and uploaded as five files; raising the row limit is a plan-pricing decision (deferred). OCR for scanned PDFs stays a deferred product decision. Every new format takes the same generation, dedupe, `source_key` and replacement path as text and PDF, and its original is kept in the object store. RR-14 counts a catalogue chunk holding more than one row.

## ADR-180 — Multipart Upload Beside The Base64 Routes (RQ-22, FX-4.5)

**Decision.** `POST /knowledge/bases/{id}/documents/upload` and `PUT /knowledge/documents/{id}/content/upload` take the file as multipart, read it in bounded chunks, and run the same pipeline, limits and answers as the JSON routes. The format comes from the form, else the extension. A file larger than any document may be is `413 document_too_large`. The base64 JSON routes are unchanged.

## ADR-181 — The Embedding Model Changes Through Shadow Generations, Per Workspace (RQ-25, FX-4.1, RV-11) — amends ADR-107

**Context.** ADR-107 made an embedding's space part of its identity, so a changed `OPENAI_EMBEDDING_MODEL` excludes every old vector - correctly, and at the cost of every document being invisible until re-indexed (RV-11).

**Decision.**

1. A workspace has a query space (`workspace_embedding_spaces`, migration 0136): the configured space until it flips. A search embeds its query, and serves only active generations, in that space.
2. `OPENAI_EMBEDDING_MODEL_NEXT` names a switch's target. `embedding-switch start` records it per workspace; `build` - the throttled background re-index: `--rate` per minute, one document per workspace per turn, resumable from the database - queues shadow generations: state `shadow`, published beside the active one and never served. `active` and both partial unique indexes keep their meaning.
3. `flip` per workspace only at 100 % coverage (every ready document has a shadow of its current text). A permanently failed shadow blocks the flip and is listed; `--retry-blocked` rebuilds it. The flip supersedes each active generation by its shadow and moves the query space in one transaction; `retire` deletes the old space's chunks.
4. A generation embedded in a space its workspace has left is put back and its attempt refunded, never published where no search looks. A replacement mid-switch retires the stale shadow.

**Consequences.** No search is empty for a document that exists at any step (rehearsed: 64 documents, 2 workspaces, 8 steps, 0 empty searches, 0 of 98 during the drains). Changing `OPENAI_EMBEDDING_MODEL` directly is still the outage RV-11 described; RR-09 and `KnowledgeStaleEmbeddings` say so. The setting is changed only after every workspace has flipped, and `_NEXT` is then unset.

## ADR-182 — A Query-Embedding Cache, Never A Result Cache (RQ-26, FX-4.6, IMP-19)

**Decision.** The agent tool's query vectors are kept in Redis for 24 h under `wasla:rag:qemb:{tenant}:{space}:{sha256(for_matching(query))}` (`RAG_QUERY_EMBEDDING_CACHE`, default true). Vectors only: which passages a search returns is decided by the database every time, so a deleted, replaced or flipped document cannot be served from the cache. The workspace and the space are in the key, so two workspaces never share an entry and a flipped workspace misses into its new model; the query text is not stored. A Redis failure is a miss. A hit meters the search but no embedding request.

**Consequences.** Twenty identical questions cost one embedding request instead of twenty. A result cache needs a per-workspace knowledge version and is deferred as a later product.

## ADR-183 — A Knowledge-Gap Report, Off Until The Privacy Audit (RQ-27, FX-4.10, IMP-25)

**Decision.** With `RAG_GAP_REPORT_ENABLED` (default false), an empty search the agent's tool ran is recorded in `knowledge_search_gaps` (migration 0138): the query the model wrote (`for_storage`, 500 characters), its script (`ar`, `en`, `mixed`, `other`), the best distance and the time. The customer's message is never stored, so pre-retrieval, which searches with it, records nothing. Rows are tenant-keyed, deleted after `RAG_GAP_RETENTION_DAYS` (30) by the recovery sweep whether or not the report is on now, erased by the workspace purge, and read only through `GET /knowledge/gaps` by the workspace's administrators (`404` while off). RR-13 counts rows past the retention.

**Consequences.** Switching it on is carried to the Privacy audit (#18).

## ADR-184 — Concurrent Embedding Batches Under One Renewal; Autovacuum Sized For A Re-Index (FX-4.8, FX-4.2, FX-4.7)

**Decision.**

1. `prepare()` sends up to `RAG_EMBEDDING_CONCURRENCY` (default 3, at most 4) batches as one wave, after one claim renewal in its own short unit of work. No transaction, lock or pooled connection is held across the provider (ADR-080). Every batch that answered is metered even when another of its wave failed; vectors keep their chunks' order. A suspended workspace stops at the next wave.
2. A generation's chunks are written in one multi-row INSERT at publish.
3. Migration 0137: `document_chunks` is autovacuumed and auto-analysed after 2 % of it changes (floor 1,000 rows), vacuumed after 5 % is newly inserted, and the `tenant_id` statistics target is 1,000, so a mass re-index's dead tuples leave the HNSW graph sooner.
4. Neighbour expansion asks for every passage's neighbours in one query. `plan_cache_mode` and `hnsw.iterative_scan` stay `SET LOCAL` per search in one round trip (ADR-079): set per role or per pool they would change for every other subsystem on the same role. `ef_search` is not tuned: that needs the real-provider evaluation.

**Consequences.** Extraction stays in the request: moving it to the worker changes the API contract and is deferred.

## ADR-185 — Row-Level Security On The Knowledge Tables Is Deferred, With Its Design (RQ-28, FX-4.9, IMP-24)

**Context.** P-R34: in production the application connects as a role that owns nothing and has `NOBYPASSRLS` (`scripts/provision_runtime_db_role.py`, which also refuses a runtime role that is a member of any other role). In compose and CI the application connects as the owner, and an owner bypasses its own tables' policies unless they are `FORCE`d. P-R33: as the runtime role, a query without a tenant predicate returns every workspace's chunks (302 rows of 2 workspaces). In a rolled-back transaction with a policy `USING (tenant_id = current_setting('app.tenant_id', true)::uuid)` the same role reads 0 rows without the setting and 151 rows (one workspace) with it - and the cross-tenant reads the system depends on read 0 as well.

**Blocker.** The indexing sweep and the recovery worker (`IndexingSweep.claim_due`, `list_stale`), the knowledge gauges in `metrics_service`, the embedding switch (`switching_workspaces`, `build`), the gap retention pass, the workspace purge, platform-staff views, `rag_triage` and `rag_invariants` read across workspaces on the same runtime role, in the API and worker processes. Under the policy each would silently see nothing: documents never claimed, gauges at zero, a purge that deletes nothing. Running them under a `BYPASSRLS` role needs a second privileged login credential and a second engine in the API and the worker - a change to the database role model the provisioning script exists to prevent. RQ-28's third condition does not hold: the stop condition.

**Design, for the stage that changes the role model.**

1. A `wasla_maintenance` login role, `BYPASSRLS`, owning nothing, used only by a second engine (`MAINTENANCE_DATABASE_URL`) that the sweeps, gauges, purge, switch and platform views take explicitly; provisioned beside the runtime role.
2. `ENABLE` and `FORCE ROW LEVEL SECURITY` on `knowledge_bases`, `documents`, `document_index_generations`, `document_chunks`, `knowledge_search_gaps` and `workspace_embedding_spaces`, with the policy above; a missing setting matches nothing.
3. A SQLAlchemy `after_begin` listener runs `set_config('app.tenant_id', session.info['tenant_id'], true)` for every transaction of a session bound to a workspace - including the one that resumes after `released()` commits; a tenant-scoped repository asserts the binding.
4. P-R33 re-run as the runtime role returns 0 rows; M-R64 drops the policy on `document_chunks` and must fail it.

**Consequences.** Tenant isolation stays enforced by the repository predicates (ADR-008), the triple predicate on every knowledge query, the composite foreign keys and the isolation gate. FX-4.9 is DEFERRED and M-R64 is not applicable.

## ADR-186 — Partitioning `document_chunks` Waits For A Measured Trigger (FX-4.3, RV-25)

**Decision.** `document_chunks` is not partitioned. Revisit when one workspace holds more than 250,000 chunks, when search p95 for the largest workspace exceeds 300 ms with the HNSW path chosen, or when the table passes 20 million rows. The Part 3 drill corpus numbers are in `RAG_REMEDIATION_PART3_SCALE.md` §8.

## ADR-187 — An Upload Decides Under The Workspace's Lock; CI Installs The Lock; The Switch Names Every Process (RGM-05, RGM-14, RGM-07, RGM-10)

**Context.** Since ADR-163 the plan's document slot is reserved inside `KnowledgeService.submit`, and only for a new document. The duplicate checks - the same text in this knowledge base, the same source key, the same text in another knowledge base of the workspace - ran before that lock. Two uploads of one text at the same moment both passed them: in one knowledge base the second insert met the unique key and answered `500` (its cleanup wrote into the failed transaction); in two knowledge bases both were stored and the text was served twice. Separately, a refused upload's original stayed in the media store for ever, because its purge row was written in the transaction the refusal rolled back. CI installed `pip install -e ".[dev]"`, which resolved 32 of the 58 locked packages to newer versions than the image ships. The embedding-switch runbook gave the next model to the worker only.

**Decision.**

1. `_record` takes the workspace's upload lock - `hold_limit_lock(tenant, KNOWLEDGE_DOCUMENTS)`, the transaction-scoped advisory lock `reserve_slot` takes - before any duplicate check, and holds it to the commit. The checks under it decide; a workspace-wide lock because one check is workspace-wide. Two workspaces never share it.
2. Extraction, normalisation, hashing and the original's write stay before the lock (ADR-163): only the checks, the slot and the inserts run under it.
3. The insert runs in a savepoint. Should it still meet a unique key, the checks run again and the request gets the repeat's answer - never a `5xx`.
4. On every exception path of `submit` and `replace_content` the request's original is deleted from the store directly; nothing can refer to a key generated for a request whose transaction is rolled back.
5. Every CI job that installs Python packages installs `requirements.lock` and `requirements-build.lock` by hash first, then the project with its dev extras, and `scripts/check_installed_lock.py` plus `pip check` fail the job on any pinned package at another version.
   *Amended by ADR-202 (FEB-43):* the dev tools are a third hashed lock, `requirements-dev.lock`, installed with the other two by hash; the project follows with `--no-deps`, and the drift guard checks all three locks.
6. `docs/RUNBOOK.md` "Changing the embedding model" sets `OPENAI_EMBEDDING_MODEL_NEXT` on the API (the admin search preview), the indexing worker and the agent worker before `start`, and confirms it on each.

**Consequences.** Two concurrent uploads end as two sequential ones: one document, and the other request answered exactly as a second upload a minute later would be (`202` `created: false`, or `409 document_exists_in_other_knowledge_base`) - proved by tests that hold the lock themselves until every request is queued on it, so they fail every time the checks run first. The lock is held for milliseconds, never for a parse. Replacement still asks the plan for nothing (ADR-161). A pinned package can no longer drift under CI unnoticed. `docker-compose.prod.yml` now passes `OPENAI_EMBEDDING_MODEL_NEXT` and every `RAG_*` setting to `api` and `worker` with their `Settings` defaults (RGM-12: it passed none of them, so the first deploy's `RAG_HYBRID_ENABLED=false` and the switch's target never reached a container), and `test_deployment_configuration.py` maps both prefixes, so a new knowledge setting cannot be left out again.

**Amends** ADR-163: the slot is still reserved only for a new document, but the duplicate checks now run under the lock it is reserved under.

## ADR-188 — Index Jobs After The Commit; The Re-ordered-Line Signal; The Scan Audits What Ships; The 2026-11 Advisories; Stable Ties (RGM-16, RGM-13, RGM-21, RGM-17, RGM-25, RGM-22)

**Status.** Accepted, 2026-11-06.

**Context.** The RAG merge re-run (RAG_REMEDIATION_MERGE_RERUN.md) deferred four items and the owner found a fifth:
the knowledge service published indexing jobs inside the request's transaction (RGM-16); pypdf 6.21 still extracts the
Chromium fixture's price line in visual order but no longer trips the re-ordered-line warning (RGM-13); `security.yml`
installed and audited whatever pip resolved on the day, not the lock (RGM-21); pip-audit reported 24 advisories in five
locked packages; and RRF ties were ordered by a per-ingest random chunk id (RGM-17).

**Decision.**

1. *After-commit publish (EQ-01..EQ-08).* `app/db/after_commit.py`: `defer(session, action)` parks an action on the
   session; the session's `after_commit` event releases it only for the outermost transaction (a savepoint's release is
   not a commit, its rollback drops nothing deferred before it), `after_rollback` drops it, and the code that committed
   runs it — `CommittingRoute` for a request, `Database.session` for a worker or command. `KnowledgeService._enqueue`
   defers; every knowledge path publishes through it. A publish failing after the commit is logged and swallowed and the
   request answers as before. No new sweep: `IngestionRecoveryWorker` already re-publishes a pending generation never
   queued once its five-minute grace has passed, never one with a live lease or one it queued within the visibility
   timeout (EQ-02). Rejected: a transactional outbox (a migration, and the sweep already gives the no-lost-job
   guarantee); a sleep or a raised retry delay; a worker that waits for the generation to appear.
2. *The re-ordered-line signal (PD-01..PD-06).* `digits_glued_to_arabic` fires on a digit touching an Arabic letter
   directly **or through a full stop**: a visual-order text layer moves the line's final full stop to the junction of the
   reversed runs, whatever spacing the extractor puts on the number's other side. A colon is not part of the signal.
   Proved on the PDF corpus as each pypdf version extracts it (tests/fixtures/rag/pdf/extracted_lines.json): exactly
   the visual-order lines are flagged. Same warning, same consequences. Rejected: version-aware tests; pinning pypdf.
3. *The scan installs and audits what ships (SY-01..SY-07).* Both installing jobs of `security.yml` install the locks by
   hash, then `-e ".[dev]"`, and run the drift guard and `pip check`; the dependency job prints the audited versions,
   audits the locks with `-r … --no-deps --disable-pip` and then the installed environment (the dev tools), with
   pip-audit 2.10.1 in its own venv. A finding still fails the job; an ignore is allowed only for an advisory with no
   fixed release, with its record. Triggers, permissions and the secret and container scans are unchanged.
4. *The 2026-11 advisories (DH-01..DH-10).* One family per commit, regenerated with the lock's own command (`uv pip
   compile … --generate-hashes`, uv 0.12.10) and `--upgrade-package` only: certifi 2026.10.23, dnspython 2.9.0,
   pyjwt 2.15.1, opentelemetry 1.45.1 / semantic conventions 0.66b1 (the resolver adds
   `opentelemetry-exporter-http-transport` and `opentelemetry-exporter-otlp-common` 0.66b1, which the exporter now
   requires), pypdf 6.21.4. No other pin moved; `requirements-build.lock` unchanged. pypdf 6.21.4 was nine days old,
   below the 14-day rule, and is the only release fixing all 18 pypdf advisories: taken on the owner's decision.
   pip-audit on both locks: 0.
5. *Stable ties (RK-01..RK-04).* `stable_key` (chunk text, title, section, ordinal, then id) breaks RRF ties, and
   `by_distance` re-orders each vector list by (distance, `stable_key`) after the fetch, because the query orders by
   distance alone (what the HNSW index serves) and equidistant rows arrived in scan order (RGM-25, exposed by pypdf
   6.21.4: two Arabic fixtures now hold passages identical after normalisation). Only exact ties move.

6. *Tests that measured the machine (PL, TB, DT).* RGM-02 compares the publish date with the document's own stamp;
   RGM-19 writes its own backlog and takes `ANALYZE` before reading the plan. RGM-18's amplifying-PDF tests are left
   unchanged (TB-04): under load on Windows the one long gap is the extraction child being spawned on the loop, which a
   calibrated bound would hide, and on Linux the original 1.0 s bound holds under the same load (RGM-26, a
   recommendation). FRM-07's bounds and RGM-18's `[word]` case did not fail at 12 or 36 load processes and are left for
   audit #24; CPM-06 was already closed by RT-08.

**Consequences.** No worker chases a generation that is not committed, and a failed upload leaves no job. The weekly
scan reports what the image ships. **RGM-22:** pypdf 6.21.4 extracts some Arabic PDFs differently, the content hash is
over the extracted text and re-indexing reuses the stored text, so an Arabic PDF stored before the bump is not matched
as a repeat by an identical re-upload after it (`409 document_source_exists` under the same filename, a second document
under another) — an operator action before the first real deploy (docs/DEPLOYMENT.md). The scan stays red for two
reasons this decision does not address: black 26.5.1 in the dev extras (RGM-23) and the secret scan's findings in test
fixtures (RGM-24).

**Amends** ADR-187 (2026-11-06): CL-03's "security.yml unchanged" is superseded — the scan now installs from the lock
as CI does. The dependency-hygiene deferral of RR-38 (RAG_REMEDIATION_PART3_SCALE.md) is closed by item 4.


## ADR-189 — The Frontend Is Hosted On Cloudflare; The Browser Session Is S-2 (FEQ-01, FEQ-03; HD-01, HD-02)

**Status.** Accepted, 2026-11-07 (the owner's answers to FEQ-01 and FEQ-03 of FRONTEND_PLAN.md).

**Context.** FRONTEND_PLAN.md (2026-11-07) left two questions to the owner before FE-1: where the three browser
applications are hosted (FEQ-01, its section 26) and how the customer app and the console hold a session (FEQ-03, its
section 8). It recommended Cloudflare and the hybrid design S-2, with evidence from the running backend: login, refresh
and Google callbacks are the only calls that need a server-side hop; a concurrent refresh with one token signs the
account out everywhere (`token_version`); the Google binding cookie lives on the API host.

**Decision.**

1. *Hosting (HD-01).* The marketing site (Astro) on Cloudflare Workers static assets (Pages also works for a static
   site); the customer app and the console (Next.js) on Cloudflare Workers with the OpenNext adapter
   (`@opennextjs/cloudflare`). The fallback is self-hosted Node behind the existing nginx, if FE-1's spike (EXT-FE-02)
   fails or OpenNext lags a Next.js security release by more than a week; vinext is re-evaluated when it leaves beta.
   The event stream and every data call go from the browser to the API origin directly, never through a Worker.
2. *Session (HD-02).* S-2 for the customer app and the console: the access token in page memory only; the refresh token
   in `__Host-wasla_rt` (console: `__Host-wasla_crt`) - Secure, HttpOnly, `SameSite=Strict`, `Path=/`, on the app's own
   origin, readable only by the `/session/*` route handlers; one refresh per browser under the Web Lock
   `wasla-refresh`, at 80 % of `expires_in` or on a 401, always sending the current `workspace_slug`, the new access
   token shared with `BroadcastChannel`; the `/session/*` routes POST only, with an exact `Origin` check,
   `X-Wasla-Session: 1` and `Sec-Fetch-Site: same-origin`. The console has the same shape on its own origin and cookie,
   behind FEQ-05's access gate (still open).
3. *The backend's half* is FEB-01 alone (ADR-190): the route handlers reach the API from Cloudflare's addresses, the
   shared-address case FEB-01 fixes. **FEB-14** (a refresh-reuse grace) is not taken: S-2 does not depend on it and it
   weakens replay detection; it stays with the owner and audit 23.

**Rejected.** S-1 (a backend-for-frontend holding both tokens): every route cookie-authenticated, so CSRF defence on all
of them, a cross-isolate lock (a Durable Object) for the refresh race, and FEB-01 on every route. S-3 (tokens in
`localStorage`): a fourteen-day credential readable by any script. Vercel: viable, but more lock-in on Next features for
no gain the plan could name. Self-hosted Node as the primary: the most operations for one person, and the Next.js
self-hosting advisories apply directly.

**Consequences.** Nothing is created on Cloudflare by this decision. `CORS_ORIGINS` is unchanged until the domains are
decided (FEQ-04). FE-2 builds the route handlers, the cookie, the lock and the broadcast; the backend's session
behaviour does not change (docs/AUTH.md).

## ADR-190 — The Browser's Address, Signed By The Frontend Tier (FEB-01; FW-01..FW-10)

**Status.** Accepted, 2026-11-07.

**Context.** Authentication, Google sign-in and the public reference data are rate limited per client address
(ADR-032, ADR-060), and `client_identity` believes a forwarding header only from a proxy in `TRUSTED_PROXY_IPS`. Under
S-2 (ADR-189) every sign-in reaches the API from the frontend tier, so every person would share the tier's ten-a-minute
bucket - reproduced at 9c7b4e4: twelve sign-ins through one peer, each naming a different browser, answered 401 ten
times and then 429. Trusting a header from the tier's addresses would let any browser - and anybody - choose its bucket.

**Decision.**

1. *Three headers, one canonical string (FW-01).* `X-Wasla-Client-IP`, `X-Wasla-Forward-Ts` (integer Unix seconds) and
   `X-Wasla-Forward-Sig`, lowercase hex `HMAC-SHA256(SESSION_FORWARD_SECRET, "v1\n" + ts + "\n" + ip + "\n" + METHOD +
   "\n" + path)`; `path` is `request.url.path` (percent-decoded, no query). Method and path bind a signature to one
   route; `v1` lets a later format coexist.
2. *Where (FW-02).* `client_identity` computes today's identity exactly as before, then returns the signed address only
   for a valid forward. One verifier (`app/core/client_ip_forward.py`), a pure function of headers, method, path,
   clock and secret. Its two callers are the client-address buckets; the only other reader of the peer address in
   `app/` is the HSTS decision (`SecurityHeadersMiddleware`), which is not an identity and is unchanged.
3. *Off by default (FW-03).* `SESSION_FORWARD_SECRET` is an optional `SecretStr`; blank is unset; unset means the
   headers are ignored on every request. When set outside `test` it must be at least 32 bytes, the `JWT_SECRET` rule.
4. *Sixty seconds, no nonce store (FW-04).* A replay inside the window asserts the same address on the same route.
5. *What an address is (FW-05).* One IPv4 or IPv6 literal, no port, brackets or zone id, at most 45 characters; an
   IPv4-mapped address counts as its IPv4 form; a repeated or listed header is malformed; the signature is checked over
   the raw value, the address normalised only after it passes. Private and loopback addresses are not refused: the
   signature, not the value, is what is trusted.
6. *Silent (FW-06).* Absent, unsigned, wrongly signed, stale, other-route or malformed: the request continues with
   today's identity, never a 4xx or 5xx. `wasla_client_ip_forward_total{result}` (closed domain, held equal to
   `ForwardResult` by a test; `absent` counted only with the secret set) and a warning at most once a minute per
   result - never the address, signature, timestamp or secret.
7. *Constant time (FW-07)*; a value that is not 64 hex characters is refused before any HMAC.
8. *Only the identity (FW-08)*: no bucket's numbers, the per-account login bucket, `TRUSTED_PROXY_IPS`, CORS or any
   response changes. The forward never authenticates anything.
9. *Wiring (FW-09)*: the `api` service of `docker-compose.prod.yml`, `FEATURE_SETTINGS`, `.env.example`. The worker
   serves no HTTP.
10. *The tier's half (FW-10)* is specified in docs/SECURITY.md with test vectors in
    `frontend/packages/api-client/fixtures/forward-signature.v1.json`; FE-2 signs `CF-Connecting-IP`.

**Rejected.** Signing the body (it buys nothing for an address claim and couples the signer to a serialiser); a static
shared token (one leaked log line would choose any bucket forever); trusting `X-Forwarded-For` from Cloudflare's
published ranges (that trusts every Worker of every Cloudflare customer); a second, "previous" secret for rotation in
this stage (a recommendation for audit 22 - today a rotation sets both sides together and a few seconds of forwards fall
back to the tier's bucket).

**Consequences.** Twelve people through one tier address are counted as themselves; one browser still meets its own
bucket at the eleventh attempt; an unsigned claim behaves exactly as at 9c7b4e4. Proven by
`tests/unit/test_client_ip_forward.py`, `tests/integration/test_client_ip_forward_endpoints.py` (whose shared-bucket test
failed at 9c7b4e4 in 3 of 3 runs) and four mutants (removing the signature check, the freshness check, the path from
the string, or the off switch) each killed.

## ADR-191 — OpenAPI As A Build Artefact With The Real Error Envelope; An E2E Stack For The Frontend (FEB-02, OA-01..OA-09, E2E-01..E2E-10)

**Status.** Accepted, 2026-11-07.

**Context.** Production serves no OpenAPI document (`DOCS_ENABLED` is refused outside local and test), so the
frontend's generated client needs a file. The document FastAPI generates declared 422 as its own `HTTPValidationError`
(`{"detail": [...]}`) on 223 of 257 operations, while every handler answers `{"error": {...}}`, and left 401, 403, 404,
409 and 429 mostly undeclared - a generated client would type every error wrong. And the frontend plan could walk its
journeys only with a hand launcher, the worker stopped to read mail, no AI turn and no Paymob or Google.

**Decision.**

1. *Export (OA-01).* `python -m scripts.export_openapi` builds the application with `create_app` in-process, from
   settings that ignore the environment, and writes `frontend/packages/api-client/openapi.json` and `event-types.json`
   sorted, indented, UTF-8 and LF; `--check` writes nothing and fails stale. No server, database, Redis, network or
   secret. The operations equal the production route walk (258) less `/metrics`, which excludes itself.
2. *Freshness (OA-02).* `tests/unit/test_openapi_export.py`, collected by ci.yml's tests job as it is, fails when the
   committed files differ from the export: a route change that forgets to regenerate fails the backend's CI.
3. *The envelope as models (OA-03)* in `app/schemas/errors.py`, from the handlers as they are; the handlers are not
   changed.
4. *One post-processor (OA-04)* on `app.openapi()` (`app/api/openapi.py`): an existing 422 references
   `ValidationErrorEnvelope`, every other declared 4xx/5xx `ErrorEnvelope`, every operation gains `default` ->
   `ErrorEnvelope`, and FastAPI's two error components leave once unreferenced. Router-by-router `responses=` was
   rejected: 34 routers, and a new one would forget.
5. *Proved against real bodies (OA-05)* - 400, 401 (twice), 403 (twice), 404 (twice), 405, 409, 413, 422 (three), 429 -
   validated against the exported file's schemas, strictly (closed objects), by a JSON Schema subset checker in
   `tests/json_schema_subset.py` because `jsonschema` is not a dependency and the locks do not change.
6. *The stream's vocabulary (OA-06)* beside the document: event types from `EVENT_TYPES`, close reasons from the closed
   label domain of `wasla_events_stream_closed_total` (the only closed list of them), and the two control frames.
7. *Nothing else changes (OA-07, OA-08)*: operationIds, `info.version`, paths, parameters, request bodies and 2xx
   responses are byte-for-byte what FastAPI generated; the diff from 9c7b4e4's document is the error responses and six
   components in, two out.
8. *The e2e stack (E2E-01..E2E-10).* `docker-compose.e2e.yml` and `tests/e2e_stack/`: the real API and worker through a
   launcher that installs, in-process only, a socket wall, a reroute of every `GuardedTransport` request to a fakes
   service, the browser-facing Google and Paymob URLs on the fakes' published port, the repository's
   `FakeOwnershipVerifier`, and an email provider that also writes the mailbox at send time. The fakes reuse the
   suites' doubles (fake embeddings, the Responses harness's bodies, the Paymob order pairing) and add a scripted agent,
   a Paymob checkout page that sends the signed callback, and a Google token endpoint with real RS256 tokens. Every
   published port is on 127.0.0.1; every secret is a public test value; it is never deployed. `seed.py` creates the
   staff account; `smoke.py` walks J1-J10.

**Consequences.** FE-1 generates its client from a file that is the truth about errors, and cannot drift from the
backend. Two deviations are recorded in FE0_BACKEND_PREREQUISITES.md: the e2e stack sets a public dummy
`OPENAI_API_KEY` (the worker refuses to run an agent or embed without one; every request it makes is rerouted), and the
fakes' port is published because a browser must open the fake Google and Paymob pages. Left to audit 23: stable
operationIds, `info.version`, a JSON Schema of the stream frames.

## ADR-192 — The Frontend Foundation: One Pinned Workspace, A Generated Client, Tokens And Primitives, Four Locales (FE-1)

**Status.** Accepted, 2026-11-07 (FE-1 of FRONTEND_PLAN.md; report FE1_FOUNDATION.md).

**Context.** FE-0 (ADR-189..191) left a committed contract (`frontend/packages/api-client/openapi.json`,
`event-types.json`), the signed-forward vectors and an e2e backend profile. FE-1 builds the ground every later
frontend stage stands on, before any sign-in screen exists, and changes nothing in the backend.

**Decision.**

1. *Workspace (WSP-01..06; the prompt's WS-*, renamed because `WS-0n` already appears inside the plan's `APP-WS-0n`).*
   `frontend/` is a pnpm 12.18.0 + Turborepo 2.11.10 workspace on Node 24 (`.nvmrc`, `engines`), one exact-pinned
   lockfile, the plan's layout (three apps, five packages). Import directions of the plan's section 17 are ESLint errors,
   and the workspace's own rules (logical properties only, no upper-casing, no secret-looking public variable, no raw
   design value in an app, no web storage or script cookie, the signer never in client code, the console on platform
   paths only) each have a failing fixture. TypeScript 5.9 and ESLint 9: TypeScript 7 / 6.1 and ESLint 10 are
   newer than typescript-eslint, openapi-typescript and the React lint plugins accept.
2. *API client (AC-01..05, PD-04).* `schema.d.ts` is generated from the committed document by openapi-typescript 7.13
   (file fields typed `Blob`; `defaultNonNullable` off, so the envelope's optional fields stay optional), committed,
   and refused when it differs from a regeneration. Every non-2xx answer becomes one `ApiError` keyed by the
   envelope's `code`; the backend's sentence is kept for diagnostics and never shown.
3. *Design system (DS-01..08, PD-08, PD-09, PD-15, PD-18).* `tokens.css` is Tailwind 4's `@theme` with the default theme
   reset, so the plan's placeholders are the only raw values and the only utilities; a redesign edits it and
   `packages/ui`, never a screen. Sixteen Radix-based primitives (Combobox: the WAI-ARIA pattern over Radix Popover),
   IBM Plex self-hosted, Storybook 10 in four locales. Their keyboard behaviour in Arabic is proved per component in
   three browsers (EXT-FE-07); the DropdownMenu wrapper is non-modal because the modal one fails axe (FEF-01).
4. *Localization (IN-01..05, PD-10, PD-11).* One ICU catalogue set in `packages/i18n`; ar (Modern Standard Arabic),
   fr and tr are unreviewed drafts until a native review (FEQ-08). The apps choose the locale on the server from the
   `wasla_locale` cookie (then Accept-Language) and render `lang`/`dir` in the first bytes; marketing has the locale in
   the URL. Data uses Latin digits by default (FEQ-07's default), behind one flag.
5. *Session skeleton (SS-01..03, PD-12).* The browser half of S-2 (token in memory, one refresh per browser under the
   Web Lock `wasla-refresh`, BroadcastChannel) and the server-only forward signer, equal to FE-0's vectors. No route
   handler, no session cookie - FE-2's.
6. *Apps (AP-01..06).* Next.js 16 (customer app, console) and Astro 7 (marketing, no JavaScript yet). The only cookie
   is `wasla_locale`, set by a form post; `proxy.ts` sets the nonce CSP of the plan's section 18 and nothing else.
   Origins: `iwasla.tech` in production (FEQ-04) - configuration only; development on localhost; preview on
   `*.workers.dev` names the build must be given.
7. *Previews (PV-01..03).* Three `wasla-preview-*` Workers on `*.workers.dev` only; no route, custom domain or binding
   in any `wrangler.jsonc`. Deployed only from a machine signed in to the owner's Cloudflare account.

**Rejected.** A shared design package without a token reset (screens could still use Tailwind's palette); hand-typed
API types or per-endpoint wrappers (PD-04); a client-side `lang`/`dir` flip; a script-set locale cookie; a React island
for the marketing switcher (links need no JavaScript); `@hey-api/openapi-ts` and orval (PD-04).

**Consequences.** `.github/workflows/frontend.yml` runs on frontend changes only (install, drift, checks with the
Workers builds and `pnpm audit`, Storybook with axe and the RTL keyboard proof, e2e against the backend profile);
`ci.yml` is unchanged and still runs on every push (CI-03: `paths-ignore` is audit 24's). The backend image does not
grow (`frontend/` is outside its build context, FE-0). FE-2 adds sign-in on this ground.

## ADR-193 — Sign-In On The S-2 Session Routes; One Session Per Browser; The Stream Helper; Workers Built On Linux (FE-2)

**Status.** Accepted, 2026-11-08 (FE-2 of FRONTEND_PLAN.md; report FE2_AUTH_SESSION.md).

**Context.** ADR-189 chose S-2 (the refresh token in an HttpOnly cookie the browser tier holds; the access token in
memory) and Cloudflare Workers; ADR-190 made the API count a browser's own address when the frontend tier signs it;
ADR-192 left the browser session skeleton, the signer and the e2e harness. FE-2 builds sign-in on them, and closes
FE-1's open findings (FEF-04, -05, -07, -08, -11, PV-03), without a backend change.

**Decision.**

1. *Session routes (SR-01..09).* Eight POST-only route handlers under `apps/web/app/session/` (Node runtime): login,
   register-login, refresh, switch, logout, logout-all, google/authorize, google/callback. Before anything else each
   refuses (no API call): a non-POST (405), an `Origin` not exactly the app's, `Sec-Fetch-Site` other than
   `same-origin` when present (the Origin check decides when absent), no `X-Wasla-Session: 1`, a body that is not JSON,
   more than 16 KiB (413). `next/headers` cookies and `Set-Cookie` are lint errors outside these routes and the locale
   route. Responses are `no-store`, `Vary: Origin`, with no CORS header.
2. *The refresh cookie (SR-03).* `__Host-wasla_rt` (HttpOnly, SameSite=Strict, Path=/, no Domain, Secure) everywhere
   but plain-HTTP development, where the prefix cannot be set and the name is `wasla_rt` without Secure; a
   non-development start whose name lacks the prefix refuses to start. Max-Age is the API's configured refresh
   lifetime (14 days; FEB-30: `SessionResponse` does not carry it). The value is the API's token as issued - no
   encryption layer: the cookie is host-only, Strict and unreadable by script, and S-2 has no server store. No route
   body ever contains it; a refused refresh, logout and logout-all clear it.
3. *Signed API calls (SR-04, SR-06, SR-09).* Every handler calls only `PUBLIC_API_ORIGIN`, with FE-0's forward
   signature over the browser's address (`CF-Connecting-IP` on Cloudflare; the socket's address in development; a test
   header only with `WASLA_E2E_ROUTES=1` on a development build), a fresh request id, and a 10 s timeout (504
   `upstream_timeout`). `SESSION_FORWARD_SECRET` is a server-only Worker secret, the same value as the API's; without
   it every route answers 503 `session_unavailable` (the previews). API errors pass through by code, request id and
   `Retry-After`. The routes add no limiter: the API's buckets apply to each signed browser address.
4. *Google (SR-07, FEB-21).* The authorize route relays the API's binding cookie under the name the API used -
   `__Host-wasla_oauth` over HTTPS (its prefix requires Path=/), `wasla_oauth` over plain HTTP (scoped to
   `/session/google/`) - and nothing else; the callback page removes `code` and `state` from the address bar before it
   posts them; the binding cookie is cleared whatever the result. The button exists only in builds with
   `PUBLIC_GOOGLE_ENABLED=true` (FEB-16's workaround).
5. *Browser session (SB-01..03).* One refresh per browser under the Web Lock with the current `workspace_slug`; the
   result to every tab on `wasla-session`; refresh at 80 % of `expires_in`; a 401 → one refresh and one retry; a tab
   that opens first asks the other tabs for a valid token (`token-request`) and refreshes only when none answers within
   300 ms. A network failure backs off (1, 2, 4 … 30 s) while the token is valid, then "connection lost", never a
   sign-out. A sign-out clears every tab's token and query cache; a switch bumps the session generation in every tab.
6. *Screens and routing (AU-01..04, WK-01..03).* Sign-up, log-in, Google, verify, forgot / reset and invitation on
   FE-1's primitives with react-hook-form and zod (apps/web only); every error by code with its request id; one
   sentence for a wrong password and an unknown account, "check your inbox" for a taken address. Reset, invitation and
   Google parameters leave the address bar first, with `Referrer-Policy: no-referrer`. Routing by session state happens
   in the browser (never in `proxy.ts`); `?next=` is honoured only for a same-origin path. One active workspace per
   browser: a switch in one tab switches every tab (FEQ-16's default).
7. *The stream helper (FX-07).* `@wasla/api-client/stream` never relies on EventSource's own reconnect (which retries a
   spent ticket and ends CLOSED, PV-03): a `closed` frame of a terminal reason ends the stream; any other, or a CLOSED
   source, takes a new ticket and a new EventSource with a bounded backoff. No FE-2 screen opens a stream.
8. *Workers on Linux (FX-01).* `pnpm build:workers:linux` builds the three Workers' outputs in a digest-pinned Node 24
   Debian container from any machine (OpenNext fails on Windows, FEF-04); deploying stays on the host. The built
   Workers are served by workerd (`wrangler dev --local`) in CI and every page must answer 200: Node defines browser
   globals workerd lacks, and the session was once built with `BroadcastChannel` during server rendering (FEF-16) -
   it now uses inert transports outside the browser.

**Rejected.** S-1 (the refresh token in the browser's reach); an encrypted refresh cookie or a session store (S-2 needs
neither; the cookie is host-only, Strict and HttpOnly); a limiter in the routes (the API's per-address buckets apply);
authorisation in `proxy.ts` (PD-02); EventSource's built-in reconnect; changing pnpm's `node-linker` for the whole
workspace to make OpenNext build on Windows.

**Consequences.** The customer app signs people in against the real API in development and e2e; on the previews the
session routes answer 503 until a staging API and the secret exist. FE-3 builds the shell on a session that every tab
shares. `frontend.yml` gains the licence check; the e2e job runs FE-2's journeys.

## ADR-194 — Workspace Gates Every Member Can Read; Suspended And Revoked Told Apart Without A Membership Leak (FEB-07)

**Status.** Accepted, 2026-11-12 (FE-RD, backend half; report FE_BLUE_REDESIGN.md). FRONTEND_PLAN.md section 30's P0
for FE-3.

**Context.** FE-3 draws a banner for a suspended workspace, a payment due, a trial ending and channel capacity over its
limit, for every member. The API could not tell a member any of it: `/auth/me` left a suspended workspace out of the
list and gave no status; a suspended workspace answered the generic `permission_denied`; a withdrawn member got the same
404 as a stranger; and payment, trial and capacity lived in owner-only billing answers that carry amounts.

**Decision.**

1. *Status in `/auth/me`.* `WorkspaceSummary` gains `status` (`active` / `suspended`, required). `/auth/me` lists a
   suspended workspace with its status; revoked memberships and deleted workspaces stay out. Session and switch answers
   carry the same field.
2. *One dependency decides membership.* `get_workspace_membership` resolves the token's workspace and the caller's live
   membership: an active member passes; a caller holding a withdrawn membership row here gets 403 `membership_revoked`;
   anybody else gets the generic 404 a random id gets (the extra lookups run only on the refusal path). A deleted
   workspace withdraws every membership and keeps answering that generic 404, to its former members too.
3. *Suspension on top.* `get_active_workspace` depends on it and refuses a suspended workspace with 403
   `workspace_suspended` and the sentence it always had. Every workspace route still resolves `get_active_workspace`.
4. *`GET /workspace/gates`.* Resolves the membership alone, so it answers a suspended workspace - the only workspace
   route that does, held by `test_route_authorization.py`. Any member. Body: `status`, `payment_required` (the open
   renewals the owner's summary lists), `subscription_status`, `trial_ends_at`, `channel_capacity.{over_limit,
   reduction_pending}` from the capacity view. No amount, price, currency, invoice, card, limit or usage number; a test
   holds the keys. `Cache-Control: no-store`; the workspace bucket, resolved through the membership.
5. *No migration, no stream change.* Every value already existed; the stream's closed reasons
   (`workspace_unavailable`, `membership_revoked`) are unchanged. The contract was regenerated by
   `scripts/export_openapi.py`; the frontend catalogues carry both codes.

**Why a route and not fields on `/auth/me`.** `/auth/me` is read on every profile load and lists every workspace; the
gates are per workspace and wanted once per switch. Keeping them apart also keeps billing-adjacent facts out of the
identity answer.

**Rejected.** Amounts or the invoice for members (billing stays the owner's); a new stream reason (FE-3 maps both codes
and the existing reasons to one state); telling a stranger the workspace exists (403 for every non-member).

**Consequences.** FE-3 reads `/auth/me`'s status for the switcher and `GET /workspace/gates` for the banners; J3 and J8
assert the new codes. A client that switched on `not_found` for a removed member now sees `membership_revoked`.

## ADR-195 — The Transitive Licence Policy; The Blue Design Language In Three Colour Roles; Motion; The Four Design Skills (FE-RD)

**Status.** Accepted, 2026-11-12 (FE-RD, frontend half; report FE_BLUE_REDESIGN.md). Its design rules (items 2-5) are replaced by ADR-206 (2026-11-15); its licence policy stands. Follows ADR-192 (FE-1's design
system) and ADR-193 (FE-2); FEB-07 is ADR-194.

**Context.** On 2026-11-12 the owner accepted FE-2's licence proposal (FEF-06) and asked for the existing pages and
buttons to be redesigned in blue only - light blue, white, dark blue - split 60 / 30 / 10, using four design skills
installed in Claude Code: impeccable, taste-skill, ui-ux-pro-max and emilkowalski (emil-design-eng).

**Decision.**

1. *Licences (LC-01..LC-07).* `frontend/licence-policy.json` holds the owner's lists. Shipped - the production
   dependency closure of @wasla/web, @wasla/console and @wasla/marketing, conservative on purpose: MIT, ISC,
   Apache-2.0, BSD-2-Clause, BSD-3-Clause, 0BSD, OFL-1.1. Build-only - every other package in the lockfile: those plus
   BlueOak-1.0.0, CC0-1.0, Python-2.0, MPL-2.0, and CC-BY-4.0 for named data packages (caniuse-lite). SPDX `OR` needs
   one allowed alternative, `AND` all, `WITH` is decided by its licence and printed. A shipped violation is never
   excepted; a build-only one only by exact name, version and licence, and a stale exception fails.
   `scripts/check-licences.mjs` reads every package through pnpm and fails frontend.yml. "Shipped" follows workspace
   links through `dependencies` only. Enforcing it found eight shipped violations: seven came from build tools
   listed as runtime dependencies and were fixed by classifying them correctly - `astro` (marketing is static; the
   Worker serves `dist/`) and `@wasla/config` (imported only by build and lint configs) moved to `devDependencies`;
   the eighth, `caniuse-lite` (CC-BY-4.0 browser-support data Next.js reads through browserslist), cannot be removed,
   and the owner decided on 2026-11-12 to allow it in the shipped set as named data (`shippedDataPackages`), CC-BY-4.0
   only. Result: 174 shipped and 869 build-only packages, 0 violations, 0 exceptions.
2. *Palette (PA-01..PA-08).* One blue family (hue ≈ 214°, blue-50..950) plus white; greys are blue-greys. The raw
   scale is read only by role tokens; a unit test refuses it elsewhere. Every colour token has exactly one role in
   `tokens.roles.json`: dominant (white, blue-50), secondary (blue-100, borders, blue-900 brand, blue-800 console),
   accent (blue-600 and its hover and pressed, the focus ring), text, status. Red, amber and green remain for
   statuses only. The console is told apart by its own blue band. Every role pair is tested against WCAG (text 4.5:1,
   boundaries and focus 3:1).
3. *60 / 30 / 10 is measured, and the composition was redesigned until it held.* The first measurement of the
   restyled screens was 1280 77.5 / 21.5 / 0.9; the frame became a dark header band, the action-blue footer as the one
   brand band, a wider brand panel and light-blue state bands - measured at the end 1280 65.0 / 25.7 / 9.2 and 390
   63.2 / 26.7 / 9.6. `scripts/measure-colour-roles.mjs` classifies screenshot pixels by role (nearest
   token in OKLab); frontend.yml captures the screens in Chromium at 1280 and 390, in English and Arabic, and fails a
   screen outside its hard limits (dominant ≥ 45 %, accent ≤ 15 %, status ≤ 3 % without an error) and averages
   outside the bands (dominant 55–68, secondary 24–36, accent 6–12).
4. *Components (CM-01..CM-07).* FE-1's sixteen primitives keep their structure and ARIA; Button keeps its four
   variants and gains a drawn busy state; disabled is drawn, not faded; new layout composites AuthLayout,
   BrandPanel, Card, PageHeader, Wordmark. Motion tokens from emil-design-eng: press 120 ms, exits 150 ms, menus
   200 ms, dialogs 240 ms, a strong ease-out, `scale(0.97)` on press, popups fading in place (their placement is measured as they open), dialogs entering by scale alone, colours changing at once (axe scans each change); only transform and
   opacity move; under reduced motion everything is 0 s (a test with a control).
5. *Skills as the method (SK-01..SK-06).* ui-ux-pro-max decided the design system and the UX rules, taste-skill the
   direction and composition, emil-design-eng the motion, impeccable the audits before and after. Precedence: this
   stage's hard lines (no behaviour change, WCAG 2.2 AA, RTL, tokens only, no runtime dependency, the licence policy,
   CSP, no JavaScript in marketing) over the owner's palette rule over each skill in its own area.
   `packages/ui/DESIGN.md` is the design language later stages build to.

**Rejected.** A second hue or an accent outside blue (the owner's rule); an animation, component or colour library,
a CSS-in-JS runtime or GSAP (no runtime dependency); Plus Jakarta Sans or any font from Google Fonts (PA-07, CSP);
stock photographs and generated imagery (no remote images; the owner's brand); a dark theme now (FEQ-09); a committed
visual baseline (FEQ-11).

**Consequences.** FE-3 builds the shell, gates and channels from DESIGN.md, the role tokens and the composites, and
the colour-role gate keeps new screens in proportion. The Arabic, French and Turkish texts, the brand line included,
remain unreviewed drafts (FEQ-08); the wordmark stays text until the owner brings a logo.

## ADR-196 — The Signed-In Shell, Workspace Gates From One Rule, One Stream Per Browser, Channels Through Adapters (FE-3)

**Status.** Accepted, 2026-11-13 (FE-3; report FE3_APP_SHELL.md). Builds APP-SHELL, APP-HOME, APP-WS-03 and
APP-CH-01..03 of FRONTEND_PLAN.md on FEB-07 (ADR-194) and the design language of ADR-195.

**Context.** After FE-2 a signed-in person landed on a placeholder. FEB-07 made every gate readable by every member,
but nothing drew it; the stream helper existed but no screen opened it; and a WhatsApp number could be connected only
through the API. The owner answered FEQ-14 on 2026-11-13: "Both: form now, plan Embedded next".

**Decision.**

1. *The shell (SH).* A route group renders the signed-in pages in one frame: the dark-blue top bar (wordmark,
   workspace switcher with each workspace's status, live-updates mark, account menu), the light-blue side navigation
   at the inline start from 1024 px and a navigation sheet below it. The navigation is a typed registry of routes that
   have a page - a later stage adds its entry with its screen; no placeholder or "coming soon" entry is ever drawn. The
   role decides what is drawn; the API decides what is allowed.
2. *The gates (GT).* One pure reducer turns /auth/me's status, GET /workspace/gates, the AI allowance of
   GET /billing/entitlements, the error codes any call of the session's client receives (one middleware) and the
   stream's reasons into one full state (access withdrawn over suspended) and banners in a fixed order (payment / billing
   issue, capacity, trial ending, allowance, live updates), at most two visible. No amount appears. /workspace/gates is
   read once on entering a workspace and again only on a signal (a gate code, a closed frame, a channel action, a tab
   shown after five minutes hidden) - never polled, never on every navigation: the gates change rarely and every change
   has a signal.
3. *One stream per browser (ST, PD-14).* A framework-free coordinator in the app: the Web Lock
   `wasla-stream-<workspace>` picks one leader per browser, which opens FE-2's openEventStream unchanged and fans frames
   and state out on a BroadcastChannel; the next tab leads with a new ticket and `lastEventId` when the leader leaves; a
   switch closes the old stream before the new token. The leader lives in FE-3 because the shell is the first screen that
   needs the stream (gates and home) and FE-4 only adds handlers to its typed table.
4. *Home and the checklist (HM).* Home reads one page of open conversations ("20+", never a count endpoint) and the
   active channels for everyone; leads statistics, usage and the onboarding checklist for owners and admins. The
   checklist is worked out from five reads with no backend state (FEB-18 stays P3) and nothing stored in the browser.
5. *Channels (CN).* A list with the capacity, the connect screen as an adapter registry (FE-3 registers the assisted
   WhatsApp form; Embedded Signup becomes one more adapter after its backend stage), and the connection detail with
   verify, disable, enable, release (typed confirmation of the last four digits) and the owner's capacity selection.
6. *Typed credentials are secrets (CN-04).* The access token field is a password field without autocomplete or spell
   check; the call is a plain request, never a TanStack mutation (whose cache would keep the variables); the form resets
   after a success and keeps the token only in its own memory after a refusal.
7. *FEB-06 for FE-3's screens (EC).* The one error FE-3 must tell apart that carried only a class code -
   "That WhatsApp number is already connected." - gains `whatsapp_number_already_connected` at both raise sites; status,
   sentence and the refusal to name the holder are unchanged. Found in the browser walk-through: switching or logging
   into a suspended workspace answered the class code `permission_denied`; it now answers `workspace_suspended` (same
   status and sentence; only a member reaches it). A test-only seed helper (tests/e2e_stack/gate_states.py)
   reaches the gate states the API cannot reach in a few calls (a trial ending, past due, an AI allowance used up); no
   module of app/ may import tests/.

**Rejected.** Navigation entries for later stages' screens (dead links); polling the gates; one stream per tab (a sixth
tab meets 429 `stream_limit`); storing checklist skips or dismissed banners in the browser; a Meta SDK or an Embedded
Signup button now (needs the backend's code exchange and Meta's app review); a sticky top bar (it would have to be
proved never to cover a focused field).

**Consequences.** The WhatsApp Embedded Signup backend stage and FEB-03 / 04 / 05 come next; FE-4 replaces the stream's
handler table with the inbox's invalidation map and adds its navigation entry. The explainer's wording and the ar / fr /
tr texts are drafts for the owner (FEQ-14's copy, FEQ-08). EventSource cannot read a 429, so `stream_limit` shows as
"paused - retrying" under the helper's capped backoff (FEF-22). A reload of a suspended workspace's page signs the
person out, because FE-2's session reads a refused refresh as signed out (FEF-24 - the session is not changed here).

## ADR-197 — The Inbox Contract (Media, Participant, Views); A Refused Refresh Spends Nothing; The E2E Mailbox And Pool Measurements (Backend Stage 1)

**Status.** Accepted, 2026-11-14 (backend stage 1; report BE1_INBOX_CONTRACT.md). FRONTEND_PLAN.md section 30's FEB-03
and FEB-04 (P0) and FEB-05 (P1), which FE-4 waits for; FE-3's FEF-24, FEB-32 and FEB-33.

**Context.** The inbox could not be drawn from the read models: a message did not say which files it carried, a
conversation did not say who the customer was, and the list had no closed / mine / unassigned / search view. A reload of
a suspended workspace's page signed the person out - and the refused refresh had spent their refresh token, so the
suspended state's "Check again" would have been a replay that tears every session of the account down (ADR-039).

**Decision.**

1. *Media on messages (FEB-03).* `MessageRead.media` lists each file as the plan words it - `id` (the download route's
   `media_id`), `kind`, `mime_type` (as the download serves it), `filename`, `byte_size`, `is_voice`, `transcript_status`,
   `transcript`, `status` (`available | pending | failed | unavailable`), `position`, `caption` - and `[]` for none. Never
   a storage key, a provider id or locator, a URL, a hash or the last error. One presenter for every route that returns
   a message; a page's files are read in one query. The stream's payloads are unchanged: FE-4 refetches.
2. *Participant identity (FEB-04).* `participant` gains `contact_id`, `display_name` (customer text, rendered as text),
   `handle` (the WhatsApp number in E.164 - the value every member already reads in `GET /contacts`; a business-scoped id
   is never a handle and is never returned) and `lead_id` (the open lead). One joined query per page.
3. *Inbox views (FEB-05).* `status`, `assigned_to` (`me | none | id`), `mode`, `q` narrow one order (last activity, then
   id). A filtered view's cursor carries a hash tag of its view and another view refuses it (`cursor_view_mismatch`); the
   default view and its cursor are unchanged. Another workspace's member, connection or customer matches nothing; the
   search term is never logged. No migration: the views are filters on the inbox's existing index, `q` a bounded
   per-workspace match (no trigram extension).
4. *The codes (FEB-06).* `search_term_invalid`, `cursor_view_mismatch`, `inbox_view_with_updated_since`, each in the four
   catalogues (ar / fr / tr drafts).
5. *A refused refresh spends nothing (FEF-24).* `AuthService.refresh` asks the workspace before `spend`. The question
   issues nothing, so the single-use race is untouched; a token already spent is still a replay whatever the workspace
   says. A suspended workspace answers `403 workspace_suspended` (the code FEB-07 already raised) with the token left as
   valid as it was - also when the refresh names no workspace (a reload) and every workspace the person belongs to is
   suspended, which used to open a session with no workspace that no page could draw. The session's refresh outcome is one table (`refreshOutcome`) shared by the browser and the
   `/session/refresh` route: `403 workspace_suspended` keeps the cookie and is the session state `workspace-suspended`,
   shown as GT-03's state with "Check again" and "Sign out"; every other refusal signs out as before. FE-3's protection of
   the session was lifted for exactly these files (SU-05).
6. *Test fixes.* The e2e helpers read the code of the mail their own send caused (FEB-32, `code_after`);
   `test_upload_concurrency` measures the pool while the burst is inside extraction, opened and closed by conditions
   (FEB-33) - the bound and the product unchanged.

**Rejected.** A new download or thumbnail route; widening the stream's frames; filtering in the client; returning a
business-scoped id as a handle; a sort parameter; issuing any token for a suspended workspace; un-spending a token after a
refusal (two tabs would race into a teardown); raising FEB-33's bound, retrying or skipping it; a fixed delay in the
mailbox helpers.

**Consequences.** FE-4 reads `media`, `participant` and the views; it keeps `q` out of the address bar and renders names
with `<bdi>`, never as markup. A refresh into a workspace whose membership was withdrawn answers the generic 404 as before
and, on a reload, shows "Connection lost" (FEB-34, FEF-27). The previews get the session change with the next frontend
stage that redeploys. The repository's nginx example logs `$request` for the API (FEB-35).

## ADR-198 — The Realtime Inbox (FE-4): Server Views, Shared Read State, Blob Media, One Key Per Bubble, The Invalidation Map

**Status.** Accepted, 2026-11-14 (FE-4; report FE4_REALTIME_INBOX.md). FRONTEND_PLAN.md section 29's FE-4: APP-INBOX-01..03,
on BE1's contract (ADR-197) and FE-3's shell (ADR-196); FEB-06's inbox codes; the owner's addition of shared unread, "seen by",
the last-message preview, assignment on the first reply, an unread-only filter, a total next to Inbox and mark as unread.

**Context.** The plan sized FE-4 "L": a list-detail inbox kept live by one stream per browser, media that an `<img src>`
cannot fetch (a bearer is needed), a composer under WhatsApp's reply window, and actions that must never overwrite a
colleague. The owner asked for unread and a preview, which no read model had.

**Decision.**

1. *The list (IL).* BE1's views map one to one to controls; the view lives in the URL's search params, the search term only
   in component memory (`inboxHref` has no parameter for it). One infinite query per view; the cursor is never built or
   reused; `cursor_view_mismatch` re-reads from the top once; the request builder has no `updated_since`. A refreshed first
   page applies at once only at the top with no row focused - otherwise "Updated - show latest".
2. *Shared read state (UR).* Alembic 0139: `last_read_message_id` (a marker, no foreign key - a key from conversations into
   messages would make every message delete scan conversations), `last_read_by_user_id`, `last_read_at`. Unread counts the
   customer's messages after the marker's position, capped at 100 (the summary at 1000). `/read` moves forward only;
   `/unread` is the one way back. A member's own send marks read and assigns an unassigned conversation through the ordinary
   assignment (never the AI's send, never a replay, never over an owner). A move emits `conversation.updated` with `read`.
   Read a page at a time in one query; nothing about read state is kept in the browser; a read is sent only with the newest
   message in view in a visible tab.
3. *Media (TH).* Bytes through the session's own client (`parseAs: "blob"`, its bearer and gate middleware), at most three
   at a time, type-checked against the tile, shown through object URLs in one per-tab registry that revokes them when the
   tile lets go, on conversation change, page hide, sign-out and switch; at most 50 MB in memory; never Cache Storage or
   IndexedDB. FE-2's CSP already allowed `blob:` in img-src and media-src only - unchanged.
4. *The composer (CP).* One Idempotency-Key per bubble, reused on every retry; sends of one conversation in order; a 201, a
   frame or a refetch carrying the id settles the bubble once. The draft per workspace and conversation in sessionStorage
   (`apps/web/lib/inbox/draft-storage.ts`, the second allow-listed storage file), cleared on sign-out and switch. The reply
   window from `reply_policy`; templates with their parameters; files checked before any request.
5. *Actions (CX)* are not optimistic; assignment sends the expected assignee and a stale answer is told, not overwritten.
6. *The invalidation map (RT).* `stream-handlers.ts` maps frames to invalidations and patches (message.status patches in
   place), coalesced per key within 250 ms; the open inbox registers its after= catch-up and its gap rule. A stream that
   reopens after being open is treated as a gap; polling runs only while the stream has been down 10 s, never hidden.
7. *Layout (LY).* Three panes from 1024 px (the panel starts shown from 1280 px), list and conversation with the panel as a
   drawer from 768 px, three URL-tracked steps below.
8. *FEB-06.* `reply_window_closed`, `idempotency_key_reused`, `media_type_not_allowed` at their raise sites, same status and
   sentence; `stale_assignment` already had its code.

**Rejected.** A client-side unread set; a preview taken from the messages endpoint; per-member unread and assignment on open
(the owner chose shared and first reply); a virtual-list, player, PDF, linkify or markdown package; optimistic actions; a
second stream; media through Cache Storage; a key into messages for the read marker.

**Consequences.** FE-5 plugs the contact detail and lead editing into the panel; FE-6 adds document events to the map. The
search term reaches the API's query string by design; the nginx example's `$request` log (FEB-35) stays the owner's.

## ADR-199 — Customers And Leads (FE-5): The Contact Read And Its History, A Refused Refresh For A Withdrawn Member, Folded Search, Moves The API Offers

**Status.** Accepted, 2026-11-16 (FE-5; report FE5_CUSTOMERS.md). FRONTEND_PLAN.md section 29's FE-5: APP-CUS-01..03 and
APP-INBOX-03's FEB-19 part, on FE-4's contract (ADR-198); FEB-19, FEB-34 with FEF-27 (BE1), FEB-35, FEF-26, FEF-28, FEF-33 by
the owner's request; FEB-06's codes for these screens. No ADR number is kept for the postponed "Tend" restyle.

**Context.** A contact was only a marketing opt-out: no read, no name a person could give, and a clear forgot when and by
whom the stop was recorded. Consent is per channel (ADR-131), not person-wide. The lead graph lived in one Python table a
screen would have had to copy. A refresh into a workspace the person had been removed from answered the same 404 as a
stranger's. The nginx example inherited the image's `main` log format, which writes the request line and the referrer.

**Decision.**

1. *The contact (CD, FEB-19).* `GET /contacts/{id}` (ContactRead: identities, `profile_name`, the member-given `name`,
   `display_name = name ?? profile_name`, consent channel by channel with a summary `opted_out`, first contact and the newest
   inbound time in one aggregate). `PATCH /contacts/{id}` takes the name only (`extra="forbid"`; trimmed; empty is 422
   `contact_name_invalid`; unchanged writes nothing); any member; audited as `contact_renamed`; last writer wins. An identity
   is never editable and no route creates, merges or deletes a contact. Alembic 0140: `contacts.name` and the append-only
   `contact_consent_events`, written by `app.services.opt_out` in the transaction that changes the state and only on a
   change. `GET /contacts/{id}/consent-events` is any member's (the audit log stays an administrator's record); an opt-out
   older than the table is one synthesized, flagged last row. `GET /conversations?contact_id=` is bound into BE1's view
   cursor. A rename publishes `conversation.updated` with `participant` per conversation, so FE-4's map needs no new row.
2. *A withdrawn member's refresh (MR, FEB-34).* 403 `membership_revoked` only for a person who held a membership of the
   named workspace, raised before rotation so the token is not spent; a stranger, a deleted workspace and an unknown slug
   keep the generic 404 (no oracle). A refresh that names no workspace is unchanged: only active memberships are candidates.
3. *The session (SE).* `membership_revoked` joins `workspace_suspended` as a refusal that keeps the session: the browser
   shows the access-removed state with "Open another workspace" (one refresh that names no workspace) and "Sign out". A
   reload names no workspace, so it already lands where the person still belongs. A sign-in that opens no workspace because
   every workspace is suspended shows the suspended state instead of the shell (`onlySuspendedWorkspaces`).
4. *nginx (NX, FEB-35).* One format, `wasla_safe`, with `$uri` and never the request line, the arguments or the referrer,
   named by every `server` because the file is included inside the image's `http` block. A deployment-configuration test
   fails if a forbidden variable or a built-in format returns. The error log still writes the request line on upstream
   errors; that residual and its retention duty are documented, not claimed closed.
5. *Leads (LG, EC5).* `LeadRead.next_statuses` is read from the one graph the service judges by (the code's graph allows
   skips docs/CRM.md's drawing did not show; the code wins). `lead_status_transition_not_allowed` and
   `assignee_not_active_member` name two refusals a screen must tell apart; status and sentence unchanged.
6. *Search (TF).* One SQL predicate (`contains_folded`: `translate` then `lower`, both sides) behind the contacts, leads and
   inbox searches: the four i-letters are one letter and s-cedilla, soft g, c-cedilla and the umlauts match the letter under
   the mark, in every workspace. The browser sends the term as typed and never folds it.
7. *The screens (CL, LL, LD, PX).* A search term and a tag live in component memory only; the URL carries ids and closed
   vocabularies. A lead section PATCHes only what changed (emptied is null). The status menu offers `next_statuses` and
   sends `expected_status`; an assignment sends `expected_assigned_to_id`; a stale change reloads and is told, never
   re-sent. Nothing is optimistic. A control a role cannot use is absent, never disabled; the statistics query is never
   created for a member. Customer text is React text in `<bdi>` / `dir="auto"`; a link in a note asks first.
8. *Previews (PR, FEF-26).* `PUBLIC_PREVIEW_NO_API`, inlined at build time for `preview` builds only, turns "Connection
   lost" into a notice that the preview has no server. No probe, no hostname test, no mock data.
9. *Sentences (IC, FEF-33).* A sentence that joins words to a value is one ICU message; the value is rendered through a
   rich tag into `<bdi>`.

**Rejected.** A client-side copy of the lead graph; folding in the browser; the audit log as the members' consent source; a
person-wide opt-out the model does not have; a contact edit beyond the name; an expected-value precondition on one name;
a kanban board, a data grid or a chart package; optimistic lead actions; a stream event for contacts or leads; mock data
or a mock server on the previews; raising nginx's error-log level to hide request lines.

**Consequences.** FE-6 and FE-7 reuse the record composites (RecordHeader, InlineEditField, StatusMenu, Timeline) and the
role rule. The first deploy that uses the nginx example must set the error log's retention as docs/DEPLOYMENT.md says. The
ar / fr / tr texts are drafts (FEQ-08).

## ADR-200 — The AI Agent And Knowledge (FE-6): What A Deployment Lets An Agent Be, The Server's Own Upload Limits, Polling That Stops, The Answering Agent Said Plainly

**Status.** Accepted, 2026-11-17 (FE-6; report FE6_AI_KNOWLEDGE.md). FRONTEND_PLAN.md section 29's FE-6: APP-AI-01,
APP-KB-01/02, with FEB-37, FEB-38, FEB-39 built, FEB-11 decided from the code, FEB-06's codes for these screens, and the
owner's FE-5 leftovers (FEF-39, FEF-40, FEF-41, the keyboard-only journey and the focus sweep, the eleven mutants not run,
nginx's error-log retention). No ADR number is kept for the postponed "Tend" restyle.

**Context.** An agent page could learn the deployment's permitted models and output ceiling only by being refused; the
upload limits lived in constants and Settings the OpenAPI document does not carry (the plan's "5 MiB" is the body cap - a
PDF, workbook or Word file is refused above 300,000 bytes); the knowledge-bases list answered its next page in a header a
browser on the app origin could not read; a knowledge base given a used name answered 500; several refusals a screen must
tell apart carried only a class code. The ingestion worker publishes no event for a document's status.

**Decision.**

- `GET /agents/options` (FEB-37) answers the permitted models (the default first, then the allow-list; `null` when
  unrestricted), the default model, the output ceiling and the schema's bounds - from `AgentService.permitted_models()`,
  the one resolver behind the refusal too, and the schema's own constants. Open to every member; names and numbers only.
- `GET /knowledge/limits` (FEB-38) answers per source its extensions, media type and byte limit, the body cap, the PDF
  page and character limits and the title bound - from `document_formats.max_upload_bytes()`, its extension table and
  `knowledge_limits`, the objects the checks use. The screen's pre-check is this rule; a refused file is never sent.
- `X-Next-Cursor` joins the request id in CORS `expose_headers` (FEB-39); the allowed origins are unchanged.
- FEB-11 is not built: the screen polls the list (3 s, ×1.5 up to 15 s, paused while hidden, stopped at ready / failed).
  Deferred and scale-triggered: past ~50 documents pending at once in one tab, or more than one poll per second per
  workspace. An event, when it comes, replaces only the interval.
- Specific codes, same status and sentence: `agent_name_exists`, `agent_not_active`, `agent_model_not_permitted`,
  `agent_output_tokens_exceed_ceiling`, `knowledge_scope_invalid`, `knowledge_base_name_exists` (FEB-40: was a 500; now a
  409 checked in the service), `knowledge_gap_report_disabled` (still a 404).
- nginx's output is bounded in the shipped example (json-file, 10m × 5), the retention duty and a "Before the first deploy"
  list are in docs/DEPLOYMENT.md, and a deployment test fails if the bound goes away. The error log still writes what
  nginx writes (ADR-199's residual).
- The screens: agents list and page (only changed fields PATCHed, "Off" as `null`, the model only from the deployment's
  list, "Make default" only for an active agent, turning off the answering agent behind a dialog, a member reads and sees
  no control); tools as switches with search_knowledge's scope (`null` for every base); knowledge for owners and
  administrators only (OQ-3) - bases with "Load more" from the header cursor, a typed confirmation for a base with
  documents, answer settings with "Use the default", a test question (counts as a search), unanswered questions or a plain
  "switched off"; documents with upload pre-checks, add text, duplicates, the panel (replace, retry, delete, similar). Home
  warns every role until an ACTIVE default exists; the checklist counts an active default and a ready document.

**Rejected.** A stream event now (a contract change for an owner-only screen); a client-side copy of the limits or the
model list; a "try the agent" chat (no API); the search preview's diagnostics on the owner's screen; a drag-and-drop or
editor library.

**Consequences.** FE-7 reuses the read-only view pattern and the role rule; FE-8 owns the billing link a
`plan_limit_exceeded` will point to. The ar / fr / tr texts are drafts (FEQ-08).

## ADR-201 — Team And Settings (FE-7): The Account's Language And E-mails In It, The Last-Used Workspace, Google Relays For Linking And Re-authentication, Every Service's Logs Bounded, A Dockerfile That Reuses Its Dependency Layer

**Status.** Accepted, 2026-11-19 (FE-7; report FE7_TEAM_SETTINGS.md). FRONTEND_PLAN.md section 29's FE-7: APP-TEAM-01/02,
APP-SET-01..03, APP-ACC-01 with FEB-09; the owner's FEB-36 improvement (2026-11-17), the owner's Dockerfile item
(2026-11-19), FEB-41, FEB-06's codes for these screens, FEF-43 looked into. No ADR number is kept for the postponed
"Tend" restyle.

**Context.** The team, settings and account screens needed the account's language (FEB-09: stored nowhere, e-mails English
only), a way to connect Google and to re-authenticate with Google under S-2 (the API binds both flows to the browser with a
cookie the browser never sends to the API directly), errors a screen can tell apart, and a sign-in that returns a person to
where they were. The backend image reinstalled ~458 MB of locked dependencies on every code change because `COPY app` came
before the install. Only nginx's output was bounded in the example compose file.

**Decision.**

- Migration 0141 adds `users.locale` and `tenant_invitations.locale` (en / ar / fr / tr or NULL, checked) and
  `users.last_workspace_id` (FK, ON DELETE SET NULL). No backfill.
- `GET /auth/me` reads the language; `PATCH /auth/me` writes only it (extra fields refused; not audited - a display
  language is not a security event). Sign-up and invitations carry an optional `locale`. Every e-mail to a Wasla user is
  rendered in the recipient's language and an invitation in the inviter's choice, chosen in one function
  (`locale_for_recipient`); English is byte-identical for all 16 templates; ar / fr / tr are unreviewed drafts (FEQ-08);
  the rendered language rides in the outbox context only when it is not English (no new column).
- A sign-in that names no workspace opens the last workspace the person chose (a switch, or a sign-in naming one) while it
  is active and their membership stands, else the oldest active one, never a suspended or closed one. Recorded with one
  conditional UPDATE only when it changes; never shown to anybody.
- Nine specific codes, same status and sentence: invitation_pending, already_member, invitation_not_pending,
  workspace_slug_taken, current_password_invalid, password_unchanged, google_already_connected, google_identity_in_use,
  google_unlink_requires_password.
- The session routes gain `/session/google/link/*`, `/session/google/reauth/*` and `/session/account/close`, built like
  FE-2's sign-in relay. The re-authentication token stays in a sealed, path-scoped cookie and is spent once; page scripts
  never see it. A one-word tab flag ("link" / "reauth") tells the shared callback page which flow it finishes.
- A 401 `current_password_invalid` is a form's refusal, not a session's: the session no longer refreshes and signs out on
  it (FEF-45).
- A /auth/me answer is filed only under the session state it was asked for; a stale one is dropped (FEF-43's cause found
  by reading: a withdrawn member's stale failure overwrote the new state's profile and PageGate read "none" as unverified).
- The app follows the account's language on every device once per tab, and writes the language in use into an account
  without one (OQ-2). The account page writes both the account and the device cookie.
- Every service of docker-compose.prod.yml shares one `x-logging` block (json-file, 10m × 5); a test fails for any
  service without a bound.
- The Dockerfiles install the hashed locks before copying the code and install the package with `--no-deps` after it;
  the installed distributions, flags and hash pinning are unchanged. Pruning Docker's cache is the owner's.
- The owner's testing rule (2026-11-19): every ci.yml and frontend.yml job runs on this machine before the push, the
  nightly and the clock-shifted lanes excepted; GitHub's runs still decide.

**Rejected.** A role change between member and administrator (no route; FEB-42); FEB-17; the workspace's default locale,
currency and country (no screen reads them); a remote avatar; a resend-invitation route; a client-side copy of the
plan's "30 days" retention (the code keeps a tombstone and has no scheduled purge); GET workspace/local-time for "now"
(it resolves a wall time in the saved zone - the page computes the chosen zone's time with Intl); a BuildKit cache mount.

**Consequences.** FE-8 owns the billing link a seats refusal will point to; FE-9 can reuse the re-authentication relay for
staff. Invitations do not say who sent them or when (FEB-44); /auth/me does not say whether the account has a password
or Google connected (FEB-45); the e2e image and ci.yml install the dev tools unhashed (FEB-43).

## ADR-202 — Subscription And Payment (FE-8): The Billing Screens, A Return Page That Asks The API, The Callback On The API's Origin, A Member's Role, The Dev Tools By Hash

**Status.** Accepted, 2026-11-20 (FE-8; report FE8_BILLING.md). FRONTEND_PLAN.md section 29's FE-8: APP-BILL-01 .. 06 with
FEB-12; the owner's FEB-42 ("build it", 2026-11-20); FE-7's FEB-43 .. FEB-45; FEB-06's codes for these screens; FEB-13
decided, not built. No ADR number is kept for the postponed "Tend" restyle.

**Context.** The plan's FE-8 waited for FEB-12: the provider's server-to-server callback was built on APP_PUBLIC_URL, the
app's own origin, which is a Cloudflare Worker with no payment webhook route, so every real payment would have been taken
at Paymob and never recorded. A real Paymob Test walk had shown the redirect saying success=true while a payment was
pending, and for a decline (P02, P54). FE-7 left a member's role unchangeable (FEB-42), invitations silent about their
sender (FEB-44), /auth/me silent about the account's ways in (FEB-45) and the dev tools installed without hashes (FEB-43).

**Decision.**

- API_PUBLIC_URL is the API's own public origin; the callback is built on it, the browser's return stays on
  APP_PUBLIC_URL. Required with BILLING_PROVIDER=paymob in staging and production; elsewhere, unset, the callback falls
  back to APP_PUBLIC_URL (OQ-2).
- The return page decides only from GET /billing/payments/{id}: success only when the status is succeeded; every 2 s for
  a minute, then every 10 s, paused while hidden; a read that never reached the API decides nothing; the redirect's query
  string is dropped unread. Which payment it follows comes from the API (the newest payable invoice of the last two hours
  and its newest attempt), never from storage - FE-2's JR-07 stands (OQ-4).
- The code's billing roles win over the plan's "owner/admin (read)": the owner reads and acts; an administrator reads the
  plan, usage and capacity and is never sent the owner's reads; a member has no Billing (OQ-5).
- Every hosted payment is one function: a fresh idempotency key per press, one POST, then a top-level navigation only to
  an absolute https URL (http on localhost in the e2e hooks build alone). Nothing of it is stored, logged or shown.
- FEB-42: PATCH /workspace/members/{user_id} moves an active member between member and administrator. An owner changes
  anyone's but an owner's and their own; an administrator promotes a member but never demotes a peer (the authority an
  administrator already has at invitation and reinstatement); ownership is handed over, never assigned. Audited as
  member_role_changed (migration 0142). No token is revoked and no event published: authorization reads the membership
  on every request (OQ-1).
- FEB-44: invitation reads carry created_at and invited_by (null for a closed account). FEB-45: /auth/me carries
  has_password and google_connected, two booleans and nothing else (OQ-7).
- FEB-43: requirements-dev.lock, compiled by uv from requirements-dev.in (which mirrors pyproject.toml's dev extra, a test
  holding them equal) and constrained by the other two locks; every dev install is the three locks by hash (OQ-6).
- FEB-13: no invoice document, tax fields or numbering; the invoice page prints as "a record of Wasla charges", never a tax
  invoice (OQ-3). Cancel "now" sits behind the workspace's typed address (OQ-8); "Ask for a refund review" is offered and
  says it moves no money (OQ-9).
- Codes added at their raise sites, same status and sentence: plan_requires_checkout, checkout_already_started,
  payment_provider_unavailable, offer_not_open, refund_already_requested, member_role_self, member_role_owner,
  member_role_admin_owner_required, member_not_active.

**Rejected.** A PDF or a tax invoice now (FEQ-17 is the owner's); a billing read role for administrators; a stream event for
payments (polled, as the plan says); "We'll email you" (no payment e-mail exists); "Add card" (no route adds one); the
plan's sessionStorage memory for the return page; `--no-build-isolation` for the editable install (it needs `editables`,
which no lock carries).

**Consequences.** The owner sets API_PUBLIC_URL and the Paymob dashboard's two URLs before the first real payment
(docs/DEPLOYMENT.md). FEB-13 waits for FEQ-17. DK-05's measured rebuild was not run in FE-8 (C: below 8 GB) and stays open.

## ADR-203 — The FE-8 Leftovers: The Billing Tabs' Place Per Width, Billing Captures Gated On Their Hard Limits, Amounts People Read

**Status.** Accepted, 2026-11-21 (the FE-8 leftovers; report FE8_LEFTOVERS.md). The owner's choices of 2026-11-21 on how
the billing screens join frontend.yml's visual-roles gate: "pages only", then "hard limits only".

**Context.** Measured for the first time, three billing pages at 1280 were outside FE-RD's hard limit (dominant 37.9–44.4 %
against at least 45 %): FE-8 had placed SettingsNav - a vertical list from `md` - inside the head band, so five stacked tabs
made the secondary-role band half the screen. Joined to the gate, the billing captures also pushed the averages outside
the bands (390: dominant 69.4, secondary 23.3; 1280: accent 5.8), chiefly through two confirmation dialogs measured as
themselves (refund review, change role: about 94 % white each). The plan cards printed limits as raw integers and storage
in bytes.

**Decision.**

- The billing tabs sit beside the page from `md` (the settings area's place, LY7-01) and, on a phone, are a wrapped row
  inside the head band. Plan cards: one a row below `xl`, two at `xl`, three from `2xl`.
- Every billing capture joins frontend.yml's visual-roles gate on its per-screen hard limits and its targets, and none
  joins the averages: the pages keep the screen's own limits (status ≤ 3 %, dominant ≥ 45 %, accent ≤ 15 %); a confirmation
  dialog captured as itself (cancel, refund review, change role), the past-due plan page and a declined return are gate
  states (status ≤ 8 %). The bands and the per-screen hard limits are unchanged. Measured with them, the averages left the
  bands (390 first; then 1280 accent 5.9 against 6, where Linux already measured exactly 6.0 for the earlier screens).
- An entitlement's amount is grouped in the screen's locale (Latin digits); a byte limit is stated in gigabytes.

**Rejected.** Widening a band or reading a hard limit differently; more secondary or accent area on the billing pages to
move the averages (a redesign); measuring the billing screens once without gating them (a measurement that is not a gate
drifts).

## ADR-204 — WhatsApp Embedded Signup and Coexistence: A Second Connect Adapter, Meta's Order, Imported History

**Status.** Accepted, 2026-11-21 (the Embedded Signup stage; report WHATSAPP_EMBEDDED_SIGNUP.md). Meta's facts were read
from its onboarding pages on 2026-11-21 (EXT-ES-01 .. 40). The owner's request of 2026-11-21: Embedded Signup and
Coexistence "like Meta's official documentation page"; the open questions OQ-1 .. OQ-12 ran on their defaults.

**Context.** A number could be connected only by pasting a token and ids (ADR-037). Meta's Embedded Signup gives a Tech
Provider a five-minute code from a popup; its Coexistence lets a business keep the WhatsApp Business app on the same
number and brings four webhook fields the parser refused (OMNI-010).

**Decision.**

- **A second adapter, the form kept** (OQ-7). Embedded Signup v5 by default, v4 accepted (OQ-1,
  `META_EMBEDDED_SIGNUP_VERSION`); Coexistence offered unless `META_EMBEDDED_SIGNUP_COEXISTENCE=false` (OQ-2).
- **Meta is asked last.** Enabled, Meta's onboarding limit counted platform-wide (OQ-12), then the plan and slot as the
  form asks them (ADR-131); only then is the code exchanged, server to server, never retried. The popup's ids are
  assertions proven with the exchanged token by the form's ownership verifier (ADR-037), with its one refusal.
- **Meta decides the mode** (`is_on_biz_app` and `platform_type` read with the token); the browser's hint is recorded.
  Coexistence: never registered, `sends_per_minute = 1200` (Meta's fixed 20 mps), echoes projected. A new number:
  registered with a six-digit PIN Wasla generates and seals like the token (OQ-10).
- **Written by the form's own claim path** (`claim_verified`), `onboarding_method = embedded_signup`; a number the
  workspace still holds is proven again on its row (ADR-041). Subscribe, then register, after the commit; a failure is
  the connection's health with a retry route, never a rollback.
- **The two syncs once, inside 24 hours**, owed by the onboarding's own row and requested by the onboarding worker;
  accepted requests never resent.
- **History is imported, never live** (OQ-3): `imported = true`, origin `external` for the business and `customer` for
  the customer; never a turn, meter, allowance, window, follow-up, opt-out or notification; idempotent per message id per
  connection (ADR-120). A declined share is recorded and not retried.
  Deliveries of every workspace are projected by one worker, each in its own savepoint (2027-01-02): what one does
  wrong is undone alone, it is tried again after a doubling wait (a minute to six hours) and failed for good, kept as
  evidence, after three days; the next delivery does not wait for it.
- **Contacts name only people who wrote** (OQ-4): an address-book `add` attaches the missing identity (ADR-118's pairing)
  and a name only to a contact Wasla holds and only where it has none; nobody is created; `remove` removes nothing.
- **Echoes through ADR-129 unchanged** (OQ-5); on a number Meta said is Cloud API-only an echo is kept, not projected.
- **Edits and revokes revise the customer's line** (OQ-8): the original kept, `edited_body` beside it; a revoke hides the
  text from every read. Never a turn.
- **`account_update`** resolved by `waba_info.waba_id`, else `entry.id`; `PARTNER_REMOVED`, `ACCOUNT_OFFBOARDED`,
  `PARTNER_APP_UNINSTALLED` disable the connection with reason and health `provider_disconnected` and Meta's reason word,
  through ENT-07's disable; nothing re-enables it but a new onboarding.
- **Release unsubscribes, never deregisters** (OQ-6). Best-effort `DELETE subscribed_apps` after the commit.
- **A dedicated Graph version for the onboarding calls** (OQ-9, the ADR-146 precedent): `META_ONBOARDING_API_VERSION`
  `v27.0`; `META_API_VERSION` stays `v21.0` and its move is its own stage before 2027-01-21.
- **The 13-day reminder** (OQ-11, `COEXISTENCE_REMINDER_DAYS`): a margin under Meta's "approximately 14 days".
- Two stream types: `whatsapp.onboarding.updated` and `message.revised`. Migration 0143.
- **In the browser** (ADR-196's adapter registry): `whatsapp-embedded` before the form, offered only when
  `GET …/embedded-signup/config` says enabled. Meta's SDK is loaded by one component on one route; its URL lives in one
  module and one browser chunk (the connection page's and home's helpers are in `lib/coexistence.ts`). That route's CSP
  alone adds `https://connect.facebook.net` and `facebook.com` for frames and requests; every other route's policy is
  unchanged. The message listener accepts `facebook.com` or a subdomain over https (Meta's `endsWith` without
  `evilfacebook.com`). The code is held in a ref, sent once with one Idempotency-Key per flow, and retried only on a
  network failure inside its five minutes. The e2e build loads the fakes' SDK and trusts their origin by a build-time
  value refused outside a development build; never a runtime switch.

**Rejected.** Trusting the popup's ids; registering a Coexistence number; calling the Deregister API; creating contacts
from an address book; letting the AI answer or meter imported history; resuming the AI after an app reply (a product
change of ADR-129); moving `META_API_VERSION` in this stage; naming a country in code or copy.

**Consequences.** The owner's Meta steps (Business Verification, App Review, the configuration id, the four webhook
fields) precede any real use; a real walk-through proves EXT-ES-12, 16, 33 (+20) and 39. History media within 14 days
(Meta's separate media webhook) is not fetched yet. The business token's lifetime is not documented by Meta and is not
invented.

## ADR-205 — Before the Module Migration: Replies Owed, Outages Handed Over, a Release That Must Be Green

**Status.** Accepted, 2026-12-30 (waves 0 and 1 of the architecture audit, architecture-audit/10-recommendations.md).
Hosting is not decided here: ARCH-06 (managed PostgreSQL with point-in-time recovery, object storage) and the staging
half of ARCH-04 wait for the owner.

**Context.** The audit found that a customer's message could be stored and never answered with nothing recording it; that
an OpenAI outage ended in silence and a dead letter; that a tag could release a commit no test had passed; and that one
session was enough to change any company.

**Decision.**

- **A reply is owed from the moment the message is stored** (ARCH-02). Ingestion writes the `agent_turns` row in the same
  transaction as the message. The recovery worker re-queues an owed turn whose job was lost; past
  `AGENT_TURN_RECOVERY_MAX_AGE_SECONDS` (an hour) it hands the conversation to a colleague, since a late automatic
  answer can be wrong by then.
- **A provider failure is answered** (ARCH-03). The customer gets the holding line, the conversation goes to a colleague,
  and the workspace is not charged. After five failures a circuit, shared through Redis and kept per model, stops calls
  for 30 seconds (ARCH-15); if Redis is away the circuit does not block anything.
- **Only a commit whose three workflows are green can be deployed** (ARCH-16), whatever started the deploy.
- **A platform change needs a sign-in from the last 15 minutes** (ARCH-08), and each member of staff has a request budget.
  `auth_time` travels in the tokens; a refresh or a workspace switch carries the old value. Tokens issued before this
  have none, so staff sign in once after the release.
- **A budget per colleague** (ARCH-21): 240 requests a minute each, charged before the workspace's 900.
- **Browser errors go to the app's own Worker** (ARCH-17), without the message; per-process metrics are read from every
  API replica and shared ones once.

**Rejected.** An outbox table for agent jobs (the `agent_turns` row already is one); answering an old message late; a
second factor for staff in this wave (it needs enrolment and recovery - wave 2); a third-party error service (customer
data would leave for a new processor); scraping every series from every replica (every `sum()` would double).

**Consequences.** No migration and no change to the API's operations or schemas. Google sign-in can finish without a
password, so for staff it is a weaker confirmation than the password. Nothing alerts on browser errors yet. Branch and
tag protection and production reviewers are GitHub settings the owner still has to turn on.

## ADR-206 — The Tend Look, Licensed: Greens Turned Blue, The Dark Sidebar Frame, Dark Theme, Colour Roles Re-measured

**Status.** Accepted, 2026-11-15 (the owner's decisions of 2026-11-15), resumed 2026-12-31 on the code of ADR-204: tokens,
fonts, primitives, the app frame, and Home and the inbox as the sample the owner reviews first. **Replaces ADR-195's design rules** (its palette, the 60 / 30 / 10 bands, the type and motion
limits, the dark top band and the blue footer) and the rules of `frontend/packages/ui/DESIGN.md` written under it.
ADR-195's licence policy (LC-01..LC-07) stands unchanged. ADR-196's shell behaviour and ADR-198's inbox keep their
structure and draw in the new tokens.

**Context.** The owner wants the customer app and the console to look exactly like the Tend admin template
(codeandchill.store, demo `demo.codeandchill.store/tend`), with every green turned to the matching blue.

**Decision.**

1. *The licence.* The owner bought the Tend template licence on 2026-11-15. All of Wasla's code is written in this
   repository; the template's CSS, JavaScript, markup, images and icons are never copied in. What is taken is the design
   (layout, type, shape, depth, motion), read from the live demo and, for item 8, from the source of the
   owner's local demo project (its arrangement and measurements; no code was copied). The purchase is the owner's record; no template file
   enters `frontend/` or the licence check (`licence-policy.json` covers packages, and none is added from the template).
2. *Colours.* Each template colour keeps its lightness and contrast and moves to Wasla's hue (OKLCH h ≈ 259; HSL
   205-225, which `tokens.test.ts` holds). Saturated colours keep their relative chroma, near-neutrals their absolute
   chroma. The table is in DESIGN.md: canvas #EEF1F5, cards #FBFCFD, text #0E1E39, muted #556681, primary #094AA3,
   sidebar #0C264D, the current-entry pill #D0E2FE, charts #2F74D6 / #7CA8ED, the template's sky category → cyan
   #08A1BB. The template's green action buttons carried white text at 3.09:1; Wasla's `action` is #1C5FC2 (6.06:1).
   Green stays only where it means OK (status `success`; the live dot). The WhatsApp logo is drawn in white or the text
   colour, never blue (Meta's brand rules).
3. *Dark theme.* The template's dark values, turned blue, redefine the same roles under `[data-theme="dark"]`. In the two
   apps the theme follows `prefers-color-scheme` until the viewer chooses with the top bar's switch; the choice lives in
   `packages/session/src/preferences-storage.ts` (the path already allow-listed for preferences in
   `STORAGE_ALLOW_FILES`; key `wasla.theme`, never a token) and is applied after hydration. The marketing site stays
   light. A unit test holds the system block equal to the chosen block; every dark role pair meets WCAG.
4. *Type.* Geist (variable) for Latin, IBM Plex Sans Arabic (400-700) for Arabic, both self-hosted OFL-1.1 (fontsource);
   base 14px; sizes 11.5-36px; weights 400-900; uppercase section labels through one ui class (`.wasla-label`),
   upper-cased by CSS under the page's `lang`, so Turkish gets İ. `check-files` allows `text-transform: uppercase` in the
   ui package only; the `uppercase` utility stays banned in apps.
5. *Shape, depth, motion.* Cards 22px, tiles 16, fields 12, the navigation entry 14, controls pills; a hairline shadow
   plus a long soft one; the template's ease cubic-bezier(0.2, 0.8, 0.2, 1); on load the page's blocks fade up one after
   another (520 ms, 60 ms apart). Under reduced motion every duration is 0 and nothing animates. Accessibility scans wait
   for finite animations before they read contrast.
6. *The frame.* The dark sidebar (248px) with the wordmark, an uppercase section label, the navigation whose current
   entry sits on a light-blue pill that slides, and a status card at the bottom; a top bar floating on the canvas with
   the search, the clock with the live state, the theme switch, the notices and "New"; the workspace switcher sits under
   the wordmark and the account at the sidebar's foot; no dark top band; no blue footer (a quiet line). From 768 to
   1023px the sidebar is a 76px icon rail; on a phone it is a floating bottom bar of four entries and "More". The
   console keeps its own sidebar blue.
7. *Colour roles in CI.* `tokens.roles.json` gains a `data` role (chart and category colours). The measurement keeps
   its method (nearest token in OKLab) and its per-screen limits (dominant ≥ 45, accent ≤ 15, status ≤ 3, text / other ≤
   25); the averages are checked per width against bands measured on the new design instead of 60 / 30 / 10, which this
   design does not aim at. Measured again on item 8's arrangement, 2026-12-31 (en and ar; 77 screens at 1280, 73 at
   390): 1280 72.6 / 25.3 / 1.5, 390 72.8 / 23.4 / 2.5; bands 1280 dominant 65-80, secondary 18-32, accent 1-6; 390
   dominant 65-80, secondary 16-30, accent 1-6 (the first measurement, 2026-11-16, had 66.9 / 31.0 / 2.0 and 69.7 /
   27.3 / 2.7). The touch-target check compares the phone's floating bar with itself only: what lies under it depends on
   the scroll, not on the layout.

8. *The template's arrangement too (the owner, 2026-12-31, second decision of the day; it replaces "Wasla's own arrangement
   stays").* The owner reviewed the first sample and asked for the demo's interface exactly, phone and tablet included;
   what the demo lacks and Wasla has keeps its place in the same style, and what the demo has and Wasla lacked is added.
   Every figure is Wasla's own data; nothing is invented to fill a card. Added: a workspace-wide search (Ctrl K), a
   "New" menu, a notices panel, the connection card, Home as "today" (greeting, four figures, the lead stages as a board
   whose buttons move a lead, who waits for an answer, usage, a message chart, unowned leads, agents, activity - the
   owner's and administrators' panels are never requested for a member), the inbox's figures, counted tabs and
   waiting list, and customers and leads as tables from 1024px. The API and the permissions are unchanged. Avatars are
   five quiet `data` tints picked from the name, hidden from screen readers because the name is beside them.

9. *What the cards say (2027-01-02).* Item 8 counted from the first hundred conversations and called an unread one
   "waiting". Both are now the API's answer, and item 8's "the API is unchanged" no longer holds: `GET
   /conversations/counts` gives every view's size in one statement, and `?awaiting_reply=true` lists the customers whose
   newest message has no reply after it - a member's, the AI's, a follow-up's or one sent from the phone; a campaign, a
   failed send and imported history answer nothing. The cost grows with the open conversations, not with the history
   (about 1 s at 40,000 open ones in one workspace and a million messages, 25 µs each), so the two-second limit stays.
   The bell also holds what needs attention and lasts while its cause does: a channel that stopped, no agent answering,
   and the billing states that stop something. The activity log speaks in words only: an action, a role, a tool, a plan
   or a channel is said by its name, or left out - never by its code - and the viewer by their own name ("Mona (you)"),
   because the sentence's verb is in the third person.

**Rejected.** Copying the template's stylesheet (licence terms and our token rule); a pure hue rotation at equal chroma
(the deep blues came out slate); keeping the template's 3.09:1 green-on-white buttons; dark mode stored in a cookie or
applied before paint by an inline script (the CSP's nonce path for one preference is not worth it; system users never
flash); a blue WhatsApp logo.

**Consequences.** Every screen restyles through the tokens and components; the marketing site takes the new fonts and
colours (light only). No screen opens on a grey heading band any more. The inbox's counts are refreshed at most every
two seconds while messages arrive.
