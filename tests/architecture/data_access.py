"""The rules only the code can show: R7, R8, R10, R12 and R14.

These read Python, not types, so they are careful in one direction: a table
write is reported when the object written is *known* to be that model - from an
annotation, a constructor, a query, or the declared return type of the function
that produced it. A write through a value nothing declares is not seen. R7 is
therefore a floor on what exists, and an exact gate on every form it can see.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final

from tests.architecture.ownership import SHARED, Owner
from tests.architecture.source import (
    FUNCTIONS,
    FunctionNode,
    Project,
    SourceFile,
    Violation,
    dotted,
)

#: R7: the one deliberate exception (audit 8.2). Erasing a workspace deletes from
#: many tables in an order written down in one place on purpose.
PURGE: Final = ("app/workflows/workspace_lifecycle/purge.py",)

#: R14: the four files that take a `Database` and open short sessions themselves
#: (audit 8.1, answer 5), and the two that *are* how a session is opened.
SESSION_OPENERS: Final = frozenset(
    {
        # Repairs the operator's queue command runs, a short session each. Its old
        # place, app/workers/, said so by itself.
        "app/modules/knowledge/repair.py",
        "app/modules/rag/ingestion/document_indexing.py",
        "app/modules/rag/embeddings/embedding_switch.py",
        "app/modules/realtime/hub.py",
        "app/operations/metrics_service.py",
        "app/shared/database/session.py",
        "app/shared/http/dependencies.py",
    }
)

#: R10: the request's unit of work, and the helper everything else calls.
COMMIT_OWNERS: Final = frozenset({"app/shared/http/route.py", "app/shared/database/session.py"})

#: What is on sale. A row may name a workspace it was made for, but the catalogue
#: itself belongs to the platform.
CATALOGUES: Final = frozenset({"plans", "topup_products"})

STATEMENTS: Final = frozenset(
    {"select", "insert", "update", "delete", "text", "exists", "union_all"}
)
WRITES: Final = {"insert": "inserts", "update": "updates", "delete": "deletes"}
RAW_WRITE: Final = re.compile(r"\b(INSERT INTO|UPDATE|DELETE FROM)\s+\"?([a-z_]+)\"?")


@dataclass(frozen=True)
class Table:
    model: str
    name: str
    owner: Owner
    columns: frozenset[str]

    @property
    def is_workspace_owned(self) -> bool:
        return "tenant_id" in self.columns and self.name not in CATALOGUES


def tables(project: Project) -> dict[str, Table]:
    """Every mapped class, by class name."""
    bases: dict[str, tuple[set[str], list[str]]] = {}
    mapped: list[tuple[SourceFile, ast.ClassDef, str]] = []
    for file in project.files.values():
        for node in file.tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            columns = {
                child.target.id
                for child in node.body
                if isinstance(child, ast.AnnAssign)
                and isinstance(child.target, ast.Name)
                and "Mapped" in ast.dump(child.annotation)
            }
            table = next(
                (
                    child.value.value
                    for child in node.body
                    if isinstance(child, ast.Assign)
                    and any(
                        isinstance(t, ast.Name) and t.id == "__tablename__" for t in child.targets
                    )
                    and isinstance(child.value, ast.Constant)
                ),
                None,
            )
            if columns or table:
                bases[node.name] = (columns, [name for b in node.bases if (name := dotted(b))])
            if isinstance(table, str):
                mapped.append((file, node, table))
    found: dict[str, Table] = {}
    for file, node, name in mapped:
        columns = set(bases[node.name][0])
        for parent in bases[node.name][1]:
            columns |= bases.get(parent, (set(), []))[0]
        owner = project.ownership.of_symbol(file.path, node.name)
        found[node.name] = Table(node.name, name, owner, frozenset(columns))
    return found


def _called(call: ast.Call) -> str | None:
    """`first` in `query.first()`, `select` in `select(...)`."""
    return call.func.attr if isinstance(call.func, ast.Attribute) else dotted(call.func)


def _receiver(call: ast.Call) -> str:
    """`self._session` in `self._session.commit()`; empty when it is not a name."""
    return (dotted(call.func.value) or "") if isinstance(call.func, ast.Attribute) else ""


# --- R7 ---------------------------------------------------------------------


class _Types:
    """Which class a name, a call or an attribute yields, as far as the code says.

    Collections count as what they hold: a loop over `list[Document]` binds a
    `Document`, and so does `.first()` on a query for one.
    """

    def __init__(self, project: Project, known: dict[str, Table]) -> None:
        self.known = known
        self.classes: dict[str, ast.ClassDef] = {}
        functions: dict[str, set[str | None]] = {}
        definitions = [
            node
            for file in project.files.values()
            for node in file.tree.body
            if isinstance(node, (*FUNCTIONS, ast.ClassDef))
        ]
        self.classes = {node.name: node for node in definitions if isinstance(node, ast.ClassDef)}
        for node in definitions:
            for child in node.body if isinstance(node, ast.ClassDef) else [node]:
                if isinstance(child, FUNCTIONS):
                    functions.setdefault(child.name, set()).add(self.of_annotation(child.returns))
        #: Functions whose every definition returns the same class.
        self.returns = {name: found.pop() for name, found in functions.items() if len(found) == 1}
        self._members: dict[tuple[str, str], str | None] = {}
        for holder in self.classes.values():
            self._read_members(holder)

    def _read_members(self, holder: ast.ClassDef) -> None:
        for child in holder.body:
            if isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                self._members[holder.name, child.target.id] = self.of_annotation(child.annotation)
            elif isinstance(child, FUNCTIONS):
                self._members[holder.name, child.name] = self.of_annotation(child.returns)
        for child in holder.body:
            if isinstance(child, FUNCTIONS) and child.name == "__init__":
                scope = self.scope_of(child, holder)
                for node in ast.walk(child):
                    if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Attribute):
                        found = self.of(node.value, scope)
                        if found and dotted(node.targets[0].value) == "self":
                            self._members.setdefault((holder.name, node.targets[0].attr), found)

    def member(self, holder: str, name: str) -> str | None:
        """`holder.name`, looking through its bases, with `ModelT` filled in."""
        model: str | None = None
        seen: set[str] = set()
        while holder in self.classes and holder not in seen:
            seen.add(holder)
            if (holder, name) in self._members:
                generic = model if self._generic(holder, name) else None
                return self._members[holder, name] or generic
            above = None
            for base in self.classes[holder].bases:
                if isinstance(base, ast.Subscript):
                    model = self.of_annotation(base.slice) or model
                head = dotted(base.value if isinstance(base, ast.Subscript) else base)
                above = above or (head if head in self.classes else None)
            holder = above or ""
        return None

    def _generic(self, holder: str, name: str) -> bool:
        return any(
            isinstance(child, FUNCTIONS)
            and child.name == name
            and child.returns is not None
            and any(isinstance(n, ast.Name) and n.id == "ModelT" for n in ast.walk(child.returns))
            for child in self.classes[holder].body
        )

    def of_annotation(self, node: ast.expr | None) -> str | None:
        """The one class an annotation names, preferring a table's; else None."""
        if node is None:
            return None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            node = ast.parse(node.value, mode="eval").body
        named = {leaf.id for leaf in ast.walk(node) if isinstance(leaf, ast.Name)}
        for candidates in (named & self.known.keys(), named & self.classes.keys()):
            if candidates:
                return candidates.pop() if len(candidates) == 1 else None
        return None

    def of(self, node: ast.expr | None, scope: dict[str, str | None]) -> str | None:
        match node:
            case ast.Name(id=name):
                return scope.get(name)
            case ast.Await(value=value) | ast.Starred(value=value) | ast.Subscript(value=value):
                return self.of(value, scope)
            case ast.NamedExpr(value=value):
                return self.of(value, scope)
            case ast.IfExp(body=body, orelse=orelse):
                return self.of(body, scope) or self.of(orelse, scope)
            case ast.BoolOp(values=values):
                return next((found for v in values if (found := self.of(v, scope))), None)
            case ast.ListComp(elt=elt, generators=generators):
                inner = dict(scope)
                for generator in generators:
                    self.bind(generator.target, generator.iter, inner)
                return self.of(elt, inner)
            case ast.Attribute(value=value, attr=attribute):
                holder = self.of(value, scope)
                return self.member(holder, attribute) if holder else None
            case ast.Call(func=called, args=args):
                return self._of_call(called, args, scope)
        return None

    def _of_call(
        self, called: ast.expr, args: list[ast.expr], scope: dict[str, str | None]
    ) -> str | None:
        name = called.attr if isinstance(called, ast.Attribute) else dotted(called)
        if name is None:
            return None
        if name in self.classes:
            return name
        first = args[0] if args else None
        if (
            name in ("select", "get", "delete", "update")
            and isinstance(first, ast.Name)
            and first.id in self.known
        ):
            return first.id if name != "select" or len(args) == 1 else None
        if isinstance(called, ast.Attribute):
            holder = self.of(called.value, scope)
            if holder and holder not in self.known:
                return self.member(holder, name)
        if (
            name in ("execute", "scalar", "scalars", "list", "sorted", "tuple")
            and first is not None
        ):
            return self.of(first, scope)
        if self.returns.get(name):
            return self.returns[name]
        # `.where()`, `.scalars()`, `.first()`: whatever the chain started from.
        return self.of(called.value, scope) if isinstance(called, ast.Attribute) else None

    def bind(self, target: ast.expr, value: ast.expr, scope: dict[str, str | None]) -> None:
        """Give a name its class. In `row, created = ...` every name gets it, which
        is harmless: nothing assigns a column to the `bool`."""
        found = self.of(value, scope)
        for leaf in target.elts if isinstance(target, ast.Tuple) else [target]:
            if isinstance(leaf, ast.Name) and (found or leaf.id not in scope):
                scope[leaf.id] = found

    def scope_of(
        self, function: ast.AST, holder: ast.ClassDef | None = None
    ) -> dict[str, str | None]:
        scope: dict[str, str | None] = {"self": holder.name} if holder else {}
        if isinstance(function, FUNCTIONS):
            arguments = function.args
            for argument in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
                if argument.annotation is not None:
                    scope[argument.arg] = self.of_annotation(argument.annotation)
        # Twice: `ast.walk` goes level by level, so a name may be used above the
        # nested statement that binds it.
        for node in [*ast.walk(function)] * 2:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                self.bind(node.targets[0], node.value, scope)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                scope[node.target.id] = self.of_annotation(node.annotation)
            elif isinstance(node, ast.For | ast.AsyncFor):
                self.bind(node.target, node.iter, scope)
            elif isinstance(node, ast.NamedExpr):
                self.bind(node.target, node.value, scope)
        return scope


