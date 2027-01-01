"""Choosing a campaign's audience by hand."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.modules.campaigns.repositories.contact_picker_repository import PickedContact
from app.modules.campaigns.services.contact_picker import ContactPicker
from app.modules.contacts.schemas import MAX_PICKER_PAGE, MAX_PICKER_SEARCH
from app.modules.leads.public import LeadStatus
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.database.pagination import MAX_CURSOR_LENGTH
from app.shared.http.dependencies import SessionDep
from app.shared.http.pagination import CursorPage
from app.shared.http.route import CommittingRoute

router = APIRouter(route_class=CommittingRoute, prefix="/contacts", tags=["contacts"])


class PickedContactLead(BaseModel):
    id: uuid.UUID
    name: str | None
    status: LeadStatus


class PickedContactRead(BaseModel):
    """One contact as the picker shows it."""

    id: uuid.UUID
    # The name to show: the one a member gave, else the channel's (CD-05).
    display_name: str | None
    # The name a member gave, or null (FEB-19).
    name: str | None
    wa_id: str | None
    lead: PickedContactLead | None
    # On a number: that conversation's last inbound message. Without one: when
    # the contact was last seen anywhere.
    last_inbound_at: datetime | None
    # A refusal of marketing on the number's channel (WhatsApp without a number).
    opted_out_at: datetime | None
    # Whether a campaign from the number could reach them; null without a number.
    eligible_for_campaign: bool | None
    # `opted_out`, or null.
    ineligible_reason: str | None

    @classmethod
    def from_row(cls, row: PickedContact) -> PickedContactRead:
        return cls(
            id=row.id,
            display_name=row.display_name,
            name=row.name,
            wa_id=row.wa_id,
            lead=(
                PickedContactLead(id=row.lead_id, name=row.lead_name, status=row.lead_status)
                if row.lead_id is not None and row.lead_status is not None
                else None
            ),
            last_inbound_at=row.last_inbound_at,
            opted_out_at=row.opted_out_at,
            eligible_for_campaign=row.eligible_for_campaign,
            ineligible_reason=row.ineligible_reason,
        )


@router.get("", response_model=CursorPage[PickedContactRead], summary="Find contacts")
async def list_contacts(
    workspace: ActiveWorkspaceDep,
    session: SessionDep,
    q: Annotated[str | None, Query(max_length=MAX_PICKER_SEARCH)] = None,
    account_id: uuid.UUID | None = None,
    eligible_for_campaign: bool = False,
    limit: Annotated[int, Query(ge=1, le=MAX_PICKER_PAGE)] = MAX_PICKER_PAGE,
    cursor: Annotated[str | None, Query(max_length=MAX_CURSOR_LENGTH)] = None,
) -> CursorPage[PickedContactRead]:
    """The campaigns page's contact picker (PG-07), newest activity first.

    `q`: digits search the WhatsApp number, anything else the contact's name -
    the one a member gave or the channel's - or their active lead's, with
    Turkish letters folded (the dotted and dotless i are one letter).
    `account_id`: contacts with a conversation on that number, each with
    whether a campaign from it could reach them;
    `eligible_for_campaign=true` keeps only those (it needs `account_id`, 422
    `account_required` otherwise). Any member.
    """
    page = await ContactPicker(session, tenant_id=workspace.tenant.id).page(
        q=q,
        account_id=account_id,
        eligible_for_campaign=eligible_for_campaign,
        limit=limit,
        cursor=cursor,
    )
    return CursorPage[PickedContactRead](
        items=[PickedContactRead.from_row(row) for row in page.items],
        next_cursor=page.next_cursor,
    )
