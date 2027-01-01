"""Composing a campaign: the draft, what it says, and the edits it may still take.

**Only an approved template.** Checked when the campaign is composed and again
before every batch, because Meta pauses a template for quality without telling
anyone and hours pass between the two moments.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import (
    AuditAction,
    AuditTrail,
)
from app.modules.campaigns.models.campaign import (
    DEFAULT_MESSAGES_PER_MINUTE,
    MAX_CAMPAIGN_NAME_LENGTH,
    MAX_MESSAGES_PER_MINUTE,
    MIN_MESSAGES_PER_MINUTE,
    Campaign,
    CampaignStatus,
    HeaderMediaMode,
)
from app.modules.campaigns.repositories.campaign_repository import (
    CampaignRecipientRepository,
    CampaignRepository,
)
from app.modules.campaigns.rules.personalisation import (
    Mapping,
    ParameterSource,
)
from app.modules.campaigns.services.campaign_eligibility import HEADER_MEDIA_NOT_STORED_CODE
from app.modules.campaigns.services.campaign_rendering import DEFAULT_PARAMETER_MAX_CHARS
from app.modules.channels.public import (
    CampaignParameters,
    parameter_refusal,
    parameter_spec,
    refusal_reason_for,
    require_template,
    require_whatsapp_account,
)
from app.modules.identity.public import User
from app.modules.leads.public import Lead
from app.modules.media.public import (
    CampaignHeaderMedia,
    require_header_file,
)
from app.shared.exceptions import (
    ConflictError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import (
    record_campaign_event,
)
from app.shared.text.one_line import one_line

logger = get_logger(__name__)

# The stable error code a campaign on a template that is not marketing is
# refused with at composition (CMP-09).
TEMPLATE_CATEGORY_CODE: Final = "template_category"

# Per-recipient header media (HMR-01).
HEADER_RULES_NEED_MODE_CODE: Final = "header_media_rules_need_per_recipient"

HEADER_MEDIA_DEFAULT_REQUIRED_CODE: Final = "header_media_default_required"

HEADER_MEDIA_KIND_MISMATCH_CODE: Final = "header_media_kind_mismatch"

HEADER_MEDIA_TOO_MANY_FILES_CODE: Final = "header_media_too_many_files"

#: The most distinct header files one campaign may send, and the most uploads
#: to Meta one connection makes a minute for them (HMR-01, HMR-02).
DEFAULT_HEADER_MEDIA_MAX_FILES: Final = 20

# The stable error codes of a composition's per-person values (PER-01, PER-03).
PARAMETERS_CONFLICT_CODE: Final = "parameters_conflict"

PARAMETER_VALUE_REQUIRED_CODE: Final = "parameter_value_required"

PARAMETER_FALLBACK_REQUIRED_CODE: Final = "parameter_fallback_required"

PARAMETER_FALLBACK_TOO_LONG_CODE: Final = "parameter_fallback_too_long"

PARAMETER_KEY_UNKNOWN_CODE: Final = "parameter_key_unknown"

PARAMETER_SOURCE_NOT_ALLOWED_CODE: Final = "parameter_source_not_allowed"

# The draft lifecycle's stable error codes (PG-03, PG-04, PG-08).
CAMPAIGN_NOT_EDITABLE_CODE: Final = "campaign_not_editable"

CAMPAIGN_NOT_DELETABLE_CODE: Final = "campaign_not_deletable"

CAMPAIGN_VERSION_CONFLICT_CODE: Final = "campaign_version_conflict"

CAMPAIGN_VERSION_REQUIRED_CODE: Final = "campaign_version_required"

IDEMPOTENCY_KEY_REUSED_CODE: Final = "idempotency_key_reused"

# How long a create key names its draft (PG-08).
CREATE_KEY_LIFETIME: Final = timedelta(hours=24)

# What a draft edit may change (PG-03), and which of those are its composition.
COMPOSITION_FIELDS: Final = frozenset(
    {
        "account_id",
        "template_id",
        "variables",
        "header_variables",
        "button_parameters",
        "body_mappings",
        "header_mappings",
        "header_media_id",
        "header_media_mode",
        "header_media_rules",
    }
)

DRAFT_FIELDS: Final = COMPOSITION_FIELDS | {"name", "description", "messages_per_minute"}


@dataclass(frozen=True, slots=True)
class _Composition:
    """A validated composition: the send's parameters and the mappings behind them."""

    parameters: CampaignParameters
    body_sources: tuple[Mapping, ...] | None = None
    header_sources: tuple[Mapping, ...] | None = None
    header_mode: str = HeaderMediaMode.CAMPAIGN.value
    header_rules: list[dict[str, Any]] | None = None

    def stored(self) -> dict[str, Any] | None:
        stored = self.parameters.as_dict() or {}
        if self.body_sources is not None:
            stored["body_sources"] = [mapping.as_dict() for mapping in self.body_sources]
        if self.header_sources is not None:
            stored["header_sources"] = [mapping.as_dict() for mapping in self.header_sources]
        if self.body_sources is not None or self.header_sources is not None:
            stored.setdefault("header", list(self.parameters.header))
            stored.setdefault("buttons", [])
        return stored or None


