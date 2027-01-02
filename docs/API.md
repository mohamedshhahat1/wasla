# API

**Status: Implemented** — health, authentication, invitations, WhatsApp accounts, the WhatsApp webhook, conversations, media, the knowledge base, leads, follow-ups, templates, campaigns, usage, analytics, billing and the platform surface. What is absent is absent on purpose and is listed where it would otherwise appear.

Scope: API conventions and the endpoint catalogue. The interactive schema is served by FastAPI's OpenAPI docs.

The production shape - `DOCS_ENABLED=false` - serves **274 operations**, of which
19 are unauthenticated and each is listed with what bounds it in
[AUTHORIZATION.md](AUTHORIZATION.md). Both numbers are asserted rather than
maintained: `tests/integration/test_documentation_claims.py` walks the resolved
dependency graph and compares it with the figure above, and
`tests/integration/test_route_authorization.py` pins the second. The walk is
worth one warning to anybody repeating it - FastAPI nests included routers
behind `original_router`, so a flat search for `APIRoute` finds *zero* and every
conclusion drawn from it is vacuously true.

## Conventions

- Versioned base path `/api/v1`; REST resource naming.
- Request and response bodies are Pydantic schemas. Request schemas reject unknown fields rather than ignoring them.
- Domain exceptions map to stable status codes through one exception handler, so every failure returns the same envelope. Stack traces are never returned.
- The workspace a request acts on comes from the signed access token, never from a path, query or body field. There is no request field a caller could forge to reach another workspace's data.
- A resource belonging to another workspace answers `404`, not `403`: a permission error would confirm the resource exists.
- Collections take a `limit` bound (default 50, maximum 100). Conversations and messages are paged by cursor: the response is `{ "items": [...], "next_cursor": "..." }`, and passing that value back as `?cursor=` returns the rows that follow. A null `next_cursor` means the collection is exhausted — stop on that rather than on a short page. Cursors are opaque and should not be constructed by hand; a malformed one answers `422`. Other collections still return bare arrays.

## Error envelope

| Status | Raised by | Meaning |
| --- | --- | --- |
| 401 | `AuthenticationError` | Missing, malformed or no-longer-valid credentials |
| 403 | `PermissionDeniedError` | Authenticated, but not permitted in this workspace. Codes a client tells apart (ADR-194): `workspace_suspended` - the workspace is suspended ("This workspace is not available."; switching or logging into it answers "This workspace is suspended." with the same code - FEB-06, ADR-196); `membership_revoked` - the caller's membership in this workspace was withdrawn (also what a refresh **into** that workspace answers, with the refresh token left unspent - FEB-34, ADR-199; a workspace since deleted, one the caller never belonged to and an unknown slug keep the 404); `email_verification_required`; otherwise `permission_denied`. Somebody who never belonged to the workspace gets the 404 below, never one of these |
| 402 | `PlanLimitExceededError` (`plan_limit_exceeded`), `PaymentRequiredError` (`payment_required`) | The plan does not stretch that far; the plan asked for is not paid for |
| 404 | `NotFoundError`, `TenantIsolationError` | Absent, or outside the caller's workspace. `knowledge_gap_report_disabled` - `GET /knowledge/gaps` while `RAG_GAP_REPORT_ENABLED` is off (FEB-06, ADR-200; still a 404). One code of its own (FEB-06, ADR-199): `assignee_not_active_member` - a lead assigned to somebody who is not an active member here (the same sentence; it tells the picker to re-read its members, not that the lead is gone) |
| 409 | `ConflictError` | Uniqueness or state conflict. Agents and knowledge (FEB-06, ADR-200): `agent_name_exists`, `knowledge_base_name_exists` (a name already used in the workspace - before FEB-40 this one escaped as a `500`). Two entitlement codes (ADR-131): `channel_capacity_exceeded` - every channel slot is taken - and `channel_type_not_allowed` - the plan in force does not include that channel; and `whatsapp_number_already_connected` - the WhatsApp number is already held by a workspace (which one is never said; FEB-06, ADR-196). Inbox (FEB-06, ADR-198): `stale_assignment` - the assignee changed since you read it (who has it now is never said; read the conversation again); `idempotency_key_reused` - an `Idempotency-Key` sent again with a different message (make a new key). Leads (CRM.md): `stale_lead_status`, `open_lead_exists`, and `stale_assignment` for a lead's owner |
| 422 | `ValidationError` | Rejected by a business rule. Inbox codes (FEB-05, ADR-197): `search_term_invalid` - `q` outside 2..100 characters; `cursor_view_mismatch` - a `next_cursor` presented with other inbox filters than the view it came from; `inbox_view_with_updated_since` - `status`, `assigned_to`, `mode`, `q` or `unread` or `contact_id` together with `updated_since`. Sending (FEB-06, ADR-198): `reply_window_closed` - free text or a file after the channel's reply window closed (send an approved template); `media_type_not_allowed` - a file whose bytes are no type Wasla accepts, contradict the type it was sent as, or a type the channel does not take. Customers (FEB-06, ADR-199): `lead_status_transition_not_allowed` - a move the pipeline's graph forbids from where the lead stands (read the lead again: `next_statuses` says what is allowed); `contact_name_invalid` - a contact's name that is empty once trimmed (send `null` to remove it). Agents (FEB-06, ADR-200): `agent_not_active`, `agent_model_not_permitted`, `agent_output_tokens_exceed_ceiling`, `knowledge_scope_invalid` (see [AI_AGENTS.md](AI_AGENTS.md)) |
| 429 | `RateLimitedError` | Upstream is rate limiting |
| 502 | `ExternalServiceError` | A provider failed |
| 503 | `DependencyUnavailableError` | A dependency or platform credential is unavailable |

## The OpenAPI document

Production serves no document: `DOCS_ENABLED` must be false in staging and
production, so `/openapi.json`, `/docs` and `/redoc` do not exist there. The
document a client is generated from is a **committed file** instead (FEB-02,
ADR-191):

| File | What |
| --- | --- |
| `frontend/packages/api-client/openapi.json` | the document of the routes production serves (274 operations less `/metrics`, which keeps itself out of the schema) |
| `frontend/packages/api-client/event-types.json` | the event stream's `event_types`, `close_reasons` and the two control frames |

`python -m scripts.export_openapi` writes both from the application factory, in
process - no server, database, Redis, network or secret - sorted and with LF
line endings, so two runs are byte-identical on any machine.
`python -m scripts.export_openapi --check` writes nothing and fails if either
file is stale, and `tests/unit/test_openapi_export.py` does the same in CI: a
change to a route that does not regenerate the files fails the backend's own
build. The frontend's client (FE-1) is generated from the committed file.

**Every error is declared as the envelope it really is.** Every operation has a
`default` response of `ErrorEnvelope`; every declared 4xx/5xx references
`ErrorEnvelope`, and every 422 `ValidationErrorEnvelope` (FastAPI's own
`HTTPValidationError` is gone). `tests/integration/test_error_envelope_contract.py`
validates real 400, 401, 403, 404, 405, 409, 413, 422 and 429 bodies against
the exported schemas. A 422:

```json
{
  "error": {
    "code": "validation_error",
    "message": "The request payload is invalid.",
    "details": {"errors": [{"type": "missing", "loc": ["body", "password"], "msg": "Field required"}]},
    "request_id": "b90d21a90352466692f2d2394b6d9bf7"
  }
}
```

`details` and `request_id` are present only when there is something to say.
`code` is the field to switch on; `message` is English for logs, not for an
interface. A client treats a code it does not know as the class of its status.

## Health

| Method | Path | Purpose | Status |
| --- | --- | --- | --- |
| GET | `/health` | Aggregate summary, `ok` or `degraded` | Implemented |
| GET | `/health/live` | Liveness, process only, no dependency checks | Implemented |
| GET | `/health/ready` | Readiness, verifies PostgreSQL and Redis | Implemented |

Liveness deliberately does not touch PostgreSQL: a database outage must not make an orchestrator kill healthy processes.

## Authentication

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| POST | `/api/v1/auth/register` | Create an account and its first workspace (`201`); `timezone` required (TZ-01) | Public |
| POST | `/api/v1/auth/login` | Exchange credentials for tokens | Public |
| POST | `/api/v1/auth/refresh` | Rotate a refresh token | Public |
| POST | `/api/v1/auth/logout` | Revoke a refresh token (`204`) | Public |
| POST | `/api/v1/auth/workspace` | Switch the active workspace | Authenticated |
| GET | `/api/v1/auth/me` | The caller and their memberships | Authenticated |
| PATCH | `/api/v1/auth/me` | Set or clear the account's language (`locale` only) | Authenticated |
| POST | `/api/v1/auth/logout-all` | End **every** session this account holds | Authenticated |
| POST | `/api/v1/auth/password` | Change the password, proving the current one, ending every session | Authenticated |
| POST | `/api/v1/auth/password/set` | Choose a **first** password for an account that has none, ending every session | Authenticated |
| POST | `/api/v1/auth/password-reset/request` | Ask for a reset link by email (`202`, always the same body) | Public |
| POST | `/api/v1/auth/password-reset/confirm` | Redeem the emailed token for a new password | Public |
| POST | `/api/v1/auth/email/verification/send` | Mail a six-digit code to **your own** address (`202`, always the same body) | Authenticated |
| POST | `/api/v1/auth/email/verification/verify` | Prove control of your own address | Authenticated |
| POST | `/api/v1/auth/google/authorize` | Begin signing in with Google | Public |
| POST | `/api/v1/auth/google/callback` | Finish signing in with Google | Public |
| POST | `/api/v1/auth/identities/google/authorize` | Begin connecting Google to this account | Authenticated |
| POST | `/api/v1/auth/identities/google/link` | Attach a verified Google account | Authenticated |
| DELETE | `/api/v1/auth/identities/google` | Disconnect Google (`204`) | Authenticated |

`logout` revokes one refresh token; `logout-all` revokes the whole estate by raising
`users.token_version`, which every token is checked against (ADR-036). The calling
session is ended too - exempting it would leave the one an attacker is most likely to
be holding. Both return the account's new state, never a token.

`password` is a *change*, not a reset: the current password is the proof, so nothing has
to be delivered anywhere. The reset beside it is for somebody who *cannot* sign in, and
was unblocked once the repository could send email (ADR-042). See
[SECURITY.md](SECURITY.md).

The two verification routes take **no address and no account id** (ADR-043). `send`
mails the address on the calling account; `verify` accepts a `code` and nothing else -
`{"code": "482731"}`, with spaces and hyphens tolerated. Any extra field is a `422`, so
an attempt to name somebody else is refused rather than ignored.

```
POST /api/v1/auth/email/verification/send    -> 202 {"message": "If that address still needs verifying, a code has been sent to it."}
POST /api/v1/auth/email/verification/verify  -> 200 {"verified_at": "2026-08-27T14:12:03Z"}
```

`send` answers the same sentence whether a code was queued or the address was already
verified. `verify` answers the same `422` for every rejection - wrong, expired,
exhausted, superseded, malformed or never issued - because an error that separates
"expired" from "wrong" tells somebody guessing whether to continue. The code is never
in a response, never in a URL and never in the subject line.

Neither route grants anything. `verify` returns a timestamp, not a credential, and
`GET /auth/me` reports `email_verified_at` so a client can decide whether to prompt.
No route in this document requires a verified address.

### The account's language (FEB-09, ADR-201)

`GET /auth/me` reports `locale` - `"en"`, `"ar"`, `"fr"`, `"tr"`, or `null` when the
person never chose one. `PATCH /auth/me` with `{"locale": "ar"}` sets it and
`{"locale": null}` clears it; the field is required (an empty body is `422`) and any
other field is `422`, as on `DELETE /auth/me`. It answers the same body as `GET`, works
before the address is verified, and is not audited (a display language is not a
security event). `POST /auth/register` takes an optional `locale` - the sign-up form's
language. Every e-mail to a Wasla user is rendered in that user's `locale` (English when
`null`); an invitation is rendered in the `locale` its inviter chose
(`POST /invitations`), because the invitee may have no account. See [EMAIL.md](EMAIL.md).

### Which workspace a sign-in opens (FEB-36, ADR-201)

A sign-in or refresh that names no `workspace_slug` opens the workspace the person last
**chose** - by `POST /auth/workspace`, or by naming it at sign-in - while that workspace
is active and their membership stands; otherwise the oldest active membership's
workspace, as before; never a suspended or closed one (none when every one is). The
choice is stored on the account and is in no response.

### Codes the account and team screens tell apart (FEB-06, ADR-201)

| Status | Code | Where |
| --- | --- | --- |
| 401 | `current_password_invalid` | `POST /auth/password`, `DELETE /auth/me`: the current password is wrong (the session stands) |
| 422 | `password_unchanged` | `POST /auth/password`: the new password equals the current one |
| 409 | `invitation_pending` | `POST /invitations`: the address already has a pending invitation |
| 409 | `already_member` | `POST /invitations`, `POST /workspace/members/{id}/reinstate`: already an active member |
| 409 | `invitation_not_pending` | `DELETE /invitations/{id}`: no longer pending |
| 409 | `workspace_slug_taken` | `PATCH /workspace`: the address is in use |
| 409 | `google_already_connected` | `POST /auth/identities/google/link`: this account already has Google, or this Google account already is this account's |
| 409 | `google_identity_in_use` | `POST /auth/identities/google/link`: that Google account belongs to another Wasla account (which is not named) |
| 403 | `google_unlink_requires_password` | `DELETE /auth/identities/google`: Google is the only way in; set a password first |

### Signing in with Google

Five routes, all answering `404` when `GOOGLE_ENABLED` is off - a feature nobody
configured does not exist in this deployment, which is a different statement from
`503`'s "it is temporarily unwell". See [GOOGLE_OAUTH.md](GOOGLE_OAUTH.md).

`authorize` is a `POST` rather than a `GET` because it writes server state - a
single-use flow record - and a `GET` that writes state is one a link preview will
happily fetch on its own. The callback is a `POST` **from the frontend**, not a
redirect target for Google: this API returns tokens in response bodies, so a `GET`
callback reached by top-level navigation would render a document containing a refresh
token. Google redirects the browser to `GOOGLE_REDIRECT_URI`, a frontend route, which
reads `code` and `state` from its own URL and posts them here.

