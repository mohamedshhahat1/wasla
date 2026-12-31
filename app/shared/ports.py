"""A question a lower module asks, answered by a module above it.

The order of the modules lets an import point down only. When the lower side
needs something the upper side owns - how many agents a workspace has, or that
its waiting campaigns be released - it declares a `Port` in its own `ports.py`,
the owner implements it, and `app.bootstrap.wiring` joins the two once per
process.

A call through a port is an ordinary call: the caller's session and
transaction, and an exception reaches the caller. It is not an event.
"""

from __future__ import annotations

from typing import Any, ClassVar


class PortNotFilledError(RuntimeError):
    """A process started, or a port was used, without its implementation."""


class Port[T]:
    """One named place for one implementation of type `T`."""

    declared: ClassVar[list[Port[Any]]] = []

    def __init__(self, name: str) -> None:
        self.name = name
        self._implementation: T | None = None
        Port.declared.append(self)

    @property
    def is_filled(self) -> bool:
        return self._implementation is not None

    def fill(self, implementation: T) -> None:
        """Set the implementation. A second, different one is a wiring mistake."""
        if self._implementation is not None and self._implementation is not implementation:
            raise RuntimeError(f"The port {self.name} is already filled.")
        self._implementation = implementation

    def __call__(self) -> T:
        if self._implementation is None:
            raise PortNotFilledError(
                f"{self.name} has no implementation: this process never called "
                "app.bootstrap.wiring.install()."
            )
        return self._implementation


__all__ = ["Port", "PortNotFilledError"]
