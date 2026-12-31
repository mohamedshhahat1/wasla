"""Authentication and authorization dependencies.

The tenant a request acts on is read from the signed access token, never from a
path, query or body parameter. There is therefore no request field a caller
could forge to aim a route at another workspace's data.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

import httpx
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.channels.registry import ChannelRegistry, default_registry
from app.core.dependencies import RedisDep, SessionDep, SettingsDep
from app.core.embedding_space import OPENAI_PROVIDER, EmbeddingSpace
from app.core.reauth import ReauthProofStore
from app.core.storage import MediaStorage, build_media_storage
from app.core.token_store import RefreshTokenStore
from app.db.models import Membership, PlatformRole, Tenant, TenantRole, TenantStatus, User
from app.db.models.billing import LimitKey
from app.db.models.knowledge import EMBEDDING_DIMENSIONS
from app.integrations.billing import build_checkout_provider
from app.integrations.openai.embeddings import build_http_client as build_embeddings_http_client
from app.integrations.whatsapp.onboarding import MetaOnboardingClient
from app.integrations.whatsapp.ownership import MetaOwnershipVerifier
from app.platform.access_audit import PlatformAccessAudit
from app.platform.hierarchy import require_platform_authority_over
from app.platform.platform_analytics import PlatformAnalyticsService
from app.platform.platform_billing import PlatformBillingService
from app.repositories.audit_repository import (
    AuditLogRepository,
    PlatformAuditLogRepository,
)
from app.repositories.billing_repository import PlanRepository
from app.repositories.membership_repository import MembershipRepository
from app.repositories.tenant_repository import TenantRepository
from app.repositories.user_repository import UserRepository
from app.services.account_service import AccountService
from app.services.agent_service import AgentService
from app.services.analytics_service import AnalyticsService
from app.services.auth_service import AuthService
from app.services.campaign_header_media_service import CampaignHeaderMediaService
from app.services.campaign_planner import CampaignPlanner
from app.services.campaign_segment_service import CampaignSegmentService
from app.services.campaign_service import CampaignService
from app.services.checkout_service import CheckoutService
from app.services.contact_service import ContactService
from app.services.credential_service import CredentialService, build_cipher
from app.services.custom_plan_offer_service import CustomPlanOfferService
from app.services.entitlement_service import Entitlement, EntitlementService
from app.services.follow_up_service import FollowUpService
from app.services.inbox_service import InboxService
from app.services.invitation_service import InvitationService
from app.services.invoice_service import InvoiceService
from app.services.knowledge_preview_service import KnowledgePreviewService
from app.services.knowledge_service import KnowledgeService
from app.services.knowledge_settings_service import KnowledgeSettingsService
from app.services.lead_service import LeadService
from app.services.media_service import MediaService
from app.services.membership_service import MembershipService
from app.services.messaging_limit_service import MessagingLimitService
from app.services.messaging_service import MessagingService
from app.services.payment_method_service import PaymentMethodService
from app.services.plan_catalog import PlanCatalog
from app.services.read_state_service import ReadStateService
from app.services.refund_service import RefundService
from app.services.sentiment_service import SentimentService
from app.services.subscription_service import SubscriptionService
from app.services.template_service import TemplateService
from app.services.topup_service import TopupService
from app.services.usage_service import UsageService
from app.services.whatsapp_account_service import WhatsAppAccountService
from app.services.whatsapp_onboarding_service import WhatsAppOnboardingService
from app.services.workspace_service import WorkspaceService
from app.shared.exceptions import AuthenticationError, NotFoundError, PermissionDeniedError
from app.shared.observability.telemetry import observe_auth_event
from app.shared.security.rate_limit import RateLimiter
from app.shared.security.security import TokenClaims, TokenType, decode_token
from app.workers.ingestion_queue import IngestionQueue

# auto_error is off so a missing header raises the same domain error as a bad
# one, and every failure leaves through the same response envelope.
bearer_scheme = HTTPBearer(auto_error=False, description="Access token")

BearerDep = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]


def get_auth_service(
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
) -> AuthService:
    """Built with a limiter as well as a token store.

    The limiter is for the per-account login budget, which the service applies
    rather than the route: the account it counts by is inside the request body,
    and a dependency that read the body to find it would consume the stream
    before the handler saw it.
    """
    return AuthService(
        session=session,
        settings=settings,
        token_store=RefreshTokenStore(redis),
        limiter=RateLimiter(redis),
    )


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def get_account_service(
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
) -> AccountService:
    """Account lifecycle and session revocation (ADR-036).

    Not workspace-scoped, and deliberately: an account is a global identity,
    so the authority to suspend one is the platform's rather than any
    workspace's. The routes decide who may call it.

    Settings are supplied because every state change here queues a notice to
    the account holder. That is an outbox row on this request's session
    (ADR-042), not a call to a provider, so the service still reaches nothing
    outside PostgreSQL.
    """
    # The proof store is wired here rather than left to the service to build,
    # so the one route that closes an account cannot be the one that forgot.
    return AccountService(session, settings=settings, reauth=ReauthProofStore(redis))


AccountServiceDep = Annotated[AccountService, Depends(get_account_service)]


def get_workspace_service(settings: SettingsDep, session: SessionDep) -> WorkspaceService:
    """Workspace lifecycle operations.

    Deliberately **not** built from `ActiveWorkspaceDep`, unlike
    `get_membership_service`. Two of its operations are platform authority over
    an arbitrary workspace and a third creates the workspace it acts on, so
    there is no tenant to bind here for most of the surface - and a provider
    that bound one would have to be duplicated for the routes that cannot use
    it.

    The tenant is therefore an argument at each call site, and every call site
    takes it from an `ActiveWorkspace` or is guarded by `PlatformStaffDep`.
    That is checked by reading the routes rather than enforced by the type, so
    it is worth stating plainly: **no route may pass this service a tenant id
    that came from a request body.**
    """
    return WorkspaceService(session, settings=settings)


WorkspaceServiceDep = Annotated[WorkspaceService, Depends(get_workspace_service)]


def get_invitation_service(
    settings: SettingsDep,
    session: SessionDep,
) -> InvitationService:
    """Built with settings because issuing an invitation queues its email.

    Delivery is an outbox row on this request's session (ADR-042), not a call
    to a provider, so the service still reaches nothing outside PostgreSQL.
    """
    return InvitationService(session=session, settings=settings)


InvitationServiceDep = Annotated[InvitationService, Depends(get_invitation_service)]


def get_whatsapp_account_service(
    settings: SettingsDep,
    session: SessionDep,
) -> WhatsAppAccountService:
    """Built with an ownership verifier and a credential service.

    The verifier is what makes a claim on a number provable rather than merely
    unique (ADR-037); without one the service refuses to connect anything, which
    is the intended failure. It is constructed from settings only for the Graph
    API version - it holds no credential of its own, and deliberately cannot
    reach the platform token, because a claim proven with the platform's
    credential would prove nothing about the workspace making it.

    A deployment with no encryption key configured still connects numbers: proof
    happens, the credential is simply not kept, and sending falls back to the
    platform token as it did before per-workspace credentials existed.
    """
    return WhatsAppAccountService(
        session=session,
        ownership=MetaOwnershipVerifier(api_version=settings.meta_api_version),
        credentials=CredentialService(settings),
        # The channel capacity guard resolves a workspace without a serving
        # subscription to this plan (ENT-08); from settings, never a request.
        default_plan_code=settings.default_plan_code,
        # Meta's messaging limit, read on connect, rotation and enable (LIM-01).
        limits=MessagingLimitService(session, settings=settings),
    )


WhatsAppAccountServiceDep = Annotated[
    WhatsAppAccountService,
    Depends(get_whatsapp_account_service),
]


def get_whatsapp_onboarding_service(
    settings: SettingsDep,
    session: SessionDep,
    accounts: WhatsAppAccountServiceDep,
) -> WhatsAppOnboardingService:
    """Embedded Signup (ADR-204), over the account service's own claim path.

    The onboarding client exists only where the deployment can finish an
    onboarding (CF-04); without it every Embedded Signup route answers
    `embedded_signup_disabled`, and nothing is sent to Meta.
    """
    client = (
        MetaOnboardingClient(
            app_id=settings.meta_app_id or "",
            app_secret=settings.meta_app_secret or "",
            api_version=settings.meta_onboarding_api_version,
        )
        if settings.embedded_signup_enabled
        else None
    )
    return WhatsAppOnboardingService(
        session=session,
        settings=settings,
        accounts=accounts,
        # The Embedded Signup proof is the assisted connect's (EX-08), on the
        # onboarding version: the token Meta just issued is read on it.
        ownership=MetaOwnershipVerifier(api_version=settings.meta_onboarding_api_version),
        client=client,
        credentials=CredentialService(settings),
        cipher=build_cipher(settings),
    )


WhatsAppOnboardingServiceDep = Annotated[
    WhatsAppOnboardingService,
    Depends(get_whatsapp_onboarding_service),
]


@dataclass(frozen=True, slots=True)
class CurrentUser:
    """The authenticated caller and the token they presented."""

    user: User
    claims: TokenClaims


async def get_current_user(
    settings: SettingsDep,
    session: SessionDep,
    credentials: BearerDep,
) -> CurrentUser:
    if credentials is None or not credentials.credentials:
        raise AuthenticationError("Authentication is required.")

    claims = decode_token(
        credentials.credentials,
        settings=settings,
        expected_type=TokenType.ACCESS,
    )
    user = await UserRepository(session).get_by_id(claims.subject)
    if user is None or not user.is_active:
        # The token is still signed and unexpired, but the account behind it is
        # gone or disabled, so it stops working now rather than at expiry.
        including_deleted = await UserRepository(session).get_by_id_including_deleted(
            claims.subject
        )
        reason = (
            "account_deleted"
            if including_deleted is not None and including_deleted.deleted_at is not None
            else "account_inactive"
        )
        observe_auth_event(event="access_token", outcome="blocked", reason=reason)
        raise AuthenticationError("The credentials are not valid.")
    if claims.token_version != user.token_version:
        # Revocation (ADR-036). The row is already loaded to check `is_active`
        # above, so this comparison costs no extra query - which is the whole
        # reason revocation can be immediate rather than waiting out the access
        # token's fifteen minutes.
        #
        # A token minted before the column existed carries no version at all and
        # lands here too, which is correct: it cannot be shown to be current.
        raise AuthenticationError("The credentials are not valid.")
    return CurrentUser(user=user, claims=claims)


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]


def require_verified_user(current_user: CurrentUserDep) -> CurrentUser:
    """Allow account/recovery actions but gate material business authority."""
    if current_user.user.email_verified_at is None:
        observe_auth_event(
            event="business_access",
            outcome="blocked",
            reason="email_unverified",
        )
        raise PermissionDeniedError(
            "Verify your email address before using workspace features.",
            error_code="email_verification_required",
        )
    return current_user


VerifiedUserDep = Annotated[CurrentUser, Depends(require_verified_user)]


@dataclass(frozen=True, slots=True)
class ActiveWorkspace:
    """The workspace a request is scoped to, and the caller's standing in it."""

    user: User
    membership: Membership
    tenant: Tenant

    @property
    def role(self) -> TenantRole:
        return self.membership.role


