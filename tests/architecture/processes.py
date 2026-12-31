"""Every file that can be started as a process, and which of them use the database.

R11 is about processes, because a process is what registration can go wrong in:
the tables one sees are the tables its own imports registered. Discovery is by
the `__main__` guard, so a new script is classified by failing until it is.
"""

from __future__ import annotations

import ast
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
