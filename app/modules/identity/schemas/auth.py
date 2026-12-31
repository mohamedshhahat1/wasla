"""Authentication request and response schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.modules.identity.models.enums import PlatformRole
from app.modules.workspaces.models.enums import TenantRole, TenantStatus
from app.shared.security.security import MAXIMUM_PASSWORD_LENGTH, MINIMUM_PASSWORD_LENGTH
from app.shared.text.locales import Locale
from app.shared.text.text import StorableText
from app.shared.text.timezones import MAX_TIMEZONE_LENGTH

# Letters, digits and internal hyphens. Case is accepted and normalised on the
# way in, so a workspace address is never case-sensitive.
SLUG_PATTERN: Final = r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?$"
MAXIMUM_NAME_LENGTH: Final = 200
# Two characters, so a workspace address is at least pronounceable and a
# single-letter land grab is not on offer. Named rather than repeated as a
# literal: `app/modules/workspaces/schemas/workspace.py` builds the same field for the same
# column, and the two rules disagreeing would mean an address accepted by
# one creation route and refused by the other.
MINIMUM_SLUG_LENGTH: Final = 2
MAXIMUM_SLUG_LENGTH: Final = 100
# A refresh token this system issues is a compact HS256 JWT of a few hundred
# bytes. Four kilobytes is the size everything else in the HTTP world treats as
# a generous token, and the reason to bound it at all is that `/auth/refresh`
# and `/auth/logout` are reachable without a session: an unbounded field there
# means an anonymous caller can hand PyJWT a multi-megabyte string to decode,
# once per request, for free.
MAXIMUM_TOKEN_LENGTH: Final = 4096


class _Payload(BaseModel):
    """Base for request bodies.

    Unknown fields are rejected: a misspelled field must fail loudly rather
    than be silently ignored.
    """

    model_config = ConfigDict(extra="forbid")


class RegistrationRequest(_Payload):
    email: EmailStr
    password: str = Field(
        min_length=MINIMUM_PASSWORD_LENGTH,
        max_length=MAXIMUM_PASSWORD_LENGTH,
    )
    full_name: StorableText | None = Field(default=None, max_length=MAXIMUM_NAME_LENGTH)
    workspace_name: StorableText = Field(min_length=1, max_length=MAXIMUM_NAME_LENGTH)
    workspace_slug: str = Field(
        min_length=MINIMUM_SLUG_LENGTH,
        max_length=MAXIMUM_SLUG_LENGTH,
        pattern=SLUG_PATTERN,
    )
    # The new workspace's IANA zone, from `GET /api/v1/timezones` (TZ-01).
    # Required; a name outside the list is 422 `timezone_unknown`.
    timezone: StorableText = Field(min_length=1, max_length=MAX_TIMEZONE_LENGTH)
    # The language the sign-up form was in (FEB-09); absent leaves the account
    # without one, and its e-mail in English.
    locale: Locale | None = None


class LoginRequest(_Payload):
    email: EmailStr
    # No minimum here: password policy is enforced when a password is set, and
    # restating it on login would only describe the rules to an attacker.
    password: str = Field(min_length=1, max_length=MAXIMUM_PASSWORD_LENGTH)
    workspace_slug: StorableText | None = Field(default=None, max_length=MAXIMUM_SLUG_LENGTH)


class RefreshRequest(_Payload):
    refresh_token: str = Field(min_length=1, max_length=MAXIMUM_TOKEN_LENGTH)
    workspace_slug: StorableText | None = Field(default=None, max_length=MAXIMUM_SLUG_LENGTH)


class LogoutRequest(_Payload):
    refresh_token: str = Field(min_length=1, max_length=MAXIMUM_TOKEN_LENGTH)


class WorkspaceSwitchRequest(_Payload):
    workspace_slug: StorableText = Field(
        min_length=MINIMUM_SLUG_LENGTH, max_length=MAXIMUM_SLUG_LENGTH
    )


class PasswordChangeRequest(_Payload):
    """Changing a password from inside a session.

    The current password is the proof, which is what makes this reachable
    without an email provider - unlike a reset, which has to send a token to an
    address somebody controls. See docs/SECURITY.md.

    `current_password` carries no minimum: restating the policy on the way in
    would describe the rules to somebody guessing, and it is compared against a
    hash rather than a rule. The maximum is enforced on both, because an
    unbounded string reaching Argon2 is a way to spend CPU.
    """

    current_password: str = Field(min_length=1, max_length=MAXIMUM_PASSWORD_LENGTH)
    new_password: str = Field(
        min_length=MINIMUM_PASSWORD_LENGTH,
        max_length=MAXIMUM_PASSWORD_LENGTH,
    )


class PasswordSetRequest(_Payload):
    """Choosing a first password for an account that has none.

    Deliberately carries no `current_password`: the accounts this serves have
    never had one. What proves control is the session the request is made in,
    which is why the route is authenticated and self-only, and why the service
    refuses any account that already has a hash.
    """

    new_password: str = Field(
        min_length=MINIMUM_PASSWORD_LENGTH,
        max_length=MAXIMUM_PASSWORD_LENGTH,
    )


class ReauthProofResponse(BaseModel):
    """A completed re-authentication, and how long it stays usable.

    The token is shown exactly once. Nothing can recover it afterwards - only
    its digest is stored - so a client that loses it starts the flow again.
    """

    reauthentication_token: str
    expires_in: int


class AccountDeleteRequest(_Payload):
    """Proof that the person closing the account is the person who owns it.

    The current password, and nothing else. There is deliberately no `user_id`:
    the target is always the authenticated caller, and a field that could name
    somebody else would make this a global user-deletion endpoint that happened
    to have a guard in front of it today.

    Exactly one of the two must be supplied, and either is sufficient:

    * `current_password` - for an account that has one.
    * `reauthentication_token` - the single-use proof from a completed Google
      re-authentication, for an account that has no password, or one that has
      both and would rather use Google.

    Requiring both where both exist would be step-up MFA. That is a deliberate
    product choice the product has not made, and inventing it here would mean a
    person with a password *and* a Google identity has a harder time leaving
    than one with either - punishing the more secure configuration.

    Neither is refused with `reauthentication_required`, which is also what an
    account with no password gets: it names the thing to go and do rather than
    the thing that is missing.
    """

    current_password: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAXIMUM_PASSWORD_LENGTH,
    )
    # The proof from `POST /auth/google/reauth/callback`. An alternative to the
    # password, not an addition to it: requiring both would be step-up MFA, and
    # the product has not asked for that. Either is a fresh demonstration that
    # the person holding the session is the person who owns the account.
    reauthentication_token: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAXIMUM_TOKEN_LENGTH,
    )


class AccountStateResponse(BaseModel):
    """What an account lifecycle action left behind.

    Carries the version so an administrator can see that a revocation took
    effect. The number says nothing about any token - it is a counter, not a
    secret - and no token is ever returned here or written to a log.
    """

    id: uuid.UUID
    email: str
    is_active: bool
    token_version: int


class WorkspaceSummary(BaseModel):
    """A workspace as seen by one member, including their role in it and its status.

    `status` is the workspace's own (FEB-07, ADR-194): a suspended workspace
    stays in the caller's list so a switcher can say so, rather than vanishing.
    """

    id: uuid.UUID
    name: str
    slug: str
    role: TenantRole
    status: TenantStatus


class SessionResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = Field(default="bearer")
    expires_in: int
    active_workspace: WorkspaceSummary | None = None


class AccessTokenResponse(BaseModel):
    """Result of switching workspace: the refresh token is left untouched."""

    access_token: str
    token_type: Literal["bearer"] = Field(default="bearer")
    expires_in: int
    active_workspace: WorkspaceSummary


class ProfileResponse(BaseModel):
    id: uuid.UUID
    email: str
    full_name: str | None = None
    # The account's avatar, or None. Populated today only by Google sign-in,
    # which refreshes it on every login; a password-only account has none until
    # it connects an identity. Always an https URL - the Google verifier
    # refuses anything else before it can be stored - so a client may render it
    # directly.
    avatar_url: str | None = None
    # When this address was last proven reachable, or None if it never was
    # (docs/EMAIL_VERIFICATION.md). Reported so a client can decide whether to
    # offer the "verify your email" prompt at all - without it there is no way
    # to know, and a client that has to ask for a code to find out would mail
    # somebody a code they did not need.
    #
    # Reporting it is not the same as enforcing it. Nothing server-side reads
    # this to decide access, and a client that chooses to nag about it is
    # making a product decision, not an authorization one.
    email_verified_at: datetime | None = None
    platform_role: PlatformRole | None = None
    # The account's language (FEB-09), or None when the person never chose one
    # - their e-mail is then in English. Every device they sign in on follows it.
    locale: Locale | None = None
    # Which ways in the account has (FEB-45): a password of its own, and a
    # Google identity. Two yes / no facts about the caller's own account, so a
    # client offers "change" or "set" a password, "connect" or "disconnect"
    # Google, and the proof that closes the account. Nothing else of the
    # identity is reported.
    has_password: bool = False
    google_connected: bool = False
    workspaces: list[WorkspaceSummary] = Field(default_factory=list)


class ProfileUpdateRequest(_Payload):
    """`PATCH /auth/me`: the account's language, and nothing else (FEB-09).

    Required, and nullable: an empty body is refused rather than read as "no
    change", and `null` clears the choice back to English.
    """

    locale: Locale | None
