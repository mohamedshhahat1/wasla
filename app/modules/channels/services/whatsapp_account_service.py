"""Connecting and managing WhatsApp accounts for a workspace.

**A number is claimed by proving control of it, never by naming it** (ADR-037).
The credential supplied with a connect request is checked against Meta before
anything is written: a token that can read the phone number node is a token the
owning business issued, and nothing else can read it. Every identifier stored on
the row - the business account, the display number, the verified name - is taken
from Meta's answer rather than from the request, because the request is exactly
the thing being checked.

The platform credential is deliberately not a route to this. It can read every
number the platform is connected to, so allowing it would let any workspace
claim any of them, which is the hole ownership proof exists to close. A
deployment can therefore connect a number only when the workspace supplies its
own token.

A number claimed before proof existed carries no `ownership_verified_at`, and
`reverify` is how it gets one without giving the number up first (ADR-041).
Releasing and re-claiming would work too, and would free the number to the whole
platform in between - so the safe-looking route is the dangerous one, and this
method exists so nobody has to take it.

Storing that token is a separate question with a separate answer. Verification
needs the plaintext for the length of one call; storage needs a configured
encryption key (ADR-034). A deployment without a key still connects numbers -
proof happens, the plaintext is discarded, and sending falls back to the
platform credential exactly as before - because refusing to store a secret we do
not need to keep is not a reason to refuse the claim.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditAction, AuditActorKind
from app.modules.audit.recorder import AuditTrail
from app.modules.channels.capacity.guard import ChannelCapacityGuard
from app.modules.channels.models.channel import ConnectionDisabledReason
from app.modules.channels.models.messaging_limit import LimitSource
from app.modules.channels.models.whatsapp import WhatsAppAccount, WhatsAppAccountStatus
from app.modules.channels.providers.whatsapp.ownership import OwnershipVerifier, VerifiedNumber
from app.modules.channels.repositories.channel_repository import ChannelConnectionRepository
from app.modules.channels.repositories.whatsapp_repository import WhatsAppAccountRepository
from app.modules.channels.services.channel_connection_service import stop_automation
from app.modules.channels.services.credential_service import CredentialService
from app.modules.channels.services.messaging_limit_service import MessagingLimitService
from app.modules.identity.models.user import User
from app.shared.channel import Channel
from app.shared.exceptions import DependencyUnavailableError
from app.shared.observability.logging import get_logger

logger = get_logger(__name__)


class WhatsAppAccountService:
    """Every method takes the workspace explicitly; nothing is inferred."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        ownership: OwnershipVerifier | None = None,
        credentials: CredentialService | None = None,
        default_plan_code: str | None = None,
        limits: MessagingLimitService | None = None,
    ) -> None:
        self._session = session
        # Meta's messaging limit for the number's portfolio (LIM-01), read on
        # connect, rotation and enable - always before any lock is taken - and
        # stored with the number. Optional: without it nothing is read and a
        # campaign on the number waits until something reads it.
        self._limits = limits
        # Without a verifier nothing can be connected. Optional in the
        # signature only so a caller that never connects - a test exercising
        # enable/disable - need not build one; `connect` refuses rather than
        # proceeding unverified.
        self._ownership = ownership
        # Optional: without one, a workspace cannot store its own token and
        # says so, rather than storing it unencrypted.
        self._credentials = credentials
        # What a release of an Embedded Signup number owes Meta afterwards -
        # its token and Messaging account, read before the release drops the
        # token (RL-02). Held for the length of the request, never stored.
        self.release_follow_up: tuple[str, str] | None = None
        # The plan a workspace without a serving subscription is held to, for
        # the channel capacity guard (ENT-08). From settings, never a request.
        self._default_plan_code = default_plan_code

    def _accounts(self, tenant_id: uuid.UUID) -> WhatsAppAccountRepository:
        return WhatsAppAccountRepository(self._session, tenant_id=tenant_id)

    def _guard(self, tenant_id: uuid.UUID) -> ChannelCapacityGuard:
        return ChannelCapacityGuard(
            self._session, tenant_id=tenant_id, default_plan_code=self._default_plan_code
        )

    def capacity_guard(self, tenant_id: uuid.UUID) -> ChannelCapacityGuard:
        """The channel capacity guard this service asks (ENT-08), for Embedded Signup too."""
        return self._guard(tenant_id)

    @property
    def messaging_limits(self) -> MessagingLimitService | None:
        return self._limits

    async def connect(
        self,
        *,
        tenant_id: uuid.UUID,
        phone_number_id: str,
        access_token: str,
        waba_id: str | None = None,
        display_name: str | None = None,
        actor: User | None = None,
    ) -> WhatsAppAccount:
        """Claim a phone number for this workspace, having proven control of it.

        The order is load-bearing. Meta is asked *before* the row is written, so
        a failed proof leaves nothing behind and cannot be used to squat a
        number: a request that cannot be verified never reaches the uniqueness
        index at all.

        `waba_id` is an assertion to check, not a value to store. If Meta names
        a different business account the claim is refused rather than quietly
        corrected, because a mismatch means the person connecting believes
        something untrue about which account this number sits on.

        **Channel capacity is asked twice** (ENT-08): before Meta - so a
        workspace with no free slot, or whose plan does not include WhatsApp,
        never makes Wasla call Meta - and again under the workspace's lock in
        this transaction, after the proof and before the insert, which is the
        answer that holds against a concurrent claim.
        """
        if self._ownership is None:
            # Our misconfiguration, not the caller's mistake, so 503. Failing
            # closed here is the point of the whole module: the alternative is
            # a deployment that silently accepts unproven claims.
            raise DependencyUnavailableError(
                "WhatsApp number verification is not available in this deployment."
            )

        guard = self._guard(tenant_id)
        await guard.precheck(Channel.WHATSAPP)

        # Identifiers are stripped because they are copied by hand from the Meta
        # dashboard, and a trailing space would silently break webhook
        # resolution for every inbound message.
        number = phone_number_id.strip()
        claimed_waba = waba_id.strip() if waba_id else None

        verified = await self._ownership.verify(
            access_token=access_token,
            phone_number_id=number,
            claimed_waba_id=claimed_waba,
        )
        # The portfolio's messaging limit, with the credential just proven
        # (LIM-01): before the capacity lock, so no lock is held across Meta.
        limit = (
            await self._limits.read_quietly(
                access_token=access_token, phone_number_id=verified.phone_number_id
            )
            if self._limits is not None
            else None
        )

        return await self.claim_verified(
            tenant_id=tenant_id,
            verified=verified,
            access_token=access_token,
            limit=limit,
            guard=guard,
            display_name=display_name,
            actor=actor,
        )

    async def claim_verified(
        self,
        *,
        tenant_id: uuid.UUID,
        verified: VerifiedNumber,
        access_token: str,
        limit: str | None,
        guard: ChannelCapacityGuard,
        display_name: str | None = None,
        actor: User | None = None,
        audit_meta: Mapping[str, object] | None = None,
    ) -> WhatsAppAccount:
        """Write the claim Meta has just proven, under the workspace's lock (ENT-08).

        The second half of `connect`, and the whole of what an Embedded Signup
        onboarding writes for a new number (ADR-204, EX-09): one path for both,
        so tenure, identities, the slot and the sealed token are the same
        whichever way the number was proven.
        """
        slot = await guard.reserve_or_refuse(Channel.WHATSAPP)
        account = await self._accounts(tenant_id).connect(
            phone_number_id=verified.phone_number_id,
            # Meta's answer, not the request's claim.
            waba_id=verified.waba_id,
            display_phone_number=verified.display_phone_number,
            slot=slot,
            display_name=display_name.strip() if display_name else None,
            verified_name=verified.verified_name,
            ownership_verified_at=datetime.now(UTC),
        )

        if self._credentials is not None and self._credentials.can_store:
            # Encrypted before it is anywhere near the session. The plaintext
            # exists only for the length of this call (ADR-034).
            account.access_token_encrypted = self._credentials.seal(
                access_token,
                tenant_id=tenant_id,
                connection_id=account.id,
                channel=Channel.WHATSAPP,
            )
        else:
            # Proof happened; the token is simply not kept. Sending falls back
            # to the platform credential, as it did for every workspace before
            # per-workspace tokens existed.
            logger.info(
                "whatsapp.credential_not_stored",
                extra={
                    "event": "whatsapp.credential_not_stored",
                    "reason": "no_encryption_key",
                    "phone_number_id": account.phone_number_id,
                },
            )

        if self._limits is not None:
            await self._limits.attach(account, limit, source=LimitSource.API)

        # created_at is a server default, and serialising an unrefreshed row
        # would trigger a lazy load outside the async greenlet context.
        await self._session.flush()
        await self._session.refresh(account)

        AuditTrail(self._session, tenant_id=tenant_id).record(
            AuditAction.WHATSAPP_ACCOUNT_CONNECTED,
            actor=actor,
            actor_kind=AuditActorKind.USER if actor is not None else AuditActorKind.SYSTEM,
            target_type="whatsapp_account",
            target_id=account.id,
            # The display number, not the token or the account id: a person
            # reading this needs to recognise which number it was.
            target_label=account.display_phone_number,
            # Records that the claim was proven and against which business
            # account, so the trail answers "on what basis did they get it?"
            # No part of the credential appears here or anywhere else.
            meta={
                "waba_id": account.waba_id,
                "ownership_verified": True,
                **(audit_meta or {}),
            },
        )

        logger.info(
            "whatsapp.account_connected",
            extra={"phone_number_id": account.phone_number_id},
        )
        return account

    async def reverify(
        self,
        *,
        tenant_id: uuid.UUID,
        account_id: uuid.UUID,
        access_token: str,
        actor: User | None = None,
    ) -> WhatsAppAccount:
        """Prove control of a number this workspace already holds (ADR-041).

        The migration path for rows claimed before ownership proof existed, and
        the reason it has to exist: without it the only way to attach proof to
        such a row is to release it and claim it again - which frees the number
        to the entire platform in between, a race an attacker can win. Refusing
        to build this would have made the safe action the dangerous one.

        **The number is not a parameter.** It is read from the row, so this
        cannot move a claim: an administrator proving control of a number they
        hold is a different act from claiming a new one, and only `connect`
        does the latter. That is what keeps this from being a second, softer
        way in.

        Everything Meta returns overwrites what is stored, exactly as at claim
        time. For a legacy row the stored business account was never verified -
        it was typed in - so Meta's answer is the first trustworthy value the
        row has ever had.
        """
        if self._ownership is None:
            raise DependencyUnavailableError(
                "WhatsApp number verification is not available in this deployment."
            )

        # Live claims only. Re-proving a number this workspace has given up
        # would write proof onto a row that no longer entitles it to anything,
        # and if somebody else now holds the number it would be a claim about
        # their traffic.
        account = await self._accounts(tenant_id).require_live_by_id(account_id)
        previous_waba = account.waba_id

        verified = await self._ownership.verify(
            access_token=access_token,
            phone_number_id=account.phone_number_id,
            # Not passed as an assertion to check. The stored value may predate
            # any verification, so checking against it would refuse exactly the
            # rows this exists to rescue.
            claimed_waba_id=None,
        )
        # A rotated credential reads the limit again (LIM-01), before any write.
        limit = (
            await self._limits.read_quietly(
                access_token=access_token, phone_number_id=account.phone_number_id
            )
            if self._limits is not None
            else None
        )

        account.waba_id = verified.waba_id
        account.display_phone_number = verified.display_phone_number
        account.verified_name = verified.verified_name
        account.ownership_verified_at = datetime.now(UTC)

        if self._credentials is not None and self._credentials.can_store:
            account.access_token_encrypted = self._credentials.seal(
                access_token,
                tenant_id=tenant_id,
                connection_id=account.id,
                channel=Channel.WHATSAPP,
            )
        if self._limits is not None:
            await self._limits.attach(account, limit, source=LimitSource.API)

        await self._session.flush()
        await self._session.refresh(account)

        AuditTrail(self._session, tenant_id=tenant_id).record(
            AuditAction.WHATSAPP_ACCOUNT_VERIFIED,
            actor=actor,
            actor_kind=AuditActorKind.USER if actor is not None else AuditActorKind.SYSTEM,
            target_type="whatsapp_account",
            target_id=account.id,
            target_label=account.display_phone_number,
            # A business account that changed is worth seeing. On a legacy row
            # it usually means the typed-in value was simply wrong; on a
            # verified one it means the number moved, which somebody should
            # know about. No part of the credential appears here.
            meta={
                "waba_id": account.waba_id,
                "previous_waba_id": previous_waba,
                "waba_changed": previous_waba != account.waba_id,
            },
        )

        logger.info(
            "whatsapp.account_verified",
            extra={
                "event": "whatsapp.account_verified",
                "phone_number_id": account.phone_number_id,
            },
        )
        return account

    def _unsubscribe_owed(self, account: WhatsAppAccount) -> tuple[str, str] | None:
        """The token and Messaging account an Embedded Signup release unsubscribes with."""
        if (
            not account.is_embedded_signup
            or account.access_token_encrypted is None
            or self._credentials is None
        ):
            return None
        try:
            resolved = self._credentials.resolve(account)
        except Exception:  # a token that cannot be opened unsubscribes nothing
            logger.warning(
                "whatsapp.unsubscribe_skipped",
                extra={"event": "whatsapp.unsubscribe_skipped", "reason": "credential"},
            )
            return None
        if not resolved.is_own:
            return None
        return resolved.token, account.messaging_account_id or account.waba_id

    async def list_accounts(self, *, tenant_id: uuid.UUID) -> list[WhatsAppAccount]:
        return await self._accounts(tenant_id).list_all()

    async def set_status(
        self,
        *,
        tenant_id: uuid.UUID,
        account_id: uuid.UUID,
        status: WhatsAppAccountStatus,
        actor: User | None = None,
    ) -> WhatsAppAccount:
        """Enable or disable an account.

        The lookup is workspace-scoped, so an account belonging to another
        workspace is not found rather than refused, and it is restricted to live
        claims: re-enabling a number this workspace has given up would be
        meaningless at best and, once somebody else holds it, wrong.

        **Enabling a disabled number takes a channel slot** (ENT-07): it freed
        its slot when it was disabled, so it needs a free one back - asked of
        the guard under the workspace's lock, and refused with 409 when there
        is none. This closes the bypass the baseline measured, where enabling
        a disabled number put a 1-slot workspace at 2 active. Enabling a number
        that is already active changes nothing and asks nothing. Disabling is
        never refused, at or over capacity alike.
        """
        if status is WhatsAppAccountStatus.RELEASED:
            # Releasing is its own operation with its own audit action and its
            # own consequences for other workspaces. Reaching it through the
            # status setter would make giving a number away look like pausing
            # it.
            raise ValueError("Use release() to give up a number.")

        account = await self._accounts(tenant_id).require_live_by_id(account_id)
        limit: str | None = None
        enabling = (
            status is WhatsAppAccountStatus.ACTIVE
            and account.status is not WhatsAppAccountStatus.ACTIVE
        )
        if enabling and self._limits is not None:
            # Enabling reads the limit again with the number's own credential
            # (LIM-01) - before the capacity lock, nothing held across Meta.
            limit = await self._limits.read_with_stored_credential(account)
        connection = await ChannelConnectionRepository(
            self._session, tenant_id=tenant_id
        ).require_by_id(account.id)
        if status is WhatsAppAccountStatus.ACTIVE:
            if account.status is not WhatsAppAccountStatus.ACTIVE:
                await self._guard(tenant_id).reserve_or_refuse(Channel.WHATSAPP)
            if enabling and self._limits is not None:
                await self._limits.attach(account, limit, source=LimitSource.API)
            connection.disabled_reason = None
            connection.disabled_at = None
            connection.disabled_by = None
        else:
            connection.disabled_reason = ConnectionDisabledReason.MANUAL
            connection.disabled_at = datetime.now(UTC)
            connection.disabled_by = actor.id if actor is not None else None
        account.status = status
        await self._session.flush()
        if status is WhatsAppAccountStatus.DISABLED:
            # The same consequence as every other disable path (ENT-14).
            await stop_automation(self._session, tenant_id=tenant_id, connection_id=account.id)

        AuditTrail(self._session, tenant_id=tenant_id).record(
            (
                AuditAction.WHATSAPP_ACCOUNT_DISABLED
                if status is WhatsAppAccountStatus.DISABLED
                else AuditAction.WHATSAPP_ACCOUNT_ENABLED
            ),
            actor=actor,
            actor_kind=AuditActorKind.USER if actor is not None else AuditActorKind.SYSTEM,
            target_type="whatsapp_account",
            target_id=account.id,
            target_label=account.display_phone_number,
        )

        logger.info(
            "whatsapp.account_status_changed",
            extra={"phone_number_id": account.phone_number_id, "status": status.value},
        )
        return account

    async def release(
        self,
        *,
        tenant_id: uuid.UUID,
        account_id: uuid.UUID,
        actor: User | None = None,
    ) -> WhatsAppAccount:
        """Give the number up, so another workspace may prove and claim it.

        Not a delete. The row carries this workspace's conversations and
        messages by foreign key, and destroying a customer's history is not an
        acceptable price for moving a phone number. Setting `released_at`
        removes the row from the partial uniqueness index instead: the claim
        ends, the history stays.

        Not reversible either. Taking the number back means proving control of
        it again, which is the same bar the next workspace has to clear - and
        the bar has to be the same, or "release" becomes a way to hold a number
        in reserve without holding it.

        The stored credential is dropped on the way out. It belongs to a number
        this workspace no longer has, so keeping it would be a live sending
        capability retained past the point of any authority to use it.
        """
        account = await self._accounts(tenant_id).require_live_by_id(account_id)
        self.release_follow_up = self._unsubscribe_owed(account)
        account.status = WhatsAppAccountStatus.RELEASED
        account.released_at = datetime.now(UTC)
        account.access_token_encrypted = None
        # The PIN Wasla set at registration goes with the token (RL-08).
        account.registration_pin_encrypted = None
        await self._session.flush()

        AuditTrail(self._session, tenant_id=tenant_id).record(
            AuditAction.WHATSAPP_ACCOUNT_RELEASED,
            actor=actor,
            actor_kind=AuditActorKind.USER if actor is not None else AuditActorKind.SYSTEM,
            target_type="whatsapp_account",
            target_id=account.id,
            target_label=account.display_phone_number,
        )

        logger.info(
            "whatsapp.account_released",
            extra={
                "event": "whatsapp.account_released",
                "phone_number_id": account.phone_number_id,
            },
        )
        return account