async def get_workspace_membership(
    current_user: VerifiedUserDep,
    session: SessionDep,
) -> ActiveWorkspace:
    """Resolve the workspace named by the token and the caller's live membership in it.

    The one place membership is decided (ADR-038, ADR-194). The membership is
    loaded on every request rather than trusted from the token, and only an
    *active* one authorises, so withdrawing someone's access takes effect at once
    instead of whenever their access token happens to expire. That is what makes
    revocation immediate without touching the token estate - which matters,
    because a token bump would sign the person out of every other workspace they
    belong to as well.

    Three different callers meet three different answers (FEB-07, WG-03):

    - an active member gets the workspace, suspended or not - a suspended
      workspace is refused one step later, by `get_active_workspace`, so that
      the one route a suspended workspace's banner needs can still answer;
    - somebody whose membership *here* was withdrawn is told so, 403
      `membership_revoked`: they knew the workspace, and "not found" would
      only make them think something broke;
    - somebody who never belonged gets the same 404 as a random id, so the
      answer says nothing about whether the workspace exists - and so does
      everybody once the workspace is deleted, which withdraws every membership.

    The revoked lookup runs only on the refusal path, so a member's request
    costs the one query it always did.
    """
    tenant_id = current_user.claims.tenant_id
    if tenant_id is None:
        raise PermissionDeniedError("No workspace is selected for this session.")

    memberships = MembershipRepository(session, tenant_id=tenant_id)
    tenants = TenantRepository(session)
    membership = await memberships.get_for_user(current_user.user.id)
    if membership is None:
        withdrawn = await memberships.get_any_for_user(current_user.user.id)
        if withdrawn is not None:
            # Deleting a workspace withdraws every membership in it; a deleted
            # workspace keeps the generic 404 it always answered - the person
            # was not removed, the workspace is gone.
            remaining = await tenants.get_by_id(tenant_id)
            if remaining is not None and remaining.deleted_at is None:
                raise PermissionDeniedError(
                    "You no longer have access to this workspace.",
                    error_code="membership_revoked",
                )
        # Exactly what every other scoped miss answers (`_require`): the
        # generic 404, logged the same way.
        membership = await memberships.require_for_user(current_user.user.id)

    tenant = await tenants.get_by_id(tenant_id)
    if tenant is None or tenant.deleted_at is not None:
        raise PermissionDeniedError("This workspace is not available.")
    return ActiveWorkspace(
        user=current_user.user,
        membership=membership,
        tenant=tenant,
    )


