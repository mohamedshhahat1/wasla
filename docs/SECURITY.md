# Security

**Status: Implemented** — configuration hygiene, safe error handling, logging redaction, authentication, RBAC, tenant isolation, Meta signature verification, rate limiting, request limits, audit logging and per-workspace credential encryption at rest all exist and are tested.

Scope: the security model and its controls. Permission mechanics are in [AUTH.md](AUTH.md).

## Secrets and configuration

All secrets come from the environment. `.env` is never committed; `.env.example` documents required variables without values. No secrets in code, images, or CI logs.

## Credentials at rest

**Status: Implemented** (ADR-034, superseding ADR-009). A workspace may supply its own Meta token when it connects a number. It is encrypted with AES-256-GCM under a key ring before it reaches the database, and the plaintext exists only inside the call that receives it or the call that sends with it.

- **The workspace is bound into the ciphertext** as additional authenticated data, so a credential copied from one account row to another fails to decrypt. That copy is the obvious attack once a column of tokens exists.
- **Authenticated encryption**, so tampering fails rather than decrypting into attacker-chosen bytes that would then be used as a bearer token.
- **A key ring, not a key.** The envelope names its key by digest, so a new key can be prepended and old credentials keep working; reordering configuration cannot orphan them.
- **Write-only.** No response model contains a token; a caller learns only whether a number has its own credential.
- **No key configured is supported; plaintext is not.** Such a deployment sends through `META_ACCESS_TOKEN` as before and refuses to store a workspace credential, because "in the clear for now" is how a plaintext token column comes to exist.
- **No silent fallback.** A stored credential that cannot be decrypted fails the send rather than quietly sending as the platform, which would be a different sender identity.

**Embedded Signup (ADR-204).** The five-minute code from Meta's popup is a credential while it lives: it is sent once in one request body, exchanged at once, and never stored, logged or put in a URL - neither by the browser nor by the API. The app secret travels only in the exchange's query to Meta, as Meta's page shows it, and httpx's request log is held at WARNING so the URL is never written. The business token it yields is sealed like any workspace token. The six-digit registration PIN Wasla sets on a new number is generated from the operating system's secure generator and sealed under the same key ring with its own context (the connection's, suffixed), so neither ciphertext opens the other; it is never returned, logged or shown, and is dropped with the token on release and on Meta's disconnect. Meta's JavaScript SDK is loaded on the Embedded Signup route alone, and only that route's Content-Security-Policy admits Meta's origins.

Keys come from configuration, which puts them in the environment of every API and worker container — the same exposure `JWT_SECRET` already has. Rotation is possible (prepend a key) but not yet automated: `needs_rotation` identifies stragglers and nothing sweeps them.

## Rate limiting

**Status: Implemented** (ADR-032). Authentication is counted per client address, everything a signed-in workspace does is counted per workspace, and campaigns and template syncs carry a second, smaller budget. A refusal answers `429` with `Retry-After`.

Two properties are deliberate and both are tested. The limiter **fails open**: if Redis is unreachable the request is allowed, because a limiter that fails closed turns a cache outage into a total outage. And **the WhatsApp webhook is never limited** — Meta retries a non-2xx and eventually disables the subscription, so a 429 there loses a customer's message and then the integration. The webhook is bounded instead by signature verification, idempotency on the event id, and doing no inference on the request path.

### The browser's address through the frontend tier (FEB-01, ADR-190)

The customer app and the console sign people in through route handlers on
their own origin (ADR-189), so every login, refresh, logout and Google callback
reaches the API from the frontend tier's address. To keep each browser in its
own authentication bucket, the tier signs the address it received the request
from - on Cloudflare, `CF-Connecting-IP` - and the API believes it only when the
signature is right:

| Header | Value |
| --- | --- |
| `X-Wasla-Client-IP` | the browser's address: one IPv4 or IPv6 literal, no port, no brackets, no zone id |
| `X-Wasla-Forward-Ts` | the signing time, integer Unix seconds |
| `X-Wasla-Forward-Sig` | lowercase hex of `HMAC-SHA256(SESSION_FORWARD_SECRET, canonical)` |

```text
canonical = "v1\n" + ts + "\n" + client_ip + "\n" + METHOD + "\n" + path
```

`METHOD` is upper case; `path` is the URL path the API receives - percent-decoded,
without the query string (`/api/v1/auth/login`). The method and path bind a
signature to one route; the timestamp must be within **60 seconds** of the API's
clock either way. The comparison is constant-time and is made over the raw
header value; only then is the address normalised (an IPv4-mapped IPv6 address
counts as its IPv4 form). There is no nonce store: a replay inside the minute
asserts the same address on the same route, so it cannot choose a bucket.

**A forward that is not exactly right changes nothing, and says nothing.**
Absent, unsigned, wrongly signed, stale, signed for another route, malformed,
or any forward while `SESSION_FORWARD_SECRET` is unset: the request is counted
under the address it would have been counted under anyway (the socket, or a
`TRUSTED_PROXY_IPS` proxy's `X-Real-IP` / `X-Forwarded-For`), with no 4xx or 5xx,
so a misconfigured tier degrades to the old per-tier bucket rather than to an
outage. A browser can send the three headers (CORS allows any request header);
it cannot produce the signature. The forward is an address claim, never a
credential, and it changes nothing but the identity: every bucket's numbers, the
per-account login bucket and `TRUSTED_PROXY_IPS` behave as before.

`wasla_client_ip_forward_total{result}` counts outcomes (`valid`, `absent`,
`disabled`, `bad_signature`, `stale`, `malformed`; `absent` only when the secret
is set) and a refused forward is logged at most once a minute per result -
never the address, the signature, the timestamp or the secret. The secret is
optional, a `SecretStr`, at least 32 bytes when set, and the same value on the
API and every frontend Worker. Test vectors for the tier's signer:
`frontend/packages/api-client/fixtures/forward-signature.v1.json`. Rotating it
today means setting the new value on the API and the Workers together; for a
few seconds forwards signed with the old value fall back to the tier's address,
which is the old per-tier bucket, not a refusal.

**The e2e stack's secrets are public.** `docker-compose.e2e.yml` writes test
values for every secret, `SESSION_FORWARD_SECRET` included, into the file on
purpose. It is never deployed.

### The browser applications (FE-1, ADR-192)

The customer app and the console send the CSP of FRONTEND_PLAN.md section 18 on every page with a per-request
script nonce (`'strict-dynamic'`), `connect-src` limited to their own origin and the API origin, `frame-ancestors
'none'`, and no third-party origin; the marketing site's static policy allows no inline script or style at all (its
build refuses a page that has one). All three send `Referrer-Policy`, `Permissions-Policy` and
`X-Content-Type-Options`, and HSTS outside development. No token is stored anywhere: the only cookie any app sets is
the `wasla_locale` preference (set by a form post, never by script), and web storage stays empty - lint rules and the
e2e suite hold both. The forward signer lives in `@wasla/session/server`, server-only by lint rule; FE-2's route
handlers use it.

