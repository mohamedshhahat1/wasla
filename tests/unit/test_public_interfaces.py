"""Each module has one front door, and what is on it is a decision.

Section 6.2 of architecture-audit/11-target-architecture-validation.md. R5 makes
everyone use `public.py`; these say what such a file may be.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Iterator

import pytest

from tests.architecture.data_access import tables
from tests.architecture.ownership import MODULES
from tests.architecture.source import Imported, Project, SourceFile

#: Nothing inside another module asks anything of the platform's own screens.
WITHOUT_ONE = {"platform"}
PUBLISHED = [name for name in MODULES if name not in WITHOUT_ONE]


@pytest.fixture(scope="module")
def project() -> Project:
    return Project.load()


def _public(project: Project, module: str) -> SourceFile:
    return project.by_module[f"app.modules.{module}.public"]


def _listed(file: SourceFile) -> list[str]:
    [listing] = [
        node.value
        for node in file.tree.body
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "__all__"
    ]
    names: list[str] = ast.literal_eval(listing)
    return names


def test_every_module_has_a_public_interface_or_a_reason(project: Project) -> None:
    having = {name for name in MODULES if f"app.modules.{name}.public" in project.by_module}
    assert having == set(PUBLISHED)


@pytest.mark.parametrize("module", PUBLISHED)
def test_an_interface_only_names_what_the_module_defines(project: Project, module: str) -> None:
    """A docstring, imports from inside, and `__all__`: nothing is built, nothing is hidden."""
    file = _public(project, module)
    docstring, *body = file.tree.body
    assert isinstance(docstring, ast.Expr)
    *imports, listing = body
    assert isinstance(listing, ast.Assign)

    bound: list[str] = []
    for node in imports:
        assert isinstance(node, ast.ImportFrom), ast.unparse(node)
        if node.module == "__future__":
            continue
        assert (node.module or "").startswith(f"app.modules.{module}."), node.module
        for alias in node.names:
            found = project.resolve(Imported(node.module or "", alias.name))
            assert found is not None
            target, symbol = found
            assert symbol is not None, f"{alias.name} is a whole file"
            owner = project.ownership.of_file(target.path)
            assert owner.name == module, f"{alias.name} belongs to {owner.name}"
            assert not owner.is_outer, f"{alias.name} is for routes: see OUTER_PUBLIC"
            assert owner.layer != "repository", f"{alias.name} is a repository's (R6)"
            bound.append(alias.asname or alias.name)
    assert sorted(bound) == sorted(_listed(file))
    assert len(set(bound)) == len(bound)


@pytest.mark.parametrize("module", PUBLISHED)
def test_an_interface_says_which_tables_may_be_read(project: Project, module: str) -> None:
    file = _public(project, module)
    mapped = {table.model for table in tables(project).values()}
    lines = (ast.get_docstring(file.tree) or "").splitlines()
    said = [line.removeprefix("- `").removesuffix("`") for line in lines if line.startswith("- `")]
    assert said == sorted(set(_listed(file)) & mapped)


def _taken_from_public(project: Project) -> dict[str, dict[str, set[str]]]:
    """Module -> name -> who takes it through the front door."""
    taken: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for file in project.files.values():
        for entries in file.imports.values():
            for entry in entries:
                parts = entry.module.split(".")
                if parts[:2] == ["app", "modules"] and parts[3:] == ["public"] and entry.symbol:
                    taken[parts[2]][entry.symbol].add(file.owner.name)
    return taken


@pytest.mark.parametrize("module", PUBLISHED)
def test_an_interface_offers_nothing_nobody_takes(project: Project, module: str) -> None:
    """An export is a promise to keep. One with no reader is only a cost."""
    taken = _taken_from_public(project)[module]
    assert sorted(set(_listed(_public(project, module))) - set(taken)) == []


def test_a_module_never_goes_through_its_own_front_door(project: Project) -> None:
    taken = _taken_from_public(project)
    assert {module for module in PUBLISHED for who in taken[module].values() if module in who} == (
        set()
    )


def _run_at_import(nodes: list[ast.stmt]) -> Iterator[ast.Import | ast.ImportFrom]:
    for node in nodes:
        if isinstance(node, ast.Import | ast.ImportFrom):
            yield node
        elif isinstance(node, ast.If) and "TYPE_CHECKING" not in ast.unparse(node.test):
            yield from _run_at_import([*node.body, *node.orelse])
        elif isinstance(node, ast.Try):
            yield from _run_at_import([*node.body, *node.orelse, *node.finalbody])


def test_no_file_needs_itself_to_be_imported(project: Project) -> None:
    """A front door that closes a circle stops the application, or only some of its processes.

    Which one is imported first decides whether a circle is felt, so it is
    looked for here rather than waited for.
    """
    needs: dict[str, set[str]] = {}
    for name, file in project.by_module.items():
        found: set[str] = set()
        for node in _run_at_import(file.tree.body):
            if isinstance(node, ast.Import):
                found |= {alias.name for alias in node.names}
            elif not node.level:
                inside = {f"{node.module}.{alias.name}" for alias in node.names}
                found |= inside & set(project.by_module) or {node.module or ""}
        needs[name] = (found & set(project.by_module)) - {name}

    # Kahn's: take away what needs nothing left, until nothing can be taken.
    left = dict(needs)
    while ready := {name for name, others in left.items() if not others & left.keys()}:
        left = {name: others for name, others in left.items() if name not in ready}
    circle = {name for name in left if any(name in needs[other] for other in left)}
    assert sorted(circle) == []