WorkspaceMembershipDep = Annotated[ActiveWorkspace, Depends(get_workspace_membership)]


async def get_active_workspace(workspace: WorkspaceMembershipDep) -> ActiveWorkspace:
    """The workspace a request may work in: a live membership in a workspace that is not suspended.

    Every workspace-scoped route resolves this. A suspended workspace answers
    403 `workspace_suspended` with the sentence it always had, so a client can
    tell "this workspace is paused" from "you may not do that" (FEB-07, WG-02).
    """
    if not workspace.tenant.is_active:
        raise PermissionDeniedError(
            "This workspace is not available.",
            error_code=(
                "workspace_suspended" if workspace.tenant.status is TenantStatus.SUSPENDED else None
            ),
        )
    return workspace


ActiveWorkspaceDep = Annotated[ActiveWorkspace, Depends(get_active_workspace)]


def get_membership_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> MembershipService:
    """Workspace-scoped, so no route can name a tenant of its own choosing.

    The role rules for removal are not expressible as a dependency - they depend
    on who the *target* is - so they live in the service. What is expressible is
    the workspace, and that is fixed here from the authenticated context.
    """
    return MembershipService(session=session, tenant_id=workspace.tenant.id)


MembershipServiceDep = Annotated[MembershipService, Depends(get_membership_service)]


