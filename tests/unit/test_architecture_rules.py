"""R1-R14 hold over `app`, except for the violations written down one by one.

The rules are section 7.4 of architecture-audit/11-target-architecture-validation.md
and the way they are enforced is section 7.6. What they allow today is
`tests/architecture/baseline.json`; `python -m tests.architecture.baseline` prints
the same comparison these tests make.
"""

from __future__ import annotations

import json
from collections import Counter

import pytest

from tests.architecture import baseline
from tests.architecture.imports import ALLOWED
from tests.architecture.ownership import (
    MAP_PATH,
    MODULES,
    SHARED,
    WORKFLOW_PREFIX,
    Ownership,
    UnownedFileError,
)
from tests.architecture.source import Project


@pytest.fixture(scope="module")
def project() -> Project:
    return Project.load()


@pytest.mark.parametrize("rule", baseline.RULES)
def test_a_rule_is_broken_only_where_the_baseline_says(rule: str, project: Project) -> None:
    found = baseline.tally(baseline.RULES[rule](project))
    problems = baseline.compare(rule, found, baseline.load()[rule])
    assert not problems, "\n" + "\n".join(problems)


@pytest.mark.parametrize("rule", baseline.RULES)
def test_a_rules_violations_never_increase(rule: str) -> None:
    """Exact, so that lowering the baseline lowers the ceiling with it."""
    assert baseline.load()[rule].total() == baseline.CEILINGS[rule]


def test_the_baseline_and_its_ceilings_cover_every_rule() -> None:
    every = [f"R{number}" for number in range(1, 15)]
    assert list(baseline.RULES) == list(baseline.load()) == list(baseline.CEILINGS) == every


def test_a_new_violation_and_a_fixed_one_are_both_reported() -> None:
    listed = Counter({"a.py | x": 1, "b.py | y": 2})
    assert baseline.compare("R2", listed, listed) == []
    worse = baseline.compare("R2", Counter({"a.py | x": 2, "b.py | y": 2}), listed)
    assert worse[0] == "NEW    R2 a.py | x (x1)"
    better = baseline.compare("R2", Counter({"a.py | x": 1, "b.py | y": 1}), listed)
    assert better[0] == "FIXED  R2 b.py | y (x1)"


# --- the ownership map -------------------------------------------------------


def test_the_map_owns_exactly_the_files_that_have_not_moved(project: Project) -> None:
    mapped = json.loads(MAP_PATH.read_text(encoding="utf-8"))["files"]
    assert set(mapped) <= set(project.files), "the map names files that are gone"
    for path, file in project.files.items():
        assert file.owner.name, path  # Raises for a file nobody owns.
    moved = [path for path in mapped if path.startswith(("app/modules/", "app/workflows/"))]
    assert moved == [], "a file that has moved is owned by its path; delete its line"


def test_every_symbol_the_map_moves_exists(project: Project) -> None:
    missing: list[str] = []
    for path, symbols in project.ownership.symbols.items():
        file = project.files[path]
        members = {name for name, *_ in file.functions()}
        missing += [
            f"{path}:{symbol}"
            for symbol in symbols
            if symbol not in file.defined and symbol not in members
        ]
    assert missing == []


def test_the_owners_are_the_approved_ones(project: Project) -> None:
    owners = {file.owner.name for file in project.files.values()}
    assert {name for name in owners if name in MODULES} == set(MODULES)
    assert {name for name in owners if name.startswith(WORKFLOW_PREFIX)} == {
        f"{WORKFLOW_PREFIX}{name}"
        for name in (
            "agent_turn",
            "inbound_media",
            "inbound_messages",
            "whatsapp_coexistence",
            "workspace_lifecycle",
        )
    }
    assert owners - set(MODULES) - {SHARED, "bootstrap", "operations", "entry"} == {
        name for name in owners if name.startswith(WORKFLOW_PREFIX)
    }


def test_a_file_nobody_owns_is_an_error() -> None:
    owners = Ownership.load()
    with pytest.raises(UnownedFileError, match=r"app/services/brand_new\.py has no owner"):
        owners.of_file("app/services/brand_new.py")
    assert owners.of_file("app/modules/leads/repositories/lead.py").layer == "repository"
    assert owners.of_file("app/workflows/agent_turn/worker.py").name == "workflows/agent_turn"


def test_the_matrix_is_the_approved_85_pairs_and_only_looks_down() -> None:
    assert tuple(ALLOWED) == MODULES
    assert sum(len(targets) for targets in ALLOWED.values()) == 85
    for module, targets in ALLOWED.items():
        assert all(MODULES.index(target) < MODULES.index(module) for target in targets), module
