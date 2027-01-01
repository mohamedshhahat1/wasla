"""What `notifications` offers the other modules. Everything else here is its own business."""

from __future__ import annotations

from app.modules.notifications.services.email_outbox import EmailOutbox
from app.modules.notifications.services.email_templates import EmailTemplate

__all__ = [
    "EmailOutbox",
    "EmailTemplate",
]
