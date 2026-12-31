"""Authentication and authorization dependencies.

The tenant a request acts on is read from the signed access token, never from a
path, query or body parameter. There is therefore no request field a caller
could forge to aim a route at another workspace's data.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

from fastapi import Depends

from app.channels.registry import ChannelRegistry, default_registry
from app.integrations.whatsapp.onboarding import MetaOnboardingClient
from app.integrations.whatsapp.ownership import MetaOwnershipVerifier
from app.modules.billing.dependencies import require_entitlement
from app.modules.billing.entitlements.entitlement_service import Entitlement, EntitlementService
from app.modules.billing.models.billing import LimitKey
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.platform.platform_analytics import PlatformAnalyticsService
from app.services.agent_service import AgentService
from app.services.analytics_service import AnalyticsService
from app.services.campaign_header_media_service import CampaignHeaderMediaService
from app.services.campaign_planner import CampaignPlanner
from app.services.campaign_segment_service import CampaignSegmentService
from app.services.campaign_service import CampaignService
from app.services.contact_service import ContactService
from app.services.credential_service import CredentialService, build_cipher
from app.services.follow_up_service import FollowUpService
from app.services.inbox_service import InboxService
from app.services.knowledge_preview_service import KnowledgePreviewService
from app.services.lead_service import LeadService
from app.services.media_service import MediaService
from app.services.messaging_limit_service import MessagingLimitService
from app.services.messaging_service import MessagingService
from app.services.read_state_service import ReadStateService
from app.services.sentiment_service import SentimentService
from app.services.template_service import TemplateService
from app.services.whatsapp_account_service import WhatsAppAccountService
from app.services.whatsapp_onboarding_service import WhatsAppOnboardingService
from app.shared.http.dependencies import SessionDep, SettingsDep
from app.shared.http.providers import MediaStorageDep, ProviderHttpDep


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


def get_analytics_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> AnalyticsService:
    """Workspace-scoped reporting. Recording happens in the services that act."""
    return AnalyticsService(session, tenant_id=workspace.tenant.id)


AnalyticsServiceDep = Annotated[AnalyticsService, Depends(get_analytics_service)]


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


AgentSlotDep = Annotated[Entitlement, Depends(require_entitlement(LimitKey.AGENTS))]
