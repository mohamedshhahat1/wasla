"""Every file that can be started as a process, and which of them use the database.

R11 is about processes, because a process is what registration can go wrong in:
the tables one sees are the tables its own imports registered. Discovery is by
the `__main__` guard, so a new script is classified by failing until it is.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Final

from tests.architecture.source import ROOT

#: What Docker, the compose files, the alerts and the runbook start by name.
#: `app.main` has no `__main__` guard: `app.serve` hands it to uvicorn.
ENTRY_POINTS: Final = (
    "app/main.py",
    "app/serve.py",
    "app/platform/roles.py",
    "app/workers/runner.py",
    "app/workers/health.py",
    "app/workers/queues.py",
)

#: Started as processes, and rightly without a single table.
NO_DATABASE: Final = {
    "app/modules/rag/ingestion/office_extract_child.py": (
        "parses one untrusted file under a memory cap"
    ),
    "app/shared/documents/pdf_extract_child.py": "parses one untrusted file under a memory cap",
    "scripts/billing_calendar_properties.py": "checks pure date arithmetic",
    "scripts/check_installed_lock.py": "compares installed packages with the lock",
    "scripts/ci_shards.py": "splits test files",
    "scripts/export_openapi.py": "builds the app through app.main, which registers",
    "scripts/kept_data_sweep.py": "starts pytest",
    "scripts/require_green_commit.py": "asks GitHub about a commit",
    "scripts/run_omnichannel_mutations.py": "edits source and starts pytest",
    "scripts/run_security_mutations.py": "edits source and starts pytest",
    "scripts/verification/run_kept_data_mutations.py": "edits source and starts pytest",
    "tests/architecture/baseline.py": "reads source",
    "tests/e2e_stack/fakes.py": "fakes the providers over HTTP",
    "tests/e2e_stack/launcher.py": "starts app.serve or the worker, which register",
    "tests/e2e_stack/mailbox.py": "reads captured e-mail",
    "tests/e2e_stack/smoke.py": "drives the stack over HTTP",
    "tests/fixtures/rag/eval/build_corpus.py": "writes fixture files",
}

_OPENERS: Final = frozenset(
    {"Database", "AsyncSession", "create_async_engine", "async_sessionmaker"}
)


def has_main_guard(tree: ast.Module) -> bool:
    return any(isinstance(node, ast.If) and "__main__" in ast.dump(node.test) for node in tree.body)


def opens_a_session(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _OPENERS
        for node in ast.walk(tree)
    )


def runnable(root: Path = ROOT) -> dict[str, str]:
    """Every file with a `__main__` guard, by repository path."""
    found: dict[str, str] = {}
    for folder in ("app", "scripts", "tests"):
        for path in sorted((root / folder).rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if "__main__" in text and has_main_guard(ast.parse(text)):
                found[path.relative_to(root).as_posix()] = text
    return found


def database_processes(root: Path = ROOT) -> dict[str, str]:
    """The entry points, and every other process not listed in `NO_DATABASE`."""
    named = {path: (root / path).read_text(encoding="utf-8") for path in ENTRY_POINTS}
    others = {path: text for path, text in runnable(root).items() if path not in NO_DATABASE}
    return named | others


def module_name(path: str) -> str:
    return path.removesuffix(".py").replace("/", ".")


#: Reaches ports by its imports, and never asks one.
ASKS_NO_PORT: Final = {
    "app/serve.py": "starts `app.main`, which installs them in the process that serves",
    "app/workers/health.py": "reads the workers' heartbeats from Redis",
    "scripts/omnichannel_invariants.py": "reads the database with SQL of its own",
    "scripts/rag_invariants.py": "reads the database with SQL of its own",
}


def _imported(tree: ast.Module) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module
            yield from (f"{node.module}.{alias.name}" for alias in node.names)


def reaches(path: str, root: Path = ROOT) -> set[str]:
    """Every file of this repository `path` can import, wherever the import is written."""
    seen: set[str] = set()
    pending = [path]
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        for module in _imported(ast.parse((root / current).read_text(encoding="utf-8"))):
            stem = module.replace(".", "/")
            pending += [
                candidate
                for candidate in (f"{stem}.py", f"{stem}/__init__.py")
                if module.split(".")[0] in ("app", "scripts", "tests")
                and (root / candidate).is_file()
            ]
    return seen


def reaches_a_port(path: str, root: Path = ROOT) -> bool:
    return any(
        file.startswith(("app/modules/", "app/workflows/")) and file.endswith("/ports.py")
        for file in reaches(path, root)
    )


def installs_ports(tree: ast.Module) -> bool:
    """Whether a file calls `install` of `app.bootstrap.wiring`, by whatever name."""
    names = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "app.bootstrap.wiring"
        for alias in node.names
        if alias.name == "install"
    }
    return any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in names
        for node in ast.walk(tree)
    )
