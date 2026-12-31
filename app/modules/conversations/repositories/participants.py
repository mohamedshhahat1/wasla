"""Who a conversation is with."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.modules.contacts.models.contact import ContactIdentity


@dataclass(frozen=True, slots=True)
class Participant:
    """Who a conversation is with: the identity it addresses, the name, the active lead."""

    identity: ContactIdentity
    display_name: str | None
    lead_id: uuid.UUID | None