Every package the frontend installs is held to a licence policy the owner accepted on 2026-11-12 (FEF-06, ADR-195):
anything in the production dependency closure of the three apps - what can reach a browser - must be MIT, ISC,
Apache-2.0, BSD-2-Clause, BSD-3-Clause, 0BSD or OFL-1.1; packages used only to build and test may also be
BlueOak-1.0.0, CC0-1.0, Python-2.0 or MPL-2.0, and CC-BY-4.0 for named data-only packages. `frontend/licence-policy.json`
holds the lists and any build-only exception (exact name, version and licence; a stale one fails);
`scripts/check-licences.mjs` reads every package through pnpm and fails frontend.yml on a violation. A shipped package
is never excepted; the one named data package the owner allowed in the shipped set (`caniuse-lite`, CC-BY-4.0
browser-support data read by Next.js at build time) is listed in the policy file as the owner's decision.

### Sign-in through the session routes (FE-2, ADR-193)

The customer app signs people in through eight POST-only route handlers under `/session/*` (login, register-login,
refresh, switch, logout, logout-all, google/authorize, google/callback). They are the only code that ever sees a
refresh token, and they refuse - before any call to the API - anything but a same-origin POST: a request whose
`Origin` is not exactly the app's origin, whose `Sec-Fetch-Site` (when sent) is not `same-origin`, that lacks
`X-Wasla-Session: 1`, that is not JSON, or that is larger than 16 KiB, answers 403 (413 for size, 405 for any other
method). A cross-site form, which cannot set that header or a JSON content type, never passes.

The refresh token lives only in the `__Host-wasla_rt` cookie (`wasla_rt` over plain-HTTP development): HttpOnly,
SameSite=Strict, Path=/, host-only, Secure outside development. Page script cannot read it, no response body carries
it, and it never reaches web storage, a URL, a log or the `wasla-session` broadcast; the access token stays in memory
and is shared between the tabs of one browser. Each route calls only the API origin, signed with the forward
signature over the browser's own address (`CF-Connecting-IP` on Cloudflare), so the API's rate limits count each
browser, not the frontend tier. Google's binding cookie is relayed under the name the API set (`__Host-wasla_oauth`,
or `wasla_oauth` over plain HTTP) and cleared on the callback. Reset, invitation and Google parameters are removed from
the address bar before the page uses them, and those pages send `Referrer-Policy: no-referrer`. Error messages are
shown by code: a wrong password and an unknown account read the same, and sign-up never says an address is taken.

## Tenant isolation

**One predicate set for every knowledge query** (RAG remediation Part 2, RQ-15). The vector search, the exact-word search and the neighbour lookup apply `DocumentChunkRepository.served_predicates` - tenant on the chunk, the generation and the document, the active generation, the embedding space, the validity window and the agent's knowledge scope - so a new query path cannot write a shorter list. The exact-word query binds an OR of quoted lexemes as a parameter, never interpolated. The fused, merged, neighbour-expanded, re-ranked, alternate-query, scoped, preview and pre-retrieval paths each have a two-workspace isolation test, and mutants removing each path's predicate are killed. A knowledge scope is validated against the workspace when it is saved; an unknown id and another workspace's id are refused with the same words. The optional re-rank uses the provider already in use with `store: false` and sends only one search's already-filtered candidates - no new data processor; hosted or self-hosted re-rankers would be one and are a product decision. The search preview is administrators only.

**Every new way of reading knowledge passes an isolation gate** (FX-1.12, RAG remediation Part 1). Replacement, source-key and duplicate lookups, cross-knowledge-base listings, similar documents, originals in the object store, the retrieval-time duplicate filter and the triage command are each tested with two workspaces holding the same titles, text, hashes and filenames: no foreign id, title, text, count or object key appears in any result, refusal or listing, and a duplicate refusal never reveals that **another** workspace holds the same text - the lookups are scoped by `tenant_id`, never global. Mutants that remove each predicate are killed by those tests.

Isolation is a security control, not a filter convenience. Every tenant-owned query is scoped by `tenant_id` in repositories and services; frontend filtering is never trusted. A client-provided tenant identifier is honoured only after membership verification. Cross-tenant access attempts are explicitly tested for conversations, contacts, leads, messages, documents, embeddings, WhatsApp accounts, agents, analytics, usage, and settings.

## Input and transport

Strong Pydantic validation on every request. Parameterised SQLAlchemy queries prevent injection. Request size limits, timeouts, and retry policies on outbound calls. CORS is configured explicitly per environment, with secure response headers at the proxy and application layers.

## Webhook security

Meta webhook signature verification against the raw request body, subscription challenge verification, and idempotency keyed on WhatsApp event IDs. Rate limiting must never cause loss of Meta webhook retries.

## Outbound abuse

A platform that can write to thousands of phones at once is a spam tool unless something structurally prevents it, and the prevention is an absence rather than a control: **there is no route that accepts a phone number to message.** A campaign audience is derived from contacts the workspace already has a conversation with on the sending number, so consent exists in the data rather than in a promise the platform cannot check ([ADR-025](../DECISIONS.md), [CAMPAIGNS.md](CAMPAIGNS.md)).

Three further limits sit on top of that. Only templates Meta has approved may be broadcast, checked when the campaign is composed and again before every batch. A contact's marketing opt-out lives in the base population of the audience query rather than as an optional filter, and is re-checked at send time. And every campaign is paced by a stored rate limit — well under Meta's own throughput ceiling, because the risk being managed is the number's reputation rather than the API's capacity.

An opt-out is honoured on the inbound path, in the same transaction that stores the message, so there is no window in which a sweep can write to somebody who has already refused.

## Logging and error handling

Structured logs with request correlation IDs. API keys, access tokens, passwords, and secrets are never logged, and full sensitive customer content is avoided unless necessary. Errors surface safe messages; stack traces and internal details are never returned in production responses. Exceptions are never silently swallowed.

## Auditing

Privileged and administrative actions are recorded in an audit log, including platform owner actions, which never bypass auditing.

## Supply chain

Production Python dependencies and the build backend are resolved in
`requirements.lock` and `requirements-build.lock`, with hashes checked by pip
in the Docker builder. The application wheel is then installed without
dependency resolution or build isolation - after the code is copied, while the
locked install reads only the lock files, so a code-only rebuild reuses the
hashed dependency layer instead of reinstalling it (ADR-201). The Python, PostgreSQL/pgvector,
Redis, nginx, Prometheus, and Alertmanager production inputs use registry
digests. `security.yml` continues to run pip-audit, secret scanning, and Trivy.

