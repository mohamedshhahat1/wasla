"""What a route asks for: reading a customer's mood and what it triggers."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep
from app.workflows.agent_turn.escalation import SentimentService


def get_sentiment_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> SentimentService:
    """Workspace-scoped, and deliberately without an analyzer.

    Nothing reachable over the API classifies anything. Assessment happens in
    the worker, before an agent replies; what a request needs from this service
    is the one operation a person performs - giving a priority back.
    """
    return SentimentService(session=session, tenant_id=workspace.tenant.id)


SentimentServiceDep = Annotated[SentimentService, Depends(get_sentiment_service)]