class _Renamed(ast.NodeTransformer):
    """Calls things by the names they have where they are defined."""

    def __init__(self, names: dict[str, str]) -> None:
        self.names = names

    def visit_Name(self, node: ast.Name) -> ast.Name:
        return ast.Name(self.names.get(node.id, node.id), node.ctx)

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        node.name = self.names.get(node.name, node.name)
        return self.generic_visit(node)


def _by_their_own_names(project: Project, known: dict[str, Table]) -> Project:
    """The same code with `import Model as Other` undone.

    The types below go by class name. An alias would hide a table from them, and
    a class that merely shares a table's name would be taken for it.
    """
    homes = {
        name: file.path
        for file in project.files.values()
        for name in file.defined & known.keys()
        if any(isinstance(n, ast.ClassDef) and n.name == name for n in file.tree.body)
        and "__tablename__" in file.text
    }
    sources = {path: file.text for path, file in project.files.items()}
    for path, file in project.files.items():
        names = {
            name: f"{name}InThisFile" for name in file.defined & homes.keys() if homes[name] != path
        }
        for name, entries in file.imports.items():
            if name not in known and entries[0].symbol in known:
                names[name] = entries[0].symbol
        if names:
            sources[path] = ast.unparse(_Renamed(names).visit(ast.parse(file.text)))
    return Project.of(sources, project.ownership)