**The scheduled scan audits what ships (RGM-21, ADR-188).** Its jobs install
exactly as `ci.yml` does - the three locks by hash (the runtime, the build
backend and, since FEB-43, the dev tools in `requirements-dev.lock`), then the
project without its dependencies - and run `scripts/check_installed_lock.py` and
`pip check` before anything else, so a scan never runs on versions the image
does not carry. The dependency job prints the audited versions, then audits the
locks themselves (`pip-audit -r requirements.lock -r requirements-build.lock
--no-deps --disable-pip`) and, separately, the installed environment, which adds
the development tools. pip-audit is pinned and installed in its own virtual
environment so it cannot move a locked package. An advisory with a published fix
is fixed by a lock bump, never ignored; an advisory with no fixed release may be
listed with `--ignore-vuln <ID>` only with a comment naming the package, the
reason, the date reviewed and the report that decided it. Before 2026-11 the
scan resolved `pyproject.toml` afresh and audited that environment: 36 of 64
packages were not the lock's, and none of the 24 advisories in the image were
reported.

**The dev tools are hashed too (FEB-43, ADR-202).** `requirements-dev.lock` is
compiled from `requirements-dev.in`, which mirrors `pyproject.toml`'s `dev`
extra pin for pin (`tests/unit/test_dev_lock.py` fails when they differ), and
constrained by the two other locks, so a package both need resolves to the
runtime lock's version. Every CI job and the e2e image install it with
`--require-hashes`; nothing installs `.[dev]` any more. To change a tool, edit its
pin in `pyproject.toml` and `requirements-dev.in`, recompile the lock with the
command in its header, and commit all three.

Review updates at least monthly and promptly after a relevant advisory. With
uv, regenerate the three locks using the command recorded at the top of each lock
file (Python 3.12, Linux x86-64), review the complete version and hash diff,
and build the Docker image. Resolve new image digests from the upstream
registry; do not guess or copy a digest from another tag. Update the matching
Dockerfile and production Compose references together. Run CI and the security
workflow before release. A digest pin controls which image is pulled; it does
not replace vulnerability scanning or scheduled updates.

## Request limits

**Status: Implemented.** A body larger than `MAX_REQUEST_BYTES` is refused with `413` **before it is read** — a limit applied after buffering has already spent the memory it exists to protect — and a request that declares no length is counted as it streams. A handler that runs past `REQUEST_TIMEOUT_SECONDS` answers `504`, which bounds a pooled database connection being held rather than the client's patience.

Both are configured in nginx as well, and both are here anyway: nginx is one deployment topology, not a property of the software. Run the container directly or put a different proxy in front and every limit configured there disappears silently.

The WhatsApp webhook is exempt from the timeout, for the reason it is exempt from rate limiting: a timed-out delivery is a non-2xx that Meta retries until the subscription is disabled. It keeps the body cap, because that protects memory rather than shedding load.

## Audit trail

**Status: Implemented** (ADR-033). `audit_logs` records deliberate acts: who was let into a workspace, which numbers were connected or disabled, every change to what a workspace pays, and every campaign scheduled or cancelled. A workspace reads its own trail at `GET /api/v1/audit-logs` (owners and administrators); platform staff read every entry, including the platform's own, at `GET /api/v1/platform/audit-logs`.

Four properties, each chosen against a specific failure:

- **Append-only.** No route, repository method or service call updates or deletes an entry. The ability to rewrite the record of what you did does not exist to be misused.
- **Labels are copied, not joined.** An entry names `owner@example.com`, not a user id, and keeps naming them after the account is deleted — `actor_id` is `SET NULL`, never `CASCADE`. The interesting entries are always about things that have since been removed.
- **Staged in the same transaction as the act.** An entry cannot survive the rollback of the thing it describes, and an act cannot succeed while its entry fails.
- **The platform is not exempt.** A payment recorded or an invoice voided by platform staff is written to *that workspace's* trail, attributed to the staff member. The customer is entitled to see who marked their invoice paid.

**Ordinary reads are deliberately not audited**: they would bury the entries that matter, and they are the wrong tool for that question.

**A platform session is not enough to change anything** (ADR-205). Every `/platform/*` route counts against its staff member's own budget (`RATE_LIMIT_PLATFORM_PER_MINUTE`, 120), and every one that is not a read needs a sign-in from the last `PLATFORM_RECENT_SIGN_IN_SECONDS` (15 minutes). Past it the answer is `403 recent_sign_in_required`, and signing in again - by password or Google - is what lifts it. The time travels in the token as `auth_time`; refreshing or switching workspace carries the old one forward, because neither proves anything. This is not a second factor: a stolen password still opens these routes, and a second factor for staff is the next step.

**Platform staff reading across workspaces are the one exception** (ADR-095). What makes those different is not that they are reads, it is whose data they are — a workspace administrator reading their own inbox is looking at their own business, and a platform administrator reading the estate is looking at somebody else's. There are a handful of such people making a handful of requests a day, so the volume argument does not reach them, and "who looked at our workspace" is a question a customer is entitled to have answered.

| Route | Action | Target workspace | What the entry stores |
| --- | --- | --- | --- |
| `GET /api/v1/platform/overview` | `platform_overview_read` | none — the figures are aggregates | resource class, whether a window was given |
| `GET /api/v1/platform/tenants` | `platform_workspaces_read` | none | resource class, count returned, whether searched, whether filtered |
| `GET /api/v1/platform/audit-logs` | `platform_audit_log_read` | recorded when narrowed to one | resource class, count returned |

The entry names the *class* of data reached and never the data. **No search term** — somebody looking for one business types an address as readily as a company name, so recording it would make the trail a copy of the thing it exists to police. No workspace name, no filter values, no customer content. A workspace id is recorded where the read was narrowed to one, because that is the subject of the entry rather than its payload.

The entry is written **after** the read rather than in a dependency, so a request the guard refused leaves nothing: a trail that cannot tell "somebody read this" from "somebody tried" is one nobody can act on. And it fails closed for free — the entry is staged in the request's own transaction, which `CommittingRoute` commits before the response is emitted, so a failure to record the access is a failure to serve it.

## Sessions and revocation

Tokens carry a `ver` claim holding the value of `users.token_version` when they
were minted, and both the access token and the refresh token are checked against
that column on use (ADR-036). Raising it by one ends every session that person
holds.

The access-token check rides the user row `get_current_user` already loads to
verify `is_active`, so it costs no extra query — which is why revocation is
immediate rather than waiting out the fifteen-minute access lifetime.

| Action | Who may do it | Effect |
|---|---|---|
| `POST /auth/logout-all` | The account holder | Ends every session, including the calling one. The account stays usable; sign in again. |
| `POST /auth/password` | The account holder, proving the current password | Replaces the password and ends every session. |
| `POST /auth/password/set` | The account holder, proving nothing but the session | Sets a **first** password on an account that has none; refused when one exists. Ends every session. |
| `POST /platform/users/{id}/disable` | Platform staff | Suspends the account and ends every session. |
| `POST /platform/users/{id}/enable` | Platform staff | Restores the account **and bumps again**, so tokens from before the suspension stay dead. |
| `POST /auth/logout` | Anyone holding the token | Revokes that one refresh token via the Redis denylist. |

Three properties worth stating because they are easy to get wrong:

- **Re-enabling bumps the version.** Without it, a disable/enable cycle would
  hand pre-suspension tokens their authority back — resurrecting exactly the
  credentials the disable existed to kill.
