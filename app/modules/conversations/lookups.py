"""What a conversation knows of its contact and its connection: the answers to lower ports."""

from __future__ import annotations

from app.modules.conversations.repositories.conversation_repository import (
    connection_of,
    conversations_of,
    last_wrote,
)

__all__ = ["connection_of", "conversations_of", "last_wrote"]
