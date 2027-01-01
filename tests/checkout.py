"""Both halves of a hosted checkout in one object, for tests.

The application keeps them apart: a page is opened by `CheckoutStart` and the
callback that answers it is applied by `CheckoutCallback`. A test of a payment
usually needs both, for one workspace and one provider.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.providers.checkout import CheckoutProvider
from app.modules.billing.services.checkout_callback import CheckoutCallback
from app.modules.billing.services.checkout_start import (
    CheckoutStart,
    StartedCheckout,
    invoice_lines,
)
from app.modules.billing.services.settlement_service import (
    APPLIED,
    DECLINED,
    DUPLICATE,
    MISMATCHED,
    NO_CHANGE,
    REFUSED,
    UNMATCHED,
)


class CheckoutService(CheckoutStart, CheckoutCallback):
    """Opens pages and applies their callbacks."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        provider: CheckoutProvider | None = None,
        default_plan_code: str | None = None,
    ) -> None:
        CheckoutStart.__init__(self, session, tenant_id=tenant_id, provider=provider)
        CheckoutCallback.__init__(
            self,
            session,
            tenant_id=tenant_id,
            provider=provider,
            default_plan_code=default_plan_code,
        )


__all__ = [
    "APPLIED",
    "DECLINED",
    "DUPLICATE",
    "MISMATCHED",
    "NO_CHANGE",
    "REFUSED",
    "UNMATCHED",
    "CheckoutService",
    "StartedCheckout",
    "invoice_lines",
]
