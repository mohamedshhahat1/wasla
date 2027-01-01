"""What `identity` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `User`
"""

from __future__ import annotations

from app.modules.identity.access import (
    create_user,
    find_user,
    find_user_by_email,
    find_user_by_email_including_deleted,
    users_by_id,
)
from app.modules.identity.models.enums import PlatformRole
from app.modules.identity.models.user import User
from app.modules.identity.rules.email_addresses import normalise_email
from app.modules.identity.services.account_service import AccountService
from app.modules.identity.services.auth_service import (
    AuthenticatedSession,
    AuthService,
    WorkspaceContext,
)
from app.modules.identity.services.email_verification_service import EmailVerificationService
from app.modules.identity.services.platform_authority import (
    require_platform_authority_over,
    require_surviving_platform_owner,
)
from app.modules.identity.sessions.reauth import ReauthProofStore, ReauthPurpose

__all__ = [
    "AccountService",
    "AuthService",
    "AuthenticatedSession",
    "EmailVerificationService",
    "PlatformRole",
    "ReauthProofStore",
    "ReauthPurpose",
    "User",
    "WorkspaceContext",
    "create_user",
    "find_user",
    "find_user_by_email",
    "find_user_by_email_including_deleted",
    "normalise_email",
    "require_platform_authority_over",
    "require_surviving_platform_owner",
    "users_by_id",
]
