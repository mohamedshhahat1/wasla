"""One workspace's billing incidents, for the people who settle them."""

from __future__ import annotations

from sqlalchemy import ColumnElement

from app.modules.billing.models.billing_incident import BillingIncident, BillingIncidentStatus
from app.shared.database.repository import TenantScopedRepository


class BillingIncidentRepository(TenantScopedRepository[BillingIncident]):
    model = BillingIncident

    def _tenant_filter(self) -> ColumnElement[bool]:
        return BillingIncident.tenant_id == self.tenant_id

    async def open(self, *, limit: int) -> list[BillingIncident]:
        """The ones nobody has settled, newest first."""
        return await self._all(
            self._select()
            .where(BillingIncident.status == BillingIncidentStatus.OPEN)
            .order_by(BillingIncident.created_at.desc(), BillingIncident.id.desc())
            .limit(limit)
        )


__all__ = ["BillingIncidentRepository"]