- **A token with no `ver` claim is refused.** Tokens minted before migration
  `0021` stop working, so applying it signs out every open session once.
  Treating them as current would exempt precisely the tokens this mechanism
  exists to revoke.
- **Disabling an account is a platform action, not a workspace one.** An account
  is a global identity; a tenant administrator able to disable one could evict
  somebody from workspaces that administrator has nothing to do with.

The Redis refresh denylist still handles ordinary rotation within a session.
Neither replaces the other, and because the version check reads PostgreSQL, a
Redis outage no longer makes revocation impossible.

## Password reset — shipped, and built to the list written before it

**`POST /auth/password-reset/request` and `POST /auth/password-reset/confirm`
exist** (ADR-042). They were blocked until this repository could send email,
because a reset serves somebody who *cannot* sign in: its one-time token has to
reach an address that person controls, and delivery is the security control.

This section previously recorded what a reset would need before it was written,
so that it would not be redesigned under pressure. That list is now the
implementation, item for item:

- **A one-time token stored only as a hash.** 32 random bytes; only its SHA-256
  reaches `password_reset_tokens`. A stolen database yields nothing usable.
- **A short expiry.** 30 minutes.
- **Single-use invalidation.** `consumed_at` is written by an atomic `UPDATE`,
  so racing confirmations produce exactly one winner.
- **Superseding.** Issuing a new token, or completing a reset, marks every other
  outstanding token for the account `superseded_at` — asking repeatedly narrows
  the live surface to one link rather than accumulating them.
- **An identical response either way.** Registered, unknown, suspended and
  passwordless addresses all receive `202` with the same body, so the endpoint
  is not an oracle for which addresses have accounts.
- **Two independent request budgets.** Both routes carry the client-address
  credential limit; reset requests additionally consume a canonical-account
  budget (3/hour by default), so source-IP rotation cannot flood one mailbox.
  Both use ADR-040's bounded process-local fallback when Redis is unavailable.
- **A session bump on success.** `token_version` is raised, so every access and
  refresh token dies with the old password (ADR-036), and the account is told
  through the outbox in the same transaction.
- **The token never logged and never returned through the API.** Its outbox
  context is AES-256-GCM ciphertext under the application key ring; only the
  worker decrypts it, and context is cleared when sent or permanently failed.
- **Tests covering replay and expiry.** `tests/integration/test_password_reset.py`
  covers reuse, expiry, supersession, enumeration, the constant refusal, and
  that no token reaches the audit trail.

The invitation flow used to take the shortcut this one refuses — returning the
token in the API response — and no longer does (ADR-057). The argument for it
was that an invitation's caller is an authenticated administrator already
trusted to hold the token. That was true and beside the point: a 201 body
travels to reverse-proxy logs, APM payloads and browser captures, and the token
both joins a workspace and, in combination with a second defect, could claim a
Google-only account. Both credentials now travel only in the email addressed to
the mailbox being proven.

**`POST /auth/password`** remains the authenticated password *change*: the
current password is the proof, so nothing has to be delivered anywhere.

**`POST /auth/password/set`** is the first-password route for an account that
has never had one — which today means an account created by Google sign-in
(ADR-057). The session is the proof, because there is no current password to
give; an account that already has a hash is refused, so this is not a second way
to replace one without knowing it. It reuses the change flow's policy exactly:
same strength rule, same `token_version` bump, same audit action, same notice.

All three notify the account holder afterwards.

**Email verification gates business authority but not account recovery.** See
the section below and `docs/EMAIL_VERIFICATION.md`.

## Email verification — a six-digit code that proves an inbox

**`POST /auth/email/verification/send` and `.../verify` exist** (ADR-043).
Both require a session and act only on the calling account.

The controls, and why each differs from the reset flow where it does:

- **An Argon2 verifier, not SHA-256.** A reset token is 256 bits of randomness
  and there is nothing to brute-force. Six digits is a million candidates, so a
  fast hash over a stolen database would surrender every live code. The price is
  that a code cannot be a lookup key — challenges are found by account.
- **A short expiry.** Ten minutes by default, `EMAIL_VERIFICATION_TTL_SECONDS`,
  bounded to 60–3600 and refused outside that range in every environment rather
  than clamped.
- **A per-challenge attempt cap** the reset token does not need, because its
  token cannot be guessed. `EMAIL_VERIFICATION_MAX_ATTEMPTS`, bounded 1–10,
  counted by the database and counted *before* the code is compared.
- **Single use, and superseded on reissue** — the reset flow's two mechanisms,
  plus a partial unique index so the database itself refuses a second live
  challenge.
- **No enumeration surface rather than a mitigated one.** There is no
  unauthenticated send endpoint. Neither route accepts an address or an account
  id, so there is nothing to probe and no way to make the platform mail a
  stranger.
- **Bound to the address, not only the account.** Each challenge records the
  address it was issued for. There is no email-change flow yet; when there is,
  a code sent to the old mailbox already cannot verify the new one.
- **Rate limited per account, following ADR-040.** Both policies carry the
  process-local fallback. Keying by account is safe only because the routes
  require that account's session, so nobody can spend a stranger's budget —
  the limit is not an attacker-triggerable lockout.
- **Never logged, never returned, never in a URL.** Covered by a regression
  test that drives both endpoints with a known code and asserts it appears in
  no captured log record and in no audit row.

**It unlocks business authority through one central dependency.** Login,
refresh, logout, password recovery, and verification stay usable before the
timestamp is set; workspace and platform operations do not.

## Google sign-in — a second issuer, and two rules about what it may change

The design, the five ADRs and the flow are in [GOOGLE_OAUTH.md](GOOGLE_OAUTH.md).
Two properties belong here because they are the ones a later change is most
likely to undo by accident.

**A verified Google address never claims an existing account.** A first login
onto an address that already has a Wasla account is refused with `409`, never
signed in and never linked (ADR-049). The caller has proven control of a
*mailbox*; that is not proof of anything about an account registered under it,
which may have been opened by whoever held the address before them. Linking is
authenticated and deliberate, and binds to the account recorded server-side when
the flow began — not to the address in the token.

**A later Google login never moves an account to a new address.** `users.email`
is written once, at enrolment, and never refreshed; once an identity row exists
the email claim is not consulted at all. If it were, control of a Google account
would become the power to move a Wasla account onto any address Google would
attest to, and every password reset thereafter would follow. The display claims
— name and picture — *are* refreshed every login, which is what makes the
address standing still a decision rather than the refresh failing to run;
`tests/unit/test_google_profile.py` and
`tests/integration/test_google_profile.py` assert exactly that pairing.

**The `picture` claim is validated at the boundary, not escaped at the edge.**
It is the one claim whose value is handed straight to a browser, and a signature
is not a safety guarantee: Google signs what the account says, so a
`javascript:` or `data:` URL arrives perfectly signed. Only `https`, with a
host, within the column length is stored; everything else becomes no picture,
never a refused login. Validating on the way in means the column cannot hold a
value that is dangerous for *any* consumer to render, including one written
later that forgets. The hostile shapes are enumerated in
`tests/unit/test_google_oidc.py`.