def r7_only_the_owner_writes_a_table(project: Project) -> list[Violation]:
    known = tables(project)
    project = _by_their_own_names(project, known)
    by_table = {table.name: table for table in known.values()}
    types = _Types(project, known)
    found: list[Violation] = []
    for file in project.files.values():
        if file.path in PURGE:
            continue
        for name, holder, node, owner in file.scopes():
            scope = types.scope_of(node, holder)
            for table, action in _writes(node, scope, types, by_table):
                if table.owner.name != owner.name:
                    found.append(
                        Violation(
                            "R7",
                            f"{file.path}::{name}",
                            f"{owner.name} -> {table.owner.name} | {action}",
                        )
                    )
    return found


def _writes(
    node: ast.AST, scope: dict[str, str | None], types: _Types, by_table: dict[str, Table]
) -> Iterator[tuple[Table, str]]:
    prose = {id(n.value) for n in ast.walk(node) if isinstance(n, ast.Expr)}
    for child in ast.walk(node):
        if isinstance(child, ast.Assign | ast.AugAssign | ast.AnnAssign):
            targets = child.targets if isinstance(child, ast.Assign) else [child.target]
            for target in targets:
                for leaf in target.elts if isinstance(target, ast.Tuple) else [target]:
                    if isinstance(leaf, ast.Attribute):
                        model = types.of(leaf.value, scope)
                        if model in types.known and leaf.attr in types.known[model].columns:
                            table = types.known[model]
                            yield table, f"sets {table.name}.{leaf.attr}"
        elif isinstance(child, ast.Call):
            called = _called(child)
            first = child.args[0] if child.args else None
            if isinstance(child.func, ast.Name) and called in types.known:
                yield types.known[called], f"creates {types.known[called].name}"
            verb = WRITES.get((called or "").removeprefix("pg_").removeprefix("postgresql_"))
            if verb and isinstance(first, ast.Name) and first.id in types.known:
                yield types.known[first.id], f"{verb} {types.known[first.id].name}"
            elif called == "delete" and isinstance(child.func, ast.Attribute):
                model = types.of(first, scope)
                if model in types.known:
                    yield types.known[model], f"deletes {types.known[model].name}"
            elif called == "setattr":
                model = types.of(first, scope)
                if model in types.known:
                    yield types.known[model], f"sets {types.known[model].name}.*"
        elif (
            isinstance(child, ast.Constant)
            and isinstance(child.value, str)
            and id(child) not in prose
        ):
            for verb, table_name in RAW_WRITE.findall(child.value):
                if table_name in by_table:
                    yield by_table[table_name], f"raw {verb} {table_name}"


