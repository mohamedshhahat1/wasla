"""Application configuration.

All settings are environment-driven (Pydantic Settings). Secrets have no
production-ready defaults: the application refuses to start in production
while placeholder values are still in place.
"""

from __future__ import annotations

import base64
import json
import re
from functools import lru_cache
from typing import Annotated, Any, Final, Literal
from urllib.parse import urlparse, urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.shared.http.proxy import parse_trusted_proxies
from app.shared.security.hostnames import normalize_roots

Environment = Literal["local", "test", "staging", "production"]

# The environments a developer runs on their own machine, and the only ones
# permitted to take a shortcut a public deployment must not. Read by
# `Settings.is_developer_environment`; see that property for why the list is of
# what is *allowed* rather than of what is not.
DEVELOPER_ENVIRONMENTS: Final[frozenset[str]] = frozenset({"local", "test"})
LogFormat = Literal["json", "console"]

# Sentinel, not a credential: production configuration rejects this value.
PLACEHOLDER_SECRET = "change-me"  # noqa: S105
MINIMUM_SECRET_LENGTH = 32
# A shape check for the configured sender, not RFC 5322. It exists to catch a
# typo and a pasted display name ("Wasla <no-reply@x.com>"), both of which the
# provider refuses permanently.
_EMAIL_SHAPE: Final = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")
# The only schemes an emailed link may be built on. `javascript:` and `data:`
# are the reason this is an allowlist: APP_PUBLIC_URL is prefixed onto every
# reset and invitation link, so whatever it holds is what a recipient clicks.
# The Google redirect URI is checked against the same set, for the same reason.
_PUBLIC_URL_SCHEMES: Final = frozenset({"http", "https"})
# Every OAuth client id Google issues ends with this. Checking it catches the
# two paste errors that actually happen - the secret in the id field, or the
# bare project number - at the price of refusing to boot if Google ever changes
# a suffix that has been stable for over a decade. Worth it: the alternative
# failure is every login broken with the only error message living on Google's
# domain, which is far harder to diagnose than a container that says why.
_GOOGLE_CLIENT_ID_SUFFIX: Final = ".apps.googleusercontent.com"

# The absolute ceiling on an agent's `max_output_tokens`, independent of what a
# deployment configures below. Defined here rather than in the schema because
# `Settings` has to validate against it and configuration cannot import schemas
# without a cycle; the schema imports it from here instead, so the number has
# one home.
MAX_AGENT_OUTPUT_TOKENS: Final = 8_192

# Anything that is a number at all, sign included, so a negative integration id
# is refused as an out-of-range number rather than accepted as a method name.
_SIGNED_INTEGER: Final = re.compile(r"[+-]?\d+")


def _integration_token(raw: str) -> int | str:
    """One `PAYMOB_INTEGRATION_IDS` entry, as the provider will send it.

    A number is an integration id and becomes an integer; anything else is one
    of the method names Paymob documents (`"card"`) and stays a string.
    Deciding here rather than in the provider keeps the parsing in the one
    place that already owns turning environment text into settings.

    A *signed* number is deliberately still parsed as a number, so `-1` becomes
    the integer -1 and is refused by the range check. Treating it as a name
    would let a typo through as a payment method Paymob has never heard of,
    which is a checkout that fails at the customer rather than at boot.
    """
    token = raw.strip()
    return int(token) if _SIGNED_INTEGER.fullmatch(token) else token


def _key_mode(key: str | None, prefix: str) -> str | None:
    """Which Paymob mode a key declares, or None if it does not say.

    Documented shapes are `sk_test_…` / `sk_live_…` and `pk_test_…` /
    `pk_live_…`. Searched rather than matched from position 0 because some
    regions prefix the whole thing; the point is to read the mode, not to
    police the format.
    """
    if not key:
        return None
    for mode in ("test", "live"):
        if f"{prefix}_{mode}_" in key:
            return mode
    return None


def _object_store_endpoint_problems(value: str) -> list[str]:
    """Refuse an object-store endpoint that cannot mean what it says.

    Deliberately looser than `_public_url_problems`. That one guards an origin
    emailed to a person, so it must be reachable from the internet; this one
    names infrastructure on the deployment network, and `http://minio:9000` is
    the correct value in development and in a self-hosted stack.

    What is refused is a value that is not a URL at all, or that carries a path,
    query or fragment - `https://store.example.com/wasla` looks like it scopes
    the bucket and does not; the bucket is `MEDIA_S3_BUCKET`, and a path here is
    silently ignored by the signer, which is the sort of misconfiguration that
    is discovered by a support ticket.
    """
    problems: list[str] = []
    parsed = urlsplit(value.strip())

    if parsed.scheme not in {"http", "https"}:
        problems.append("MEDIA_S3_ENDPOINT_URL must start with http:// or https://")
    if not parsed.netloc:
        problems.append("MEDIA_S3_ENDPOINT_URL must name a host")
    if parsed.path.strip("/") or parsed.query or parsed.fragment:
        problems.append(
            "MEDIA_S3_ENDPOINT_URL must be a bare origin such as https://s3.example.com: "
            "the bucket is MEDIA_S3_BUCKET, and a path here is ignored"
        )
    return problems


def _otlp_endpoint_problems(value: str) -> list[str]:
    """Whether the collector address is one the exporter could actually use.

    Shape only. Whether anything answers there is a runtime question, and one
    the exporter is required to survive - a collector that is down loses spans
    and changes nothing else. What is checked here is the kind of mistake that
    silently exports nothing for ever: a bare hostname, a path already
    including `/v1/traces` (the exporter appends its own), or a scheme the HTTP
    exporter does not speak.
    """
    problems: list[str] = []
    candidate = value.strip()
    if not candidate.startswith(("http://", "https://")):
        problems.append(
            "OTEL_EXPORTER_OTLP_ENDPOINT must be an http:// or https:// URL "
            "such as http://collector:4318"
        )
        return problems
    if candidate.rstrip("/").endswith("/v1/traces"):
        problems.append(
            "OTEL_EXPORTER_OTLP_ENDPOINT must be the collector's base address; "
            "the signal path (/v1/traces) is appended automatically"
        )
    return problems


def _public_url_problems(value: str) -> list[str]:
    """Whether APP_PUBLIC_URL can safely be the base of an emailed link."""
    parsed = urlparse(value.strip())
    if parsed.scheme.lower() not in _PUBLIC_URL_SCHEMES:
        return [
            "APP_PUBLIC_URL must be an http or https URL; emailed links are built "
            "by prefixing it, so any other scheme becomes the link a recipient clicks"
        ]
    if not parsed.netloc:
        return ["APP_PUBLIC_URL must include a host, such as https://app.example.com"]
    if parsed.username is not None or parsed.password is not None:
        # `https://app.example.com@attacker.example` reads as our host and
        # *is* attacker.example: everything before the `@` is userinfo. Every
        # reset and invitation link would carry its token there (SEC-06).
        # Refused in every environment - there is no legitimate use.
        return [
            "APP_PUBLIC_URL must not contain credentials or an '@'; the host a "
            "link opens is whatever follows it"
        ]
    if parsed.query or parsed.fragment:
        # Templates append their own path and query. A base carrying either
        # produces a malformed link rather than an unsafe one, but a malformed
        # reset link is a reset that cannot be completed.
        return ["APP_PUBLIC_URL must be an origin and optional path, with no query or fragment"]
    return []


def _internet_origin_problems(value: str) -> list[str]:
    """APP_PUBLIC_URL on an internet-facing deployment (SEC-06).

    Decided on the *parsed* URL, never on its prefix: a string check for
    `https://` accepts `https://app.example.com@attacker.example`, which is a
    link to attacker.example. The scheme must be https, the host present, the
    port the default, and there may be no userinfo, query or fragment.
    """
    parsed = urlsplit(value.strip())
    problems: list[str] = []
    if parsed.scheme.lower() != "https":
        problems.append(
            "APP_PUBLIC_URL must be https in staging and production: reset and "
            "invitation tokens and payment callbacks travel in these links"
        )
    if not parsed.hostname:
        problems.append("APP_PUBLIC_URL must name a host")
    if parsed.username is not None or parsed.password is not None:
        problems.append("APP_PUBLIC_URL must not contain credentials or an '@'")
    try:
        port = parsed.port
    except ValueError:
        port = -1
    if port not in (None, 443):
        problems.append("APP_PUBLIC_URL must use the default https port")
    if parsed.query or parsed.fragment:
        problems.append("APP_PUBLIC_URL must have no query or fragment")
    return problems