**No Google credential is stored** — no ID token, access token, authorization
code, and no refresh token, because `access_type=online` means Google never
issues one. "It is never issued" is a stronger guarantee than "do not store it".

## Account and workspace lifecycle

This section was a list of gaps and had gone badly stale — it claimed
`memberships` has no `status` column and that no `/members` router exists, both
of which stopped being true with ADR-038, and it predated the workspace
lifecycle entirely. What follows is the current state, with the real remaining
gaps at the end.

### The three operations, and why they are three

Collapsing any pair of these would hand somebody authority they must not have.

| Operation | Route | Reaches | Never reaches |
|---|---|---|---|
| **Remove a member** | `DELETE /workspace/members/{user_id}` | one membership, in one workspace | the person's account, sessions, or other workspaces |
| **Delete a workspace** | `DELETE /workspace` (owner) | the tenant and its memberships | any member's account, or any other tenant |
| **Delete an account** | `DELETE /auth/me` (self) or `DELETE /platform/users/{id}` (staff) | one global identity | anybody else's identity |

**Platform deletion of a last owner suspends the workspace rather than
refusing.** An abusive or compromised account must not become undeletable by
owning something, so the deletion succeeds - and an ACTIVE workspace with zero
owners is a state nobody can administer, because inviting an owner, changing the
plan and closing the workspace are all owner-only. The workspace is suspended,
the reason is audited (`last_owner_removed_by_platform`), and
`POST /platform/tenants/{id}/ownership` puts it back under somebody's control.
Restoration is refused until it has. Self-deletion, by contrast, *is* refused
while the caller is a last owner: they always have a way to hand over first, so
refusing costs one step and saves a workspace.

**No workspace role reaches a global identity.** Not member, not admin, not
owner. `DELETE /auth/me` names no target, and `DELETE /platform/users/{id}`
requires a platform role that owning a workspace does not confer — so there is
no combination of the two that gets there. This is asserted at the routes in
`tests/integration/test_account_self_deletion.py`, not merely intended.

### Closing an account

Requires the current password. An account with none — created by Google sign-in
— is refused and told to set one first, which is the same rule disconnecting
Google follows (ADR-057) and is deliberately not softened: setting a password
bumps the token version and emails the account, so a stolen session alone cannot
reach this route silently. A "recent authentication" check would be the weak
option here, because an access token is at most fifteen minutes old by
construction and a refresh token can mint fresh ones for a fortnight.

Refused while the caller is the last owner of a live workspace, with those
workspaces named in the response so a client can offer the two ways out. The
alternative is silently stranding a workspace nobody can administer.

On success the identity is tombstoned, every session dies, every membership is
withdrawn, and the federated identity row is **kept** — so a later Google
sign-in resolves to a deleted account and is refused, rather than the subject
being freed to create a new account on an address the tombstone still holds.

**The address is reserved permanently**, and that is a decision rather than a
side effect: releasing it would let a stranger register the address a closed
account used and inherit whatever a colleague's memory, an old invitation or a
support ticket still associates with it.

### Suspending a workspace

Platform authority, reversible, and enforced in one place:
`get_active_workspace` reads `Tenant.is_active` on every request, so every
workspace-scoped route refuses at once and none of them had to be changed. No
session is revoked — that would sign people out of their *other* workspaces,
which punishes the wrong people for a decision about one.

### Retention and erasure

**Deletion is a tombstone, and a tombstone is not erasure.** Saying otherwise is
the claim this section exists to avoid making. Access stops at once; the rows
stay for a configured window and are then erased by the `purge` worker.

```
T0  workspace deleted    access stops, subscription cancelled, cards revoked
                         purge_due_at stamped from WORKSPACE_DELETION_RETENTION_DAYS
T0 + 30 days             operational data erased, purged_at recorded
for ever                 invoices, payments, subscriptions, audit log
```

The window is **stamped on the row at deletion**, not computed at purge time:
the promise made to a customer is the one that was in force the day they left,
and an operator shortening the setting must not retroactively bring forward the
erasure of data already tombstoned.

Thirty days is a **product default**, not a legal determination. Whether it
satisfies any particular regulation is a question for somebody qualified to
answer it.

#### The classification

Every one of the twenty-nine tenant-scoped tables is in exactly one column, and
a test asserts the partition is total — a table added later has to be sorted
before it can ship.

| Treatment | Tables | Why |
|---|---|---|
| **Erased** | conversations, messages, message media and sentiment, contacts, leads with their notes and activities, follow-ups, campaigns and recipients, agents and tool grants, knowledge bases, documents, chunks, WhatsApp accounts, templates and events, outbound email, unaccepted invitations, usage and analytics events | The customer's business data. Nothing here answers a question anybody is entitled to ask once the customer is gone and the window has passed. |
| **Retained for ever** | invoices, payments, `payment_events`, subscriptions, audit logs | Accounting and evidentiary records. A tax authority, a chargeback, a reconciliation and a dispute all arrive afterwards. A purge that took them would destroy financial history to satisfy a policy nobody wrote down as requiring it. |
| **Revoked at deletion** | payment methods | The card token is revoked in the deletion transaction — that is when it stops being usable — and the row is erased at purge. |
| **Left alone** | memberships | Already revoked at deletion. Records who was in the workspace and when they left; carries no customer content. |

**Object storage is deleted after the database commit**, not inside it. A crash
between them leaves orphaned objects, which cost storage and disclose nothing
new; the other ordering would leave rows pointing at files that are already gone.

**Anonymisation was considered and rejected** for `usage_events` and
`analytics_events`. Detaching them — `tenant_id` to NULL — would keep
platform-wide historical totals intact and would require making that column
nullable on the two highest-volume tables in the schema. That trades the
invariant tenant isolation rests on (*every tenant-scoped row has a tenant*) for
a reporting nicety. They are erased instead, and the honest consequence is that
platform totals shift downward when a purge runs.

#### Account deletion

The same shape, with a smaller scope. Closing an account immediately revokes
every session, blocks authentication, withdraws every membership and tombstones
the identity. The address stays reserved for ever and the federated identity row
is kept — deleting it would free the Google `sub` while the address stayed
reserved, and the next sign-in would hit a uniqueness error where a clean
refusal belongs.

A workspace's financial records are **not** touched by an account deletion.
They belong to the workspace, and the workspace may still be running under
somebody else.

### What is genuinely still missing

- **No restore-after-delete API.** The data is present during the retention
  window and there is no route that brings a workspace back; recovery is an
  operator procedure ([RUNBOOK.md](RUNBOOK.md)). Adding one is a real product
  decision — it would need the subscription reconciled and the revoked
  integrations deliberately *not* resurrected.
- **No erasure of provider-side records.** Paymob keeps its own transaction
  history and this system does not reach into it.
- **Revocation is per-user, not per-session.** Signing one device out while
  leaving another alone would need a session table (ADR-036 records why one was
  not built).
- **`POST /auth/logout` is unauthenticated.** Revoking a token you hold is
  legitimate, but so is revoking one you stole. It now carries a per-address
  budget (ADR-040), which bounds the abuse rather than removing it.

