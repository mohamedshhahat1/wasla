"""What one person's copy of a campaign says (PER-01, HMR-01).

Pure resolving over facts read in one query: the same answer for a preview, for a
test send and for the audience the values are frozen on.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Sequence
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.campaigns.models.campaign import (
    Campaign,
)
from app.modules.campaigns.rules.personalisation import (
    Mapping,
    ParameterSource,
    PersonFacts,
    Rendered,
    raw_value,
    resolve,
)
from app.modules.channels.public import (
    PLACEHOLDER,
    CampaignParameters,
    HeaderFileParameter,
    parameter_spec,
    require_template,
)
from app.modules.contacts.public import (
    Contact,
)
from app.modules.conversations.public import (
    safe_upload_filename,
)
from app.modules.leads.public import Lead, LeadStatus
from app.modules.media.public import (
    CampaignHeaderMedia,
    HeaderMediaKind,
)
from app.shared.observability.logging import get_logger
from app.shared.text.one_line import one_line

logger = get_logger(__name__)

# `CAMPAIGN_PARAMETER_MAX_CHARS` (PER-03).
DEFAULT_PARAMETER_MAX_CHARS: Final = 60


def personal(defaults: CampaignParameters, rendered: Rendered | None) -> CampaignParameters:
    """The campaign's parameters with one person's own values, when there are any (PER-02)."""
    if rendered is None:
        return defaults
    return CampaignParameters(
        body=rendered.body or defaults.body,
        header=rendered.header or defaults.header,
        buttons=defaults.buttons,
        header_file_kind=defaults.header_file_kind,
        header_file=defaults.header_file,
    )


def template_header_text(components: Any) -> str | None:
    for component in components if isinstance(components, list) else ():
        if (
            isinstance(component, dict)
            and str(component.get("type", "")).upper() == "HEADER"
            and str(component.get("format", "TEXT")).upper() == "TEXT"
        ):
            text = component.get("text")
            return text if isinstance(text, str) else None
    return None


def _literal(value: str) -> Callable[[re.Match[str]], str]:
    def replace(_match: re.Match[str]) -> str:
        return value

    return replace


def button_texts(components: Any, values: dict[int, str]) -> tuple[str, ...]:
    """Each button's label, a URL button's link with its suffix filled in."""
    found: list[str] = []
    for component in components if isinstance(components, list) else ():
        if not isinstance(component, dict) or str(component.get("type", "")).upper() != "BUTTONS":
            continue
        for index, button in enumerate(component.get("buttons") or []):
            if not isinstance(button, dict):
                continue
            label = str(button.get("text", ""))
            url = button.get("url")
            if isinstance(url, str) and index in values:
                # A function, not a replacement string: a backslash in the
                # value is text, not a group reference.
                url = PLACEHOLDER.sub(_literal(values[index]), url, count=1)
            found.append(f"{label} ({url})" if isinstance(url, str) else label)
    return tuple(found)


def upload_name(asset: CampaignHeaderMedia) -> str:
    """The Meta-safe name the file is uploaded and sent with, as an attachment's (MEDIA-06)."""
    return safe_upload_filename(asset.filename, mime_type=asset.mime_type)


def header_file_for(campaign: Campaign, facts: PersonFacts) -> uuid.UUID | None:
    """The header file the campaign's rules give this person: the first match, else the default.

    Compared as PER-05 normalises a value, ignoring case: "Kitchen" and
    "kitchen " are the same interest.
    """
    for rule in campaign.header_media_rules or []:
        when = rule.get("when") or {}
        mapping = Mapping(
            source=ParameterSource(str(when.get("field"))),
            key=when.get("key"),
            fallback="",
        )
        value = raw_value(mapping, facts)
        if (
            value is not None
            and one_line(value).casefold() == str(when.get("equals", "")).casefold()
        ):
            return uuid.UUID(str(rule["header_media_id"]))
    return campaign.header_media_id


def header_parameter(asset: CampaignHeaderMedia, provider_media_id: str) -> HeaderFileParameter:
    return HeaderFileParameter(
        kind=asset.kind,
        provider_media_id=provider_media_id,
        # Meta shows a document's name: the one its upload used.
        filename=upload_name(asset) if asset.kind == HeaderMediaKind.DOCUMENT.value else None,
    )


class CampaignRendering:
    """Resolves one workspace's campaign values, person by person."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        parameter_max_chars: int | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        # The longest one person's value may be before the fallback is sent (PER-03).
        self._parameter_max_chars = parameter_max_chars or DEFAULT_PARAMETER_MAX_CHARS

    async def renderer(self, campaign: Campaign) -> Callable[[PersonFacts], Rendered] | None:
        """How to resolve one person's values for this campaign; None if nothing is personal."""
        stored = campaign.template_parameters or {}
        body = tuple(Mapping.from_dict(entry) for entry in stored.get("body_sources") or ())
        header = tuple(Mapping.from_dict(entry) for entry in stored.get("header_sources") or ())
        if not any(mapping.personal for mapping in body + header):
            return None
        if not body:
            body = tuple(
                Mapping(ParameterSource.CONSTANT, value=v) for v in campaign.variables or ()
            )
        if not header:
            header = tuple(
                Mapping(ParameterSource.CONSTANT, value=str(v)) for v in stored.get("header") or ()
            )
        template = await require_template(
            self._session, campaign.template_id, tenant_id=self._tenant_id
        )
        spec = parameter_spec(template.components)
        body_names = spec.body if spec is not None else ()
        max_chars = self._parameter_max_chars

        def render(facts: PersonFacts) -> Rendered:
            return resolve(
                body=body,
                header=header,
                facts=facts,
                max_chars=max_chars,
                body_text=template.body_text,
                body_names=body_names,
            )

        return render

    async def facts(self, contacts: Sequence[Contact]) -> dict[uuid.UUID, PersonFacts]:
        """What each contact and their active lead say, in one read (PER-01)."""
        ids = [contact.id for contact in contacts]
        leads = {
            lead.contact_id: lead
            for lead in (
                await self._session.execute(
                    select(Lead).where(
                        Lead.tenant_id == self._tenant_id,
                        Lead.contact_id.in_(ids),
                        Lead.status.not_in([LeadStatus.WON, LeadStatus.LOST]),
                    )
                )
            ).scalars()
        }
        facts: dict[uuid.UUID, PersonFacts] = {}
        for contact in contacts:
            lead = leads.get(contact.id)
            facts[contact.id] = PersonFacts(
                contact_id=contact.id,
                display_name=contact.display_name,
                lead_name=lead.name if lead is not None else None,
                lead_interest=lead.interest if lead is not None else None,
                lead_status=lead.status.value if lead is not None else None,
                lead_budget_amount=lead.budget_amount if lead is not None else None,
                lead_budget_currency=lead.budget_currency if lead is not None else None,
                lead_custom_fields=lead.custom_fields if lead is not None else None,
            )
        return facts


__all__ = [
    "DEFAULT_PARAMETER_MAX_CHARS",
    "CampaignRendering",
    "button_texts",
    "header_file_for",
    "header_parameter",
    "personal",
    "template_header_text",
    "upload_name",
]
