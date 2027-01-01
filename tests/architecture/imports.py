"""The rules an import statement is enough to judge: R1-R6, R9, R11 and R13."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

from tests.architecture.ownership import MODULES, SHARED, Owner
from tests.architecture.source import Imported, Project, SourceFile, Violation, dotted

#: Section 7.2: the 85 pairs in use, out of the 190 the order would permit. A
#: new pair is a decision, and this is where it is made visible.
ALLOWED: Final[dict[str, frozenset[str]]] = {
    "analytics": frozenset(),
    "audit": frozenset(),
    "usage": frozenset(),
    "notifications": frozenset(),
    "identity": frozenset({"audit", "notifications"}),
    "workspaces": frozenset({"audit", "notifications", "identity"}),
    "rag": frozenset({"audit", "usage", "workspaces"}),
    "billing": frozenset({"audit", "usage", "notifications", "identity", "workspaces", "rag"}),
    "channels": frozenset({"audit", "usage", "identity", "billing"}),
    "media": frozenset({"audit", "usage", "identity", "workspaces", "billing", "channels"}),
    "contacts": frozenset({"audit", "identity", "channels"}),
    "conversations": frozenset(
        {
            "analytics",
            "audit",
            "usage",
            "identity",
            "workspaces",
            "billing",
            "channels",
            "media",
            "contacts",
        }
    ),
    "knowledge": frozenset({"audit", "identity", "workspaces", "rag", "billing", "media"}),
    "agents": frozenset(
        {"audit", "usage", "identity", "rag", "channels", "media", "conversations", "knowledge"}
    ),
    "leads": frozenset({"usage", "workspaces", "contacts", "conversations"}),
    "follow_ups": frozenset(
        {
            "audit",
            "usage",
            "identity",
            "workspaces",
            "billing",
            "channels",
            "media",
            "contacts",
            "conversations",
            "agents",
            "leads",
        }
    ),
    "campaigns": frozenset(
        {
            "audit",
            "usage",
            "identity",
            "workspaces",
            "billing",
            "channels",
            "media",
            "contacts",
            "conversations",
            "leads",
        }
    ),
    "realtime": frozenset({"identity", "workspaces"}),
    "reporting": frozenset(
        {
            "analytics",
            "usage",
            "workspaces",
            "channels",
            "conversations",
            "agents",
            "leads",
            "campaigns",
        }
    ),
    "platform": frozenset(),
}

#: R5: what another module may import. `channels` has two doors on purpose.
PUBLIC_NAMES: Final = ("public", "ports")
EXTRA_PUBLIC: Final = {"channels": ("contracts", "gateway")}
#: And what one module's outer ring may import of another's: what its routes
#: depend on, and the shapes they answer with (section 6.3). Never its routes.
OUTER_PUBLIC: Final = ("dependencies", "rate_limits", "schemas")
#: A file of tables may name another module's tables and pure rules where they
#: are defined. `app.db.models` imports every one of them for Alembic and the
#: smallest operator command, and `public` would bring the services along.
TABLE_PUBLIC: Final = ("models", "rules")

#: R13: what a pure rule has no business holding. A file of ours that imports a
#: network library is a network client, and counts as one.
NETWORK: Final = (
    "httpx",
    "redis",
    "boto3",
    "botocore",
    "openai",
    "requests",
    "socket",
    "urllib.request",
    "http.client",
    "aiohttp",
    "smtplib",
    "ssl",
)
DATABASE: Final = ("sqlalchemy", "asyncpg", "alembic", "pgvector")


@dataclass(frozen=True)
class Use:
    """One owner's part of one file, using one thing defined in another file."""

    source: SourceFile
    importer: Owner
    target: SourceFile
    symbol: str | None
    imported: Owner
    #: The module the import names, which a re-export makes another file's.
    through: str

    def violation(self, rule: str) -> Violation:
        name = f"{self.target.module}:{self.symbol}" if self.symbol else self.target.module
        return Violation(
            rule, self.source.path, f"{self.importer.name} -> {self.imported.name} | {name}"
        )


def uses(project: Project) -> list[Use]:
    """Every use of one `app` file by another, attributed to whoever owns each end."""
    if project.uses is None:
        project.uses = list(_find_uses(project).values())
    return project.uses


def _find_uses(project: Project) -> dict[tuple[str, Owner, str, str | None, str], Use]:
    found: dict[tuple[str, Owner, str, str | None, str], Use] = {}

    def record(
        source: SourceFile,
        importer: Owner,
        target: SourceFile,
        name: str | None,
        entry: Imported | None = None,
    ) -> None:
        imported = project.ownership.of_symbol(target.path, name) if name else target.owner
        through = _named_by(project, entry) if entry else target.module
        found.setdefault(
            (source.path, importer, target.path, name, through),
            Use(source, importer, target, name, imported, through),
        )

    for source in project.files.values():
        used: set[str] = set()
        for segment in source.segments:
            # A symbol that will leave this file, used by what stays (or the
            # reverse): no import says so today, and the cut will need one.
            for node in segment.walk():
                if (
                    isinstance(node, ast.Name)
                    and node.id in source.defined
                    and node.id != "logger"  # Every file has its own.
                    and source.ownership.of_symbol(source.path, node.id) != segment.owner
                ):
                    record(source, segment.owner, source, node.id)
            for name, imported, attribute in _names_used(source, segment.walk()):
                used.add(name)
                resolved = project.resolve(imported)
                if resolved is None:
                    continue
                target, symbol = resolved
                record(
                    source,
                    segment.owner,
                    target,
                    symbol or _attribute_of(target, attribute),
                    imported,
                )
        for name, entries in source.imports.items():
            if name in used:
                continue
            for entry in entries:  # Imported for its side effect, or re-exported.
                resolved = project.resolve(entry)
                if resolved is not None:
                    record(source, source.owner, *resolved, entry)
    return found


