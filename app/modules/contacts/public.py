"""What `contacts` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `Contact`
- `ContactChannelConsent`
- `ContactIdentity`
"""

from __future__ import annotations

from app.modules.contacts.access import (
    accepts_marketing,
    find_consent,
    find_contact,
    find_identity,
    marketing_refused,
    name_if_unnamed,
    require_contact,
    require_identity,
)
from app.modules.contacts.models.consent import ContactChannelConsent, OptOutSource, OptOutVia
from app.modules.contacts.models.contact import Contact, ContactIdentity, shown_name
from app.modules.contacts.services.contact_cap import Claim as ContactCapClaim
from app.modules.contacts.services.contact_cap import ContactFrequencyCapError
from app.modules.contacts.services.contact_cap import claim as claim_contact_cap
from app.modules.contacts.services.contact_cap import push as push_contact_cap
from app.modules.contacts.services.contact_cap import release as release_contact_cap
from app.modules.contacts.services.contact_identity_service import (
    ContactIdentityService,
    SenderResolution,
)
from app.modules.contacts.services.opt_out import is_stop_request, record_opt_out, record_resume

__all__ = [
    "Contact",
    "ContactCapClaim",
    "ContactChannelConsent",
    "ContactFrequencyCapError",
    "ContactIdentity",
    "ContactIdentityService",
    "OptOutSource",
    "OptOutVia",
    "SenderResolution",
    "accepts_marketing",
    "claim_contact_cap",
    "find_consent",
    "find_contact",
    "find_identity",
    "is_stop_request",
    "marketing_refused",
    "name_if_unnamed",
    "push_contact_cap",
    "record_opt_out",
    "record_resume",
    "release_contact_cap",
    "require_contact",
    "require_identity",
    "shown_name",
]
