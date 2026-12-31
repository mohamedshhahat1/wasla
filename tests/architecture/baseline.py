"""The violations that existed when the rules arrived, one by one.

`baseline.json` maps each rule to its violations and how many times each occurs.
The comparison is exact in both directions: a violation that is not listed fails,
and so does a listed one that no longer exists, so a fix is recorded in the same
commit and can never quietly come back.

    python -m tests.architecture.baseline          # what differs, per rule
    python -m tests.architecture.baseline --prune  # delete what has been fixed

There is no option that adds a violation. Listing a new one means editing the
file by hand *and* raising that rule's number in `CEILINGS`, which is meant to be
noticed in review. The one honest reason is a file that moved: its lines change
address and the number does not change at all.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Final

from tests.architecture import data_access, imports
from tests.architecture.processes import database_processes
from tests.architecture.source import Project, Violation

BASELINE_PATH: Final = Path(__file__).with_name("baseline.json")

RULES: Final[Mapping[str, Callable[[Project], list[Violation]]]] = {
    "R1": imports.r1_shared_knows_no_module,
    "R2": imports.r2_modules_only_look_down,
    "R3": imports.r3_modules_know_no_entry_point,
    "R4": imports.r4_nothing_inside_imports_the_outer_ring,
    "R5": imports.r5_modules_meet_at_public,
    "R6": imports.r6_repositories_are_private,
    "R7": data_access.r7_only_the_owner_writes_a_table,
    "R8": data_access.r8_reads_across_workspaces_are_named,
    "R9": imports.r9_workflows_stand_alone,
    "R10": data_access.r10_transactions_end_where_they_began,
    "R11": lambda _: imports.r11_processes_register_every_table(database_processes()),
    "R12": data_access.r12_settings_are_read_at_the_edge,
    "R13": imports.r13_rules_are_pure,
    "R14": data_access.r14_sql_lives_with_its_owner,
}

#: The most violations each rule may ever have again. Lower it as they go.
CEILINGS: Final[Mapping[str, int]] = {
    "R1": 0,
    "R2": 14,
    "R3": 2,
    "R4": 136,
    "R5": 0,
    "R6": 120,
    "R7": 117,
    "R8": 60,
    "R9": 4,
    "R10": 52,
    "R11": 0,
    "R12": 13,
    "R13": 0,
    "R14": 267,
}


def tally(violations: Iterable[Violation]) -> Counter[str]:
    return Counter(violation.key for violation in violations)


def load(path: Path = BASELINE_PATH) -> dict[str, Counter[str]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    return {rule: Counter(entries) for rule, entries in document.items()}


def save(baseline: Mapping[str, Counter[str]], path: Path = BASELINE_PATH) -> None:
    document = {rule: dict(sorted(entries.items())) for rule, entries in baseline.items()}
    path.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8", newline="\n")


def compare(rule: str, found: Counter[str], listed: Counter[str]) -> list[str]:
    """What to tell someone whose change moved a rule's count; empty is good."""
    new = [f"NEW    {rule} {key} (x{count})" for key, count in sorted((found - listed).items())]
    fixed = [f"FIXED  {rule} {key} (x{count})" for key, count in sorted((listed - found).items())]
    if new:
        new.append(
            f"{rule} is defined in architecture-audit/11-target-architecture-validation.md, 7.4."
        )
    if fixed:
        fixed.append(
            "Fixed violations leave the baseline in the same commit: "
            "python -m tests.architecture.baseline --prune, then lower CEILINGS."
        )
    return new + fixed


def main(argv: list[str]) -> int:
    project, baseline = Project.load(), load()
    problems: list[str] = []
    for rule, check in RULES.items():
        found = tally(check(project))
        if "--prune" in argv:
            baseline[rule] &= found
        problems += compare(rule, found, baseline[rule])
        sys.stdout.write(f"{rule:>4} {found.total():>4}  (ceiling {CEILINGS[rule]})\n")
    if "--prune" in argv:
        save(baseline)
    sys.stdout.write("\n".join(problems) + "\n" if problems else "baseline is exact\n")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
