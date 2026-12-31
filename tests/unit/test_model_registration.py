"""Every process that uses the database registers every table, on its own (R11).

Each file is executed in a fresh interpreter, because registration happens by
import and this session has already imported everything: asked here, a script that
registered nothing would still see all of them. That is how a documented deploy
command failed on a trial move of the code while its own tests passed
(architecture-audit/11, section 8.1).
"""

from __future__ import annotations

import ast
import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import pytest

from app.db.models import Base
from tests.architecture import processes
from tests.architecture.imports import registers_models
from tests.architecture.source import ROOT, Project

#: Raised in the commit that adds a table, lowered in the one that drops it.
EXPECTED_TABLES = 70

# Runs the file as itself, short of its `__main__` block, then says what the
# imports it made have registered. `Base` alone registers nothing.
PROBE = """
import runpy, sys
runpy.run_path(sys.argv[1], run_name="wasla_registration_probe")
from app.shared.database.base import Base
print("TABLES " + ",".join(sorted(Base.metadata.tables)))
"""

DATABASE_PROCESSES = sorted(processes.database_processes())


def _probe(path: str | Path) -> subprocess.CompletedProcess[str]:
    environment = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "ENVIRONMENT": "test",
        # `app.main` builds its settings as it is imported.
        "JWT_SECRET": secrets.token_urlsafe(48),
    }
    return subprocess.run(  # noqa: S603 - this interpreter, on files of this repository
        [sys.executable, "-c", PROBE, str(path)],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _registered(result: subprocess.CompletedProcess[str]) -> set[str]:
    line = next((line for line in result.stdout.splitlines() if line.startswith("TABLES")), None)
    assert line is not None, f"the process failed before it could be asked:\n{result.stderr}"
    return set(line.removeprefix("TABLES").strip().split(",")) - {""}


@pytest.fixture(scope="module")
def probes() -> Iterator[dict[str, Future[subprocess.CompletedProcess[str]]]]:
    """All of them, a few at a time: each is mostly the wait for its imports."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        yield {path: pool.submit(_probe, ROOT / path) for path in DATABASE_PROCESSES}


def test_the_registry_holds_every_table_the_code_declares() -> None:
    """A model nobody added to `app/db/models/__init__.py` is missing everywhere."""
    declared = {
        str(node.value.value)
        for file in Project.load().files.values()
        for node in ast.walk(file.tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "__tablename__" for t in node.targets)
        and isinstance(node.value, ast.Constant)
    }
    assert set(Base.metadata.tables) == declared
    assert len(declared) == EXPECTED_TABLES


@pytest.mark.parametrize("path", DATABASE_PROCESSES)
def test_a_process_registers_every_table_by_itself(
    path: str, probes: dict[str, Future[subprocess.CompletedProcess[str]]]
) -> None:
    missing = set(Base.metadata.tables) - _registered(probes[path].result())
    assert not missing, (
        f"{path} starts without {len(missing)} of {EXPECTED_TABLES} tables: "
        f"{', '.join(sorted(missing))}. Add `import app.db.models  # noqa: F401`."
    )


@pytest.mark.parametrize("path", DATABASE_PROCESSES)
def test_a_process_imports_the_registry_itself(path: str) -> None:
    """Not by way of some model it uses: that stops working when the model moves."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    assert registers_models(tree), f"{path} must import app.db.models at its top level (R11)."


def test_the_probe_sees_a_process_that_registers_nothing(tmp_path: Path) -> None:
    script = tmp_path / "forgetful.py"
    script.write_text("from app.shared.database.session import Database\n", encoding="utf-8")
    assert _registered(_probe(script)) == set()


def test_every_runnable_file_is_classified() -> None:
    """A new script is a database process until someone writes down that it is not."""
    runnable = processes.runnable()
    assert set(processes.NO_DATABASE) <= set(runnable), "NO_DATABASE names a file that is gone"
    claimed = [
        path
        for path in processes.NO_DATABASE
        if processes.opens_a_session(ast.parse(runnable[path]))
    ]
    assert claimed == [], "these open a session and are listed in NO_DATABASE"
