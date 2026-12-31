"""What a conversation knows about the contact in it: the answers to contacts' ports."""

from __future__ import annotations

from app.modules.conversations.repositories.conversation_repository import (
    conversations_of,
    last_wrote,
)

__all__ = ["conversations_of", "last_wrote"]