def get_agent_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> AgentService:
    return AgentService(
        session=session,
        settings=settings,
        tenant_id=workspace.tenant.id,
    )


AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]


def get_campaign_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> CampaignService:
    """Workspace-scoped, and deliberately without a messaging service.

    Nothing reachable over the API sends a campaign message. Composing,
    targeting and scheduling are all database work; the sending happens in the
    worker, where ten thousand messages cannot hold a request open.
    """
    return CampaignService(
        session=session,
        tenant_id=workspace.tenant.id,
        # Scheduling is where a campaign's cost is committed, and the limit
        # depends on how many people it will reach.
        entitlements=EntitlementService(
            session,
            tenant_id=workspace.tenant.id,
            default_plan_code=settings.default_plan_code,
        ),
        # Reads Meta's messaging limit again before a schedule, when stale
        # (LIM-01).
        limits=MessagingLimitService(session, settings=settings),
        parameter_max_chars=settings.campaign_parameter_max_chars,
        header_media_max_files=settings.campaign_header_media_max_files,
    )


CampaignServiceDep = Annotated[CampaignService, Depends(get_campaign_service)]


def get_campaign_segment_service(
    session: SessionDep, workspace: ActiveWorkspaceDep
) -> CampaignSegmentService:
    """A workspace's saved segments (PG-06)."""
    return CampaignSegmentService(session, tenant_id=workspace.tenant.id)


CampaignSegmentServiceDep = Annotated[CampaignSegmentService, Depends(get_campaign_segment_service)]


