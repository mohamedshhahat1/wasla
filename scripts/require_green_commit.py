"""Refuse to release a commit whose own checks did not all pass (ARCH-16).

`deploy.yml` waited for CI on a push to `main` and for nothing at all on a tag
or a manual run, so a commit no test had passed could reach production. This is
its first job on every path: it reads the push-triggered workflow runs GitHub
recorded for the exact commit and requires each one to have succeeded.

`CI` and `security` must exist. `Frontend` runs only when the frontend changed,
so its absence is accepted and its failure is not.

    python -m scripts.require_green_commit <sha>

Needs `GITHUB_REPOSITORY`, and `GH_TOKEN` with `actions: read`. Standard
library and the `gh` CLI only: it runs before anything is installed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from typing import Any, Final

REQUIRED: Final = ("CI", "security")
WHEN_PRESENT: Final = ("Frontend",)

#: Longer than the frontend's end-to-end jobs, the slowest thing waited for.
WAIT_SECONDS: Final = 60 * 60
POLL_SECONDS: Final = 30


def judge(runs: Sequence[Mapping[str, Any]]) -> tuple[list[str], list[str]]:
    """What refuses this commit, and what is still being waited for.

    Only the newest run of each workflow counts: a re-run after a flake is the
    current answer, and so is a re-run that broke what had passed.
    """
    newest: dict[str, Mapping[str, Any]] = {}
    for run in runs:
        name = str(run["name"])
        if run["event"] != "push" or name not in REQUIRED + WHEN_PRESENT:
            continue
        if name not in newest or run["id"] > newest[name]["id"]:
            newest[name] = run

    refused: list[str] = []
    waiting = [f"{name}: no run yet" for name in REQUIRED if name not in newest]
    for name, run in sorted(newest.items()):
        if run["status"] != "completed":
            waiting.append(f"{name}: {run['status']}")
        elif run["conclusion"] != "success":
            refused.append(f"{name}: {run['conclusion']} {run['html_url']}")
    return refused, waiting


def _runs(repository: str, commit: str) -> list[dict[str, Any]]:
    answer = subprocess.run(  # noqa: S603 - fixed program, no shell
        [  # noqa: S607 - gh is on the runner's PATH
            "gh",
            "api",
            f"repos/{repository}/actions/runs?head_sha={commit}&event=push&per_page=100",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    runs: list[dict[str, Any]] = json.loads(answer.stdout)["workflow_runs"]
    return runs


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m scripts.require_green_commit <sha>", file=sys.stderr)  # noqa: T201
        return 2
    commit = argv[0]
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        refused, waiting = judge(_runs(os.environ["GITHUB_REPOSITORY"], commit))
        if refused:
            print(f"{commit} may not be released:", *refused, sep="\n  ")  # noqa: T201
            return 1
        if not waiting:
            print(f"{commit}: every check passed")  # noqa: T201
            return 0
        if time.monotonic() >= deadline:
            print(f"{commit} never finished its checks:", *waiting, sep="\n  ")  # noqa: T201
            return 1
        print("waiting:", *waiting, sep="\n  ", flush=True)  # noqa: T201
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
