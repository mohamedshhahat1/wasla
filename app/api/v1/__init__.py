"""Version 1 of the API.

Rate limits are attached here rather than route by route, because *which*
routers are limited is the decision worth being able to read in one place
(ADR-032). Four groups:

- **Workspace routers** carry the per-workspace limit. Everything a signed-in
  colleague does lands here.
- **Campaign and template routers** carry a second, much smaller budget on top
  of it: each request is expensive to serve and rare to make legitimately.
- **Platform routers** count by member of staff, and need a recent sign-in for
  every change (ARCH-08).
- **The webhook and authentication routers carry none**, each for its own
  reason. A webhook must never be refused - a provider retries a
  non-2xx and eventually disables the subscription, so a 429 loses a customer's
  message, or a delivery report, and then the integration. Authentication is
  limited by client address inside its own routes instead, since a caller who
  has not signed in has no workspace to count against.

Both webhook routers are unauthenticated and both defend themselves with an
HMAC over the raw request body rather than with a credential: Meta's
`X-Hub-Signature-256` and Resend's Svix headers respectively.
"""

from fastapi import APIRouter, Depends

from app.api.platform_guard import platform_guard
from app.modules.agents import api as agents
from app.modules.audit import api as audit
from app.modules.billing.admin.api import billing as platform_billing
from app.modules.billing.admin.api import commercial as platform_commercial
from app.modules.billing.admin.api import entitlements as platform_entitlements
from app.modules.billing.api import billing, gates, invoices, payment_webhooks
from app.modules.campaigns.api import admin_rate_cards as platform_rate_cards
from app.modules.campaigns.api import campaign_segments, campaigns, contact_picker
from app.modules.channels.api import (
    admin_capacity,
    capacity,
    channel_connections,
    templates,
    whatsapp,
)
from app.modules.contacts import api as contacts
from app.modules.conversations import api as conversations
from app.modules.follow_ups.api import conversation_follow_ups, follow_ups
from app.modules.follow_ups.api import settings as follow_up_settings
from app.modules.identity.api import auth, email_verification, google_oauth
from app.modules.knowledge import api as knowledge
from app.modules.leads import api as leads
from app.modules.media import api as template_header_media
from app.modules.notifications import api as email_webhooks
from app.modules.platform.api import platform
from app.modules.realtime import api as events
from app.modules.reporting import api as analytics
from app.modules.usage import api as usage
from app.modules.workspaces.api import invitations, members, timezones, workspaces
from app.modules.workspaces.rate_limits import campaign_rate_limit, workspace_rate_limit
from app.shared.http.route import CommittingRoute
from app.workflows.inbound_messages import api as webhooks
from app.workflows.workspace_lifecycle import api as workspace_lifecycle

# Declared once, so the same policy cannot drift between the routers it is
# applied to.
_WORKSPACE_LIMIT = Depends(workspace_rate_limit)
_CAMPAIGN_LIMIT = Depends(campaign_rate_limit)

# Everything a signed-in colleague does.
WORKSPACE_ROUTERS = (
    agents.router,
    analytics.router,
    audit.router,
    billing.router,
    # A workspace's channel slots: the same prefix as billing.
    capacity.router,
    channel_connections.router,
    contacts.router,
    # Choosing a campaign's audience by hand: the same prefix as contacts.
    contact_picker.router,
    conversations.router,
    conversation_follow_ups.router,
    follow_ups.router,
    invoices.router,
    knowledge.router,
    leads.router,
    members.router,
    # The template header library (HMT-01).
    template_header_media.router,
    usage.router,
    whatsapp.router,
    whatsapp.signup_router,
)