def get_campaign_planner(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> CampaignPlanner:
    """Plans and ETAs for the active workspace's campaigns (LIM-05, PG-13)."""
    return CampaignPlanner(
        session,
        tenant_id=workspace.tenant.id,
        share=settings.campaign_portfolio_limit_share,
        cap_interval=timedelta(seconds=settings.campaign_contact_marketing_interval_seconds),
    )


CampaignPlannerDep = Annotated[CampaignPlanner, Depends(get_campaign_planner)]


def get_campaign_header_media_service(
    settings: SettingsDep,
    session: SessionDep,
    storage: MediaStorageDep,
    workspace: ActiveWorkspaceDep,
) -> CampaignHeaderMediaService:
    """Workspace-scoped: another workspace's header file answers not found (HM-02).

    The workspace's entitlements, because an upload reserves its storage
    capacity under the workspace's lock (ADR-091).
    """
    return CampaignHeaderMediaService(
        session=session,
        tenant_id=workspace.tenant.id,
        storage=storage,
        entitlements=EntitlementService(
            session,
            tenant_id=workspace.tenant.id,
            default_plan_code=settings.default_plan_code,
        ),
    )


CampaignHeaderMediaServiceDep = Annotated[
    CampaignHeaderMediaService, Depends(get_campaign_header_media_service)
]


def get_follow_up_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> FollowUpService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing.

    Settings are supplied even though no route dispatches a follow-up, so the
    service a request holds is the same one the worker holds.
    """
    return FollowUpService(
        session=session,
        tenant_id=workspace.tenant.id,
        settings=settings,
    )


FollowUpServiceDep = Annotated[FollowUpService, Depends(get_follow_up_service)]


def get_inbox_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> InboxService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing."""
    return InboxService(session=session, tenant_id=workspace.tenant.id)


InboxServiceDep = Annotated[InboxService, Depends(get_inbox_service)]


def get_read_state_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> ReadStateService:
    """The team's read positions in the active workspace (UR, ADR-198)."""
    return ReadStateService(session=session, tenant_id=workspace.tenant.id)


ReadStateServiceDep = Annotated[ReadStateService, Depends(get_read_state_service)]


def get_knowledge_service(
    session: SessionDep,
    redis: RedisDep,
    workspace: ActiveWorkspaceDep,
    settings: SettingsDep,
) -> KnowledgeService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing."""
    return KnowledgeService(
        session=session,
        tenant_id=workspace.tenant.id,
        queue=IngestionQueue(redis.client),
        space=EmbeddingSpace(
            provider=OPENAI_PROVIDER,
            model=settings.openai_embedding_model,
            dimensions=EMBEDDING_DIMENSIONS,
        ),
        # Where uploaded originals are kept for re-extraction (RQ-23): the same
        # store `get_media_storage` returns.
        storage=build_media_storage(settings),
    )


KnowledgeServiceDep = Annotated[KnowledgeService, Depends(get_knowledge_service)]


def get_knowledge_settings_service(
    session: SessionDep, workspace: ActiveWorkspaceDep, settings: SettingsDep
) -> KnowledgeSettingsService:
    """Workspace-scoped retrieval switches (G9)."""
    return KnowledgeSettingsService(
        session=session, tenant_id=workspace.tenant.id, settings=settings
    )


KnowledgeSettingsDep = Annotated[KnowledgeSettingsService, Depends(get_knowledge_settings_service)]


async def get_provider_http() -> AsyncIterator[httpx.AsyncClient]:
    """One request's HTTP client for a provider call; replaced in tests at the transport."""
    async with build_embeddings_http_client() as http:
        yield http


ProviderHttpDep = Annotated[httpx.AsyncClient, Depends(get_provider_http)]


def get_knowledge_preview(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
    settings: SettingsDep,
    http: ProviderHttpDep,
) -> KnowledgePreviewService:
    """The admin search preview, workspace-scoped (FX-3.9)."""
    return KnowledgePreviewService(
        session=session, tenant_id=workspace.tenant.id, settings=settings, http=http
    )


KnowledgePreviewDep = Annotated[KnowledgePreviewService, Depends(get_knowledge_preview)]


def get_lead_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> LeadService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing."""
    return LeadService(session=session, tenant_id=workspace.tenant.id)


LeadServiceDep = Annotated[LeadService, Depends(get_lead_service)]


def get_contact_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> ContactService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing (FEB-19)."""
    return ContactService(session=session, tenant_id=workspace.tenant.id)


ContactServiceDep = Annotated[ContactService, Depends(get_contact_service)]


def get_channel_registry() -> ChannelRegistry:
    """The channels this deployment operates, and which are paused (OMNI-031).

    A dependency of its own so a test can stand a registry with a paused or
    synthetic channel behind the real routes.
    """
    return default_registry()


ChannelRegistryDep = Annotated[ChannelRegistry, Depends(get_channel_registry)]


def get_messaging_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
    channels: ChannelRegistryDep,
) -> MessagingService:
    return MessagingService(
        session=session,
        settings=settings,
        tenant_id=workspace.tenant.id,
        channels=channels,
    )


MessagingServiceDep = Annotated[MessagingService, Depends(get_messaging_service)]


def get_media_storage(settings: SettingsDep) -> MediaStorage:
    """The file store this deployment is configured with.

    Returned as the protocol rather than the concrete class, which is what makes
    the choice between local disk and an object store a line here rather than a
    change in every service that touches a file (ADR-023, ADR-077).

    A deployment that selected `s3` and configured it incompletely never reaches
    this function: `Settings` refuses to construct. That matters more than it
    looks - falling back to local disk on a missing credential would give the
    API and the worker each their own copy on their own container, and every
    download would be a coin toss with nothing anywhere to say why.
    """
    return build_media_storage(settings)


