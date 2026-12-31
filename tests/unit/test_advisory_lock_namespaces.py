"""Advisory-lock namespaces are declared once and never shared (DB-016).

Password resets and platform-owner changes both used namespace `0x57415302`,
and both declarations said they were distinct. A user whose id's low bits
matched the owner key serialised resets behind owner changes for no reason.
"""

from __future__ import annotations

import ast

from app.modules.identity.services import password_reset_service
from app.modules.identity.services import platform_authority as hierarchy
from app.modules.workspaces.services import workspace_service
from app.shared.database import advisory_locks
from tests.app_modules import app_modules

# The application's namespaces all start 0x5741_53.. ("WAS").
NAMESPACE_RANGE = range(0x5741_5300, 0x5741_5400)


def _namespaces_written_in(source: str) -> list[int]:
    """Namespace-shaped integers in a module's code, however they are spelled."""
    return [
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, int)
        and node.value in NAMESPACE_RANGE
    ]


def test_every_namespace_is_distinct() -> None:
    values = list(advisory_locks.NAMESPACES.values())
    assert len(values) == len(set(values)), advisory_locks.NAMESPACES


def test_the_services_use_the_registry() -> None:
    assert hierarchy._PLATFORM_LOCK_NAMESPACE == advisory_locks.PLATFORM_OWNERS
    assert (
        password_reset_service._RESET_REQUEST_LOCK_NAMESPACE
        == advisory_locks.PASSWORD_RESET_REQUEST
    )
    assert workspace_service._WORKSPACE_CREATION_LOCK_NAMESPACE == advisory_locks.WORKSPACE_CREATION


def test_no_namespace_is_declared_outside_the_registry() -> None:
    """Asked of the modules the package holds, wherever their files are."""
    written = {
        name: found
        for name, source in app_modules().items()
        if (found := _namespaces_written_in(source))
    }
    # The registry is found first: a scan that cannot see it proves nothing.
    assert sorted(written.pop(advisory_locks.__name__)) == sorted(
        advisory_locks.NAMESPACES.values()
    )
    assert written == {}
