"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.leads.models import Lead
from app.modules.leads.repository import LeadRepository


async def find_lead(
    session: AsyncSession, lead_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> Lead | None:
    """One of this workspace's leads, if it is one."""
    return await LeadRepository(session, tenant_id=tenant_id).get_by_id(lead_id)


__all__ = ["find_lead"]
