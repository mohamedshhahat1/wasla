"""Agent configuration.

Separate from the orchestrator on purpose: this decides what an agent is, the
orchestrator decides what it says. Mixing them would mean a configuration
screen and a customer reply shared a code path.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from enum import Enum, auto
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents import ports
from app.modules.agents.models.agent import (
    DEFAULT_ESCALATION_SENTIMENT,
    DEFAULT_MEMORY_MESSAGE_LIMIT,
    DEFAULT_MEMORY_TOKEN_BUDGET,
    DEFAULT_TEMPERATURE,
    Agent,
    AgentStatus,
    AgentTool,
)
from app.modules.agents.repositories.agent_repository import (
    AgentRepository,
    AgentToolRepository,
    knowledge_unreachable,
)
from app.modules.agents.tool_catalogue import ToolRegistry
from app.modules.agents.tool_names import SEARCH_KNOWLEDGE_TOOL
from app.modules.audit.models import AuditAction
from app.modules.audit.recorder import AuditTrail
from app.modules.conversations.models.mood import SentimentLabel
from app.modules.identity.models.user import User
from app.modules.knowledge.access import find_knowledge_base
from app.modules.rag.retrieval.policy import KNOWLEDGE_SCOPE_KEY
from app.shared.config.settings import Settings
from app.shared.exceptions import ConflictError, NotFoundError, ValidationError
from app.shared.observability.logging import get_logger
from app.shared.openai.types import ToolSpec

logger = get_logger(__name__)


class _Unset(Enum):
    """A sentinel that mypy can narrow, unlike a bare object().

    Needed for `escalation_sentiment` alone: null is a real setting there - it
    is how a workspace switches automatic handoff off - so "not sent" and "sent
    as null" have to be told apart. Every other updatable field treats None as
    "leave it alone".
    """

    TOKEN = auto()


UNSET: Final = _Unset.TOKEN


def _refuse_unsupported_config(config: dict[str, Any] | None) -> None:
    """Refuse per-grant settings this build does not act on (TOOL-14).

    `agent_tools.config` was stored, documented as carrying per-grant policy
    ("such as which lead statuses a tool may write") and **read by nothing**. An
    administrator could set it through the API, watch it come back on the next
    read, and believe they had constrained a tool. Nothing was constrained.

    The column stays, because it is the right shape for the first tool that
    needs a knob and dropping it would be migration churn for nothing. What goes
    is the pretence: until a tool reads it, a non-empty value is refused at the
    boundary rather than accepted and ignored. An empty object is allowed, so a
    client that always sends the field is not broken by this.
    """
    if config:
        raise ValidationError(
            "Per-grant tool settings are reserved and not applied by this "
            "release. Remove `config`, or leave it empty."
        )


def _model_refusal(model: str, allowed: Sequence[str]) -> str:
    """What a caller is told when they name a model this deployment will not run.

    The permitted list is named in the message. It is configuration a workspace
    administrator is entitled to know, it contains no secret, and the
    alternative - "that model is not allowed" with no list - produces a support
    ticket for every attempt.
    """
    offered = ", ".join(sorted(allowed))
    return f"The model {model} is not available on this deployment. Choose one of: {offered}."


class AgentService:
    """Configures the agents of one workspace."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        settings: Settings,
        tenant_id: uuid.UUID,
        registry: ToolRegistry | None = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._tenant_id = tenant_id
        self._agents = AgentRepository(session, tenant_id=tenant_id)
        self._grants = AgentToolRepository(session, tenant_id=tenant_id)
        self._registry = registry if registry is not None else ports.default_tools()()

    async def list_agents(self, *, limit: int = 50) -> list[Agent]:
        return await self._agents.list_all(limit=limit)

    async def get(self, agent_id: uuid.UUID) -> Agent:
        return await self._agents.require_by_id(agent_id)

    @property
    def default_model(self) -> str:
        """The model an agent naming none is given."""
        return self._settings.openai_model

    @property
    def output_token_ceiling(self) -> int:
        """The most output tokens an agent may ask for, and what it gets by default."""
        return self._settings.openai_max_output_tokens

    @property
    def default_knowledge_grant(self) -> bool:
        """Whether a new agent is given `search_knowledge` on creation."""
        return self._settings.agent_default_knowledge_grant

    def permitted_models(self) -> tuple[str, ...] | None:
        """Every model this deployment will run, default first; `None` when unrestricted.

        The configured default is always in the set. It is what an agent naming
        no model is given, so a list that omitted it would make the ordinary
        agent unbuildable - a misconfiguration that would surface as "cannot
        create any agent" long after the list was written.

        One resolver for the refusal in `_checked_model` and for the options a
        screen offers (FEB-37), so the two can never disagree.
        """
        configured = tuple(self._settings.openai_allowed_models)
        if not configured:
            return None
        default = self.default_model
        return (default, *dict.fromkeys(model for model in configured if model != default))

    def _permitted_models(self) -> tuple[str, ...]:
        return self.permitted_models() or ()

    def _checked_model(self, model: str | None) -> str:
        """Resolve the model to use, refusing one this deployment will not run (ADR-053).

        Enforced in the service rather than in the schema because the schema
        cannot see configuration, and enforced on the way *in* rather than at
        the provider because a rejected model must be a 422 the administrator
        can act on, not a failed inference a customer waits for.

        An empty allowlist means no restriction, which is the right default for
        a development deployment and is why `.env.example` sets an explicit list
        for anything that pays a provider bill.
        """
        resolved = (model or self._settings.openai_model).strip()
        permitted = self._permitted_models()
        if permitted and resolved not in permitted:
            logger.warning(
                "agent.model_refused",
                extra={"event": "agent.model_refused", "model": resolved},
            )
            raise ValidationError(
                _model_refusal(resolved, permitted), error_code="agent_model_not_permitted"
            )
        return resolved

    def _checked_output_tokens(self, requested: int | None) -> int:
        """The per-call output ceiling, defaulted and bounded by configuration.

        `None` used to mean "whatever the provider decides", which is an
        unbounded per-call spend nobody chose. It now means "this deployment's
        configured ceiling", and a value above that ceiling is refused rather
        than silently clamped: an administrator who asked for 8,000 tokens and
        got 2,048 would believe something false about what they configured.
        """
        ceiling = self.output_token_ceiling
        if requested is None:
            return ceiling
        if requested > ceiling:
            raise ValidationError(
                f"max_output_tokens may not exceed {ceiling} on this deployment.",
                error_code="agent_output_tokens_exceed_ceiling",
            )
        return requested

    async def create(
        self,
        *,
        name: str,
        system_prompt: str,
        description: str | None = None,
        model: str | None = None,
        temperature: float = DEFAULT_TEMPERATURE,
        max_output_tokens: int | None = None,
        memory_message_limit: int = DEFAULT_MEMORY_MESSAGE_LIMIT,
        memory_token_budget: int = DEFAULT_MEMORY_TOKEN_BUDGET,
        escalation_sentiment: SentimentLabel | None = DEFAULT_ESCALATION_SENTIMENT,
        actor: User | None = None,
    ) -> Agent:
        """Create an agent as a draft.

        Drafts rather than active: an agent that answered customers the moment
        it was created would go live before anyone had read its prompt.

        Granted `search_knowledge` unless the deployment says otherwise (RQ-11):
        the one read-only tool, so an agent made active can read the documents
        its workspace uploaded. The grant is audited like any other.
        """
        agent = await self._agents.create(
            name=name.strip(),
            model=self._checked_model(model),
            system_prompt=system_prompt,
            description=description,
            status=AgentStatus.DRAFT,
            temperature=temperature,
            max_output_tokens=self._checked_output_tokens(max_output_tokens),
            memory_message_limit=memory_message_limit,
            memory_token_budget=memory_token_budget,
            escalation_sentiment=escalation_sentiment,
        )
        # Flushed so the caller can read the generated id.
        await self._session.flush()
        logger.info("agent.created", extra={"agent_id": str(agent.id)})
        if self.default_knowledge_grant and self._registry.knows(SEARCH_KNOWLEDGE_TOOL):
            await self.grant_tool(agent.id, name=SEARCH_KNOWLEDGE_TOOL, actor=actor)
        return agent

    async def knowledge_unreachable(self) -> bool:
        """Ready documents and no answering agent able to search them (RQ-11, RC-7)."""
        return await knowledge_unreachable(self._session, tenant_id=self._tenant_id)

    async def update(
        self,
        agent_id: uuid.UUID,
        *,
        name: str | None = None,
        system_prompt: str | None = None,
        description: str | None = None,
        model: str | None = None,
        status: AgentStatus | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
        memory_message_limit: int | None = None,
        memory_token_budget: int | None = None,
        escalation_sentiment: SentimentLabel | None | _Unset = UNSET,
    ) -> Agent:
        """Apply changes. Anything left as None is unchanged.

        `escalation_sentiment` is the exception: null is a value there, so it
        is left alone only when nothing was sent at all.
        """
        agent = await self._agents.require_by_id(agent_id)

        if name is not None:
            await self._rename(agent, name.strip())
        if system_prompt is not None:
            agent.system_prompt = system_prompt
        if description is not None:
            agent.description = description
        if model is not None:
            agent.model = self._checked_model(model)
        if status is not None:
            agent.status = status
        if temperature is not None:
            agent.temperature = temperature
        if max_output_tokens is not None:
            agent.max_output_tokens = self._checked_output_tokens(max_output_tokens)
        if memory_message_limit is not None:
            agent.memory_message_limit = memory_message_limit
        if memory_token_budget is not None:
            agent.memory_token_budget = memory_token_budget
        if not isinstance(escalation_sentiment, _Unset):
            agent.escalation_sentiment = escalation_sentiment

        logger.info("agent.updated", extra={"agent_id": str(agent.id)})
        return agent

    async def _rename(self, agent: Agent, name: str) -> None:
        """Rename, refusing a name already used in this workspace.

        Checked rather than left to the unique constraint so the caller gets a
        sentence instead of a driver error.
        """
        if name == agent.name:
            return
        if await self._agents.get_by_name(name) is not None:
            raise ConflictError(
                "An agent with that name already exists.", error_code="agent_name_exists"
            )
        agent.name = name

    async def make_default(self, agent_id: uuid.UUID) -> Agent:
        """Promote one agent to the workspace default.

        Its own operation rather than a field on update, because it is not a
        property of one agent: it demotes another. A draft is refused, since a
        workspace showing a configured default that cannot answer is worse than
        one showing no default at all.
        """
        agent = await self._agents.require_by_id(agent_id)
        if agent.status is not AgentStatus.ACTIVE:
            raise ValidationError(
                "Activate this agent before making it the default.",
                error_code="agent_not_active",
            )

        await self._agents.clear_defaults()
        agent.is_default = True
        logger.info("agent.default_changed", extra={"agent_id": str(agent.id)})
        return agent

    def available_tools(self) -> list[ToolSpec]:
        """Every tool this build can run, for a configuration screen."""
        return self._registry.specs(self._registry.names())

    async def list_tools(self, agent_id: uuid.UUID) -> list[AgentTool]:
        """Every grant, including disabled ones.

        require_by_id first, so an agent from another workspace answers not
        found rather than an empty list.
        """
        await self._agents.require_by_id(agent_id)
        return await self._grants.list_for_agent(agent_id=agent_id, enabled_only=False)

    async def grant_tool(
        self,
        agent_id: uuid.UUID,
        *,
        name: str,
        enabled: bool = True,
        config: dict[str, Any] | None = None,
        actor: User | None = None,
    ) -> AgentTool:
        """Grant a tool, refusing a name this build cannot run.

        Validated when granted rather than when read: a typo should fail at the
        moment it is made, while a grant for a tool a later release removed must
        still be readable instead of breaking the screen.

        Audited, because this is the decision that sets what a model may do
        (TOOL-13). A grant written with `enabled=False` is a withdrawal and is
        recorded as one: the row on the table is what matters, not which
        endpoint reached it.
        """
        agent = await self._agents.require_by_id(agent_id)
        if not self._registry.knows(name):
            raise ValidationError(f"There is no tool named {name}.")
        if name == SEARCH_KNOWLEDGE_TOOL and config:
            config = await self._knowledge_scope_config(config)
        else:
            _refuse_unsupported_config(config)

        grant = await self._grants.upsert(
            agent_id=agent.id,
            name=name,
            enabled=enabled,
            config=config,
        )
        await self._session.flush()
        self._record_capability_change(grant, actor=actor, enabled=enabled)
        logger.info(
            "agent.tool_granted",
            extra={"agent_id": str(agent.id), "tool": name, "enabled": enabled},
        )
        return grant

    async def _knowledge_scope_config(self, config: dict[str, Any]) -> dict[str, Any]:
        """Validate a `search_knowledge` scope against this workspace (RQ-18).

        Every id must be a knowledge base of *this* workspace: a scope can never
        point an agent at another workspace's documents, and an id that is not
        found here is refused with the same words whether it exists elsewhere or
        not (G3). An empty list is refused rather than accepted as "read
        nothing", which would make the agent answer "no information" to every
        question while looking configured.
        """
        unexpected = sorted(set(config) - {KNOWLEDGE_SCOPE_KEY})
        if unexpected:
            raise ValidationError(
                "The only setting search_knowledge accepts is knowledge_base_ids.",
                details={"unexpected": unexpected},
            )
        raw = config.get(KNOWLEDGE_SCOPE_KEY)
        if not isinstance(raw, list) or not raw:
            raise ValidationError(
                "knowledge_base_ids must list at least one knowledge base, or leave "
                "config out to search every knowledge base of the workspace."
            )
        try:
            ids = list(dict.fromkeys(uuid.UUID(str(value)) for value in raw))
        except ValueError:
            raise ValidationError("knowledge_base_ids must be knowledge base ids.") from None
        for knowledge_base_id in ids:
            if (
                await find_knowledge_base(
                    self._session, knowledge_base_id, tenant_id=self._tenant_id
                )
                is None
            ):
                raise ValidationError(
                    "knowledge_base_ids names a knowledge base this workspace does not have.",
                    details={"knowledge_base_id": str(knowledge_base_id)},
                    error_code="knowledge_scope_invalid",
                )
        return {KNOWLEDGE_SCOPE_KEY: [str(value) for value in ids]}

    async def revoke_tool(
        self,
        agent_id: uuid.UUID,
        *,
        name: str,
        actor: User | None = None,
    ) -> AgentTool:
        """Withdraw a tool by disabling the grant.

        Disabled rather than deleted, so re-enabling it later does not silently
        discard the configuration stored with it.
        """
        agent = await self._agents.require_by_id(agent_id)
        grant = await self._grants.get(agent_id=agent.id, name=name)
        if grant is None:
            raise NotFoundError("This agent does not have that tool.")

        revoked = await self._grants.set_enabled(grant, enabled=False)
        self._record_capability_change(revoked, actor=actor, enabled=False)
        logger.info("agent.tool_revoked", extra={"agent_id": str(agent.id), "tool": name})
        return revoked

    def _record_capability_change(
        self,
        grant: AgentTool,
        *,
        actor: User | None,
        enabled: bool,
    ) -> None:
        """One audit row for a change to what an agent may do (TOOL-13).

        The actor is the authenticated administrator who made the change, and
        the metadata is the agent, the tool and the state it was left in -
        never the grant's stored settings, which are a payload rather than a
        decision and would put arbitrary JSON somebody typed into the trail.
        """
        AuditTrail(self._session, tenant_id=self._tenant_id).record(
            AuditAction.AGENT_TOOL_GRANTED if enabled else AuditAction.AGENT_TOOL_REVOKED,
            actor=actor,
            target_type="agent_tool",
            target_id=grant.id,
            target_label=grant.name,
            meta={"agent_id": str(grant.agent_id), "tool": grant.name, "enabled": enabled},
        )
