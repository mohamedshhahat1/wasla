"""The source of `app`, parsed once, with each file cut where ownership cuts it."""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Final

from tests.architecture.ownership import Owner, Ownership

if TYPE_CHECKING:
    from tests.architecture.imports import Use

ROOT: Final = Path(__file__).resolve().parents[2]
FUNCTIONS: Final = (ast.FunctionDef, ast.AsyncFunctionDef)
FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass(frozen=True, order=True)
class Violation:
    """One broken rule in one place. No line number: an edit above it is not a change."""

    rule: str
    where: str
    what: str

    @property
    def key(self) -> str:
        return f"{self.where} | {self.what}"


@dataclass(frozen=True)
class Imported:
    """What one local name stands for: a module, or a symbol of one."""

    module: str
    symbol: str | None


@dataclass(frozen=True)
class Segment:
    """The part of a file that belongs to one owner."""

    owner: Owner
    nodes: tuple[ast.AST, ...]

    def walk(self) -> Iterator[ast.AST]:
        for node in self.nodes:
            yield from ast.walk(node)


@dataclass
class SourceFile:
    path: str
    text: str
    ownership: Ownership

    @cached_property
    def tree(self) -> ast.Module:
        return ast.parse(self.text, self.path)

    @property
    def module(self) -> str:
        return self.path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")

    @property
    def package(self) -> str:
        return self.module if self.path.endswith("__init__.py") else self.module.rpartition(".")[0]

    @cached_property
    def owner(self) -> Owner:
        return self.ownership.of_file(self.path)

    @cached_property
    def imports(self) -> dict[str, list[Imported]]:
        """Every name an import binds, wherever in the file it is written."""
        bound: dict[str, list[Imported]] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    name = alias.asname or alias.name
                    bound.setdefault(name, []).append(Imported(alias.name, None))
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    parents = self.package.split(".")
                    kept = parents[: len(parents) - node.level + 1]
                    base = ".".join([*kept, *([node.module] if node.module else [])])
                for alias in node.names:
                    bound.setdefault(alias.asname or alias.name, []).append(
                        Imported(base, alias.name)
                    )
        return bound

    @cached_property
    def defined(self) -> set[str]:
        """Names this file itself defines at the top level."""
        names: set[str] = set()
        for node in self.tree.body:
            names |= set(_statement_names(node))
        return names

    @cached_property
    def segments(self) -> list[Segment]:
        parts: dict[Owner, list[ast.AST]] = {}
        moved = self.ownership.symbols.get(self.path, {})
        for node in self.tree.body:
            if isinstance(node, ast.Import | ast.ImportFrom):
                continue
            methods = (
                {
                    f"{node.name}.{child.name}": child
                    for child in node.body
                    if isinstance(child, FUNCTIONS) and f"{node.name}.{child.name}" in moved
                }
                if isinstance(node, ast.ClassDef)
                else {}
            )
            names = _statement_names(node)
            owner = self.ownership.of_symbol(self.path, names[0]) if names else self.owner
            if not methods:
                parts.setdefault(owner, []).append(node)
                continue
            assert isinstance(node, ast.ClassDef)
            leaving = {id(child) for child in methods.values()}
            parts.setdefault(owner, []).extend(
                [
                    *node.bases,
                    *node.decorator_list,
                    *[child for child in node.body if id(child) not in leaving],
                ]
            )
            for name, child in methods.items():
                parts.setdefault(moved[name], []).append(child)
        return [Segment(owner, tuple(nodes)) for owner, nodes in parts.items()]

    def functions(self) -> Iterator[tuple[str, ast.ClassDef | None, FunctionNode, Owner]]:
        """Top-level functions and methods, with the owner of each."""
        for node in self.tree.body:
            if isinstance(node, FUNCTIONS):
                yield node.name, None, node, self.ownership.of_symbol(self.path, node.name)
            elif isinstance(node, ast.ClassDef):
                for child in node.body:
                    if isinstance(child, FUNCTIONS):
                        name = f"{node.name}.{child.name}"
                        yield name, node, child, self.ownership.of_symbol(self.path, name)

    def scopes(self) -> Iterator[tuple[str, ast.ClassDef | None, ast.AST, Owner]]:
        """The functions, then every other statement, so nothing goes unread."""
        yield from self.functions()
        for node in self.tree.body:
            if isinstance(node, (*FUNCTIONS, ast.Import, ast.ImportFrom)):
                continue
            names = _statement_names(node)
            label = names[0] if names else "<module>"
            owner = self.ownership.of_symbol(self.path, label)
            if isinstance(node, ast.ClassDef):
                for child in node.body:
                    if not isinstance(child, FUNCTIONS):
                        yield node.name, node, child, owner
            else:
                yield label, None, node, owner


def _statement_names(node: ast.stmt) -> list[str]:
    if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
        return [node.name]
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign | ast.AugAssign):
        targets = [node.target]
    elif isinstance(node, ast.TypeAlias):
        targets = [node.name]
    return [leaf.id for t in targets for leaf in ast.walk(t) if isinstance(leaf, ast.Name)]


@dataclass
class Project:
    """A set of source files and who owns them; the real one, or one a test wrote."""

    files: Mapping[str, SourceFile]
    ownership: Ownership
    by_module: dict[str, SourceFile] = field(init=False)
    #: Filled in by `imports.uses`, which several rules share.
    uses: list[Use] | None = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.by_module = {file.module: file for file in self.files.values()}

    @classmethod
    def of(cls, sources: Mapping[str, str], ownership: Ownership | None = None) -> Project:
        owners = ownership or Ownership(files={})
        files = {path: SourceFile(path, text, owners) for path, text in sources.items()}
        return cls(files=files, ownership=owners)

    @classmethod
    def load(cls, root: Path = ROOT) -> Project:
        return cls.of(
            {
                path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
                for path in sorted((root / "app").rglob("*.py"))
            },
            Ownership.load(),
        )

    def resolve(self, imported: Imported) -> tuple[SourceFile, str | None] | None:
        """The file that really defines an import, following re-exports."""
        module, symbol = imported.module, imported.symbol
        for _ in range(10):
            if symbol is None:
                file = self.by_module.get(module)
                return (file, None) if file else None
            file = self.by_module.get(module)
            if file is not None and symbol in file.defined:
                return file, symbol
            submodule = self.by_module.get(f"{module}.{symbol}")
            if submodule is not None:
                return submodule, None
            if file is None:
                return None
            onward = [
                entry for entry in file.imports.get(symbol, []) if entry.module.startswith("app")
            ]
            if not onward:
                return file, symbol
            module, symbol = onward[0].module, onward[0].symbol
        return None


def dotted(node: ast.AST) -> str | None:
    """`a.b.c` as text, or None for anything that is not a plain dotted name."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = dotted(node.value)
        return f"{head}.{node.attr}" if head else None
    return None
