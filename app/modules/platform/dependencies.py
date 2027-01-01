"""What a platform route asks for."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.platform.api.tenant_billing_summary import TenantBillingSummaryBuilder
from app.shared.http.dependencies import SessionDep, SettingsDep


def get_summaries(session: SessionDep, settings: SettingsDep) -> TenantBillingSummaryBuilder:
    return TenantBillingSummaryBuilder(session, settings=settings)


SummariesDep = Annotated[TenantBillingSummaryBuilder, Depends(get_summaries)]

__all__ = ["SummariesDep", "get_summaries"]