MediaStorageDep = Annotated[MediaStorage, Depends(get_media_storage)]


def get_media_service(
    settings: SettingsDep,
    session: SessionDep,
    storage: MediaStorageDep,
    workspace: ActiveWorkspaceDep,
) -> MediaService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing.

    No WhatsApp client: nothing reachable over the API downloads from Meta.
    That happens in the worker, where it cannot hold a request open.
    """
    return MediaService(
        session=session,
        tenant_id=workspace.tenant.id,
        settings=settings,
        storage=storage,
    )


MediaServiceDep = Annotated[MediaService, Depends(get_media_service)]


def get_sentiment_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> SentimentService:
    """Workspace-scoped, and deliberately without an analyzer.

    Nothing reachable over the API classifies anything. Assessment happens in
    the worker, before an agent replies; what a request needs from this service
    is the one operation a person performs - giving a priority back.
    """
    return SentimentService(session=session, tenant_id=workspace.tenant.id)


SentimentServiceDep = Annotated[SentimentService, Depends(get_sentiment_service)]


def get_template_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> TemplateService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing.

    Settings are supplied because a sync calls Meta, which is the one thing in
    this service that leaves the process.
    """
    return TemplateService(
        session=session,
        settings=settings,
        tenant_id=workspace.tenant.id,
    )


TemplateServiceDep = Annotated[TemplateService, Depends(get_template_service)]


def get_usage_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> UsageService:
    """Workspace-scoped, and read-only.

    The recorder is deliberately absent: nothing a request does is metered by a
    route. Meters belong to the services that consume something, which is what
    keeps a meter in the same transaction as the work it measures (ADR-027).
    """
    return UsageService(session, tenant_id=workspace.tenant.id)


UsageServiceDep = Annotated[UsageService, Depends(get_usage_service)]


def get_analytics_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> AnalyticsService:
    """Workspace-scoped reporting. Recording happens in the services that act."""
    return AnalyticsService(session, tenant_id=workspace.tenant.id)


AnalyticsServiceDep = Annotated[AnalyticsService, Depends(get_analytics_service)]


def get_audit_log_repository(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> AuditLogRepository:
    """Workspace-scoped, so no route can read another workspace's trail."""
    return AuditLogRepository(session, tenant_id=workspace.tenant.id)


AuditLogRepositoryDep = Annotated[AuditLogRepository, Depends(get_audit_log_repository)]


def get_platform_audit_log_repository(session: SessionDep) -> PlatformAuditLogRepository:
    """Every entry, including the platform's own. Behind the platform role.

    The entries this exists to show are precisely the ones the people reading
    it generate, which is the point: the platform owner is not exempt.
    """
    return PlatformAuditLogRepository(session)


PlatformAuditLogRepositoryDep = Annotated[
    PlatformAuditLogRepository,
    Depends(get_platform_audit_log_repository),
]


def get_platform_access_audit(session: SessionDep) -> PlatformAccessAudit:
    """The trail platform staff leave when they read across workspaces.

    Staged in the request's own session, so `CommittingRoute` commits it before
    the response is emitted and a failure to record the access is a failure to
    serve it (ADR-095).
    """
    return PlatformAccessAudit(session)


PlatformAccessAuditDep = Annotated[PlatformAccessAudit, Depends(get_platform_access_audit)]


def get_plan_repository(session: SessionDep) -> PlanRepository:
    """The catalogue. Not workspace-scoped, because a plan belongs to nobody."""
    return PlanRepository(session)


PlanRepositoryDep = Annotated[PlanRepository, Depends(get_plan_repository)]


def get_plan_catalog(session: SessionDep) -> PlanCatalog:
    """The plan catalogue as customers see it: plans at their current versions."""
    return PlanCatalog(session)


PlanCatalogDep = Annotated[PlanCatalog, Depends(get_plan_catalog)]


def get_subscription_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> SubscriptionService:
    """Workspace-scoped, so no route can name a tenant of its own choosing."""
    return SubscriptionService(session, tenant_id=workspace.tenant.id)


SubscriptionServiceDep = Annotated[SubscriptionService, Depends(get_subscription_service)]


def get_entitlement_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> EntitlementService:
    """The one authority on what this workspace may do.

    The default plan code comes from settings rather than from a caller: it is
    what a workspace without a subscription is held to, and a route able to name
    it is a route able to grant itself a better plan.
    """
    return EntitlementService(
        session,
        tenant_id=workspace.tenant.id,
        default_plan_code=settings.default_plan_code,
    )


EntitlementServiceDep = Annotated[EntitlementService, Depends(get_entitlement_service)]


def get_invoice_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> InvoiceService:
    """Workspace-scoped, and deliberately without a payment provider.

    Nothing reachable by a workspace collects money. Reading an invoice back is
    database work; issuing and collecting happen in the worker and the platform
    layer.
    """
    return InvoiceService(session, tenant_id=workspace.tenant.id)


InvoiceServiceDep = Annotated[InvoiceService, Depends(get_invoice_service)]


def get_checkout_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> CheckoutService:
    """Workspace-scoped, and built with whatever provider is configured.

    Unlike `get_invoice_service` this one *does* carry a provider, because
    starting a checkout is the one thing a workspace does that reaches a
    processor. It still collects nothing itself: the provider is asked for a
    page to send the customer to, and the money is reported later by callback
    (ADR-044).

    `build_checkout_provider` returns None when `BILLING_PROVIDER` is manual,
    which is the default and the state every test and local deployment runs in.
    The service refuses to start a checkout in that state rather than the
    dependency failing to resolve - a workspace reading its invoices should not
    404 because nobody configured Paymob.
    """
    return CheckoutService(
        session,
        tenant_id=workspace.tenant.id,
        provider=build_checkout_provider(settings),
        default_plan_code=settings.default_plan_code,
    )


CheckoutServiceDep = Annotated[CheckoutService, Depends(get_checkout_service)]


def get_topup_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
    checkout: CheckoutServiceDep,
    settings: SettingsDep,
) -> TopupService:
    """Workspace-scoped top-ups (ADR-113), buying through the one checkout path."""
    return TopupService(
        session,
        tenant_id=workspace.tenant.id,
        checkout=checkout,
        default_plan_code=settings.default_plan_code,
    )


