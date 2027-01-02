"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.models.billing import Subscription
from app.modules.billing.models.billing_incident import BillingIncident
from app.modules.billing.models.invoice import Invoice, Payment
from app.modules.billing.models.payment_method import PaymentMethod
from app.modules.billing.models.topup import TopupPurchase
from app.modules.billing.repositories.billing_incident_repository import BillingIncidentRepository
from app.modules.billing.repositories.billing_repository import SubscriptionRepository
from app.modules.billing.repositories.invoice_repository import InvoiceRepository, PaymentRepository
from app.modules.billing.repositories.payment_method_repository import PaymentMethodRepository
from app.modules.billing.repositories.topup_repository import TopupPurchaseRepository


async def active_payment_methods(
    session: AsyncSession, *, tenant_id: uuid.UUID
) -> list[PaymentMethod]:
    """Cards that may still be charged, newest first."""
    return await PaymentMethodRepository(session, tenant_id=tenant_id).list_active()


async def find_subscription(session: AsyncSession, *, tenant_id: uuid.UUID) -> Subscription | None:
    """The workspace's subscription, if it has one."""
    return await SubscriptionRepository(session, tenant_id=tenant_id).get()


async def active_topups(
    session: AsyncSession, *, tenant_id: uuid.UUID, at: datetime
) -> list[TopupPurchase]:
    """Every top-up live at `at`, soonest to expire first."""
    return await TopupPurchaseRepository(session, tenant_id=tenant_id).active(at=at)


async def latest_invoices(
    session: AsyncSession, *, tenant_id: uuid.UUID, limit: int
) -> list[Invoice]:
    """The workspace's newest invoices."""
    return await InvoiceRepository(session, tenant_id=tenant_id).latest(limit=limit)


async def latest_payments(
    session: AsyncSession, *, tenant_id: uuid.UUID, limit: int
) -> list[Payment]:
    """The workspace's newest payments."""
    return await PaymentRepository(session, tenant_id=tenant_id).latest(limit=limit)


async def open_incidents(
    session: AsyncSession, *, tenant_id: uuid.UUID, limit: int
) -> list[BillingIncident]:
    """What went wrong with the workspace's money and is not settled, newest first."""
    return await BillingIncidentRepository(session, tenant_id=tenant_id).open(limit=limit)


__all__ = [
    "active_payment_methods",
    "active_topups",
    "find_subscription",
    "latest_invoices",
    "latest_payments",
    "open_incidents",
]
