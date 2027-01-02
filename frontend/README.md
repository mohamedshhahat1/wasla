# Wasla frontend

The three browser applications and their shared packages (FRONTEND_PLAN.md; FE-1, ADR-192). Hosting and the browser
session: ADR-189. The API contract they are built from: ADR-191.

```text
apps/marketing   Astro 7, static: /en /ar /fr /tr                       http://localhost:4321
apps/web         Next.js 16: the customer app                            http://localhost:3000
apps/console     Next.js 16: the platform console                        http://localhost:3001
packages/api-client  the typed client generated from openapi.json, ApiError, stream events, query keys
packages/session     the browser half of the S-2 session; the server-only forward signer and headers
packages/ui          tokens.css, fonts, the primitives, Storybook
packages/i18n        catalogues (en, ar, fr, tr), locale negotiation, formatters, i18n:check
packages/config      TypeScript, ESLint (with the workspace's own rules), Prettier, the origins per environment
e2e                  Playwright against FE-0's backend profile
```

Who may import whom is enforced by lint: no app imports another app, packages never import apps, marketing never
imports `session` or `api-client`, `ui` and `i18n` import no other package but `config`.

## Install

Node 24 (`.nvmrc`) and pnpm 12.18.0 through corepack - nothing global:

```bash
corepack enable
pnpm install --frozen-lockfile
```

## Commands

Every build reads `WASLA_ENV` (`development`, `preview` or `production`) and the origins of
`packages/config/origins.js`; set `WASLA_ENV=development` locally.

```text
pnpm turbo run build typecheck lint test i18n:check     the whole pipeline
pnpm generate                                           regenerate schema.d.ts from openapi.json (FE-0's export)
pnpm format / pnpm format:check                         Prettier
pnpm --filter @wasla/web dev                            one app in development (also @wasla/console, @wasla/marketing)
pnpm storybook:build && pnpm storybook:test             Storybook, axe on every story, the RTL keyboard proof
pnpm e2e:local                                          build, start the backend profile, run Playwright, take it down
pnpm build:workers:linux -- --env preview               the Workers' outputs built on Linux in Docker (any machine)
pnpm workers:smoke                                      the built Workers served by workerd: pages 200, session routes 405 / 503
```

### Building the Workers on Windows

OpenNext's build fails on Windows ("Access is denied" on pnpm's links, FEF-04). `pnpm build:workers:linux` runs it in
`node:24.15.0-bookworm-slim` (pinned by digest): `frontend/` is mounted read-only, copied without `node_modules`,
installed from the frozen lockfile inside the container, built (OpenNext for web and console, Astro for marketing), and
only `apps/web/.open-next`, `apps/console/.open-next` and `apps/marketing/dist` are copied back, links dereferenced.
`--env` is `development`, `preview` or `production`; `PUBLIC_*` variables set on the host are passed through. Deploying
stays on the host (`pnpm exec wrangler deploy` in the app's folder): the container never sees wrangler's credentials.

The generated client is regenerated from the committed `packages/api-client/openapi.json`, which the backend exports
(`python -m scripts.export_openapi` at the repository root); CI fails when `schema.d.ts` differs from a regeneration.

## The backend for e2e

`pnpm e2e:local` runs `docker compose -f ../docker-compose.e2e.yml --profile e2e up -d --build` from the repository
root, waits for `GET http://127.0.0.1:8000/health`, runs Playwright, then `down -v` whatever happened. Ports: API 8000
(`WASLA_E2E_API_PORT`), mailbox 8025, fakes 8026 - all on 127.0.0.1. See `../tests/e2e_stack/README.md` for the
accounts, the mailbox and the stack's public test secrets.

The e2e build of the customer app sets `PUBLIC_GOOGLE_ENABLED=true` (the fake Google answers), and its `next start`
on :3000 runs with `SESSION_FORWARD_SECRET` = the stack's public test secret and `WASLA_E2E_ROUTES=1` (the test-only
page `/test-only/session`, and the `X-Wasla-E2E-Client-IP` header that gives each test its own signed address). The
FX-07 test restarts the API and runs last, alone (`stream-restart` project).

## Signing in (FE-2, ADR-193)

The customer app signs in through its own route handlers, `POST /session/{login, register-login, refresh, switch,
logout, logout-all, google/authorize, google/callback}` (`apps/web/app/session/`, logic in
`lib/server/session-handlers.ts`). Each accepts only a same-origin JSON POST with `X-Wasla-Session: 1`, signs its call
to the API with the browser's address, and keeps the refresh token in an HttpOnly cookie (`__Host-wasla_rt`;
`wasla_rt` on plain-HTTP localhost). The page holds the access token in memory only (`lib/session/web-session.ts`).