TopupServiceDep = Annotated[TopupService, Depends(get_topup_service)]


def get_custom_plan_offer_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
    checkout: CheckoutServiceDep,
) -> CustomPlanOfferService:
    """Workspace-scoped custom plan offers (ADR-114), paid through the one checkout path."""
    return CustomPlanOfferService(session, tenant_id=workspace.tenant.id, checkout=checkout)


CustomPlanOfferServiceDep = Annotated[
    CustomPlanOfferService, Depends(get_custom_plan_offer_service)
]


def get_refund_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> RefundService:
    """Workspace-scoped reversals, built with whatever provider is configured.

    Same shape as `get_checkout_service` and for the same reason: the provider
    is optional, and the service refuses rather than the dependency failing to
    resolve. A deployment billing manually has payments that no processor took,
    and asking to reverse one answers a conflict that says so.
    """
    return RefundService(
        session,
        tenant_id=workspace.tenant.id,
        provider=build_checkout_provider(settings),
    )


RefundServiceDep = Annotated[RefundService, Depends(get_refund_service)]


def get_payment_method_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> PaymentMethodService:
    """Saved cards for the active workspace.

    No provider: nothing here reaches a processor. Cards arrive on a signed
    callback, and all a customer may do through the API is choose between the
    ones they already have.
    """
    return PaymentMethodService(session, tenant_id=workspace.tenant.id)


PaymentMethodServiceDep = Annotated[PaymentMethodService, Depends(get_payment_method_service)]


def get_platform_billing_service(session: SessionDep) -> PlatformBillingService:
    """Invoice administration across workspaces, for platform staff only.

    Recording a payment asserts that somebody has seen the money, and voiding
    withdraws a bill. A workspace able to do either pays nothing.
    """
    return PlatformBillingService(session)


PlatformInvoiceServiceDep = Annotated[
    PlatformBillingService,
    Depends(get_platform_billing_service),
]


def get_platform_analytics_service(session: SessionDep) -> PlatformAnalyticsService:
    """Cross-tenant reporting, and the only service here built without a workspace.

    Nothing narrows it, by design: it is the platform view. The routes that use
    it are guarded by the platform-role dependency below, which is a property of
    the user rather than of a membership.
    """
    return PlatformAnalyticsService(session)


PlatformAnalyticsServiceDep = Annotated[
    PlatformAnalyticsService,
    Depends(get_platform_analytics_service),
]


def require_tenant_roles(*roles: TenantRole) -> Callable[[ActiveWorkspace], ActiveWorkspace]:
    """Build a dependency that admits only these workspace roles.

    Authorization is a dependency rather than a check inside the handler, so a
    route cannot be written that forgets it.
    """
    allowed = frozenset(roles)

    def guard(workspace: ActiveWorkspaceDep) -> ActiveWorkspace:
        if workspace.role not in allowed:
            raise PermissionDeniedError("This action requires a different role in this workspace.")
        return workspace

    return guard


