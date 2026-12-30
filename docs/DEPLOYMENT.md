# Deployment

**Status: Implemented** — CI, security scanning, image publishing to GHCR and a deploy workflow all exist. What has *not* happened is a real production deployment: every procedure here has been executed against local containers and real PostgreSQL, and none has been run against customer traffic. [RUNBOOK.md](RUNBOOK.md) says the same about operating it.

Scope: containers, reverse proxy, CI/CD, and production operations. Runtime instructions for developers live in [../README.md](../README.md).

## Containers

### The worker

`docker compose up worker` locally; `command: ["worker"]` in production. One process runs the media, agent, ingestion, follow-up and campaign loops concurrently — all are I/O-bound, so they interleave rather than compete.

`WORKER_KINDS` selects which run: empty (the default) runs all of them, or a comma-separated subset such as `campaign` or `ingestion,follow_up` to scale them apart across replicas — moving bytes is bandwidth-bound where inference is not, and a workspace mid-broadcast is the case that most often wants a replica of its own. An unrecognised name fails at startup rather than being ignored, because a process that silently does nothing shows its symptom — work piling up in a queue — far from its cause.

**A kind no running container covers is a queue that grows silently.** The health check below asserts only the loops *that container* was told to run, so splitting them apart means checking that every kind is still covered somewhere.

**The billing loop is safe on more than one replica** (ADR-082). Every phase of its sweep claims rows with `FOR UPDATE ... SKIP LOCKED` and commits per claim, so two workers divide a cohort rather than issuing the same invoice or charging the same card twice — proved with two concurrent workers in `tests/integration/test_billing_sweep_concurrency.py`. It was not safe before: the sweep was one unlocked batch in one transaction, and a second replica meant one of them lost its whole pass to an integrity error.

**The campaign loop is safe on more than one replica** from the campaigns remediation (ADR-134) on. Each recipient is claimed in one locking statement before its send and each campaign carries a lease token checked before every recipient, so two replicas never send one person one campaign twice - proved with two, four and eight workers in `tests/integration/test_campaign_two_workers.py`. Before it, two campaign replicas duplicated sends (CAMPAIGNS_OUTBOUND_MESSAGING_AUDIT.md, CMP-01): do not run more than one campaign replica on an image older than this.

The worker never applies migrations, whatever `RUN_MIGRATIONS` says: it scales to several replicas, and a schema change racing across them is exactly what the opt-in flag on the API exists to avoid. Run `migrate` as its own step first; the production compose does this with `service_completed_successfully`.

**The worker has a health check of its own** (`scripts/entrypoint.sh worker-health`), replacing the API liveness curl it used to inherit and could never answer. Each configured loop publishes a heartbeat to Redis with a 90-second expiry, refreshed every 30 seconds, and the probe exits non-zero unless *every* loop this container runs has beaten recently.

What it proves is that the process is up and its event loop is scheduling — the beat is an ordinary task, so a crash, a hang or a blocking call in async code stops it. What it does **not** prove is that a loop is making progress: a worker waiting on a query that never returns keeps beating. Judge that by queue depth ([RUNBOOK.md](RUNBOOK.md)), not by the health column.

SIGTERM asks each loop to stop, and each finishes the job in its hand before exiting. The production `stop_grace_period` is 60s, longer than the API's, because a worker mid-inference holds an outstanding HTTP call and an open transaction — killing it there dead-letters a job that was about to succeed.

One image, three entrypoint commands: `api` (default), `worker`, and `migrate`. Services: the FastAPI API, the worker, PostgreSQL with pgvector, Redis, and Nginx in production. Production requirements: non-root containers, health checks, environment-based configuration, graceful shutdown, restart policies, isolated networks, and persistent database volumes. Secrets are never baked into images.

### The media volume

The API and the worker share a volume at `MEDIA_STORAGE_PATH`: the worker downloads a customer's attachment and writes it there, and the API serves it back from there. Both compose files configure this.

**This is a single-host arrangement.** With the API and worker on different machines the volume is not shared, downloads silently become unreadable to the API, and the fix is the object-store implementation behind the `MediaStorage` interface rather than a configuration change ([ADR-023](../DECISIONS.md), [MEDIA.md](MEDIA.md)). Nothing sweeps the volume, so plan capacity for the full retention period.

## Compose

### PostgreSQL identities

Production requires two URLs for the same database. `MIGRATION_DATABASE_URL`
uses the database owner and is passed only to the one-shot `migrate` service.
`DATABASE_URL` uses a separate application role and is passed to the API,
worker, backup, and migrate service. The migrate service applies Alembic and
then runs `scripts/provision_runtime_db_role.py` to create or rotate the
application role and grant table and sequence access. New objects created by
the migration owner inherit the same grants. The API and worker never receive
the migration URL. The backup reads through the application role; it does not
need the migration owner or superuser.

The application role cannot rewrite the evidence it writes (DB-006):
`audit_logs` is `SELECT` and `INSERT` only, and `billing_incidents` has no
`DELETE` and `UPDATE` only on `status`, `resolved_at`, `resolved_by`,
`resolution_note` and `updated_at`. The provisioning step re-applies these
after its blanket grant on every run, so a repeat release never widens them.
An incident's evidence columns are also immutable for every role, the owner
included, by a trigger (migration 0076). Correcting an audit row is an owner
action, taken deliberately with the migration identity.

On an **existing database**, choose a new runtime username and password, set
`DATABASE_URL` to it, and retain the current owner in
`MIGRATION_DATABASE_URL`. Run `docker compose -f docker-compose.prod.yml run
--rm migrate` before starting the new API and worker. This provisions the role
on the existing volume; PostgreSQL initialization scripts would only run on a
fresh volume. The provisioning step refuses a preexisting runtime role with
elevated flags or memberships. Keep both URLs in the deployment secret store;
neither belongs in source control. A restore likewise needs the migration
identity for DDL and must rerun the migrate service to restore runtime grants.

To verify the active API identity, connect using its `DATABASE_URL` and query
`SELECT current_user, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls FROM
pg_roles WHERE rolname = current_user`. All four flags must be false. The
integration test `tests/integration/test_database_runtime_role.py` also proves
data writes succeed while schema, role, and database creation fail.

Migration `0069` encrypts any existing reusable Paymob card tokens before the
new API and worker start. The migrate service therefore receives
`CREDENTIAL_ENCRYPTION_KEYS` and the independent
`PAYMENT_TOKEN_FINGERPRINT_KEY`. Set them before running a release with saved
cards. If either is absent, the migration fails in one transaction and leaves
the prior schema and tokens intact. The first encryption key writes new
ciphertext; retain earlier keys in the ring for decryption during rotation.
Keep the fingerprint key stable: changing it requires an explicit rehash of
every payment method under the new key. A downgrade with saved cards is refused
because returning to the old schema would restore plaintext token storage.

### Connection budget

PostgreSQL refuses connections past `max_connections`, which the production
compose file leaves at the default of **100** (3 of them reserved for
superusers). Every process's pool is `DATABASE_POOL_SIZE` (5) plus
`DATABASE_MAX_OVERFLOW` (10):

| Consumer | Connections at most |
| --- | --- |
| API, 2 replicas × (5 + 10) | 30 |
| Worker, 2 replicas × (5 + 10) | 30 |
| `migrate` — Alembic, then `db_preflight`, then provisioning, one after another | 1 |
| `backup` — a single `pg_dump` | 1 |
| Operator sessions (`psql`, `queues`, `platform-role`) | ~3 |
| Database health gauges (DB-023) — read through the API's own pool at scrape time | 0 extra |
| **Total** | **~65 of 97 usable, about a third spare** |

No exporter or second monitoring identity was added: the `wasla_db_*` series
are queries the API already had the connection for. Adding a replica of either
process adds fifteen; past five of each, raise `max_connections` or lower the
pools before scaling. `DatabaseConnectionsNearLimit` fires at 80%.

`docker-compose.yml` targets local development with reload and mounted source. `docker-compose.prod.yml` targets production with pinned images, no source mounts, and stricter resource and restart policies.