def _validated_name(name: str) -> str:
    trimmed = name.strip()
    if not trimmed:
        raise ValidationError("A campaign needs a name.")
    return trimmed[:MAX_CAMPAIGN_NAME_LENGTH]


def _copy_name(name: str) -> str:
    """A duplicate's name: the original's with " (copy)", within the column (PG-02)."""
    suffix = " (copy)"
    return name[: MAX_CAMPAIGN_NAME_LENGTH - len(suffix)].rstrip() + suffix


def _validated_rate(messages_per_minute: int) -> int:
    if not MIN_MESSAGES_PER_MINUTE <= messages_per_minute <= MAX_MESSAGES_PER_MINUTE:
        raise ValidationError(
            f"The send rate must be between {MIN_MESSAGES_PER_MINUTE} and "
            f"{MAX_MESSAGES_PER_MINUTE} messages per minute."
        )
    return messages_per_minute


class CampaignComposition:
    """Creates, edits, copies and deletes one workspace's drafts."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        header_media_max_files: int = DEFAULT_HEADER_MEDIA_MAX_FILES,
        parameter_max_chars: int | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._header_max_files = header_media_max_files
        # The longest one person's value may be before the fallback is sent (PER-03).
        self._parameter_max_chars = parameter_max_chars or DEFAULT_PARAMETER_MAX_CHARS
        self._campaigns = CampaignRepository(session, tenant_id=tenant_id)
        self._recipients = CampaignRecipientRepository(session, tenant_id=tenant_id)
        self._audit = AuditTrail(session, tenant_id=tenant_id)

    async def create(
        self,
        *,
        account_id: uuid.UUID,
        template_id: uuid.UUID,
        name: str,
        description: str | None = None,
        variables: list[str] | None = None,
        messages_per_minute: int = DEFAULT_MESSAGES_PER_MINUTE,
        created_by_id: uuid.UUID | None = None,
        header_variables: list[str] | None = None,
        button_parameters: dict[int, str] | None = None,
        header_media_id: uuid.UUID | None = None,
        actor: User | None = None,
        body_mappings: list[Mapping] | None = None,
        header_mappings: list[Mapping] | None = None,
        idempotency_key: str | None = None,
        request_hash: str | None = None,
        header_media_mode: str = HeaderMediaMode.CAMPAIGN.value,
        header_media_rules: list[dict[str, Any]] | None = None,
    ) -> Campaign:
        """Compose a draft. Nothing is sent and no audience exists yet.

        **A marketing template only** (CMP-09, ADR-138), and **every parameter
        its components need** (CMP-05, ADR-137): the body's variables, a text
        header's, and each dynamic button's - or a refusal naming the
        component, before anyone is written to. A template whose components
        are not known, or whose header is a location, is refused too.

        **A media header takes the workspace's own stored file** (HM-02,
        HM-03): `header_media_id` names one of this workspace's header files,
        stored, of the kind the template's header names. Another workspace's
        id is not found. Fixed here: nothing changes it afterwards.

        **Each person's own values** (PER-01): `body_mappings` and
        `header_mappings` name, per placeholder, a constant or a field of the
        contact or their active lead, with a fallback - in place of
        `variables` and `header_variables`. Resolved per person when the
        audience is written.

        **A retried create makes one draft** (PG-08): with `idempotency_key`,
        the same key in this workspace within a day returns the draft it made;
        the key reused for a different request (`request_hash`) is refused 409
        `idempotency_key_reused`.
        """
        if idempotency_key is not None:
            earlier = await self._created_with(idempotency_key, request_hash)
            if earlier is not None:
                return earlier
        composition = await self._composition(
            account_id=account_id,
            template_id=template_id,
            variables=variables,
            header_variables=header_variables,
            button_parameters=button_parameters,
            header_media_id=header_media_id,
            body_mappings=body_mappings,
            header_mappings=header_mappings,
            header_media_mode=header_media_mode,
            header_media_rules=header_media_rules,
        )

        campaign = self._campaigns.create(
            account_id=account_id,
            template_id=template_id,
            name=_validated_name(name),
            description=description,
            variables=list(composition.parameters.body) or None,
            messages_per_minute=_validated_rate(messages_per_minute),
            created_by_id=created_by_id,
        )
        campaign.template_parameters = composition.stored()
        campaign.header_media_id = header_media_id
        campaign.header_media_mode = composition.header_mode
        campaign.header_media_rules = composition.header_rules
        if idempotency_key is not None:
            # The draft and its key in one savepoint: a concurrent retry that
            # holds the key first makes this draft vanish and that one answer.
            savepoint = await self._session.begin_nested()
            await self._session.flush()
            claimed = await self._campaigns.claim_create_key(
                key=idempotency_key,
                campaign_id=campaign.id,
                request_hash=request_hash or "",
                stale_before=datetime.now(UTC) - CREATE_KEY_LIFETIME,
            )
            if not claimed:
                await savepoint.rollback()
                earlier = await self._created_with(idempotency_key, request_hash)
                if earlier is None:  # pragma: no cover - the holder rolled back
                    raise ConflictError(
                        "Another request with this key is still being handled. Try again.",
                        error_code=IDEMPOTENCY_KEY_REUSED_CODE,
                    )
                return earlier
            await savepoint.commit()
        # Flushed so the caller can read the generated id and the timestamps.
        # Without it a route serialising this row answers 500: the primary key
        # default and the server defaults are applied at flush, and the request
        # commits after the response has already been built.
        await self._session.flush()
        # Audited (CMP-14): composing a broadcast is where its template and
        # number are chosen. The template's parameters stay out of the trail.
        self._audit.record(
            AuditAction.CAMPAIGN_CREATED,
            actor=actor,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
            meta={
                "account_id": str(account_id),
                "template_id": str(template_id),
                "messages_per_minute": campaign.messages_per_minute,
            },
        )
        logger.info("campaign.created", extra={"campaign_id": str(campaign.id)})
        return campaign

    async def _composition(
        self,
        *,
        account_id: uuid.UUID,
        template_id: uuid.UUID,
        variables: list[str] | None,
        header_variables: list[str] | None,
        button_parameters: dict[int, str] | None,
        header_media_id: uuid.UUID | None,
        body_mappings: list[Mapping] | None,
        header_mappings: list[Mapping] | None,
        header_media_mode: str = HeaderMediaMode.CAMPAIGN.value,
        header_media_rules: list[dict[str, Any]] | None = None,
    ) -> _Composition:
        """Everything a campaign is composed of, validated - the one validator (PG-03).

        Create and the draft edit both go through here, so a draft can never
        be edited into something create would have refused.
        """
        account = await require_whatsapp_account(
            self._session, account_id, tenant_id=self._tenant_id
        )
        if not account.is_active:
            raise ValidationError("This WhatsApp number is disabled.")

        template = await require_template(self._session, template_id, tenant_id=self._tenant_id)
        if template.account_id != account_id:
            # Templates belong to a WhatsApp Business account, and Meta will not
            # render one from a number that does not have it.
            raise ValidationError("That template does not belong to this WhatsApp number.")
        refusal = refusal_reason_for(template)
        if refusal is not None:
            raise ValidationError(refusal)
        if not template.is_sendable:
            # Unreachable while `refusal_reason_for` refuses everything else,
            # and kept because a campaign is the one caller where "unknown to
            # the registry" must not mean "allowed".
            raise ValidationError("A campaign needs a template WhatsApp has approved.")
        if not template.is_marketing:
            # A broadcast is marketing, which is what the model always said and
            # nothing enforced. A utility or authentication template sent to
            # thousands is miscategorised traffic Meta prices and polices as
            # such; an unknown category must not read as marketing.
            raise ValidationError(
                f"A campaign needs a marketing template; this one is "
                f"{template.category.value}.",
                error_code=TEMPLATE_CATEGORY_CODE,
            )

        header_file = None
        if header_media_id is not None:
            header_file = await require_header_file(
                self._session, header_media_id, tenant_id=self._tenant_id
            )
            if not header_file.is_stored:
                raise ValidationError(
                    "This header file is not stored. Upload it again.",
                    error_code=HEADER_MEDIA_NOT_STORED_CODE,
                )
        body_sources = await self._validated_mappings(body_mappings, variables, "body")
        header_sources = await self._validated_mappings(header_mappings, header_variables, "header")
        supplied = CampaignParameters(
            body=(
                tuple(mapping.default() for mapping in body_sources)
                if body_sources is not None
                else tuple(variables or ())
            ),
            header=(
                tuple(mapping.default() for mapping in header_sources)
                if header_sources is not None
                else tuple(header_variables or ())
            ),
            buttons=dict(button_parameters or {}),
            header_file_kind=header_file.kind if header_file is not None else None,
        )
        refused = parameter_refusal(parameter_spec(template.components), supplied)
        if refused is not None:
            raise refused
        header_rules = await self._validated_header_rules(
            header_media_mode, header_media_rules, default=header_file
        )
        return _Composition(
            parameters=supplied,
            body_sources=body_sources,
            header_sources=header_sources,
            header_mode=header_media_mode,
            header_rules=header_rules,
        )

    async def _validated_header_rules(
        self,
        mode: str,
        rules: list[dict[str, Any]] | None,
        *,
        default: CampaignHeaderMedia | None,
    ) -> list[dict[str, Any]] | None:
        """Per-recipient header rules, checked (HMR-01); None for one file for everybody.

        Every file is this workspace's (another's is not found), stored, and of
        the default file's kind - which composition already matched to the
        template's header. At most `CAMPAIGN_HEADER_MEDIA_MAX_FILES` distinct
        files, the default included.
        """
        if mode != HeaderMediaMode.PER_RECIPIENT.value:
            if rules:
                raise ValidationError(
                    "Header rules need header_media_mode per_recipient.",
                    error_code=HEADER_RULES_NEED_MODE_CODE,
                )
            return None
        if default is None:
            raise ValidationError(
                "Per-recipient header files need a default file (header_media_id) for "
                "everybody no rule matches.",
                error_code=HEADER_MEDIA_DEFAULT_REQUIRED_CODE,
            )
        checked: list[dict[str, Any]] = []
        files = {default.id}
        for rule in rules or []:
            when = rule.get("when") or {}
            source = ParameterSource(str(when.get("field")))
            if source is ParameterSource.CONSTANT:
                raise ValidationError("A header rule names a person's field, not a constant.")
            key = when.get("key")
            if source is ParameterSource.LEAD_CUSTOM_FIELD and not key:
                raise ValidationError("A custom field rule names the field's key.")
            asset = await require_header_file(
                self._session, uuid.UUID(str(rule["header_media_id"])), tenant_id=self._tenant_id
            )
            if not asset.is_stored or asset.deleted_at is not None:
                raise ValidationError(
                    "This header file is not stored. Upload it again.",
                    error_code=HEADER_MEDIA_NOT_STORED_CODE,
                )
            if asset.kind != default.kind:
                raise ValidationError(
                    "Every header file of a campaign is the kind its template's header takes.",
                    error_code=HEADER_MEDIA_KIND_MISMATCH_CODE,
                )
            files.add(asset.id)
            checked.append(
                {
                    "when": {
                        "field": source.value,
                        "key": key if source is ParameterSource.LEAD_CUSTOM_FIELD else None,
                        "equals": one_line(when.get("equals")),
                    },
                    "header_media_id": str(asset.id),
                }
            )
        if len(files) > self._header_max_files:
            raise ValidationError(
                f"A campaign may send at most {self._header_max_files} different header files.",
                error_code=HEADER_MEDIA_TOO_MANY_FILES_CODE,
                details={"max_files": self._header_max_files},
            )
        return checked

    async def _validated_mappings(
        self, mappings: list[Mapping] | None, constants: list[str] | None, part: str
    ) -> tuple[Mapping, ...] | None:
        """A part's mappings, checked (PER-01, PER-03); None when it has constants only."""
        if mappings is None:
            return None
        if constants:
            raise ValidationError(
                f"Give the {part}'s values either as constants or as mappings, not both.",
                error_code=PARAMETERS_CONFLICT_CODE,
            )
        checked: list[Mapping] = []
        for mapping in mappings:
            if mapping.source is ParameterSource.CONSTANT:
                if mapping.value is None:
                    raise ValidationError(
                        "A constant needs its value.", error_code=PARAMETER_VALUE_REQUIRED_CODE
                    )
                checked.append(Mapping(source=mapping.source, value=mapping.value))
                continue
            fallback = one_line(mapping.fallback)
            if not fallback:
                raise ValidationError(
                    "A value taken from the contact or the lead needs a fallback for people "
                    "without it.",
                    error_code=PARAMETER_FALLBACK_REQUIRED_CODE,
                )
            if len(fallback) > self._parameter_max_chars:
                raise ValidationError(
                    f"A fallback is at most {self._parameter_max_chars} characters.",
                    error_code=PARAMETER_FALLBACK_TOO_LONG_CODE,
                )
            key = None
            if mapping.source is ParameterSource.LEAD_CUSTOM_FIELD:
                key = (mapping.key or "").strip()
                if not key or not await self._custom_field_exists(key):
                    raise ValidationError(
                        "No lead in this workspace has that custom field.",
                        error_code=PARAMETER_KEY_UNKNOWN_CODE,
                    )
            checked.append(Mapping(source=mapping.source, key=key, fallback=fallback))
        return tuple(checked)

    async def _custom_field_exists(self, key: str) -> bool:
        found = await self._session.scalar(
            select(Lead.id)
            .where(Lead.tenant_id == self._tenant_id, Lead.custom_fields.has_key(key))
            .limit(1)
        )
        return found is not None

    async def _created_with(self, key: str, request_hash: str | None) -> Campaign | None:
        """The draft this create key already made in the last day, if any (PG-08)."""
        found = await self._campaigns.created_with_key(
            key, since=datetime.now(UTC) - CREATE_KEY_LIFETIME
        )
        if found is None:
            return None
        row, campaign = found
        if row.request_hash != (request_hash or ""):
            raise ConflictError(
                "That idempotency key was already used for a different campaign.",
                error_code=IDEMPOTENCY_KEY_REUSED_CODE,
            )
        return campaign

    def _inputs(self, campaign: Campaign) -> dict[str, Any]:
        """A draft's composition as `_composition` takes it: constants or mappings."""
        stored = campaign.template_parameters or {}
        body_sources = stored.get("body_sources")
        header_sources = stored.get("header_sources")
        return {
            "account_id": campaign.account_id,
            "template_id": campaign.template_id,
            "variables": None if body_sources is not None else campaign.variables,
            "header_variables": (
                None
                if header_sources is not None
                else [str(value) for value in stored.get("header") or []] or None
            ),
            "button_parameters": {
                int(entry["index"]): str(entry["value"])
                for entry in stored.get("buttons") or []
                if isinstance(entry, dict) and "index" in entry and "value" in entry
            },
            "header_media_id": campaign.header_media_id,
            "header_media_mode": campaign.header_media_mode,
            "header_media_rules": campaign.header_media_rules,
            "body_mappings": (
                [Mapping.from_dict(entry) for entry in body_sources]
                if body_sources is not None
                else None
            ),
            "header_mappings": (
                [Mapping.from_dict(entry) for entry in header_sources]
                if header_sources is not None
                else None
            ),
        }

    async def update_draft(
        self,
        campaign_id: uuid.UUID,
        *,
        version: int | None,
        changes: dict[str, Any],
        actor: User | None = None,
    ) -> tuple[Campaign, bool]:
        """Edit a draft (PG-03); returns it and whether its written list was cleared.

        Drafts only, under the row lock, from the version the editor read:
        another edit in between is refused 409 `campaign_version_conflict` with
        the current version. Validated by the one validator `create` uses. A
        change to the number, the template, the values or the header file
        clears the written list - its people's values were resolved for the
        old composition - and keeps its rules; the page writes it again.
        Audited with the names of the changed fields, never their values.
        """
        unknown = set(changes) - DRAFT_FIELDS
        if unknown:  # pragma: no cover - the request schema admits nothing else
            raise ValidationError(f"Not editable: {', '.join(sorted(unknown))}.")
        campaign = await self._campaigns.lock_by_id(campaign_id)
        if campaign.status is not CampaignStatus.DRAFT:
            raise ConflictError(
                "Only a draft can be edited.", error_code=CAMPAIGN_NOT_EDITABLE_CODE
            )
        if version is None:
            raise ValidationError(
                "Say which version you edited: If-Match or `version`.",
                error_code=CAMPAIGN_VERSION_REQUIRED_CODE,
            )
        if version != campaign.version:
            raise ConflictError(
                "Somebody changed this draft since you opened it. Reload it and edit again.",
                error_code=CAMPAIGN_VERSION_CONFLICT_CODE,
                details={"version": campaign.version},
            )

        changed: set[str] = set()
        cleared = False
        if set(changes) & COMPOSITION_FIELDS:
            inputs = self._inputs(campaign)
            # Constants and mappings replace each other: giving one drops the other.
            for constants, mappings in (
                ("variables", "body_mappings"),
                ("header_variables", "header_mappings"),
            ):
                if constants in changes and mappings not in changes:
                    inputs[mappings] = None
                if mappings in changes and constants not in changes:
                    inputs[constants] = None
            for field in COMPOSITION_FIELDS & set(changes):
                inputs[field] = changes[field]
            inputs["button_parameters"] = dict(inputs["button_parameters"] or {})
            composition = await self._composition(**inputs)
            stored = composition.stored()
            body = list(composition.parameters.body) or None
            before = {
                "account_id": campaign.account_id,
                "template_id": campaign.template_id,
                "variables": campaign.variables,
                "template_parameters": campaign.template_parameters,
                "header_media_id": campaign.header_media_id,
                "header_media_mode": campaign.header_media_mode,
                "header_media_rules": campaign.header_media_rules,
            }
            after = {
                "account_id": inputs["account_id"],
                "template_id": inputs["template_id"],
                "variables": body,
                "template_parameters": stored,
                "header_media_id": inputs["header_media_id"],
                "header_media_mode": composition.header_mode,
                "header_media_rules": composition.header_rules,
            }
            changed |= {field for field in before if before[field] != after[field]}
            if changed:
                campaign.account_id = inputs["account_id"]
                campaign.template_id = inputs["template_id"]
                campaign.template_parameters = stored
                campaign.variables = body
                campaign.header_media_id = inputs["header_media_id"]
                campaign.header_media_mode = composition.header_mode
                campaign.header_media_rules = composition.header_rules
                if await self._recipients.delete_all(campaign.id) or campaign.audience_size:
                    cleared = True
                campaign.audience_size = 0
        if "name" in changes:
            name = _validated_name(changes["name"])
            if name != campaign.name:
                campaign.name = name
                changed.add("name")
        if "description" in changes and changes["description"] != campaign.description:
            campaign.description = changes["description"]
            changed.add("description")
        if "messages_per_minute" in changes:
            rate = _validated_rate(changes["messages_per_minute"])
            if rate != campaign.messages_per_minute:
                campaign.messages_per_minute = rate
                changed.add("messages_per_minute")
        if not changed:
            return campaign, False

        campaign.version += 1
        await self._session.flush()
        # `updated_at` is the database's: read back, so the response can show it.
        await self._session.refresh(campaign, ["updated_at"])
        self._audit.record(
            AuditAction.CAMPAIGN_UPDATED,
            actor=actor,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
            meta={"fields": sorted(changed), "audience_cleared": cleared},
        )
        logger.info(
            "campaign.updated",
            extra={"campaign_id": str(campaign.id), "fields": sorted(changed)},
        )
        return campaign, cleared

    async def delete_draft(self, campaign_id: uuid.UUID, *, actor: User | None = None) -> None:
        """Delete a draft and its never-sent list (PG-04).

        A scheduled campaign is cancelled first; anything else is refused 409
        `campaign_not_deletable`. A campaign anybody was ever sent to is never
        deletable, whatever its status says. Its header file stays: another
        campaign may use it, and retention decides when it goes. The audit
        entry keeps the id and the name.
        """
        campaign = await self._campaigns.lock_by_id(campaign_id)
        if campaign.status is not CampaignStatus.DRAFT or await self._recipients.ever_sent(
            campaign.id
        ):
            raise ConflictError(
                "Only a draft nobody was sent can be deleted. Cancel a scheduled campaign first.",
                error_code=CAMPAIGN_NOT_DELETABLE_CODE,
            )
        removed = await self._recipients.delete_all(campaign.id)
        self._audit.record(
            AuditAction.CAMPAIGN_DELETED,
            actor=actor,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
            meta={"name": campaign.name, "recipients": removed},
        )
        await self._session.delete(campaign)
        await self._session.flush()
        logger.info("campaign.deleted", extra={"campaign_id": str(campaign_id)})

    async def duplicate(self, campaign_id: uuid.UUID, *, actor: User | None = None) -> Campaign:
        """A new draft composed like this campaign (PG-02).

        Copies the name (" (copy)"), description, number, template, values and
        their mappings, header file, rate and the audience's rules - never the
        written list, the schedule, results, stop reasons, Meta's media id,
        the lease or counters. Validated like a create: a template withdrawn or
        a number disabled since is refused with create's codes.
        """
        source = await self._campaigns.require_by_id(campaign_id)
        inputs = self._inputs(source)
        composition = await self._composition(**inputs)
        copy = self._campaigns.create(
            account_id=source.account_id,
            template_id=source.template_id,
            name=_copy_name(source.name),
            description=source.description,
            variables=list(composition.parameters.body) or None,
            messages_per_minute=source.messages_per_minute,
            created_by_id=actor.id if actor is not None else None,
        )
        copy.template_parameters = composition.stored()
        copy.header_media_id = source.header_media_id
        copy.audience = dict(source.audience) if source.audience is not None else None
        copy.audience_segment_id = source.audience_segment_id
        await self._session.flush()
        self._audit.record(
            AuditAction.CAMPAIGN_DUPLICATED,
            actor=actor,
            target_type="campaign",
            target_id=copy.id,
            target_label=copy.name,
            meta={"source_id": str(source.id)},
        )
        logger.info(
            "campaign.duplicated",
            extra={"campaign_id": str(copy.id), "source_id": str(source.id)},
        )
        await record_campaign_event("duplicated")
        return copy


