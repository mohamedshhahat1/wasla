"""Declarative models. Importing this package registers every table on `Base`."""

from app.modules.agents.models.agent import Agent, AgentStatus, AgentTool
from app.modules.agents.models.agent_turn import (
    TERMINAL_AGENT_TURN_STATES,
    AgentTurn,
    AgentTurnState,
)
from app.modules.agents.models.sentiment import MessageSentiment
from app.modules.agents.models.tool_execution import (
    TERMINAL_TOOL_EXECUTION_STATES,
    ToolExecution,
    ToolExecutionReason,
    ToolExecutionState,
)
from app.modules.analytics.models import AnalyticsEvent, AnalyticsEventType, AnalyticsSource
from app.modules.audit.models import AuditAction, AuditActorKind, AuditLog
from app.modules.billing.models.billing import (
    PERIOD_LIMITS,
    RESOURCE_LIMITS,
    SERVING_STATUSES,
    TERMINAL_SUBSCRIPTION_STATUSES,
    TOPUP_LIMITS,
    BillingAdjustment,
    BillingAdjustmentKind,
    BillingInterval,
    LimitKey,
    Plan,
    PlanPrice,
    PlanScope,
    PlanVersion,
    PlanVersionMigration,
    ScheduledChangeSource,
    Subscription,
    SubscriptionStatus,
)
from app.modules.billing.models.billing_incident import (
    BillingIncident,
    BillingIncidentKind,
    BillingIncidentStatus,
)
from app.modules.billing.models.custom_plan_offer import CustomPlanOffer, CustomPlanOfferStatus
from app.modules.billing.models.invoice import (
    TERMINAL_INVOICE_STATUSES,
    Invoice,
    InvoicePurpose,
    InvoiceStatus,
    Payment,
    PaymentStatus,
)
from app.modules.billing.models.payment_event import PaymentEvent
from app.modules.billing.models.payment_method import PaymentMethod, PaymentMethodStatus
from app.modules.billing.models.topup import (
    ACTIVE_TOPUP_STATUSES,
    TopupEntitlement,
    TopupProduct,
    TopupPurchase,
    TopupScope,
    TopupSource,
    TopupStatus,
    TopupValidity,
)
from app.modules.campaigns.models.campaign import (
    MAX_RECIPIENT_ATTEMPTS,
    TERMINAL_CAMPAIGN_STATUSES,
    Campaign,
    CampaignCreateKey,
    CampaignRecipient,
    CampaignStatus,
    CampaignTestSend,
    RecipientStatus,
)
from app.modules.campaigns.models.campaign_segment import CampaignSegment
from app.modules.campaigns.models.rate_card import (
    WhatsAppRateCard,
    WhatsAppRateCardMarket,
    WhatsAppRateCardRate,
)
from app.modules.channels.contracts import (
    IdentityKind,
    IdentityScope,
    IdentitySource,
    MessageKind,
    MessageStatus,
)
from app.modules.channels.models.business_initiated import BusinessInitiatedSend, LedgerSource
from app.modules.channels.models.channel import (
    ChannelConnection,
    ConnectionHealth,
    ConnectionStatus,
)
from app.modules.channels.models.channel_capacity import (
    CapacityReductionCause,
    CapacityReductionStatus,
    ChannelCapacityPreselection,
    ChannelCapacityReduction,
)
from app.modules.channels.models.channel_event import (
    ChannelEvent,
    ChannelEventKind,
    ChannelEventState,
)
from app.modules.channels.models.messaging_limit import (
    LimitSource,
    PortfolioKeyKind,
    WhatsAppBusinessPortfolio,
)
from app.modules.channels.models.whatsapp import (
    WhatsAppAccount,
    WhatsAppAccountStatus,
    WhatsAppEvent,
    WhatsAppEventKind,
    WhatsAppEventState,
)
from app.modules.channels.models.whatsapp_template import (
    TemplateCategory,
    TemplateStatus,
    WhatsAppTemplate,
    count_placeholders,
)
from app.modules.contacts.models.consent import (
    ContactChannelConsent,
    ContactConsentEvent,
    OptOutSource,
)
from app.modules.contacts.models.contact import Contact, ContactIdentity
from app.modules.conversations.models.conversation import (
    Conversation,
    ConversationMode,
    ConversationStatus,
    Message,
    MessageDirection,
)
from app.modules.conversations.models.mood import (
    PRIORITY_RANK,
    SENTIMENT_PRIORITY,
    SENTIMENT_SEVERITY,
    ConversationPriority,
    SentimentLabel,
    is_at_least,
    raised_priority,
)
from app.modules.follow_ups.models.follow_up import (
    MAX_ATTEMPTS,
    TERMINAL_FOLLOW_UP_STATUSES,
    FollowUp,
    FollowUpStatus,
)
from app.modules.follow_ups.models.follow_up_sequence import FollowUpSequenceRun
from app.modules.follow_ups.models.follow_up_settings import FollowUpSettings
from app.modules.identity.models.email_verification import (
    DEFAULT_MAX_VERIFICATION_ATTEMPTS,
    DEFAULT_VERIFICATION_TTL_SECONDS,
    EmailVerificationChallenge,
)
from app.modules.identity.models.enums import PlatformRole
from app.modules.identity.models.identity import (
    MAX_PROVIDER_SUBJECT_LENGTH,
    FederatedIdentity,
    IdentityProvider,
)
from app.modules.identity.models.password_reset import PasswordResetToken
from app.modules.identity.models.user import User
from app.modules.knowledge.models import KnowledgeBase
from app.modules.leads.models import (
    AGENT_WRITABLE_FIELDS,
    ALLOWED_TRANSITIONS,
    MAX_SCORE,
    MIN_SCORE,
    TERMINAL_STATUSES,
    ActorKind,
    Lead,
    LeadActivity,
    LeadActivityKind,
    LeadNote,
    LeadSource,
    LeadStatus,
    clamp_score,
)
from app.modules.media.models.header_files import CampaignHeaderMedia, HeaderMediaKind
from app.modules.media.models.media import UNRESOLVED_MEDIA_STATUSES, MediaStatus, MessageMedia
from app.modules.media.models.media_purge import MediaPurgeObject
from app.modules.notifications.models import (
    TERMINAL_EMAIL_STATUSES,
    EmailStatus,
    EmailSuppression,
    OutboundEmail,
)
from app.modules.rag.models import (
    EMBEDDING_DIMENSIONS,
    Document,
    DocumentChunk,
    DocumentIndexGeneration,
    DocumentSource,
    DocumentStatus,
    GenerationState,
    KnowledgeSearchGap,
    WorkspaceEmbeddingSpace,
)
from app.modules.usage.models import EVENT_UNITS, UsageEvent, UsageEventType, UsageUnit, unit_for
from app.modules.workspaces.models.enums import (
    InvitationStatus,
    MembershipStatus,
    TenantRole,
    TenantStatus,
)
from app.modules.workspaces.models.invitation import TenantInvitation
from app.modules.workspaces.models.membership import Membership
from app.modules.workspaces.models.tenant import Tenant
from app.shared.channel import Channel
from app.shared.database.base import Base

