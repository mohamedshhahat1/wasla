"""What the modules below may know of a person: the answers to their ports."""

from __future__ import annotations

from app.modules.identity.repositories.user_repository import full_name_of, locale_of

__all__ = ["full_name_of", "locale_of"]