| Variable                 | Where                    | What                                                      |
| ------------------------ | ------------------------ | --------------------------------------------------------- |
| `SESSION_FORWARD_SECRET` | server (a Worker secret) | the API's value; unset → every session route answers 503  |
| `PUBLIC_GOOGLE_ENABLED`  | build                    | `true` shows "Continue with Google"                       |
| `WASLA_E2E_ROUTES`       | server, development only | `1` enables the test-only page and the e2e address header |

To try it locally: start the e2e profile (`docker compose -f ../docker-compose.e2e.yml --profile e2e up -d --build`
from `frontend/`), build with `WASLA_ENV=development PUBLIC_GOOGLE_ENABLED=true pnpm turbo run build --filter=@wasla/web`,
start with `SESSION_FORWARD_SECRET=e2e-not-a-secret-0123456789abcdef0123456789abcdef pnpm --filter @wasla/web exec next
start -p 3000`, open `http://localhost:3000/signup`, and read the code from `http://127.0.0.1:8025/messages`.

**A suspended workspace on a reload (FEF-24, ADR-197).** When the refresh is refused with `403 workspace_suspended`,
the session is not signed out: `refreshOutcome` (in `@wasla/session`) maps it to the state `workspace-suspended`, the
`/session/refresh` route keeps the cookie (the API does not spend the token on that refusal), and every page but the
auth pages shows GT-03's suspended state with "Check again" (another refresh) and "Sign out". Every other refusal signs
out as before.

## Origins

|           | development             | preview                                       | production (configuration only, FEQ-04) |
| --------- | ----------------------- | --------------------------------------------- | --------------------------------------- |
| API       | `http://localhost:8000` | `https://api.iwasla.tech`                     | `https://api.iwasla.tech`               |
| app       | `http://localhost:3000` | the `wasla-preview-web` workers.dev URL       | `https://app.iwasla.tech`               |
| console   | `http://localhost:3001` | the `wasla-preview-console` workers.dev URL   | `https://console.iwasla.tech`           |
| marketing | `http://localhost:4321` | the `wasla-preview-marketing` workers.dev URL | `https://www.iwasla.tech`               |

## The signed-in app (FE-3, ADR-196)

- **The shell** - `apps/web/app/(app)/layout.tsx` renders `components/app/app-frame.tsx` around every signed-in page:
  FE-2's `PageGate` routes first, then `WorkspaceProvider` (keyed by workspace and session generation) and the
  `AppShell` composite. The auth pages, `/verify` and `/workspaces*` keep FE-2's frame.
- **Navigation** - `apps/web/lib/navigation.ts` is the registry: route, label key, icon, roles, and the page file a
  unit test checks exists. A later stage adds its entry together with its screen; nothing else is drawn.