```
POST /api/v1/auth/google/authorize  -> 200 {"authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?...", "expires_in": 600}
POST /api/v1/auth/google/callback   -> 200 {"access_token": "...", "refresh_token": "...", ...}
```

`callback` answers exactly what `/auth/login` answers, built by the same helper: a
caller cannot tell from the response which method opened the session, and nothing
downstream can either. Errors are `401` for any failed authorization (bad, replayed or
expired state; refused code; forged token; wrong nonce), `403` for a disabled account,
`409` when the verified Google address already has a Wasla account - which must be
linked deliberately rather than claimed (ADR-049) - and `503` when Google or Redis
cannot be reached.

`identities/google/link` returns the connection, never a session:

```
POST /api/v1/auth/identities/google/link -> 200 {"provider": "google", "connected_at": "...", "last_login_at": null}
DELETE /api/v1/auth/identities/google    -> 204
```

Unlinking is `404` when nothing is connected and `403` when it would leave the account
with no way to sign in at all - no password and no other identity.

### The profile a Google login carries

`GET /auth/me` reports `full_name` and `avatar_url`. Both are refreshed from Google on
every Google login, so a renamed or re-photographed account is followed; `avatar_url`
is always an `https` URL or `null`, validated before storage, so a client may render it
directly. An account that has never signed in with Google simply has `null`.

The account's `email` is **not** refreshed - it is written once, at enrolment. See
[GOOGLE_OAUTH.md](GOOGLE_OAUTH.md#profile-data) for why that asymmetry is deliberate.

## Invitations

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| POST | `/api/v1/invitations` | Invite someone to the workspace (`201`); optional `locale` for the e-mail's language | Tenant admin |
| GET | `/api/v1/invitations` | List open invitations | Tenant admin |
| DELETE | `/api/v1/invitations/{invitation_id}` | Revoke an invitation | Tenant admin |
| POST | `/api/v1/invitations/accept` | Redeem an invitation token | Public |
| GET | `/api/v1/workspace/members` | Who is in this workspace (`?include_revoked=true` for the full history) | Workspace member |
| DELETE | `/api/v1/workspace/members/{user_id}` | Withdraw access, or leave by naming yourself | Workspace member (see below) |
| PATCH | `/api/v1/workspace/members/{user_id}` | Change a member's role between `member` and `tenant_admin` (FEB-42) | Tenant admin (see below) |
| POST | `/api/v1/workspace/members/{user_id}/reinstate` | Readmit somebody who was removed | Tenant admin |

Only the hash of an invitation token is stored, so a database disclosure does not yield usable invitations. **The raw token is not returned by `POST /api/v1/invitations`** and never has been readable from any other route (ADR-057): it travels only in the email queued to the invited address, so an invitation cannot be delivered by a deployment with `EMAIL_ENABLED=false`.

Accepting an invitation for an address that already has an account adds or reinstates the membership and changes nothing about the account — a `password` in the body is ignored. Only the branch that *creates* an account sets one. Somebody who signed up with Google and wants a password uses `POST /api/v1/auth/password/set`.

## Time zones

`GET /api/v1/timezones` (public, rate limited per client like the other public
routes; TZ-02): `{tzdata_version, suggested: [...], timezones: [{id, label,
utc_offset, offset_minutes, region}]}` - canonical IANA names only, the very
list `POST /workspaces`, `POST /auth/register` and `PATCH /workspace` accept
(anything else `422 timezone_unknown`). Suggested first: Cairo, Riyadh, Dubai,
Kuwait, Qatar, Bahrain, Muscat, Amman, Baghdad, Casablanca, Tunis, Algiers,
Tripoli, Beirut, London, Istanbul. Sorted by current offset, then name;
`?q=` (at most 64 characters) filters by id or label. `Cache-Control: public,
max-age=3600` and an `ETag` that changes with the tzdata release or any zone's
offset (304 on `If-None-Match`).

## Template header library (HMT-01)

| Method | Path | Role |
| --- | --- | --- |
| POST | `/api/v1/template-header-media` | Owner or admin; multipart `file` (`201`) |
| GET | `/api/v1/template-header-media?kind=&cursor=&limit=` | Any workspace member |
| DELETE | `/api/v1/template-header-media/{asset_id}` | Owner or admin (`204`); `409 header_media_in_use` while a live campaign or a waiting follow-up names it |

The files a template's IMAGE, VIDEO or DOCUMENT header is sent with - by a
campaign, a person's template (`header_media_id` on `POST
/conversations/{id}/messages/template`) or a follow-up template
(`header_media_id` on `POST /follow-ups`). The file's bytes decide its kind
(JPEG/PNG image, MP4/3GPP video, PDF document; GIF refused). Wasla uploads a
file to Meta once per (file, number) and reuses the id while it is fresh; Meta's
id is never returned. A template request whose `components` carry a media
header itself (`image.id`, `image.link`, ...) is `422
header_media_must_be_uploaded` - **an API change**: raw media header
parameters from a client are no longer accepted (no client existed). A media
header with no `header_media_id` is `422 header_media_required`; a file of
another kind is `422 header_media_kind_mismatch`; another workspace's file is
`404`.

## Workspace follow-up settings (FUS-01)

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/v1/workspace/follow-up-settings` | Any workspace member |
| PUT | `/api/v1/workspace/follow-up-settings` | Owner or admin; `If-Match` the version read; audited `follow_up_settings_updated` |

The owner's card: `{enabled, channel_types, available_channel_types, steps:
[{delay_minutes, guidance}], summary: {enabled, steps_count}, version,
updated_at, updated_by}`, with the version as `ETag`. A workspace created
through the API starts on: `["whatsapp"]`, one reminder after 5 minutes.
`PUT` takes every field every time: reminders of 5-1380 minutes (`422
follow_up_delay_out_of_range`; the card's hours are sent as minutes), at most 5
(`follow_up_too_many_steps`); `enabled` with none is
`follow_up_steps_required`, with no platform `follow_up_channels_required`; a
platform without an adapter in this deployment is `channel_type_unavailable`
(`available_channel_types` lists the ones that may be chosen - WhatsApp
today); `guidance` (an instruction to the AI, never sent as it is) is at most
500 characters after it is made one line without control characters
(`follow_up_guidance_too_long`). A stale `If-Match` is `409
follow_up_settings_changed`; none is `422 follow_up_settings_version_required`.
A workspace with no settings row (never configured) reads `enabled: false,
version: 0`.

## Workspace gates (FEB-07, ADR-194)

`GET /api/v1/workspace/gates` - what any member of the token's workspace may know to
draw its banners, in one call per workspace switch:

| Field | Meaning |
| --- | --- |
| `status` | the workspace's own status: `active` or `suspended` |
| `payment_required` | a renewal invoice is issued and still owed - the same open renewals `GET /billing/summary` lists for the owner |
| `subscription_status` | `trialing`, `active`, `past_due`, `suspended`, `cancelled`, `expired`, or `null` without a subscription |
| `trial_ends_at` | the trial's end while there is one, else `null` |
| `channel_capacity.over_limit` | more channel connections are active than the plan allows now (`GET /billing/channel-capacity`'s `over_limit`) |
| `channel_capacity.reduction_pending` | a capacity reduction is open |

No amount, price, currency, invoice, card, payment method, limit or usage number - those
stay with the owner's `GET /billing/summary`. Open to owners, admins and members; it is
the one workspace route that **still answers while the workspace is suspended**, because
it is the call the suspended banner needs (it only reads). A withdrawn member gets 403
`membership_revoked`; somebody who never belonged, 404. `Cache-Control: no-store`; the
workspace rate limit.

`GET /api/v1/auth/me` gives every workspace in `workspaces` a `status`, and lists a
suspended workspace (with `status: "suspended"`) instead of leaving it out, so a switcher
can say why it cannot be opened. Revoked memberships and deleted workspaces are not
listed. `active_workspace` in the session answers carries the same `status`.

## Workspace local time (TZ-08)

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/v1/workspace/local-time?at=YYYY-MM-DDTHH:MM` | Any workspace member |

Resolves a wall time in the workspace's zone so a page never computes an
offset itself: `{at_local, at_utc, timezone, offset, ambiguous, nonexistent,
alternatives}`. A wall time in the autumn repeated hour is `ambiguous`, both
instants in `alternatives`, `at_local` the first (the earlier). One in the
spring gap is `nonexistent`; `at_local` is the first instant after the gap.
An offset, seconds or any other shape is `422 local_time_invalid`. Send the
returned `at_local` to `POST /campaigns/{id}/schedule`, which still requires an
aware time (CMP-15).

## Workspace campaign settings

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/v1/workspace/campaign-settings` | Any workspace member |
| PUT | `/api/v1/workspace/campaign-settings` | Owner or admin; audited `campaign_settings_updated` |

`{quiet_hours_enabled, quiet_hours_start, quiet_hours_end}` - `HH:MM` in the
workspace's own zone (TZ-03); default on, 22:00-09:00; a window crossing
midnight is the normal case; start = end is `422 quiet_hours_empty_window`;
seconds are refused. The response also carries `timezone` and its current
`utc_offset`. `GET /api/v1/workspace` returns `timezone` and `utc_offset`;
`PATCH /api/v1/workspace` changes the zone (owner or admin).

## WhatsApp accounts

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| GET | `/api/v1/whatsapp/accounts/{account_id}/messaging-limit` | Meta's messaging limit for the number's business portfolio and how much of it is used (LIM-07) | Workspace member |
| POST | `/api/v1/whatsapp/accounts` | Connect a WhatsApp number (`201`) | Tenant admin |
| GET | `/api/v1/whatsapp/accounts` | List connected numbers | Workspace member |
| POST | `/api/v1/whatsapp/accounts/{account_id}/disable` | Stop accepting traffic | Tenant admin |
| POST | `/api/v1/whatsapp/accounts/{account_id}/enable` | Resume accepting traffic | Tenant admin |
| POST | `/api/v1/whatsapp/accounts/{account_id}/verify` | Prove control of a number already held (ADR-041) | Tenant admin |
| POST | `/api/v1/whatsapp/accounts/{account_id}/release` | Give the number up, keeping its history | Tenant admin |

`phone_number_id` is unique across the platform, not per workspace: it is how an inbound webhook is attributed to a workspace, so two workspaces claiming one number would make attribution ambiguous.

**Meta's messaging limit** (ADR-146) is read when a number is connected,
re-authorised or enabled. `GET .../messaging-limit` answers `{tier, known (false: never read -
no campaign on the number is scheduled or sent),
messaging_limit (null with known = unlimited), checked_at, source, campaign_share,
campaign_budget, used_last_24h, campaign_available_now, next_capacity_at,
next_capacity_at_local, shared_with_other_numbers,
shared_with_other_workspaces}` - aggregates of the whole portfolio, never
another workspace's name, number, campaign or count by source.

**A number is a channel connection, and an active one takes a channel slot** (ADR-131). Connecting and enabling go through the channel capacity guard - asked once before Wasla calls Meta, so a workspace at capacity never causes a Graph call, and again under the workspace's lock in the transaction that activates the number. The refusals are `409 channel_capacity_exceeded` (`details`: `effective_limit`, `active`, `channel`, `typed_capacity`, `over_limit`) and `409 channel_type_not_allowed` (`details`: `channel`, `allowed_channel_types`); when both apply, capacity is the one returned. They replace the `402` a second number used to get. Disabling and releasing are never refused, and free the slot; re-authorising an active number's credential takes no new one. A workspace in a capacity reduction's grace, or with a scheduled downgrade the new connection would not fit, is refused too. See [BILLING.md](BILLING.md).

## Billing checkout

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| POST | `/api/v1/billing/subscription` | Choose a **free** plan for a workspace that has none (`201`); a priced plan answers `402` | Workspace **owner** |
| POST | `/api/v1/billing/subscription/plan` | Ask for another plan or billing term: `{"plan_price_id"}` (or `{"plan_code"}` for its monthly price). Free to free applies now; a lower tier or a **shorter term** (yearly -> monthly) is **scheduled for the end of the paid term**, pinned to that price; a higher tier or a **longer term** (monthly -> yearly) answers `402` - buy it at checkout | Workspace **owner** |
| POST | `/api/v1/billing/subscription/scheduled-change/cancel` | Withdraw a scheduled downgrade | Workspace **owner** |
| POST | `/api/v1/billing/checkout` | Open a hosted payment page for a price (`plan_price_id`), a plan's monthly price (`plan_code`, earlier clients) or an outstanding invoice (`201`) | Workspace **owner** |
| GET | `/api/v1/billing/payments/{id}` | Where one payment attempt has got to | Workspace **owner** |
| POST | `/api/v1/billing/payments/{id}/refund` | **Ask** platform staff for a refund (`202`); no money moves (ADR-112) | Workspace **owner** |
| POST | `/api/v1/webhooks/paymob` | Receive a payment provider callback | Public, HMAC-verified |

```
POST /api/v1/billing/checkout   {"plan_price_id": "<Business yearly price id>"}
  -> 201 {"redirect_url": "https://eg.checkout.paymob.com/?publicKey=...&clientSecret=...",
          "payment_id": "...", "invoice_id": "...", "amount": "2990.00", "currency": "EGP"}
```

The request names **exactly one of `plan_price_id`, `plan_code` or
`invoice_id`** — naming a price is choosing what to buy and how often to pay
for it (ADR-116); `plan_code` alone buys that plan's **monthly** price, as it
always did, and is refused for a plan sold only yearly; naming an invoice is
paying a renewal the sweep already issued. A yearly price is one invoice and
one hosted payment for the **full annual amount**; on settlement a twelve-month
billing term and a one-month usage cycle begin. A retired price, a price of a
superseded version, another workspace's custom price and an unknown id are
`422`; a lower tier or shorter term while a paid term runs is `409` (schedule
it with `POST /billing/subscription/plan`); the same plan and term already held
is `409`. Amount, currency and workspace come from the
database and the access token; the schema forbids extra fields, so sending
`amount` is a `422` rather than a value quietly ignored. Redirect the customer
to `redirect_url`.

An optional `idempotency_key` makes a retried request safe. A repeat is `409`
rather than a replay: the response carries a one-use URL that is deliberately
never stored, so read the payment's status instead of starting another.

**A customer returning to your site is not a payment.** Paymob redirects them
back with the transaction in the query string; use it to show a success,
pending or failure page and nothing else. Poll
`GET /billing/payments/{payment_id}` for the real state, which changes only
when the signed callback arrives. There is deliberately no endpoint that
accepts the redirect as proof.

```
GET /api/v1/billing/payments/{payment_id}
  -> 200 {"status": "pending" | "succeeded" | "failed" | "refunded",
          "amount": "99.00", "currency": "EGP", "invoice_id": "...",
          "refunded_amount": "0.00", "refund_pending": false,
          "failure_reason": null, "processed_at": null}
