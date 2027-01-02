"""What `channels` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `BusinessInitiatedSend`
- `ChannelConnection`
- `ChannelEvent`
- `WhatsAppAccount`
"""

from __future__ import annotations

from app.modules.channels.access import (
    claim_deliveries,
    claim_unprocessed_events,
    connection_holders,
    connection_owner_at,
    find_connection,
    find_template,
    find_template_by_name,
    find_whatsapp_account,
    live_connection,
    mark_event_failed,
    mark_event_processed,
    mark_event_unprocessed,
    record_connection_health,
    require_connection,
    require_template,
    require_whatsapp_account,
    store_channel_event,
    take_send_allowance,
    template_marks_opt_out,
)
from app.modules.channels.capacity.reduction import ChannelCapacityReductions
from app.modules.channels.models.business_initiated import BusinessInitiatedSend, LedgerSource
from app.modules.channels.models.channel import (
    ChannelConnection,
    ConnectionDisabledReason,
    ConnectionHealth,
    ConnectionStatus,
)
from app.modules.channels.models.channel_event import (
    ChannelEvent,
    ChannelEventKind,
    ChannelEventState,
)
from app.modules.channels.models.whatsapp import (
    OnboardingMode,
    WhatsAppAccount,
    WhatsAppAccountStatus,
)
from app.modules.channels.models.whatsapp_template import (
    PLACEHOLDER,
    TemplateCategory,
    TemplateStatus,
)
from app.modules.channels.providers.meta.signature import SIGNATURE_HEADER, verify_signature
from app.modules.channels.providers.whatsapp.adapter import (
    MESSAGE_KINDS,
    WhatsAppAdapter,
    WhatsAppMediaFetcher,
)
from app.modules.channels.providers.whatsapp.client import (
    MARKETING_OPTED_OUT_CODE,
    PAIR_RATE_LIMIT_CODE,
    TEMPLATE_WITHDRAWN_CODES,
    MediaUploadRefusedError,
    TemplateWithdrawnError,
    WhatsAppClient,
    build_http_client,
)
from app.modules.channels.providers.whatsapp.onboarding import (
    SYNC_CONTACTS,
    SYNC_HISTORY,
    MetaOnboardingClient,
    OnboardingClient,
    OnboardingStepError,
)
from app.modules.channels.providers.whatsapp.payload import (
    HISTORY_FIELD,
    MAX_PHONE_LENGTH,
    AccountUpdateEvent,
    CoexistenceDelivery,
    account_alert_events,
    account_update_events,
    capability_events,
    coexistence_deliveries,
    message_text,
    reply_action,
    template_status_events,
)
from app.modules.channels.providers.whatsapp.policy import (
    SERVICE_WINDOW,
    WHATSAPP_TEXT_MAX_CHARS,
    WhatsAppChannelPolicy,
)
from app.modules.channels.rules.connection_resolution import (
    UNKNOWN_CONNECTION,
    ConnectionResolution,
)
from app.modules.channels.rules.template_parameters import (
    FILE_HEADER_FORMATS,
    TEMPLATE_PARAMETER_CODES,
    CampaignParameters,
    HeaderFileParameter,
    header_file_component,
    parameter_spec,
    send_components,
)
from app.modules.channels.rules.template_parameters import refusal as parameter_refusal
from app.modules.channels.services.business_initiated_ledger import (
    PORTFOLIO_LIMIT_REACHED_CODE,
    BusinessInitiatedLedger,
    Enforcement,
    MessagingLimitUnknownError,
    PortfolioLimitReachedError,
    campaign_budget,
)
from app.modules.channels.services.business_initiated_ledger import (
    WINDOW as BUSINESS_INITIATED_WINDOW,
)
from app.modules.channels.services.business_initiated_ledger import (
    window_open as business_initiated_window_open,
)
from app.modules.channels.services.channel_connection_service import stop_automation
from app.modules.channels.services.coexistence_state import (
    mark_provider_disconnected,
    record_history_declined,
    record_history_progress,
    record_sync_failure,
    record_sync_request,
    schedule_sync,
    sync_request_id,
)
from app.modules.channels.services.credential_service import CredentialService
from app.modules.channels.services.messaging_limit_service import (
    LIMIT_UNKNOWN_CODE,
    MessagingLimitService,
    PortfolioLimit,
    limit_for_account,
)
from app.modules.channels.services.template_service import (
    SEND_WRITEBACK,
    STATUS_WEBHOOK,
    TEMPLATE_WITHDRAWN,
    refusal_reason_for,
    withdraw_template,
)
from app.modules.channels.services.template_status_updates import apply_template_status_events
from app.modules.channels.services.whatsapp_onboarding_service import announce_onboarding