## Response surface

**Validation errors do not repeat what was sent.** Pydantic's `errors()` carries
an `input` key holding the offending value verbatim; it was serialised straight
into the 422 body in every environment, and a rejected over-length password came
back in full. A 422 travels — reverse-proxy access logs, APM payloads, browser
HAR captures, client-side reporters — so that was a credential in all of them.
`loc`, `type` and `msg` are kept; `input`, `url` and `ctx` are stripped.

**Security headers are set by the application, not only by nginx.** nginx is one
deployment topology: `docker-compose.prod.yml` runs the API as its own container
and the image can be run directly, and in both, a header configured only in the
proxy is absent.

| Header | Value | Why |
|---|---|---|
| `X-Content-Type-Options` | `nosniff` | Customer-uploaded media is served through the API; sniffing is the difference between download and execution on this origin |
| `X-Frame-Options` | `DENY` | With `frame-ancestors 'none'` |
| `Referrer-Policy` | `no-referrer` | URLs here carry conversation, lead and media identifiers |
| `Content-Security-Policy` | `default-src 'none'` + narrow allowances | A JSON API; the allowances exist only for the Swagger UI in non-production |
| `Cache-Control` | `no-store` | Responses carry workspace data and access tokens |
| `Strict-Transport-Security` | 1 year | **Only when the request arrived over HTTPS**, and the forwarded protocol is believed only from a peer in `TRUSTED_PROXY_IPS` |

## Outbound requests and SSRF

One URL is not constructed here: the WhatsApp media location, which arrives in a
provider response. It passes through `app/shared/security/net.py` before it is fetched, and
so does every redirect hop.

Every *other* outbound URL is a constant, and every other client is guarded
anyway (ADR-067). The reason is not that a constant can be dangerous; it is that
"which clients are guarded?" must have one answer rather than a list somebody
has to keep current. It stopped having one answer once — the Paymob client was
built by hand and carried the payment secret key (SEC-08) — so the claim is now
an assertion over every integration in `tests/unit/test_outbound_pinning.py`
rather than a sentence here.

Correcting an earlier audit note: it claimed the fetch carries a bearer token
across redirects. **It does not** — httpx strips `Authorization` when the origin
changes, and `tests/unit/test_outbound_url_safety.py` pins that against the
installed version. What is real is that the request happens at all: the worker
sits inside the deployment network where `169.254.169.254` answers with instance
credentials and `127.0.0.1:6379` is the Redis holding the refresh-token denylist,
and the fetched body is stored as media and readable back through the API.

Enforced: `https` only; every hop validated, not just the first; judged by
resolved **address** rather than hostname, so a name pointing at metadata does
not pass; IPv4-mapped IPv6 forms handled; at most three redirects.

**DNS rebinding was defeated later**, and this paragraph used to say it had been
deferred. `GuardedTransport` resolves once, judges every address and connects to
a literal, so there is no second resolution to poison. The detail is in the
findings list below; it is corrected here because a reader who stops at this
section should not leave believing the hole is open.

## Request limits