# --- R8 ---------------------------------------------------------------------


def r8_reads_across_workspaces_are_named(project: Project) -> list[Violation]:
    """A query over a workspace's table that never says which workspace.

    Allowed in `platform`, in any `admin` folder, and in classes that carry the
    fact in their name: `Platform*Repository` and `*Sweep`.
    """
    known = tables(project)
    owned = {name for name, table in known.items() if table.is_workspace_owned}
    found: list[Violation] = []
    for file in project.files.values():
        for name, holder, node, owner in file.scopes():
            if owner.name == "platform" or owner.layer == "admin" or _says_it_spans(holder):
                continue
            read = _models_read(node, holder, owned)
            if read and not _names_a_workspace(node, holder):
                listed = ", ".join(sorted(known[model].name for model in read))
                found.append(
                    Violation("R8", f"{file.path}::{name}", f"reads {listed} across workspaces")
                )
    return found


def _says_it_spans(holder: ast.ClassDef | None) -> bool:
    return holder is not None and bool(re.fullmatch(r"Platform\w*Repository|\w+Sweep", holder.name))


def _models_read(node: ast.AST, holder: ast.ClassDef | None, owned: set[str]) -> set[str]:
    read: set[str] = set()
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        called = _called(child)
        if called in ("select", "exists", "select_from", "join", "outerjoin"):
            for argument in child.args:
                read |= {
                    leaf.id
                    for leaf in ast.walk(argument)
                    if isinstance(leaf, ast.Name) and leaf.id in owned
                }
        elif called == "_select" and holder is not None:
            read |= {
                leaf.id
                for base in holder.bases
                for leaf in ast.walk(base)
                if isinstance(leaf, ast.Name) and leaf.id in owned
            }
        elif called == "get" and child.args and isinstance(child.args[0], ast.Name):
            read |= {child.args[0].id} & owned
    return read


def _names_a_workspace(node: ast.AST, holder: ast.ClassDef | None) -> bool:
    scoped = holder is not None and any(
        "TenantScopedRepository" in ast.dump(base) for base in holder.bases
    )
    for child in ast.walk(node):
        if isinstance(child, ast.Compare):
            sides = [child.left, *child.comparators]
            columns = [side for side in sides if _is_workspace_column(side)]
            if columns and len(columns) < len(sides):
                return True
        elif isinstance(child, ast.Call):
            called = _called(child)
            if called in ("_tenant_filter", "_select") and scoped:
                return True
            if (
                called in ("in_", "is_")
                and isinstance(child.func, ast.Attribute)
                and _is_workspace_column(child.func.value)
            ):
                return True
            if called == "filter_by" and any(word.arg == "tenant_id" for word in child.keywords):
                return True
    return False