Every secret in the production file is required and interpolated from the deployment environment — compose fails to start rather than falling back to an insecure default. The settings added in phases 13 and 14 are wired through it explicitly, with defaults chosen so that omitting them is a *specific* outcome rather than a vague one:

| Variable | Omitted means |
| --- | --- |
| `REDIS_PASSWORD` | **Compose refuses to start.** Required, not optional: Redis holds the spent-refresh-token denylist, so anything able to write to it can delete a key and turn a revoked token back into a live one — undoing a logout, a sign-out-everywhere (ADR-036) and the reuse teardown (ADR-039). It also holds the agent queue, so write access is enough to make a worker send messages of somebody's choosing. Put the same value in `REDIS_URL` as `redis://:PASSWORD@redis:6379/0` |
| `CREDENTIAL_ENCRYPTION_KEYS` | Every workspace sends through `META_ACCESS_TOKEN`; a workspace trying to store its own credential is refused rather than having it stored in the clear. **Connecting a number still works** — ownership is proven with the supplied token and the token is then discarded (ADR-037) |
| `DEFAULT_PLAN_CODE` | New workspaces start on `starter` |
| `RATE_LIMIT_*` | Limiting is on, at the application defaults |
| `MAX_REQUEST_BYTES`, `REQUEST_TIMEOUT_SECONDS` | 32 MB and 60 seconds |
| `METRICS_ENABLED` | Metrics are **on**. `/metrics` is served on the internal network, and the worker writes the cross-process counters the API renders. Set it to `false` on both processes to remove the endpoint and stop the counters; setting it on one publishes half the signals, which the deployment drift guard refuses |
| `BACKUP_DIR`, `BACKUP_RETENTION_DAYS` | `./backups` on the host and fourteen days of **local staging**. Read by `scripts/backup_postgres.sh` and never by the application, which is why neither is a `Settings` field |
| `BACKUP_DESTINATION` | **`none`, and the backup then refuses to report success.** A dump on the same host as its database is not a backup, so a run with nowhere to put it fails rather than looking healthy. Set `s3` with a bucket (ADR-075) |
| `BACKUP_S3_SSE` | **Required once `BACKUP_DESTINATION=s3`.** `AES256` or `aws:kms`. The uploader refuses to send a dump without it and refuses to record a success unless the store confirms the object is encrypted. A dump is every conversation, phone number and lead the platform holds (ADR-090) |
| `BACKUP_S3_*`, `BACKUP_S3_ACCESS_KEY_ID/SECRET` | No off-host destination. These reach the `backup` service alone — neither the API nor the worker gets them, so a compromised application container cannot read or delete the backups |
| `BACKUP_STATUS_PATH` | The API publishes no `wasla_backup_*` series, and the absence is the alert: "this deployment cannot tell you about its backups" |
| `QUEUE_VISIBILITY_TIMEOUT_SECONDS` | 120 seconds. How long a worker's claim on a job is good for before a recovery pass may reclaim it; workers renew every third of it while they live (ADR-074). Must be the same on the API and the worker, which the drift guard enforces |

`REDIS_PASSWORD` is consumed twice on purpose: as the server's `--requirepass` and as the credential inside `REDIS_URL`. The healthcheck authenticates too, so a mismatch fails the check rather than reporting a healthy server that refuses every real client.

`CREDENTIAL_ENCRYPTION_KEYS` **must be identical for the API and the worker.** The worker decrypts a workspace's credential in order to send with it, so a worker missing a key the API used cannot send for that workspace at all.

When `EMAIL_ENABLED=true`, at least one valid AES-256 key is mandatory even if
no workspace-specific Meta credential is used. The API seals verification,
reset, and invitation outbox context; the worker must receive the same ordered
key ring to open it. Rotate by prepending the new key, deploy API and worker
together, and retain old keys through the longest pending-message and backup
retention window before removing them.

## Reverse proxy and TLS

The shipped API command explicitly starts Uvicorn with `--no-proxy-headers`.
Wasla's own `client_identity` code is therefore the sole parser of forwarded
addresses and applies the configured trusted-proxy list. Keep this flag in
every direct/systemd/Kubernetes command, including loopback-proxy topologies;
otherwise Uvicorn may rewrite the ASGI peer from attacker-supplied
`X-Forwarded-For` before the application can enforce its trust boundary.

`nginx/nginx.conf` covers reverse proxying, request size limits, security headers, client IP forwarding, proxy timeouts and WebSocket upgrade support. It has been validated with `nginx -t` and exercised end to end: the HTTP listener redirects, the proxy passes traffic, an oversized body is refused at the proxy, and `X-Forwarded-For` reaches the application.

**What the proxy logs** (FEB-35, ADR-199). Every access log in `nginx/nginx.conf` uses one format, `wasla_safe`, which writes the normalised path (`$uri`) and never the query string: no `$request`, `$request_uri`, `$args`, `$arg_*`, `$query_string` or `$http_referer`. A search term (`?q=`), a filter and the event stream's ticket travel in the query string, and the application's own logs record none of them. Each `server` names the format itself, because the file is included in the image's `http` block, whose own access log (`main`) writes the request line and the referrer - a `server` without one would inherit it. `tests/integration/test_deployment_configuration.py` fails if a forbidden variable, nginx's own `combined` / `main` format or a `server` without an access log comes back. **The error log is not covered and cannot be:** nginx writes the request line, query string included, into its own error entries (an upstream timeout, a refused connection, a body too large), and no directive removes it. So nginx's error log can hold a customer's name or number someone searched for: keep it for no longer than the application's logs (14 days unless your retention policy says less), restrict who reads it, and do not ship it to a third party unredacted. A different proxy in front of the API must follow the same rule.

**Where nginx's logs go, and how long they are kept.** The pinned `nginx:1.27-alpine` image links `/var/log/nginx/error.log` and `access.log` to the container's stderr and stdout, so both are kept by Docker's logging driver, not in a file nginx rotates. Docker's default `json-file` driver keeps them **without a bound** until the container is removed, so `docker-compose.prod.yml` gives the `nginx` service its own bound:

```yaml
logging:
  driver: json-file
  options:
    max-size: "10m"
    max-file: "5"
```

That is at most about 50 MB of nginx output on the host, the oldest file dropped first. It is a bound by **size, not by days**: how many days it covers depends on traffic, and on a quiet host it can cover more than 14. `tests/integration/test_deployment_configuration.py` fails if the block is removed or made unbounded. If your policy needs a bound by time, keep nginx's output with another driver instead:

- **journald** — set `logging: { driver: journald }` on the service (or `"log-driver": "journald"` in `/etc/docker/daemon.json`) and bound the journal in `/etc/systemd/journald.conf` with `MaxRetentionSec=14day` (and `SystemMaxUse=` for a size cap), then `systemctl restart systemd-journald`.
- **a host file with logrotate** — have the driver or a collector write to `/var/log/wasla/nginx.log` and rotate it with `daily`, `rotate 14`, `compress`, `missingok`, `create 0640 root adm`.

Only the host's administrators may read these logs (`docker logs` needs the Docker group, which is root-equivalent; journald's `adm` / `systemd-journal` groups; the logrotate file's `0640 root adm`). This example ships nginx's logs nowhere.

**Every other service is bounded the same way** (FEB-41, ADR-201). The compose file declares the bound once, as `x-logging: &default-logging` (json-file, `max-size: "10m"`, `max-file: "5"`), and every service carries `logging: *default-logging` - nginx keeps its own block with the same values. That is at most about 50 MB of output per service, by size and not by days; the journald alternative above applies to any of them. `tests/integration/test_deployment_configuration.py` fails if any service, including one added later, has no bound.

### Before the first deploy

Tick each line on the host before the first deploy that uses this example:

- [ ] **nginx's log retention** — the shipped `logging:` block on the `nginx` service kept, or an equivalent bound by size or time set (the section above).
- [ ] **Every service's log retention** - the shared `x-logging` bound kept on every service, or an equivalent bound by size or time set (the section above; FEB-41).
- [ ] **nginx's log readers restricted** — only the host's administrators can run `docker logs` or read the journal or log file that holds them.
- [ ] **security.yml green on the commit being deployed** — the release gate requires it. RGM-27, its last open finding, is fixed: the scan and the release build the image's runtime stage without the build cache, so Debian's fixes are applied each time.
- [ ] **`API_PUBLIC_URL` set** to the API's public origin (`https://api.<domain>`), beside `APP_PUBLIC_URL` (`https://app.<domain>`), wherever `BILLING_PROVIDER=paymob` (FEB-12).
- [ ] **Embedded Signup, if offered** — Business Verification, App Review of the two WhatsApp permissions, the Facebook Login for Business configuration id in `META_EMBEDDED_SIGNUP_CONFIG_ID`, the app's HTTPS domain in Allowed domains and Valid OAuth redirect URIs, and the webhook fields `account_update`, `history`, `smb_app_state_sync`, `smb_message_echoes` subscribed in the App Dashboard ([RUNBOOK.md](RUNBOOK.md), ADR-204). Unset, the connect screen offers only the access-token form.
- [ ] **Paymob dashboard URLs** — Developers → Payment Integrations → each integration: the *Transaction processed callback* → `${API_PUBLIC_URL}/api/v1/webhooks/paymob`; the *Transaction response callback* (the browser's redirect) → `${APP_PUBLIC_URL}/billing/checkout/return`. The intention names both too; the dashboard's values are what Paymob uses when an intention does not.

**TLS is not included and cannot be.** Certificates are issued to a domain by a certificate authority; nothing in this repository knows the domain. A self-signed certificate shipped here would be worse than none — it would look like TLS while failing every client that checks.

What ships is the structure around it. The HTTP listener on port 80 serves the ACME challenge and redirects everything else to HTTPS. The API's `server` block listens on **8443 in plain HTTP**, published on loopback only, and on 443 once the host's TLS file exists.

**Certificates and ports are host settings, not edits to shipped files** (ARCH-05). The deploy workflow copies `docker-compose.prod.yml`, `nginx/` and `deploy/monitoring/` over the host's on every release, so anything edited in them is gone after the next one. What it never writes:

| On the host | What it holds |
| --- | --- |
| `tls/tls.conf` (folder: `NGINX_TLS_DIR`) | `listen 443 ssl`, `server_name`, the certificate paths, HSTS. nginx.conf includes `*.conf` from it. Start from `nginx/tls.conf.example` |
| `.env` | `NGINX_HTTPS_BIND=443` publishes HTTPS (default `127.0.0.1:8444`); `NGINX_PLAIN_BIND` moves the plain listener (default `127.0.0.1:8443`); every secret |

### The inbox event stream (ADR-155)

`GET /api/v1/events/stream` is one long `text/event-stream` response per open inbox. Its own `location` in `nginx/nginx.conf` holds it for up to an hour (`proxy_read_timeout 1h` - the application writes a keep-alive every `RT_KEEPALIVE_SECONDS`, 15, so an hour of silence is a dead client and the browser reconnects with `Last-Event-ID`), with `proxy_buffering off`, `proxy_cache off`, an upstream keepalive connection rather than an upgrade, and an access log format that records `$uri` and never `$request`: the stream's single-use ticket is in the query string, because a browser's `EventSource` cannot send a header. The application answers it with `Cache-Control: no-store` and `X-Accel-Buffering: no`, and exempts it from its own 60 s request timeout. Every other location is unchanged. A proxy or load balancer of your own in front must likewise not buffer it and must allow an idle read of more than 15 s.

**Capacity.** Uvicorn stays one process per API container. A stream holds no database connection: one Redis `XREAD BLOCK` per process - over the streams of every workspace open there, so open inboxes do not use up `REDIS_MAX_CONNECTIONS` (ARCH-01) - fans hints out, and one batched check per workspace per keep-alive re-validates every stream of that workspace (token versions, memberships, the workspace, the active workspace - four queries whatever the number of streams). Measured on one process (`tests/integration/test_events_capacity.py`): 200 open streams of one workspace, 20 messages, every stream received every hint, p95 delivery 0.27 s from before ingestion (0.05 s with one stream), at most ~280 KiB of Python heap per open stream (client and server measured together). `RT_STREAMS_PER_USER` (5) and `RT_STREAMS_PER_WORKSPACE` (100) are counted across every container in Redis; size the second to the largest team, and the number of API replicas to the total open inboxes.

**Restart and drain.** The entrypoint starts the API with `python -m app.serve` (ADR-157): uvicorn, in a server whose exit handler is the one the operating system calls. On SIGTERM (or SIGINT) each API process first tells every open stream to send `event: closed` with reason `server_restart` and end - within milliseconds - then Uvicorn's usual graceful shutdown proceeds; a stream that opens after the signal is closed at once. A stop with streams open takes about a second (measured: 20 streams, `docker stop` done in 1.25 s, exit 0), well inside the 30 s `stop_grace_period` and inside Docker's own default stop timeout. The first log line of each process says which it is: `events.shutdown_hook active=true`. Started any other way - plain `uvicorn app.main:app` - the API serves, logs `active=false`, and on stop cuts every stream at the graceful bound below instead of closing it. Browsers reconnect, to another replica if one is up, with `Last-Event-ID`; nothing is lost within `RT_STREAM_RETENTION_SECONDS` (900). To drain one replica, take it out of the upstream, then stop it.

The entrypoint bounds that graceful shutdown with `--timeout-graceful-shutdown` (`UVICORN_GRACEFUL_SHUTDOWN_SECONDS`, default 25) - a backstop, no longer what ends a healthy stream: a connection the runtime never finishes closing must not keep the application's own shutdown - publishing the last realtime hints, closing Redis and the database - from running before the container's `stop_grace_period` (30 s) ends in a kill. Keep the bound below the grace period if either changes. A stream whose client leaves is unsubscribed and uncounted at once, however the response ends (FSR-02), so a closed tab never holds one of a person's five places.

### Issuing the first certificate

The ordering matters, and getting it wrong produces a deadlock that looks like a broken proxy: a redirect to HTTPS cannot be verified while the certificate that would serve HTTPS does not exist. That is why the ACME location is matched with `^~` — it is served *before* the redirect.

```bash
# 1. Bring up the stack. Port 80 must be reachable from the internet.
docker compose -f docker-compose.prod.yml up -d

# 2. Issue, using the webroot nginx already serves.
docker run --rm   -v /etc/letsencrypt:/etc/letsencrypt   -v ./certbot/www:/var/www/certbot   certbot/certbot certonly --webroot     --webroot-path=/var/www/certbot     -d api.example.com     --email ops@example.com --agree-tos --no-eff-email

# 3. Switch HTTPS on, in files no release overwrites: set server_name and the
#    certificate paths in the copy, and publish 443 from the host's .env.
mkdir -p tls && cp nginx/tls.conf.example tls/tls.conf && ${EDITOR:-vi} tls/tls.conf
echo 'NGINX_HTTPS_BIND=443' >> .env

# 4. Check the configuration parses BEFORE reloading. A bad path here means
#    nginx refuses to start, and it is currently the only thing serving.
docker compose -f docker-compose.prod.yml exec nginx nginx -t

# 5. Recreate the proxy with the new port. From now on a changed certificate or
#    TLS file needs only `exec nginx nginx -s reload`.
docker compose -f docker-compose.prod.yml up -d nginx
```

### Renewal

Certbot certificates last 90 days. Renewal must be automatic and it must reload nginx — a renewed certificate on disk that nginx has not re-read is an expired certificate as far as every client is concerned.

```
0 3 * * * docker run --rm -v /etc/letsencrypt:/etc/letsencrypt     -v /opt/wasla/certbot/www:/var/www/certbot certbot/certbot renew --quiet &&     docker compose -f /opt/wasla/docker-compose.prod.yml exec -T nginx nginx -s reload
```

Set a calendar reminder for the first expiry regardless. Renewal automation failing silently is the standard way a site goes down on a Sunday.

### If TLS terminates upstream

Point the load balancer or ingress at the plain listener, which does not redirect: set `NGINX_PLAIN_BIND` to a private address it can reach (`10.0.0.5:8443`), never a public one, and leave `tls/` empty. It **must** set `X-Forwarded-Proto`. Without it the application believes every request arrived in plaintext. It must also set `X-Forwarded-For`: the authentication rate limiter counts by client address, and without it every user shares one identity and one budget ([ADR-032](../DECISIONS.md)).

## What the shipped Compose file passes to which process

`docker-compose.prod.yml` enumerates its environment explicitly rather than
forwarding a `.env`, so nothing reaches a container by accident. That
enumeration is now held against `Settings` by
`tests/integration/test_deployment_configuration.py`, which fails CI when a
setting a feature needs is not wired in ([ADR-062](../DECISIONS.md)) - the file
had gone five phases without Google, email or Paymob, and the stack came up
perfectly while none of them could be switched on.

Two rules shape it:

**Every feature setting is `${VAR:-}`, never `${VAR:?}`.** The infrastructure a
deployment cannot run without - the image, the database URL, `JWT_SECRET`,
`META_APP_SECRET` - stays mandatory at interpolation. A feature nobody enabled
is different: refusing to bring the stack up over an absent Google client secret
would make an optional integration compulsory. What refuses a *half* configured
feature is the application's own validator, which knows which combinations are
coherent.

**Each process gets only what it reads.** The table below groups the settings
the four optional integrations need; it is a summary, and the authoritative
list is `FEATURE_SETTINGS` in the drift guard, which expands each prefix
against `Settings.model_fields` rather than restating a count that would rot.
The guard enforces the dashes as well as the ticks - a secret injected into a
process that does not read it fails CI the same way a missing one does
([ADR-063](../DECISIONS.md)).

| Setting group | API | Worker | Why |
| --- | :-: | :-: | --- |
| `APP_PUBLIC_URL` | ✓ | ✓ | The browser's return from Paymob and every emailed link are built from it |
| `API_PUBLIC_URL` | ✓ | ✓ | The Paymob server-to-server callback is built from it (FEB-12): the API's own public origin, because the app's origin - a Cloudflare Worker - does not serve `/api/v1/webhooks/paymob`. Required with `BILLING_PROVIDER=paymob` in staging and production; elsewhere, unset, the callback falls back to `APP_PUBLIC_URL` |
| `EMAIL_ENABLED`, `EMAIL_PROVIDER`, `EMAIL_FROM`, `EMAIL_REPLY_TO` | ✓ | ✓ | The API writes outbox rows, the worker renders and sends |
| `RESEND_API_KEY` | — | ✓ | The API never sends. The credential lives in one container |
| `RESEND_WEBHOOK_SECRET` | ✓ | — | Only the API serves the delivery webhook, so only the API can verify one ([ADR-063](../DECISIONS.md)) |
| `EMAIL_VERIFICATION_*` | ✓ | — | Challenges are issued on the request path |
| `EMAIL_MAX_ATTEMPTS`, `EMAIL_WORKER_POLL_SECONDS` | — | ✓ | Delivery retries and the poll interval belong to the email worker |
| `GOOGLE_*` | ✓ | — | Nothing in the worker touches OIDC, so the client secret reaches exactly one container |
| `BILLING_PROVIDER`, `PAYMOB_*` | ✓ | ✓ | The API creates intentions and verifies callbacks; the worker collects renewals |
| `BILLING_PAST_DUE_DAYS`, `BILLING_SUSPEND_AFTER_DAYS` | ✓ | ✓ | The worker acts on them; the API carries them so the ordering rule is validated by whichever process starts first |
| `META_ACCESS_TOKEN`, `META_API_VERSION` | ✓ | ✓ | **Both processes call the Graph API.** The worker sends agent replies, follow-ups and campaigns and downloads inbound media; the API sends when a colleague replies by hand from the inbox. Each resolves the workspace's own encrypted token where there is one and this platform token where there is not, so a container without it sends with an empty bearer |
| `META_APP_ID`, `META_EMBEDDED_SIGNUP_CONFIG_ID`, `META_EMBEDDED_SIGNUP_VERSION`, `META_ONBOARDING_API_VERSION`, `META_EMBEDDED_SIGNUP_COEXISTENCE`, `META_ONBOARDING_WEEKLY_LIMIT`, `COEXISTENCE_REMINDER_DAYS` | ✓ | ✓ | **Embedded Signup (ADR-204).** The API exchanges the popup's code and serves the onboarding reads; the worker requests a Coexistence number's two one-time syncs with the app's id on the onboarding version. Empty `META_EMBEDDED_SIGNUP_CONFIG_ID`: Embedded Signup is not offered and only the access-token form connects a number |
| `META_APP_SECRET`, `META_VERIFY_TOKEN` | ✓ | — | Only the API serves the webhook, so only the API verifies a signature or answers a subscription challenge |

`docker-compose.yml` is not held to this: it forwards a developer's whole `.env`
through `env_file` and therefore cannot drift.

## Dunning

A renewal invoice that goes unpaid moves the workspace through two states, both
measured in days from the moment the invoice was **issued**
([ADR-061](../DECISIONS.md)):

```
ACTIVE ──BILLING_PAST_DUE_DAYS──▶ PAST_DUE ──BILLING_SUSPEND_AFTER_DAYS──▶ SUSPENDED
   ▲                                  │                                        │
   └────────────── a settled payment lifts either ───────────────────────────┘
```

`PAST_DUE` still serves: a failed card is a conversation to have, not a
disconnection. `SUSPENDED` does not - the paid plan stops resolving and the
workspace falls back to `DEFAULT_PLAN_CODE`, so it keeps a usable free tier
rather than being locked out. Nothing is deleted, no further invoice is raised
and no saved card is charged.

Paying the outstanding invoice restores service. A **cancelled** or **expired**
subscription is not revived by a payment, deliberately: those are decisions
somebody made.

Defaults are 7 days and 30. The second must be strictly greater than the first
or the application refuses to start, in every environment - suspending a
workspace in the same sweep that first tells it anything is the opposite of a
grace period.

## Payments

Off unless `BILLING_PROVIDER=paymob`. With it set, all of
`PAYMOB_SECRET_KEY`, `PAYMOB_PUBLIC_KEY`, `PAYMOB_HMAC_SECRET`,
`PAYMOB_INTEGRATION_IDS` and `APP_PUBLIC_URL` are required - and in staging and
production `API_PUBLIC_URL` too, the API's own origin the callback is built on
(FEB-12) - and the application refuses to start without them — in staging as well as production, because a
deployment taking real payments with no HMAC secret answers 503 to every
callback while transactions complete at Paymob.

**1. Get the credentials.** Paymob dashboard → Settings → Account Info for the
secret and public keys, and the HMAC secret. Integration ids are per payment
method under Payment Integrations. Test and live keys are different values and
must be used with matching integration ids; the base URL is the same either way.

The keys carry their mode in them — `sk_test_…` / `sk_live_…` and
`pk_test_…` / `pk_live_…` — and the application refuses to start if the two
disagree. That pairing is worth understanding rather than working around: a
live secret key with a test public key creates a *real* intention and sends the
customer to a *test* payment page, so nothing is ever collected and every
callback is for money that does not exist. Both halves look perfectly valid on
their own, which is why it is checked at boot. Test keys in production are
refused for the mirror-image reason.

**2. Register the callback URL.** Set the integration's *transaction processed*
callback to:

```
https://<your-host>/api/v1/webhooks/paymob
```

It must be reachable from the internet and must **not** sit behind the proxy's
auth or IP allowlist — it authenticates itself with an HMAC, and a proxy that
blocks it turns every payment into a charge nobody records. Like the other two
webhooks it is exempt from rate limiting: a 429 there loses a payment
notification.

**3. Set the response callback** (where the customer's browser lands) to a page
in your frontend. It is for showing a result and is not trusted for anything.

**4. Test before going live.** With test keys, the cards Paymob publishes work
against the same URLs. Confirm a `payment_events` row appears with
`outcome = applied` and the invoice moves to `paid`.

Worth doing in the same sitting, because each exercises a path nothing else
does:

- **Send the same callback twice** (Paymob's webhook testing tool, or replay
  the request). The second must be `duplicate` and `invoices.amount_paid` must
  not move.
- **Refund the test payment** through `POST /billing/payments/{id}/refund`.
  The response is `202` and says `refund_pending`; the payment only becomes
  `refunded` when Paymob's callback arrives, which is the thing this step is
  really testing.
- **Leave a renewal unpaid** past `GRACE_DAYS` if you can move the clock, and
  confirm the subscription becomes `past_due` while still serving.

**5. Recurring card debits ship, and they are off until you configure them.**
Wasla renews on its own calendar and raises an invoice. If the workspace has a
saved card and this deployment is configured for merchant-initiated charges,
the billing sweep debits it; otherwise the customer pays the invoice through a
checkout exactly as before, which is the state every deployment starts in.

Turning them on takes two values, and the second is the one that gets
forgotten:

- **`PAYMOB_MOTO_INTEGRATION_ID`** — a MOTO integration Paymob enables per
  merchant. Without it `can_charge_saved_methods` is false and no automatic
  charge is attempted.
- **`PAYMOB_API_KEY`** — Paymob's older auth-token flow, which is what the
  *inquiry* endpoint takes. **Set it wherever you set the integration id.**
  Without it an attempt whose callback never arrives can never be resolved:
  the invoice is never charged again, the workspace keeps being served, and
  the only thing that says so is the reconciliation backlog metric.

Before enabling either, confirm the metrics exist. `curl` the exposition and
look for `wasla_payment_reconciliation_total` and
`wasla_oldest_pending_payment_age_seconds`; both render now, and the alert
expressions in [docs/OBSERVABILITY.md](OBSERVABILITY.md) are written against
them. An unresolved attempt keeps a workspace served indefinitely, and that is
only acceptable because the backlog is alertable on its age.

See [docs/BILLING.md](BILLING.md) for the protocol - the attempt is committed
before Paymob is called, so a crash leaves a question a query can answer rather
than a fact nothing recorded.

## Email sending domain

Email is off unless `EMAIL_ENABLED=true`, and turning it on without the DNS
below produces a deployment that boots, queues rows, and has every one of
them permanently rejected. Do the DNS first.

**1. Verify the sending domain with Resend.** In the Resend dashboard, add
the domain that `EMAIL_FROM` sits on and publish the records it gives you:

- **DKIM** — a `TXT` (or `CNAME`, depending on what Resend issues) on a
  selector subdomain. This is what signs the mail; without it, delivery to
  most large mailbox providers fails or lands in spam.
- **SPF** — a `TXT` on the sending domain authorising Resend's senders. If
  the domain already has an SPF record, **merge** into it. Two SPF records on
  one domain is a permanent error, not two policies.
- **MX** — only if Resend asks for one on the sending subdomain.

Wait for the dashboard to report the domain verified before enabling email.

**2. Publish a DMARC policy.** A `TXT` at `_dmarc.<domain>`. Start at
`p=none` with a reporting address, read the reports for a week or two, and
only then tighten to `p=quarantine` and `p=reject`. Going straight to
`p=reject` before SPF and DKIM are confirmed aligned bounces your own mail.

**3. Prefer a subdomain for transactional mail** — `mail.example.com` or
similar. Sender reputation is per-domain, so keeping product mail off the
apex protects everything else that domain sends.

### Email verification settings

Two knobs, both optional and both bounded (ADR-043). They are validated by the
settings field rather than only in production, so an out-of-range value refuses
to boot in staging and on a developer's laptop too.

| Variable | Default | Bounds | What a wrong value costs |
| --- | --- | --- | --- |
| `EMAIL_VERIFICATION_TTL_SECONDS` | `600` | 60-3600 | Too low and codes expire while somebody opens their mail client. Too high and a six-digit code becomes a long-lived password with twenty bits of entropy |
| `EMAIL_VERIFICATION_MAX_ATTEMPTS` | `5` | 1-10 | Too low and one mistype burns the challenge. Too high and a million-value keyspace starts being worth searching |

Values outside the bounds are **refused, not clamped**: a deployment that
silently corrected them is a deployment whose operator believes something false
about how long a code lives.

## Google sign-in

Off by default, and off means the five Google routes answer `404` — a feature
nobody configured does not exist in this deployment. Turning it on makes the
other three mandatory at startup, because half-configured Google sign-in is a
button that always fails with the only error message on Google's domain.

| Variable | Secret | Purpose |
| --- | --- | --- |
| `GOOGLE_ENABLED` | no | `false` by default. `true` makes the three below mandatory |
| `GOOGLE_CLIENT_ID` | no | From Google Cloud Console → Credentials → OAuth 2.0 Client ID, type *Web application*. Startup refuses a value not ending in `.apps.googleusercontent.com`, which catches the secret being pasted into this field |
| `GOOGLE_CLIENT_SECRET` | **yes** | Used in exactly one place: the server-to-server code exchange |
| `GOOGLE_REDIRECT_URI` | no | A **frontend** route, not an API one. Google exact-matches it against the console — scheme, host, port and path, trailing slash included. Must be `https` in production, because a single-use authorization code arrives in its query string |

`GOOGLE_CLIENT_SECRET` belongs to the API process only: never a Docker build
argument, never in an image layer, never in a frontend bundle, returned by no
endpoint including `/health`, and never logged. Google permits two secrets
briefly, so rotate by adding the new one, deploying, then deleting the old one
in the console.

**Google sign-in requires Redis.** The state, nonce and PKCE verifier for an
in-flight authorization live there and nowhere else, so a Redis outage makes
Google sign-in *unavailable* rather than unverified (ADR-051). Password login is
unaffected. This is deliberately the opposite of the rate limiter's fail-open
posture: a degraded limiter still slows an attacker, whereas a process-local
approximation of a single-use replay control is not weaker but absent.

Verify a deployment by requesting `POST /api/v1/auth/google/authorize`. A `404`
means the feature is off or half-configured; a `200` carrying an
`authorization_url` on `accounts.google.com` means the configuration loaded.

Verification needs no DNS or provider configuration of its own — it sends
through the same outbox, worker and Resend adapter as everything else. With
`EMAIL_ENABLED=false` no code is ever delivered, and the endpoints still answer
`202`, so a deployment that leaves email off has verification that nobody can
complete. That is the same no-op the password reset has, and for the same
reason.

**4. Configure the delivery webhook.** In Resend, add an endpoint pointing at
`https://<your-host>/api/v1/webhooks/email` and subscribe it to at least
`email.delivered`, `email.bounced` and `email.complained`. Copy the signing
secret it issues — it starts with `whsec_` — into `RESEND_WEBHOOK_SECRET`.

The route is unauthenticated by necessity and defends itself with the Svix
HMAC, so it must be reachable from the internet and must **not** be behind
the proxy's auth or IP allowlist. It is exempt from rate limiting and from
the request timeout for the same reason the Meta webhook is: a non-2xx makes
a provider retry and eventually disable the endpoint.

**5. Split the credentials by process.** `RESEND_API_KEY` is needed by the
**worker** only — the API never talks to a provider. `RESEND_WEBHOOK_SECRET`
is needed by the **API** only. Giving each container only the one it uses
means a compromised API container holds no sending credential.

**6. Run the email worker.** It is one kind among the existing set, so
`WORKER_KINDS` must include `email` (the default set includes it). A
deployment with email enabled and no email worker queues rows nobody
delivers.

Verify before announcing anything: register a throwaway workspace, request a
password reset for it, and confirm the message arrives, that its link opens
your `APP_PUBLIC_URL`, and that the row reaches `delivered` — which only
happens if the webhook is wired correctly.

## Monitoring

`docker-compose.prod.yml` runs Prometheus and Alertmanager alongside the API and
the worker. Neither publishes a port: a published Prometheus is an
unauthenticated read of the deployment's operational shape, and a published
Alertmanager is an unauthenticated way to *silence* alerts. Reach them by
tunnelling (`docs/OBSERVABILITY.md`).

Configuration lives in `deploy/monitoring/` and is bind-mounted read-only:

| File | What it is |
|---|---|
| `prometheus.yml` | Scrape config and the Alertmanager address. `external_labels.environment` is a **literal** — Prometheus does not expand environment variables, so a deployment that wants a different value mounts its own copy. |
| `alerts.yml` | The alert rules, with a promtool test for each in `tests/`. OBSERVABILITY.md describes them by area. |
| `alertmanager.yml` | Two receivers, split critical/warning, plus an inhibit rule. |

### The webhook is a file, not an environment variable

**Alertmanager does not expand environment variables in its configuration.** A
`${...}` placeholder there produces a container that refuses to start
(`unsupported scheme ""`). The Slack webhook is read from a file instead, which
is also the better place for a credential — an environment variable is visible
in `docker inspect` and in `/proc/<pid>/environ` to anything that can read the
process.

```bash
install -m 0400 /dev/stdin /srv/secrets/wasla_slack_webhook <<'EOF'
https://hooks.slack.com/services/...
EOF
echo 'ALERTMANAGER_SLACK_WEBHOOK_FILE=/srv/secrets/wasla_slack_webhook' >> .env
```

A **Slack webhook URL is a credential** — anybody holding it can post to the
channel. Never commit one.

The default is a committed *empty* placeholder, so a deployment that has not
chosen a chat tool still starts. Rules evaluate and firing alerts are visible in
Alertmanager's own UI; only delivery fails, and it logs that it did.

### Confirm delivery once

The pipeline's configuration is verified in CI; **delivery to a real receiver is
not**, because it needs a credential CI cannot have. Confirm it by hand after
the first deploy:

```bash
docker compose -f docker-compose.prod.yml exec alertmanager   amtool --alertmanager.url=http://localhost:9093 alert add   alertname=DeliveryTest severity=critical component=lifecycle
```

A message should arrive in the configured channel. Until somebody has seen one,
treat alerting as unproven however green CI is.

## CI/CD

| Workflow | Responsibility | Status |
| --- | --- | --- |
| `ci.yml` | Ruff, Black, MyPy, the full suite with coverage (split by file across parallel shards by `scripts/ci_shards.py`, then combined and checked that every collected test ran exactly once), application start-up, migrations up/down/up, `alembic check`, image build and container liveness | Implemented |
| `security.yml` | Dependency audit (pip-audit), secret scan over full history (gitleaks), container scan (Trivy) | Implemented |
| `deploy.yml` | Build, scan, publish to GHCR, deploy, verify readiness | Implemented |

### How a release reaches production

```
push to main → ci.yml (quality, tests, migrations, image)
                  │  conclusion == success
                  ▼
            deploy.yml publish  → build → push to ghcr.io → Trivy scan
                  │  image addressed by digest
                  ▼
            deploy.yml deploy   → migrate → up --wait → readiness gate
```

**The last step asks the application, not the proxy.** It was

```
curl -fsS --max-time 10 http://127.0.0.1/health/ready
```

and port 80 on the host is nginx, whose only non-ACME rule is a 301 to HTTPS.
`curl -f` fails on 4xx and 5xx; a 301 without `-L` exits **zero**. So the final
gate of every deployment passed whenever nginx was running, whatever had
happened to the API, the database or the migrations. `up -d --wait` does not
cover that either: it waits on *liveness*, which is deliberately independent of
PostgreSQL and Redis, so a running API with a dead database satisfied both.

It is now `docker compose exec -T api scripts/check_readiness.sh`, which puts
the request inside the compose network on the application's own port — there is
nothing in between to redirect — and checks two things rather than one: the
status must be a 2xx, and the body must say the application is ready. A 200
from something that is not this endpoint satisfies the first and proves
nothing.

Measured against real containers:

| What is wrong | Gate |
| --- | --- |
| nginx answering on port 80 | fails — `expected a 2xx, got 301` |
| PostgreSQL stopped | fails — `expected a 2xx, got 503` |
| API not listening | fails — `could not reach` |
| a 200 that is not this endpoint | fails — `did not report ready` |
| everything reachable | passes — `reported ready` |

Run it by hand after any deployment you did not watch:

```bash
docker compose -f docker-compose.prod.yml exec -T api scripts/check_readiness.sh
```

**Deployment is gated on CI rather than repeating it.** On every path - a push
to `main`, a tag, a manual run - the first job (`scripts/require_green_commit.py`)
requires `CI` and `security`, and `Frontend` where the commit has a run of it, to
have succeeded on the exact commit, and waits up to an hour for one still running
(ARCH-16). Tag a commit after its branch was pushed: the checks belong to the
push, and a commit never pushed to a branch has none. For a `workflow_run`,
both privileged jobs require a successful CI run caused by a `push` to this
repository's own `main`. A fork pull request whose branch is named `main`
cannot publish or deploy. The checkout uses the CI run's `head_sha` with
`persist-credentials: false`; a tag push or manual dispatch needs
write access and passes the same gate. The published image is scanned and deployment uses its digest.
GitHub's fork approval policy, production environment reviewers and branch
restrictions, and live GHCR tag provenance still need deployment verification
(DV-S1 in [SECURITY_AUDIT.md](../SECURITY_AUDIT.md)).

**It checks out the commit CI verified**, not the branch head. Between CI finishing and deployment starting, `main` may have moved, and publishing the newer commit would ship something no test ever saw.

**Images are addressed by digest.** `sha-<commit>` names exactly one build and never moves; `main` and `latest` exist for people. The deploy step passes a digest, so what is deployed is bit-for-bit what was built and scanned.

**The image is scanned after it is pushed, not before.** A failing scan must not leave `main` with nothing published — the image exists, the finding is visible, and the deploy job refuses to ship it. Blocking the push instead would mean a critical CVE in a base image also destroys the ability to roll forward with a fix.

### What deployment needs configured

Publishing needs nothing: `GITHUB_TOKEN` is the registry login, so there is no separate credential to rotate or leak. Deployment needs these, and the job **fails loudly** when they are absent rather than reporting a success that touched no server:

| Secret | Purpose |
| --- | --- |
| `DEPLOY_HOST` | Host to deploy to |
| `DEPLOY_USER` | SSH user |
| `DEPLOY_SSH_KEY` | Private key for that user |
| `DEPLOY_KNOWN_HOSTS` | The host's public key, pinned — trusting an unknown host on first connection is how a deploy ends up talking to somebody else's server |

| Variable | Purpose |
| --- | --- |
| `DEPLOY_PATH` | Where the compose file lives on the host (default `/opt/wasla`) |
| `WASLA_PUBLIC_URL` | Shown on the GitHub environment |

The `production` environment is where an approval gate belongs. Everything else the stack needs — database credentials, `JWT_SECRET`, `CREDENTIAL_ENCRYPTION_KEYS` — lives on the deployment host, not in GitHub: the workflow ships a compose file and an image reference, never a secret.

### The frontend tier's signing secret

`SESSION_FORWARD_SECRET` (FEB-01, ADR-190) is set when the frontend is deployed,
not before: on the API (the `api` service of `docker-compose.prod.yml` forwards
it) and on every Worker of the customer app and the console - **the same value**,
at least 32 random bytes, for example
`python -c 'import secrets; print(secrets.token_urlsafe(48))'`. Unset, the API
ignores every forwarded address and counts each request by its own peer, which
is the right behaviour while no frontend exists. The worker serves no HTTP and
does not need it.

### Rolling back

Deploy the previous digest. The procedure, and why a rollback must not run migrations, is in [RUNBOOK.md](RUNBOOK.md).

## The e2e stack is never deployed

`docker-compose.e2e.yml` is a test stack with public test secrets written into
it, for the frontend's Playwright journeys and local development
(tests/e2e_stack/README.md). It shares nothing with `docker-compose.prod.yml` -
not a file, not an image, not a volume - and must never be deployed.

## Frontend

The three browser applications live in `frontend/` (ADR-189, ADR-192) and are not part of the backend image.

| App | Host (ADR-189) | Production origin (FEQ-04) | Local |
| --- | --- | --- | --- |
| Marketing (Astro, static) | Cloudflare Workers static assets | `https://www.iwasla.tech` (the apex redirects to it) | `http://localhost:4321` |
| Customer app (Next.js) | Cloudflare Workers with OpenNext | `https://app.iwasla.tech` | `http://localhost:3000` |
| Console (Next.js) | Cloudflare Workers with OpenNext | `https://console.iwasla.tech` | `http://localhost:3001` |
| API | as today | `https://api.iwasla.tech` | `http://localhost:8000` |

Build-time settings, per app, read by `packages/config/origins.js`: `WASLA_ENV` (`development`, `preview` or
`production`) and `PUBLIC_API_ORIGIN`, `PUBLIC_APP_ORIGIN`, `PUBLIC_CONSOLE_ORIGIN`, `PUBLIC_MARKETING_ORIGIN`
(production values come from the table; a build without `WASLA_ENV`, with a missing preview origin, or with `http`
outside development fails). `PUBLIC_GOOGLE_ENABLED` (`true` or unset) shows the "Continue with Google" button; leave
it unset until Google is configured for that environment (EXT-FE-10).

`SESSION_FORWARD_SECRET` is a Worker secret of the customer app (`wrangler secret put SESSION_FORWARD_SECRET`), never
a build variable and never in the repository: the **same value** as the API's (see "The frontend tier's signing
secret" above). Without it, every `/session/*` route answers 503 `session_unavailable` and nobody can sign in - the
intended state of the previews, which have no API. Signing in on a Worker needs a staging API reachable from
Cloudflare, with `CORS_ORIGINS` listing the app's origin and the same secret on both sides.

Nothing is deployed to `iwasla.tech` yet: production Workers, custom domains, DNS records and Cloudflare Access are
FE-11's. FE-1's previews are three Workers on `*.workers.dev` (`wasla-preview-web`, `-console`, `-marketing`),
deployed only by someone signed in to the owner's Cloudflare account (`wrangler login`), from each app's
`wrangler.jsonc`, which carries no route, custom domain or binding. The previews are public, hold no secret,
and are built on Linux (`pnpm build:workers:linux -- --env preview` in `frontend/`, any machine with Docker) and
deployed from the host with `wrangler deploy` in each app's folder (frontend/README.md).

## Operations

Migrations run as an explicit step before the new application version serves traffic; schema is never mutated manually. Readiness gates traffic on dependency availability while liveness stays independent of PostgreSQL. Health, logging, and observability details are in [../ARCHITECTURE.md](../ARCHITECTURE.md).

### Migrations 0039 and 0040 rebuild indexes concurrently

Both step outside Alembic's transaction to build `CONCURRENTLY`, because both touch a table that is written on the path answering customers: `document_chunks` during ingestion, `usage_events` on every metered action. A plain `CREATE INDEX` there blocks inserts for the length of the build, which blocks replies.

`0040` drops and recreates `ix_usage_events_tenant_id_event_type_occurred_at` to add INCLUDE columns, because PostgreSQL cannot add them to an existing index. The drop comes first on purpose: holding both would need room for two copies, and the window in which neither exists costs the entitlement check a bitmap scan rather than an answer — the query still works, it is briefly the speed it was yesterday.

The same `indisvalid` check below applies to either index if a build is interrupted.

### Migration 0039 builds a vector index, and it is not instant

`ix_document_chunks_embedding_hnsw` is built `CONCURRENTLY`, so document ingestion keeps working while it runs, but the migration step itself will sit there: measured at ~14 minutes for 77,000 chunks, producing a 597MB index (roughly 8KB per chunk, which is the vectors themselves). Budget for it in the deployment window and do not kill it — a cancelled concurrent build leaves an index marked `INVALID`, which the planner ignores while it keeps occupying the disk.

To check afterwards:

```sql
SELECT indexrelid::regclass, indisvalid
FROM pg_index WHERE indexrelid = 'ix_document_chunks_embedding_hnsw'::regclass;
```

`indisvalid = false` means the build did not finish. Drop it (`DROP INDEX CONCURRENTLY ix_document_chunks_embedding_hnsw`) and re-run the migration; the migration drops by name before creating for exactly this case, so a retry rebuilds rather than adopting the remains. Retrieval is correct either way — it falls back to the exact scan — so this is a performance incident, not an outage.

Build speed depends on `maintenance_work_mem`. If the graph does not fit, PostgreSQL logs `hnsw graph no longer fits into maintenance_work_mem` and finishes on disk far more slowly. Raising it for the migration session is worthwhile on a large corpus.

**[RUNBOOK.md](RUNBOOK.md) is the operational document**: what to check first, what each symptom means, how to roll back, how to rotate each secret, and — stated explicitly — what it cannot tell you.

### Metrics

`GET /metrics` serves the Prometheus exposition described in
[OBSERVABILITY.md](OBSERVABILITY.md). **Point a scraper at the API container on
the internal network**, not at the public listener: `nginx.conf` answers 404 for
the path there, deliberately, and the API publishes no port of its own, so that
refusal plus the network is the whole of the access control (ADR-070).

There is no Alertmanager in this stack. [OBSERVABILITY.md](OBSERVABILITY.md)
gives concrete expressions for every signal that exists; wiring them into
whatever is watching this deployment is the operator's step, and until it
happens nobody is paged for anything.

### Backups

Install the shipped timer; do not write your own cron line:

```sh
sudo cp deploy/systemd/wasla-backup.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wasla-backup.timer
```

It runs `docker compose --profile backup run --rm backup` daily at 02:17, a
one-shot service like `migrate`, with `Persistent=true` so a host that was down
at 02:17 backs up when it returns rather than skipping the day.

**Choose an off-host destination before this is worth anything.**
`BACKUP_DESTINATION=none` refuses to report success, deliberately: a dump on
the same host as its database survives a dropped table and not the machine, and
the machine is what a backup is for. Put the bucket, the endpoint and the
credentials in `/etc/wasla/backup.env`, root-owned, mode 0600 — the systemd unit
reads it, and no application container ever sees it.

Two things remain the operator's:

- **Set a lifecycle policy on the bucket.** That is where off-host retention
  belongs: it outlives this host and does not require giving the uploader
  delete permission.
- **Rehearse the restore on a cadence somebody agreed to.**
  [BACKUP.md](BACKUP.md) has the drill and the commands; a restore nobody on
  *this* deployment has performed is a procedure, not a recovery capability.

Watch `wasla_backup_age_seconds` — the age of the last backup that reached its
destination, not of the newest local file. That distinction is the point: a
deployment whose dumps succeed and whose uploads have failed for a week has no
recovery point, and only the first signal notices.

Redis is deliberately not backed up, and media is not backed up at all.
[BACKUP.md](BACKUP.md) says what each of those costs.

### Worker crashes

Nothing to configure; it is worth knowing what happens. A worker that dies
holding a job leaves a leased reservation in Redis, and the `recovery` loop
reclaims it once the lease expires — within a couple of minutes, because living
workers renew (ADR-074). Recovered jobs keep their attempt history, so a job
that kills a worker every time exhausts its budget rather than looping.

**One case is deliberately not recovered.** An agent turn that had already begun
talking to Meta is dead-lettered as `uncertain_delivery` rather than requeued,
because whether the customer received the reply is unknowable and a second
answer is worse than a late one. `wasla_jobs_total{outcome="quarantined"}` is
the count, and [RUNBOOK.md](RUNBOOK.md) has the procedure — which begins with
opening the conversation.

Run the `recovery` kind somewhere. It is in `WORKER_KINDS` by default; a
deployment that narrows that variable and leaves it out has no crash recovery
at all.

## Knowledge: pgvector and the first deploy of the RAG remediation

**pgvector 0.8.0 or newer is required** (RV-03). Knowledge search sets `hnsw.iterative_scan`, which 0.7 and older do not have; on them every search fails and the agent says it has no information. `python -m scripts.db_preflight prerequisites` and `verify`, and the readiness check, refuse an older extension by name ("pgvector 0.7.4 is older than 0.8.0"). `docker-compose.yml` pins the same image digest as production.

The first deploy of migrations `0127`-`0131` runs, in order, after `alembic upgrade head`:

```bash
python -m scripts.db_preflight verify
python -m app.workers.queues backfill-normalised-content --dry-run
python -m app.workers.queues backfill-normalised-content
python -m app.workers.queues backfill-source-keys
python -m scripts.rag_triage
python -m app.workers.queues reindex-all --rate 5
python -m scripts.rag_invariants verify
```

The back-fill is a command, not a migration, so no transaction is held across `documents`; it stores each document as normalised text with its true hash, one short transaction each. A **collision** - the knowledge base already holds the normalised text - is printed as `keep <older> delete <newer>`: delete the newer document, then run the back-fill again. Nothing is merged or deleted automatically. Documents listed for **re-upload** have lines the PDF extraction may have re-ordered; stored text cannot repair them. `backfill-source-keys` keys documents by filename where the filename is unique in its knowledge base and lists the rest. `rag_triage` lists, per workspace and by count only, duplicate titles, cross-knowledge-base copies (delete one), presentation-form PDFs and workspaces whose agent cannot search their documents.

`reindex-all` re-indexes every document through the normal generation path at the given rate, in id order, printing the id to resume from with `--after`. Every document keeps serving its current version until its new generation publishes. `EMBEDDING_SCHEMA_VERSION` is not changed. Rehearsed on a database populated by the previous release (40 documents, 2 workspaces): every served document stayed served before, during and after, and every `rag_invariants` check ended at 0.

**Migrations `0132`-`0134` (RAG remediation Part 2)** add `document_chunks.search_text` and `search_tsv` (catalogue-only), the GIN index `ix_document_chunks_search_tsv` (built `CONCURRENTLY`) and `tenants.knowledge_settings` with the `knowledge_settings_updated` audit label. The `reindex-all` above rebuilds every document once, and in that one pass each chunk gains its contextual embedding (title and section) and its exact-word text. **Run it with `RAG_HYBRID_ENABLED=false`, and set it back to `true` once `rag_invariants verify` reports RR-12 = 0.** A chunk not yet rebuilt has no exact-word text, so with hybrid on it appears in one of the two fused lists while its rebuilt neighbours appear in both, and near-identical documents can briefly rank above it: in the rehearsal, 7 of 35 documents dropped out of a top-6 search for their own text at some moment of the drain with hybrid on, and none with it off (RR-17). Every document stays served either way - only the ranking moves. The retrieval switches keep their locked defaults (`RAG_HYBRID_ENABLED=true`, `RAG_NUMBER_GROUNDING=observe`, everything else off); calibrate tiers from the real-provider evaluation before enabling tiers or pre-retrieval.

Do not change `OPENAI_EMBEDDING_MODEL` in a running deployment: every document becomes unsearchable until re-indexed. The supported path is the shadow switch (`OPENAI_EMBEDDING_MODEL_NEXT`, `embedding-switch`; docs/RUNBOOK.md, "Changing the embedding model").

**Migrations `0135`-`0138` (RAG remediation Part 3)** are additive and online: `document_source` gains `csv`, `xlsx`, `docx`, `html` (enum labels cannot be dropped; the downgrade refuses while any document uses them); `document_generation_state` gains `shadow` and `workspace_embedding_spaces` is created (the downgrade refuses while a switch, a shadow or its audit rows exist); `document_chunks` gets autovacuum and statistics storage parameters (catalogue-only, `SHARE UPDATE EXCLUSIVE`); `knowledge_search_gaps` is created (the downgrade refuses while it holds rows). No back-fill. The Part 1 and Part 2 first-deploy steps above cover all three Parts: one `reindex-all` pass builds normalised text, the new chunks, contextual embeddings and lexical text; then `rag_invariants verify` must report RR-01 .. RR-14 at 0. Row-level security is not applied (ADR-185), so no new database role is needed.

**Migration `0140` (FE-5, ADR-199)** is additive and online: `contacts.name` (nullable, the name a member gives a customer), the new empty table `contact_consent_events` with its enum `consent_action`, and the audit label `contact_renamed`. No back-fill: an opt-out older than the table is shown from the consent row's own timestamp. The downgrade drops the table, the enum and the column (the names members gave and the history go with them; the consent state is untouched) and refuses while an audit row records a rename.

**Migration `0143` (ADR-204)** is online: `whatsapp_accounts` gains the onboarding columns (every existing row `onboarding_method = assisted`), `messages` gains `imported` and the edit / revoke markers - each nullable or with a constant default, so no table is rewritten - and four small partial indexes. The labels `provider_disconnected` (disabled reason, health) and `history`, `state_sync`, `revision`, `account_update` (event kind) are appended in an autocommit block. The downgrade drops the columns and indexes, leaves the labels and refuses while a row uses one.

**Migration `0142` (FE-8, ADR-202)** is online: the audit label `member_role_changed` (FEB-42), appended to `audit_action` in an autocommit block. No table is touched. The downgrade leaves the label - PostgreSQL cannot drop one - and refuses while an audit row records a role change.

**Migration `0141` (FE-7, ADR-201)** is additive and online: `users.locale` and `tenant_invitations.locale` (nullable, checked against en / ar / fr / tr) and `users.last_workspace_id` (nullable, `ON DELETE SET NULL` to `tenants`). No back-fill: every account keeps English e-mail and today's sign-in workspace until a choice is made. The downgrade drops the three columns: e-mail returns to English and a sign-in naming no workspace to the oldest active one.

**Migration `0139` (FE-4, ADR-198)** is additive and online: three nullable columns on `conversations` (`last_read_message_id`, `last_read_by_user_id` with a `SET NULL` key to `users`, `last_read_at`) - the team's shared read position. No back-fill: every existing conversation starts unread. The downgrade drops the three columns.

| Setting | Default | Notes |
| --- | --- | --- |
| `OPENAI_EMBEDDING_MODEL_NEXT` | unset | Only during an embedding-model switch, on the API and the worker alike (RGM-10); `docker-compose.prod.yml` passes it and every `RAG_*` setting to both (RGM-12) |
| `RAG_QUERY_EMBEDDING_CACHE` | `true` | Query vectors in Redis, keyed by workspace and space |
| `RAG_QUERY_EMBEDDING_CACHE_TTL_SECONDS` | `86400` | 60 .. 604800 |
| `RAG_EMBEDDING_CONCURRENCY` | `3` | Embedding batches of one document in flight, 1 .. 4 |
| `RAG_GAP_REPORT_ENABLED` | `false` | Off until the Privacy audit (#18) |
| `RAG_GAP_RETENTION_DAYS` | `30` | 1 .. 90; enforced whether or not the report is on |

New dependencies: `openpyxl` and `python-docx` (MIT), pinned in `pyproject.toml` and `requirements.lock`, used only inside the extraction child process.

### Dependency bump of 2026-11 (ADR-188): pypdf 6.21.4 and identical Arabic PDFs

The lock moved certifi 2026.10.23, dnspython 2.9.0, pyjwt 2.15.1, the
opentelemetry packages 1.45.1 / 0.66b1 and pypdf 6.21.4, closing every advisory
on it. **pypdf 6.21.4 extracts some Arabic PDFs differently** (spacing around
numbers, and price lines 6.19 dropped from some PDFs). A document's content hash
is over its extracted text, and re-indexing reuses the stored text, so **an
Arabic PDF uploaded before this deploy is not recognised as a repeat when the
identical file is uploaded again after it (RGM-22)**: under the same filename the
upload is refused with `409 document_source_exists` (replace its content
instead), under another filename it becomes a second document. Before the first
real deploy, decide how to handle the Arabic PDFs already stored - re-upload
them through the content replacement, or accept a second upload being refused -
and tell the workspaces that keep catalogues as PDFs. English and mixed PDFs of
the test corpus extract identically.
