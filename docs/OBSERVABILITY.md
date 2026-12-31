# Observability

**Status: Implemented** — structured logging, request IDs, health endpoints, a
Prometheus exposition, a scraper, alert rules, Alertmanager and a receiver
configuration.

Scope: what the platform emits, what reads it, and what wakes somebody up.

## The gap this closes

`/metrics` has served a correct Prometheus document since ADR-070, and until
recently **nothing scraped it**. That is not monitoring — it is a number in a
file. The consequence was concrete: six account-security endpoints returned 500
with a full rollback for as long as they did (AUTH-01) while
`wasla_http_requests_total{status="5xx"}` counted every one of them, because no
scraper read the counter and no rule evaluated it.

The pipeline is now complete end to end:

```
application /metrics  →  Prometheus (scrape + rules)  →  Alertmanager  →  receiver
```

Each arrow is configured in `deploy/monitoring/` and wired in
`docker-compose.prod.yml`. What is *verified* and what is not is stated at the
bottom of this document, deliberately.

## What is exposed

`GET /metrics`, in Prometheus text format. Unauthenticated, and that is
argued rather than overlooked (ADR-070): the API container publishes no port,
and `nginx.conf` refuses `/metrics` on the public listener, so a scraper reaches
it by being on the internal network — the same access control everything else
the API serves already relies on.

**Two jobs read it** (ARCH-17). `wasla-api` reads what the deployment shares —
queues, database figures, and counters aggregated in Redis — from one target,
because every replica answers with the same numbers and reading them twice would
double every `sum()`. `wasla-api-replicas` finds every API container by DNS and
keeps only what one process knows about itself: its connection pool, open
streams, requests and errors. A new per-process metric joins the list in
`prometheus.yml`; `tests/unit/test_scrape_config.py` fails until it does.

**No metric carries an identifier as a label.** `app/shared/observability/metrics.py` refuses
one, and there is a test that proves it. No tenant id, no user id, no email
address, no provider reference. The cardinality of every series here is bounded
by the number of routes, operations and outcomes, not by the number of
customers.