__all__ = [
    "BUSINESS_INITIATED_WINDOW",
    "FILE_HEADER_FORMATS",
    "HISTORY_FIELD",
    "LIMIT_UNKNOWN_CODE",
    "MARKETING_OPTED_OUT_CODE",
    "MAX_PHONE_LENGTH",
    "MESSAGE_KINDS",
    "PAIR_RATE_LIMIT_CODE",
    "PLACEHOLDER",
    "PORTFOLIO_LIMIT_REACHED_CODE",
    "SEND_WRITEBACK",
    "SERVICE_WINDOW",
    "SIGNATURE_HEADER",
    "STATUS_WEBHOOK",
    "SYNC_CONTACTS",
    "SYNC_HISTORY",
    "TEMPLATE_PARAMETER_CODES",
    "TEMPLATE_WITHDRAWN",
    "TEMPLATE_WITHDRAWN_CODES",
    "UNKNOWN_CONNECTION",
    "WHATSAPP_TEXT_MAX_CHARS",
    "AccountUpdateEvent",
    "BusinessInitiatedLedger",
    "BusinessInitiatedSend",
    "CampaignParameters",
    "ChannelCapacityReductions",
    "ChannelConnection",
    "ChannelEvent",
    "ChannelEventKind",
    "ChannelEventState",
    "CoexistenceDelivery",
    "ConnectionDisabledReason",
    "ConnectionHealth",
    "ConnectionResolution",
    "ConnectionStatus",
    "CredentialService",
    "Enforcement",
    "HeaderFileParameter",
    "LedgerSource",
    "MediaUploadRefusedError",
    "MessagingLimitService",
    "MessagingLimitUnknownError",
    "MetaOnboardingClient",
    "OnboardingClient",
    "OnboardingMode",
    "OnboardingStepError",
    "PortfolioLimit",
    "PortfolioLimitReachedError",
    "TemplateCategory",
    "TemplateStatus",
    "TemplateWithdrawnError",
    "WhatsAppAccount",
    "WhatsAppAccountStatus",
    "WhatsAppAdapter",
    "WhatsAppChannelPolicy",
    "WhatsAppClient",
    "WhatsAppMediaFetcher",
    "account_alert_events",
    "account_update_events",
    "announce_onboarding",
    "apply_template_status_events",
    "build_http_client",
    "business_initiated_window_open",
    "campaign_budget",
    "capability_events",
    "claim_deliveries",
    "claim_unprocessed_events",
    "coexistence_deliveries",
    "connection_holders",
    "connection_owner_at",
    "find_connection",
    "find_template",
    "find_template_by_name",
    "find_whatsapp_account",
    "header_file_component",
    "limit_for_account",
    "live_connection",
    "mark_event_failed",
    "mark_event_processed",
    "mark_event_unprocessed",
    "mark_provider_disconnected",
    "message_text",
    "parameter_refusal",
    "parameter_spec",
    "record_connection_health",
    "record_history_declined",
    "record_history_progress",
    "record_sync_failure",
    "record_sync_request",
    "refusal_reason_for",
    "reply_action",
    "require_connection",
    "require_template",
    "require_whatsapp_account",
    "schedule_sync",
    "send_components",
    "stop_automation",
    "store_channel_event",
    "sync_request_id",
    "take_send_allowance",
    "template_marks_opt_out",
    "template_status_events",
    "verify_signature",
    "withdraw_template",
]