def _cors_problems(origins: list[str]) -> list[str]:
    """CORS origins an internet-facing deployment may name (SEC-06, PD-1).

    The middleware runs with `allow_credentials=True`, so each entry is an
    origin trusted to read authenticated responses. Each must therefore be one
    exact https origin: not `*` (Starlette echoes any `Origin` back), not
    `null` (every sandboxed iframe and `file:` page sends it), not `http://`,
    and not a pattern such as `https://*.example.com` - Starlette compares
    literally, so that one matches nothing while reading as if it matched a
    great deal.
    """
    problems: list[str] = []
    for origin in origins:
        text = origin.strip()
        if text == "*":
            problems.append(
                "CORS_ORIGINS must name each allowed origin explicitly; "
                "'*' is not permitted with credentialed requests"
            )
            continue
        parsed = urlsplit(text)
        try:
            port = parsed.port
        except ValueError:
            port = -1
        if (
            text.lower() == "null"
            or parsed.scheme.lower() != "https"
            or not parsed.hostname
            or "*" in text
            or parsed.username is not None
            or parsed.password is not None
            or port not in (None, 443)
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            problems.append(
                f"CORS_ORIGINS entry {text!r} is not allowed in staging or "
                "production: each entry must be exactly https://host, with no "
                "wildcard, port, path, credentials, or the literal 'null'"
            )
    return problems


def _proxy_breadth_problems(entries: list[str]) -> list[str]:
    """Trusted proxies an internet-facing deployment may name (SEC-06).

    A trusted peer may set `X-Real-IP`, which is the identity the per-address
    authentication limit counts by. Trusting `0.0.0.0/0` - or any public range
    - lets every client on the internet choose its own bucket. Only loopback
    and private networks are accepted: the proxy is infrastructure this
    deployment runs, and a Docker or VPC network is private address space.
    """
    problems: list[str] = []
    for network in parse_trusted_proxies(entries):
        if network.prefixlen == 0 or not (network.is_private or network.is_loopback):
            problems.append(
                f"TRUSTED_PROXY_IPS entry {str(network)!r} is not allowed in "
                "staging or production: name the reverse proxy's own private or "
                "loopback address or network, never a public or all-address range"
            )
    return problems


def _google_problems(
    *,
    client_id: str | None,
    client_secret: str | None,
    redirect_uri: str | None,
    require_https: bool,
) -> list[str]:
    """Whether Google sign-in is configured well enough to be switched on.

    Checked at startup rather than discovered at the first login, because every
    failure in here is total and invisible from this side: a wrong client id or
    redirect uri means Google refuses every authorization request, and the only
    error message the user ever sees is on Google's domain and says nothing
    about which of our values was wrong.

    Note what is *not* validated, because it is not configuration. The issuer is
    a constant in the verification module - a configurable trust anchor is not a
    feature. The audience is the client id itself, so there is nothing separate
    to check and no way for the two to disagree.
    """
    problems: list[str] = []

    if not client_id:
        problems.append("GOOGLE_CLIENT_ID must be set when GOOGLE_ENABLED is true")
    elif not client_id.strip().endswith(_GOOGLE_CLIENT_ID_SUFFIX):
        problems.append(
            "GOOGLE_CLIENT_ID must be the OAuth client id issued by Google, "
            f"which ends in {_GOOGLE_CLIENT_ID_SUFFIX}"
        )

    if not client_secret:
        problems.append("GOOGLE_CLIENT_SECRET must be set when GOOGLE_ENABLED is true")
    elif client_id and client_secret.strip() == client_id.strip():
        # A paste error worth naming, because the resulting failure is an
        # `invalid_client` from Google that looks like a Google problem.
        problems.append("GOOGLE_CLIENT_SECRET must not be the same value as GOOGLE_CLIENT_ID")

    if not redirect_uri:
        problems.append("GOOGLE_REDIRECT_URI must be set when GOOGLE_ENABLED is true")
        return problems

    parsed = urlparse(redirect_uri.strip())
    scheme = parsed.scheme.lower()
    if scheme not in _PUBLIC_URL_SCHEMES:
        # The allowlist is what refuses `javascript:`, `data:` and a
        # protocol-relative `//host/path`, which urlparse reports with an empty
        # scheme. This value is never request input - no code path reads a
        # redirect target from a caller - so this guards a typo in deployment
        # configuration rather than an attack.
        problems.append(
            "GOOGLE_REDIRECT_URI must be an http or https URL; it is handed to "
            "Google as the address a browser is returned to"
        )
    elif require_https and scheme != "https":
        problems.append(
            "GOOGLE_REDIRECT_URI must be https in production: a single-use "
            "authorization code travels back to it in the query string"
        )

    if not parsed.netloc:
        problems.append(
            "GOOGLE_REDIRECT_URI must include a host, such as "
            "https://app.example.com/auth/google/callback"
        )

    if parsed.fragment:
        problems.append(
            "GOOGLE_REDIRECT_URI must not contain a fragment: RFC 6749 forbids "
            "one and Google refuses to register it"
        )

    return problems


# The only algorithms this application can be configured with. HMAC only:
# the signing key is a shared secret, so an asymmetric algorithm could only
# ever be configured wrongly here, and `none` is not an algorithm.
ALLOWED_JWT_ALGORITHMS: Final = frozenset({"HS256", "HS384", "HS512"})

# The hosts an inbound media download may send the Meta access token to
# (MEDIA-01), as roots: each matches itself and its subdomains on a label
# boundary, never by suffix. The families the Graph API and its CDN answer with
# in the documentation and in the audit's captured redirect chain. The real
# production chain is confirmed in deployment verification (DV-1) before
# launch, and this list changes by configuration rather than by release.
DEFAULT_META_MEDIA_HOST_ROOTS: Final[tuple[str, ...]] = (
    "graph.facebook.com",
    "fbsbx.com",
    "fbcdn.net",
)
VALID_LOG_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET"})


#: Channel names `PAUSED_CHANNELS` accepts. Restated rather than imported, so
#: configuration loads without the models; a test holds it equal to `Channel`.
KNOWN_CHANNELS: Final[frozenset[str]] = frozenset({"whatsapp", "instagram", "messenger"})


class Settings(BaseSettings):
    """Typed application settings loaded from the environment."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    app_name: str = "Wasla"
    environment: Environment = "local"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    # The interactive reference. When unset it follows the environment: on in
    # `local` and `test`, off everywhere else - staging is internet-reachable
    # and is held to production's rule (PD-1). Set explicitly it is refused in
    # staging and production; see `_validate_hardening`.
    docs_enabled: bool = True

    # Observability
    log_level: str = "INFO"
    log_format: LogFormat = "json"
    health_check_timeout_seconds: float = Field(default=2.0, gt=0)
    # Whether this process serves `/metrics`. On by default: an operator who
    # has to switch telemetry on is an operator who will not have it during
    # the first incident. The endpoint carries no customer data by
    # construction - `app.shared.observability.metrics` refuses an identifier as a label - and
    # `nginx.conf` refuses the path on the public listener, so what it exposes
    # is reachable from the internal network and from nowhere else (ADR-070).
    metrics_enabled: bool = True
    # How long a worker's claim on a queued job is good for before a recovery
    # pass may reclaim it. Workers renew the leases they hold every third of
    # this, so it does not have to cover the longest job anybody might run -
    # it only has to be comfortably longer than one renewal interval plus a
    # slow Redis (ADR-074). Two minutes means a crashed worker's job is back in
    # play inside a few minutes rather than never.
    queue_visibility_timeout_seconds: float = Field(default=120.0, ge=30.0, le=3600.0)
    # Where the backup process leaves its machine-readable outcome, so the
    # API can publish how long it has been since a backup last reached its
    # off-host destination. Unset means this deployment does not mount one and
    # the backup series are simply absent - which is itself alertable, and
    # honest, rather than a zero that looks like a fresh backup (ADR-075).
    backup_status_path: str | None = None
    # Whether this process exports distributed traces. Off by default, which is
    # the opposite of `metrics_enabled` above and deliberately so: metrics are
    # served from this process on request and cost nothing when nobody scrapes,
    # whereas tracing needs somewhere to send spans and a deployment without a
    # collector has nowhere. Off, the SDK is never built and the exporter is
    # never imported.
    tracing_enabled: bool = False
    # The rest of tracing is configured through OpenTelemetry's own standard
    # variable names rather than Wasla-specific ones, so a deployment configures
    # this the way it configures every other OTLP producer it runs. They are
    # declared as settings all the same, because `TRACING_ENABLED` has to be
    # able to refuse a half-configured deployment at start-up rather than
    # discover it during an incident.
    otel_service_name: str | None = None
    otel_exporter_otlp_endpoint: str | None = None
    # The fraction of traces kept, applied once per trace and inherited by
    # everything downstream (`ParentBased`). Deliberately one number for the
    # whole deployment: sampling that varied by tenant, route or payment would
    # put two populations in one dataset with no way to tell them apart.
    otel_traces_sampler_arg: float = Field(default=1.0, ge=0.0, le=1.0)

    # HTTP
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    request_id_header: str = "X-Request-ID"

    # Security
    jwt_secret: str = PLACEHOLDER_SECRET
    # Constrained to symmetric HMAC, and validated below. The setting exists so
    # a deployment can move to a longer digest, not so it can choose a family:
    # `jwt_secret` is a shared secret, and handing an asymmetric algorithm a
    # shared secret is how key-confusion bugs are built.
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = Field(default=900, gt=0)
    refresh_token_ttl_seconds: int = Field(default=1_209_600, gt=0)

    # PostgreSQL
    database_url: str = "postgresql+asyncpg://wasla:wasla@localhost:5432/wasla"
    database_echo: bool = False
    database_pool_size: int = Field(default=5, ge=1)
    database_max_overflow: int = Field(default=10, ge=0)
    database_pool_timeout: float = Field(default=30.0, gt=0)
    database_pool_recycle_seconds: int = Field(default=1800, gt=0)
    database_connect_timeout_seconds: float = Field(default=5.0, gt=0)
    # Bounds on what one session may hold, applied to every connection the
    # application's pool opens (DB-007). Before, all three were 0 - unbounded -
    # so one stuck lock wait or one transaction left open across a slow call
    # held a pooled connection for ever, and fifteen of them emptied a replica.
    # The values are an order of magnitude beyond anything measured: the
    # slowest hot query is ~40 ms at 200k-row scale, settlement holds its rows
    # for tens of milliseconds, and no transaction waits on a provider since
    # DB-008. Migrations and backups build their own connections and are not
    # bounded by these; a workspace purge raises its own (see
    # `WorkspacePurgeService`). 0 switches one off.
    database_statement_timeout_ms: int = Field(default=30_000, ge=0)
    database_lock_timeout_ms: int = Field(default=5_000, ge=0)
    database_idle_in_transaction_timeout_ms: int = Field(default=60_000, ge=0)

    # Redis
    redis_url: str = "redis://localhost:6379/0"
    redis_max_connections: int = Field(default=20, ge=1)
    redis_socket_timeout_seconds: float = Field(default=5.0, gt=0)

    # OpenAI: configuration only until the AI phase lands
    openai_api_key: str | None = None
    openai_model: str = "gpt-4.1-mini"
    openai_embedding_model: str = "text-embedding-3-small"
    # The model an embedding-model switch builds shadow generations in (RQ-25,
    # FX-4.1). Unset outside a switch. Changing `openai_embedding_model` itself
    # moves every workspace not yet switched at once and hides its documents
    # until they are re-indexed (RV-11); the switch is the supported path:
    # set this, `embedding-switch start`, `build`, `flip` per workspace, and
    # only once every workspace has flipped make it the model and unset this.
    openai_embedding_model_next: str | None = None
    # Separate from the chat model on purpose. Describing every photograph a
    # business receives is a recurring cost with its own budget, and a workspace
    # may reasonably want a cheaper model for it than the one that answers.
    openai_vision_model: str = "gpt-4.1-mini"
    openai_transcription_model: str = "gpt-4o-mini-transcribe"
    # Runs on every customer message, so it is the model whose cost scales with
    # traffic rather than with usage of one feature. Separate from the chat
    # model so a workspace can classify cheaply and answer well.
    openai_sentiment_model: str = "gpt-4.1-mini"
    openai_timeout_seconds: float = Field(default=60.0, gt=0)
    # Which models a workspace may point an agent at, and how much output it may
    # buy per call. Both are cost controls, and both belong here rather than in
    # the schema: the schema cannot see configuration, and a deployment paying
    # the provider bill is the only party that can say what it is willing to
    # fund. Empty means "no restriction", which is the right default for a
    # single-tenant or development deployment and the wrong one for a SaaS -
    # `.env.example` sets an explicit list for that reason.
    #
    # `openai_model` above is always permitted whatever this says: it is the
    # fallback every agent gets when it names none, so a list that excluded it
    # would make the default agent unbuildable.
    openai_allowed_models: list[str] = Field(default_factory=list)
    # The ceiling on `agents.max_output_tokens`, and the default when an agent
    # names none. A null there previously meant "whatever the provider's own
    # default is", which is an unbounded per-call spend nobody chose.
    openai_max_output_tokens: int = Field(default=2_048, ge=1, le=MAX_AGENT_OUTPUT_TOKENS)
    # A new agent is created holding an enabled `search_knowledge` grant (RQ-11,
    # RC-7): an agent created without one answered from its prompt alone while
    # the workspace's documents sat unread, and nothing said so. Read-only,
    # which is why it alone is on by default. Existing agents are not changed.
    agent_default_knowledge_grant: bool = True

    # Knowledge retrieval (RAG remediation part 2, G9). Every behaviour that
    # changes what an agent retrieves or says and needs a calibration this
    # deployment does not have yet ships off; a workspace may override each one
    # (`tenants.knowledge_settings`, `PATCH /knowledge/settings`).
    #
    # The exact-word channel beside the vector one (RQ-15): needs no calibration.
    rag_hybrid_enabled: bool = True
    # ... and for questions that name no identifier too. Off: an OR of a
    # question's common words matches most chunks of a large workspace, and
    # ranking them cost +97 ms p95 at 12,000 chunks against a +15 ms budget.
    rag_hybrid_all_questions: bool = False
    # One small-model call scoring each search's candidates (RQ-16). Off: it adds
    # a model call to every search and has not been measured on real traffic.
    # Needs `rag_rerank_model`, which must be an allowed model.
    rag_rerank_enabled: bool = False
    rag_rerank_model: str | None = None
    rag_rerank_timeout_seconds: float = Field(default=1.5, gt=0, le=10)
    # strong / partial / none from the best distance (RQ-13). Off until a real
    # distance distribution calibrates the cut-offs, which are per embedding
    # model: `{"text-embedding-3-small": [0.35, 0.55]}`. Enabled with no entry
    # for the current model, tiers stay inert.
    rag_confidence_tiers_enabled: bool = False
    rag_confidence_tiers: dict[str, tuple[float, float]] = Field(default_factory=dict)
    # Stop adding passages this much farther than the best one (FX-3.16). None:
    # inert until calibrated.
    rag_passage_margin: float | None = Field(default=None, gt=0, le=2)
    # Currency amounts and percentages in a reply checked against what the turn
    # retrieved (RQ-19): off | observe (count only) | correct (one corrective
    # round) | strict (withhold, hand to a colleague).
    rag_number_grounding: Literal["off", "observe", "correct", "strict"] = "observe"
    # A search on the customer's message before the first round (RQ-20). Off,
    # and inert until tiers are calibrated: only strong or partial matches are
    # injected.
    rag_preretrieval_enabled: bool = False
    # The sentiment classifier and the first round in parallel, sending gated on
    # the classification (RQ-20, amends AI-04). Off.
    rag_parallel_sentiment_enabled: bool = False

    # The query-embedding cache (RQ-26): a search's query vector kept in Redis
    # for a day under the workspace, the space and a hash of the folded query,
    # so a repeated question costs no embedding call. Vectors only - never a
    # passage - so nothing replaced or deleted can be served from it.
    rag_query_embedding_cache: bool = True
    rag_query_embedding_cache_ttl_seconds: int = Field(default=86_400, ge=60, le=7 * 86_400)
    # The knowledge-gap report (RQ-27): empty and weak searches kept 30 days for
    # a workspace's admins. Off until the Privacy audit (#18) has reviewed it.
    rag_gap_report_enabled: bool = False
    rag_gap_retention_days: int = Field(default=30, ge=1, le=90)
    # How many embedding batches of one document are in flight at once
    # (FX-4.8). One is the old, sequential behaviour.
    rag_embedding_concurrency: int = Field(default=3, ge=1, le=4)

    @field_validator(
        "rag_rerank_model", "rag_passage_margin", "openai_embedding_model_next", mode="before"
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        """`RAG_RERANK_MODEL=` and `RAG_PASSAGE_MARGIN=` in an env file mean "not set"."""
        return None if isinstance(value, str) and not value.strip() else value

    # Media
    # Which implementation of `MediaStorage` this deployment uses (ADR-077).
    #
    # `local` writes to `media_storage_path` and requires the API and worker to
    # share a volume, which is a single-host arrangement and the right one for
    # development. `s3` writes to an S3-compatible bucket and is the only
    # option that survives a second host or the loss of the first.
    #
    # Selecting `s3` without complete credentials is refused at start-up rather
    # than discovered when the first attachment arrives: a deployment that
    # silently fell back to local disk would be one whose media is not where
    # anybody thinks it is.
    media_storage_backend: Literal["local", "s3"] = "local"
    # Where downloaded attachments are written when the backend is `local`.
    media_storage_path: str = "/var/lib/wasla/media"
    # The bucket, and the credentials that reach it. Deliberately *not* the
    # `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` pair the backup container
    # holds: those two must stay out of every application process, because a
    # compromised API that could reach the backup bucket could delete the
    # database and every copy of it (ADR-075). Media and backups are different
    # buckets under different credentials, and the deployment drift guard
    # asserts both directions.
    media_s3_bucket: str | None = None
    # Empty means AWS itself. Set it for MinIO, Cloudflare R2, Wasabi,
    # Backblaze B2 or Ceph - one implementation covers all of them because
    # they speak the same protocol.
    media_s3_endpoint_url: str | None = None
    media_s3_region: str = "us-east-1"
    media_s3_access_key_id: str | None = None
    media_s3_secret_access_key: str | None = None
    # Path-style addressing (`endpoint/bucket/key`) rather than virtual-host
    # (`bucket.endpoint/key`). Required by MinIO and by most self-hosted
    # gateways, because there is no wildcard DNS in front of them.
    media_s3_path_style: bool = True
    # Asks the store to encrypt at rest, when the store supports being asked.
    # `AES256` is server-side encryption with provider-managed keys; empty
    # sends no header, which is right for a bucket that already has a default
    # encryption rule and for stores that reject the header.
    media_s3_server_side_encryption: str | None = None
    # How long one object request may take. Separate from the provider timeout
    # because this is infrastructure on the deployment network rather than
    # somebody else's API across the internet.
    media_s3_timeout_seconds: float = Field(default=30.0, gt=0)
    # How long a stored file is kept before the retention sweep removes it
    # (ADR-078). Zero disables the sweep, which is the default: deleting a
    # customer's conversation history is a decision a deployment makes, not one
    # a library makes for it.
    media_retention_days: int = Field(default=0, ge=0)
    # How many rows one retention pass claims. Bounded like every other sweep
    # here, so a deployment with a large backlog takes several passes rather
    # than one enormous transaction.
    media_retention_batch_size: int = Field(default=200, gt=0, le=5_000)
    # How often the retention sweep runs. Daily by default: retention is a date,
    # and sweeping harder would be querying constantly to learn nothing.
    media_retention_poll_seconds: float = Field(default=86_400.0, gt=0)
    # How long a processed WhatsApp webhook keeps its raw payload (DB-011).
    # Every inbound message and every delivery status is stored as Meta sent
    # it - customer text and phone numbers included - and nothing read it
    # afterwards, so it grew for the workspace's lifetime. After this many
    # days the retention sweep clears the payload of a *processed* event and
    # keeps its identity (event id, state, timestamps, workspace), which is
    # all webhook deduplication and recovery need. A received or failed event
    # keeps its payload until it is processed or looked at.
    whatsapp_event_payload_retention_days: int = Field(default=30, ge=1)
    whatsapp_event_redaction_batch_size: int = Field(default=1_000, gt=0, le=10_000)
    # How many messages one connection - one WhatsApp number - may send per
    # minute, counted across every sender on it: campaigns, follow-ups, agent
    # replies and people (OMNI-017, ADR-123). Unset, nothing is counted and a
    # campaign is spaced by its own `messages_per_minute` alone (ADR-026).
    connection_sends_per_minute: int | None = Field(default=None, ge=1)
    # How long Meta may stay unreachable - no connection at all - before a
    # campaign waiting on it is paused `provider_unreachable` for a person to
    # look at (CMP-07). Until then it waits, spending no recipient's attempts.
    campaign_provider_unreachable_pause_hours: float = Field(default=6.0, gt=0, le=168)
    # How many batches in a row may raise out of a campaign's sweep before it
    # is paused `repeated_batch_failure` rather than retried for ever (CMP-20).
    campaign_batch_failure_pause_after: int = Field(default=5, ge=1, le=1_000)
    # How old Meta's id for a campaign's header file may be before the worker
    # uploads the file again (HM-05). Meta: "Media IDs returned by the API
    # expire after 30 days" - so 25 days, five to spare. Bounded below that.
    campaign_header_media_refresh_seconds: int = Field(
        default=25 * 24 * 3600, ge=60, le=29 * 24 * 3600
    )
    # The Graph API version the one read of a number's messaging limit is made
    # on (LIM-01, ADR-146). `whatsapp_business_manager_messaging_limit` exists
    # on v24.0 and newer (changelog 2025-10-08); this call names that version
    # rather than raising `META_API_VERSION` for every request Wasla makes.
    meta_messaging_limit_api_version: str = "v24.0"
    # How old a number's stored messaging limit may be before scheduling a
    # campaign on it reads it again (LIM-01). Six hours: Meta raises a
    # portfolio's limit "within 6 hours" of qualifying, and a webhook says so
    # sooner where it is subscribed.
    campaign_messaging_limit_refresh_seconds: int = Field(default=6 * 3600, ge=60, le=7 * 24 * 3600)
    # The share of a business portfolio's messaging limit campaigns may use in
    # a moving 24 hours (LIM-04, ADR-146): campaigns stop at floor(share x
    # limit) unique people and wait for the window to move. The rest stays
    # free for follow-ups, manual templates and other numbers' work. A
    # platform setting, never a workspace's.
    campaign_portfolio_limit_share: float = Field(default=0.80, gt=0, le=1)
    # The longest one person's value - a name, an interest - may be before the
    # fallback is sent instead (PER-03). A fallback is held to it too.
    campaign_parameter_max_chars: int = Field(default=60, ge=1, le=1024)
    # How many test sends of its campaigns a workspace may make in a moving
    # 24 hours (PG-09).
    campaign_test_sends_per_day: int = Field(default=10, ge=1, le=1000)
    # How long after a campaign copy was accepted a customer's message counts
    # as their reply to it, and their opt-out as following it (PG-10).
    campaign_reply_attribution_seconds: int = Field(default=259_200, ge=3600, le=30 * 86_400)
    # How many recipient-list exports a workspace may make in an hour (PG-14).
    campaign_exports_per_hour: int = Field(default=5, ge=1, le=100)
    # One marketing message per customer per this many seconds, per workspace
    # (FREQ-01): across every campaign and every manual marketing template.
    campaign_contact_marketing_interval_seconds: int = Field(
        default=86_400, ge=3600, le=30 * 86_400
    )
    # Per-recipient header media (HMR-01, HMR-02): the most distinct files one
    # campaign may send, and the most of them one connection uploads a minute.
    campaign_header_media_max_files: int = Field(default=20, ge=1, le=100)
    campaign_header_uploads_per_minute: int = Field(default=20, ge=1, le=600)
    # Realtime hints (ADR-155): a workspace's Redis stream keeps this many
    # entries (approximately) for this long; a person holds at most this many
    # open streams, a workspace at most this many; a ticket lives this long; an
    # idle stream says it is alive this often.
    rt_stream_maxlen: int = Field(default=5000, ge=100, le=1_000_000)
    rt_stream_retention_seconds: int = Field(default=900, ge=60, le=86_400)
    rt_streams_per_user: int = Field(default=5, ge=1, le=100)
    rt_streams_per_workspace: int = Field(default=100, ge=1, le=10_000)
    rt_ticket_ttl_seconds: int = Field(default=60, ge=5, le=600)
    rt_keepalive_seconds: float = Field(default=15.0, gt=0, le=300)
    # Automatic follow-ups (FUS-05, ADR-151): a step is sent only while the
    # customer's window has at least this long left - the platform's own clock
    # for "24 hours" is not documented, and a sweep can be late.
    follow_up_window_margin_seconds: int = Field(default=1800, ge=60, le=6 * 3600)
    # The most reminders a workspace may set; never more than five (FUS-01).
    follow_up_sequence_max_steps: int = Field(default=5, ge=1, le=5)
    # A follow-up step whose model call fails is tried once more after this
    # long, then skipped `ai_unavailable` (FUS-04) - never a retry storm.
    follow_up_ai_retry_seconds: float = Field(default=60.0, ge=0, le=600)
    # Channels this deployment holds paused (OMNI-031, ADR-126): their inbound
    # is still stored and shown, and nothing is sent, fetched or answered by an
    # agent on them. The rollback for a misbehaving channel - a flag and a
    # restart, never removing its adapter, so no other channel's inbox breaks.
    # Comma-separated channel names; empty means every channel with an adapter
    # is operational.
    paused_channels: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # How long an AI conversation may go quiet before the next automated reply
    # discloses again that it is automated, on a channel whose policy requires
    # the disclosure - Messenger and Instagram (OMNI-041). Meta's policy says
    # "after significant lapses of time" without a number; a day is the default.
    automation_disclosure_gap_hours: int = Field(default=24, ge=1, le=24 * 30)
    # How long a signed URL for one outbound file lives, for a provider that
    # fetches media by URL (OMNI-040, ADR-128). Long enough for the provider to
    # fetch it; never more than an hour, whatever is set.
    media_signed_url_ttl_seconds: int = Field(default=600, ge=1, le=3600)
    # How far Wasla's own send clock may run ahead of a provider's when a read
    # watermark is compared with a message the provider never timestamped
    # (OMNI-042). Seconds, and bounded: a watermark is never taken to cover a
    # message sent well after it.
    watermark_clock_tolerance_seconds: int = Field(default=5, ge=0, le=60)
    # How long an upload intent must sit untouched before reconciliation treats
    # it as abandoned rather than in progress (ADR-087).
    #
    # Fifteen minutes, and the number is chosen from the failure it must not
    # cause. Too short and a pass verifies an object the original writer is
    # still putting - finds it absent, abandons the row, and then has the
    # finalisation land on a row it just changed. Too long and an attachment
    # stays invisible. Fifteen minutes is far longer than any single write can
    # take against a store on the deployment network (`MEDIA_S3_TIMEOUT_SECONDS`
    # is thirty seconds) and short enough that a colleague reloading a
    # conversation sees the file within the hour.
    media_upload_grace_seconds: float = Field(default=900.0, gt=0)
    # How often reconciliation looks. Minutes rather than days, because unlike
    # retention the thing it finds is a file somebody is waiting for.
    media_upload_recovery_poll_seconds: float = Field(default=300.0, gt=0)
    # How many intents one pass settles. Each costs a HEAD and, if the object is
    # there, one bounded GET - so this is the ceiling on how much a single pass
    # reads back from the store.
    media_upload_recovery_batch_size: int = Field(default=100, gt=0, le=5_000)
    # Larger than most of what WhatsApp permits, so the cap bites on video and
    # on nothing else. A file over it is recorded as skipped rather than
    # downloaded: the point is not to pay to move ninety megabytes in order to
    # discover there was nothing to read.
    media_max_bytes: int = Field(default=25 * 1024 * 1024, gt=0)
    # The whole of one download - Meta's descriptor, every redirect, the body -
    # measured on a wall clock (MEDIA-10). The HTTP client's timeouts are per
    # read, so a host dripping a byte just inside each one never tripped them,
    # and the download had no end at all. Must be shorter than the queue's
    # visibility timeout: a download still running when its lease lapsed would
    # otherwise be started a second time by the job's next holder. Enforced at
    # start-up (`_validate_media_deadlines`).
    media_download_deadline_seconds: float = Field(default=90.0, gt=0)
    # The same for reading a stored file: the store's GET and the vision call,
    # transcription or bounded PDF child that follows. The parser's own kill
    # (twenty seconds) is well inside it; a provider stall is what it is for.
    media_understanding_deadline_seconds: float = Field(default=120.0, gt=0)

    # Credential encryption at rest (ADR-034). A key ring: the first key
    # encrypts, every key decrypts, so rotation is prepending one. Each is 32
    # random bytes, base64. Empty means a workspace cannot store its own Meta
    # token at all - the platform token is used instead, and an attempt to
    # supply one is refused rather than stored in the clear.
    # `NoDecode` for the same reason `cors_origins` has it: without it
    # pydantic-settings tries to JSON-decode a list field straight from the
    # environment and raises before any validator runs, so a plain
    # comma-separated value - the only thing a container environment can
    # comfortably express - fails at start-up.
    credential_encryption_keys: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Independent HMAC key for deduplicating reusable Paymob tokens without
    # retaining or indexing their plaintext. Base64 of 32 random bytes.
    payment_token_fingerprint_key: str | None = None

    @field_validator("payment_token_fingerprint_key")
    @classmethod
    def validate_payment_token_fingerprint_key(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        try:
            decoded = base64.b64decode(value, validate=True)
        except (ValueError, TypeError) as error:
            raise ValueError("PAYMENT_TOKEN_FINGERPRINT_KEY must be base64") from error
        if len(decoded) != 32:
            raise ValueError("PAYMENT_TOKEN_FINGERPRINT_KEY must encode 32 bytes")
        return value

    # Request limits, enforced by the application rather than only by nginx.
    # nginx is one deployment topology, not a property of the software: run the
    # container directly and every limit configured there disappears.
    # Comfortably above the media cap, so an attachment upload is bounded by the
    # rule that understands attachments rather than by this blunt one.
    max_request_bytes: int = Field(default=32 * 1024 * 1024, gt=0)
    # The webhook's own cap: Meta's documented maximum and no more (OMNI-034).
    # "Webhook payloads can be up to 3 MB", and Meta batches up to a thousand
    # updates into one delivery; a burst of long Arabic replies - two bytes a
    # character - passed the old 1 MiB cap at 1.47 MB. A refused delivery is
    # refused identically on every retry for seven days, so a cap below Meta's
    # maximum is message loss, not protection. Still far below the 32 MB above,
    # which exists for media uploads by signed-in colleagues: this is the one
    # endpoint an unauthenticated caller can reach, and the signature is only
    # checked once the body has been read.
    webhook_max_request_bytes: int = Field(default=3 * 1024 * 1024, gt=0)
    # What a caller with no verifiable access token may send to any route
    # (SEC-02). JSON is parsed in full - at about nine times its size - before
    # validation and before the rate limiter, so this, not the 32 MB above, is
    # the pre-authentication memory bound. The largest public body is a
    # registration: a few hundred bytes.
    max_json_request_bytes: int = Field(default=64 * 1024, gt=0)
    # A signed-in caller, on any route not named in `UPLOAD_ALLOWANCES`. Holds
    # the largest current schema at its maximum even fully `\u`-escaped: an
    # agent's 20 000-character prompts, a campaign's 1 000 contacts.
    max_authenticated_request_bytes: int = Field(default=1024 * 1024, gt=0)
    # Knowledge-document submission: 400 000 characters as JSON, which is up to
    # twelve bytes each when a client escapes astral characters.
    max_document_request_bytes: int = Field(default=5 * 1024 * 1024, gt=0)
    # How long a handler may take. Bounds a pooled database connection being
    # held, not the client's patience. The WhatsApp webhook is exempt.
    request_timeout_seconds: float = Field(default=60.0, gt=0)

    # Which immediate peers are allowed to speak for the client behind them.
    # Empty is the safe default and means "there is no proxy": forwarding
    # headers are ignored entirely and the socket address is the client.
    #
    # This is not a convenience toggle. `X-Forwarded-For` is attacker-supplied
    # unless a proxy we control appended to it, and the shipped nginx uses
    # `$proxy_add_x_forwarded_for`, which *appends* - so the first entry is
    # whatever the caller sent. Trusting it lets anyone forge the identity that
    # authentication rate limiting counts by. Only when the connection actually
    # comes from a listed address is a forwarding header believed.
    #
    # `NoDecode` for the reason `cors_origins` has it: a comma-separated value
    # is the only thing a container environment expresses comfortably.
    trusted_proxy_ips: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # The secret the frontend tier signs the browser's address with (FEB-01,
    # ADR-190). The customer app and the console call the auth routes from
    # their own servers, so without it every person signing in would be
    # counted under the tier's address and share one budget. Unset - the
    # default - means the forward is never believed: the three headers are
    # ignored on every request and the identity is exactly what
    # `TRUSTED_PROXY_IPS` alone makes it. It must equal the value set on every
    # frontend Worker, and it is a `SecretStr` so no repr, log or dump of the
    # settings can print it. See `app/shared/http/client_ip_forward.py`.
    session_forward_secret: SecretStr | None = None

    # Rate limiting
    # Off by default in tests and on everywhere else, because a limiter that is
    # on in the suite makes every test order-dependent: the twentieth login in a
    # file would fail for a reason the test never mentions.
    rate_limit_enabled: bool = True
    # Authentication: per client address, since the caller has no identity yet.
    # Ten attempts a minute is generous for a person and hostile to a script.
    rate_limit_auth_per_minute: int = Field(default=10, gt=0)
    # Authentication, counted per *account* rather than per address. This is the
    # limit that survives a botnet: an address-based one counts the attacker's
    # machines, and they have more machines than we have patience. Deliberately
    # tighter than the address limit, because one person signing in does not
    # need many attempts a minute and a password sprayer needs exactly this.
    rate_limit_login_per_account_per_minute: int = Field(default=5, gt=0)
    # Reset requests are externally uniform and suppressed after this many
    # attempts for one canonical address in an hour. The client-address budget
    # remains in front of the route as an independent layer.
    rate_limit_password_reset_per_account_per_hour: int = Field(default=3, gt=0)
    # Everything else a workspace does, counted per workspace: the limit
    # protects the platform's shared resources. Sized for a busy team rather
    # than one person, who has the budget below.
    rate_limit_workspace_per_minute: int = Field(default=900, gt=0)
    # And per colleague within it, so one busy or broken browser runs out alone
    # instead of answering the whole team with 429.
    rate_limit_user_per_minute: int = Field(default=240, gt=0)
    # Broadcasts and template syncs, which are expensive per request and rare
    # per person. Deliberately much lower than the general workspace limit.
    rate_limit_campaign_per_minute: int = Field(default=30, gt=0)
    # Platform administration, counted per member of staff: enough for a person
    # working through a list, and slow for a script copying every company.
    rate_limit_platform_per_minute: int = Field(default=120, gt=0)

    # How recently platform staff must have signed in to change anything. An
    # open or stolen session can still read, and cannot suspend a company,
    # refund a payment or change a price.
    platform_recent_sign_in_seconds: int = Field(default=900, ge=60, le=3600)

    # Billing
    # The plan a workspace is entitled to when it has no subscription of its
    # own: every workspace that predates billing, and any created before one is
    # chosen. Named by code rather than by id so it is the same string in every
    # environment. A code that matches no plan leaves limits unenforced and logs
    # it, which is a better failure than taking a working deployment offline
    # over a missing catalogue row.
    default_plan_code: str = "starter"

    # A technical abuse ceiling, and explicitly **not** a product entitlement.
    #
    # How many workspaces a plan allows is `plans.limits["owned_workspaces"]`,
    # resolved per account by `WorkspaceEntitlementService`. This is the
    # backstop underneath it: a deployment with an empty plan catalogue, a plan
    # edited to unlimited by mistake, or a bug in the resolver would otherwise
    # leave `POST /workspaces` with no bound at all, and every workspace is a
    # tenant, a subscription and a row in every operator's dashboard.
    #
    # It is set far above anything a real customer reaches, because a ceiling
    # that a paying customer can hit is a pricing decision wearing a safety
    # label - and the moment it starts refusing legitimate use, somebody will
    # raise it rather than notice that the plan limit was the thing to change.
    # A refusal here is a defect to investigate, not an upsell.
    absolute_workspace_safety_limit: int = Field(default=100, ge=1)

    # How long a deleted workspace's operational data is kept before it is
    # erased (ADR-098).
    #
    # Deletion is a tombstone: access stops at once and the rows stay. This is
    # the window between those two things, and it exists because the mistake
    # deletion invites is irreversible - somebody closes the wrong workspace,
    # or closes one and then needs an export from it. Thirty days is the span
    # over which that is usually discovered.
    #
    # **The window is stamped onto the row at deletion, not read at purge
    # time.** Shortening this setting therefore affects workspaces deleted
    # afterwards and never brings forward the erasure of data already
    # tombstoned - the promise made to a customer is the one that was in force
    # on the day they left.
    #
    # Zero disables the purge sweep entirely: rows become due the moment they
    # are deleted, which is not what a zero-day retention should mean, so it is
    # refused by the bound below. A deployment that genuinely wants no purge
    # runs the worker set without `purge` in it.
    workspace_deletion_retention_days: int = Field(default=30, ge=1)

    # Dunning, in days from the moment an invoice was *issued* (ADR-061). That
    # anchor is the one the customer experienced - the day they were asked for
    # money - rather than a period boundary they never saw, and it is stable:
    # `issued_at` is written once and never rewritten, so neither threshold can
    # move under a workspace while it is being chased.
    #
    # The first is how long a renewal may go unpaid before the workspace is
    # marked behind. A week rather than a day: cards expire, finance
    # departments pay on Fridays, and a customer one working day late has not
    # stopped paying. `PAST_DUE` still serves.
    billing_past_due_days: int = Field(default=7, ge=1)
    # The second is when that grace ends and the workspace stops being served.
    # A month, which is long enough that somebody on holiday does not come back
    # to a dead product and short enough that the platform is not funding an
    # account nobody intends to pay for. Validated below to be strictly later
    # than the first: a hard threshold at or before the soft one would suspend
    # workspaces that were never given a chance to notice.
    billing_suspend_after_days: int = Field(default=30, ge=2)

    # How long an AI turn's hold on the workspace's allowance stays counted
    # (ENT-03, ADR-131). A turn holds one unit when it engages and settles it -
    # charged on a usable outcome, released otherwise - when generation ends.
    # A hold whose worker died never settles; past this age it stops counting
    # and the billing sweep releases it. Set above the longest a healthy turn
    # can take (a classification and three rounds of three sixty-second
    # attempts is twelve minutes), so a slow turn is never released while it
    # is still running - a late settle of one that was would still charge.
    ai_turn_hold_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    # How old a customer's message may be and still be answered by the AI when
    # its job was lost and the sweep found it (ARCH-02). Past it a colleague is
    # asked instead. Longer than the half hour a live job can take to be sure
    # it is lost.
    agent_turn_recovery_max_age_seconds: int = Field(default=3600, ge=1800, le=86400)
    # How long a workspace whose channel capacity fell below its active
    # connections keeps every connection working while an owner chooses which
    # to keep (ENT-14, ENT-15). After it, the oldest are kept and the rest
    # disabled - never released, never deleted.
    channel_capacity_grace_days: int = Field(default=7, ge=1, le=90)

    # Reconciling collection attempts whose outcome nobody knows (ADR-088).
    #
    # How long an attempt must have been outstanding before reconciliation
    # touches it. This is the whole of the concurrency story with the worker
    # that made it: an attempt started thirty seconds ago belongs to a job
    # that is very probably between its request and its finalisation, and
    # asking Paymob about it there races a settlement that is about to happen
    # anyway. Five minutes is far longer than the two calls a charge takes
    # against a twenty-second timeout, and short enough that a callback that
    # never arrives is chased within the hour.
    billing_reconciliation_grace_seconds: float = Field(default=300.0, gt=0)
    # How long one reconciler's claim on an attempt lasts. Written before the
    # lookup, so it is a lease rather than a record: a second worker skips a
    # row somebody is already asking about, and a worker that dies mid-lookup
    # leaves one that becomes claimable again when this elapses - which is why
    # there is no reaper for it.
    billing_reconciliation_lease_seconds: float = Field(default=900.0, gt=0)
    # How long Paymob must keep answering "no such reference" before that is
    # believed. **This is a money decision, not a timeout.** A provider that
    # has not finished indexing an event answers exactly as one that never
    # received the request, and only elapsed time separates them - so an
    # attempt is closed as never-sent, and its budget returned, after a full
    # day of the same answer rather than on the first one. The invoice waits;
    # it is not charged twice.
    billing_reconciliation_abandon_after_seconds: float = Field(default=86_400.0, gt=0)
    # How many attempts one pass resolves. Each costs a provider round trip,
    # so this bounds how long a pass can run - and on a healthy deployment
    # there is nothing here to find at all.
    billing_reconciliation_batch_size: int = Field(default=50, gt=0, le=1_000)
    # How long a *hosted* checkout's pending payment stays eligible for a
    # provider inquiry (BILL-09). A customer who paid on a Paymob page whose
    # callback was lost is found by the next pass after the grace period; a
    # page abandoned for a week is not asked about for ever. Older pending
    # payments remain visible under /platform/billing/reconciliation.
    billing_hosted_reconciliation_max_age_seconds: float = Field(default=7 * 86_400.0, gt=0)

    # Which processor collects money, if any (ADR-044). `manual` is the
    # existing behaviour and stays the default: it records what is owed and
    # waits for a human to confirm a bank transfer, which is how this product
    # has always billed and how every local deployment and test still does.
    billing_provider: Literal["manual", "paymob"] = "manual"

    # Paymob credentials. All three are separate secrets with separate jobs and
    # none is interchangeable with another:
    #   - the secret key authenticates *us to them* when creating an intention
    #   - the public key is not secret at all and goes in the checkout URL the
    #     customer's browser follows
    #   - the HMAC secret authenticates *them to us* on the callback, and is
    #     the only thing standing between a stranger and a forged payment
    # None has a default. A deployment that sets `BILLING_PROVIDER=paymob`
    # without them refuses to boot rather than failing at the first customer.
    paymob_secret_key: str | None = None
    paymob_public_key: str | None = None
    paymob_hmac_secret: str | None = None
    # Which payment integrations a checkout may use. Passed to Paymob's Create
    # Intention API as `payment_methods`, documented as "the Integration ID(s)
    # used to process the payment. Values can be provided as integers (e.g.,
    # 1256) or as names enclosed in quotes (e.g., "card")" - so both forms are
    # accepted here and neither is interpreted.
    #
    # **Nothing in this application knows what an entry means.** There is no
    # table mapping a number to card or wallet, because there is nothing this
    # code could do with one: the list is quoted to Paymob and Paymob decides
    # which methods to offer the customer. Switching from card to wallet, or
    # offering both, is this variable changing and no code changing.
    #
    # Test and live ids are different values and must match the mode of the
    # secret key used with them.
    paymob_integration_ids: Annotated[list[int | str], NoDecode] = Field(default_factory=list)
    # The Moto integration id, which is what Paymob gates merchant-initiated
    # charges on: both the MIT documentation and the Subscriptions Module
    # require one, and it is a distinct integration type that Paymob issues per
    # merchant rather than one the dashboard lets you create.
    #
    # None is the ordinary state and is not a misconfiguration. Without it,
    # renewals are collected by invoicing the customer and asking them to pay,
    # which is how this product billed before saved cards existed. With it,
    # `RecurringService` can debit a saved card when a renewal falls due.
    paymob_moto_integration_id: int | None = None
    # Integration ids a *customer* checkout's callback may legitimately carry,
    # beyond the numeric entries of `PAYMOB_INTEGRATION_IDS` (BILL-11). Needed
    # only when that list names methods ("card") rather than ids: a settled
    # transaction is bound to the integration it ran on, and a name has no id
    # to compare with. Left empty with only names configured, every checkout
    # callback is refused - which is the fail-closed direction.
    paymob_callback_integration_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)
    # The legacy API key, and a fourth Paymob credential rather than a spelling
    # of one of the other three. Paymob's transaction-inquiry API authenticates
    # with a bearer token minted from *this* key, not with the secret key that
    # creates intentions - so a deployment can charge cards perfectly well and
    # still be unable to ask what became of a charge.
    #
    # None is a supported state and not a misconfiguration: reconciliation
    # then has no way to resolve an attempt whose callback never arrived, so
    # the attempt stays unresolved, the invoice is never charged again, and
    # the backlog is visible as `wasla_payment_reconciliation_total`. Slow is
    # the safe direction; guessing is not (ADR-088).
    paymob_api_key: str | None = None
    # Chooses the API host *and* the checkout host, which are different hosts.
    # There is deliberately no sandbox setting: Paymob's documentation states
    # that test and live share a regional base URL and the keys decide the
    # mode, so a `PAYMOB_SANDBOX` flag would be a knob that controls nothing.
    paymob_region: Literal["egypt", "uae", "oman", "saudi"] = "egypt"

    # Meta / WhatsApp: configuration only until the WhatsApp phase lands
    meta_app_id: str | None = None
    meta_app_secret: str | None = None
    # The secret each Meta product's webhooks are signed with, where it is not
    # `META_APP_SECRET` (OMNI-050). Meta documents Instagram's as "your app's
    # App Secret" without saying which secret an Instagram-Login app uses;
    # unset, each falls back to `META_APP_SECRET`. Read by
    # `webhook_signing_secret`; the signature verifier already takes the secret
    # as a parameter.
    meta_instagram_app_secret: str | None = None
    meta_messenger_app_secret: str | None = None
    meta_verify_token: str | None = None
    meta_access_token: str | None = None
    # Checked against `META_API_SUNSETS` at start-up, which warns when this
    # version is inside its final 90 days. See `api_version_warning`.
    meta_api_version: str = "v21.0"
    # WhatsApp Embedded Signup (ADR-204). The Facebook Login for Business
    # configuration id the owner creates in the App Dashboard; empty, Embedded
    # Signup is not offered and only the access-token form connects a number.
    meta_embedded_signup_config_id: str | None = None
    # The Embedded Signup version sent in `extras.version` (EXT-ES-01: v5 is the
    # latest, v4 still served; v2 and v3 were deprecated on 2026-10-15).
    meta_embedded_signup_version: Literal["v4", "v5"] = "v5"
    # The Graph version of the onboarding calls only - the code exchange,
    # subscribed_apps, register, the Coexistence read and smb_app_data (OQ-9,
    # the ADR-146 precedent). META_API_VERSION is not moved by this.
    meta_onboarding_api_version: str = "v27.0"
    # Whether a number already in the WhatsApp Business app may be connected
    # (Coexistence, EXT-ES-02). False sends v5's documented opt-out.
    meta_embedded_signup_coexistence: bool = True
    # The reminder to open the WhatsApp Business app, in days (OQ-11): a margin
    # under Meta's "approximately 14 days" of PRIMARY_INACTIVITY (EXT-ES-32).
    coexistence_reminder_days: int = Field(default=13, ge=1, le=14)
    # Meta's limit on new WhatsApp accounts onboarded in a rolling 7 days
    # (EXT-ES-18, OQ-12): 10 until Meta raises it. Counted across the platform.
    meta_onboarding_weekly_limit: int = Field(default=10, ge=1, le=10_000)
    # Where a media download may carry the Meta token (MEDIA-01). A hop to any
    # other host is refused outright rather than fetched without the token: a
    # provider response naming a host outside this list is not a file Meta is
    # serving. Comma-separated; `NoDecode` for the reason `cors_origins` has it.
    meta_media_host_roots: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_META_MEDIA_HOST_ROOTS)
    )

    # Email (ADR-042). Off by default: a deployment that has not configured a
    # sender is a deployment that sends nothing, and every enqueue is a no-op
    # rather than a row that waits forever. Delivery is asynchronous through
    # the outbox and the email worker; the API process never sends, which is
    # why RESEND_API_KEY is validated by the sending process at startup
    # (app.modules.notifications.providers.build_email_provider) rather than
    # here - requiring it globally would force a credential into a container
    # that never uses it.
    email_enabled: bool = False
    email_provider: Literal["resend", "fake"] = "resend"
    resend_api_key: str | None = None
    # Verifies Resend webhook signatures (Svix scheme). Absent means the
    # webhook endpoint refuses every delivery rather than trusting any.
    resend_webhook_secret: str | None = None
    email_from: str | None = None
    email_reply_to: str | None = None
    # The public origin emailed links point at. Configured, never derived
    # from a request: a reset link built from a Host header is a reset link
    # an attacker can aim at their own origin.
    app_public_url: str | None = None
    # The API's own public origin (FEB-12). Configured, never derived from a
    # request. The payment provider's server-to-server callback is built on it,
    # because the app's origin (a Cloudflare Worker) does not serve the API.
    # Required with BILLING_PROVIDER=paymob in staging and production; where it
    # is unset elsewhere the callback falls back to APP_PUBLIC_URL, the
    # single-origin local stack.
    api_public_url: str | None = None
    email_max_attempts: int = Field(default=8, gt=0)
    email_worker_poll_seconds: float = Field(default=10.0, gt=0)

    # Email verification (docs/EMAIL_VERIFICATION.md). Both bounds are enforced
    # by the field rather than by the production validator below, and that is
    # the stronger choice: an unusable lifetime is unsafe in staging and in a
    # developer's container too, so the value is refused wherever it is set.
    #
    # Refused rather than clamped, for the reason the service gives: silently
    # correcting configuration is how an operator comes to believe a code lives
    # for a day when it lives for an hour.
    #
    # The floor is a minute because anything shorter expires while somebody
    # switches to their mail client. The ceiling is an hour because the entire
    # security argument for six digits is that the window is small - a code
    # valid for a day is a password with twenty bits of entropy.
    email_verification_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    # Wrong answers one challenge tolerates before it is dead even for the
    # right code. Capped at ten: the code space is a million values, so a
    # ceiling an operator could raise to a thousand would turn the challenge
    # into something worth guessing. One is permitted because a deployment that
    # wants no second chances is making a defensible choice.
    email_verification_max_attempts: int = Field(default=5, ge=1, le=10)

    # Google sign-in (ADR-047, docs/GOOGLE_OAUTH.md). Off by default, and off
    # means the endpoints answer 404: a feature nobody configured does not
    # exist in this deployment, which is a different statement from 503's "it
    # is temporarily unwell, try again".
    #
    # Only four settings. The issuer is a constant in the verification module,
    # because a configurable trust anchor is not a feature anyone wants, and
    # the audience is the client id below rather than a fifth setting that
    # could disagree with it.
    google_enabled: bool = False
    google_client_id: str | None = None
    # Read by the API process and used in exactly one place: the direct
    # server-to-server token exchange. Never a build argument, never in an
    # image layer, never in a frontend bundle, never in a response body
    # including /health, and never logged.
    google_client_secret: str | None = None
    # Where Google returns the browser. Configuration, never request input:
    # nothing in this application reads a redirect target from a caller, which
    # is what makes open redirection structurally impossible here rather than
    # something a validator has to keep catching.
    google_redirect_uri: str | None = None

    @field_validator("connection_sends_per_minute", mode="before")
    @classmethod
    def _blank_allowance_is_unset(cls, value: object) -> object:
        """`CONNECTION_SENDS_PER_MINUTE=` left blank means no allowance, not an error."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("paused_channels", mode="before")
    @classmethod
    def _parse_paused_channels(cls, value: Any) -> Any:
        """A comma-separated list, a JSON array, or a list - of channel names."""
        if value is None:
            return []
        if isinstance(value, str):
            raw = value.strip()
            if raw.startswith("["):
                return json.loads(raw)
            return [item.strip().lower() for item in raw.split(",") if item.strip()]
        return value

    @field_validator("paused_channels", mode="after")
    @classmethod
    def _known_channels_only(cls, value: list[str]) -> list[str]:
        """A name that is no channel is a typo, refused at startup rather than ignored."""
        unknown = sorted(set(value) - KNOWN_CHANNELS)
        if unknown:
            raise ValueError(f"PAUSED_CHANNELS names unknown channels: {', '.join(unknown)}")
        return value

    @field_validator("paymob_callback_integration_ids", mode="before")
    @classmethod
    def _split_callback_integration_ids(cls, value: object) -> object:
        """A comma-separated list of integer ids, as the other list is written."""
        if isinstance(value, str):
            return [int(item.strip()) for item in value.split(",") if item.strip()]
        return value

    @field_validator("paymob_integration_ids", mode="before")
    @classmethod
    def _parse_integration_ids(cls, value: Any) -> Any:
        """Accept a JSON array, a comma-separated string, or a list.

        Comma-separated because that is what a container environment can
        express, following `credential_encryption_keys`.

        Numeric entries become integers and everything else stays a string,
        because Paymob's Create Intention API documents `payment_methods` as
        taking "the Integration ID(s) used to process the payment. Values can
        be provided as integers (e.g., 1256) or as names enclosed in quotes
        (e.g., "card")". Both forms are passed through untouched, so which
        payment methods a deployment offers stays a configuration question -
        which is the whole point of this setting.

        Nothing here decides what a method *is*. An id is an opaque token to
        this application: it is quoted to Paymob and Paymob decides what it
        means, so there is no table here mapping numbers to card or wallet and
        no way for one to fall out of date.
        """
        if value is None:
            return []
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                return json.loads(raw)
            return [_integration_token(item) for item in raw.split(",") if item.strip()]
        if isinstance(value, list):
            return [_integration_token(item) if isinstance(item, str) else item for item in value]
        return value

    @field_validator("paymob_integration_ids", mode="after")
    @classmethod
    def _check_integration_ids(cls, value: list[int | str]) -> list[int | str]:
        """Refuse entries that cannot be real, and refuse the same one twice.

        A duplicate is not harmless: the list is sent to the provider as the
        payment methods to offer, and a repeated entry offers the same method
        twice on the checkout page. A non-positive id is a parsing accident -
        `0` is what an empty field becomes if the split above is ever loosened
        - and it would silently disable a payment method rather than fail.

        Refused rather than de-duplicated, following the rule this file already
        follows for a lifetime out of range: silently correcting configuration
        is how an operator comes to believe something is set that is not.
        """
        for item in value:
            if isinstance(item, bool) or (isinstance(item, int) and item <= 0):
                raise ValueError("PAYMOB_INTEGRATION_IDS must all be positive integers or names")
            if isinstance(item, str) and not item.strip():
                raise ValueError("PAYMOB_INTEGRATION_IDS must not contain an empty entry")
        if len({str(item) for item in value}) != len(value):
            raise ValueError("PAYMOB_INTEGRATION_IDS must not repeat an entry")
        return value

    @field_validator("credential_encryption_keys", mode="before")
    @classmethod
    def _parse_encryption_keys(cls, value: Any) -> Any:
        """Accept a JSON array, a comma-separated string, or a list.

        Comma-separated is what a container environment can actually express,
        and the order matters: the first key is the one that encrypts.
        """
        if value is None:
            return []
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                return json.loads(raw)
            return [item.strip() for item in raw.split(",") if item.strip()]
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: Any) -> Any:
        """Accept a JSON array, a comma-separated string, or a list."""
        if value is None:
            return []
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                return json.loads(raw)
            return [item.strip() for item in raw.split(",") if item.strip()]
        return value

    @field_validator("meta_onboarding_api_version")
    @classmethod
    def _check_onboarding_api_version(cls, value: str) -> str:
        """A Graph version this release knows (meta_versions.py), never a free string."""
        from app.shared.config.meta_versions import KNOWN_API_VERSIONS

        if value not in KNOWN_API_VERSIONS:
            raise ValueError(
                f"META_ONBOARDING_API_VERSION {value!r} is not a Graph API version this "
                f"release knows: {', '.join(sorted(KNOWN_API_VERSIONS))}"
            )
        return value

    @field_validator("meta_embedded_signup_config_id")
    @classmethod
    def _blank_config_id_is_unset(cls, value: str | None) -> str | None:
        return value.strip() or None if isinstance(value, str) else value

    @field_validator("meta_media_host_roots", mode="before")
    @classmethod
    def _parse_meta_media_host_roots(cls, value: Any) -> Any:
        """Accept a JSON array, a comma-separated string, or a list.

        Normalised here, so an entry that is not a bare DNS name - a wildcard,
        a URL, an address - refuses to start the process instead of becoming
        a policy that matches nothing or something nobody meant. An empty list
        is refused too: it would make every media download fail, and a
        deployment wanting that should not be able to reach it by a typo.
        """
        if value is None:
            value = []
        if isinstance(value, str):
            raw = value.strip()
            if raw.startswith("["):
                value = json.loads(raw)
            else:
                value = [item.strip() for item in raw.split(",") if item.strip()]
        roots = normalize_roots(value)
        if not roots:
            raise ValueError("meta_media_host_roots must name at least one host")
        return list(roots)

    @field_validator("session_forward_secret", mode="before")
    @classmethod
    def _blank_forward_secret_is_unset(cls, value: Any) -> Any:
        """Compose forwards `${SESSION_FORWARD_SECRET:-}`: an empty value means unset."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("trusted_proxy_ips", mode="before")
    @classmethod
    def _parse_trusted_proxy_ips(cls, value: Any) -> Any:
        """Accept a JSON array, a comma-separated string, or a list."""
        if value is None:
            return []
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                return json.loads(raw)
            return [item.strip() for item in raw.split(",") if item.strip()]
        return value

    @field_validator("trusted_proxy_ips", mode="after")
    @classmethod
    def _check_trusted_proxy_ips(cls, value: list[str]) -> list[str]:
        """Refuse an entry that is not an address or a network.

        Fail-fast, in every environment, and the failure it prevents is one
        that produced no error at all. `docker-compose.prod.yml` shipped
        `TRUSTED_PROXY_IPS=nginx` - a Docker service name - and the comparison
        was against `request.client.host`, which is an IP. Nothing ever
        matched, so forwarding headers were ignored, every client on the
        internet shared one authentication rate-limit bucket, and HSTS was
        never emitted. All of that looked exactly like a correctly configured
        deployment (ADR-060).

        A hostname is refused rather than resolved. Resolving one would put the
        trust anchor for forwarding headers under whatever answers DNS, and
        this list exists precisely because that decision must not be
        influenceable from outside.
        """
        parse_trusted_proxies(value)
        return value

    @field_validator("jwt_algorithm", mode="before")
    @classmethod
    def _validate_jwt_algorithm(cls, value: Any) -> Any:
        """Refuse anything but the HMAC family.

        Two failures this closes, both configuration-only and both silent.

        **`none`.** PyJWT registers the null algorithm, and a deployment that
        set `JWT_ALGORITHM=none` would be listing it in the `algorithms=`
        allowlist that is otherwise the defence against algorithm confusion.
        The library happens to refuse a non-empty key for it today; relying on
        that is relying on somebody else's implementation detail to protect the
        thing that decides who a request is.

        **The asymmetric families.** `jwt_secret` is a shared secret. Naming
        `RS256` here would have the application verify with that string as a
        public key, which is the classic confusion: anyone who learns the
        "public" key can sign. There is no key-pair configuration in this
        application, so an asymmetric algorithm cannot be configured correctly -
        only incorrectly.

        Note that Google ID tokens *are* RS256, and are verified somewhere else
        entirely: `app/modules/identity/providers/google/` names its own algorithm as a
        literal and never reads this setting. The two token families are
        deliberately not interchangeable - different verifier, different key
        material, different issuer, different required claims.

        Refused at startup, so a misconfiguration is a container that will not
        boot rather than an authentication system that quietly stops meaning
        anything.
        """
        if not isinstance(value, str):
            return value
        algorithm = value.strip().upper()
        if algorithm not in ALLOWED_JWT_ALGORITHMS:
            allowed = ", ".join(sorted(ALLOWED_JWT_ALGORITHMS))
            raise ValueError(f"jwt_algorithm must be one of: {allowed}")
        return algorithm

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalise_log_level(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        level = value.strip().upper()
        if level not in VALID_LOG_LEVELS:
            allowed = ", ".join(sorted(VALID_LOG_LEVELS))
            raise ValueError(f"log_level must be one of: {allowed}")
        return level

    @property
    def embedded_signup_enabled(self) -> bool:
        """Whether this deployment can finish an Embedded Signup onboarding (CF-04).

        Every piece the server side needs: the app id and secret for the code
        exchange, the configuration id for the popup, a credential key to keep
        the business token and the PIN, and the verify token without which the
        webhook - and so every message on the number - cannot be subscribed.
        """
        return bool(
            self.meta_app_id
            and self.meta_app_secret
            and self.meta_embedded_signup_config_id
            and self.credential_encryption_keys
            and self.meta_verify_token
        )

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def is_testing(self) -> bool:
        return self.environment == "test"

    @property
    def is_developer_environment(self) -> bool:
        """Whether nothing outside this machine can reach the application.

        The question two guards actually need, and the one `is_production` was
        standing in for. `staging` is a first-class tier here and **must** be
        internet-reachable, because Meta delivers webhooks to it - so a check
        written as `is_production` left the tier most likely to hold real
        customer data with the weakest door: it accepted unsigned WhatsApp
        deliveries with no app secret configured, and it returned the exception
        class and message on a 500.

        Closed rather than open, deliberately, and for the same reason
        `_validate_hardening` below stopped keying the signing-key rule on
        `is_production`: an environment added later is on the safe side by
        default, instead of being lax until somebody remembers to name it.
        """
        return self.environment in DEVELOPER_ENVIRONMENTS

    @model_validator(mode="before")
    @classmethod
    def _default_docs_by_environment(cls, data: Any) -> Any:
        """Give `DOCS_ENABLED` a default that depends on where this runs (PD-1).

        Resolved from the environment only when nothing set it, so an explicit
        `DOCS_ENABLED=true` in staging is still visible to the validator below
        and refused there, rather than silently overridden.
        """
        if not isinstance(data, dict):
            return data
        if any(str(key).lower() == "docs_enabled" for key in data):
            return data
        environment = next(
            (value for key, value in data.items() if str(key).lower() == "environment"),
            "local",
        )
        return {**data, "docs_enabled": str(environment).strip() in DEVELOPER_ENVIRONMENTS}

    @property
    def is_internet_facing(self) -> bool:
        """Staging and production: reachable by strangers, held to one policy."""
        return not self.is_developer_environment

    @model_validator(mode="after")
    def _validate_media_deadlines(self) -> Settings:
        """Refuse a download deadline the queue lease cannot cover (MEDIA-10).

        A media job's lease is renewed while its worker lives, so this is not
        about a healthy worker losing its job. It is about the bound on one
        download being *meaningful*: a deadline at or past the visibility
        timeout is one a single stalled host can use to outlast a lease that
        failed to renew, and the job's next holder would then download the
        same file alongside it. Every environment, because the relationship is
        arithmetic rather than hardening.
        """
        if self.media_download_deadline_seconds >= self.queue_visibility_timeout_seconds:
            raise ValueError(
                "media_download_deadline_seconds must be shorter than "
                "queue_visibility_timeout_seconds"
            )
        return self

    @model_validator(mode="after")
    def _validate_hardening(self) -> Settings:
        """Fail fast rather than serve traffic with unsafe defaults.

        The signing-key rule deliberately applies to **every environment except
        `test`**, and that is a change from an earlier version which only checked
        it when `environment` was literally `production`.

        The old shape was unsafe in two ways that were easy to miss. `staging` is
        a first-class tier here - reachable from the internet, because Meta has
        to deliver webhooks to it - and it skipped the check entirely, so it ran
        on whatever `.env.example` shipped. And `environment` itself defaults to
        `local`, so a container started without `ENVIRONMENT` set skipped the
        check too: the guard protecting the key was opt-in through a field that
        defaults to the unprotected side.

        `jwt_secret` is not one credential among several. It is the only thing
        standing between a stranger and a token that names any user - including
        one carrying a platform role - because `get_current_user` trusts a valid
        signature completely. A key that ships in the repository is not a secret,
        it is a checksum, and no downstream check can compensate for it.

        `test` is exempt so the suite can build settings without ceremony. It is
        the one environment that never listens on a network.
        """
        problems: list[str] = []

        if self.billing_suspend_after_days <= self.billing_past_due_days:
            # Checked in every environment, including `test`, because this pair
            # is not a credential to be waved through locally - it is an
            # ordering, and an ordering that is wrong is wrong everywhere. With
            # the hard threshold at or before the soft one a workspace would be
            # suspended in the same sweep that first told it anything was
            # amiss, which is the opposite of what a grace period is for
            # (ADR-061).
            problems.append(
                "BILLING_SUSPEND_AFTER_DAYS must be greater than "
                f"BILLING_PAST_DUE_DAYS ({self.billing_past_due_days}); a workspace "
                "has to be told it is behind before service stops"
            )

        if not self.is_testing and (
            self.jwt_secret == PLACEHOLDER_SECRET or len(self.jwt_secret) < MINIMUM_SECRET_LENGTH
        ):
            problems.append(
                "JWT_SECRET must be a random value of at least "
                f"{MINIMUM_SECRET_LENGTH} characters; generate one with "
                "python -c 'import secrets; print(secrets.token_urlsafe(48))'"
            )

        forward_secret = self.session_forward_secret
        if (
            not self.is_testing
            and forward_secret is not None
            and len(forward_secret.get_secret_value().encode("utf-8")) < MINIMUM_SECRET_LENGTH
        ):
            # Optional, but when it is set it is what stands between a stranger
            # and choosing the bucket their sign-in attempts are counted in
            # (ADR-190): held to the signing key's rule above.
            problems.append(
                "SESSION_FORWARD_SECRET, when set, must be a random value of at least "
                f"{MINIMUM_SECRET_LENGTH} bytes, the same value on the API and every "
                "frontend Worker"
            )

        if self.is_internet_facing:
            # Staging and production share one policy (PD-1, SEC-06): staging
            # is internet-reachable - Meta delivers webhooks to it - and its
            # data is real enough to protect.
            if self.docs_enabled:
                problems.append(
                    "DOCS_ENABLED must be false: the interactive reference publishes "
                    "every route and schema, including platform administration"
                )
            # The middleware is configured with `allow_credentials=True`, so
            # every entry is an origin trusted to read authenticated answers.
            problems.extend(_cors_problems(self.cors_origins))
            problems.extend(_proxy_breadth_problems(self.trusted_proxy_ips))
            if not self.rate_limit_enabled:
                # The per-address and per-account limits are the only
                # anti-automation control in front of `/auth/login`. There is
                # no emergency-bypass architecture, so there is no off switch.
                problems.append(
                    "RATE_LIMIT_ENABLED must be true in staging and production: it "
                    "is the only brute-force control in front of authentication"
                )
            if self.app_public_url:
                problems.extend(_internet_origin_problems(self.app_public_url))
            if self.api_public_url:
                problems.extend(_internet_origin_problems(self.api_public_url))

        if self.is_production:
            if self.debug:
                problems.append("DEBUG must be disabled")
            if not self.meta_app_secret:
                # Without it the webhook cannot verify a Meta signature, and the
                # endpoint answers 503 to every delivery - a silent integration
                # outage that looks like Meta's fault.
                problems.append("META_APP_SECRET must be set so webhook signatures can be verified")
            if not self.meta_verify_token:
                # Without it the subscription handshake answers 503 (fail
                # closed), so Meta can never be pointed at this deployment.
                # Production requires Meta already - the app secret above - so
                # it requires the other half of the webhook contract too
                # (SEC-13).
                problems.append(
                    "META_VERIFY_TOKEN must be set so Meta can verify the webhook subscription"
                )

        if self.tracing_enabled and not self.otel_exporter_otlp_endpoint:
            # Checked in every environment including `test`, because it is not
            # a credential to be waved through locally - it is the difference
            # between tracing and the appearance of tracing. A deployment that
            # asked for spans and silently got none discovers that during the
            # incident they were for.
            problems.append(
                "OTEL_EXPORTER_OTLP_ENDPOINT must be set when TRACING_ENABLED is true; "
                "tracing has nowhere to export to"
            )
        elif self.tracing_enabled:
            problems.extend(_otlp_endpoint_problems(self.otel_exporter_otlp_endpoint or ""))

        if self.email_enabled and not self.is_testing:
            # Fail closed where email is *required*: a deployment that turned
            # it on and half-configured it should refuse to boot, not enqueue
            # rows that render broken links or send from nobody (ADR-042).
            if not self.email_from:
                problems.append("EMAIL_FROM must be set when EMAIL_ENABLED is true")
            elif not _EMAIL_SHAPE.match(self.email_from.strip()):
                # Checked here rather than discovered by the worker. A sender
                # the provider rejects is a *permanent* failure on every row,
                # so a typo in this one value silently discards every email
                # the deployment ever queues.
                problems.append(
                    "EMAIL_FROM must be a bare email address such as no-reply@example.com"
                )

            if not self.app_public_url:
                problems.append(
                    "APP_PUBLIC_URL must be set when EMAIL_ENABLED is true: emailed "
                    "links need a configured origin, never one derived from a request"
                )
            else:
                problems.extend(_public_url_problems(self.app_public_url))

            if not self.credential_encryption_keys:
                problems.append(
                    "CREDENTIAL_ENCRYPTION_KEYS must contain an AES-256 key when "
                    "EMAIL_ENABLED is true: verification, reset, and invitation "
                    "credentials may not be stored in plaintext"
                )

            if self.is_production and self.email_provider != "resend":
                problems.append(
                    "EMAIL_PROVIDER must be a real provider in production; "
                    "the fake delivers nothing and says it succeeded"
                )
                # RESEND_WEBHOOK_SECRET is deliberately *not* required here.
                # It is still required in production - by
                # `app.modules.notifications.providers.require_delivery_verification`,
                # called from `create_app` - and the move is the point: this
                # validator runs in every process, so demanding the secret here
                # forced it into the worker container, which never verifies a
                # webhook.
                # RESEND_API_KEY is kept out of the API by exactly this
                # reasoning; the two are now symmetric (ADR-063).

        if self.billing_provider == "paymob" and not self.is_testing:
            if not self.credential_encryption_keys:
                problems.append(
                    "CREDENTIAL_ENCRYPTION_KEYS must be set when BILLING_PROVIDER is paymob"
                )
            if not self.payment_token_fingerprint_key:
                problems.append(
                    "PAYMENT_TOKEN_FINGERPRINT_KEY must be set when BILLING_PROVIDER is paymob"
                )
            # Fail closed where money is involved, and in every environment
            # rather than only production: a staging deployment configured to
            # take payments and missing its HMAC secret would answer 503 to
            # every callback, so real transactions would complete at Paymob and
            # never be recorded here. That is the worst failure this subsystem
            # has - the customer is charged and gets nothing.
            if not self.paymob_secret_key:
                problems.append("PAYMOB_SECRET_KEY must be set when BILLING_PROVIDER is paymob")
            if not self.paymob_public_key:
                problems.append("PAYMOB_PUBLIC_KEY must be set when BILLING_PROVIDER is paymob")
            if not self.paymob_hmac_secret:
                # The one that is not merely configuration. Without it a
                # callback cannot be authenticated, and an endpoint that cannot
                # authenticate a payment notification must refuse every one.
                problems.append(
                    "PAYMOB_HMAC_SECRET must be set when BILLING_PROVIDER is paymob: "
                    "callbacks cannot be verified without it"
                )
            if not self.paymob_integration_ids:
                problems.append(
                    "PAYMOB_INTEGRATION_IDS must name at least one integration id; "
                    "an intention with no payment method is refused by Paymob"
                )
            if not self.app_public_url:
                # The callback URL is built from it, and a callback URL derived
                # from a request Host header is a callback an attacker can aim.
                problems.append(
                    "APP_PUBLIC_URL must be set when BILLING_PROVIDER is paymob: "
                    "the callback URL is built from it"
                )
            if self.is_internet_facing and not self.api_public_url:
                # The app's origin is a Worker with no payment webhook route, so
                # a callback built on it is taken at Paymob and never recorded
                # here (FEB-12). A refused boot is loud; a lost payment is not.
                problems.append(
                    "API_PUBLIC_URL must be set when BILLING_PROVIDER is paymob: the "
                    "provider's callback is built from it, and the app's origin does "
                    "not serve the API"
                )

            problems.extend(self._paymob_key_problems())

        if self.google_enabled and not self.is_testing:
            # Fail closed the same way email does, and for a sharper reason:
            # half-configured Google sign-in is a button that always fails, and
            # the only error message lives on Google's domain.
            problems.extend(
                _google_problems(
                    client_id=self.google_client_id,
                    client_secret=self.google_client_secret,
                    redirect_uri=self.google_redirect_uri,
                    require_https=self.is_production,
                )
            )

        if self.media_storage_backend == "s3":
            # Fail closed, and in *every* environment including `test`. The
            # other integrations here are optional features whose absence is a
            # button that does not appear; this one is a store that half the
            # system writes to and the other half reads from, and a deployment
            # that selected it and could not reach it would accept attachments
            # and then serve nothing back.
            #
            # Falling back to local disk instead would be worse than failing:
            # the API and the worker would each keep their own copy on their own
            # container, every download would be a coin toss, and nothing
            # anywhere would say so.
            if not self.media_s3_bucket:
                problems.append("MEDIA_S3_BUCKET must be set when MEDIA_STORAGE_BACKEND is s3")
            if not self.media_s3_access_key_id:
                problems.append(
                    "MEDIA_S3_ACCESS_KEY_ID must be set when MEDIA_STORAGE_BACKEND is s3"
                )
            if not self.media_s3_secret_access_key:
                problems.append(
                    "MEDIA_S3_SECRET_ACCESS_KEY must be set when MEDIA_STORAGE_BACKEND is s3"
                )
            if self.media_s3_endpoint_url:
                problems.extend(_object_store_endpoint_problems(self.media_s3_endpoint_url))

        if problems:
            raise ValueError(f"invalid {self.environment} configuration: " + "; ".join(problems))
        return self

    def _paymob_key_problems(self) -> list[str]:
        """Catch the two credential mistakes that produce a working-looking mess.

        Paymob issues the secret and public keys per *mode*, prefixed `sk_test_`
        / `sk_live_` and `pk_test_` / `pk_live_`, and documents that the keys
        decide whether a transaction is real - there is no sandbox host to point
        at, which is why this file has no sandbox flag.

        That makes a mismatched pair the dangerous case. A live secret key with
        a test public key creates a real intention and sends the customer to a
        test payment page, so nothing is ever collected and every callback is
        for money that does not exist. Nothing else in the system can notice:
        both halves look perfectly valid on their own.

        The second is a deployment that believes it is live and is not - test
        keys in production means every payment is pretend and every customer
        gets the product free.

        Matched by substring rather than prefix on purpose. Some regions issue
        keys with a country prefix ahead of the `sk_`, and refusing to boot over
        a shape this integration has not seen would be worse than the mistake
        being guarded against. A key with no recognisable mode at all is left
        alone for the same reason - it is reported only when its partner *does*
        declare one, because that is when they can be shown to disagree.
        """
        modes = {
            "PAYMOB_SECRET_KEY": _key_mode(self.paymob_secret_key, "sk"),
            "PAYMOB_PUBLIC_KEY": _key_mode(self.paymob_public_key, "pk"),
        }
        declared = {name: mode for name, mode in modes.items() if mode is not None}
        if len(set(declared.values())) > 1:
            names = ", ".join(sorted(declared))
            return [
                f"{names} are for different Paymob modes; a live secret key with a "
                "test public key creates real intentions behind a test payment page"
            ]
        if self.is_production and "test" in declared.values():
            return [
                "Paymob test keys must not be used in production: every payment "
                "would be pretend and every customer would get the product free"
            ]
        return []


def webhook_signing_secret(settings: Settings, product: str) -> str | None:
    """The secret a Meta product's webhooks are verified with (OMNI-050).

    `whatsapp`, `instagram` or `messenger`; a product-specific secret where one
    is configured, else `META_APP_SECRET`.
    """
    specific = {
        "instagram": settings.meta_instagram_app_secret,
        "messenger": settings.meta_messenger_app_secret,
    }.get(product)
    return specific or settings.meta_app_secret


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance."""
    return Settings()