| Metric | Type | Labels | What it answers |
|---|---|---|---|
| `wasla_http_requests_total` | counter | `method`, `route`, `status` | Is a route failing? `route` is the FastAPI *template*, never the path. |
| `wasla_http_request_duration_seconds` | histogram | `method`, `route` | Is it slow? |
| `wasla_unhandled_errors_total` | counter | — | Did something raise that nobody expected? |
| `wasla_auth_security_events_total` | counter | `event`, `outcome`, `reason` | Login, refresh, token and verification outcomes. |
| `wasla_lifecycle_operations_total` | counter | `operation`, `outcome` | Account and workspace lifecycle: creation, deletion, transfer, suspension, purge, re-authentication, billing wind-down. |
| `wasla_orphaned_workspaces` | gauge | — | **A state invariant, counted at scrape time**: active workspaces with no active owner. Should always be zero. |
| `wasla_db_pool_*` | gauge | `process_role` | Connection pool depth. |
| `wasla_jobs_total`, `wasla_job_failures_total` | counter | `queue`, `outcome` / `category` | Worker throughput and failures. |
| `wasla_provider_requests_total` | counter | `provider`, `operation`, `outcome` | External calls, one final outcome per call. OpenAI calls are labelled `respond_agent`, `respond_sentiment` or `respond_vision`, so the classifier that runs on every message is never mistaken for the agent. |
| `wasla_provider_attempts_total` | counter | `provider`, `operation`, `outcome` | Every attempt, retries included. A call that succeeded on its third try is one success above and two `rate_limited` attempts here — throttling the retry absorbed is visible only in this series. |
| `wasla_agent_turn_outcomes_total` | counter | `outcome` | How agent turns ended: `replied`, `handed_off`, `escalated`, `empty_response`, `nothing_to_answer`, `quota_blocked`, `channel_not_in_plan`, or `suppressed_human` / `_agent` / `_workspace` / `_closed` / `_channel`. Twelve fixed values. |
| `wasla_ai_turn_charge_total` | counter | `outcome` | The AI allowance (ADR-131): `held` at engagement, then `charged` or `released` when the turn settles, `hold_expired` by the billing sweep, `late_charge` for a settle after that sweep. |
| `wasla_follow_up_sequence_steps_total` | counter | `outcome`, `reason` | Automatic follow-up steps (ADR-151): `sent`; `skipped` with the closed skip reason (the AI's own, `guardrail`, `window_closed`, `ai_unavailable`, `allowance_exhausted`, a stop rule); `cancelled` with the cancel reason (`customer_replied`, `human_took_over`, `settings_changed`, ...); `not_scheduled` / `window_closing` for a step the window left no room for. |
| `wasla_follow_up_defers_total` | counter | `reason` | A due follow-up that waited instead of being sent: `portfolio_limit` (a template follow-up at 100 % of Meta's limit, FLIM-01) or `quiet_hours` (a template follow-up inside the workspace's quiet hours, FQH-01). Never a failure. |
| `wasla_follow_up_ai_failures_total` | counter | - | A step's model call that failed or answered outside the shape (FUS-04); the one retry counts again. |
| `wasla_template_header_uploads_total` | counter | `origin` | A template header file uploaded to Meta (ADR-154): `campaign` (once per file, connection and campaign, under the lease), `manual` (a person's template from the inbox) or `follow_up` (a follow-up template), the latter two once per file and connection while the id is fresh. |
| `wasla_events_published_total` | counter | `type` | Realtime hints published to a workspace's Redis stream after their commit (ADR-155): `message.created`, `message.status`, `conversation.updated`, `follow_up.updated`, `campaign.changed`. |
| `wasla_events_publish_failed_total` | counter | - | Hints that could not be written to Redis. The write that caused them committed anyway; clients converge through `resync` and the incremental reads. |
| `wasla_events_stream_closed_total` | counter | `reason` | Open event streams the server closed: `token_changed`, `membership_revoked`, `workspace_switched`, `workspace_unavailable`, `server_restart`. `server_restart` rises by the number of open inboxes on every deploy or restart of an API process (ADR-157); a restart that adds none while inboxes were open is a process not started by the entrypoint (its start-up line `events.shutdown_hook active=false`). |
| `wasla_events_streams_open` | gauge | - | Event streams open on **this API process** now (in-process, like the HTTP gauges; sum across instances for the deployment). One process carried 200 with p95 delivery 0.27 s (`test_events_capacity.py`). |
| `wasla_ai_turn_holds_open` | gauge | — | Turns holding a unit of their workspace's allowance right now - generating. |
| `wasla_ai_turn_holds_past_ttl` | gauge | — | **A state invariant**: holds older than `AI_TURN_HOLD_TTL_SECONDS` the sweep has not released. Should be zero. |
| `wasla_entitlement_refusals_total` | counter | `key`, `reason` | What the entitlements refused: `channel_connections`/`capacity_exceeded`, `allowed_channel_types`/`type_not_allowed` (the capacity guard, pre-check and authoritative check each counted), `period_ai_turns`/`quota_exhausted`. |
| `wasla_channel_capacity_reductions_total` | counter | `cause`, `resolution` | Capacity reductions `opened` and resolved - `resolved_by_owner`, `resolved_automatically`, `no_longer_needed` - by cause: `downgrade`, `topup_expired`, `topup_withdrawn`, `grant_expired`, `migration`, `grant_withdrawn` (staff withdrew a platform grant, ADR-132). |
| `wasla_channel_capacity_reduction_disables_total` | counter | `actor` | Connections a reduction disabled, `owner` or `system`. Never a release or a delete. |
| `wasla_platform_grant_withdrawals_total` | counter | `key` | Platform grants staff withdrew before they ended (ADR-132), by the key each raised - one of the seven top-up keys, anything else `other`. A capacity it leaves short appears as a `grant_withdrawn` reduction, never as a disable of its own. No alert: every withdrawal is a deliberate, audited staff act. |
| `wasla_channel_capacity_reductions_open` | gauge | — | Workspaces in a grace now. |
| `wasla_channel_capacity_over_limit_workspaces` | gauge | — | Workspaces holding more connections than their capacity in force - a grace running, a subscription not served, or an expiry the sweep has not reached. Recomputed set-wise in SQL at scrape time (`ChannelCapacityCensus`), never per workspace. |
| `wasla_agent_tool_executions_total` | counter | `tool`, `outcome` | Agent tool calls by tool and by how they ended: `succeeded`, `rejected`, `denied`, `failed`, `duplicate`, `ambiguous`. `tool` is a name from the deployment's registry; a name the model invented counts as `unknown`, so the label domain cannot be extended by a stranger's message (TOOL-11). |
| `wasla_agent_tool_execution_duration_seconds` | histogram | `tool` | How long one tool call took, refusals included. The outcome split is the counter above. |
| `wasla_agent_turns_engaged_unfinished` | gauge | — | **A state invariant**: agent turns engaged longer than any healthy turn takes (15 minutes) and never finished. Those customers were not answered and nothing retries them. Should be zero. |
| `wasla_oldest_engaged_agent_turn_age_seconds` | gauge | — | How long the oldest of those has been stranded. |
| `wasla_queue_*` | gauge | `queue` | Pending, in-flight, delayed, dead-lettered, expired reservations, and the age of the oldest waiting job. |
| `wasla_provider_circuit_opened_total` | counter | `provider` | Times calls to `openai`, `openai_embeddings` or `whatsapp` were stopped for 30 seconds because it was not answering (ARCH-15). |
| `wasla_agent_turns_unclaimed` | gauge | — | **A state invariant**: customer messages owed an agent turn that no worker took up within the recovery horizon (ARCH-02). Above zero for 15 minutes: `AgentTurnsUnclaimed`. |
| `wasla_agent_turns_unclaimed_oldest_age_seconds` | gauge | — | How long the oldest of those customers has been waiting. |
| `wasla_agent_turn_recovery_total` | counter | `outcome` | What the lost-job sweep did: `republished`, `handed_over` (too old for the AI) or `publish_failed`. |
| `wasla_unprocessed_inbound_events` | gauge | — | **A state invariant**: inbound stored whose agent or media handoff never reached a queue. Should be zero. |
| `wasla_unprocessed_inbound_oldest_age_seconds` | gauge | — | Whether that backlog is being drained or is stuck. |
| `wasla_unprocessed_inbound_events_by_channel` | gauge | `channel` | The same backlog split by channel, so one channel's outage is not hidden in another's traffic. |
| `wasla_inbound_entries_refused_total` | counter | `channel`, `reason` | Webhook entries an adapter could not turn into an event (OMNI-021): `foreign_object`, `unsupported_field`, `missing_sender`, `identifier_too_long`, `missing_event_id`, `missing_status`, `missing_connection`, `malformed`. A delivery that became nothing is no longer a silent success. |
| `wasla_inbound_events_total` | counter | `channel`, `outcome` | What ingestion made of accepted events: `stored`, `duplicate`, `echo`, `external_echo`, `collision`, `unknown_connection`, `inactive_connection`, `unowned`, `rejected`, `identity_conflict`. A collision is kept as failed evidence, never discarded (ADR-120). |
| `wasla_status_resolution_duration_seconds` | histogram | `channel` | How long resolving a delivery status to its message took - three per WhatsApp message. An index seek is about a millisecond; the sequential scan OMNI-029 removed was tens (OMNI-029). |
| `wasla_provider_errors_total` | counter | `provider`, `class` | Refused provider requests by what they tell a sender: `throttled`, `credential`, `connection`, `per_message`, classified by Meta's code first (ADR-130). |
| `wasla_opt_outs_total` | counter | `via` | Marketing opt-outs by the evidence they arrived by: `message` (a typed stop word), `reply_action` (a tapped button), `provider_preference` (`user_preferences`), `provider_refusal` (`131050`), `replay` (the recovery command), `team`. |
| `wasla_http_body_too_large_total` | counter | `route_group` | Request bodies refused for size before any route read them, `webhook` or `api` - never a path (OMNI-034). |
| `wasla_channel_state` | gauge | `channel`, `state` | 1 for each channel's current state: `operational`, `paused` or `unavailable` (ADR-126). |
| `wasla_channel_connections` | gauge | `channel`, `status`, `health` | Connections by channel, lifecycle and what the provider last said: `ok`, `auth_failed`, `permission_missing`, `rate_limited` (ADR-130). Closed labels only: never a connection id, page id or number. |
| `wasla_unresolved_outbound_messages` | gauge | — | **A state invariant**: sends Meta may have delivered, whose outcome is unknown. |
| `wasla_oldest_unresolved_outbound_age_seconds` | gauge | — | Whether the oldest is a send in flight or one that broke an hour ago. |
| `wasla_media_outcomes_total` | counter | `outcome` | How inbound attachments ended: `ready` or one of the media reason tokens (closed vocabulary, MEDIA-15). Decisions and failures are both here; the alert reads only the failure subset. |
| `wasla_media_recovery_total` | counter | `outcome` | What the media recovery sweep did: `requeued`, `abandoned`, `release_failed` (an owed agent turn the queue refused - still owed, retried), `release_recovered` (an owed turn republished after nobody took it up). |
| `wasla_media_release_owed` | gauge | — | **A state invariant**: agent turns a media release owed that no agent worker took up within the release horizon, so the conversation's reply is held. Should be zero. |
| `wasla_media_release_owed_oldest_age_seconds` | gauge | — | How long ago the oldest of those was released. Measured from the release, so republishing into a refusing Redis does not reset it. |
| `wasla_media_stranded` | gauge | — | **A state invariant**: attachments unresolved past the longest a live attempt or queued job can take, so their conversation's reply is held. Should be zero. |
| `wasla_media_stranded_oldest_age_seconds` | gauge | — | How long the oldest of those has gone without an attempt. |
| `wasla_media_purge_deletes_owed` | gauge | — | **A state invariant**: object deletes a workspace purge recorded that the store has not confirmed. Zero once every purged workspace's files are gone. |
| `wasla_media_purge_deletes_oldest_age_seconds` | gauge | — | Whether the owed deletes are a key in its in-flight grace or a store refusing. |
| `wasla_media_purge_objects_total` | counter | `outcome` | Purge object deletes, `deleted` or `failed`. |

**`hold_expired` is the deployment's, not a workspace's.** The billing sweep that expires dead holds is global: one pass releases every expired hold of every workspace and adds that many to `wasla_ai_turn_charge_total{outcome="hold_expired"}`. Read its rate as "dead workers across the platform"; which workspaces they were in is the runbook's query on `charge_release_reason = 'hold_expired'`. A test that asserts on it measures the increment its own sweep caused - the holds that pass released, read from the database - never the process total (ADR-133, KD-05).

`wasla_orphaned_workspaces` is worth singling out, and the two messaging
gauges beside it are the same shape. Every other metric here counts an *event* —
a path somebody instrumented was taken. These run a query and count a *state*,
so they notice an invariant violation however it was produced, including by a
defect nobody anticipated and including by somebody's SQL. That is the
difference between "the code we wrote reported a problem" and "the world has a
problem".

The two messaging gauges share their cutoff with the code that acts on them:
`wasla_unprocessed_inbound_events` uses `InboundRecoveryWorker`'s own grace
period, imported rather than restated, so an operator alerting on a backlog and
a sweeper draining one are looking at the same set of events.

## Alert rules

`deploy/monitoring/alerts.yml`, in three groups.

| Alert | Fires when | Severity |
|---|---|---|
| `LifecycleEndpointErrors` | Any lifecycle or account-security route returns 5xx for 10m | critical |
| `OrphanedWorkspace` | `wasla_orphaned_workspaces > 0` for 15m | critical |
| `LifecycleOperationFailureRate` | >50% of lifecycle operations failing for 15m | warning |
| `WorkspaceBillingWindDownFailing` | Subscription cancellation fails during deletion | critical |
| `WorkspacePurgeFailing` | The retention sweep errors for 2h | warning |
| `ReauthenticationFailureSpike` | Google re-auth proofs repeatedly refused | warning |
| `ApplicationUnhandledErrors` | Unhandled exceptions above a low rate | warning |
| `ScrapeTargetDown` | Prometheus cannot reach the API for 5m | critical |

### Messaging

Added after an audit found that *nothing in this file concerned WhatsApp* —
although every metric below already existed and was already scraped. The
asymmetry with the email webhook, which did have an alert, is what marked it as
an oversight rather than a decision.

| Alert | Fires when | Severity |
|---|---|---|
| `WhatsAppInboundStopped` | No inbound webhook for 30m, on a deployment that had traffic today | critical |
| `WhatsAppWebhookSignatureFailures` | Sustained signature refusals | critical |
| `WhatsAppSendFailureRate` | >20% of sends failing for 15m | warning |
| `WhatsAppRateLimited` | Sustained 429s from Meta | warning |
| `UnprocessedInboundBacklog` | Stored inbound still owing work for 15m | critical |
| `UnresolvedOutboundSends` | A send unconfirmed for over an hour | warning |
| `InboundEntriesRefused` | An adapter refusing entries that may be customer messages (anything but `unsupported_field` and `foreign_object`) for 15m | warning |
| `InboundForeignPayloads` | A channel's webhook receiving another Meta product's payloads for 15m | warning |
| `ChannelConnectionCredentialRefused` | An active connection whose last send was refused as unauthorised, for 15m | warning |
| `ChannelInboundStopped` | No events on a channel for 30m, on a deployment where that channel had traffic today - every channel, from ingestion's own count | critical |
| `WebhookBodyTooLarge` | Any webhook delivery refused for size in 15m - Meta retries it unchanged, so it is lost | critical |
| `ChannelConnectionUnusable` | An active connection reading `permission_missing` or `rate_limited` for 30m | warning |
| `ChannelPausedForADay` | A channel held paused by `PAUSED_CHANNELS` for 24h | warning |
| `QueueJobsStuck` | The oldest unclaimed job is over 15m old | warning |
| `DeadLetterGrowth` | Jobs are being dead-lettered | warning |

**`WhatsAppInboundStopped` is the one with no other symptom.** If Meta disables
the subscription, everything looks healthy from inside: no errors, no queue
depth, no failed jobs, just an inbox that quietly stops filling. It is guarded
on the deployment having received traffic in the last 24 hours, which is the
honest version of "during business hours" for a product that does not know its
customers' hours — a new or dormant deployment does not page on an empty night.

`UnresolvedOutboundSends` fires on the *age* of the oldest unresolved send
rather than on existence, because a handful of rows seconds old is every send
currently in flight. What it is reporting is deliberately never fixed
automatically: see the runbook, and [ADR-093](../DECISIONS.md) for why a retry
is the one action that cannot be taken back.

**`ScrapeTargetDown` is what makes every other rule mean anything.** Without it,
"no alerts firing" and "nothing being scraped" look identical from the outside —
which is precisely the state this whole document exists to get out of. It also
inhibits the rest: when the scraper cannot reach the application, every other
rule is evaluating absent data, and suppressing them keeps the one actionable
alert from being buried under the alerts it caused.

### AI

Added by the AI remediation (AI-09). A *hard* provider outage was already
visible — agent jobs dead-letter after engaging and `DeadLetterGrowth` fires —
but a *degraded* one was not: throttling the retry absorbed, a classifier
failing on every message, turns stranded engaged, and a provider that began
answering with nothing all left every rule green.

| Alert | Fires when | Severity |
|---|---|---|
| `OpenAIRequestFailureRate` | >20% of OpenAI calls fail after their retries for 15m | warning |
| `OpenAIRateLimited` | Sustained 429 *attempts*, including ones a retry absorbed | warning |
| `OpenAIUnavailable` | Sustained transport failures or 5xx attempts for 10m | critical |
| `AgentTurnsUnclaimed` | Customer messages owed a turn and not taken up for 15 minutes past the horizon | critical |
| `AgentJobsLost` | The sweep had to run a lost job again or hand its conversation over | warning |
| `AgentTurnsStranded` | An agent turn engaged over 15 minutes ago never finished | warning |
| `AgentEmptyResponses` | The provider keeps answering turns with no words, for 30m | warning |

`OpenAIRateLimited` and `OpenAIUnavailable` read `wasla_provider_attempts_total`
rather than the per-call counter on purpose: a call that is throttled twice and
then succeeds is a customer waiting longer for a reply, and on the per-call
counter it is indistinguishable from an instant success.

`AgentTurnsStranded` is a state invariant like `OrphanedWorkspace`: counted at
scrape time from `agent_turns`, so it fires however the turn was stranded — an
outage past the retries, an exception after the provider was called, a worker
killed mid-turn. Those turns are never retried automatically, because the
customer may already have a reply; the runbook says how to find them.

A quota-blocked turn has no alert of its own. It is a commercial condition
rather than an operational one, and the conversation has already been handed to
a person; `wasla_agent_turn_outcomes_total{outcome="quota_blocked"}` is there
for a dashboard.

### Entitlements

Added with ADR-131. A hold that is never released keeps an allowance spoken for
by nobody; a burst of automatic disables means owners were not choosing; and a
charge arriving after its hold was swept means the TTL is shorter than turns
take.

| Alert | Fires when | Severity |
|---|---|---|
| `AITurnHoldsStuck` | `wasla_ai_turn_holds_past_ttl > 0` for 15m - holds past their TTL are not being released | warning |
| `ChannelCapacityAutoDisableSpike` | More than 20 connections disabled by the automatic fallback in an hour | warning |
| `AITurnLateChargeSpike` | More than 5 late charges in an hour | warning |

Each was proved with `promtool test rules` to fire, clear, and stay silent on
ordinary traffic. A refused connection or an exhausted allowance has no alert:
both are commercial conditions answered to the customer, counted in
`wasla_entitlement_refusals_total` for a dashboard.

### Campaigns

Added with ADR-134/135/139 (CMP-01, CMP-02, CMP-07, CMP-20, CMP-23). Counters
`wasla_campaign_sends_total{outcome}` (sent, skipped, failed, abandoned,
deferred), `wasla_campaign_stops_total{reason}` (the `CampaignStopReason`
vocabulary), `wasla_campaign_events_total{event}` (lease_taken_over,
lease_lost, recipient_owned_elsewhere; and header_media_uploaded,
header_media_refreshed, header_media_reupload_on_send for a campaign's header
file, ADR-144) and
`wasla_template_status_updates_total{source}` (send_writeback, status_webhook,
template_webhook); opt-outs gain `via="provider_status"`. Gauges
`wasla_campaigns_stuck` and `wasla_campaigns_stuck_oldest_age_seconds` are read
at scrape time. No label names a workspace, campaign, connection or person.

The campaigns page stage (ADR-145..ADR-150) adds `wasla_campaign_waits_total{reason}`
(`quiet_hours`, `daily_limit`, `contact_cap`, `limit_unknown` - once per transition
into a wait, never per sweep), `wasla_campaign_messaging_limit_unknown_total`
(Meta answered a limit outside the known tiers; treated as 250),
`wasla_messaging_limit_alerts_total{alert_type}` (Meta's `account_alerts`), the
`wasla_campaign_events_total` events `duplicated`, `test_sent`, `exported` and
`plan_spread` (a schedule Meta's limit spreads over days), the stop reason
`meta_quality_review`, and the scrape-time gauge
`wasla_portfolio_limit_utilisation{bucket}` - how many business portfolios' last
24 hours used `<50`, `50-80`, `80-100` or `>=100` per cent of Meta's whole limit,
every source counted. The gauge counts portfolios per bucket; it never names one.

| Alert | Fires when | Severity |
|---|---|---|
| `CampaignsStuck` | `wasla_campaigns_stuck > 0` for 15m - campaigns due and no worker sending | warning |
| `CampaignRecipientOwnedElsewhere` | Any recipient refused by the per-recipient claim in an hour - two workers overlapped | warning |
| `CampaignsPausedProviderUnreachable` | A campaign paused `provider_unreachable` in the last hour | warning |
| `CampaignsPausedRepeatedBatchFailure` | A campaign paused `repeated_batch_failure` in the last hour | warning |
| `CampaignHeaderMediaRefused` | A campaign failed `header_media_refused` in the last hour - Meta refused its header file (ADR-144) | warning |
| `PortfolioLimitReached` | `wasla_portfolio_limit_utilisation{bucket=">=100"} > 0` for 5m - a portfolio reached Meta's whole limit (ADR-146); template follow-ups wait and manual templates are refused 409 from here (ADR-152) | warning |
| `CampaignMetaQualityReview` | A campaign paused `meta_quality_review` in the last hour - Meta dropped a held message (135000) | warning |
| `MessagingLimitUnknown` | Any limit Meta answered outside the known tiers in the last hour - treated as 250 | warning |

Each was proved with `promtool test rules` to fire, clear, and stay silent on
ordinary traffic (an admin's pause, a lease takeover alone).

### Follow-ups and the inbox event stream

Added by FOLLOW_UPS_HEADER_MEDIA_REALTIME_IMPLEMENTATION.md (ADR-151, ADR-155).
Both fail quietly by design - a step whose model fails is skipped, an inbox whose
stream fails polls - so these are warnings that say what is not happening.

| Alert | Fires when | Severity |
|---|---|---|
| `FollowUpAiFailing` | `rate(wasla_follow_up_ai_failures_total[5m]) > 0.2` for 10m - steps are being skipped `ai_unavailable` (FUS-04) | warning |
| `EventsPublishFailing` | Any `wasla_events_publish_failed_total` increase for 5m - inboxes fall back to polling (RT-03) | warning |
| `EventsStreamsNearLimit` | `max(wasla_events_streams_open) > 160` for 10m - one API process past 80 % of the 200 streams it was measured to serve (RT-06). Per process, because capacity is per process; the per-workspace limit is a 429, not an alert | warning |

Each was proved with `promtool test rules` to fire, clear, and stay silent on
ordinary traffic (an occasional model failure, steady publishing, streams
spread over two processes).

### Media

Added by the media remediation (MEDIA-15). A stranded attachment was visible
only as generic `DeadLetterGrowth`, a failing purge delete only as a warning
line, and transcription was the one paid provider call counted nowhere.

| Alert | Fires when | Severity |
|---|---|---|
| `MediaStranded` | An attachment has stayed stranded past the recovery sweep for 15m | critical |
| `MediaReleaseOwed` | A turn owed after a conversation's attachments settled has gone untaken for 15m | critical |
| `MediaProcessingFailureSpike` | >25% of attachments end `FAILED` over 30m, and at least five did | warning |
| `MediaPurgeDeletesFailing` | A purged workspace's object delete has been owed for six hours | warning |
| `TranscriptionFailureRate` | >50% of transcriptions fail after their retries, at least three | warning |
| `MediaUploadQuarantined` | Reconciliation holds an object that is not what Wasla wrote | critical |

`MediaProcessingFailureSpike` excludes decisions - an oversized, unsupported or
unreadable file, a suspended workspace - so a customer sending an unsupported
file never pages anybody; the promtool tests prove it silent on exactly that.
Alert *delivery* for these rules is deployment verification (DV-7).

**Every rule is tested twice** — once under its threshold and once over it.
A rule only ever shown firing has not been shown to discriminate, and a
threshold nobody tested from below is a threshold that pages on ordinary
traffic. `promtool test rules deploy/monitoring/tests/alerts_test.yml` runs
them, and CI runs it.

Every `for:` duration is deliberately non-zero. A single 5xx during a deploy is
not an incident, and a rule that pages on one teaches people to ignore the
pager, which is worse than having no rule.

## Receiver

`deploy/monitoring/alertmanager.yml`. Two receivers split by what somebody
should do: `critical` (look now, repeat hourly) and `warning` (investigate
during the day, repeat every four hours).

**The Slack webhook is read from a file, not an environment variable.** An
earlier draft used `${ALERTMANAGER_SLACK_WEBHOOK_URL}` and would have shipped a
container that refused to start — Alertmanager does not expand environment
variables in its configuration, and `amtool check-config` rejects it with
`unsupported scheme ""`. A file is the better answer anyway: an environment
variable is visible in `docker inspect` and in `/proc/<pid>/environ` to anything
that can read the process.

```
ALERTMANAGER_SLACK_WEBHOOK_FILE=/run/secrets/wasla_slack_webhook
```

A Slack webhook URL **is a credential** — anybody holding it can post to the
channel — so it is handled as one and never committed.

**A deployment with no receiver configured still works.** The default is a
committed *empty* placeholder, because Docker Compose refuses to start a stack
whose secret file is missing. Alertmanager starts, Prometheus scrapes, every
rule evaluates, and firing alerts are visible in Alertmanager's own UI and API;
only the final delivery fails, and it says so in its own logs. That ordering is
deliberate: an operator who has not yet chosen a chat tool gets working
monitoring rather than a container that will not boot.

## Reaching the dashboards

Neither Prometheus nor Alertmanager publishes a port. A published Prometheus is
an unauthenticated read of the deployment's operational shape; a published
Alertmanager is an unauthenticated way to *silence* alerts. Reach them by
tunnelling:

```bash
ssh -L 9090:localhost:9090 -L 9093:localhost:9093 <host>
docker compose -f docker-compose.prod.yml exec prometheus \
  wget -qO- http://localhost:9090/-/healthy
```

## What has actually been verified

Stated exactly, because "alerting is configured" and "somebody finds out" are
different claims and this repository has been burned by the difference.

**Verified:**

- `promtool check config` — the Prometheus configuration parses and its rule
  file loads (8 rules).
- `promtool test rules` — every rule was driven against synthetic series:
  `LifecycleEndpointErrors`, `OrphanedWorkspace` and `ScrapeTargetDown` each
  stay inactive before their `for:` duration, **enter firing state** once it
  passes, and **clear** when the condition stops.
- `amtool check-config` — the Alertmanager configuration is valid: 2 receivers,
  1 inhibit rule.
- **A real scrape.** A Prometheus container was run against the real application
  container on a shared network; the target reported `health: up`, all 8 rules
  loaded into the running server, and `up{job="wasla-api"}` returned `1`.
- `docker compose config` — the production stack including both services
  resolves.

All five run in CI (`monitoring` job, plus the existing suites).

**Not verified: delivery to a real receiver.** No Slack webhook credential was
available, and none was used. The configuration is valid and the routing is
declared; whether a message arrives in a particular workspace's channel has not
been demonstrated. An operator should confirm it once, with:

```bash
docker compose -f docker-compose.prod.yml exec alertmanager \
  amtool --alertmanager.url=http://localhost:9093 alert add \
  alertname=DeliveryTest severity=critical component=lifecycle
```

and then resolve it. Until somebody does that, treat delivery as unproven.

## Logging

Structured JSON, one object per line, with `request_id` on every line a request
produced. Never contains passwords, tokens, reset codes, OAuth state or customer
message content — `docs/SECURITY.md` states the rule and there are tests for it.

Lifecycle operations log at `info`, except two that log at `warning` because
they need somebody to do something afterwards:
`account.deleted_orphaned_workspaces` (a workspace was left ownerless by a
platform deletion) and `workspace.ownership_repaired` (staff reached into a
customer's roster).

## Health

| Endpoint | Asserts |
|---|---|
| `GET /health/live` | The process is running. Depends on nothing. |
| `GET /health/ready` | PostgreSQL and Redis are reachable. |
| `GET /health` | Both, with detail. |

Liveness deliberately does not touch PostgreSQL: a database blip must not cause
an orchestrator to restart every application container.

## Errors in the browser

A page that fails, and an error or rejection nothing caught, is posted to the
app's own `POST /client-errors` and becomes one line in that Worker's logs:
`{"event":"frontend.client_error","app":"web",…}`. It carries the error's class,
the page's shape (ids replaced, no query), the API's code and request id, Next's
digest and positions in our own scripts — never the message, the person or the
workspace. One report per distinct error and five per page load. Read them with
`wrangler tail` or in the Workers dashboard, filtered on the event name. Nothing
alerts on them yet, and web vitals are not collected.

## What is still absent

- **No Grafana.** The metrics are dimensioned for it and no dashboards are
  shipped. Alerting was the gap worth closing first: a dashboard tells somebody
  who is already looking, and an alert tells somebody who is not.
- **No tracing backend.** OpenTelemetry is wired (ADR-083) and exports to an
  OTLP endpoint when one is configured; no collector is part of this stack.
- **No log aggregation.** Logs are JSON on stdout, which is what a collector
  wants, and nothing collects them here.

## Knowledge retrieval and the document lifecycle (RAG remediation Part 1)

None of these carries a workspace or any text as a label (G7).

| Metric | Type | What it says |
| --- | --- | --- |
| `wasla_rag_best_distance{model}` | histogram | The cosine distance of the best candidate each search saw - what calibrating the 0.75 threshold needs (RV-26). |
| `wasla_rag_passages_dropped_total{reason}` | counter | Candidates dropped by the distance `threshold`, as a `duplicate` (exact, or a near repeat adding no number), by the per-document cap (`document_cap`), by the passage `margin` (inert until calibrated), or because they did not fit the token `budget`. `scope` and `validity` are applied in SQL and never counted as candidates. |
| `wasla_rag_context_characters` | histogram | Characters of context a search returned to the model. Kept beside the token histogram so existing dashboards do not go blank. |
| `wasla_rag_context_tokens` | histogram | Estimated tokens of context a search returned to the model - the unit the budget is counted in (RQ-12; ceiling 3,300). |
| `wasla_rag_retrieval_candidates_total{channel}` | counter | Candidates each retrieval channel returned: `vector`, `lexical` (RQ-15). |
| `wasla_rag_search_seconds{channel}` | histogram | Database time of each retrieval channel's queries in one search. |
| `wasla_rag_confidence_tier_total{tier}` | counter | Searches by confidence tier (`strong`, `partial`, `none`); counted only while tiers are enabled and calibrated. |
| `wasla_rag_rerank_total{outcome}` | counter | Re-rank attempts: `ok`, `timeout`, `error`, `disabled` (one `disabled` per search while it is off). |
| `wasla_rag_number_grounding_total{outcome}` | counter | Prices and percentages in agent replies: `grounded`, `ungrounded`, `corrected`, `handed_off` (RQ-19). |
| `wasla_rag_preretrieval_total{outcome}` | counter | Pre-retrieval decisions: `injected`, `weak`, `skipped`, `refused` (RQ-20). |
| `wasla_ai_stage_seconds{stage}` | histogram | Time per stage of a turn: `sentiment`, `round`, `embedding`, `sql`. |
| `wasla_ai_cached_input_tokens_total` | counter | Input tokens the provider served from its prompt cache. Cached and reasoning tokens are also recorded on the usage rows. |
| `wasla_knowledge_extraction_warnings_total{code}` | counter | Lines a PDF extraction may have re-ordered (`digits_glued_to_arabic`, `arabic_indic_leading_zero`). |
| `wasla_knowledge_replacements_total{outcome}` | counter | Replacements `published`, `failed`, `cancelled` (an older attempt ended) or `metadata_only`. |
| `wasla_knowledge_duplicate_documents` | gauge | Ready documents whose exact text another ready document of the same workspace holds. |
| `wasla_knowledge_unreachable_workspaces` | gauge | Workspaces with ready documents and no answering agent able to search them. |
| `wasla_knowledge_ingested_total{source}` | counter | Document generations published, by format (Part 3). |
| `wasla_knowledge_format_refusals_total{source,reason}` | counter | Uploads refused by format and reason (limit, mismatch). |
| `wasla_knowledge_time_to_ready_seconds` | histogram | Submission to ready, per document. |
| `wasla_documents_stale_embedding` | gauge | Active generations in a space their workspace is not queried in (the gauge the prompt calls stale embeddings; RR-09). |
| `wasla_rag_space_coverage_ratio` | gauge | Across workspaces mid-switch, ready documents with a shadow over ready documents; 1 when no switch is under way. |
| `wasla_rag_shadow_generations{state}` | gauge | Shadow generations by state: `pending`, `processing`, `shadow`, `failed`. |
| `wasla_knowledge_bidi_warning_documents` | gauge | Ready documents whose PDF extraction flagged possibly re-ordered lines. |
| `wasla_rag_query_embedding_cache_total{outcome}` | counter | Query-embedding cache lookups: `hit`, `miss`, `error`. |
| `wasla_knowledge_gap_searches_total` | counter | Searches recorded in the gap report; 0 while it is off. |

Alerts: `KnowledgeUnreachable` (info, the gauge above 0 for an hour), `KnowledgeDuplicateDocuments` (info, for six hours), `KnowledgeReplacementsFailing` (warning, more than half of finished replacements failing for 30 minutes). Part 3 adds `KnowledgeStaleEmbeddings` (warning, stale generations for 30 minutes), `EmbeddingSwitchStalled` (info, coverage below 1 and unchanged for six hours), `EmbeddingSwitchShadowsFailed` (info, failed shadows for an hour), `QueryEmbeddingCacheErrors` (warning, over a fifth of lookups failing for 15 minutes) and `KnowledgeBidiWarnings` (info, for a day). Each has a promtool test in `deploy/monitoring/tests/alerts_test.yml`.
