"""Where rate limits are applied, and to whom.

Five policies, and the identity each counts by is the decision that matters
more than the numbers (ADR-032).

**Authentication** counts by client address. The caller has no identity yet -
that is what they are trying to establish - so the only thing to count is where
the request came from. It is the weakest identity in the system, and it is still
the right one here: the traffic this stops is a script trying passwords, and a
script has an address.

**Google sign-in** counts by client address too, on its own budget. Separate
from the one above rather than shared, which is a real trade: an attacker gets
two buckets instead of one, in exchange for a burst of failed callbacks not
consuming the budget that somebody signing in with a password from the same
address needs. Acceptable because both are per-address anyway, and the control
that actually stops credential stuffing is the per-*account* limit inside
`AuthService.login`. Worth knowing: a Google callback is the most expensive
unauthenticated request in the system, because it makes outbound calls to
Google, so limiting it protects our own dependency as much as our own account.

**Workspace traffic** counts twice (ARCH-21). By workspace, because the limit
protects shared platform resources: counting only per user would let a large
customer take the platform down while every individual stayed politely under
their limit. And by the person within it, first, because counting only the
workspace let one busy browser spend the budget of the whole team.

**Campaigns and template syncs** count by workspace too, on their own much
smaller budget, because each request is expensive to serve and rare to make.

**Platform administration** counts by member of staff. These few accounts reach
every company, so what matters is how fast one of them can be made to read
(`app.api.platform_guard`).

And one absence, which is the most important line here: **the WhatsApp webhook
has no limiter at all.** Meta retries anything that is not a 2xx and eventually
disables a subscription that keeps failing, so a 429 there does not shed load -
it loses a customer's message and then the integration.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from typing import Annotated

from fastapi import Depends, Request
from pydantic import SecretStr

from app.api.dependencies import (
    ActiveWorkspace,
    ActiveWorkspaceDep,
    WorkspaceMembershipDep,
)
from app.shared.config.settings import Settings
from app.shared.http import client_ip_forward
from app.shared.http.dependencies import RedisDep, SettingsDep
from app.shared.http.proxy import is_trusted_peer, normalised_address, trusted_networks
from app.shared.http.route import BEFORE_BODY_ATTRIBUTE as ROUTE_BEFORE_BODY_ATTRIBUTE
from app.shared.security.rate_limit import RateLimitDecision, RateLimiter, RateLimitPolicy

# When a request arrives with no usable client address at all - an ASGI
# transport that reports none, which is what the test client does - it is
# counted under one shared identity rather than skipped. Skipping would make
# "no address" the way around the limit.
UNKNOWN_CLIENT = "unknown"


def client_identity(
    request: Request,
    *,
    trusted_proxies: Collection[str] = (),
    forward_secret: SecretStr | None = None,
) -> str:
    """The address a request is counted under: the connection's, or a signed browser's.

    First the connection's address, decided exactly as `connection_identity`
    always has. Then, only if the frontend tier signed this request's browser
    address with `SESSION_FORWARD_SECRET` - for this method, this path, within
    the last minute - that address instead (FEB-01, ADR-190). Every other case
    keeps the connection's address, silently: an unsigned, stale, wrongly
    signed, other-route or malformed claim, and any claim at all while the
    secret is unset. The forward is an address claim, never a credential.
    """
    identity = connection_identity(request, trusted_proxies=trusted_proxies)
    secret = forward_secret.get_secret_value() if forward_secret is not None else None
    if not secret:
        # The feature is off: today's identity, whatever the request says. A
        # request that never tried is not even counted.
        if any(request.headers.get(name) for name in client_ip_forward.FORWARD_HEADERS):
            client_ip_forward.record_forward(
                client_ip_forward.ForwardVerdict(client_ip_forward.ForwardResult.DISABLED)
            )
        return identity
    verdict = client_ip_forward.verify_forward(
        request.headers,
        method=request.method,
        path=request.url.path,
        now=client_ip_forward.forward_clock(),
        secret=secret,
    )
    client_ip_forward.record_forward(verdict)
    if verdict.result is client_ip_forward.ForwardResult.VALID and verdict.address:
        return verdict.address
    return identity


def connection_identity(request: Request, *, trusted_proxies: Collection[str] = ()) -> str:
    """The address a request came from, as far as this process can tell.

    The rule is: **believe a forwarding header only when the connection came
    from a proxy we listed.** Everything else is the socket address.

    The earlier version read the first entry of `X-Forwarded-For`
    unconditionally, and that was wrong in both topologies. Behind no proxy the
    header is simply attacker-supplied. Behind the shipped nginx it is *still*
    attacker-supplied, because `$proxy_add_x_forwarded_for` **appends** the real
    peer to whatever arrived - so a request sent with `X-Forwarded-For: 10.0.0.7`
    reaches this function as `10.0.0.7, <real peer>` and `[0]` is the value the
    caller chose. Rotating it per request put every attempt in its own bucket and
    made authentication rate limiting inert, which is the only anti-automation
    control in front of `/auth/login`.

    So when the peer is trusted we prefer `X-Real-IP`, which nginx sets from
    `$remote_addr` and a client cannot influence. Failing that we walk
    `X-Forwarded-For` from the right and take the last entry that is not itself
    a trusted proxy - the address the outermost proxy we control actually saw.
    A caller can prepend as many forged entries as they like and never reach
    that position.

    **The comparison is on parsed addresses, not on strings** (ADR-060). It was
    a string comparison, and the shipped compose file set `TRUSTED_PROXY_IPS`
    to the Docker service name `nginx`, which cannot equal an address - so no
    peer was ever trusted, every client on the internet was counted under the
    proxy's own address, and one shared budget stood in front of `/auth/login`.
    Entries may now be addresses or CIDR networks; see `app/shared/http/proxy.py`.
    """
    networks = trusted_networks(trusted_proxies)
    peer = request.client.host if request.client and request.client.host else None
    if not is_trusted_peer(peer, networks):
        # No proxy in front of us, or one we were not told about. The socket is
        # the only thing here that cannot be forged.
        return peer or UNKNOWN_CLIENT

    real_ip = normalised_address(request.headers.get("X-Real-IP"))
    if real_ip:
        return real_ip

    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        for part in reversed(forwarded.split(",")):
            entry = normalised_address(part)
            # Anything unparseable is skipped rather than returned: `unknown`
            # is a documented XFF value, and a value that is not an address
            # cannot be the client this counts by.
            if entry is not None and not is_trusted_peer(entry, networks):
                return entry

    # Every hop was a proxy we listed, so the peer is the closest thing to a
    # client there is. `peer` is not None here: `is_trusted_peer` refused it
    # above otherwise.
    return peer or UNKNOWN_CLIENT


def get_rate_limiter(redis: RedisDep) -> RateLimiter:
    return RateLimiter(redis)


RateLimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]


def _limit_by_client(
    name: str, per_minute: Callable[[SettingsDep], int]
) -> Callable[..., Awaitable[RateLimitDecision | None]]:
    """Build a dependency limiting by client address.

    Every policy counted this way sits in front of a credential - signing in,
    refreshing, changing a password, redeeming an invitation, starting or
    finishing a Google authorization - so all of them carry the process-local
    fallback. A Redis outage degrades the limit; it does not remove it
    (ADR-040).

    Note that the Google *state store* takes the opposite position and refuses
    outright when Redis is down (ADR-051). The two are not inconsistent: a
    degraded limiter still slows an attacker, whereas a process-local
    approximation of a single-use replay control is not weaker but absent.

    **Counted before the body is read (SEC-02).** FastAPI parses a JSON body
    before it resolves a single dependency, so a guard that only ran as a
    dependency let a client that was already over its budget make the process
    parse whatever it sent before being told 429. The route class therefore
    runs `before_body` - attached to the guard below - ahead of the handler,
    and the guard itself then returns the decision that was already made. One
    policy, one counter, one count per request: the early check *is* this
    guard, moved earlier, not a second budget beside it.
    """

    def policy_for(settings: Settings) -> RateLimitPolicy:
        return RateLimitPolicy(
            name=name,
            limit=per_minute(settings),
            window_seconds=60,
            local_fallback=True,
        )

    async def guard(
        request: Request,
        settings: SettingsDep,
        limiter: RateLimiterDep,
    ) -> RateLimitDecision | None:
        if not settings.rate_limit_enabled:
            return None
        counted = _early_decisions(request).get(name)
        if counted is not None:
            # Already counted, once, before the body was read.
            return counted
        identity = client_identity(
            request,
            trusted_proxies=settings.trusted_proxy_ips,
            forward_secret=settings.session_forward_secret,
        )
        return await limiter.enforce(policy_for(settings), identity)

    async def before_body(request: Request) -> None:
        """The same check, run by the route before anything reads the body.

        Reads the process's own settings and Redis from application state,
        exactly where the dependencies above get them. Anything it cannot
        reach leaves the decision to the dependency, which then counts as it
        always has - so a missing piece degrades to the old ordering rather
        than to no limit.
        """
        settings = getattr(request.app.state, "settings", None)
        redis = getattr(request.app.state, "redis", None)
        if not isinstance(settings, Settings) or redis is None:
            return
        if not settings.rate_limit_enabled:
            return
        identity = client_identity(
            request,
            trusted_proxies=settings.trusted_proxy_ips,
            forward_secret=settings.session_forward_secret,
        )
        # Raises `RateLimitedError` - a 429 with `Retry-After` - on refusal.
        decision = await RateLimiter(redis).enforce(policy_for(settings), identity)
        _early_decisions(request)[name] = decision

    setattr(guard, BEFORE_BODY_ATTRIBUTE, before_body)
    return guard


# Where the route class (`app.shared.http.route`) looks for the check to run before the
# body, and where the decision it made is left for the dependency to find.
BEFORE_BODY_ATTRIBUTE = ROUTE_BEFORE_BODY_ATTRIBUTE
_EARLY_DECISIONS = "early_rate_limit_decisions"


def _early_decisions(request: Request) -> dict[str, RateLimitDecision]:
    decisions: dict[str, RateLimitDecision] | None = getattr(request.state, _EARLY_DECISIONS, None)
    if decisions is None:
        decisions = {}
        setattr(request.state, _EARLY_DECISIONS, decisions)
    return decisions


#: The bucket everything a workspace does is counted in, and the only one that
#: is also counted per person.
WORKSPACE_BUCKET = "workspace"


def _limit_by_workspace(
    name: str, per_minute: Callable[[SettingsDep], int]
) -> Callable[..., Awaitable[RateLimitDecision | None]]:
    """Build a dependency limiting by workspace.

    Resolving the workspace runs the whole authentication chain first, which is
    correct: an unauthenticated request should be refused for being
    unauthenticated, not for being frequent.
    """

    async def guard(
        request: Request,
        workspace: ActiveWorkspaceDep,
        settings: SettingsDep,
        limiter: RateLimiterDep,
    ) -> RateLimitDecision | None:
        return await _charge_workspace(name, per_minute, request, workspace, settings, limiter)

    return guard


async def _charge_workspace(
    name: str,
    per_minute: Callable[[SettingsDep], int],
    request: Request,
    workspace: ActiveWorkspace,
    settings: Settings,
    limiter: RateLimiter,
) -> RateLimitDecision | None:
    if not settings.rate_limit_enabled:
        return None
    charges = [(name, per_minute(settings), str(workspace.tenant.id))]
    if name == WORKSPACE_BUCKET:
        # The person first: past their own budget, they spend none of the team's.
        person = f"{workspace.tenant.id}:{workspace.user.id}"
        charges.insert(0, ("user", settings.rate_limit_user_per_minute, person))
    decision: RateLimitDecision | None = None
    for bucket, limit, identity in charges:
        policy = RateLimitPolicy(name=bucket, limit=limit, window_seconds=60)
        if name in _charged_after_etag(request):
            # A conditional poll of a route that charges this bucket only for
            # an answer that changed (RT-07): the handler decides, after its
            # ETag check, with `charge_deferred`. A 304 costs nothing here.
            _deferred(request)[bucket] = (limiter, policy, identity)
        else:
            decision = await limiter.enforce(policy, identity)
    return decision


async def workspace_gates_rate_limit(
    request: Request,
    workspace: WorkspaceMembershipDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
) -> RateLimitDecision | None:
    """The workspace budget for the one route a suspended workspace still answers (FEB-07).

    The same bucket as every other workspace route - a suspended workspace's
    banner polling it is not a new budget - but resolved through the membership
    alone, because `ActiveWorkspaceDep` refuses the suspension this route exists
    to report.
    """
    return await _charge_workspace(
        WORKSPACE_BUCKET,
        lambda settings: settings.rate_limit_workspace_per_minute,
        request,
        workspace,
        settings,
        limiter,
    )


#: The attribute a route's endpoint carries to have these buckets charged only
#: when its conditional answer is not a 304 (RT-07).
CHARGED_AFTER_ETAG = "charged_after_etag"
_DEFERRED = "deferred_rate_limits"


def _charged_after_etag(request: Request) -> frozenset[str]:
    if not request.headers.get("If-None-Match"):
        return frozenset()
    endpoint = request.scope.get("endpoint") or getattr(
        request.scope.get("route"), "endpoint", None
    )
    return frozenset(getattr(endpoint, CHARGED_AFTER_ETAG, ()))


def _deferred(request: Request) -> dict[str, tuple[RateLimiter, RateLimitPolicy, str]]:
    found: dict[str, tuple[RateLimiter, RateLimitPolicy, str]] | None = getattr(
        request.state, _DEFERRED, None
    )
    if found is None:
        found = {}
        setattr(request.state, _DEFERRED, found)
    return found


async def charge_deferred(request: Request) -> None:
    """Charge the buckets a conditional poll deferred: its answer changed (RT-07).

    Raises `RateLimitedError` - a 429 with `Retry-After` - like any refusal.
    """
    for limiter, policy, identity in _deferred(request).values():
        await limiter.enforce(policy, identity)
    _deferred(request).clear()


# The guards themselves, named so a router can depend on one directly. A route
# uses the annotated alias below; a whole router uses the function.
auth_rate_limit = _limit_by_client(
    "auth",
    lambda settings: settings.rate_limit_auth_per_minute,
)
# Its own bucket, sharing the authentication *budget* without sharing the
# counter. No new setting: the number that is right for "attempts to establish
# an identity per minute" is the same number.
google_oauth_rate_limit = _limit_by_client(
    "auth:google",
    lambda settings: settings.rate_limit_auth_per_minute,
)
# The public reference data a signup form reads before any account exists -
# the time zones (TZ-02). Counted by client address, on the workspace budget's
# number and a counter of its own: the list is cheap, cached and the same for
# everybody, and the limit only stops a script hammering it.
public_rate_limit = _limit_by_client(
    "public",
    lambda settings: settings.rate_limit_workspace_per_minute,
)
workspace_rate_limit = _limit_by_workspace(
    WORKSPACE_BUCKET,
    lambda settings: settings.rate_limit_workspace_per_minute,
)
campaign_rate_limit = _limit_by_workspace(
    "campaign",
    lambda settings: settings.rate_limit_campaign_per_minute,
)

AuthRateLimit = Annotated[RateLimitDecision | None, Depends(auth_rate_limit)]
GoogleOAuthRateLimit = Annotated[RateLimitDecision | None, Depends(google_oauth_rate_limit)]
WorkspaceRateLimit = Annotated[RateLimitDecision | None, Depends(workspace_rate_limit)]
WorkspaceGatesRateLimit = Annotated[RateLimitDecision | None, Depends(workspace_gates_rate_limit)]
PublicRateLimit = Annotated[RateLimitDecision | None, Depends(public_rate_limit)]
CampaignRateLimit = Annotated[RateLimitDecision | None, Depends(campaign_rate_limit)]

__all__ = [
    "BEFORE_BODY_ATTRIBUTE",
    "CHARGED_AFTER_ETAG",
    "ActiveWorkspace",
    "AuthRateLimit",
    "CampaignRateLimit",
    "GoogleOAuthRateLimit",
    "PublicRateLimit",
    "RateLimiterDep",
    "WorkspaceGatesRateLimit",
    "WorkspaceRateLimit",
    "auth_rate_limit",
    "campaign_rate_limit",
    "charge_deferred",
    "client_identity",
    "connection_identity",
    "google_oauth_rate_limit",
    "public_rate_limit",
    "workspace_gates_rate_limit",
    "workspace_rate_limit",
]