def require_entitlement(
    key: LimitKey,
) -> Callable[[EntitlementService], Awaitable[Entitlement]]:
    """Build a dependency that refuses an action the plan does not allow.

    Shaped exactly like `require_tenant_roles`, and for the same reason: a check
    written inside a handler is a check the next handler forgets. Declaring it in
    the signature means the route cannot run without it.

    It is a limit on *creating* something, so it belongs only on the routes that
    create. Nothing here is on the inbound path - see ADR-030 for why a customer's
    message is never refused for a business's billing.
    """

    async def guard(entitlements: EntitlementServiceDep) -> Entitlement:
        # Under the workspace's advisory lock for this limit, held until the
        # request commits - after the route has written the row it is
        # creating (BILL-08). A plain count-then-create let two simultaneous
        # requests both take the last slot.
        return await entitlements.reserve_or_refuse(key)

    return guard


AgentSlotDep = Annotated[Entitlement, Depends(require_entitlement(LimitKey.AGENTS))]
# There is no number slot dependency any more (ENT-05, ENT-08): a channel slot
# depends on which channel is being connected, so `ChannelCapacityGuard` runs
# inside the services that activate a connection - before any provider is
# asked, and again under the lock in the activating transaction - and a scan of
# every activation writer refuses one that sidesteps it.
SeatDep = Annotated[Entitlement, Depends(require_entitlement(LimitKey.TEAM_MEMBERS))]
DocumentSlotDep = Annotated[
    Entitlement,
    Depends(require_entitlement(LimitKey.KNOWLEDGE_DOCUMENTS)),
]


def require_platform_roles(*roles: PlatformRole) -> Callable[[CurrentUser], CurrentUser]:
    """Build a dependency for platform administration.

    Platform authority is deliberately separate from workspace roles: owning a
    workspace grants nothing across the platform.
    """
    allowed = frozenset(roles)

    def guard(current_user: VerifiedUserDep) -> CurrentUser:
        if current_user.user.platform_role not in allowed:
            raise PermissionDeniedError("This action requires platform administration rights.")
        return current_user

    return guard


TenantOwnerDep = Annotated[
    ActiveWorkspace,
    Depends(require_tenant_roles(TenantRole.TENANT_OWNER)),
]
TenantAdminDep = Annotated[
    ActiveWorkspace,
    Depends(require_tenant_roles(TenantRole.TENANT_OWNER, TenantRole.TENANT_ADMIN)),
]
PlatformStaffDep = Annotated[
    CurrentUser,
    Depends(require_platform_roles(PlatformRole.PLATFORM_OWNER, PlatformRole.PLATFORM_ADMIN)),
]
PlatformOwnerDep = Annotated[
    CurrentUser,
    Depends(require_platform_roles(PlatformRole.PLATFORM_OWNER)),
]


async def require_platform_authority(
    user_id: uuid.UUID,
    staff: PlatformStaffDep,
    session: SessionDep,
) -> CurrentUser:
    """Platform staff, and the hierarchy checked against *this* target.

    The route half of AUTHZ-01. `PlatformStaffDep` alone asks only whether the
    caller is staff, which is why a platform admin could tombstone every
    platform owner on the installation - the target's own standing was never
    part of the question.

    Deliberately not `PlatformOwnerDep`. Making the destructive routes
    owner-only would fix the finding by removing the job: shutting down an
    abusive or compromised customer account *now* is ordinary platform
    administration, and an installation whose owner is asleep should not have to
    wait. The distinction that actually matters is not who is calling, it is who
    is being called about - so that is what this asks.

    Runs before the route body, and the service checks again. Not belt and
    braces for its own sake: this protects the routes it is attached to, and
    `AccountService` protects itself against the caller that has not been
    written yet - a second route, a worker, an operator command. The finding
    reached HTTP precisely because the only guard lived at one of those layers
    and the other was assumed.
    """
    target = await UserRepository(session).get_by_id(user_id)
    if target is None:
        # The same refusal the service gives, raised here so the two layers
        # cannot disagree about what a missing account looks like.
        raise NotFoundError("No account matches that identifier.")
    require_platform_authority_over(actor=staff.user, target=target)
    return staff


PlatformAccountTargetDep = Annotated[CurrentUser, Depends(require_platform_authority)]