__all__ = [
    "ACTIVE_TOPUP_STATUSES",
    "AGENT_WRITABLE_FIELDS",
    "ALLOWED_TRANSITIONS",
    "DEFAULT_MAX_VERIFICATION_ATTEMPTS",
    "DEFAULT_VERIFICATION_TTL_SECONDS",
    "EMBEDDING_DIMENSIONS",
    "EVENT_UNITS",
    "MAX_ATTEMPTS",
    "MAX_PROVIDER_SUBJECT_LENGTH",
    "MAX_RECIPIENT_ATTEMPTS",
    "MAX_SCORE",
    "MIN_SCORE",
    "PERIOD_LIMITS",
    "PRIORITY_RANK",
    "RESOURCE_LIMITS",
    "SENTIMENT_PRIORITY",
    "SENTIMENT_SEVERITY",
    "SERVING_STATUSES",
    "TERMINAL_AGENT_TURN_STATES",
    "TERMINAL_CAMPAIGN_STATUSES",
    "TERMINAL_EMAIL_STATUSES",
    "TERMINAL_FOLLOW_UP_STATUSES",
    "TERMINAL_INVOICE_STATUSES",
    "TERMINAL_STATUSES",
    "TERMINAL_SUBSCRIPTION_STATUSES",
    "TERMINAL_TOOL_EXECUTION_STATES",
    "TOPUP_LIMITS",
    "UNRESOLVED_MEDIA_STATUSES",
    "ActorKind",
    "Agent",
    "AgentStatus",
    "AgentTool",
    "AgentTurn",
    "AgentTurnState",
    "AnalyticsEvent",
    "AnalyticsEventType",
    "AnalyticsSource",
    "AuditAction",
    "AuditActorKind",
    "AuditLog",
    "Base",
    "BillingAdjustment",
    "BillingAdjustmentKind",
    "BillingIncident",
    "BillingIncidentKind",
    "BillingIncidentStatus",
    "BillingInterval",
    "BusinessInitiatedSend",
    "Campaign",
    "CampaignCreateKey",
    "CampaignHeaderMedia",
    "CampaignRecipient",
    "CampaignSegment",
    "CampaignStatus",
    "CampaignTestSend",
    "CapacityReductionCause",
    "CapacityReductionStatus",
    "Channel",
    "ChannelCapacityPreselection",
    "ChannelCapacityReduction",
    "ChannelConnection",
    "ChannelEvent",
    "ChannelEventKind",
    "ChannelEventState",
    "ConnectionHealth",
    "ConnectionStatus",
    "Contact",
    "ContactChannelConsent",
    "ContactConsentEvent",
    "ContactIdentity",
    "Conversation",
    "ConversationMode",
    "ConversationPriority",
    "ConversationStatus",
    "CustomPlanOffer",
    "CustomPlanOfferStatus",
    "Document",
    "DocumentChunk",
    "DocumentIndexGeneration",
    "DocumentSource",
    "DocumentStatus",
    "EmailStatus",
    "EmailSuppression",
    "EmailVerificationChallenge",
    "FederatedIdentity",
    "FollowUp",
    "FollowUpSequenceRun",
    "FollowUpSettings",
    "FollowUpStatus",
    "GenerationState",
    "HeaderMediaKind",
    "IdentityKind",
    "IdentityProvider",
    "IdentityScope",
    "IdentitySource",
    "InvitationStatus",
    "Invoice",
    "InvoicePurpose",
    "InvoiceStatus",
    "KnowledgeBase",
    "KnowledgeSearchGap",
    "Lead",
    "LeadActivity",
    "LeadActivityKind",
    "LeadNote",
    "LeadSource",
    "LeadStatus",
    "LedgerSource",
    "LimitKey",
    "LimitSource",
    "MediaPurgeObject",
    "MediaStatus",
    "Membership",
    "MembershipStatus",
    "Message",
    "MessageDirection",
    "MessageKind",
    "MessageMedia",
    "MessageSentiment",
    "MessageStatus",
    "OptOutSource",
    "OutboundEmail",
    "PasswordResetToken",
    "Payment",
    "PaymentEvent",
    "PaymentMethod",
    "PaymentMethodStatus",
    "PaymentStatus",
    "Plan",
    "PlanPrice",
    "PlanScope",
    "PlanVersion",
    "PlanVersionMigration",
    "PlatformRole",
    "PortfolioKeyKind",
    "RecipientStatus",
    "ScheduledChangeSource",
    "SentimentLabel",
    "Subscription",
    "SubscriptionStatus",
    "TemplateCategory",
    "TemplateStatus",
    "Tenant",
    "TenantInvitation",
    "TenantRole",
    "TenantStatus",
    "ToolExecution",
    "ToolExecutionReason",
    "ToolExecutionState",
    "TopupEntitlement",
    "TopupProduct",
    "TopupPurchase",
    "TopupScope",
    "TopupSource",
    "TopupStatus",
    "TopupValidity",
    "UsageEvent",
    "UsageEventType",
    "UsageUnit",
    "User",
    "WhatsAppAccount",
    "WhatsAppAccountStatus",
    "WhatsAppBusinessPortfolio",
    "WhatsAppEvent",
    "WhatsAppEventKind",
    "WhatsAppEventState",
    "WhatsAppRateCard",
    "WhatsAppRateCardMarket",
    "WhatsAppRateCardRate",
    "WhatsAppTemplate",
    "WorkspaceEmbeddingSpace",
    "clamp_score",
    "count_placeholders",
    "is_at_least",
    "raised_priority",
    "unit_for",
]