def _is_workspace_column(node: ast.AST) -> bool:
    """`Model.tenant_id` or an alias's; not `self.tenant_id`, `workspace.tenant_id`."""
    if not (isinstance(node, ast.Attribute) and node.attr == "tenant_id"):
        return False
    head = dotted(node.value) or ""
    return head != "" and (head[0].isupper() or head.endswith(".c") or head in _ALIASES)


#: Names queries in this codebase give to an aliased table.
_ALIASES: Final = frozenset({"table", "model", "self.model"})


# --- R10, R12, R14 -----------------------------------------------------------


def _is_process(file: SourceFile, owner: Owner) -> bool:
    """An entry point, or a worker: what runs, rather than what is called."""
    basename = file.path.rsplit("/", 1)[-1]
    return (
        owner.is_entry
        or owner.layer == "worker"
        or (file.path.startswith("app/workers/") and owner.name != SHARED)
        or basename.endswith("_worker.py")
    )


def _calls(node: ast.AST) -> Iterator[tuple[str, ast.Call]]:
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            if isinstance(child.func, ast.Attribute):
                yield f".{child.func.attr}", child
            elif isinstance(child.func, ast.Name):
                yield child.func.id, child


def r10_transactions_end_where_they_began(project: Project) -> list[Violation]:
    found: list[Violation] = []
    for file in project.files.values():
        for name, _, node, owner in file.scopes():
            if file.path in COMMIT_OWNERS or _is_process(file, owner):
                continue
            nested = _savepoints(node)
            for called, call in _calls(node):
                commits = called == ".commit" and _receiver(call) not in nested
                if commits or called == "released":
                    action = "commit()" if commits else "released()"
                    found.append(Violation("R10", f"{file.path}::{name}", action))
    return found


def _savepoints(node: ast.AST) -> set[str]:
    """Names bound to `begin_nested()`: ending one does not end the transaction."""
    return {
        target.id
        for child in ast.walk(node)
        if isinstance(child, ast.Assign) and "begin_nested" in ast.dump(child.value)
        for target in child.targets
        if isinstance(target, ast.Name)
    }


def r12_settings_are_read_at_the_edge(project: Project) -> list[Violation]:
    found: list[Violation] = []
    for file in project.files.values():
        for name, _, node, owner in file.scopes():
            if owner.layer == "dependencies" or _is_process(file, owner):
                continue
            found += [
                Violation("R12", f"{file.path}::{name}", "get_settings()")
                for called, _ in _calls(node)
                if called in ("get_settings", ".get_settings")
            ]
    return found


def r14_sql_lives_with_its_owner(project: Project) -> list[Violation]:
    known = tables(project)
    found: list[Violation] = []
    for file in project.files.values():
        sql = {
            name
            for name, entries in file.imports.items()
            for entry in entries
            if entry.module.startswith("sqlalchemy") and entry.symbol in STATEMENTS
        }
        for name, _, node, owner in file.scopes():
            where = f"{file.path}::{name}"
            if owner.layer not in ("repository", "model") and owner.name != SHARED:
                found += [
                    Violation("R14", where, f"{file.imports[called][0].symbol}({_subject(call)})")
                    for called, call in _calls(node)
                    if called in sql
                ]
                found += [
                    Violation("R14", where, f"session.get({_subject(call)})")
                    for called, call in _calls(node)
                    if called == ".get" and "session" in _receiver(call) and _subject(call) in known
                ]
            if file.path not in SESSION_OPENERS and not _is_process(file, owner):
                found += [
                    Violation("R14", where, "opens a session")
                    for called, call in _calls(node)
                    if called in ("AsyncSession", "Database", "async_sessionmaker")
                    or (called == ".session" and "database" in _receiver(call))
                ]
    return found


def _subject(call: ast.Call) -> str:
    """What a statement is about, short enough to name it in the baseline."""
    names = [leaf.id for a in call.args for leaf in ast.walk(a) if isinstance(leaf, ast.Name)]
    models = list(dict.fromkeys(name for name in names if name[0].isupper()))
    return ", ".join(models)


__all__ = [
    "FunctionNode",
    "Table",
    "r7_only_the_owner_writes_a_table",
    "r8_reads_across_workspaces_are_named",
    "r10_transactions_end_where_they_began",
    "r12_settings_are_read_at_the_edge",
    "r14_sql_lives_with_its_owner",
    "tables",
]
