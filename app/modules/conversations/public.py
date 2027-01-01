"""What `conversations` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `Conversation`
- `Message`
"""

from __future__ import annotations

from app.modules.conversations.access import (
    conversation_messages,
    disclosure_marks,
    find_contact_conversation,
    find_conversation,
    find_outbound_message,
    find_provider_message,
    latest_inbound_message,
    lock_conversation,
    message_delivery_state,
    open_conversation,
    record_disclosure,
    require_conversation,
)
from app.modules.conversations.models.conversation import (
    Conversation,
    ConversationMode,
    ConversationStatus,
    Message,
    MessageDeliveryState,
    MessageDirection,
)
from app.modules.conversations.models.mood import (
    MAX_INTENT_LENGTH,
    SentimentLabel,
    is_at_least,
    raised_priority,
)
from app.modules.conversations.services.inbox_service import InboxService
from app.modules.conversations.services.messaging_service import (
    MessagingService,
    TemplateRefusedError,
    safe_upload_filename,
)
from app.modules.conversations.services.projection_service import (
    DEFAULT_WATERMARK_TOLERANCE,
    ConversationProjectionService,
    EchoKind,
    ProjectionOutcome,
)

__all__ = [
    "DEFAULT_WATERMARK_TOLERANCE",
    "MAX_INTENT_LENGTH",
    "Conversation",
    "ConversationMode",
    "ConversationProjectionService",
    "ConversationStatus",
    "EchoKind",
    "InboxService",
    "Message",
    "MessageDeliveryState",
    "MessageDirection",
    "MessagingService",
    "ProjectionOutcome",
    "SentimentLabel",
    "TemplateRefusedError",
    "conversation_messages",
    "disclosure_marks",
    "find_contact_conversation",
    "find_conversation",
    "find_outbound_message",
    "find_provider_message",
    "is_at_least",
    "latest_inbound_message",
    "lock_conversation",
    "message_delivery_state",
    "open_conversation",
    "raised_priority",
    "record_disclosure",
    "require_conversation",
    "safe_upload_filename",
]
