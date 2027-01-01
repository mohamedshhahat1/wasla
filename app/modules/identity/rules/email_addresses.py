"""How an email address is compared."""

from __future__ import annotations


def normalise_email(email: str) -> str:
    """Email addresses are compared case-insensitively, so they are stored lower-cased."""
    return email.strip().lower()


__all__ = ["normalise_email"]