__all__ = [
    "CAMPAIGN_NOT_DELETABLE_CODE",
    "CAMPAIGN_NOT_EDITABLE_CODE",
    "CAMPAIGN_VERSION_CONFLICT_CODE",
    "CAMPAIGN_VERSION_REQUIRED_CODE",
    "COMPOSITION_FIELDS",
    "CREATE_KEY_LIFETIME",
    "DEFAULT_HEADER_MEDIA_MAX_FILES",
    "DRAFT_FIELDS",
    "HEADER_MEDIA_DEFAULT_REQUIRED_CODE",
    "HEADER_MEDIA_KIND_MISMATCH_CODE",
    "HEADER_MEDIA_TOO_MANY_FILES_CODE",
    "HEADER_RULES_NEED_MODE_CODE",
    "IDEMPOTENCY_KEY_REUSED_CODE",
    "PARAMETERS_CONFLICT_CODE",
    "PARAMETER_FALLBACK_REQUIRED_CODE",
    "PARAMETER_FALLBACK_TOO_LONG_CODE",
    "PARAMETER_KEY_UNKNOWN_CODE",
    "PARAMETER_SOURCE_NOT_ALLOWED_CODE",
    "PARAMETER_VALUE_REQUIRED_CODE",
    "TEMPLATE_CATEGORY_CODE",
    "CampaignComposition",
]