The webhook has its own, tighter body cap (`WEBHOOK_MAX_REQUEST_BYTES`, 3 MiB -
Meta's documented maximum delivery, OMNI-034) because it is the one endpoint an
unauthenticated caller can reach and signature verification happens *after* the
body is read. It was 1 MiB until the omnichannel final remediation, which
refused legitimate 1.47 MB deliveries on every retry; a refusal is now counted
(`wasla_http_body_too_large_total{route_group}`) and alerts
(`WebhookBodyTooLarge`). The general 32 MB allowance exists
for media uploads by signed-in colleagues. The cap is applied as a `min`, so
lowering `MAX_REQUEST_BYTES` can never loosen the webhook — an existing test
caught that exact regression.

The webhook remains exempt from the request **timeout** and from rate limiting
(ADR-032): a non-2xx is retried by Meta and eventually costs the subscription.

## Production fails closed

`Settings` refuses to start when configuration would be unsafe. Verified in a
container, not only in tests:

| Condition | Environments | Result |
|---|---|---|
| `JWT_SECRET` missing, placeholder, or under 32 chars | all except `test` | refuses to start |
| `DEBUG` enabled | production | refuses to start |
| `DOCS_ENABLED` true | production | refuses to start |
| `META_APP_SECRET` missing | production | refuses to start |
| `CORS_ORIGINS` contains `*` | production | refuses to start |

The CORS rule exists because the middleware sets `allow_credentials=True`, and
Starlette answers wildcard-plus-credentials by echoing whatever `Origin` arrives.
Bearer-token authentication limits the damage, but "the other control saves us"
is not a reason to ship the combination.

## What each environment may be lax about

Two guards used to read `settings.is_production`, and the property they were
protecting is not "is this called production" — it is **can somebody outside
this machine reach it**. `staging` is a first-class tier here and *must* be
internet-reachable, because Meta delivers webhooks to it, so a check naming
production exactly left the tier most likely to hold real customer data behind
the weakest door.

Both now read `Settings.is_developer_environment`, a closed list of `local` and
`test`. Closed rather than open, so a tier added later is on the safe side by
default — the same correction the signing-key rule already had.

| | `local` | `test` | `staging` | `production` |
|---|---|---|---|---|
| WhatsApp webhook, no `META_APP_SECRET` | accepted, warned | accepted, warned | **503** | refuses to start |
| WhatsApp webhook, no signature | accepted, warned | accepted, warned | **403** | **403** |
| WhatsApp webhook, bad signature | **403** | **403** | **403** | **403** |
| WhatsApp webhook, valid signature | accepted | accepted | accepted | accepted |
| 500 response body | exception + message | exception + message | **sanitised** | **sanitised** |

Three things that table is saying deliberately:

- **503, not 403, for a missing secret.** A deployment that cannot authenticate
  anything must refuse everything, and the refusal has to be the kind Meta
  retries — dropping real deliveries while somebody fixes a variable would be
  the wrong trade. Paymob and Resend already answered this way.
- **Production never reached that branch.** `_validate_hardening` refuses to
  start production without `META_APP_SECRET`, which is why staging was the only
  tier where the fail-open could run. That gate stays production-only on
  purpose — a staging tier that has not connected WhatsApp yet should still
  boot — so the runtime guard does not lean on it, and both are tested.
- **The sanitised body still carries the request id.** The exception goes to the
  log; what the caller gets is the identifier that finds it. Suppressing the
  detail without that would trade a disclosure for an unanswerable support
  ticket.

What a leaked 500 body actually cost: an exception raised deep in a driver
quotes the thing it could not reach, and that is a hostname and sometimes a
credential.

## Every outbound client is guarded, and that is now discovered

`build_guarded_client` resolves a host once, refuses any answer that is not
publicly routable, and connects to the literal address it judged — keeping the
original hostname in `Host` and in the TLS server name. Every integration uses
it: OpenAI's responses and embeddings clients, WhatsApp, the WhatsApp ownership
probe, Google's token and JWKS fetches, Paymob and Resend.

Resend did not. It built `httpx.AsyncClient(timeout=…, transport=self._transport)`
and `self._transport` is `None` in production, so every real send went out on
httpx's default transport with no address check, carrying `RESEND_API_KEY` in an
Authorization header.

The interesting part is that a test asserting "every client any integration
hands out is guarded" was green over a dict literal of exactly four clients —
which is the failure mode ADR-067 named when it wrote the rule down: *a rule
with an exception is a list, and lists go stale*. So the list is gone. Every
module under `app/` is parsed for two facts — does it call
`httpx.AsyncClient(...)`, does it reference `build_guarded_client` — and one
that does the first without the second fails CI unless it is an exemption with
a stated reason.

There is one exemption. The object store builds a plain client because its
endpoint comes from `Settings` and from nowhere else, and `http://minio:9000`
is the correct value for a self-hosted stack; guarding it would make the
ordinary deployment unreachable while protecting against nothing. That is
asserted rather than asserted-in-a-comment: a separate test checks that no
request, provider response or database row can influence the endpoint.

## CSRF

**Not applicable, and this is a conclusion rather than an omission.**
Authentication is `Authorization: Bearer` only — there is no cookie anywhere in
the application, no session cookie, and no `Set-Cookie` on any response. A
browser does not attach an `Authorization` header to a cross-site request on its
own, so there is nothing for a forged request to ride. If a cookie transport is
ever added, CSRF protection has to be added with it.

## Container hardening

The image runs as an unprivileged user (`USER wasla`, uid 1001), verified in a
running container. The three application services in `docker-compose.prod.yml`
additionally carry `cap_drop: ALL` and `no-new-privileges:true` — the latter is
what makes the former durable rather than advisory. PostgreSQL, Redis and nginx
keep their defaults: the databases write their own data directories and nginx
binds 80/443.

## Payment callbacks — the one endpoint that decides money moved

`POST /api/v1/webhooks/paymob` is unauthenticated by necessity and settles
invoices, which makes it the highest-value target in the application: a
callback that can be forged is a way to get the product for free.

| Concern | Defence |
| --- | --- |
| Forged callback | HMAC-SHA512 over the twenty fields Paymob documents, compared with `hmac.compare_digest`. Pinned to the vendor's published worked example, so a wrong field order fails in CI rather than against a live account |
| Tampered amount | `amount_cents` is inside the signed set, so raising it breaks the digest — and the amount is checked against the invoice afterwards regardless |
| Replay / provider retry | `UNIQUE(provider, provider_event_id)` on `payment_events`; the insert is the claim, so two simultaneous retries cannot both proceed |
| Cross-tenant settlement | The payment is matched by a reference *we* generated, then loaded through a tenant-scoped repository — a leaked reference still reaches nothing from another workspace |
| Customer-chosen price | The checkout request carries a plan code only; the price is read from the database. `extra="forbid"` makes sending `amount` a 422 |
| Private plan self-selection | `is_public` is enforced on the checkout path as well as on plan selection |
| Card data | Never touches this infrastructure. Redirection means Paymob collects it; the callback carries the last four digits and they are not persisted |
| Secret disclosure | The API key appears only in one `Authorization` header; the HMAC secret only inside `compare_digest`. Neither the sent digest nor the expected one is logged — writing the expected value beside a rejected one turns a refusal into an oracle |
| Misconfiguration | `BILLING_PROVIDER=paymob` without every credential refuses to boot, in every environment. A callback with no provider configured is 503, never 200 |
| Mismatched key modes | A live secret key with a test public key creates a real intention behind a test payment page — nothing is collected and every callback is for money that does not exist. Both halves look valid alone, so the pair is checked at startup |
| Test keys in production | Refused at startup. Every payment would be pretend and every customer would get the product free, while the dashboard looked busy |
| Illegal state transitions | `PAYMENT_TRANSITIONS` and `INVOICE_TRANSITIONS`. A signed callback claiming a refunded payment succeeded is refused rather than believed, and a paid invoice cannot be settled twice |
| Callback progression lost | `provider_event_id` pairs the transaction with the state reported, so `pending` then `success` is two events rather than a duplicate — and a refund notification on the original transaction is not swallowed |
| Credential echoed in a provider error | Paymob quotes the request back in error bodies. Truncation bounds how much returns and not *what*, so this deployment's own secret and HMAC keys are removed from the text before it reaches an exception or a log |
| Refund of somebody else's payment | Tenant-scoped lookup answering not-found, and the amount is the payment's own balance rather than anything a caller sends |
| Stored provider payload | None. `payment_events.detail` is a sentence written by this application; the callback body carries a masked card number, billing details and a redirect URL containing a bearer token, and none of it is persisted |

**The customer's redirect settles nothing.** Paymob sends the browser back with
the transaction in the query string; anybody can visit a URL, and no endpoint
reads it. Only the server-to-server callback moves billing state.

## Verified controls

Confirmed behaviourally during this audit rather than by reading:

- **Credential encryption at rest** — AES-256-GCM, per-encryption random nonce,
  versioned envelope, key ring. A ciphertext moved to another workspace is
  refused (AAD binding), an unknown key is refused, corrupted ciphertext is
  refused, a malformed envelope is refused, and identical plaintext encrypts
  differently each time.
- **Logging carries no secrets.** Every logger call was traced: the hits on
  credential-shaped names are event *names* (`password_changed`) or identifiers
  (`jti`, `key_id`), never values. No schema exposes `hashed_password`,
  `token_hash` or `access_token_encrypted`. Audit metadata carries only a
  version counter.
- **CI permissions are minimal** — `contents: read`, with `packages: write` only
  on the deploy workflow.

## Closed since the last review

- **A WhatsApp number is claimed by proving control of it** (W-02 / M-01,
  ADR-037). The connect request carries a Meta access token; the claim is
  verified against the Graph API for that exact `phone_number_id` before
  anything is written, and the business account, display number and verified
  name come from Meta's answer rather than the request. The platform credential
  is deliberately not a route to this: it can read every number the platform is
  connected to, so a claim proven with it would prove nothing about the
  workspace making it. Every failure — wrong number, revoked token, Graph
  outage, malformed reply — is one refusal with one message, and Meta's error
  text is logged with its numeric code and never returned.
- **A workspace can withdraw one member's access** (W-03a, ADR-038).
  `memberships.status`, enforced in `get_active_workspace`, which every
  workspace-scoped route already resolves — so it takes effect on the next
  request without touching that person's account, their other workspaces, or
  their tokens.
- **A replayed refresh token tears the session estate down** (W-10, ADR-039).
  Spending is a single atomic `SET NX`; losing that race raises
  `users.token_version` and writes an audit entry, committed before the refusal
  is raised so the revocation survives the failed request.
- **GitHub Actions are pinned by commit SHA**, with the tag kept as a trailing
  comment. A retagged or compromised action can no longer run with the
  workflow's token — which matters most on the deploy workflow, where that token
  has `packages: write` and the job holds a deployment SSH key.
- **Redis requires a password in production** (W-05). The private network was the
  old argument for leaving it open, and it is not enough given what this Redis
  holds: the spent-refresh-token denylist. Anything that can write to it can
  delete a key and turn a revoked token back into a live one — undoing a logout,
  an ADR-036 sign-out-everywhere, and the ADR-039 teardown. It also holds the
  agent queue, so write access is enough to make a worker send messages of
  somebody's choosing. `REDIS_PASSWORD` is required by
  `docker-compose.prod.yml`, and the healthcheck authenticates too, so a
  misconfigured password fails the check rather than reporting a healthy server
  that refuses every real client.
- **A response is no longer sent before its write has committed.** The session
  committed in a `yield` dependency's teardown, which runs after the response
  has reached the client — a 25–75 ms window against a containerised
  PostgreSQL, during which a token from `POST /auth/register` was refused. The
  timing was the symptom; the defect was answering `201 Created` before the
  write was durable, so a commit failing afterwards left the caller holding a
  success for something that never happened. `CommittingRoute` now commits
  inside the handler chain. Only a real socket can observe this, so the
  regression test runs one.
- **`JWT_ALGORITHM` is validated to the HMAC family.** It was a free string
  passed straight into PyJWT's `algorithms=` allowlist, so `none` and the
  asymmetric families were both configurable — the latter meaning the
  application would verify with `jwt_secret` as a public key.

- **DNS rebinding is closed** (ADR-040). It was not theoretical: validating a
  hostname and then handing the *name* to httpx meant two independent
  resolutions, and a resolver answering public once and loopback afterwards got
  the body of a service on 127.0.0.1 back. `GuardedTransport` resolves once,
  judges every address, and connects to a literal — so there is no second
  resolution to poison. `Host` and the TLS server name keep the original
  hostname, because pinning the route must not weaken the identity check. Every
  outbound client is guarded, not only the media fetch.
- **A Redis outage no longer removes the login limit** (ADR-040). Measured
  across connection-refused, timeout and authentication failure. Capacity limits
  still fail open — refusing signed-in colleagues to protect uncontended
  capacity *is* the outage — while the credential limits fall back to a bounded
  process-local counter. Failing closed was rejected: it makes signing in
  impossible whenever the cache is down, and anyone able to degrade Redis could
  trigger it. Refresh-token spending was already fail-closed and stays that way
  — it now refuses with a 503 naming the dependency rather than letting the
  driver exception escape as a 500 (ADR-064), which was the wrong report for an
  outage and not something a client could retry on.
- **`POST /auth/logout` is rate-limited** (ADR-040), and deliberately still
  unauthenticated: requiring an access token would break logout exactly when it
  is used, and adds nothing against somebody holding a victim's refresh token —
  they can exchange it, which is worse than revoking it.
- **A number claimed before ADR-037 can be proven in place** (ADR-041). It could
  previously only be established by releasing the number and claiming it again,
  which frees it to the whole platform in between — the safe-looking action was
  the dangerous one. `POST /whatsapp/accounts/{id}/verify` reads the number from
  the row, so it cannot move a claim, and `ownership_verified` is now on the API.

## Still open

- ~~No email verification~~ — **built** (ADR-043), which revisits the ADR-042
  clause deciding against it. It proves inbox control and grants nothing: no
  route, permission or entitlement reads `email_verified_at`, and a test
  asserts an unverified account can use the application. What it closes is
  account squatting being *undetectable*, not an authorization gap — there was
  never one. See `docs/EMAIL_VERIFICATION.md`.
- **Ownership is proven at a point in time, not continuously.** A number that
  moves at Meta after the fact is not noticed. Re-verification on a schedule is
  the obvious next step and is now cheap: ADR-041 built the mechanism, and only
  the trigger is missing. Rows claimed before ADR-037 keep working and report
  `ownership_verified: false` until an administrator proves them.
- **Registration discloses whether an address is taken** (W-12), accepted rather
  than fixed. The attacker chooses the workspace slug, so a unique slug makes a
  409 mean "that address exists" whatever the message says — merging the two
  conflict messages would be theatre that costs a real person the ability to
  tell which field was wrong. The only real fix is not creating the account
  synchronously and confirming through the address, which needs the delivery
  channel that password reset is also blocked on. Bounded by the client-address
  limit, and that bound now survives a Redis outage (ADR-040).
- **The credential rate-limit fallback is per process**, so the effective budget
  during a Redis outage scales with the number of API processes. Deliberate, and
  preferable to either alternative.
- **Session revocation is per-user, not per-session** (ADR-036). Membership
  revocation is per-membership and does not touch tokens; the two are different
  operations on different objects.
- **Media type detection is not malware scanning** (ADR-076). A file's canonical
  type is decided from its own bytes, so it can no longer be processed or served
  as something it is not. That is a different claim from "this file is safe": a
  valid JPEG can carry a decoder exploit, a valid PDF can carry JavaScript, and a
  polyglot can be a legitimate JPEG and a legitimate ZIP at once. Nothing scans
  an attachment in either direction.
- **Bytes that decode as text are `text/plain`.** An HTML file or an SVG can
  therefore still be stored - as text, served as text, with the attachment
  disposition and `nosniff` that were always there. What is closed is admitting
  either of them as an *image*.
- **Word and Excel are not told apart**, nor are audio and video inside a
  Matroska container. Both share a container signature, detection narrows to the
  pair, and the caller's claim chooses within it. The question that is answered
  is "are these bytes a legacy Office document rather than a script?", which is
  the one that bears on safety.
- **pypdf parses attacker-supplied PDFs in-process.** Byte caps bound the input
  and no image is decoded locally, but a document is still parsed by a library on
  the worker.

## Knowledge formats, the query cache and row-level security (RAG remediation Part 3)

- **XLSX, DOCX and HTML are parsed in the extraction sandbox** (ADR-179): a separate interpreter with no secrets in its environment, an address-space and CPU limit and a wall-clock deadline, like PDFs. Before any XML is parsed the archive's entry count, inflated size and per-part compression ratio are checked (zip bombs) and any `DOCTYPE` or `ENTITY` is refused (entity expansion). Formula cells are stored as text, never evaluated, and their cached values are not read. CSV is parsed in-process by the standard library with the same row, column and cell limits. A hostile file is a refusal, never a truncated document.
- **The query-embedding cache cannot cross a workspace** (ADR-182, G3): the workspace and the embedding space are in every key, the query text is not stored (a SHA-256 of the folded query is), and the cache holds vectors, never passages.
- **The knowledge-gap report stores no customer message** (ADR-183): off by default, the model-written query only, tenant-keyed, 30-day retention, erased by the purge, admin-only.
- **Row-level security is deferred** (ADR-185). In production the runtime role owns nothing and cannot bypass RLS, but the indexing sweeps, gauges, switch and purge read across workspaces on that same role; enabling policies would blind them without a second, `BYPASSRLS` role - a change to the role model. Tenant isolation remains the repository predicates (ADR-008), composite foreign keys and the two-workspace isolation gate, which covers every Part 3 path.