def _named_by(project: Project, entry: Imported) -> str:
    inside = f"{entry.module}.{entry.symbol}"
    return inside if entry.symbol and inside in project.by_module else entry.module


def _names_used(
    source: SourceFile, nodes: Iterator[ast.AST]
) -> Iterator[tuple[str, Imported, str | None]]:
    for node in nodes:
        if isinstance(node, ast.Attribute):
            text = dotted(node.value)
            for entry in source.imports.get(text or "", []):
                yield text or "", entry, node.attr
        elif isinstance(node, ast.Name):
            for entry in source.imports.get(node.id, []):
                yield node.id, entry, None


def _attribute_of(target: SourceFile, attribute: str | None) -> str | None:
    """`module.name`, when `name` is one of the symbols that will leave `module`."""
    return attribute if attribute in target.ownership.symbols.get(target.path, {}) else None


def _is_registry(file: SourceFile) -> bool:
    return file.module == "app.db.models"


def r1_shared_knows_no_module(project: Project) -> list[Violation]:
    return [
        use.violation("R1")
        for use in uses(project)
        if use.importer.name == SHARED and use.imported.name != SHARED
    ]


def r2_modules_only_look_down(project: Project) -> list[Violation]:
    return [
        use.violation("R2")
        for use in uses(project)
        if use.importer.is_module
        and use.importer.is_inner
        and use.imported.is_module
        and not use.imported.is_outer
        and use.imported.name != use.importer.name
        and use.imported.name not in ALLOWED[use.importer.name]
    ]


def r3_modules_know_no_entry_point(project: Project) -> list[Violation]:
    return [
        use.violation("R3")
        for use in uses(project)
        if use.importer.is_module
        and use.importer.is_inner
        and (use.imported.is_workflow or use.imported.is_entry)
        and not _is_registry(use.target)
    ]


def r4_nothing_inside_imports_the_outer_ring(project: Project) -> list[Violation]:
    return [
        use.violation("R4")
        for use in uses(project)
        if use.importer.is_inner and use.imported.is_outer
    ]


def r5_modules_meet_at_public(project: Project) -> list[Violation]:
    """In force for a module from the commit that gives it a `public.py`.

    A name a module's own file took through a door may be passed on inside it.
    """
    published = {name for name in MODULES if f"app.modules.{name}.public" in project.by_module}
    return [
        use.violation("R5")
        for use in uses(project)
        if use.imported.name in published
        and use.importer.name != use.imported.name
        and not use.importer.is_entry
        and not use.through.startswith(f"app.modules.{use.importer.name}.")
        and not _is_door(use)
    ]


def _is_door(use: Use) -> bool:
    """Judged by what the import says: `public` may re-export what it does not define."""
    owner = use.imported.name
    doors = (
        *PUBLIC_NAMES,
        *EXTRA_PUBLIC.get(owner, ()),
        *(OUTER_PUBLIC if use.importer.is_outer else ()),
        *(TABLE_PUBLIC if use.importer.layer == "model" else ()),
    )
    inside = use.through.removeprefix(f"app.modules.{owner}.").split(".")[0]
    return inside in doors


def r6_repositories_are_private(project: Project) -> list[Violation]:
    return [
        use.violation("R6")
        for use in uses(project)
        if use.imported.layer == "repository"
        and use.imported.name != use.importer.name
        and use.importer.is_inner
        and use.imported.name != SHARED
    ]


def r9_workflows_stand_alone(project: Project) -> list[Violation]:
    return [
        use.violation("R9")
        for use in uses(project)
        if use.imported.is_workflow
        and use.importer.is_inner
        and use.importer.name != use.imported.name
    ]


def r11_processes_register_every_table(processes: dict[str, str]) -> list[Violation]:
    """`processes` maps each entry point and session-opening script to its source."""
    return [
        Violation("R11", path, "does not import app.db.models")
        for path, text in sorted(processes.items())
        if not registers_models(ast.parse(text, path))
    ]


def registers_models(tree: ast.Module) -> bool:
    """Whether a file imports the registry *itself*, at the top level.

    `from app.modules.billing.models.billing import X` does not count. It registers every
    table today only because it happens to run the package first, which is the
    accident R11 exists to stop relying on.
    """
    for node in tree.body:
        if isinstance(node, ast.Import):
            if any(alias.name == "app.db.models" for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom) and not node.level:
            if node.module == "app.db.models":
                return True
            if node.module == "app.db" and any(alias.name == "models" for alias in node.names):
                return True
    return False


def _imports_any(file: SourceFile, libraries: tuple[str, ...]) -> list[str]:
    names = {
        f"{entry.module}.{entry.symbol}" if entry.symbol else entry.module
        for entries in file.imports.values()
        for entry in entries
    }
    return sorted(
        name
        for name in names
        if any(name == lib or name.startswith(f"{lib}.") for lib in libraries)
    )


def r13_rules_are_pure(project: Project) -> list[Violation]:
    direct = [
        Violation("R13", file.path, f"imports {name}")
        for file in project.files.values()
        if file.owner.layer == "rule"
        for name in _imports_any(file, (*DATABASE, *NETWORK))
    ]
    return direct + [
        use.violation("R13")
        for use in uses(project)
        if use.importer.layer == "rule"
        and not (use.symbol or "").isupper()  # A constant is not a client.
        and (use.imported.layer == "repository" or _imports_any(use.target, NETWORK))
    ]
