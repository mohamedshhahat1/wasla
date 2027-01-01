"""Cards a workspace has saved, and which one renewals use.

A saved card arrives the same way a payment does: the customer completes a
checkout, chooses to keep the card, and the provider tells us about it on a
signed callback. Nothing here is created from a request body - a client cannot
post a token, because a token somebody could post is a token somebody could
steal from another workspace and charge.

The only thing a customer may do through the API is choose which of *their*
saved cards renewals should use, and remove one.

**No card data is stored.** What comes back is an opaque provider token, the
last four digits the provider already prints on receipts, and the scheme name.
`PaymentMethod` has nowhere to put a card number, which is a stronger guarantee
than a rule saying not to.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.models.payment_method import PaymentMethod, PaymentMethodStatus
from app.modules.billing.providers.checkout import SavedPaymentMethod
from app.modules.billing.repositories.payment_method_repository import (
    PaymentMethodRepository,
    PlatformPaymentMethodRepository,
)
from app.modules.billing.services.payment_token_service import PaymentTokenProtector
from app.shared.config.settings import Settings
from app.shared.exceptions import ConflictError, NotFoundError
from app.shared.observability.logging import get_logger

logger = get_logger(__name__)


class PaymentMethodService:
    """Saved cards for one workspace."""

    def __init__(self, session: AsyncSession, *, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._methods = PaymentMethodRepository(session, tenant_id=tenant_id)

    async def list_methods(self) -> list[PaymentMethod]:
        return await self._methods.list_active()

    async def default_method(self) -> PaymentMethod | None:
        return await self._methods.default_method()

    async def make_default(self, method_id: uuid.UUID) -> PaymentMethod:
        """Choose which card renewals use.

        The database allows at most one active default per workspace (DB-018),
        so the old default is cleared and flushed *before* the new one is set:
        one transaction, so a failure between the two leaves the old default,
        never none. The workspace's cards are locked first, so two concurrent
        choices serialise - the second waits, re-reads and wins cleanly rather
        than colliding with the first.
        """
        active = await self._methods.lock_active()
        method = await self._require(method_id)
        if not method.is_chargeable or method not in active:
            raise ConflictError("This card has been removed and cannot be used.")

        for existing in active:
            if existing.is_default and existing.id != method.id:
                existing.is_default = False
        await self._session.flush()
        method.is_default = True
        await self._session.flush()

        logger.info(
            "billing.payment_method_default_changed",
            extra={
                "event": "billing.payment_method_default_changed",
                "tenant_id": str(self._tenant_id),
                "payment_method_id": str(method.id),
            },
        )
        return method

    async def revoke(self, method_id: uuid.UUID, *, now: datetime | None = None) -> PaymentMethod:
        """Stop using a card, without erasing what it paid for.

        Revoked rather than deleted: payments point at it, and the record of
        which card collected last month's invoice should survive somebody
        tidying their account. A revoked card is never chosen for a renewal.
        """
        moment = now if now is not None else datetime.now(UTC)
        method = await self._require(method_id)
        if not method.is_chargeable:
            return method

        _revoke(method, at=moment)
        await self._session.flush()

        logger.info(
            "billing.payment_method_revoked",
            extra={
                "event": "billing.payment_method_revoked",
                "tenant_id": str(self._tenant_id),
                "payment_method_id": str(method.id),
            },
        )
        return method

    async def _require(self, method_id: uuid.UUID) -> PaymentMethod:
        """One card of this workspace's, or a 404.

        Tenant-scoped through the repository, so another workspace's card id is
        indistinguishable from one that does not exist - which matters more
        here than usual, because the thing being addressed can be charged.
        """
        method = await self._methods.get_by_id(method_id)
        if method is None:
            raise NotFoundError("No such payment method.")
        return method


def _revoke(method: PaymentMethod, *, at: datetime) -> None:
    method.status = PaymentMethodStatus.REVOKED
    method.revoked_at = at
    method.is_default = False


async def revoke_every_method(session: AsyncSession, *, tenant_id: uuid.UUID, now: datetime) -> int:
    """Stop using every card a workspace saved. Returns how many that was."""
    methods = await PaymentMethodRepository(session, tenant_id=tenant_id).list_active()
    for method in methods:
        _revoke(method, at=now)
    return len(methods)


async def remember_saved_method(
    session: AsyncSession,
    *,
    settings: Settings,
    tenant_id: uuid.UUID,
    provider: str,
    saved: SavedPaymentMethod,
    now: datetime | None = None,
) -> tuple[PaymentMethod, bool]:
    """Record a card the provider says a customer saved. Returns (card, is_new).

    A module function rather than a method because the caller is the webhook,
    which resolves the workspace from a payment *we* issued and then has no
    further need of a service object.

    Idempotent on the provider's token, and by the constraint rather than by
    the read: a saved-card notification is retried like any other callback, and
    two retries arriving together would both find nothing. The savepoint keeps
    the outer transaction usable when one loses.

    The first card a workspace saves becomes its default. Later ones do not,
    because silently moving renewals onto a card somebody added for a one-off
    payment is a surprise nobody asked for.
    """
    del now  # timestamps are database-managed; kept for a uniform signature
    protector = PaymentTokenProtector.from_settings(settings)
    fingerprint = protector.fingerprint(provider=provider, token=saved.token)
    unscoped = PlatformPaymentMethodRepository(session)
    existing = await unscoped.get_by_fingerprint(provider=provider, fingerprint=fingerprint)
    if existing is not None:
        return existing, False

    methods = PaymentMethodRepository(session, tenant_id=tenant_id)
    is_first = await methods.default_method() is None
    method_id = uuid.uuid4()
    protected = protector.seal(
        saved.token,
        provider=provider,
        tenant_id=tenant_id,
        method_id=method_id,
    )

    # As the default when it looked like the first card, and - if the partial
    # unique index says another card became the default in the meantime, two
    # first cards saved at once (DB-018) - once more as an ordinary card.
    attempts = (True, False) if is_first else (False,)
    for as_default in attempts:
        try:
            async with session.begin_nested():
                created = methods.create(
                    method_id=method_id,
                    provider=provider,
                    provider_token=protected.ciphertext,
                    token_fingerprint=protected.fingerprint,
                    provider_token_id=saved.provider_token_id or None,
                    masked_pan=saved.masked_pan,
                    brand=saved.brand,
                    is_default=as_default,
                )
                await session.flush()
            break
        except IntegrityError:
            # Another delivery of the same notification won. Re-read rather
            # than raise: the caller answers 200 either way, and the card
            # exists.
            found = await unscoped.get_by_fingerprint(provider=provider, fingerprint=fingerprint)
            if found is not None:
                return found, False
            if not as_default:  # pragma: no cover - nothing else refuses a plain card
                raise

    logger.info(
        "billing.payment_method_saved",
        extra={
            "event": "billing.payment_method_saved",
            "tenant_id": str(tenant_id),
            "payment_method_id": str(created.id),
            "brand": saved.brand,
            # Never the token: it is what charges the card.
        },
    )
    return created, True
