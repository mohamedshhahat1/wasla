"""Google sign-in endpoints.

Five routes, and two shapes worth explaining before the code.

**Initiation is a POST, not a GET.** It writes server state - a single-use flow
record - and a GET that writes state is one a browser or a link preview will
happily fetch on its own, filling Redis with flows nobody started.

**The callback is a POST from the frontend, not a GET from Google.** This is a
deliberate deviation from the brief's `GET` callback and it is recorded in
ADR-047. The reason is that this API is cookieless: it returns tokens in
response bodies. A `GET` callback reached by top-level navigation would render a
document containing a refresh token - unreadable by the SPA that needs it, and
visible to anything that can see the page. So Google redirects to a frontend
route, which posts the `code` and `state` here. The code is still exchanged
server-side with the client secret and the PKCE verifier, the frontend never
sees a Google token, and `GOOGLE_REDIRECT_URI` is still fixed configuration
that Google exact-matches.

That left one gap, which was disclosed rather than papered over and is now
closed. The state is unpredictable, single-use, short-lived and server-side -
all of which proves *this server issued it* and none of which proves *this
browser asked*. So the two `authorize` routes hand the browser a random secret
in a cookie and store its digest beside the state, and the two callback routes
require a cookie that hashes to it (SEC-07, ADR-066). It is the only cookie this
API sets: it carries no session, authorizes nothing on its own, and every other
route ignores it, so the reasoning behind having no CSRF tokens on a
bearer-token API is untouched.

The cookie is read and written here because that is transport. What it *means* -
whether this browser may finish this flow - is decided in `GoogleAuthService`,
next to the state and the nonce it belongs with.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

# Private by name, shared on purpose. Section 14 requires a Google session and a
# password session to be the same thing; building the body with the same helper
# makes that a property of the code rather than a promise, because the two
# cannot drift into different shapes.
from app.modules.identity.api.auth import _session_response
from app.modules.identity.dependencies import CurrentUserDep
from app.modules.identity.providers.google.client import GoogleOAuthClient
from app.modules.identity.providers.google.oidc import GoogleIdTokenVerifier, GoogleKeyRing
from app.modules.identity.schemas.auth import ReauthProofResponse, SessionResponse
from app.modules.identity.schemas.google_oauth import (
    GoogleAuthorizationResponse,
    GoogleCallbackRequest,
    GoogleIdentityResponse,
)
from app.modules.identity.services.auth_service import AuthService
from app.modules.identity.services.google_auth_service import GoogleAuthService
from app.modules.identity.sessions.oauth_binding import attach, clear, ensure, presented
from app.modules.identity.sessions.oauth_flow import OAuthFlowStore
from app.modules.identity.sessions.reauth import PROOF_TTL_SECONDS, ReauthProofStore
from app.modules.identity.sessions.token_store import RefreshTokenStore
from app.shared.exceptions import NotFoundError
from app.shared.http.dependencies import RedisDep, SessionDep, SettingsDep
from app.shared.http.rate_limits import GoogleOAuthRateLimit
from app.shared.http.route import CommittingRoute
from app.shared.observability.telemetry import observe_auth_event
from app.shared.security.rate_limit import RateLimiter

router = APIRouter(route_class=CommittingRoute, prefix="/auth", tags=["Authentication"])

# One key ring for the process, and this is not an optimisation. Built per
# request it would fetch Google's key document on every single login, which is a
# cache that costs a round trip and saves nothing - and it would put this
# deployment's request rate straight onto Google's endpoint.
_KEY_RING = GoogleKeyRing()


def _service(settings: SettingsDep, session: SessionDep, redis: RedisDep) -> GoogleAuthService:
    """Assemble the service, or refuse to exist.

    A deployment that has not configured Google answers 404, not 503. A feature
    nobody enabled is not temporarily unwell; it is not here. 503 would also
    tell an unauthenticated caller that the feature exists and is broken, which
    is a small piece of reconnaissance for nothing in return.

    The re-check of each value is not redundant with `Settings` validation. That
    validation is skipped under `is_testing`, so this is the guard that holds in
    the environment where it is easiest to misconfigure - and it is what proves
    to the type checker that these are not `None`.
    """
    client_id = settings.google_client_id
    client_secret = settings.google_client_secret
    redirect_uri = settings.google_redirect_uri
    if not settings.google_enabled or not client_id or not client_secret or not redirect_uri:
        raise NotFoundError("Google sign-in is not available.")

    return GoogleAuthService(
        session=session,
        settings=settings,
        flows=OAuthFlowStore(redis),
        client=GoogleOAuthClient(
            client_id=client_id,
            client_secret=client_secret,
            redirect_uri=redirect_uri,
        ),
        verifier=GoogleIdTokenVerifier(client_id=client_id, key_ring=_KEY_RING),
        reauth=ReauthProofStore(redis),
        auth=AuthService(
            session=session,
            settings=settings,
            token_store=RefreshTokenStore(redis),
            limiter=RateLimiter(redis),
        ),
    )


@router.post("/google/authorize", response_model=GoogleAuthorizationResponse)
async def start_google_login(
    request: Request,
    response: Response,
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
    _limit: GoogleOAuthRateLimit,
) -> GoogleAuthorizationResponse:
    """Begin signing in with Google.

    Unauthenticated by design - this is how somebody with no account starts.
    Limited by client address, because there is no other identity to count.

    The browser leaves with a binding cookie it must present at the callback.
    `ensure` reuses one the browser already has, so opening sign-in in a second
    tab does not silently break the first.
    """
    binding = ensure(request, settings)
    try:
        url, expires_in = await _service(settings, session, redis).start_login(binding=binding)
    except Exception:
        observe_auth_event(event="oauth_start", outcome="failure", reason="login")
        raise
    attach(response, secret=binding, settings=settings)
    return GoogleAuthorizationResponse(authorization_url=url, expires_in=expires_in)


@router.post("/google/callback", response_model=SessionResponse)
async def complete_google_login(
    payload: GoogleCallbackRequest,
    request: Request,
    response: Response,
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
    _limit: GoogleOAuthRateLimit,
) -> SessionResponse:
    """Finish signing in with Google.

    Answers exactly what `/auth/login` answers, from the same helper. A caller
    cannot tell from the response which method opened the session, and nothing
    downstream can either.

    Errors: 401 for any failed authorization - bad, replayed or expired state, a
    missing or mismatched browser binding, refused code, forged token, wrong
    nonce; 403 for a disabled account; 409 when the verified Google address
    already has a Wasla account; 503 when Google or Redis cannot be reached; 404
    when the feature is not configured.

    The cookie is cleared only on success. Clearing it on a refusal would let
    anybody who can induce one forged callback destroy a legitimate flow still
    running in the same browser.
    """
    try:
        result = await _service(settings, session, redis).complete_login(
            code=payload.code,
            state=payload.state,
            binding=presented(request, settings),
        )
    except Exception:
        observe_auth_event(event="oauth_callback", outcome="failure", reason="login")
        raise
    observe_auth_event(event="oauth_callback", outcome="success", reason="login")
    clear(response, settings)
    return _session_response(result)


@router.post("/identities/google/authorize", response_model=GoogleAuthorizationResponse)
async def start_google_link(
    request: Request,
    response: Response,
    current: CurrentUserDep,
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
    _limit: GoogleOAuthRateLimit,
) -> GoogleAuthorizationResponse:
    """Begin connecting Google to the account you are signed in as.

    Authenticated, and that is the whole point of having a second initiation
    endpoint: the account is written into the flow record here, where a caller
    cannot influence it, rather than being inferred later from the token.

    The browser binding is added on top of that rather than instead of it.
    Linking is the more sensitive flow, because what a successful one leaves
    behind is a permanent additional way into an existing account.
    """
    binding = ensure(request, settings)
    try:
        url, expires_in = await _service(settings, session, redis).start_link(
            user=current.user,
            binding=binding,
        )
    except Exception:
        observe_auth_event(event="oauth_start", outcome="failure", reason="link")
        raise
    attach(response, secret=binding, settings=settings)
    return GoogleAuthorizationResponse(authorization_url=url, expires_in=expires_in)


@router.post("/identities/google/link", response_model=GoogleIdentityResponse)
async def link_google_identity(
    payload: GoogleCallbackRequest,
    request: Request,
    response: Response,
    current: CurrentUserDep,
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
    _limit: GoogleOAuthRateLimit,
) -> GoogleIdentityResponse:
    """Attach a verified Google account to the current account.

    Errors: 401 for a failed authorization, a flow started by a different
    account, or a callback from a browser that did not start it; 409 when this
    Google account is already connected somewhere, or when this account already
    has one.
    """
    try:
        identity = await _service(settings, session, redis).complete_link(
            user=current.user,
            code=payload.code,
            state=payload.state,
            binding=presented(request, settings),
        )
    except Exception:
        observe_auth_event(event="oauth_callback", outcome="failure", reason="link")
        raise
    observe_auth_event(event="oauth_callback", outcome="success", reason="link")
    clear(response, settings)
    return GoogleIdentityResponse(
        provider=identity.provider,
        connected_at=identity.created_at,
        last_login_at=identity.last_login_at,
    )


@router.delete("/identities/google", status_code=status.HTTP_204_NO_CONTENT)
async def unlink_google_identity(
    current: CurrentUserDep,
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
    _limit: GoogleOAuthRateLimit,
) -> None:
    """Disconnect Google from the current account.

    Errors: 404 when nothing is connected; 403 when disconnecting would leave
    the account with no way to sign in - no password and no other identity.
    """
    await _service(settings, session, redis).unlink(user=current.user)


@router.post("/google/reauth/authorize", response_model=GoogleAuthorizationResponse)
async def start_google_reauth(
    request: Request,
    response: Response,
    current: CurrentUserDep,
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
    _limit: GoogleOAuthRateLimit,
) -> GoogleAuthorizationResponse:
    """Begin re-proving the Google identity already linked to this account.

    For a high-risk action - today, closing the account. A Google-only account
    has no password to confirm with, and until this existed the answer was to
    make somebody set one first: secure, and a poor thing to ask of a person
    who is leaving.

    Authenticated, and the account is written into the flow record here where
    no caller can influence it. The flow is the linking flow with a different
    `FlowKind`: same PKCE S256, same nonce, same single-use server-side state,
    same browser binding, same fixed redirect URI. The kind is what stops a
    sign-in flow being completed here or this being completed as a sign-in.

    Errors: 404 when Google sign-in is not configured; 409
    `reauthentication_unavailable` when this account has no Google identity to
    re-prove, so a client can fall back to asking for a password.
    """
    binding = ensure(request, settings)
    try:
        url, expires_in = await _service(settings, session, redis).start_reauth(
            user=current.user,
            binding=binding,
        )
    except Exception:
        observe_auth_event(event="oauth_start", outcome="failure", reason="reauth")
        raise
    attach(response, secret=binding, settings=settings)
    return GoogleAuthorizationResponse(authorization_url=url, expires_in=expires_in)


@router.post("/google/reauth/callback", response_model=ReauthProofResponse)
async def complete_google_reauth(
    payload: GoogleCallbackRequest,
    request: Request,
    response: Response,
    current: CurrentUserDep,
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
    _limit: GoogleOAuthRateLimit,
) -> ReauthProofResponse:
    """Finish re-authentication and hand back a single-use proof.

    **Identity is the Google `sub`.** The subject that comes back must resolve
    to a `user_identities` row belonging to this account. An email match is not
    accepted and never has been anywhere in this flow: addresses are
    reassignable inside a Google Workspace domain and a person may hold several,
    while the subject is the stable per-account identifier Google issues.

    **Nothing is deleted here.** The proof is short-lived, single-use, bound to
    this user and bound to the purpose, and `DELETE /auth/me` consumes it. A
    callback is reached by Google redirecting a browser, and a browser
    navigation is the wrong thing to hang an irreversible action on.

    Errors: 401 for a failed authorization, a stale or replayed state, a
    callback from a browser that did not start the flow, a flow belonging to a
    different account, or a Google account that is not the one linked here. All
    of them answer alike, so the endpoint cannot be used to discover which
    Google account is attached to which Wasla account.
    """
    try:
        token = await _service(settings, session, redis).complete_reauth(
            user=current.user,
            code=payload.code,
            state=payload.state,
            binding=presented(request, settings),
        )
    except Exception:
        observe_auth_event(event="oauth_callback", outcome="failure", reason="reauth")
        raise
    observe_auth_event(event="oauth_callback", outcome="success", reason="reauth")
    clear(response, settings)
    return ReauthProofResponse(reauthentication_token=token, expires_in=PROOF_TTL_SECONDS)
