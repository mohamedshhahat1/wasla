"""What a route asks for: the workspace's channels, templates and adapters."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

# The workspace's capacity picture, which billing's routes show too.
from app.modules.channels.api.capacity_view import read_channel_capacity as read_channel_capacity
from app.modules.channels.gateway.registry import ChannelRegistry, default_registry
from app.modules.channels.providers.whatsapp.onboarding import MetaOnboardingClient
from app.modules.channels.providers.whatsapp.ownership import MetaOwnershipVerifier
from app.modules.channels.services.credential_service import CredentialService, build_cipher
from app.modules.channels.services.messaging_limit_service import MessagingLimitService
from app.modules.channels.services.template_service import TemplateService
from app.modules.channels.services.whatsapp_account_service import WhatsAppAccountService
from app.modules.channels.services.whatsapp_onboarding_service import WhatsAppOnboardingService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep, SettingsDep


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


def get_channel_registry() -> ChannelRegistry:
    """The channels this deployment operates, and which are paused (OMNI-031).

    A dependency of its own so a test can stand a registry with a paused or
    synthetic channel behind the real routes.
    """
    return default_registry()


ChannelRegistryDep = Annotated[ChannelRegistry, Depends(get_channel_registry)]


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
