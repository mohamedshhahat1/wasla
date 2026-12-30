# 13 — Waves 0 and 1: Remediation Report

This report covers waves 0 and 1 of [10-recommendations.md](10-recommendations.md#4-خارطة-الطريق), which
[Phase 0](12-phase-0-safety-net.md) and the audit made a precondition of Phase 1. Item definitions are in
[08-technical-debt.md](08-technical-debt.md#4-سجل-المشكلات).

| | |
|---|---|
| Date | 2026-12-30 |
| Branch | `fix/waves-0-1-prerequisites`, 20 commits from `47ccb99` to `f574f3d` |
| State | Pushed, CI green, **not merged, not deployed** |
| API contract | Unchanged: 272 operations, 432 schemas (`export_openapi.py --check` exits 0) |
| Database | No migration |
| Architecture baseline | Exact: no new violation of R1–R14 |

**Verdict: the code, the repository work and the GitHub settings are done.** What remains is hosting (ARCH-06) and staging
(ARCH-04, part 2). On 2026-12-31 the owner explicitly deferred both until before the first customer (section 10), so they
no longer block Phase 1. They still block the launch. Phase 1 has not started, and this branch is not merged.

---

## 1. Final status of every item

`PASS`: everything the audit asked for in waves 0 and 1 is done and tested. `PARTIAL`: a named part is still open.
`DEFERRED`: nothing done, by plan or by the owner's decision. `ALREADY RESOLVED`: no work needed here. No item is
`BLOCKED`.

### 1.1 Items of waves 0 and 1

| Item | Subject | Before this work | Status | What is open |
|---|---|---|---|---|
| ARCH-01 | Inbox readers exhaust the Redis pool | Needed a fix | **PASS** | — |
| ARCH-02 | A lost agent job is never recovered | Needed a fix | **PASS** | — |
| ARCH-03 | An AI outage leaves the customer unanswered | Needed a fix | **PASS** | — |
| ARCH-04 | The release path cannot finish on a new host | Needed a fix | **PARTIAL** | Part 2: staging, and a rehearsed deploy, rollback and restore. Deferred to before launch |
| ARCH-05 | A release erases the HTTPS settings | Needed a fix | **PASS** | Never run on a real host |
| ARCH-06 | Single points of failure; about 24 hours of possible data loss | Confirmed in the audit, not touched | **DEFERRED** | All of it: hosting decision. Deferred to before launch |
| ARCH-07 | HIGH vulnerability; security scan always red | Needed a fix | **PASS** | — |
| ARCH-08 | Platform staff: no limit, no re-authentication, no second factor | Needed a fix | **PARTIAL** | Part 2, the second factor: after Phase 1, before launch |
| ARCH-12 | Module boundaries not enforced | Step 1 was done in Phase 0 (`aca1bd4`) | **PARTIAL** | Step 1 is ALREADY RESOLVED; the rest is wave 2 and Phase 1 |
| ARCH-15 | No circuit breaker | Needed a fix | **PASS** | — |
| ARCH-16 | Unprotected repository and releases | Needed a fix | **PASS** | An administrator can still skip the `production` approval |
| ARCH-17 | Observability gaps | Needed a fix | **PASS** | No alert on browser errors; tracing is still off by default |
| ARCH-21 | One request budget for a whole workspace | Needed a fix | **PASS** | — |
| ARCH-25 | Disabled email drops messages silently | Needed a fix | **PASS** | — |
| ARCH-26 | Live-update hints ignore savepoints | Needed a fix | **PASS** | — |
| ARCH-30 | Documents contradict the code | Needed a fix | **PASS** | — |

### 1.2 Items outside waves 0 and 1

These were **not re-investigated here**. Their finding is the audit's own, and the audit places them in later waves.

| Item | Subject | Status | Planned for |
|---|---|---|---|
| ARCH-09 | Tenant isolation in the application only (no RLS) | **DEFERRED** | Wave 2 |
| ARCH-10 | `CampaignService` and very long functions | **DEFERRED** | Wave 2 |
| ARCH-11 | Written layer rules the code does not follow | **DEFERRED** | Wave 2. ARCH-30 made the documents say what is true |
| ARCH-13 | Worker throughput ceiling | **DEFERRED** | Wave 2 |
| ARCH-14 | An interruption with every release | **DEFERRED** | Wave 2 |
| ARCH-18 | Incomplete key rotation | **DEFERRED** | Wave 2 |
| ARCH-19 | Flat internal network, secrets in variables | **DEFERRED** | Wave 2 |
| ARCH-20 | Unbounded data growth | **DEFERRED** | Wave 3 |
| ARCH-22 | Missing AI features | **DEFERRED** | Wave 3, a product decision |
| ARCH-23 | No prompt versions, fallback model or real evaluation | **DEFERRED** | Wave 2 |
| ARCH-24 | Platform console and some APIs missing | **DEFERRED** | Wave 2, after the second factor |
| ARCH-27 | Lease renewal race | **DEFERRED** | Wave 2 |
| ARCH-28 | A new HTTP client per AI turn | **DEFERRED** | Wave 2 |
| ARCH-29 | Two styles of double write | **DEFERRED** | Wave 2 |
| ARCH-31 | Small remarks | **DEFERRED** | When each file is touched |
| ARCH-32 | Stale API address in nginx | **ALREADY RESOLVED** | The audit could not reproduce it (48 of 48 requests succeeded); watch it on the first staging |

---

## 2. Root cause and implementation

The files of each commit are in [section 3](#3-modified-files), and the tests in [section 4](#4-regression-tests).

### ARCH-01 — `acbf739`

- **Root cause:** each workspace with an open inbox held a blocking `XREAD` on its own connection, taken from the
  process's shared pool of 20. At about 20 workspaces, everything else that needed Redis failed.
- **Fix:** `StreamHub` runs one `XREAD` per process over all streams. A joining workspace interrupts the blocked read
  instead of waiting up to 5 seconds. Positions move only on delivery, so an interrupted read loses and repeats nothing.

### ARCH-02 — `fcf84e0`, `912dcc5`

- **Root cause:** an event became `PROCESSED` once its job was queued, and recovery looked only at `RECEIVED`. A job lost
  after that left no trace. A due retry also moved in two commands, with a gap between them.
- **Fix:** ingestion writes the owed `agent_turns` row in the transaction that stores the message
  (`app/services/owed_turns.py`). The inbound recovery worker runs lost ones again. After
  `AGENT_TURN_RECOVERY_MAX_AGE_SECONDS` (3600) it hands the conversation to a colleague instead. The retry moves in one
  Lua script. New: one gauge, one counter, and the alerts `AgentTurnsUnclaimed` (critical) and `AgentJobsLost` (warning).

### ARCH-03 — `9188745`, `7234eb2`, `912dcc5`

- **Root cause:** a turn whose provider failed past its retries went to the dead letter with the conversation still in AI
  mode, so nobody was told.
- **Fix:** the customer gets the holding line, the conversation goes to a colleague, and the turn is not charged. It is
  not sent if a colleague took over meanwhile. The handoff still happens if the channel is down too. A bug of ours is
  handed over and still reaches the dead letter.

### ARCH-04, part 1 — `9083473`

- **Root cause:** the workflow copied the Compose file and `nginx/` but not `deploy/monitoring/`, which Compose mounts.
  The backup unit used `/srv/wasla` and the deployment `/opt/wasla`.
- **Fix:** the monitoring files are shipped, and nginx, Prometheus and Alertmanager are told to reload them. Every path
  is `/opt/wasla`.

### ARCH-05 — `9083473`

- **Root cause:** HTTPS was an edit to two files that every release copies over.
- **Fix:** `nginx.conf` includes `*.conf` from `/opt/wasla/tls`, a folder only the host has. The published ports come from
  the host's `.env` (`NGINX_HTTPS_BIND`, `NGINX_PLAIN_BIND`, `NGINX_TLS_DIR`). The start is `nginx/tls.conf.example`.

### ARCH-07 — `ed4c262`, `20aa935`

- **Root cause:** `pypdf` was capped below the fixed version. The scan ran on pushes to `main` only, and 40 harmless
  secret-scan findings kept it red. Separately, the Docker build cache reused an old `apt-get upgrade` layer (RGM-27).
- **Fix:** see [section 6](#6-security-findings).

### ARCH-08, part 1 — `7fec377`

- **Root cause:** a platform session reaches every company, and a session was all it took. No platform route had a limit.
- **Fix:** one guard on the whole `/platform` router (`app/api/platform_guard.py`), so a route added later is covered.
  Each staff member has 120 requests a minute. Anything that is not a read needs a sign-in from the last 15 minutes, or
  gets `403 recent_sign_in_required`. Tokens carry `auth_time`, and a refresh or workspace switch does not renew it.

### ARCH-15 — `9188745`

- **Root cause:** nothing stopped calls to a provider that was down. Each turn could wait for three 60-second attempts.
- **Fix:** a circuit in Redis per provider, and per OpenAI model (`app/core/circuit.py`). Five failures with no success
  between them open it for 30 seconds, then one call is let through. If Redis is away it blocks nothing. A refusal or a
  rate limit does not count as a failure. While WhatsApp's circuit is open, campaigns wait.

### ARCH-16 — `9083473`, and GitHub settings

- **Root cause:** a `v*` tag or a manual run deployed without waiting for any check.
- **Fix:** every path starts with `scripts/require_green_commit.py`, which requires CI, security and, where it ran,
  Frontend to have succeeded on that exact commit.
- **GitHub settings**, applied on 2026-12-31 with the owner's approval and read back. Before: `main` unprotected, 0
  rulesets, 0 rules on `production`.
  - `main`: changes only through a pull request, for administrators too; no force push, no deletion; 22 checks must pass
    (all of CI and security). No approval is required, because the owner is the only collaborator and cannot approve
    their own pull request.
  - `v*` tags: cannot be moved or deleted, with no exception (ruleset 30931248). Creating one is still allowed.
  - `production`: a deploy waits for the owner's approval.
- **Limits:** the settings were read back, not tried with a real push. Frontend is not a required check, because it does
  not run on every change and a missing check would block the merge for ever; the release gate still requires it where it
  ran. The shards are required by name, because a failed shard makes the coverage job skip and GitHub accepts a skipped
  check: changing the number of shards means changing this list. An administrator can skip the `production` approval.

### ARCH-17 — `101366c`, `070b25b`

- **Root cause:** the apps reported no browser error to anyone, and Prometheus read one replica at a time.
- **Fix:** both apps post errors to their own server, which logs class, place and ids, never the message. A second scrape
  job reads per-process series from every replica; shared series are still read once. Production samples 5% of traces when
  tracing is on.
- **A fault in the first version, found in CI and fixed:** it reported a page left while loading, or a lost connection, as
  an error.

### ARCH-21 — `1699976`

- **Root cause:** one budget of 300 requests a minute per workspace, and every message made every open inbox re-read its
  lists.
- **Fix:** 240 a minute per colleague, charged first, and 900 per workspace. Lists and unread totals are read at most once
  in 3 seconds. The first message after a quiet spell and the open conversation still refresh at once.

### ARCH-25 — `011581e`

- **Root cause:** with email off, sending returned quietly with a DEBUG line production does not write.
- **Fix:** a warning at API start-up, and one for each message not sent, with its template and never the address. Email
  off is still allowed.

### ARCH-26 — `76f2602`

- **Root cause:** SQLAlchemy fires `after_commit` and `after_rollback` for savepoints too, and `app/core/events.py` did
  not check for it.
- **Fix:** both handlers now act only on the outermost transaction, as `app/db/after_commit.py` already did.

### ARCH-30 — `fb51234`

- **Root cause:** the code moved on and six statements did not.
- **Fix:** they now say what is true. Where the code does not follow a rule yet, the text says so and names the finding.
  The decisions of this work are ADR-205.

---

## 3. Modified files

118 files changed, 3786 insertions(+), 430 deletions(-). "New" marks a file this work added.

**`ed4c262`** fix(security): close the scan's standing findings and scan every branch (ARCH-07)

- `.github/workflows/security.yml`
- `.gitleaks.toml`
- `pyproject.toml`
- `requirements-dev.in`
- `requirements-dev.lock`
- `requirements.lock`
- `tests/unit/test_delivery_pipeline.py`
- `tests/unit/test_pdf_page_structure.py`

**`9083473`** fix(deploy): ship what production mounts, keep TLS, gate every release (ARCH-04, 05, 16)

- `.github/workflows/deploy.yml`
- `.gitignore`
- `deploy/systemd/wasla-backup.service`
- `deploy/systemd/wasla-backup.timer`
- `docker-compose.prod.yml`
- `docs/DEPLOYMENT.md`
- `nginx/nginx.conf`
- `nginx/tls.conf.example` (new)
- `scripts/require_green_commit.py` (new)
- `tests/architecture/processes.py`
- `tests/unit/test_delivery_pipeline.py`
- `tests/unit/test_require_green_commit.py` (new)

**`011581e`** fix(email): say when a production deployment sends no email (ARCH-25)

- `app/integrations/email/__init__.py`
- `app/main.py`
- `app/services/email_service.py`
- `docs/EMAIL.md`
- `tests/unit/test_email_configuration_is_per_process.py`

**`76f2602`** fix(realtime): hints wait for the outermost commit (ARCH-26)

- `app/core/events.py`
- `tests/integration/test_events_publish.py`

**`acbf739`** fix(realtime): one Redis reader per process, not per workspace (ARCH-01)

- `app/services/realtime.py`
- `docs/DEPLOYMENT.md`
- `tests/integration/test_events_one_reader.py` (new)

**`fcf84e0`** fix(agents): recover agent jobs that Redis accepted and lost (ARCH-02)

- `.env.example`
- `app/core/config.py`
- `app/core/telemetry.py`
- `app/repositories/agent_turn_repository.py`
- `app/services/channel_ingestion_service.py`
- `app/services/metrics_service.py`
- `app/services/owed_turns.py` (new)
- `app/workers/inbound_recovery.py`
- `app/workers/queue.py`
- `deploy/monitoring/alerts.yml`
- `deploy/monitoring/tests/alerts_test.yml`
- `docker-compose.prod.yml`
- `docs/BACKUP.md`
- `docs/OBSERVABILITY.md`
- `docs/RUNBOOK.md`
- `tests/architecture/ownership.json`
- `tests/fake_queue_redis.py`
- `tests/integration/test_lost_agent_jobs.py` (new)
- `tests/integration/test_media_release_recovery.py`
- `tests/integration/test_omnichannel_echo_and_dedup.py`

**`9188745`** fix(ai): hand over when a provider is down, and stop waiting for it (ARCH-03, ARCH-15)

- `app/core/circuit.py` (new)
- `app/core/telemetry.py`
- `app/db/models/agent_turn.py`
- `app/integrations/openai/client.py`
- `app/integrations/openai/embeddings.py`
- `app/integrations/whatsapp/client.py`
- `app/main.py`
- `app/workers/ai_worker.py`
- `app/workers/runner.py`
- `deploy/monitoring/alerts.yml`
- `deploy/monitoring/tests/alerts_test.yml`
- `docs/OBSERVABILITY.md`
- `docs/RUNBOOK.md`
- `tests/architecture/ownership.json`
- `tests/integration/test_ai_provider_outage.py` (new)
- `tests/integration/test_ai_turn_charging.py`

**`7fec377`** feat(platform): limit staff requests and ask for a recent sign-in (ARCH-08)

- `.env.example`
- `app/api/platform_guard.py` (new)
- `app/api/rate_limits.py`
- `app/api/v1/__init__.py`
- `app/api/v1/auth.py`
- `app/core/config.py`
- `app/core/exceptions.py`
- `app/core/security.py`
- `app/services/auth_service.py`
- `docker-compose.prod.yml`
- `docs/API.md`
- `docs/SECURITY.md`
- `tests/architecture/ownership.json`
- `tests/integration/test_annual_billing.py`
- `tests/integration/test_auth_endpoints.py`
- `tests/integration/test_campaign_cost.py`
- `tests/integration/test_commercial_api.py`
- `tests/integration/test_invoice_endpoints.py`
- `tests/integration/test_platform_access_audit.py`
- `tests/integration/test_platform_analytics.py`
- `tests/integration/test_platform_billing_api.py`
- `tests/integration/test_platform_guard.py` (new)

**`1699976`** feat(limits): a request budget per colleague, and calmer list refreshes (ARCH-21)

- `.env.example`
- `app/api/rate_limits.py`
- `app/core/config.py`
- `docker-compose.prod.yml`
- `frontend/apps/web/lib/stream-handlers.ts`
- `frontend/apps/web/test/fe4-inbox.test.ts`
- `tests/integration/test_rate_limit_endpoints.py`

**`101366c`** feat(observability): report browser errors and read every API replica (ARCH-17)

- `deploy/monitoring/alerts.yml`
- `deploy/monitoring/prometheus.yml`
- `docs/OBSERVABILITY.md`
- `frontend/apps/console/app/client-errors/route.ts` (new)
- `frontend/apps/console/app/error.tsx`
- `frontend/apps/console/app/global-error.tsx`
- `frontend/apps/console/app/layout.tsx`
- `frontend/apps/console/components/error-listener.tsx` (new)
- `frontend/apps/console/wrangler.jsonc`
- `frontend/apps/web/app/client-errors/route.ts` (new)
- `frontend/apps/web/app/error.tsx`
- `frontend/apps/web/app/global-error.tsx`
- `frontend/apps/web/app/layout.tsx`
- `frontend/apps/web/components/error-listener.tsx` (new)
- `frontend/apps/web/wrangler.jsonc`
- `frontend/packages/session/src/browser/error-reporter.ts` (new)
- `frontend/packages/session/src/browser/index.ts`
- `frontend/packages/session/src/client-error.ts` (new)
- `frontend/packages/session/src/server/client-error-route.ts` (new)
- `frontend/packages/session/src/server/index.ts`
- `frontend/packages/session/test/client-error.test.ts` (new)
- `tests/unit/test_scrape_config.py` (new)

**`fb51234`** docs: record ADR-205 and correct statements the code outgrew (ARCH-30)

- `.env.example`
- `ARCHITECTURE.md`
- `DECISIONS.md`
- `app/core/tracing.py`
- `app/platform/platform_analytics.py`
- `app/repositories/base.py`
- `app/workers/runner.py`
- `docs/DEPLOYMENT.md`

**`7234eb2`** test(media): a turn no provider answered now sends the holding line (ARCH-03)

- `tests/integration/test_media_release_ordering.py`

**`20aa935`** fix(ci): build the shipped image without a cached package upgrade (ARCH-07)

- `.github/workflows/deploy.yml`
- `.github/workflows/security.yml`
- `docs/DEPLOYMENT.md`
- `tests/unit/test_image_cache.py` (new)

**`912dcc5`** test(ai): the kept-data audit knows a turn handed over unanswered (ARCH-02, ARCH-03)

- `docs/AI_AGENTS.md`
- `tests/integration/test_ai_invariants.py`

**`80cff4b`** fix(deps): move cross-spawn and minimatch past new advisories

- `frontend/pnpm-lock.yaml`
- `frontend/pnpm-workspace.yaml`

**`0a11b3f`** test(e2e): IJ-07 waits for the true view before it takes the conversation

- `frontend/e2e/tests/fe4-inbox.spec.ts`

**`070b25b`** fix(observability): a request that got no answer is not a browser error (ARCH-17)

- `frontend/packages/session/src/browser/error-reporter.ts`
- `frontend/packages/session/test/client-error.test.ts`

**`f60ce58`** test(e2e): scan a menu once it has faded in, and click once the list has loaded

- `frontend/e2e/support/fe8.ts`
- `frontend/e2e/support/settled.ts` (new)
- `frontend/e2e/tests/fe3-shell.spec.ts`
- `frontend/e2e/tests/fe4-inbox.spec.ts`
- `frontend/e2e/tests/fe5-customers.spec.ts`
- `frontend/e2e/tests/fe6-ai-knowledge.spec.ts`
- `frontend/e2e/tests/fe7-team-settings.spec.ts`
- `frontend/e2e/tests/fe8-billing.spec.ts`
- `frontend/e2e/tests/keyboard-only.spec.ts`

**`5bce1c9`** fix(ci): the container check reads a log in full before it looks in it

- `scripts/ci_container_smoke.sh`

**`f574f3d`** test(e2e): the shell's scans wait for the page to stop changing, not for the idle signal alone

- `frontend/e2e/support/settled.ts`
- `frontend/e2e/tests/fe3-shell.spec.ts`

---

## 4. Regression tests

| Item | Tests | What they hold |
|---|---|---|
| ARCH-01 | `tests/integration/test_events_one_reader.py` (5) | 40 workspaces on a pool of 4 leave Redis usable; a joining workspace is not kept waiting; interrupted reads neither lose nor repeat a hint |
| ARCH-02 | `tests/integration/test_lost_agent_jobs.py` (8 functions) | A lost job runs again once; only one worker can claim it; a message too old goes to a colleague; a retry moves in one command |
| ARCH-02, 03 | `tests/integration/test_ai_invariants.py` (3 new) | The kept-data audit tells an outage handover from an agent's own handoff left uncharged |
| ARCH-03, 15 | `tests/integration/test_ai_provider_outage.py` (12 functions) | The customer is told and a colleague asked; a takeover is not talked over; the circuit opens, probes and closes; a silent store never stops a call |
| ARCH-04, 05, 16 | `tests/unit/test_delivery_pipeline.py` (4 of 5 new), `test_require_green_commit.py` (7 functions) | Every mounted file is shipped; a release never writes the host's certificate folder; no release path skips the commit's checks |
| ARCH-07 | `test_delivery_pipeline.py` (1), `test_pdf_page_structure.py` (1), `test_image_cache.py` (2 functions) | Every pushed branch is scanned; `pypdf` extracts the corpus as before; the upgrade stage is never cached |
| ARCH-08 | `tests/integration/test_platform_guard.py` (5) | An old session may read and not change; refreshing proves nothing; every platform route is behind the guard |
| ARCH-17 | `frontend/packages/session/test/client-error.test.ts` (9), `tests/unit/test_scrape_config.py` (4) | The message is never sent or logged; forged fields are cleaned; each series is read by exactly one job |
| ARCH-21 | `test_rate_limit_endpoints.py` (1), `frontend/apps/web/test/fe4-inbox.test.ts` (1) | One colleague cannot spend the team's budget; a steady stream reads the lists once per gap |
| ARCH-25 | `test_email_configuration_is_per_process.py` (1) | Production without email says so at start-up |
| ARCH-26 | `tests/integration/test_events_publish.py` (1) | A savepoint neither publishes early nor loses the hint |

Two of the new live-update tests were also run against the code before the fix, and both failed there, as they should.

---

## 5. Commands and results

### 5.1 Local commands

Run in `E:\wasla-waves` with its own PostgreSQL (`pgvector/pgvector:pg16`), Redis 7 and MinIO containers, one database
and one Redis per shard. `N` is the shard number. Test-only credentials are left out. Repeated and partial
runs during development are not listed.

```bash
# Format, lint, types
.venv/Scripts/black --check .
.venv/Scripts/ruff check .
.venv/Scripts/mypy app            # and mypy on each changed test file

# Full backend suite, six shards at once
F=$(.venv/Scripts/python -m scripts.ci_shards files --suite model --shards 6 --index N | grep -v test_events_capacity)
.venv/Scripts/python -m pytest -p no:cacheprovider -o addopts=--strict-markers -q -rfEs --tb=short $F

# Migration-built schema, six shards at once
export WASLA_TEST_SCHEMA=migrations
F=$(.venv/Scripts/python -m scripts.ci_shards files --suite migrations --shards 6 --index N | grep -v test_events_capacity)
.venv/Scripts/python -m pytest <same options> \
  --deselect tests/integration/test_ai_invariants.py::test_a_kept_run_really_had_something_to_sweep \
  --deselect tests/integration/test_tool_invariants.py::test_a_kept_run_really_had_something_to_sweep $F

# Kept-data audit, schema parity, capacity
WASLA_TEST_KEEP_AI_DATA=1 WASLA_TEST_SCHEMA=migrations .venv/Scripts/python -m pytest <same options> \
  $(grep -l ai_harness tests/integration/test_*.py | grep -v _invariants) \
  tests/integration/test_ai_invariants.py tests/integration/test_tool_invariants.py
WASLA_TEST_SCHEMA=migrations .venv/Scripts/python -m pytest <same options> tests/integration/test_schema_parity.py
.venv/Scripts/python -m pytest <same options> tests/integration/test_events_capacity.py

# Contract and architecture rules
.venv/Scripts/python scripts/export_openapi.py --check
.venv/Scripts/python -m tests.architecture.baseline

# Monitoring
docker run --rm -v "E:/wasla-waves/deploy/monitoring:/w" --entrypoint promtool prom/prometheus:v3.1.0 check config /w/prometheus.yml
docker run --rm -v "E:/wasla-waves/deploy/monitoring:/w" -w /w/tests --entrypoint promtool prom/prometheus:v3.1.0 test rules alerts_test.yml

# nginx, with an empty TLS folder and with the example file and a certificate
docker run --rm --add-host api:127.0.0.1 -v <nginx.conf>:/etc/nginx/conf.d/default.conf:ro \
  -v <folder>:/etc/nginx/wasla-tls:ro -v <certificates>:/etc/letsencrypt:ro <pinned nginx image> nginx -t

# Security
docker run --rm -v <clone>:/repo:ro ghcr.io/gitleaks/gitleaks:v8.18.4 detect --source=/repo --config=/repo/.gitleaks.toml --redact
pip-audit -r requirements.lock -r requirements-build.lock --no-deps --disable-pip      # pip-audit 2.10.1
pip-audit --path .venv/Lib/site-packages
docker build --no-cache-filter runtime --target runtime -t wasla:waves-scan .
docker run --rm -v //var/run/docker.sock:/var/run/docker.sock aquasec/trivy:0.67.2 image --exit-code 1 \
  --ignore-unfixed --severity CRITICAL,HIGH --pkg-types os,library --scanners vuln --no-progress wasla:waves-scan

# Frontend, in a copy on the SSD
pnpm install --frozen-lockfile
pnpm audit --prod --audit-level high
pnpm run typecheck
pnpm run format:check
pnpm exec turbo run build --concurrency 3
pnpm exec vitest run              # in packages session, api-client, i18n, ui and apps web, console

# Publishing: this branch only
git push origin refs/heads/fix/waves-0-1-prerequisites:refs/heads/fix/waves-0-1-prerequisites
```

### 5.2 Local results

| Check | Result |
|---|---|
| Full backend suite, first run | 8,742 passed, **77 failed**, 25 skipped |
| Files that failed, run again | 199 passed |
| Migration-built schema | 4,422 passed, 7 skipped, 2 deselected |
| Kept-data audit, first run | 357 passed, **19 failed** |
| Kept-data audit, after `912dcc5` | 379 passed |
| Schema parity / capacity | 4 passed / 1 passed |
| Session, web and console unit tests | 100 / 727 / 4 passed. One web test failed at first and passed after its fix |
| API contract, architecture baseline | Exit 0; exact |
| `promtool`, `nginx -t` | Success in every case |

**The 77 failures:** 72 were in file-storage tests, because my MinIO container had no bucket; that was a setup mistake. One
was a test that expected silence during an outage, which ARCH-03 changed on purpose (`7234eb2`). Four platform analytics
tests passed on the second run, with nothing changed for them. **The 19 failures:** the audit's rules did not know the
new uncharged handovers, and now do.

The backend suite was not run again as one piece on this computer. CI did that on the final commit.

### 5.3 CI on `f574f3d`

| Workflow | Run | Result |
|---|---|---|
| CI | [52823201569](https://github.com/mohamedshhahat1/wasla/actions/runs/52823201569) | 18 of 18 jobs. 8,849 tests on the model schema and 4,433 on the migration schema, each run exactly once |
| Frontend | [52823201572](https://github.com/mohamedshhahat1/wasla/actions/runs/52823201572) | 8 of 8 jobs. Chromium 280, Firefox 250, WebKit with the API restarts 253, visual roles 82 |
| security | [52823201439](https://github.com/mohamedshhahat1/wasla/actions/runs/52823201439) | 4 of 4 jobs |

The earlier rounds were red:

| Round | Commit | Failure | Cause | Fix |
|---|---|---|---|---|
| 1 | `912dcc5` | Dependency audit | New advisories in two lint packages | `80cff4b` |
| 1 | | Firefox, 1 test | The click landed while the page moved | `0a11b3f` |
| 1 | | WebKit, cancelled | The runner hung installing browsers; no test ran | None needed |
| 2 | `0a11b3f` | Firefox, 1 test | The same kind of missed click on another page | `f60ce58` |
| 2 | | WebKit, 1 test | Contrast measured halfway through a fade | `f60ce58` |
| 3 | `f60ce58` | Container check | It misread a complete log; reproduced 6 of 6 | `5bce1c9` |
| 3 | | Chromium, 2 tests | The browser's idle signal never came; **cause unknown** | `f574f3d` |

---

## 6. Security findings

| Finding | Severity | Result |
|---|---|---|
| `pypdf` 6.21.4, CVE-2026-150312 | HIGH | 7.4.0. It extracts the twelve test PDFs exactly as before |
| `black` 26.5.1, CVE-2026-114134 | Development only | 26.12.0 |
| `dnspython`, `opentelemetry-api` | Published after the audit | 2.9.2 and 1.45.2; `pip-audit` finds nothing |
| Image system packages, RGM-27 | 67 HIGH with the build cache, 0 without | The release and the scan rebuild that stage every time |
| `cross-spawn`, `minimatch` | 1 critical, 3 high; lint tools only | 7.1.2 and 11.0.28; nothing sent to a browser changes |
| 40 secret-scan findings | None was a real secret | Read one by one and allowed by value, never by path or rule. A planted live-shaped key is still reported |
| Platform sessions | Weakness | Limited and re-confirmed (ARCH-08). **No second factor yet** |
| Releasing an unchecked commit | Weakness | Closed in the workflow. **GitHub itself still allows direct pushes to `main`** |

`worktree-billing-google-auth` still has the old packages, so its audit fails until this branch is merged.

---

## 7. Deployment implications

1. **No migration and no contract change.** Older clients keep working.
2. **Platform staff sign in once more** before their first change: older tokens carry no sign-in time.
3. **A host set up from the old guide** must move its HTTPS directives to `/opt/wasla/tls/tls.conf` and set
   `NGINX_HTTPS_BIND=443` in `.env` **before** the first release, or port 443 stays closed to the public.
4. **The deployment lives in `/opt/wasla`.** An installed backup unit pointing at `/srv/wasla` must be replaced.
5. **New settings**, all with defaults: `RATE_LIMIT_USER_PER_MINUTE` (240), `RATE_LIMIT_PLATFORM_PER_MINUTE` (120),
   `PLATFORM_RECENT_SIGN_IN_SECONDS` (900), `AGENT_TURN_RECOVERY_MAX_AGE_SECONDS` (3600). Changed defaults:
   `RATE_LIMIT_WORKSPACE_PER_MINUTE` from 300 to 900, and production trace sampling from 100% to 5%. A value already in
   the host's `.env` wins.
6. **A release waits for CI, security and Frontend** on its commit. Frontend's browser jobs take up to 35 minutes.
7. **Rollback** is the previous image, with no schema to undo. The previous code takes up an owed turn through its
   expired-lease path, and the new Redis keys expire by themselves. This is from reading the code; no rollback has been
   rehearsed.

---

## 8. Remaining limitations

- **The release path has never run on a real host.** It was tested piece by piece.
- **Meta and OpenAI were not called.** CI uses stand-ins.
- **Chromium's missing idle signal is unexplained.** Every recorded request had finished, and it did not return in round
  4. An app cause is not fully ruled out. The tests no longer depend on the signal, and print the open requests if it is
  missing again.
- **Google sign-in can finish without a password**, so for staff it is a weaker confirmation.
- **Nothing alerts on browser errors.** They are in the logs only.
- **No load test.** The 240 and 900 limits come from reading the code, not from measured traffic.
- **The recovery horizon is a judgement.** An owed reply older than an hour goes to a colleague, not to the AI.

---

## 9. Deferred hosting requirements

Nothing here can be done from the repository. On 2026-12-30 GitHub held no deployment secrets, neither for the repository
nor for `production`.

| Requirement | Item | Done when |
|---|---|---|
| A hosting provider and region | ARCH-06 | Named and recorded in an ADR |
| Managed PostgreSQL with point-in-time recovery | ARCH-06 | The 5-minute target of `docs/BACKUP.md` is shown by a restore. It must support pgvector 0.8, and the roles and triggers the migrations create |
| Object storage for media | ARCH-06 | Files are no longer on the host and are covered by a backup |
| A decision on Redis | ARCH-06 | Managed, or its loss accepted in writing. ARCH-02 now recovers lost agent jobs, not everything Redis holds |
| A complete staging | ARCH-04 | The same Compose files and image as production, with a test WhatsApp number |
| A rehearsal | ARCH-04 | One deploy, one rollback and one restore on staging, with the times written down |
| Domain, certificate and renewal | ARCH-05 | HTTPS survives a second release on staging |
| Deployment secrets | ARCH-04 | Set in the `production` environment |
| Alerts reach a person | ARCH-17 | A test alert is received |

---

## 10. Owner's deferral decision (2026-12-31)

The owner chose to postpone the paid work until development is finished, and approved this record.

| Item | Deferred until | Why it is acceptable now |
|---|---|---|
| ARCH-04, part 2: staging and the rehearsal | Before the first customer | No production is hosted, so there is no release to break |
| ARCH-06: hosting, managed PostgreSQL, media storage, Redis | Before the first customer | There is no customer data to lose |
| ARCH-08, part 2: second factor for platform staff | After Phase 1, before the first customer | No production is hosted, and the platform console is not complete (ARCH-24) |

- **Effect:** these items no longer block Phase 1. All three block the launch, as does every row of section 9.
- **Accepted risk:** a deployment fault will be found late. A rehearsal on a local machine can find part of it, but not
  faults in the domain, the certificate or the real WhatsApp connection.
- **ARCH-12** is not deferred by this decision: its remainder is Phase 1 and wave 2, as planned.
