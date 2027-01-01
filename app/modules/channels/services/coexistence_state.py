"""What a WhatsApp Coexistence number has done since it was onboarded (ADR-204).

Meta takes the number away, sends its history in chunks, and answers the two
one-time sync requests. The workflow decides what a delivery means; these write
it on the number and its connection. Nothing here opens, flushes or ends a
transaction.
"""

from __future__ import annotations

from datetime import datetime

from app.modules.channels.models.channel import (
    ChannelConnection,
    ConnectionDisabledReason,
    ConnectionHealth,
)
from app.modules.channels.models.whatsapp import WhatsAppAccount, WhatsAppAccountStatus
from app.modules.channels.providers.whatsapp.onboarding import SYNC_CONTACTS


def mark_provider_disconnected(
    account: WhatsAppAccount,
    connection: ChannelConnection,
    *,
    reason: str,
    initiated_by: str | None,
    at: datetime,
) -> None:
    """Meta took the number away: ENT-07's disable, with Meta's reason (AU-03 .. AU-05)."""
    account.status = WhatsAppAccountStatus.DISABLED
    account.access_token_encrypted = None
    account.registration_pin_encrypted = None
    account.provider_disconnect_reason = reason[:64]
    account.provider_disconnect_initiated_by = (initiated_by or "")[:16] or None
    account.provider_disconnected_at = at
    account.sync_next_attempt_at = None
    connection.disabled_reason = ConnectionDisabledReason.PROVIDER_DISCONNECTED
    connection.disabled_at = at
    connection.disabled_by = None
    connection.health = ConnectionHealth.PROVIDER_DISCONNECTED
    connection.health_reason = reason[:200]
    connection.health_changed_at = at


def record_history_declined(account: WhatsAppAccount, *, at: datetime) -> None:
    """The business chose not to share its history; the first time it said so is kept."""
    if account.history_declined_at is None:
        account.history_declined_at = at


def record_history_progress(
    account: WhatsAppAccount, *, progress: int | None, phase: int | None, at: datetime
) -> None:
    """How far the history has come. Chunks arrive out of order, so neither goes back."""
    if progress is not None:
        account.history_progress = max(account.history_progress or 0, progress)
        if progress == 100 and account.history_completed_at is None:
            account.history_completed_at = at
    if phase is not None:
        account.history_phase_max = max(
            account.history_phase_max if account.history_phase_max is not None else -1, phase
        )


def sync_request_id(account: WhatsAppAccount, sync_type: str) -> str | None:
    """Meta's id for this sync, once it accepted the request."""
    if sync_type == SYNC_CONTACTS:
        return account.contacts_sync_request_id
    return account.history_sync_request_id


def record_sync_request(
    account: WhatsAppAccount, sync_type: str, request_id: str, *, at: datetime
) -> None:
    """Meta accepted this sync; it is never asked for again (SY-03)."""
    if sync_type == SYNC_CONTACTS:
        account.contacts_sync_request_id = request_id
        account.contacts_sync_requested_at = at
    else:
        account.history_sync_request_id = request_id
        account.history_sync_requested_at = at


def record_sync_failure(account: WhatsAppAccount, sync_type: str) -> None:
    """Meta did not take this request; it counts towards the backoff (SY-04)."""
    if sync_type == SYNC_CONTACTS:
        account.contacts_sync_attempts += 1
    else:
        account.history_sync_attempts += 1


def schedule_sync(account: WhatsAppAccount, *, at: datetime | None) -> None:
    """When to ask next; None when there is nothing left to ask."""
    account.sync_next_attempt_at = at


__all__ = [
    "mark_provider_disconnected",
    "record_history_declined",
    "record_history_progress",
    "record_sync_failure",
    "record_sync_request",
    "schedule_sync",
    "sync_request_id",
]
