"""What a route asks for: opening and closing accounts and workspaces."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.identity.dependencies import AuthServiceDep
from app.modules.identity.sessions.reauth import ReauthProofStore
from app.shared.http.dependencies import RedisDep, SessionDep, SettingsDep
from app.workflows.workspace_lifecycle.account_closure import AccountClosure
from app.workflows.workspace_lifecycle.lifecycle import WorkspaceLifecycle
from app.workflows.workspace_lifecycle.registration import Registration


def get_account_closure(
    settings: SettingsDep,
    session: SessionDep,
    redis: RedisDep,
) -> AccountClosure:
    """Not workspace-scoped: an account is a global identity (ADR-036).

    The proof store is wired here rather than left to the service to build,
    so the one route that closes an account cannot be the one that forgot.
    """
    return AccountClosure(session, settings=settings, reauth=ReauthProofStore(redis))


AccountClosureDep = Annotated[AccountClosure, Depends(get_account_closure)]


def get_registration(
    settings: SettingsDep, session: SessionDep, auth: AuthServiceDep
) -> Registration:
    return Registration(session=session, settings=settings, auth=auth)


RegistrationDep = Annotated[Registration, Depends(get_registration)]


def get_workspace_lifecycle(settings: SettingsDep, session: SessionDep) -> WorkspaceLifecycle:
    """Not workspace-scoped, for `get_workspace_service`'s reasons."""
    return WorkspaceLifecycle(session, settings=settings)


WorkspaceLifecycleDep = Annotated[WorkspaceLifecycle, Depends(get_workspace_lifecycle)]
