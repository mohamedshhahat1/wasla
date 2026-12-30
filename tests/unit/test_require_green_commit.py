"""A release needs every check of its own commit to have passed (ARCH-16)."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.require_green_commit import judge


def _run(
    name: str,
    conclusion: str | None = "success",
    *,
    number: int = 1,
    event: str = "push",
) -> dict[str, Any]:
    return {
        "id": number,
        "name": name,
        "event": event,
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "html_url": f"https://example.test/{number}",
    }


GREEN = [_run("CI"), _run("security")]


def test_a_commit_whose_checks_all_passed_is_released() -> None:
    assert judge(GREEN) == ([], [])
    assert judge([*GREEN, _run("Frontend")]) == ([], [])


@pytest.mark.parametrize("name", ["CI", "security", "Frontend"])
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped"])
def test_any_check_that_did_not_succeed_refuses_it(name: str, conclusion: str) -> None:
    runs = [run for run in GREEN if run["name"] != name] + [_run(name, conclusion)]

    refused, _ = judge(runs)

    assert len(refused) == 1
    assert refused[0].startswith(f"{name}: {conclusion}")


def test_a_commit_nothing_checked_is_not_released() -> None:
    """The tag path before this: no run at all, and it shipped."""
    refused, waiting = judge([])

    assert refused == []
    assert waiting == ["CI: no run yet", "security: no run yet"]


def test_a_running_check_is_waited_for() -> None:
    assert judge([*GREEN, _run("Frontend", None)]) == ([], ["Frontend: in_progress"])


def test_only_the_newest_run_of_a_workflow_counts() -> None:
    rerun_passed = [_run("CI", "failure"), _run("CI", number=2), _run("security")]
    rerun_broke = [_run("CI"), _run("CI", "failure", number=2), _run("security")]

    assert judge(rerun_passed) == ([], [])
    assert judge(rerun_broke)[0]


def test_a_pull_request_run_says_nothing_about_the_commit() -> None:
    """A fork's green pull request is not this repository's check (SEC-01)."""
    refused, waiting = judge([_run("CI", event="pull_request"), _run("security")])

    assert refused == []
    assert waiting == ["CI: no run yet"]


def test_the_release_and_deploy_workflows_are_not_their_own_gate() -> None:
    assert judge([*GREEN, _run("deploy", None)]) == ([], [])
