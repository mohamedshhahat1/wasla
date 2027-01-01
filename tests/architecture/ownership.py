"""Who owns a file or a symbol, before and after it moves.

A file already under `app/modules`, `app/workflows` or `app/shared` is owned by
its path. Everything else is looked up in `ownership.json`, and a file that is in
neither place is an error rather than a guess: an unowned file is one no rule
would apply to.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

MAP_PATH: Final = Path(__file__).with_name("ownership.json")

#: Section 7.1, lowest first. A module may only look down this list.
MODULES: Final = (
    "analytics",
    "audit",
    "usage",
    "notifications",
    "identity",
    "workspaces",
    "rag",
    "billing",
    "channels",
    "media",
    "contacts",
    "conversations",
    "knowledge",
    "agents",
    "leads",
    "follow_ups",
    "campaigns",
    "realtime",
    "reporting",
    "platform",
)

SHARED: Final = "shared"
BOOTSTRAP: Final = "bootstrap"
OPERATIONS: Final = "operations"
ENTRY: Final = "entry"
WORKFLOW_PREFIX: Final = "workflows/"

#: R4's outer ring: it imports any module's interface and nothing inside does.
OUTER_LAYERS: Final = frozenset({"api", "schema", "dependencies"})

_FOLDER_LAYERS: Final = {
    "admin": "admin",
    "api": "api",
    "dependencies": "dependencies",
    "header_references": "repository",
    "models": "model",
    "rate_limits": "dependencies",  # A limit a route declares, like any other.
    "repositories": "repository",
    "repository": "repository",
    "rules": "rule",
    "schemas": "schema",
    "worker": "worker",
    "workers": "worker",
}


class UnownedFileError(LookupError):
    """A source file nobody owns."""


@dataclass(frozen=True)
class Owner:
    """One of the 20 modules, a workflow, `shared`, or the layer that runs them."""

    name: str
    layer: str

    @property
    def is_module(self) -> bool:
        return self.name in MODULES

    @property
    def is_workflow(self) -> bool:
        return self.name.startswith(WORKFLOW_PREFIX)

    @property
    def is_entry(self) -> bool:
        """What may import anything: section 7.1's top line."""
        return self.name in (ENTRY, BOOTSTRAP, OPERATIONS)

    @property
    def is_outer(self) -> bool:
        return self.layer in OUTER_LAYERS and self.name != SHARED

    @property
    def is_inner(self) -> bool:
        """Code inside a module or a workflow, which the rules bind."""
        return (self.is_module or self.is_workflow) and not self.is_outer


def owner_of_target(target: str, layer: str | None = None) -> Owner:
    """The owner a final location says, e.g. `modules/billing/rules/calendar`."""
    parts = target.split("/")
    if parts in (["modules", "__init__"], ["workflows", "__init__"]):
        return Owner(ENTRY, layer or ENTRY)  # the folder itself, which none of them owns
    if parts[0] == "modules" and len(parts) > 1:
        name, inside = parts[1], parts[2:]
    elif parts[0] == "workflows" and len(parts) > 1:
        name, inside = f"{WORKFLOW_PREFIX}{parts[1]}", parts[2:]
    elif parts[0] in (SHARED, BOOTSTRAP, OPERATIONS):
        name, inside = parts[0], parts[1:]
    else:
        return Owner(ENTRY, layer or ENTRY)
    if layer is None:
        found = [_FOLDER_LAYERS[part] for part in inside if part in _FOLDER_LAYERS]
        if not found and inside and re.search(r"(^|_)worker$", inside[-1]):
            found = ["worker"]
        outer = [name for name in found if name in OUTER_LAYERS]  # `admin/api` is an API.
        found = outer or found
        layer = found[0] if found else (SHARED if name == SHARED else "service")
    return Owner(name, layer)


@dataclass(frozen=True)
class Ownership:
    files: Mapping[str, Owner]
    #: file -> symbol (`name` or `Class.method`) -> owner, where it differs.
    symbols: Mapping[str, Mapping[str, Owner]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path = MAP_PATH) -> Ownership:
        document = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            files={
                name: owner_of_target(entry["target"], entry["layer"])
                for name, entry in document["files"].items()
            },
            symbols={
                name: {
                    symbol: owner_of_target(target)
                    for target, moved in targets.items()
                    for symbol in moved
                }
                for name, targets in document["symbols"].items()
            },
        )

    def of_file(self, path: str) -> Owner:
        if path in self.files:
            return self.files[path]
        parts = path.removeprefix("app/").removesuffix(".py").split("/")
        if parts[0] in ("modules", "workflows", SHARED, BOOTSTRAP, OPERATIONS) and len(parts) > 1:
            return owner_of_target("/".join(parts))
        raise UnownedFileError(
            f"{path} has no owner. Put new code under app/modules/<module>/, or give it "
            f"an owner in {MAP_PATH.name} (architecture-audit/11, appendix A)."
        )

    def of_symbol(self, path: str, symbol: str) -> Owner:
        moved = self.symbols.get(path, {})
        return moved.get(symbol) or moved.get(symbol.split(".")[0]) or self.of_file(path)