```

`pending` is an answer, not a missing one — 3-D Secure and several local
methods finish after the customer has already been sent back, so treating it
as failure tells people their payment did not work while it is still working.
Keep polling; the callback is what resolves it.

```
POST /api/v1/billing/payments/{payment_id}/refund   {"reason": "..."}
  -> 202 {"payment_id": "...", "status": "review_requested"}
```

**A request, not a refund** (ADR-112, BILL-13). A workspace owner used to be able
to refund their own payment and keep the plan it bought. Now this records the
request, audits it and raises a `refund_requested` incident for platform staff.
The payment does not change. Refunds are made through
`POST /api/v1/platform/billing/payments/{id}/refund`.

The webhook is unauthenticated by necessity and answers `200 {"status":
"received"}` to everything it verified — applied, duplicate, unmatched or
mismatched alike, because a reply that distinguished them would confirm which
payment references exist. An unverified request is `403`; a deployment with no
provider configured is `503`, so the provider retries rather than believing a
payment was recorded.

## Billing: usage and top-ups (ADR-113)

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| GET | `/api/v1/billing/plans` | The catalogue: public plans, plus this workspace's own custom plan (`is_custom: true`) and never another's. Each carries `prices` - its active monthly and yearly options - and `billing_required` (false for Starter, which has none); `price`/`interval` stay the monthly price for earlier clients | Workspace member |
| GET | `/api/v1/billing/entitlements` | Every limit, broken down: `base_limit`, `topup_limit`, `platform_grant_limit`, `effective_limit` (= `limit`), `used`, `remaining`, `over_limit`, `enforced`, and the period for usage keys. `period_ai_turns` adds `held` and `used_by_channel`; `channel_connections` adds `channel_capacity` (general and typed slots, active connections by channel, `allowed_channel_types`) | Workspace member |
| GET | `/api/v1/billing/channel-capacity` | Channel slots in force and what takes them, the capacity a scheduled change leaves (`scheduled`), an open reduction and its grace (`reduction`), what the automatic fallback would keep and disable now (`automatic_fallback`), a saved pre-selection, and the `selection_revision` a selection must name | Workspace member |
| POST | `/api/v1/billing/channel-capacity/selection` | Keep these connections: `{"keep": [connection_id], "expected_revision"}`. During a grace the other active connections are **disabled** now - never released or deleted; before a boundary the choice is saved and applied there if it still fits | Workspace **owner** |
| GET | `/api/v1/billing/topups` | Top-ups this workspace may buy (`?entitlement_key=`): active, priced global ones and its own, offered to its plan; a channel slot typed for a channel its plan does not include is not listed | Workspace member |
| POST | `/api/v1/billing/topups/{topup_id}/checkout` | Buy one: a `TOPUP` invoice and a hosted page (`201`) | Workspace **owner** |
| GET | `/api/v1/billing/topup-purchases` | Its top-ups, bought and granted, newest first (`limit`, `offset`) | Workspace **owner** |
| GET | `/api/v1/billing/summary` | Billing -> Usage & Top-ups in one read: subscription (plan, version, `plan_price`, `billing_interval`, `billing_period_*` and `paid_through`, `usage_period_*`, `next_renewal_at`/`next_renewal_amount`, the scheduled version **and price**), the seven keys, live top-ups, recent purchases, the open custom plan offer, renewals awaiting payment (`payment_required`) and `automatic_renewal` | Workspace **owner** |
| GET | `/api/v1/billing/custom-offers` | Custom plans offered to it: the one offered price (`plan_price_id`, `billing_interval`, `price`, `currency`), the seven limits, the period, `can_accept` (ADR-114, ADR-116) | Workspace **owner** |
| POST | `/api/v1/billing/custom-offers/{offer_id}/accept` | Accept & Pay: a `checkout` invoice pinned to the offered version and a hosted page (`201`); body `{"idempotency_key"?}` only. Changes no plan until Paymob confirms the money | Workspace **owner** |
| POST | `/api/v1/billing/custom-offers/{offer_id}/decline` | Decline; the workspace keeps its plan | Workspace **owner** |

```
POST /api/v1/billing/topups/{topup_id}/checkout   {"idempotency_key": "..."}
  -> 201 {"redirect_url": "...", "purchase_id": "...", "invoice_id": "...",
          "payment_id": "...", "amount": "200.00", "currency": "EGP",
          "entitlement_key": "period_ai_turns", "quantity": 10000,
          "expires_at": "2026-10-25T10:00:00Z"}
```

The body names nothing that could price the purchase (`422` if it tries). A
product the workspace cannot see is `404`, exactly like one that does not
exist - a product offered only to other plans included. `409` for a free or
unpriced product, a workspace that is not active, a key the plan already
leaves unlimited, or an `idempotency_key` already used - that `409` carries
`details.purchase_id`, and no second page is opened. `422`
`topup_not_available` for a channel slot typed for a channel the plan does not
include: a top-up never opens a channel type. The allowance is granted when the
signed Paymob callback settles the invoice, once, and lasts until `expires_at`
- the end of the usage cycle for a usage key, the end of the billing term (a
year on a yearly price) for a capacity key such as `channel_connections`. A
top-up is never charged to a saved card and never renews.

```
GET /api/v1/billing/entitlements
  -> 200 [{"key": "period_ai_turns", "kind": "usage", "enforced": true,
           "base_limit": 1000, "topup_limit": 0, "platform_grant_limit": 0,
           "effective_limit": 1000, "limit": 1000, "used": 742, "held": 0,
           "remaining": 258, "over_limit": false, "allowed": true,
           "used_by_channel": [{"channel": "whatsapp", "used": 500},
                               {"channel": "instagram", "used": 242}],
           "period_start": "...", "period_end": "..."},
          {"key": "channel_connections", "kind": "capacity", "enforced": true,
           "base_limit": 1, "topup_limit": 2, "platform_grant_limit": 0,
           "effective_limit": 3, "limit": 3, "used": 3, "remaining": 0,
           "over_limit": false, "allowed": true,
           "channel_capacity": {"general_limit": 3, "general_topup_limit": 2,
             "general_platform_grant_limit": 0, "typed_slots": [],
             "active_by_channel": [{"channel": "whatsapp", "count": 1},
                                   {"channel": "instagram", "count": 1},
                                   {"channel": "messenger", "count": 1}],
             "allowed_channel_types": ["whatsapp", "instagram", "messenger"]}}, ...]
```

**One AI allowance per workspace** (ADR-131): `used` counts every channel's
charges together, and `used_by_channel` is a breakdown for display that no
limit is ever compared with. `held` is the turns generating right now - a turn
holds a unit when it starts and is charged only if it produces a usable outcome
(a reply, or a handoff the agent's tool made); a provider error, a timeout or
an empty answer gives the unit back. `remaining` leaves the holds out.

**Channel capacity** is general slots (the plan's, plus general top-ups and
grants) and typed slots (bought or granted for one channel type). A typed slot
serves its own channel first; the rest overflow into general slots.
`remaining` is what is left for a connection of a type with no typed slot of
its own; `GET /billing/channel-capacity` has the full picture, and
`GET /channel-connections` the connections themselves.

```
POST /api/v1/billing/channel-capacity/selection
  {"keep": ["<oldest number>", "<instagram page>", "<messenger page>"], "expected_revision": 4}
  -> 200 {"applied": true, "kept": [...3], "disabled": [...4], "capacity": {...}}
```

`404` for a connection that is not this workspace's; `422` for a selection that
does not fit the target capacity or keeps a channel the target plan does not
include; `409` for a stale `expected_revision` or when there is nothing to
choose. The disabled connections keep their history, conversations, contacts,
credentials and claim, and are re-enabled later through the guard.

## Channel connections

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| GET | `/api/v1/channel-connections` | Every connection the workspace holds, active and disabled, newest first (`?channel=`): `channel`, `external_account_id`, `status`, `health`, `counts_toward_capacity`, `disabled_reason` (`manual`, `capacity_reduction`, `capacity_reduction_automatic`), `disabled_at`, `ownership_started_at` | Workspace member |

Read-only on purpose (ADR-131). A connection is made by its channel's own
connect flow - `POST /whatsapp/accounts` for a number - which runs the
provider's ownership checks and the capacity guard; there is no generic create
that could make a connection for a channel without an adapter. Released
connections are history and are not listed; their conversations stay in the
inbox.

## Webhook

| Method | Path | Purpose | Access |
| --- | --- | --- | --- |
| GET | `/api/v1/webhooks/whatsapp` | Subscription verification challenge | Public |
| POST | `/api/v1/webhooks/whatsapp` | Message and status events | Signature |
| POST | `/api/v1/webhooks/email` | Resend delivery, bounce and complaint events | Signature |

The POST always answers `200` unless the signature check fails, which answers `403`. Meta retries anything else, and retrying a payload we could not understand would not help. See [WHATSAPP.md](WHATSAPP.md).

## Conversations

All conversation routes are available to any member of the workspace. Restricting them to admins would exclude the people who actually staff an inbox.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/conversations` | Open conversations, most recently active first; `?priority=`, `?channel=` and `?connection_id=` narrow; the views `?status=`, `?assigned_to=`, `?mode=` and `?q=` (FEB-05), and `?unread=true` (ADR-198); `?awaiting_reply=true` keeps those whose customer has had no reply yet, whoever opened them |
| GET | `/api/v1/conversations/counts` | How many open conversations each inbox view holds: all, unread, awaiting a reply, the caller's own, nobody's |
| GET | `/api/v1/conversations/unread-summary` | The workspace's unseen customer messages and the conversations holding them, not closed; shared by the team, capped at 1000 each (ADR-198) |
| GET | `/api/v1/conversations/{conversation_id}` | One conversation |
| GET | `/api/v1/conversations/{conversation_id}/messages` | Messages, most recent first |
| POST | `/api/v1/conversations/{conversation_id}/messages` | Send free text (`201`) |
| POST | `/api/v1/conversations/{conversation_id}/messages/template` | Send an approved template (`201`) |
| POST | `/api/v1/conversations/{conversation_id}/messages/media` | Send an attachment, multipart (`201`) |
| GET | `/api/v1/conversations/{conversation_id}/media/{media_id}` | Download a stored attachment |
| POST | `/api/v1/conversations/{conversation_id}/mode` | Take over (you become the owner) or release to the AI |
| POST | `/api/v1/conversations/{conversation_id}/priority` | Set priority by hand |
| POST | `/api/v1/conversations/{conversation_id}/assignment` | Assign or clear; requires `expected_assigned_to_id` (`409 stale_assignment` if stale) |
| GET | `/api/v1/conversations/{conversation_id}/follow-ups` | The conversation's follow-up history (FUS-09) |
| DELETE | `/api/v1/conversations/{conversation_id}/follow-up` | Stop its automatic follow-ups; audited `follow_up_stopped_by_person` |
| POST | `/api/v1/conversations/{conversation_id}/close` | Close the conversation |
| POST | `/api/v1/conversations/{conversation_id}/reopen` | Reopen it |
| POST | `/api/v1/conversations/{conversation_id}/read` | `{up_to_message_id}`: mark read for the whole team, forward only (`404` for a message of another conversation) (ADR-198) |
| POST | `/api/v1/conversations/{conversation_id}/unread` | Make the customer's newest message unread again, for the whole team (ADR-198) |

