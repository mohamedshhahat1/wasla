"""Invitation request and response schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Final

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.modules.identity.schemas.auth import MAXIMUM_TOKEN_LENGTH, WorkspaceSummary
from app.modules.workspaces.models.enums import InvitationStatus, TenantRole
from app.shared.security.security import MAXIMUM_PASSWORD_LENGTH, MINIMUM_PASSWORD_LENGTH
from app.shared.text.locales import Locale
from app.shared.text.text import StorableText

MAXIMUM_NAME_LENGTH: Final = 200


class _Payload(BaseModel):
    """Base for request bodies: unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")


class InvitationCreateRequest(_Payload):
    email: EmailStr
    role: TenantRole = TenantRole.MEMBER
    # The language of the e-mail (FEB-09), chosen by the inviter because the
    # invitee may have no account to read one from. Absent sends it in English.
    locale: Locale | None = None


class InvitationAcceptRequest(_Payload):
    # `generate_invitation_token` produces 32 URL-safe bytes - 43 characters.
    # The bound is generous rather than exact so a future token format is not a
    # breaking change, and it exists because this route is reachable without a
    # session: an unbounded field means an anonymous caller can hand SHA-256 a
    # multi-megabyte string to hash, once per request.
    token: str = Field(min_length=1, max_length=MAXIMUM_TOKEN_LENGTH)
    # Only needed when the invited address has no account yet.
    password: str | None = Field(
        default=None,
        min_length=MINIMUM_PASSWORD_LENGTH,
        max_length=MAXIMUM_PASSWORD_LENGTH,
    )
    full_name: StorableText | None = Field(default=None, max_length=MAXIMUM_NAME_LENGTH)


class InvitationSender(BaseModel):
    """Who sent an invitation - what the member list already shows a colleague."""

    user_id: uuid.UUID
    full_name: str | None
    email: str


class InvitationResponse(BaseModel):
    """An invitation as an administrator sees it, at every point in its life.

    The token is absent by design, and this is now the *only* representation -
    there used to be a second one that carried the raw token back to whoever
    issued the invitation, because at the time there was no way to deliver it.
    Its own docstring said the field would go once mail delivery existed
    (ADR-057). It does: `InvitationService.issue` queues the token to the
    invited address through the outbox, which is the one destination that
    proves the recipient owns the mailbox.

    Returning it here proved nothing and travelled everywhere - a 201 body
    reaches reverse-proxy logs, APM payloads and browser captures - so the
    credential that joins a workspace was readable by anything that could read
    a response. It is stored only as a hash, so this class cannot reconstruct
    it even if a later field wanted to.
    """

    id: uuid.UUID
    email: str
    role: TenantRole
    status: InvitationStatus
    expires_at: datetime
    accepted_at: datetime | None = None
    locale: Locale | None = None
    # When it was sent, and by whom (FEB-44). The sender is null when the row
    # names nobody or that account has been closed.
    created_at: datetime
    invited_by: InvitationSender | None = None


class InvitationAcceptedResponse(BaseModel):
    """The membership is ready. Signing in is a separate, deliberate step."""

    email: str
    workspace: WorkspaceSummary
