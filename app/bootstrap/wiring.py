"""Fills every port: the only file that knows both sides of one.

`install()` runs once at the start of each process that reaches a module with
ports - the API, the workers, the operator commands - and the test suite. A port
left empty stops the process there, rather than at the first request to need it.
"""

from __future__ import annotations

from app.shared.ports import Port, PortNotFilledError


def install() -> None:
    """Give every declared port its implementation, and refuse to go on without one."""
    empty = [port.name for port in Port.declared if not port.is_filled]
    if empty:
        raise PortNotFilledError(f"No implementation for: {', '.join(sorted(empty))}.")


__all__ = ["install"]