**Who and what** (FEB-03, FEB-04, ADR-197). Every message carries `media`: its files in the provider's order, `[]` for none - each `{id, kind, mime_type, filename, byte_size, is_voice, transcript_status, transcript, status, position, caption}`. `id` is the `media_id` the download route takes; `status` is `available` (the route serves it now), `pending`, `failed` or `unavailable` (removed, refused or never stored - the inbox says "not available"); `transcript_status` is `none`, `pending`, `ready` or `failed`, and `transcript` is set once `ready`; `mime_type` is what the download serves. No storage key, provider id, locator or URL is ever returned. Every conversation's `participant` carries `contact_id`, `display_name` (the name the channel gave - customer text, render it as text), `handle` (the WhatsApp number in E.164, the number `GET /contacts` already shows every member; null for a customer known only by a business-scoped id, which is never returned) and `lead_id` (the contact's open lead, or null). Both are read a page at a time, in one query each.

**Views** (FEB-05, ADR-197). `status=open|pending|closed|all` (without it: everything not closed, unchanged), `assigned_to=me|none|<member id>` (another workspace's member matches nothing), `mode=ai|human` and `q=` (the customer's name, case-insensitive, or their number with or without `+`, spaces or dashes; 2 to 100 characters, else `422 search_term_invalid`). They combine and keep the one order, last activity first then id. A filtered view's `next_cursor` belongs to that view: presented with other filters it is `422 cursor_view_mismatch`; the default view's cursor is unchanged. A view cannot be combined with `updated_since` (`422 inbox_view_with_updated_since`). The search term is never written to the application's logs; keep it out of a page's address.

**Read state** (UR, ADR-198). Shared by the team: once one member has seen a conversation it is read for every member. Every conversation read carries `unread_count` (the customer's messages after the read position, capped at 100 - replies, the AI's or a colleague's, never count), `last_message` (`{id, direction, kind, excerpt, created_at}`: `excerpt` is at most 120 characters of the newest message's text or caption, whitespace collapsed, null for a file without a caption - customer text, render it as text) and `read` (`{message_id, by: {user_id, display_name}, at}`, or null when nothing was read). `POST /conversations/{id}/read` moves the position forward only; `/unread` moves it back to just before the customer's newest message. A member's reply (text, template or file) marks read up to the message before it and, if nobody owns the conversation, assigns it to them through the ordinary assignment (audited, `conversation.updated` with `assignee`); an idempotent replay does neither. A move emits `conversation.updated` whose `fields` include `read`. Read positions are not audited.

**Catching up** (RT-04). `GET /conversations` answers `{items, next_cursor, poll_after_seconds}`; `poll_after_seconds` is 30 with no event stream open for you, 60 with one (then the poll is only a safety net). `?updated_since=<time with offset>` lists every conversation changed at or after it - closed ones too - oldest change first, keyed by `updated_at` (now on every conversation read); a time without an offset is `422 updated_since_needs_offset`. The first page carries an `ETag`; send it as `If-None-Match` and an unchanged inbox answers `304`. `GET /conversations/{id}/messages?after=<message id>` lists the messages after that one, oldest first (a message of another conversation names no position and lists nothing).

### The inbox event stream (RT-01, RT-02, RT-05, ADR-155)

| Method | Path | Who | Notes |
|---|---|---|---|
| POST | `/api/v1/events/ticket` | any member | `201 {ticket, expires_at}`: random, single use, valid `RT_TICKET_TTL_SECONDS` (60), bound to you, the active workspace and your token version; workspace rate bucket. Never logged. |
| GET | `/api/v1/events/stream?ticket=` | the ticket | `text/event-stream`. A browser's `EventSource` cannot send an `Authorization` header, so the ticket is the credential. An unknown, used, expired or no-longer-valid ticket is `401`; a sixth stream for one person (`RT_STREAMS_PER_USER`) or one past `RT_STREAMS_PER_WORKSPACE` is `429 stream_limit`. Exempt from the request timeout and from per-request buckets. Headers `Cache-Control: no-store`, `X-Accel-Buffering: no`. |

The stream opens with `retry: 3000`, sends a `: keep-alive` comment every `RT_KEEPALIVE_SECONDS` (15), and carries **ids and hints, never content** - fetch the content through the routes above, which apply their own authorization:

| `event:` | `data:` |
|---|---|
| `message.created` | `{conversation_id, message_id, direction, channel_type, created_at}` |
| `message.status` | `{conversation_id, message_id, status}` |
| `conversation.updated` | `{conversation_id, fields}` - `fields` among `status`, `owner`, `assignee`, `priority` |
| `follow_up.updated` | `{conversation_id, state}` |
| `campaign.changed` | `{campaign_id}` - once per transition, never per recipient |
| `resync` | `{}` - re-read with `GET /conversations?updated_since=`: the stream could not give you everything since your `Last-Event-ID`, or you fell behind |
| `closed` | `{reason}` - `token_changed` (logout, password change), `membership_revoked`, `workspace_switched` (you opened a stream on another workspace), `workspace_unavailable` (suspended or deleted), `server_restart`; the stream then ends |

Every event but `resync` and `closed` has an `id:`. Reconnecting, the browser sends it back as `Last-Event-ID` (or `?lastEventId=`): the events after it are replayed in order while the workspace's stream still holds them (`RT_STREAM_RETENTION_SECONDS`, 900; at most `RT_STREAM_MAXLEN`, 5,000); otherwise the first event is `resync`. A stream re-checks your token version, membership, the workspace and your active workspace at every keep-alive, however busy it is.

**Polling budget** (RT-07). `GET /campaigns/progress` with `If-None-Match` answering `304` costs no campaign-bucket token (it still counts in the workspace bucket); an answer that changed costs one. A page with a stream open polls progress after a `campaign.changed` event, or every 60 s as a safety net.

**Follow-ups on a conversation** (FUS-09). `GET /conversations/{id}` carries `follow_up: {state: none | scheduled | ended, step_index, steps_total, due_at, due_at_local, ended_reason, ended_at}` (null in the list). `GET /conversations/{id}/follow-ups` is its history, latest due first: `{id, origin: one_off | sequence, step_index, status, requested_at, scheduled_at, scheduled_at_local, sent_at, cancelled_at, cancelled_reason, skip_reason, deferred_reason, text, message_id, created_by_kind}` - `text` only for a sent one; what the AI wrote for a step it skipped is never kept or shown. `DELETE /conversations/{id}/follow-up` (any member) ends the run `stopped_by_person`, audited, and returns the state; with nothing waiting it changes nothing.

Four behaviours worth knowing before integrating:

- **Ownership writes are conditional.** Assignment needs the owner you are replacing as `expected_assigned_to_id` (the `assigned_to_id` you read; null is a value) and answers `409` with code `stale_assignment` if somebody changed it first. Taking over a conversation that is already human changes nothing and returns it as it is. See [CRM.md](CRM.md).
- **Free text is only accepted inside the 24-hour service window.** Outside it, Meta accepts approved templates only, so the free-text route answers `422` and the template route still works. Every conversation read includes `service_window_open`, so a client can disable its composer instead of discovering the rule by failing a send.
- **A rejected send answers `201`, with the message in `failed` state.** The message row is written before Meta is called, and a rejection is recorded on that row. Raising instead would roll the request back and destroy the only evidence the attempt was made. A missing platform credential does raise `503`, because nothing was attempted. Callers should read `status` rather than relying on the response code.

- **A person's template stops at Meta's whole limit** (FLIM-02). At 100 % of the portfolio's messaging limit the template route answers `409 portfolio_limit_reached` with `details: {available_at, available_at_local}`; nothing is sent or recorded. While nobody has read the limit it is sent and the `201` carries `notices: ["messaging_limit_unknown"]` (`notices` is empty otherwise).

- **A template message has no `body`.** It carries `template_name` and `template_language` instead, and `kind` is `template`. Meta renders the wording from its own approved copy, so Wasla has no text to return; a client should render the template it identifies rather than expecting the words the customer saw. Both fields are null on every other kind.

- **Priority is raised automatically and lowered only by a person.** Every customer message is classified before an agent answers it; a negative or angry reading raises `priority` and may hand the conversation to a human. Nothing lowers it again, because a conversation quietly demoted out of somebody's queue is one nobody looks at. `POST .../priority` is the way back. The read model carries `sentiment`, `sentiment_score`, `intent` and `intent_confidence` so a client can show why a conversation is flagged. See [SENTIMENT.md](SENTIMENT.md).

**Channels and connections (additive, OMNI-015).** The inbox is one list for
every channel; nothing is a WhatsApp-only endpoint because of it. Each
conversation read carries:

| Field | Meaning |
| --- | --- |
| `channel` | `whatsapp` today; `instagram` and `messenger` are vocabulary no connection uses yet |
| `connection_id` | The connection the conversation is on. Same value as `account_id`, which stays |
| `participant` | `{id, channel, kind}` - who the conversation addresses (`kind` is `phone` or `bsuid` on WhatsApp). The identifier's value is deliberately not included |
| `reply_policy` | `{free_text_allowed, window_expires_at, out_of_window, templates, text_limit, text_limit_unit, state, free_text_mechanism, agent_free_text_allowed}` - the channel's rule, stated rather than inferred. `text_limit_unit` is `characters` or `utf8_bytes`. `state` is `operational`, `paused` or `unavailable` (ADR-126): anything but `operational` renders with nothing sendable. `free_text_mechanism` is how a person's free text would go now (`standard_window`, `human_agent_tag` or null); `agent_free_text_allowed` is whether the AI may send free text now - never under a human-agent tag (ADR-121) |

`service_window_open` keeps exactly its old meaning - WhatsApp's 24-hour
customer-service window is open - and is not widened for any other channel;
`reply_policy` is where a channel's other rules appear. Messages carry
`provider_message_id`, the provider's id on every channel.

**The inbox never fails for a channel** (OMNI-031). A conversation on a channel
that is paused or has no adapter is listed and readable like any other, with
`service_window_open: false` and `reply_policy.state` saying why nothing can be
sent; sending on it answers `422` before anything is stored.

**Messages, additively (2026-10-02):**

| Field | Meaning |
| --- | --- |
| `action` | `{id_or_payload, title, source}` or null - what the customer tapped (ADR-124). `source` is `button`, `button_reply`, `list_reply`, `quick_reply` or `postback`; `body` carries the same title. Route on `id_or_payload`, not on the words |
| `origin` | gains `external`: a reply a person typed in the provider's own app, known from its echo; the conversation is handed to a person (ADR-129) |

**Deprecated, kept until clients have moved** (each is marked `deprecated` in the
OpenAPI schema; removal is announced here with a date first):

| Field | Use instead |
| --- | --- |
| `MessageRead.wa_message_id` | `provider_message_id` (same value) |
| `ContactOptOutRead.wa_id` | `identities` (the WhatsApp `phone` entry). Null for a customer WhatsApp knows only by a business-scoped id |

`account_id` on a conversation is not deprecated: the name was always neutral.

Conversations carry identifiers rather than embedded contact objects. The models declare no ORM relationships deliberately: a lazy load inside an async request is blocking I/O that only becomes visible under load.

## Knowledge base

| Method | Path | Who |
| --- | --- | --- |
| GET | `/api/v1/knowledge/limits` | Any workspace member (what a document may be, FEB-38) |
| GET | `/api/v1/knowledge/bases` | Any workspace member |
| POST | `/api/v1/knowledge/bases` | Admin or owner |
| GET | `/api/v1/knowledge/bases/{knowledge_base_id}` | Any workspace member |
| GET | `/api/v1/knowledge/bases/{knowledge_base_id}/documents` | Any workspace member |
| POST | `/api/v1/knowledge/bases/{knowledge_base_id}/documents` | Admin or owner (`202`) |
| GET | `/api/v1/knowledge/documents/{document_id}` | Any workspace member |
| POST | `/api/v1/knowledge/documents/{document_id}/ingest` | Admin or owner (`202`) |
| DELETE | `/api/v1/knowledge/documents/{document_id}` | Admin or owner (`204`) |
| PATCH | `/api/v1/knowledge/bases/{knowledge_base_id}` | Admin or owner |
| DELETE | `/api/v1/knowledge/bases/{knowledge_base_id}` | Admin or owner (`204`; `?cascade=true` to delete its documents) |
| GET | `/api/v1/knowledge/documents` | Any workspace member (across knowledge bases; cursor, `title`, `status`, `source`) |
| GET | `/api/v1/knowledge/documents/{document_id}/similar` | Any workspace member |
| PUT | `/api/v1/knowledge/documents/{document_id}/content` | Admin or owner (`202`) |
| POST | `/api/v1/knowledge/bases/{knowledge_base_id}/documents/upload` | Admin or owner (`202`; multipart, RQ-22) |
| PUT | `/api/v1/knowledge/documents/{document_id}/content/upload` | Admin or owner (`202`; multipart, RQ-22) |
| POST | `/api/v1/knowledge/search` | Admin or owner (search preview, FX-3.9) |
| GET | `/api/v1/knowledge/gaps` | Admin or owner (`404` while `RAG_GAP_REPORT_ENABLED` is off) |
| GET | `/api/v1/knowledge/settings` | Admin or owner |
| PATCH | `/api/v1/knowledge/settings` | Admin or owner (audited) |

Reading is open to any member — the people staffing an inbox need to see what their agents can answer from. Writing is administrators only, because a document added here is something the AI will state to customers as fact.

Three behaviours worth knowing:

- **Submitting a document answers `202`, not `201`.** The document exists but is not yet retrievable; ingestion runs in the background. Poll `GET /knowledge/documents/{id}` until `status` is `ready`. A `failed` document carries the reason in `error`, and `POST .../ingest` queues it again once the cause is fixed.
- **Submitting the same text twice is not an error.** It returns the existing document with `created: false`, keyed on a hash of the normalised extracted text, and updates a changed title, filename or media type (`metadata_updated: true`). The upload was recognised, not duplicated.
- **Updating a document is `PUT …/content`, never a second upload** (RV-02). Same body as a submission (`title?`, `content`, `source`, `filename?`, `media_type?`). The previous version keeps serving until the new one is indexed, then only the new one serves; a replacement consumes no plan slot. Text identical to the document's own is a metadata update; text another document of the workspace holds is `409 document_content_exists`.
- **A second upload of the same source is refused** (RQ-07): a `source_key` (given, or derived from the filename) already in the knowledge base answers `409 document_source_exists` with `details.document_id` and `details.replace_url`; `POST …/documents?replace=true` replaces it instead.
- **The same text in another knowledge base of the workspace is refused** (RQ-08): `409 document_exists_in_other_knowledge_base`, naming it. Agents search every knowledge base, so it would be served twice.
- **The search preview** (`POST /knowledge/search`, RV-21): `{query, alternate_query?, top_k (1-6), knowledge_base_id?}` runs the answering agent's search and returns `passages` (`source`, `document_id`, `document_title`, `section`, `content`, `distance`, `channels`, `chunk_ordinals`, `updated_at`), `is_empty`, `match`, `best_distance`, `candidates` per channel, `dropped` per reason, `rerank`, `decisions` (every candidate and its outcome), `duplicate_version_warnings` and `model_context` - the JSON the model would read. A member gets `403`. Metered like a search.
- **Knowledge settings** (`GET`/`PATCH /knowledge/settings`): `{hybrid, rerank, confidence_tiers, number_grounding (off|observe|correct|strict), pre_retrieval, parallel_sentiment}`, each optional; `null` clears an override. Answers `{overrides, effective}`. An unknown field or value is `422`.
- **`search_knowledge` grant scope** (`PUT /agents/{id}/tools/search_knowledge`): `config: {"knowledge_base_ids": [...]}`; an empty list, an unknown or foreign id, or another key is `422`.
- **Listings are cursor-paged** (RV-13): `limit` and `cursor`, newest first; the next page's cursor, when there is one, is in the `X-Next-Cursor` header. `GET /knowledge/documents/{id}/similar` lists the likely older versions of a document (same source key, title or filename) for a "replace existing?" prompt.
- **`DocumentRead` adds** `source_key`, `extraction_warnings` (codes and counts of lines the PDF extraction may have re-ordered - re-upload to fix), `valid_from`, `valid_until`, `supersedes_document_id`, `original_available` and, on a resubmission, `metadata_updated`. A document outside its `valid_from`/`valid_until` window is never retrieved. `byte_size` is the size of the uploaded file, not of its base64 text.
- **Formats** (RQ-21): `source` is `text`, `markdown`, `pdf`, `csv`, `xlsx`, `docx` or `html`. PDF, XLSX and DOCX travel as base64 in the JSON body; CSV and HTML as text. A CSV or XLSX catalogue is indexed one row per passage (`Column: value; …`, the header repeated in each), up to 1,000 rows and 50 columns, cells of up to 2,000 characters; a workbook up to 20 sheets. A formula cell is stored as its formula, never evaluated. XLSX, DOCX and HTML are parsed in the sandboxed child process. Past a limit: `422 document_limit_exceeded`, with the limit in the message - never truncated. Bytes that are not the declared format (an `.xlsx` that is a Word file, a CSV that is a zip, an old binary `.xls`): `422 document_format_mismatch`.
- **Multipart upload** (RQ-22): `POST …/documents/upload` (form fields `file`, `title`, and optionally `source`, `source_key`, `valid_from`, `valid_until`, `supersedes_document_id`; `?replace=true`) and `PUT /knowledge/documents/{id}/content/upload` (`file`, optional `source`, `title`) take the same limits and give the same answers as the JSON routes. `source` defaults to the file's extension (`.csv`, `.xlsx`, `.docx`, `.html`/`.htm`, `.pdf`, `.md`), else text. A file larger than any document may be (300 KB for binary formats, 1,600 KB for text) is `413 document_too_large`. The base64 JSON routes are unchanged.
- **Knowledge-gap report** (RQ-27, ADR-183): `GET /knowledge/gaps?days=30&limit=50` answers `{days, gaps: [{query, language, searches, best_distance, last_asked_at}]}`, the most-asked queries the agent searched with and found nothing for in this workspace (the model's query, never a customer's message), `days` 1 .. 90. `404` while the report is off, which is the default until the Privacy audit.
- **A document read never returns the extracted text.** It reports what was ingested — status, chunk count, size, failure reason. The API is not a document store.


**What a document may be (FEB-38, ADR-200).** `GET /knowledge/limits` answers, per source (`text`, `markdown`, `pdf`, `csv`, `xlsx`, `docx`, `html`), its `extensions`, `media_types` and `max_bytes`, plus `max_request_bytes` (the multipart body cap, `MAX_DOCUMENT_REQUEST_BYTES`, 5 MiB by default), `max_pdf_pages`, `max_characters` (a text document) and `max_title_length`. Read from the objects the upload checks (`document_formats.max_upload_bytes`, its extension table, the two `limits.py`), so a screen's pre-check is the server's own rule: today a PDF, workbook or Word file is refused above 300,000 bytes and a text, Markdown, CSV or HTML file above 1,600,000.

**The next page from a browser (FEB-39).** `GET /knowledge/bases` and `GET /knowledge/bases/{id}/documents` answer their next page in `X-Next-Cursor`; it is in the CORS `Access-Control-Expose-Headers` beside the request-id header, so a page on an allowed origin can read it.
## Leads

**Status: Implemented.** Full behaviour in [CRM.md](CRM.md).

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/v1/leads` | Any workspace member |
| POST | `/api/v1/leads` | Any workspace member (`201`) |
| GET | `/api/v1/leads/statistics` | Admin or owner |
| GET | `/api/v1/leads/{lead_id}` | Any workspace member |
| PATCH | `/api/v1/leads/{lead_id}` | Any workspace member |
| POST | `/api/v1/leads/{lead_id}/status` | Any workspace member |
| POST | `/api/v1/leads/{lead_id}/assignment` | Admin or owner |
| POST | `/api/v1/leads/{lead_id}/score` | Any workspace member |
| GET | `/api/v1/leads/{lead_id}/notes` | Any workspace member |
| POST | `/api/v1/leads/{lead_id}/notes` | Any workspace member (`201`) |
| GET | `/api/v1/leads/{lead_id}/activity` | Any workspace member |

Working a pipeline is open to any member. Assignment and the workspace-wide statistics view require an administrator: handing someone a deal and reading across every rep's pipeline are management actions. That is a different line from the one on conversations, where any member may assign, because grabbing an unanswered conversation is triage.

Listing filters by `status`, `source`, `assigned_to_id`, `unassigned`, `tag`, `search`, `contact_id` and `conversation_id`. `status`, `source` and `tag` repeat for multiple values. Filters intersect. Paged by cursor.

Four behaviours worth knowing:

- **`PATCH` distinguishes an omitted field from an explicit null.** Omitting a field leaves it alone; sending `null` clears it. Anything touched becomes human-verified and is then protected from AI extraction — including a field you deliberately cleared.
- **Creating a second lead for a customer who already has an open one answers `409`.** One opportunity, one record; close the first or update it. A customer whose lead is `won` or `lost` can start a new one.
- **An illegal status move answers `422 lead_status_transition_not_allowed`.** `next_statuses` on every lead lists the moves allowed from where it stands, in pipeline order, so an interface offers those and never copies the graph. The permitted transitions are a graph, not a free-for-all — see [CRM.md](CRM.md). Setting the status a lead already has succeeds and changes nothing, so a retry is safe.
- **`human_verified_fields` is returned on every lead.** It names the fields an agent will not overwrite, so an interface can show which values are pinned.

## Follow-ups

**Status: Implemented.** Full behaviour in [CRM.md](CRM.md).

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/v1/follow-ups` | Any workspace member |
| POST | `/api/v1/follow-ups` | Any workspace member (`201`) |
| GET | `/api/v1/follow-ups/{follow_up_id}` | Any workspace member |
| POST | `/api/v1/follow-ups/{follow_up_id}/cancel` | Any workspace member |

Open to any member on purpose: a follow-up is a message to a customer someone is already handling, and requiring an administrator to stop one would mean the person watching the conversation cannot cancel a nudge they can see has become wrong.

Listing filters by `status` (repeatable), `conversation_id` and `lead_id`, paged by cursor.

Four behaviours worth knowing:

- **Supply exactly one of `delay_minutes` or `scheduled_at`.** Both, or neither, answers `422`. Accepting both would leave the server silently choosing. `scheduled_at` must carry a UTC offset; a naive time is `422`.
- **A follow-up already being sent cannot be changed.** Rescheduling or cancelling it answers `409` with code `dispatch_in_progress`; the row then ends `sent` or `failed`. `lead_id` must be this workspace's lead of the conversation's customer (another workspace's or a nonexistent one is `404`, another customer's `422`).
- **Supply a `body`, a template, or both.** A template needs both `template_name` and `template_language`; half a template answers `422`.
- **Scheduling a second follow-up on one conversation replaces the first.** It answers `201` either way, and there is no route that edits one in place.
- **Cancelling one already sent or cancelled succeeds and changes nothing.** Losing that race is not the caller's mistake.
- **A follow-up may wait without failing** (FLIM-01, FQH-01). `requested_at` is the time asked for and never moves; `scheduled_at` is when it is due now; `deferred_reason` says why they differ: `portfolio_limit` (a template follow-up at 100 % of Meta's limit) or `quiet_hours` (a template follow-up - the customer's window closed - inside the workspace's quiet hours). No attempt is spent. `due_at_local` and `requested_at_local` are the two times in the workspace's zone. A free-form follow-up inside the customer's window is sent at its time, day or night.

There is no endpoint that sends a follow-up now. Sending is the worker's job, and "send this immediately" is just a message — use `POST /conversations/{id}/messages`.

## Templates

**Status: Implemented.** Full behaviour in [CAMPAIGNS.md](CAMPAIGNS.md).

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/v1/templates` | Any workspace member |
| GET | `/api/v1/templates/{template_id}` | Any workspace member |
| POST | `/api/v1/templates/sync?account_id=...` | Owner or admin |
| PUT | `/api/v1/templates/{template_id}/opt-out-payloads` | Owner or admin |

Listing filters by `account_id`, `status` and `category`. Not cursor-paged, unlike conversations or leads: a WhatsApp Business account holds tens of templates, and Meta caps how many a business may have.

- **There is no route that creates, edits or deletes a template.** Approval belongs to Meta; one written here would be a local fiction that fails at send time.
- **Sync is synchronous and returns what changed** — `created`, `updated`, `withdrawn`. A workspace approves a template and then wants to use it, so an answer it can see beats a job it must wait for.
- **A template that has vanished from Meta becomes `disabled`, not deleted.** A campaign may reference it, and its `rejection_reason` is where the workspace reads why it stopped working.
- **Only `approved` may be sent.** A status Meta introduces later lands on `unknown`, which is not sendable.
- **`opt-out-payloads` marks which quick-reply payloads mean "stop marketing messages"** (`{"payloads": [...]}`; an empty list removes the marks). A tap carrying one opts the customer out whatever the button's words say, on the number the template belongs to (ADR-124). The template read carries `opt_out_payloads`.
- **An authentication template is refused (`422`) for a conversation pinned to a business-scoped id**: Meta cannot deliver one there (OMNI-054).

## Campaigns

**Status: Implemented.** Full behaviour in [CAMPAIGNS.md](CAMPAIGNS.md).

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/v1/campaigns` | Any workspace member |
| POST | `/api/v1/campaigns` | Owner or admin (`201`) |
| POST | `/api/v1/campaigns/audience/preview` | Owner or admin |
| POST | `/api/v1/campaigns/header-media` | Owner or admin (`201`, multipart `file`) |
| GET | `/api/v1/campaigns/header-media/{asset_id}` | Any workspace member |
| GET | `/api/v1/campaigns/header-media/{asset_id}/file` | Any workspace member |
| GET | `/api/v1/campaigns/{campaign_id}` | Any workspace member |
| POST | `/api/v1/campaigns/{campaign_id}/audience` | Owner or admin |
| POST | `/api/v1/campaigns/{campaign_id}/schedule` | Owner or admin |
| POST | `/api/v1/campaigns/{campaign_id}/pause` | Owner or admin |
| POST | `/api/v1/campaigns/{campaign_id}/cancel` | Owner or admin |
| GET | `/api/v1/campaigns/{campaign_id}/statistics` | Any workspace member |
| GET | `/api/v1/campaigns/{campaign_id}/recipients` | Any workspace member |
| PATCH | `/api/v1/campaigns/{campaign_id}` | Owner or admin; drafts only, `If-Match` |
| DELETE | `/api/v1/campaigns/{campaign_id}` | Owner or admin (`204`); drafts nobody was sent |
| POST | `/api/v1/campaigns/{campaign_id}/duplicate` | Owner or admin (`201`) |
| GET | `/api/v1/campaigns/{campaign_id}/activity` | Any workspace member |
| POST | `/api/v1/campaigns/{campaign_id}/preview-messages` | Owner or admin |
| GET | `/api/v1/campaigns/{campaign_id}/delivery-plan` | Owner or admin |
| GET | `/api/v1/campaigns/{campaign_id}/cost-estimate` | Owner or admin |
| POST | `/api/v1/campaigns/{campaign_id}/test-send` | Owner or admin (`201`, the message) |
| GET | `/api/v1/campaigns/{campaign_id}/recipients/export.csv` | Owner or admin |
| GET | `/api/v1/campaigns/summary` | Any workspace member |
| GET | `/api/v1/campaigns/progress?ids=` | Any workspace member |
| GET | `/api/v1/campaign-segments` | Any workspace member |
| GET | `/api/v1/campaign-segments/{segment_id}` | Any workspace member |
| POST | `/api/v1/campaign-segments` | Owner or admin (`201`) |
| PATCH | `/api/v1/campaign-segments/{segment_id}` | Owner or admin; `If-Match` |
| DELETE | `/api/v1/campaign-segments/{segment_id}` | Owner or admin (`204`) |

All of these share the campaign rate bucket (`RATE_LIMIT_CAMPAIGN_PER_MINUTE`, 30 a minute with templates).

Reading is ordinary inbox work. Composing, targeting and starting take an administrator: a campaign writes to thousands of customers at once and is the least reversible thing the platform does.

Behaviours worth knowing:

- **There is no `body` field, and no way to name a phone number.** A campaign sends an approved template to contacts who already have a conversation on the sending number. Both absences are the compliance boundary — see [ADR-025](../DECISIONS.md).
- **Every parameter the template needs, or `422`.** `variables` (the body's, in placeholder order), `header_variables` (a text header's) and `button_parameters` (`[{"index", "value"}]` - a dynamic URL's suffix or a copy code) are checked against the template's stored components at composition (CMP-05). Stable codes: `template_parameters` (missing or extra, the component named), `template_not_synced` (no components known - sync first), `template_unsupported` (a LOCATION or GIF header, or an unfillable button). Only `MARKETING` templates (`template_category`, CMP-09).
- **A media header takes a header file** (ADR-144). Upload it first: `POST /campaigns/header-media` (multipart `file`) answers `{id, kind, mime_type, size_bytes, filename, sha256, created_at}`; then compose with `header_media_id`. The file's own bytes decide `kind` - `image` (JPEG, PNG; at most 5 MB), `video` (MP4, 3GPP; 16 MB), `document` (PDF; 16 MB, with its name as `filename`) - whatever the browser said. Refusals: `422 header_media_type` (another type), `422 header_media_too_large` (Meta's limit for the kind; the route's own 16 MB cap answers `422` within a chunk), `402` (no storage left - it counts against the workspace's storage), `403` for a member, `404` for another workspace's file. At composition: an IMAGE / VIDEO / DOCUMENT template without a file, or with a file of another kind, and a TEXT-header template given one, are `422 template_parameters` naming the header; a file not stored is `422 header_media_not_stored` (also at schedule). Nothing changes the file once composed. `CampaignRead.header_media` shows `{id, kind, mime_type, size_bytes, filename, created_at}` or null - never Meta's id, a storage key or a link. `GET .../file` streams the bytes as an attachment with `nosniff`.
- **`scheduled_at` needs a UTC offset** (`2026-10-20T10:00:00+03:00`); one without is refused `422 scheduled_at_needs_offset` (CMP-15).
- **Scheduling reserves the campaign allowance** for the whole audience, counting other live campaigns, under the workspace's lock: `402 plan_limit_exceeded`, or `402 channel_not_in_plan` when the plan in force excludes the campaign's channel (CMP-03, CMP-24).
- **`status_reason`** on a paused or failed campaign is a closed code (`workspace_suspended`, `template_withdrawn`, `credential_refused`, `header_media_unavailable`, `header_media_refused`, ...; docs/CAMPAIGNS.md).
- **Recipients** are paged by `cursor` (`next_cursor`), filtered by `status` and `reason`; each carries `reason_code` and `participant_identity_id` (CMP-13). Statistics carry `failed_after_send` (CMP-10).
- **An audience can only be set on a draft.** Rebuilding a part-sent list would duplicate some people and drop others. Checked under the campaign's row lock: a materialisation racing a schedule is refused `422` once the campaign is scheduled (CMP-04).
- **Scheduling with no `scheduled_at` means now**, and still returns immediately: the worker sends, so no request is held open behind a broadcast.
- **`pause` and `cancel` are different.** Paused is resumable — schedule again. Cancelled is final, and what was sent stays sent.
- **Lifecycle changes are named transitions.** There is no `PATCH` that sets `status`; `PATCH` edits a draft's composition (below).

The campaigns page (ADR-145..ADR-150; the element-by-element contract is
[CAMPAIGNS_PAGE_CONTRACT.md](CAMPAIGNS_PAGE_CONTRACT.md)):

- **Times in two zones.** `resumes_at`, `send_until`, the ETA, the plan's days
  and the activity carry a `..._local` twin in the workspace's zone with its
  offset.
- **Waits.** `waiting_reason` (`quiet_hours`, `daily_limit`, `contact_cap`,
  `limit_unknown`) and `resumes_at` on a live campaign that is not sending and
  will by itself. Not a pause.
- **Schedule.** `send_until` (optional, with an offset, after the start: `422
  send_until_needs_offset`, `422 send_until_before_start`) skips whoever is still
  pending then as `send_window_closed`. A number whose messaging limit was never
  read: `422 messaging_limit_unknown`. The response carries `delivery_plan`
  `{timezone, days: [{local_date, first_send_at(_local), last_send_at(_local),
  recipients}], first_send_at, estimated_completion_at, recipients_planned,
  notices, basis}`; nothing is refused because of the plan.
- **Each person's values** (PER-01): `body_parameters` / `header_parameters`
  `[{source, value?, key?, fallback?}]` in place of `variables` /
  `header_variables`, one per placeholder; `source` is `constant`,
  `contact.display_name`, `lead.name`, `lead.interest`, `lead.status`,
  `lead.budget` or `lead.custom_fields` (with `key`). Codes:
  `parameters_conflict` (both forms), `parameter_value_required`,
  `parameter_fallback_required`, `parameter_fallback_too_long`,
  `parameter_key_unknown`, `parameter_source_not_allowed` (a button's source).
  `POST .../preview-messages` `{contact_ids: [<=5]}` -> `{previews: [{contact_id,
  header, body, buttons, fallbacks}]}`; a contact outside the audience `404`.
- **Draft lifecycle.** `PATCH` (`If-Match: "<version>"` or `version`): `409
  campaign_not_editable` unless a draft, `409 campaign_version_conflict`
  (`details.version`), `422 campaign_version_required`; a change to the number,
  template, values or header file answers `audience_cleared: true`. `ETag` is the
  new version. `DELETE`: `409 campaign_not_deletable`. `POST` with
  `Idempotency-Key` (1-128): the same key within a day returns the same draft;
  reused for another body `409 idempotency_key_reused`. `GET /campaigns?q=` (<=
  100) finds names containing it. `CampaignRead` gains `version`,
  `audience_ready`.
- **Activity.** `{items: [{id, action, occurred_at, occurred_at_local, actor:
  {type, id, name}, metadata}], next_cursor}`; actions `created`, `updated`,
  `duplicated_from`, `duplicated_to`, `audience_set`, `scheduled`, `resumed`,
  `paused`, `cancelled`, `deleted`, `waiting`, `completed`, `failed`,
  `test_sent`, `recipients_exported`.
- **Segments.** `{name, description?, rules: {last_inbound_within_days?,
  lead_statuses?}, account_id?}`; contact ids are refused; `409
  segment_name_taken`, `409 segment_limit_reached` (100), `409
  segment_version_conflict`. `segment_id` on audience and preview requests;
  another number's segment `422 segment_account_mismatch`.
- **Test send.** `{contact_id}` -> the message (`origin: campaign_test`); `422
  contact_has_no_conversation`, `422 contact_opted_out`, `409
  campaign_not_testable` (cancelled), `409 portfolio_limit_reached`
  (`details.available_at`), `429 test_send_limit` (`details.reset_at`).
- **Results.** Statistics gain `held`, `replied`, `opted_out_after` and `reasons:
  [{status, reason_code, provider_code, count}]`. `GET /campaigns/summary?from=&to=&account_id=`
  (aware datetimes, else `422 summary_window_needs_offset`; default the last 30
  days from local midnight) -> `{campaigns_by_status, recipients, rates,
  window}`. `GET /campaigns/progress?ids=` (1-20) -> `{items: [{id, status,
  waiting_reason, resumes_at(_local), counts, eta, updated_at}],
  poll_after_seconds}` with an `ETag`; `If-None-Match` -> `304`.
- **Export.** `GET .../recipients/export.csv?status=&reason=` - UTF-8 with a BOM,
  formula cells prefixed `'`; `429 export_limit` (`details.reset_at`) past
  `CAMPAIGN_EXPORTS_PER_HOUR`.
- **Cost.** `GET .../cost-estimate` -> `{label: "estimate", currency, total,
  per_market: [{market, recipients, rate, subtotal}], category, recipients_counted,
  excluded, rate_card, computed_at, reason, assumptions}`; money as exact decimal
  strings; no active rate card -> `total: null`, `reason: no_rate_card`.
- **One marketing message per customer a day** (FREQ-01): a person's manual
  marketing template inside it is `409 contact_frequency_cap`
  (`details.available_at`).

## Contacts

**Status: Implemented.** Finding contacts (also the campaigns page's picker), reading one, the name the team gives it, its consent history and the marketing opt-out (FEB-19, ADR-199). A contact is created by the webhook from what the channel reports; its identities are never typed, edited, merged or deleted, and the one thing a person edits is the name.

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/v1/contacts?q=&account_id=&eligible_for_campaign=&limit=&cursor=` | Any workspace member (PG-07) |
| GET | `/api/v1/contacts/{contact_id}` | Any workspace member |
| PATCH | `/api/v1/contacts/{contact_id}` | Any workspace member. Body `{"name": string \| null}` |
| GET | `/api/v1/contacts/{contact_id}/consent-events?limit=&cursor=` | Any workspace member |
| POST | `/api/v1/contacts/{contact_id}/opt-out` | Any workspace member. Body `{"channel", "source"?}` |
| DELETE | `/api/v1/contacts/{contact_id}/opt-out?channel=` | Owner or admin |

**A contact** reads as `{id, identities: [{id, channel, kind, value}], profile_name, name, display_name, channels, opted_out, opted_out_at, created_at, last_inbound_at}`. `profile_name` is the name the channel gave - customer text, never markup - and is kept current by the webhook; `name` is the one a member gave, or null; `display_name` is the name to show, `name ?? profile_name`, and a conversation's `participant.display_name` follows the same rule. `channels` is the per-channel consent exactly as the opt-out answer writes it; `opted_out` (any channel) and `opted_out_at` (the earliest standing refusal) are a summary for a badge. `last_inbound_at` is the newest customer message on any of the contact's conversations. Another workspace's contact is the same 404 as an unknown id.

**Naming** (`PATCH`): `name` is required - a string (trimmed, at most 200 characters, kept exactly otherwise) or `null` to take it away; empty once trimmed is `422 contact_name_invalid`, and any other key is refused. The same value again changes nothing. A change is one audit entry (`contact_renamed`, with both values) and one `conversation.updated` event per conversation of the contact, its `fields` naming `participant`, so open inboxes re-read who they are talking to. The last write wins.

**The consent history** lists every opt-out and every clear, newest first, 50 a page: `{id, channel, action: opted_out | opt_out_cleared, source, via, by: {user_id, display_name} | null, at, before_history}`. `by` is the member who recorded it (kept by name after they leave) and null when the customer or the provider did. An opt-out older than the history has no stored row: it closes the list as one item with `before_history: true`, no `id`, and the refusal's own time. One customer's conversations are `GET /api/v1/conversations?contact_id=` (below); their leads, `GET /api/v1/leads?contact_id=`.

The picker answers `{items: [{id, display_name, name, wa_id, lead: {id, name, status} | null, last_inbound_at, opted_out_at, eligible_for_campaign, ineligible_reason}], next_cursor}`, newest activity first, at most 50 a page. `display_name` is the name to show and `name` the member-given one. `q` of digits searches the number, otherwise the name - a member's or the channel's - or the active lead's name, with Turkish letters folded as in every name search (the dotted and dotless i are one letter; s-cedilla, soft g, c-cedilla and the umlauts match their plain letter). With `account_id`: contacts with a conversation on that number and whether a campaign from it could reach them; `eligible_for_campaign=true` needs `account_id` (`422 account_required`).

Recording is any member's to do — the person handling the conversation is the one a customer says "stop" to. Clearing takes an administrator, because undoing somebody's own refusal should be deliberate.

- **Recording is idempotent and never moves the timestamp.** The first refusal is the one that counts.
- **A customer whose whole message is a stop word is opted out automatically**, on the inbound path. It does not silence the agent.
- **The opt-out is per channel** ([ADR-131](../DECISIONS.md), superseding ADR-122's person-level opt-out): a STOP on WhatsApp covers every WhatsApp number of the workspace and each way WhatsApp addresses the person, and nothing on Instagram or Messenger; clearing one re-admits that channel alone. The response carries `channels` - one entry per channel the person has an identity or a recorded consent on: `{channel, opted_out, marketing_opt_out_at, opt_out_source, opt_out_via, resumed_at, identities}` - and every identity in `identities` (`{id, channel, kind, value}`). The person-level `marketing_opt_out_at` it used to carry is gone. `wa_id` is deprecated and null for a customer known only by a business-scoped id.

## Usage

**Status: Implemented.** What the workspace consumed, for a window.

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/v1/usage` | Owner or admin |
| GET | `/api/v1/usage/daily` | Owner or admin |

Administrators only, unlike analytics: usage is the input to a bill and to a plan limit, so it sits with billing rather than with the inbox.

- **Both take an optional `since` and `until`**, UTC, half-open `[since, until)`. Given neither, the last thirty days. A window longer than 366 days is refused.
- **The response carries the window it applied**, because a figure without its period is not quotable.
- **`counters`** are the named meters a plan limit is written against, every one present even at zero; **`totals`** is the unabridged list, so a meter added later is visible before anything is renamed to carry it. `messages_received` and `messages_sent` count every channel: WhatsApp's own meters and the channel-neutral `message_received` / `message_sent` fill them together (ADR-131).
- **`/daily` is sparse**: a day on which nothing happened has no point. Filling zeros is the client's job, because only the client knows whether it is drawing bars or a cumulative line. Narrow it with repeated `event_type=`.

## Analytics

**Status: Implemented.** How the workspace is doing, for a window.

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/v1/analytics` | Any workspace member |
| GET | `/api/v1/analytics/conversations/{conversation_id}/events` | Any workspace member |

Open to every member, unlike usage: these are the numbers that tell the people staffing an inbox how the inbox is doing.

- **Rates arrive beside the counts they came from**, never instead of them. A rate alone cannot be checked and hides the difference between nine of ten and nine hundred of a thousand.
- **`average_response_seconds` is null, not zero, when nothing was answered.** Zero would read as instant service. `unanswered` counts the customers still waiting.
- **Every lead status and sentiment label is named even at zero**, so a dashboard renders the column without knowing the vocabulary.
- **`handoffs_by_source`** splits handoffs into the agent asking, a reading escalating, and a colleague taking over — the same total with very different meanings.
- **`by_channel`** (additive) lists, for each channel with activity in the window, `conversations_created`, `messages_received` and `messages_sent` (OMNI-048).
- **A conversation's events answer "why did this end up with a person"**, newest first. Another workspace's id answers `404`.

## Planned tenant endpoints

`/api/v1/billing`.

## Platform

**Status: Implemented** — cross-workspace reporting, invoice administration (recording a payment, voiding an invoice), account enable/disable and the audit-log view. Every read here writes an entry of its own (ADR-095).

Anything here that is not a `GET` also needs a sign-in from the last 15 minutes, or answers `403 recent_sign_in_required`; and each member of staff has 120 requests a minute (SECURITY.md).

| Method | Path | Role |
| --- | --- | --- |
| GET | `/api/v1/platform/overview` | Platform owner or admin |
| GET | `/api/v1/platform/tenants` | Platform owner or admin |
| POST | `/api/v1/platform/tenants/{tenant_id}/suspend` | Platform owner or admin |
| POST | `/api/v1/platform/tenants/{tenant_id}/restore` | Platform owner or admin |
| POST | `/api/v1/platform/tenants/{tenant_id}/ownership` | Platform owner or admin |
| POST | `/api/v1/platform/users/{user_id}/disable` | Platform owner or admin |
| POST | `/api/v1/platform/users/{user_id}/enable` | Platform owner or admin |
| DELETE | `/api/v1/platform/users/{user_id}` | Platform owner or admin |
| POST | `/api/v1/platform/invoices/{invoice_id}/payments` | Platform owner or admin |
| POST | `/api/v1/platform/invoices/{invoice_id}/void` | Platform owner or admin |
| GET | `/api/v1/platform/audit-logs` | Platform owner or admin |

`GET /api/v1/platform/audit-logs` filters by `tenant_id`, `action` (repeatable),
`actor_id`, `since`, `until`, and - for one object's history (ADR-132) -
`target_type` (`topup_product`, `topup_purchase`, `plan`, ...) and `target_id`.
Entries come newest first by `(occurred_at, id)`; the next page is
`before_occurred_at` and `before_id` of the last entry, always together (`422`
otherwise), and no entry is skipped or repeated however many share a timestamp.

**Disabling or deleting an account is a platform action, not a workspace one.** An
account is a global identity, so a tenant administrator able to suspend one could evict
somebody from workspaces that administrator has nothing to do with. Removing a person
from a single workspace is a different operation against a different object:
`DELETE /workspace/members/{user_id}`, which reaches their membership and nothing else.
**No workspace role — owner included — can reach another person's Wasla identity.**

`enable` raises the token version as well as restoring the account, so tokens issued
before a suspension do not come back with it. `DELETE /platform/users/{user_id}` is an
irreversible tombstone and has no `enable` counterpart; it is audited as `user_deleted`
by a `platform_staff` actor, which is what distinguishes it in the trail from somebody
closing their own account through `DELETE /auth/me`.

**The overview counts connections by channel** (`connections_by_channel`:
`{channel: {total, active}}`), beside the WhatsApp-named `whatsapp_numbers` and
`whatsapp_numbers_active`, which keep their meaning. Counts only: no connection,
number or customer identifier is part of any platform response.

**Suspending a workspace is reversible; deleting one is not, and is not on this
surface.** Staff suspend and restore; ending the business relationship is the customer's
decision and lives on `DELETE /workspace`. See *Workspace lifecycle* above.

## Workspace lifecycle

**Status: Implemented.** Creating, updating, transferring, closing — and, for platform
staff, suspending and restoring.

| Method | Path | Who |
| --- | --- | --- |
| POST | `/api/v1/workspaces` | Any verified account |
| GET | `/api/v1/workspace` | Any member |
| PATCH | `/api/v1/workspace` | Owner or admin (address: owner only) |
| POST | `/api/v1/workspace/ownership` | Owner |
| DELETE | `/api/v1/workspace` | Owner |

`PATCH /workspace` also takes `automation_disclosure` - `{en, ar}`, the workspace's own wording of the automation disclosure on channels that require one (ADR-127). A language left out keeps Wasla's wording, `{}` restores both, and an empty string is refused: the obligation is not the workspace's to switch off.

### Creating one

`POST /workspaces` is the only route on this group that does **not** resolve a workspace,
because it is the request that creates one. It takes a `name`, a `slug` and a `timezone`
(required, an IANA name from `GET /timezones`; `422 timezone_unknown`, ADR-145) and nothing
else — no role, no plan, no owner: the caller is the owner because they made it, the plan
is `DEFAULT_PLAN_CODE`, and the status is active. The tenant, the owner membership and
the subscription are one unit of work; a workspace without its owner membership is the
unrecoverable state the whole design exists to prevent.

It exists because **registration was the only way to create a workspace**, and that
stranded Google-first accounts: signing in with Google creates an account and no
workspace (Google supplies no business name, and a slug invented from a display name is a
trap — `SLUG_PATTERN` is strict ASCII and a great many real names are not, ADR-047). Such
a person held a valid session, an empty workspace list and no way forward except being
invited somewhere. The onboarding flow is now: authenticate with Google → the client
asks for a business name → `POST /workspaces` → `POST /auth/workspace` to select it.

The response carries **no token**. Selecting the new workspace is `POST /auth/workspace`,
which re-checks membership and mints an access token with the new `tid`; keeping token
issuance in one place is what stops a second, subtly different path from existing
(ADR-058).

`MAX_OWNED_WORKSPACES_PER_USER` bounds how many live workspaces one account may own —
the route's per-address rate limit bounds the rate, not the total. Deleting one gives the
slot back; being a member of somebody else's costs nothing.

### Transferring ownership

`POST /workspace/ownership` promotes the target to owner and demotes the caller to admin,
atomically. It is a *transfer*, not a promotion: the membership model supports several
owners at once and this does not change that, but a route that only added an owner would
be a role-granting endpoint under a misleading name. The caller keeps administrator
access rather than being ejected — handing over ownership before going on leave should
not cost you the ability to do your job. Leaving entirely is a separate request.

| Case | Answer |
| --- | --- |
| Caller is not an owner | `403` |
| Target is not an active member here | `409 ownership_transfer_invalid`, saying nothing about whether that account exists |
| Target's account is disabled | `409 ownership_transfer_invalid` — an owner who cannot sign in satisfies the invariant while being unable to act on it |
| Target is the caller | `409 ownership_transfer_invalid` |

### Closing one

`DELETE /workspace` is owner-only and requires the workspace's address typed exactly in
`confirmation`, checked server-side. A frontend modal is not a control — this route is
reachable with curl — and a boolean flag is not one either, because anything a client can
send once it can send again by accident. A mismatch is `409
workspace_confirmation_invalid`.

**It is a tombstone, not an erasure.** Twenty-eight tables cascade from `tenants`,
invoices and payments among them, so a hard delete would destroy financial records to
satisfy a button. `deleted_at` is set, every membership is withdrawn, and access ends on
the next request for everybody — authorization re-reads the tenant each time, so nothing
has to expire. The rows stay addressable for the accounting and dispute questions that
arrive after a customer leaves.

**A tombstoned address is never released.** Freeing the slug would let a stranger take
the address a closed business's invitation links, bookmarks and support tickets still
name, and inherit the trust attached to it.

**Nobody's account is deleted** — not the owner's, not any member's — and nobody is
signed out of anything else. A colleague signed in to three workspaces keeps the other
two.

**There is no scheduled purge**, and it is not pretended: this repository has no
deferred-job infrastructure that could run one reliably. Erasure is an operator step in
[RUNBOOK.md](RUNBOOK.md).

**Restoring a deleted workspace is not an API operation** in either direction. Suspension
is the reversible state and belongs to platform staff; deletion is the customer ending
the relationship. Reversing one made in error is a database operation with the
deliberation that implies.

### Suspension

`POST /platform/tenants/{tenant_id}/suspend` and `.../restore` are platform authority.
`TenantStatus.SUSPENDED` existed from the first tenancy migration and nothing ever wrote
it; these are what reach it.

Suspension stops **workspace-scoped** operations — every one of them, because enforcement
is centralised in `get_active_workspace`, which reads `Tenant.is_active` on every
request. A route cannot forget it, and a token minted before the suspension stops working
at once rather than at expiry.

It leaves everything else alone. Memberships, data, subscription and number claims are
untouched, so `restore` returns the workspace to precisely the state it was in. **No
session is revoked**, deliberately: bumping `token_version` would sign those people out of
every *other* workspace they belong to, which punishes the wrong people for a decision
about one workspace. Their account keeps working; this workspace stops.

Restoration is not a general-purpose undo. Somebody an administrator had removed stays
removed; somebody the platform had disabled stays disabled.

Billing is untouched by both — see [BILLING.md](BILLING.md), which states that plainly
because it is the decision most likely to be assumed rather than read.

### Errors

Lifecycle conflicts are `409` with a stable `code`, never `500`. A well-formed request
from an authorized caller that the *state* refuses is not a server error.

| Code | Meaning |
| --- | --- |
| `last_workspace_owner` | Leaving or removal would leave the workspace with no owner |
| `account_owns_workspaces` | The account is the last owner of workspaces listed in `details.workspaces` |
| `ownership_transfer_invalid` | The target is not an eligible active member |
| `workspace_confirmation_invalid` | The typed address does not match |
| `workspace_deleted` | The workspace has been tombstoned |
| `workspace_already_suspended` / `workspace_not_suspended` | The state transition does not apply |
| `workspace_limit_reached` | The account already owns `MAX_OWNED_WORKSPACES_PER_USER` |
| `reauthentication_required` | No usable proof supplied: confirm a password or re-authenticate with Google |
| `reauthentication_unavailable` | The account has no Google identity to re-prove |
| `workspace_orphaned` | The workspace has no active owner; assign one before restoring |
| `workspace_has_owner` | Ownership repair was attempted on a workspace that is not orphaned |
| `workspace_owner_required` | The named person cannot take ownership |
| `member_role_self` | A role change named the caller (FEB-42) |
| `member_role_owner` | A role change named an owner, or asked for ownership - use the ownership transfer |
| `member_role_admin_owner_required` | An administrator tried to change another administrator's role (403) |
| `member_not_active` | A role change named somebody whose access was withdrawn |
| `plan_requires_checkout` | `POST /billing/subscription` or `/subscription/plan` named a plan that must be paid for first (402) |
| `checkout_already_started` | A checkout or top-up checkout repeated an idempotency key; read the payment's status instead |
| `payment_provider_unavailable` | No payment provider is configured (422) |
| `offer_not_open` | A custom plan offer can no longer be accepted or declined |
| `refund_already_requested` | A refund review was already requested for this payment |

## Re-authenticating with Google

| Method | Path | Auth |
| --- | --- | --- |
| POST | `/api/v1/auth/google/reauth/authorize` | Session (verification not required) |
| POST | `/api/v1/auth/google/reauth/callback` | Session (verification not required) |

For a high-risk action - today, closing the account. A Google-only account has
no password to confirm with, and the previous answer was "set one first": secure,
and a poor thing to ask of somebody on their way out.

**It is the linking flow with a different `FlowKind`.** PKCE S256, the nonce, the
single-use server-side state, the browser binding and the fixed redirect URI are
all unchanged. The separate kind is what stops a sign-in flow being completed
here: `login` will enrol a brand-new account, so a callback accepting one as
proof would treat signing in with *any* Google account as authorisation to
delete the account the session belongs to.

**Identity is the Google `sub`, never the email.** The subject that comes back
must resolve to a `user_identities` row belonging to this account. Addresses are
reassignable inside a Workspace domain and a person may hold several, so
controlling a mailbox proves nothing about who linked it.

The callback returns a **proof**, not a deletion:

```
reauthentication_token   opaque, single-use, 5 minutes
```

Stored server-side under its SHA-256 digest, bound to the user and to the
purpose. It grants no session and opens no route; it is useless without the
access token of the account it belongs to. `DELETE /auth/me` consumes it
atomically.

Deleting in the callback would have been fewer moving parts and the wrong shape:
a callback is reached by Google redirecting a *browser*, and a navigation is not
where an irreversible action belongs. It also keeps one deletion path, so
password and Google accounts converge on the same endpoint with the same
effects.

Errors: `404` when Google sign-in is not configured; `409
reauthentication_unavailable` when the account has no Google identity to
re-prove, so a client can fall back to asking for a password; `401` for a failed
authorization, a stale or replayed state, a callback from a browser that did not
start the flow, a flow belonging to a different account, or a Google account
that is not the one linked here - all answering alike, so the endpoint cannot be
used to discover which Google account is attached to which Wasla account.

## Closing an account

`DELETE /auth/me` — the same resource `GET /auth/me` describes, the authenticated
account. There is **no `user_id` in the request**, which is what distinguishes it from
`DELETE /platform/users/{user_id}`: the target is always the caller, and a field that
could name somebody else would make this a global user-deletion endpoint with a guard in
front of it. Extra fields are rejected rather than ignored, so smuggling one is a `422`.

**Proof beyond the session is required, and either kind will do.** A session is not
proof: a stolen access token *is* a session, and this is the one action that cannot be
undone.

| Field | For |
| --- | --- |
| `current_password` | An account that has a password |
| `reauthentication_token` | An account with a linked Google identity — the single-use proof from `POST /auth/google/reauth/callback` |

**Either, never both.** Requiring both from an account that has both would be step-up
MFA, which is a product decision nobody has made, and it would make the more securely
configured account the harder one to close. Neither supplied is `409
reauthentication_required`, which names the thing to go and do rather than the thing
that is missing.

A "recent authentication" check on its own is deliberately *not* accepted: an access
token is at most fifteen minutes old by construction, so requiring recency of one
asserts something already true, and a refresh token mints fresh ones for a fortnight
without anybody proving anything.

**Owned workspaces are resolved first.** If the caller is the last active owner of any
live workspace, the answer is `409 account_owns_workspaces` carrying those workspaces —
and only those; nothing about a tenant the caller does not belong to appears. They must
transfer ownership or delete each one first. An already-deleted workspace does not count,
so somebody who has already wound their business down is not trapped.

On success: every session ends, every membership is withdrawn (revoked, not deleted, so
the trail keeps who left and when), the identity is tombstoned, and neither a password
nor Google will open it again — the federated identity row is deliberately **kept**, so
`GoogleAuthService` finds it, sees `deleted_at` and refuses, rather than the subject being
freed to create a new account on an address the tombstone still holds. The address is not
released. Nobody else's account is touched.

### Removing a member

`DELETE /workspace/members/{user_id}` is guarded by the workspace dependency rather than by the admin one, and that is deliberate: leaving needs no permission, so a member must be able to call it on themselves. A dependency is evaluated before the path parameter is bound, so it cannot tell "remove my colleague" from "leave" — the role rules therefore live in the service, where the target is known (ADR-038).

| Case | Answer |
| --- | --- |
| Removing yourself | Allowed at any role |
| Removing somebody else | Owner or admin only, otherwise `403` |
| An admin removing an owner | `403` — otherwise an administrator promotes themselves by subtraction |
| Removing the last active owner, including yourself | `409` — a workspace with no owner has nobody who can invite one |
| Somebody already removed | `409`, so a caller looking at a stale roster sees it refreshed |
| Somebody who is not a member here | `422`, saying nothing about whether they exist elsewhere |

Revocation takes effect on the **next request**: authorization loads the membership every time rather than trusting the token. It does not touch the person's account, their sessions, or their other workspaces — being removed from one company is not a reason to be signed out of another.

Readmission reuses the same membership row, so the removal and the return are both visible on one record, and it counts against the plan's seat limit exactly as an invitation does.

**Every invitation read says who sent it and when (FEB-44).** `InvitationResponse` carries `created_at` and `invited_by {user_id, full_name, email}` - the same facts the member list shows any member - or `null` when the row names nobody or that account has been closed (a closed account's kept address is never read back). The senders of a list are read in one statement. The public accept answer does not carry the sender.

### Changing a member's role

`PATCH /workspace/members/{user_id}` with `{"role": "member" | "tenant_admin"}` (FEB-42, ADR-202). Owner is not a value: ownership is handed over through the transfer, where the last-owner rule lives.

| Case | Answer |
| --- | --- |
| An owner changes a member's or an administrator's role | `200`, the row as it now stands |
| An administrator makes a member an administrator | `200` - the authority an administrator already has at invitation and reinstatement |
| An administrator turns an administrator into a member | `403 member_role_admin_owner_required` |
| Anybody names themselves | `409 member_role_self` |
| The target is an owner | `409 member_role_owner` |
| The target's access was withdrawn | `409 member_not_active` |
| Somebody who is not a member here | `422`, as removal answers |
| The role they already hold | `200`, unchanged, nothing audited |
| A member calls it | `403` |

Each change is audited as `member_role_changed` with `{"from", "to"}`. It takes effect on the person's next request - authorization reads the membership every time - so no token is revoked and no event is published. It takes no seat and frees none.

### Connecting a WhatsApp number

`POST /whatsapp/accounts` requires an `access_token` and verifies it against Meta for the `phone_number_id` being claimed before writing anything (ADR-037). `waba_id` is optional and checked rather than trusted; `display_phone_number` is no longer accepted, because it comes back from Meta. See [WHATSAPP.md](WHATSAPP.md) for the failure table.

Platform authority is a property of the user, not of a membership. Owning a workspace grants nothing here, and holding a platform role grants nothing inside a workspace — a platform administrator reading these figures still cannot open a customer's inbox.

- **Writes are the exception and each one is argued.** Recording a payment asserts that somebody saw money arrive; voiding an invoice withdraws one that should not have been issued; enabling, disabling and deleting an account act on a *global* identity, which is why they are platform authority; and suspending or restoring a workspace stops or resumes service for somebody else's business. All are audited, and platform staff are not exempt from the trail.
- **Force-deleting a customer's workspace is still absent, now deliberately.** Ending the relationship is the customer's decision (`DELETE /workspace`). Staff who genuinely must remove one are doing something that deserves a runbook rather than a button — see [RUNBOOK.md](RUNBOOK.md).
- **No revenue figures**, and none until there are subscriptions to compute them from. A plausible zero is worse than an absent field.
- **`/tenants` uses offset paging**, unlike the cursors elsewhere: the list is sorted by name and searched by hand, so an operator wants page three of forty results rather than a stable feed. `total` is the number matching the filter. `search` matches name or address and is escaped, so `%` finds a workspace called "100%" rather than everything.
- **Each row carries the same counters that workspace sees on its own `/usage`**, so an operator and a customer quote the same number.

## Platform billing

`/api/v1/platform/billing`. The procedures are in
[BILLING_OPERATIONS.md](BILLING_OPERATIONS.md). Every route requires
`PLATFORM_OWNER` or `PLATFORM_ADMIN`; `DELETE /plans/{id}` and
`DELETE /topups/{id}` require `PLATFORM_OWNER`. Every write takes a `reason` and the `expected_revision` (or
`expected_version`) it was based on, answers `409` if that is stale, and is
audited with actor, role, reason, before and after. Lists are offset-paged:
`limit` (maximum 100), `offset`, `total`. No response carries a secret, a card
token or a raw provider payload.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/features` | The entitlement keys, their units and how each is enforced: `channel_connections` (enforced, concurrency-safe), `allowed_channel_types` (`kind: channel_policy`), and the retired `whatsapp_numbers` (`kind: retired`, `replaced_by: channel_connections`). `topup_eligible` marks the seven keys a top-up, grant or custom plan's top-up can raise |
| GET | `/channel-types` | The channel vocabulary a plan, product or grant may name: `channel`, `operable` (this deployment registered an adapter) and `state` (`operational`, `paused`, `unavailable`) |
| GET | `/plans` | The catalogue, with the current and latest version and subscriber counts; `?scope=tenant&tenant_id=` lists one company's custom plans |
| POST | `/plans` | Create a plan and its version 1 |
| GET | `/plans/{plan_id}` | One plan |
| PATCH | `/plans/{plan_id}` | Name, description, visibility, order |
| POST | `/plans/{plan_id}/activate` | Offer it to new customers |
| POST | `/plans/{plan_id}/deactivate` | Stop offering it; existing subscribers keep it |
| DELETE | `/plans/{plan_id}` | Delete a plan nothing has referenced (owner only) |
| GET | `/plans/{plan_id}/versions` | Every version, with subscribers per version |
| POST | `/plans/{plan_id}/versions` | Publish new terms for new customers. `allowed_channel_types` is required beside the limits; `whatsapp_numbers` is refused (`422`) - channel capacity is `channel_connections` |
| POST | `/plans/{plan_id}/versions/preview` | What publishing would mean; writes nothing. Per limit, `workspaces_above_new_limit`; for the channel types, what is `removed` and `added` and `workspaces_holding_a_removed_type` |
| POST | `/plans/{plan_id}/migrations` | Count (`confirm: false`) or schedule (`confirm: true`) a cohort move at next renewal; each subscriber keeps their billing term, and a target not sold on a term in use is `422` |
| GET | `/plan-versions/{version_id}` | One version: its limits and every price it has had, retired ones marked |
| GET | `/plan-versions/{version_id}/prices` | Its price history with what still names each price; `?active=true` is what new customers can choose |
| POST | `/plan-versions/{version_id}/prices` | Publish a monthly or yearly price for the version - one code path for both, standard or custom plan (`201`) |
| GET | `/prices/{price_id}` | One price, with subscriber, scheduled-change, invoice and offer counts |
| POST | `/prices/{price_id}/retire` | Stop selling it to new customers; its subscribers keep renewing at it. Never deletes |
| PATCH | `/prices/{price_id}` | Always `409`: a price is immutable - retire it and create another |
| GET | `/subscriptions` | Filter by workspace, plan, status, renewal window, `billing_interval`, `plan_price_id`, `plan_version_id` (exact: the subscribers on one version); each row shows the billing term and the usage cycle apart |
| GET | `/subscriptions/{id}` | One subscription |
| GET | `/subscriptions/{id}/timeline` | Its audit, invoices and payments in order |
| POST | `/subscriptions/{id}/change-plan` | `next_renewal`, or `now` with a named financial basis, at `plan_price_id` (default: the version's monthly price) |
| POST | `/subscriptions/{id}/cancel` | At period end, or `immediately` |
| POST | `/subscriptions/{id}/resume` | Undo a pending cancellation |
| GET | `/invoices` | Filter by workspace, subscription, status, purpose, plan, dates |
| GET | `/invoices/{id}` | One invoice |
| POST | `/invoices/{id}/payments` | Record a manual payment, settled like any other |
| POST | `/invoices/{id}/void` | Withdraw an invoice with an explicit subscription policy |
| GET | `/payments` | Filter by workspace, status, provider |
| GET | `/payments/{id}` | Provider facts: transaction, order, intention, integration, mode |
| POST | `/payments/{id}/refund` | Full or partial refund; confirmed only by a signed callback |
| GET | `/reconciliation` | What needs attention, counted by category |
| POST | `/reconciliation/{payment_id}/run` | Ask the provider about one payment now; never charges |
| GET | `/incidents` | Durable billing incidents |
| POST | `/incidents/{id}/resolve` | Close one with an audited note |
| GET | `/tenants/{tenant_id}/summary` | One company's billing in one read: plan, version, custom flag, period, renewal, the seven keys broken down - AI turns `used`, `held` and by channel, channel capacity by slot and active connections by channel - its latest capacity reduction and grace end, live top-ups, recent invoices, payments, incidents and timeline |
| POST | `/tenants/{tenant_id}/custom-plan/preview` | What a custom plan would mean for the company; writes nothing |
| POST | `/tenants/{tenant_id}/custom-plan` | Create a `tenant`-scoped plan and version 1, optionally assign it now or at renewal (ADR-113); `financial_basis: customer_checkout` makes an offer instead (ADR-114) |
| GET | `/tenants/{tenant_id}/custom-offers` | Every custom plan offer made to the company |
| POST | `/tenants/{tenant_id}/custom-offers` | Offer one **price** (`plan_price_id`, monthly or yearly) of the company's own custom plan; grants nothing. `plan_version_id` alone is accepted only for a version with one active price |
| POST | `/custom-offers/{offer_id}/cancel` | Withdraw an open offer (`expected_revision`, `reason`) |
| POST | `/tenants/{tenant_id}/topups/grant` | Complimentary allowance until the period ends; no invoice or payment. For `channel_connections`, an optional `channel_type`; `422` for a channel the company's plan does not include |
| GET | `/topups` | Top-up products, filtered by scope, workspace, key, `channel_type`, activity, `code` (exact, any case) and `search` (code or name, any case, 1-50 characters, `%` and `_` literal) |
| POST | `/topups` | Create a product (global or for one company). For `channel_connections`: `channel_type` (omit for a general slot) and `eligible_plan_codes` (omit or `[]` for every plan); `price` may be omitted, leaving the product inactive |
| GET | `/topups/{topup_id}` | One product, with how many purchases name it |
| PATCH | `/topups/{topup_id}` | Price, quantity, name, visibility, channel type, eligible plans - for new purchases |
| POST | `/topups/{topup_id}/activate` | Offer it (again); `409` while it has no price |
| POST | `/topups/{topup_id}/deactivate` | Stop new purchases; nobody's purchase changes |
| DELETE | `/topups/{topup_id}` | Delete a product nobody bought (owner only) |
| GET | `/topup-purchases` | Purchases and grants, filtered by workspace, status, source, key, `channel_type`. A withdrawn grant carries `withdrawn_at`, `withdrawn_by`, `withdrawal_reason` |
| GET | `/topup-purchases/{purchase_id}` | One purchase or grant |
| POST | `/topup-purchases/{purchase_id}/refund-review` | Keep or withdraw a refunded top-up; withdrawal deletes nothing |
| POST | `/topup-purchases/{purchase_id}/withdraw` | Take a platform grant back now (ADR-132). Body: `tenant_id` (must be the grant's workspace, else `404`), `reason`, `expected_revision`. Answers the purchase, `effective_limit_before` / `_after` and the capacity `reduction` the workspace is now in, if any. `409` for a paid purchase, a stale revision, or a grant that no longer counts. Never disables a connection itself: slots left short open a `grant_withdrawn` reduction with the 7-day grace |
| GET | `/capacity-reductions` | Every workspace's capacity reductions, the grace ending soonest first. Filters: `status` and `cause` (repeatable), `tenant_id`, `grace_ends_before` (exclusive), `grace_ends_after` (inclusive). Each row: workspace name, cause, status, dates, target, `active_now`, `would_be_disabled_count`, `topup_purchase_id` |
| GET | `/capacity-reductions/{reduction_id}` | One reduction, plus `kept_connection_ids`, `disabled_connection_ids` and, while open, the owner's `preselected` and the `automatic_fallback` preview the owner's capacity page shows |
| GET | `/tenants/{tenant_id}/capacity-reductions` | One workspace's reductions, newest first |
| GET | `/tenants/{tenant_id}/channel-capacity` | Exactly the workspace's `GET /billing/channel-capacity`, computed by the same code |
| GET | `/tenants/{tenant_id}/channel-connections` | Exactly the workspace's `GET /channel-connections` (`?channel=`); no credential |

### Plan prices (ADR-116)

A plan version is one set of entitlements; its prices are how often and how
much a customer pays for them. Publishing a yearly price for Business v4 does
not copy v4:

```
POST /api/v1/platform/billing/plan-versions/{version_id}/prices
  {"billing_interval": "yearly", "interval_count": 1, "amount": "2990.00",
   "currency": "EGP", "reason": "Annual pricing."}
  -> 201 {"id": "...", "plan_version_id": "...", "billing_interval": "yearly",
          "interval_count": 1, "amount": "2990.00", "currency": "EGP", "active": true,
          "created_at": "...", "retired_at": null, "references": {...}}

POST /api/v1/platform/billing/prices/{price_id}/retire   {"reason": "Annual price rises."}
  -> 200 {..., "active": false, "retired_at": "...", "references": {"subscriptions": 12, ...}}
```

`billing_interval` is `monthly` or `yearly` (`month` and `year` are accepted);
`interval_count` must be `1` - a quarterly or two-year term is modelled but not
sold. Refused: an amount of zero or less, an unsupported currency or term
(`422`); a free version, a retired plan or a version a newer one has replaced
(`422`); a second active price for the same term (`409`). Changing a price is
**retire, then create**: existing subscribers stay on the retired price until
an operator migrates them, and an open checkout settles at the price it was
opened at.

`POST /plans` and `POST /plans/{id}/versions` take either the earlier
`price` + `interval`, or `prices: [{"billing_interval": "monthly", "amount":
"299.00"}, {"billing_interval": "yearly", "amount": "2990.00"}]` - monthly
only, yearly only, both, or `[]` for a free version. The custom-plan form takes
the same `prices` and a `selected_billing_interval` naming the one the offer or
assignment uses:

```
POST /api/v1/platform/billing/tenants/{tenant_id}/custom-plan
  {"code": "abc-enterprise", "name": "Enterprise Custom",
   "prices": [{"billing_interval": "monthly", "amount": "2500.00"},
              {"billing_interval": "yearly", "amount": "25000.00"}],
   "selected_billing_interval": "yearly", "financial_basis": "customer_checkout",
   "period_messages": 100000, ..., "reason": "Negotiated terms."}

POST /api/v1/platform/billing/tenants/{tenant_id}/custom-offers
  {"plan_price_id": "<yearly custom price>", "expires_at": "...", "reason": "Enterprise deal."}
```

The customer accepts with `{"idempotency_key"?}` and nothing else: the amount,
currency and yearly term are the offer's price's own.

A custom plan assigned to another company answers `422` with error code
`custom_plan_not_available_for_workspace`. Creating one requires all seven
limits (`null` is unlimited, `0` is none) - `channel_connections` among them,
never `whatsapp_numbers` - and `allowed_channel_types`, a list of channel
labels with no wildcard; a priced one assigned `now` needs a
`financial_basis` of `customer_checkout`, `manual_payment` or `complimentary`.

## Platform rate cards

| Method | Path | Role |
| --- | --- | --- |
| POST | `/api/v1/platform/whatsapp-rate-cards?currency=&effective_from=` | Platform staff (`201`, multipart `file`, optional `market_map`) |
| POST | `/api/v1/platform/whatsapp-rate-cards/{card_id}/activate` | Platform staff |
| GET | `/api/v1/platform/whatsapp-rate-cards` | Platform staff |
| GET | `/api/v1/platform/whatsapp-rate-cards/{card_id}` | Platform staff |

Meta's rate card saved as CSV (COST-01, ADR-150): parsed strictly - `422
rate_card_invalid` with `details.line` - stored inactive and answered with every
rate and `changes_from_active`; nothing is priced with it until it is activated.
The optional `market_map` is `calling_code,market` rows; without it Meta's
published regions are used. Rates are exact decimal strings.

## Planned platform endpoints

`/api/v1/platform/tenants/{tenant_id}`, `/api/v1/platform/plans`, `/api/v1/platform/audit-logs`, `/api/v1/platform/system-health`.