# Routers where the limit cannot be applied to the whole router, because not
# every route on them is authenticated. Their limits are declared per route.
#
# `invitations` is the only one, and it is here because of a real defect this
# structure now prevents: applying the workspace limit at router level resolved
# `ActiveWorkspaceDep` - and therefore the entire authentication chain - for
# *every* route on the router, including `/accept`, which exists precisely for
# somebody who has no account yet. Onboarding answered 401 in production while
# a test that overrode the workspace dependency reported it working. A guard
# whose signature pulls in authentication cannot be attached to a group that
# contains an unauthenticated route.
# `workspace_lifecycle` joined for the same structural reason, found the same way - by a
# test rather than by review. `POST /workspaces` *creates* the workspace, so
# there is no `tid` on the token and no membership yet; attaching a guard that
# resolves `ActiveWorkspaceDep` made the first request of Google-first
# onboarding answer "No workspace is selected for this session", which is the
# dead end the route exists to fix. The routers after it held one file with it:
# their routes are workspace-scoped and carry the workspace limit individually.
MIXED_ROUTERS = (
    invitations.router,
    workspace_lifecycle.router,
    workspaces.router,
    gates.router,
    follow_up_settings.router,
)

# Expensive and rare: a broadcast, a template sync against Meta.
CAMPAIGN_ROUTERS = (
    campaigns.router,
    # Saved audience rules, read and written from the campaigns page (PG-06).
    campaign_segments.router,
    templates.router,
)

# Platform authority, never a workspace's: a budget per member of staff and a
# recent sign-in for every change (ARCH-08).
PLATFORM_ROUTERS = (
    platform.router,
    # The same authority (BILL-12).
    platform_billing.router,
    # Custom plans and top-ups: the same prefix and authority (ADR-113).
    platform_commercial.router,
    # The reduction queue, a workspace's channels and the channel vocabulary:
    # the same prefix and authority (ADR-132).
    platform_entitlements.router,
    admin_capacity.router,
    # Meta's rate cards, for campaign cost estimates (COST-01).
    platform_rate_cards.router,
)

# Deliberately unlimited *at router level*. See the module docstring - each for
# a different reason, and the webhooks' is the one that would cost customer
# messages and delivery reports.
#
# `email_verification` is here for the reason recorded above `MIXED_ROUTERS`,
# not because it is unguarded. Both its routes require a session, and both
# carry their own per-account limits applied inside the service. What it must
# not carry is the workspace limit: that guard resolves `ActiveWorkspaceDep`,
# so attaching it would make proving your own email address require a selected
# workspace and an active membership - neither of which has anything to do with
# owning an inbox, and both of which a person may legitimately lack.
#
# `google_oauth` is here for the same reason and is emphatically not unguarded:
# every one of its five routes declares `GoogleOAuthRateLimit`, counted by
# client address through the trusted-proxy logic. It cannot take the workspace
# limit because two of its routes are reachable by somebody who has no account
# at all - which is the point of them.
UNLIMITED_ROUTERS = (
    auth.router,
    email_verification.router,
    google_oauth.router,
    webhooks.router,
    email_webhooks.router,
    # Public reference data read at signup, before any account exists (TZ-02).
    # Not unguarded: its one route declares `PublicRateLimit`, counted by
    # client address; the workspace limit would need a workspace.
    timezones.router,
    # The inbox's event stream (ADR-155). Its ticket route declares
    # `WorkspaceRateLimit` itself; the stream is one long request bounded by
    # open-stream limits instead (429 `stream_limit`), and resolves no session -
    # EventSource cannot send one, so the ticket is its authorization.
    events.router,
    # A payment provider cannot hold a credential of ours and retries anything
    # that is not a 2xx, so the same reasoning as the other two: an HMAC is its
    # authorization, and a 429 here would lose a payment notification.
    payment_webhooks.router,
)

api_router = APIRouter(route_class=CommittingRoute)

for router in WORKSPACE_ROUTERS:
    api_router.include_router(router, dependencies=[_WORKSPACE_LIMIT])

for router in CAMPAIGN_ROUTERS:
    api_router.include_router(router, dependencies=[_WORKSPACE_LIMIT, _CAMPAIGN_LIMIT])

# No router-level dependency: each route declares its own, because one of them
# must stay reachable without credentials.
for router in MIXED_ROUTERS:
    api_router.include_router(router)

for router in PLATFORM_ROUTERS:
    api_router.include_router(router, dependencies=[Depends(platform_guard)])

for router in UNLIMITED_ROUTERS:
    api_router.include_router(router)

__all__ = ["api_router"]
