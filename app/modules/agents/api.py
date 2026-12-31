"""Agent configuration endpoints.

Reading is open to any member of the workspace; changing what customers are told
is not, so every write requires an admin or the owner.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status

from app.modules.agents.dependencies import AgentServiceDep, AgentSlotDep
from app.modules.agents.schemas import (
    AgentCreate,
    AgentOptionsRead,
    AgentRead,
    AgentUpdate,
    OutputTokenOptions,
    ToolGrantRead,
    ToolGrantRequest,
    ToolSpecRead,
    agent_bounds,
)
from app.modules.agents.services.agent_service import UNSET
from app.modules.workspaces.dependencies import TenantAdminDep
from app.shared.http.route import CommittingRoute

router = APIRouter(route_class=CommittingRoute, prefix="/agents", tags=["agents"])


def _read(agent: object, knowledge_unreachable: bool) -> AgentRead:
    view = AgentRead.model_validate(agent)
    return view.model_copy(update={"knowledge_unreachable": knowledge_unreachable})


LimitQuery = Annotated[int, Query(ge=1, le=100)]


@router.get("")
async def list_agents(service: AgentServiceDep, limit: LimitQuery = 50) -> list[AgentRead]:
    agents = await service.list_agents(limit=limit)
    unreachable = await service.knowledge_unreachable()
    return [_read(agent, unreachable) for agent in agents]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_agent(
    payload: AgentCreate,
    service: AgentServiceDep,
    admin: TenantAdminDep,
    # Declared, not called inside the handler: a limit checked in a body is a
    # limit the next handler forgets. Answers 402 when the plan is full.
    slot: AgentSlotDep,
) -> AgentRead:
    agent = await service.create(
        name=payload.name,
        system_prompt=payload.system_prompt,
        description=payload.description,
        model=payload.model,
        temperature=payload.temperature,
        max_output_tokens=payload.max_output_tokens,
        memory_message_limit=payload.memory_message_limit,
        memory_token_budget=payload.memory_token_budget,
        escalation_sentiment=payload.escalation_sentiment,
        actor=admin.user,
    )
    return _read(agent, await service.knowledge_unreachable())


@router.get("/available-tools")
async def list_available_tools(service: AgentServiceDep) -> list[ToolSpecRead]:
    """Tools this build can run, whether or not any agent has them.

    A static path so it can never be mistaken for an agent identifier.
    """
    return [ToolSpecRead.model_validate(spec) for spec in service.available_tools()]


@router.get("/options")
async def read_agent_options(service: AgentServiceDep) -> AgentOptionsRead:
    """What this deployment lets an agent be: models, the output ceiling, the bounds.

    The same for every workspace of the deployment and open to any member, who
    reads the agent page. A static path, declared before `/{agent_id}`.
    """
    models = service.permitted_models()
    return AgentOptionsRead(
        models=list(models) if models is not None else None,
        default_model=service.default_model,
        max_output_tokens=OutputTokenOptions(
            default=service.output_token_ceiling, ceiling=service.output_token_ceiling
        ),
        bounds=agent_bounds(),
        default_knowledge_grant=service.default_knowledge_grant,
    )


@router.get("/{agent_id}")
async def read_agent(agent_id: uuid.UUID, service: AgentServiceDep) -> AgentRead:
    return _read(await service.get(agent_id), await service.knowledge_unreachable())


@router.patch("/{agent_id}")
async def update_agent(
    agent_id: uuid.UUID,
    payload: AgentUpdate,
    service: AgentServiceDep,
    admin: TenantAdminDep,
) -> AgentRead:
    agent = await service.update(
        agent_id,
        name=payload.name,
        system_prompt=payload.system_prompt,
        description=payload.description,
        model=payload.model,
        status=payload.status,
        temperature=payload.temperature,
        max_output_tokens=payload.max_output_tokens,
        memory_message_limit=payload.memory_message_limit,
        memory_token_budget=payload.memory_token_budget,
        # Sent only when the caller actually included it: null is a setting
        # here, not an absence.
        escalation_sentiment=(
            payload.escalation_sentiment if payload.was_sent("escalation_sentiment") else UNSET
        ),
    )
    return _read(agent, await service.knowledge_unreachable())


@router.post("/{agent_id}/default")
async def make_default(
    agent_id: uuid.UUID,
    service: AgentServiceDep,
    admin: TenantAdminDep,
) -> AgentRead:
    """Make this the agent that answers when nothing more specific applies."""
    agent = await service.make_default(agent_id)
    return _read(agent, await service.knowledge_unreachable())


@router.get("/{agent_id}/tools")
async def list_agent_tools(
    agent_id: uuid.UUID,
    service: AgentServiceDep,
) -> list[ToolGrantRead]:
    grants = await service.list_tools(agent_id)
    return [ToolGrantRead.model_validate(grant) for grant in grants]


@router.put("/{agent_id}/tools")
async def grant_tool(
    agent_id: uuid.UUID,
    payload: ToolGrantRequest,
    service: AgentServiceDep,
    admin: TenantAdminDep,
) -> ToolGrantRead:
    """Grant a tool, or change an existing grant. Idempotent, hence PUT."""
    grant = await service.grant_tool(
        agent_id,
        name=payload.name,
        enabled=payload.enabled,
        config=payload.config,
        # Named, because "who gave this agent this capability" is what the
        # audit row exists to answer (TOOL-13).
        actor=admin.user,
    )
    return ToolGrantRead.model_validate(grant)


@router.delete(
    "/{agent_id}/tools/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
    # See the note on the logout route: a 204 must declare no model.
    response_model=None,
)
async def revoke_tool(
    agent_id: uuid.UUID,
    name: str,
    service: AgentServiceDep,
    admin: TenantAdminDep,
) -> None:
    """Withdraw a tool.

    The grant is disabled rather than deleted, so anything configured with it
    survives being turned back on.
    """
    await service.revoke_tool(agent_id, name=name, actor=admin.user)