- **Gates** - `apps/web/lib/gates.ts` is the one rule (facts in, full state and banners out); the facts come from
  `components/app/workspace-context.tsx`: /auth/me, `GET /workspace/gates` (read on entering a workspace and on a
  signal only), the AI allowance, the error codes of any call (one middleware on the session's client) and the
  stream's reasons.
- **The stream** - `apps/web/lib/stream-coordinator.ts`: one leader per browser per workspace (Web Lock
  `wasla-stream-<workspace id>`), frames on a BroadcastChannel of the same name, FE-2's `openEventStream`
  unchanged. **FE-4 plugs in** by replacing the entries of `apps/web/lib/stream-handlers.ts` (typed by the event
  vocabulary) - message.created already invalidates home's conversations.
- **Connect adapters** - `apps/web/lib/channels.ts` `CONNECT_ADAPTERS`: FE-3 registers the assisted WhatsApp form
  (`/channels/connect/whatsapp`); Embedded Signup adds an entry and a component beside it.
- **Walking it locally** - bring FE-0's profile up (`docker compose -f docker-compose.e2e.yml --profile e2e up -d`),
  build the apps with `WASLA_ENV=development` and start the web app (`pnpm --dir apps/web exec next start -p 3000`),
  sign up at http://localhost:3000/signup (the code arrives in the mailbox at http://127.0.0.1:8025/messages), connect a
  number whose id starts with `PNID-E2E` (the fake verifier owns those). The gate states the API cannot reach quickly:
  `docker exec wasla-fe-e2e-api python -m tests.e2e_stack.gate_states trialing|past-due|ai-allowance-used <slug> [days]`.

## The inbox (FE-4, ADR-198)

- **Routes** - `/inbox` and `/inbox/[id]`, both drawn by `apps/web/app/(app)/inbox/layout.tsx` (one screen kept mounted,
  so opening another conversation never drops the tab's pending sends or media). Components in `components/inbox/`,
  rules in `lib/inbox/` (view and URL, composer, send queue, media registry, live rules, time, layout).
- **The invalidation map** - `apps/web/lib/stream-handlers.ts`; the open inbox registers its catch-up and gap reactions
  with `registerInboxHooks`. FE-3's coordinator is unchanged.
- **Media** - `lib/inbox/media.ts` `MediaRegistry` (object URLs, revoked by owner, page hide, sign-out) and `Gate` (three
  fetches at a time); bytes come from the session's client with `parseAs: "blob"`.
- **Walking it locally** - FE-0's profile up and the web app started as above; sign up, connect a `PNID-E2E…` number, then
  make a customer write through the fake webhook: `frontend/e2e/support/fe4.ts` `inbound()` signs the payload with the
  profile's public test secret `e2e-meta-app-secret-NOT-A-SECRET` (`POST http://localhost:8000/api/v1/webhooks/whatsapp`, header
  `X-Hub-Signature-256: sha256=<HMAC-SHA256 of the body>`). The states a few calls cannot reach:
  `docker exec wasla-fe-e2e-api python -m tests.e2e_stack.inbox_states window-closed <conversation id> | templates <slug> |
media <conversation id> pending|failed|unavailable | voice-note <conversation id>`.

## Customers and leads (FE-5, ADR-199)

- **Routes** - `/contacts`, `/contacts/[id]`, `/leads`, `/leads/[id]`. Components in `components/customers/`, rules in
  `lib/customers/` (`view.ts`: what may live in a URL; `lead-form.ts`: the dirty-field PATCH, the budget rule, the bodies
  of a status move and an assignment; `keys.ts`: the query keys). The inbox panel's additions are in
  `components/customers/panel-actions.tsx`.
- **Not live** - these screens read on mount, on window focus and after their own changes; the stream's map is unchanged.
- **Walking it locally** - with FE-0's profile up and a connected number (see the inbox above), a customer's first message
  through the fake webhook makes a contact; open `/contacts`, then the contact. Add a lead with "New lead" on `/leads`,
  or "Create lead" on a contact or in the inbox panel. The states a few calls cannot reach:
  `docker exec wasla-fe-e2e-api python -m tests.e2e_stack.customer_states second-identity <contact id> | agent-lead <lead id> |
old-opt-out <contact id>`.
- **Previews** - `node scripts/build-workers-linux.mjs --env preview` sets `PUBLIC_PREVIEW_NO_API=true`: a preview without an
  API says so instead of "Connection lost". Set it to `false` for a preview that has an API.

## The AI agent and knowledge (FE-6, ADR-200)

`/ai/agents` and `/ai/agents/[id]` (every member reads; owners and administrators edit), `/knowledge` and
`/knowledge/[baseId]` (owners and administrators). Home warns every role until an active agent is the default.

To walk it locally on FE-0's e2e profile (test values only):

```bash
docker compose -f ../docker-compose.e2e.yml --profile e2e up -d
WASLA_E2E_ROUTES=1 pnpm exec turbo run build --filter=@wasla/web
pnpm --dir apps/web exec next start -p 3000
```

Sign up through the app, open **AI agent**, create an agent, **Activate**, **Make default**; open **Knowledge**, create a
base, **Upload** a small `.txt` and watch it go Waiting → Indexing → Ready. Send a customer message containing "price"
through the fake inbound webhook (`tests/e2e_stack/README.md`) and the inbox shows the scripted answer from the
document. Take the profile down with `docker compose -f ../docker-compose.e2e.yml --profile e2e down -v`.

## Team and settings (FE-7, ADR-201)

`/team` and `/team/invitations`, `/settings/workspace`, `/settings/activity`, `/settings/workspace/close` and
`/settings/account`. Every member reads the team; owners and administrators invite, remove and reinstate; the owner hands
over ownership, changes the address and closes the workspace. Everybody has the account page.

Locally on FE-0's e2e profile (test values only): sign up through the app, open **Team → Invitations** and invite an
`@example.com` address in Arabic - the mailbox at `http://127.0.0.1:8025/messages?to=<address>` shows the invitation in
Arabic (`dir="rtl"`). **Account settings → Language** writes the account and this device. **Connect Google** goes
through the fake Google; to choose who the fake signs in, append `&email=<address>` to its authorize address, as the
journeys do. Create two more workspaces, switch to the last one, sign out and sign in: it opens again; suspend it with
the staff account and the oldest active one opens instead. Unit tests: `apps/web/test/fe7-rules.test.ts`; journeys:
`e2e/tests/fe7-team-settings.spec.ts`.

## Connecting with Meta (Embedded Signup, ADR-204)

`/channels/connect/whatsapp-embedded` is the second connect adapter, before the access-token form (which stays). It is
offered only when `GET /api/v1/whatsapp/embedded-signup/config` says `enabled`; the preview Workers have no API, so they
show the form alone.

- **Meta's SDK on one route** - `components/app/channels/embedded-signup.tsx` loads
  `https://connect.facebook.net/en_US/sdk.js` when the route mounts and removes its listener on unmount; the URL lives in
  `lib/embedded-signup.ts` and in one built chunk (`lib/coexistence.ts` holds what the connection page and home need).
  `proxy.ts` widens the CSP on that route alone.
- **The code** is held in a ref, sent once with one Idempotency-Key per flow, retried only on a network failure within
  its five minutes; never in storage, a URL, a query cache or a log.
- **The e2e build** loads the fakes' SDK and trusts their origin: `e2e/scripts/e2e-local.mjs` builds with
  `WASLA_E2E_ROUTES=1` and `WASLA_E2E_META_FAKE_ORIGIN=http://localhost:<fakes port>`; `next.config.ts` inlines it only into
  a development build, every other build inlines `none`. The fake popup (`/meta/popup` on the fakes) posts Meta's
  documented events; its "Account" field gives each journey its own WhatsApp account (`…-W<n>` numbers), so an
  `account_update` injected for one journey touches no other. The fakes' call log is `GET :8026/_meta/calls`.
- **Journeys** - `e2e/tests/es-embedded-signup.spec.ts` (Chromium, desktop and phone).
- The fake Paymob page numbers transactions from one counter per run (FEB-47): two checkouts in the same second no longer
  share an id.

## Answers that land in any order

Requests overlap: something changes while a page loads, a save is answered before a read sent earlier, a button is pressed
twice. Most of it is handled for every screen; a new one keeps to this (paths under `apps/web/`):

- **Reads** - the app's query client (`lib/query-client.ts`) reads once more when something changed during a screen's
  first read. "Load more" is `loadMore(list)` (`lib/load-more.ts`), never a bare `fetchNextPage()`: that drops a refresh on
  its way. What a live event writes into the cache goes through `applyChange` (`lib/apply-change.ts`).
- **What is ready later** - no event says when a document or a customer's file is ready. A screen that shows one waiting
  reads it again until it is, with the steps of `lib/knowledge/poll.ts`.
- **Saves** - `showSaved` shows what a save answered, and the saves of one record wait for each other with
  `scope: inTurn(key)`; what a save sends is decided at the press, `mutate(body)` (`lib/edits.ts`). A read outside TanStack
  Query asks `NewestAnswer` (`lib/newest-answer.ts`) whether it still counts.
- **Presses** - a mutation's `isPending` is on the screen before the next press (`lib/notify-at-once.ts`), and a closing
  dialog, menu or panel takes none (`noPressWhileClosing` in `packages/ui`). A payment is opened with `pay` of
  `useHostedPayment`.
- **After a press** - what an answer does to the stored data goes in the mutation's own `onSuccess`; what it does to the
  screen - closes, clears, leads on - goes in `mutate(body, { onSuccess })`, which does not run once the screen is gone or
  the form was closed (`reset()`). Outside TanStack Query, `useStillHere` (`lib/still-here.ts`).

In a test, `test/held-api.tsx` is an API double whose answers land in the order the test chooses.

## Changing the look

The design language is [packages/ui/DESIGN.md](packages/ui/DESIGN.md): one blue family and white in three
colour roles (60 % dominant, 30 % secondary, 10 % accent), the buttons, the composites, the motion rules.
Edit `packages/ui/src/tokens.css` (colours, type, space, radius, shadow, motion) and the components in
`packages/ui`. Screens never hold a colour, a size or a spacing value - a lint rule refuses them, and a unit
test refuses the raw blue scale outside `tokens.css`. Every colour token has one role in
`packages/ui/src/tokens.roles.json`.

```text
node scripts/measure-colour-roles.mjs <png | folder>          the role shares of screenshots (VQ-03)
node scripts/measure-colour-roles.mjs --check <folder>        exit 1 outside the bands (frontend.yml does this)
```

## Licences

`node scripts/check-licences.mjs` checks every direct dependency against FE-1's list and every package in the
lockfile against `licence-policy.json` (FEF-06, accepted by the owner on 2026-11-12): a stricter list for the
production closure of the three apps, a wider one for build-only tooling, exceptions for build-only packages only,
by exact name, version and licence. frontend.yml fails on a violation or a stale exception.
