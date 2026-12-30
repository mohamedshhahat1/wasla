"""The delivery pipeline's invariants, read from the workflows themselves.

Workflow YAML is the one part of this project nothing else checks: it is not
imported, not typed, and a mistake in it is found by a broken release rather
than by a failing build. These tests are cheap and they pin the handful of
properties that would be expensive to get wrong.

They deliberately assert *rules*, not contents. "The deploy workflow refuses a
failed CI run" survives renaming a step; "step 4 is called Build and push" does
not, and a test that breaks on every edit is one somebody deletes.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import require_green_commit

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _load(name: str) -> dict[Any, Any]:
    """One workflow document.

    The key type is `Any` rather than `str` for one specific reason: YAML's
    `on:` is parsed by PyYAML as the boolean `True`, and this file reads it.
    """
    with (WORKFLOWS / name).open(encoding="utf-8") as handle:
        document: dict[Any, Any] = yaml.safe_load(handle)
        return document


def _steps(workflow: dict[Any, Any], job: str) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = workflow["jobs"][job]["steps"]
    return steps


def _text(value: object) -> str:
    rendered: str = yaml.safe_dump(value)
    return rendered


@pytest.mark.parametrize("name", ["ci.yml", "security.yml", "deploy.yml"])
def test_every_workflow_parses(name: str) -> None:
    """A workflow that does not parse does not run, and GitHub reports that
    quietly enough to miss."""
    workflow = _load(name)

    assert workflow["jobs"], f"{name} declares no jobs"


@pytest.mark.parametrize("name", ["ci.yml", "security.yml", "deploy.yml"])
def test_every_workflow_declares_its_permissions(name: str) -> None:
    """The default token is broad. Every workflow narrows it, so a compromised
    action cannot do more than the workflow needs."""
    workflow = _load(name)

    assert "permissions" in workflow, f"{name} does not narrow its token"


def test_deployment_waits_for_ci_rather_than_repeating_it() -> None:
    """ "Do not deploy if tests fail" as a dependency, not a second copy of the
    test job that could drift from the first."""
    deploy = _load("deploy.yml")
    # `on` is parsed by PyYAML as the boolean True.
    triggers = deploy[True]

    assert "workflow_run" in triggers
    assert triggers["workflow_run"]["workflows"] == ["CI"]
    assert triggers["workflow_run"]["branches"] == ["main"]


def test_a_failed_ci_run_publishes_nothing() -> None:
    condition = _load("deploy.yml")["jobs"]["publish"]["if"]

    assert "conclusion == 'success'" in condition


def test_no_release_path_skips_the_commit_s_own_checks() -> None:
    """ARCH-16: a tag and a manual run used to publish and deploy untested code."""
    jobs = _load("deploy.yml")["jobs"]

    assert "scripts.require_green_commit" in _text(jobs["verify"])
    assert jobs["publish"]["needs"] == "verify"
    assert jobs["deploy"]["needs"] == "publish"
    for name in ("publish", "deploy"):
        assert "always()" not in jobs[name]["if"], f"{name} would run past a refusal"

    names = {_load(f)["name"] for f in ("ci.yml", "security.yml", "frontend.yml")}
    assert names == {*require_green_commit.REQUIRED, *require_green_commit.WHEN_PRESENT}


def test_the_deployment_ships_every_file_production_mounts() -> None:
    """ARCH-04: the monitoring folder stayed behind, and Compose refuses to start
    a stack whose secret file is absent."""
    compose = (WORKFLOWS.parents[1] / "docker-compose.prod.yml").read_text(encoding="utf-8")
    ship = next(
        str(step["run"])
        for step in _steps(_load("deploy.yml"), "deploy")
        if step.get("name") == "Ship the deployment files"
    )
    mounted = set(re.findall(r"\./((?:deploy|nginx)/[^:}\s]+)", compose))

    assert {path.split("/")[0] for path in mounted} == {"deploy", "nginx"}
    for path in mounted:
        assert (WORKFLOWS.parents[1] / path).exists(), path
        folder = path.rsplit("/", 1)[0]
        assert re.search(rf"^\s*{re.escape(folder)} \\$", ship, re.M), f"{folder} is not shipped"


def test_a_release_never_writes_the_host_s_certificate_directives() -> None:
    """ARCH-05: TLS was an edit to nginx.conf, and the next deploy undid it."""
    deploy = _text(_steps(_load("deploy.yml"), "deploy"))
    proxy = (WORKFLOWS.parents[1] / "nginx" / "nginx.conf").read_text(encoding="utf-8")

    assert "tls" not in deploy.replace("tls.conf.example", "")
    assert "include /etc/nginx/wasla-tls/*.conf;" in proxy
    assert "ssl_certificate" not in proxy


def test_the_backup_unit_runs_where_the_deployment_puts_the_stack() -> None:
    unit = (WORKFLOWS.parents[1] / "deploy/systemd/wasla-backup.service").read_text("utf-8")
    default = re.search(
        r"DEPLOY_PATH \|\| '([^']+)'", _text(_load("deploy.yml")).replace("''", "'")
    )

    assert default is not None
    assert f"WorkingDirectory={default.group(1)}\n" in unit


def test_publishing_checks_out_the_commit_ci_verified() -> None:
    """Between CI finishing and this starting, main may have moved. Publishing
    the branch head would ship a commit no test ever saw."""
    checkout = next(
        step
        for step in _steps(_load("deploy.yml"), "publish")
        if str(step.get("uses", "")).startswith("actions/checkout")
    )

    assert "workflow_run.head_sha" in checkout["with"]["ref"]


def test_the_deployed_image_is_named_by_digest() -> None:
    """A tag can be moved; a digest is the image that was built and scanned."""
    publish = _load("deploy.yml")["jobs"]["publish"]

    assert "@${{ steps.build.outputs.digest }}" in _text(publish) or "DIGEST" in _text(publish)
    assert "digest" in publish["outputs"]["image"] or "reference" in _text(publish["outputs"])


def test_the_published_image_is_scanned() -> None:
    steps = _text(_steps(_load("deploy.yml"), "publish"))

    assert "trivy-action" in steps


def test_a_deployment_without_a_target_fails_rather_than_pretending() -> None:
    """A workflow that "succeeds" without touching a server is worse than one
    that fails: the green tick is read as "it shipped"."""
    steps = _text(_steps(_load("deploy.yml"), "deploy"))

    assert "No deployment target configured" in steps
    assert "exit 1" in steps


def test_the_deploy_host_key_is_pinned() -> None:
    """Trusting an unknown host on first connection is how a deploy ends up
    talking to somebody else's server."""
    steps = _text(_steps(_load("deploy.yml"), "deploy"))

    assert "known_hosts" in steps
    assert "StrictHostKeyChecking=no" not in steps


def test_migrations_run_before_the_new_version_serves() -> None:
    steps = _text(_steps(_load("deploy.yml"), "deploy"))
    migrate = steps.index("run --rm migrate")
    start = steps.index("up -d --wait")

    assert migrate < start, "the new version would serve against an unmigrated schema"


def test_the_deployment_is_verified_rather_than_assumed() -> None:
    """A deployment is finished when the thing it started answers, not when the
    command that started it exits zero.

    This used to assert `"/health/ready" in steps`, which certified a string
    and not a property - and the command containing that string could not fail,
    because it asked nginx on port 80 and a 301 exits zero under `curl -f`
    (F-8). What the gate actually does is now proven by executing it:
    `tests/unit/test_readiness_gate.py` runs the script against a stub serving
    a redirect, a 503, a refused connection, a 200 that is not this endpoint,
    and a real ready response.

    What is left here is the part that belongs to the *pipeline* rather than to
    the script: that the gate exists, that it asks the application rather than
    the proxy, and that it runs after the new version is up.
    """
    steps = _text(_steps(_load("deploy.yml"), "deploy"))

    assert "check_readiness.sh" in steps
    assert "exec -T api" in steps
    assert "http://127.0.0.1/health/ready" not in steps, "that is nginx, and it answers 301"
    assert steps.index("up -d --wait") < steps.index("check_readiness.sh")


# A literal that is unmistakably a throwaway. CI needs *a* JWT secret to start
# the application with, and generating one per run would make a failing build
# harder to reproduce. It is tolerable only because it says what it is.
CI_ONLY_VALUES = ("continuous-integration-secret-value-not-for-deployment",)


def test_the_deployment_workflows_write_no_credential_literally() -> None:
    """Every credential on the path to a server is a reference to a secret. A
    literal would be in the git history for good.

    Scoped to the workflows that reach outside the runner rather than applied to
    all three: CI legitimately hardcodes a throwaway to boot the application
    with, and a rule that forbade that outright would be worked around instead
    of obeyed. The value it uses is pinned by the test below.
    """
    for name in ("deploy.yml", "security.yml"):
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or "=" not in stripped:
                continue
            assigned, _, value = stripped.partition("=")
            # A bare NAME=value, optionally introduced by `export` or docker's
            # `-e`. Anything else on the line is shell logic rather than an
            # assignment, and reading it as one produces noise.
            assigned = re.sub(r"^(export|-e)\s+", "", assigned.strip())
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", assigned):
                continue
            hints = ("secret", "token", "password", "_key")
            if not any(hint in assigned.lower() for hint in hints):
                continue
            assert (
                "${{" in value or not value.strip()
            ), f"{name} may assign a literal credential: {stripped}"


def test_every_ci_jwt_secret_is_generated_or_announces_itself() -> None:
    """Two assignment forms, and they now answer to different rules.

    The pytest job sets `JWT_SECRET:` as YAML env and runs as `ENVIRONMENT=test`,
    the one environment exempt from the signing-key rule; its literal is allowed
    because it says out loud that it is not for deployment, which is what stops
    it being copied somewhere that matters.

    The container smoke test passes `JWT_SECRET=` as a docker argument and boots
    as `staging`, which the settings validator now holds to the same rule as
    production. That one must be generated per run - a written-down value would
    fail the check and teach the wrong habit at once.
    """
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")

    assignments = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or "JWT_SECRET" not in stripped:
            continue
        # Trailing line-continuation backslashes belong to the shell, not to
        # the value, so they are trimmed before the value is judged.
        match = re.search(r"JWT_SECRET\s*[:=]\s*(.+?)\s*\\?$", stripped)
        if match:
            assignments.append((stripped, match.group(1).strip().strip('"')))

    assert assignments, "CI no longer sets a JWT secret; this guard needs updating"

    generated = [value for _, value in assignments if value.startswith("$")]
    assert generated, (
        "no CI job generates its JWT secret any more. The container smoke test "
        "runs as staging, which must not boot on a value from the repository."
    )

    for line, value in assignments:
        if value.startswith("$") or "${{" in value:
            continue
        assert any(
            allowed in value for allowed in CI_ONLY_VALUES
        ), f"an unrecognised literal secret appeared in ci.yml: {line}"


def test_the_security_workflow_scans_dependencies_secrets_and_the_image() -> None:
    """All three, because they fail differently: a vulnerable dependency, a
    leaked credential, and a base image nobody has rebuilt."""
    jobs = _load("security.yml")["jobs"]

    assert set(jobs) == {"auth-regressions", "dependencies", "secrets", "image"}
    assert "WASLA_SECURITY_TESTS" in _text(jobs["auth-regressions"])
    assert "pip-audit" in _text(jobs["dependencies"])
    assert "gitleaks" in _text(jobs["secrets"])
    assert "trivy-action" in _text(jobs["image"])


def test_every_pushed_branch_is_scanned() -> None:
    """ARCH-07: the scan watched `main` while the work happened elsewhere."""
    triggers = _load("security.yml")[True]

    assert triggers["push"] == {"branches": ["**"]}
    assert "schedule" in triggers


def test_the_secret_allowlist_suppresses_values_and_never_a_class() -> None:
    """F-9. Nineteen standing false positives, and the branch red on its own gate.

    The cost of that is not the red tick. A scanner with standing false
    positives is a scanner a team learns to skip, and the next real finding is
    skipped with it - which is why the config's own header already says "A real
    secret must be rotated, never allowlisted."

    The fix had to close nineteen findings without closing anything else, and
    the two easy ways to do it are the two that must not happen: allowlisting
    `tests/` as a path, or allowlisting a rule. Either would have made a real
    key committed into a fixture invisible, and a fixture is exactly where one
    gets committed.

    So this pins the *shape* of the allowlist rather than its contents. Every
    entry must be a value, and every path entry must name a single file. A
    directory, a wildcard over a tree, or a rule id would all be caught here.

    The proof that the values are narrow enough is a control run rather than an
    assertion: a live-shaped Paymob key with no fake marker, committed into
    `tests/` under the very rule the fixtures trip, is still reported.
    """
    config = tomllib.loads((WORKFLOWS.parents[1] / ".gitleaks.toml").read_text(encoding="utf-8"))
    allowlist = config["allowlist"]

    assert allowlist["regexes"], "an empty allowlist would pass every check below"

    # No rule is switched off, anywhere.
    assert "rules" not in config
    assert "disabledRules" not in config.get("extend", {})
    assert config["extend"]["useDefault"] is True

    # Every path is one file, anchored at both ends. `^tests/` or `.*` would
    # close the finding and open the hole.
    for path in allowlist.get("paths", []):
        assert path.startswith("^") and path.endswith("$"), f"{path} is not anchored"
        assert not path.strip("^$").endswith("/"), f"{path} is a tree, not a file"

    # And every regex is a value rather than a wildcard dressed as one: it must
    # carry a run of at least six literal characters, so a pattern that would
    # match a real secret cannot be written without saying which one.
    for regex in allowlist["regexes"]:
        assert ".*" not in regex and ".+" not in regex, f"{regex} is a wildcard"
        literals = re.findall(r"[A-Za-z0-9_-]{6,}", regex)
        assert literals, f"{regex} has no literal long enough to be specific"


def test_a_pull_request_is_not_failed_by_an_unfixable_finding() -> None:
    """A gate nobody can pass is a gate people learn to bypass. Unfixable
    findings are reported by the second scan, which never fails."""
    image_job = _load("security.yml")["jobs"]["image"]
    scans = [step for step in image_job["steps"] if "trivy" in str(step.get("uses", ""))]

    blocking = [step for step in scans if step["with"]["exit-code"] == "1"]
    reporting = [step for step in scans if step["with"]["exit-code"] == "0"]

    assert len(blocking) == 1
    assert blocking[0]["with"]["ignore-unfixed"] is True
    assert len(reporting) == 1
    assert reporting[0]["with"]["ignore-unfixed"] is False


def test_the_security_scan_installs_and_audits_what_the_image_ships() -> None:
    """RGM-21: the scan once resolved pyproject.toml afresh and audited that day's
    versions - 36 of 64 packages were not the lock's, and none of the 24
    advisories in the image were reported. Every job that installs Python
    packages installs both locks by hash first and checks the result before it
    audits or tests anything; the dependency job audits the locks themselves."""
    jobs = _load("security.yml")["jobs"]
    installing = [name for name, job in jobs.items() if "pip install" in _text(job)]
    assert set(installing) == {"auth-regressions", "dependencies"}
    for name in installing:
        runs = [str(step.get("run", "")) for step in _steps(_load("security.yml"), name)]
        locked = next(i for i, run in enumerate(runs) if "--require-hashes" in run)
        assert (
            "-r requirements.lock -r requirements-build.lock -r requirements-dev.lock"
            in runs[locked]
        ), name
        project = next(i for i, run in enumerate(runs) if "pip install --no-deps -e ." in run)
        guard = next(i for i, run in enumerate(runs) if "scripts.check_installed_lock" in run)
        checked = next(i for i, run in enumerate(runs) if "pip check" in run)
        first_use = next(i for i, run in enumerate(runs) if 'pip-audit"' in run or "pytest" in run)
        assert locked <= project <= guard <= checked < first_use, (name, runs)
        assert not any(re.search(r'pip install "?\.\[dev\]', run) for run in runs), name
    audits = [str(s.get("run", "")) for s in _steps(_load("security.yml"), "dependencies")]
    lock_audit = [run for run in audits if "pip-audit" in run and "-r requirements.lock" in run]
    assert lock_audit and "-r requirements-build.lock" in lock_audit[0]
    assert "--no-deps" in lock_audit[0]


# --- CI's sharded test runs ---------------------------------------------------
#
# The model-built suite and the migration-built integration/e2e suite were one
# pytest process each; they are matrix jobs now, split by
# `scripts/ci_shards.py`. Sharding is only a speed-up if it changes nothing
# else, so these pin what the single runs guaranteed: the same roots, the same
# two deselections and nothing more, a skip gate on every shard's own output,
# the media gate where the store is, coverage over the whole suite, and a
# completeness check that every collected test ran exactly once.

#: The only tests either run leaves out, both for the kept-data session.
KEPT_ONLY = {
    "tests/integration/test_ai_invariants.py::test_a_kept_run_really_had_something_to_sweep",
    "tests/integration/test_tool_invariants.py::test_a_kept_run_really_had_something_to_sweep",
}

#: Sharded job -> the `scripts.ci_shards` suite it runs.
SHARDED = {"tests": "model", "migration-suites": "migrations"}


def _ci_jobs() -> dict[str, Any]:
    jobs: dict[str, Any] = _load("ci.yml")["jobs"]
    return jobs


def _run_of(job: str, needle: str) -> tuple[int, str]:
    runs = [str(step.get("run", "")) for step in _steps(_load("ci.yml"), job)]
    index = next(i for i, run in enumerate(runs) if needle in run)
    return index, runs[index]


def _deselected(text: str) -> set[str]:
    return set(re.findall(r"--deselect\s+(\S+)", text))


@pytest.mark.parametrize(("job", "suite"), sorted(SHARDED.items()))
def test_each_shard_runs_its_files_and_nothing_else(job: str, suite: str) -> None:
    spec = _ci_jobs()[job]
    shards = spec["strategy"]["matrix"]["shard"]
    assert shards == list(range(1, len(shards) + 1)), "shards are numbered 1..N"
    assert len(shards) > 1
    assert spec["strategy"]["fail-fast"] is False

    _index, run = _run_of(job, "pytest ")
    assert f"scripts.ci_shards files --suite {suite}" in run
    assert "--shards ${{ strategy.job-total }} --index ${{ matrix.shard }}" in run
    pytest_call = run[run.index("pytest ") :].split("|")[0]
    assert pytest_call.split()[-1] == "$FILES", "the shard's files are its only roots"
    assert "-k " not in pytest_call and " -m " not in pytest_call
    assert _deselected(pytest_call) == KEPT_ONLY
    assert "--junitxml=reports/" in pytest_call
    assert "| tee /tmp/pytest.txt" in run and "pipefail" in run


@pytest.mark.parametrize("job", sorted(SHARDED))
def test_every_shard_gates_its_own_skips(job: str) -> None:
    tests_at, _ = _run_of(job, "pytest ")
    gate_at, gate = _run_of(job, 'grep -E "^SKIPPED" /tmp/pytest.txt')
    assert gate_at > tests_at
    assert "exit 1" in gate


def _allowed_skips(job: str) -> list[str]:
    _, gate = _run_of(job, 'grep -E "^SKIPPED" /tmp/pytest.txt')
    allowed = re.search(r'grep -vE "([^"]+)"', gate)
    assert allowed is not None
    return allowed.group(1).split("|")


def test_the_model_shards_allow_only_the_skips_written_down() -> None:
    assert _allowed_skips("tests") == [
        "real-provider tests are opt-in",
        "the model declined to call a tool",
        "schema parity is only meaningful against a migration-built database",
        "the old-pgvector lane is opt-in",
    ]


def test_the_migration_shards_allow_only_what_the_single_run_skipped() -> None:
    """That run had no gate. When it was split, it skipped for exactly two
    reasons (CI run 44146445974): 73 media tests, because this job starts no
    object store - they run, gated, in the model-built shards - and the opt-in
    old-pgvector lane. Those two and nothing else; in particular not the
    schema-parity skip, which here would mean the migration-built schema was
    never built."""
    assert _allowed_skips("migration-suites") == [
        "No object store configured",
        "the old-pgvector lane is opt-in",
    ]


def test_the_model_shards_keep_coverage_the_store_and_the_media_gate() -> None:
    job = _ci_jobs()["tests"]
    tests_at, run = _run_of("tests", "pytest ")
    assert "--cov=app" in run
    env = job["env"]
    assert {"TEST_S3_ENDPOINT_URL", "WASLA_TEST_TMPFS", "TEST_DATABASE_URL"} <= set(env)
    media_at, media = _run_of("tests", "tests/integration/test_object_store.py")
    assert media_at > tests_at and "No object store configured" in media
    assert "WASLA_TEST_SCHEMA" not in env, "the model-built run must build from the models"


def test_the_migration_shards_build_their_schema_from_migrations() -> None:
    assert _ci_jobs()["migration-suites"]["env"]["WASLA_TEST_SCHEMA"] == "migrations"


def test_the_kept_data_sweep_and_the_parity_check_stay_one_unsharded_session() -> None:
    """The sweep checks what earlier suites in *its own* session kept; split, it
    would sweep a fraction and still pass."""
    job = _ci_jobs()["migration-parity"]
    assert "strategy" not in job
    assert job["env"]["WASLA_TEST_SCHEMA"] == "migrations"
    runs = _text(job["steps"])
    assert "WASLA_TEST_KEEP_AI_DATA" in runs
    assert "tests/integration/test_schema_parity.py" in runs
    assert "ci_shards" not in runs


def test_migrations_still_apply_revert_reapply_and_match_the_models() -> None:
    runs = _text(_steps(_load("ci.yml"), "migrations"))
    for command in (
        "create_app()",
        "alembic upgrade head",
        "alembic downgrade base",
        "python -m scripts.db_preflight verify",
        "alembic check",
    ):
        assert command in runs, command


def test_coverage_and_completeness_are_judged_over_every_shard() -> None:
    job = _ci_jobs()["coverage"]
    assert set(job["needs"]) == set(SHARDED), "it must wait for every shard"
    runs = [str(step.get("run", "")) for step in job["steps"]]
    verify = next(run for run in runs if "scripts.ci_shards verify" in run)
    calls = verify.split("python -m scripts.ci_shards verify")[1:]
    assert sorted(call.split()[1] for call in calls) == sorted(SHARDED.values())
    for call in calls:
        assert _deselected(call) == KEPT_ONLY, call
    combine = next(run for run in runs if "coverage combine" in run)
    assert "shards/model/" in combine and "coverage report -m" in combine
    downloads = [s for s in job["steps"] if "download-artifact" in str(s.get("uses", ""))]
    assert {s["with"]["pattern"] for s in downloads} == {"shard-model-*", "shard-migrations-*"}


def test_every_shard_uploads_what_the_coverage_job_reads() -> None:
    for job, suite in SHARDED.items():
        steps = _steps(_load("ci.yml"), job)
        uploads = [s for s in steps if "upload-artifact" in str(s.get("uses", ""))]
        assert len(uploads) == 1, job
        assert uploads[0]["with"]["name"] == f"shard-{suite}-${{{{ matrix.shard }}}}"
        assert uploads[0]["with"]["path"] == "reports/"
    tests = next(s for s in _steps(_load("ci.yml"), "tests") if "--cov" in str(s.get("run", "")))
    assert tests["env"]["COVERAGE_FILE"] == "reports/model-${{ matrix.shard }}.coverage"


def test_the_splitter_sees_every_file_pytest_would_collect() -> None:
    """`scripts/ci_shards.py` finds test files by pytest's default rule. If the
    rule or the roots changed, the splitter would stop matching what an
    unsharded run collects - CI's completeness check would catch it, but only
    after a push."""
    root = WORKFLOWS.parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    options = project["tool"]["pytest"]["ini_options"]
    assert options["testpaths"] == ["tests"]
    assert "python_files" not in options
    assert not list((root / "tests").rglob("*_test.py"))


def test_every_ci_job_that_installs_python_installs_the_lock_first() -> None:
    """RGM-21's rule, for ci.yml: a new shard job must not be where it is lost."""
    for name, job in _ci_jobs().items():
        runs = [str(step.get("run", "")) for step in job.get("steps", [])]
        if not any("pip install" in run for run in runs):
            continue
        locked = next(i for i, run in enumerate(runs) if "--require-hashes" in run)
        assert (
            "-r requirements.lock -r requirements-build.lock -r requirements-dev.lock"
            in runs[locked]
        ), name
        guard = next(i for i, run in enumerate(runs) if "scripts.check_installed_lock" in run)
        assert "requirements-dev.lock" in runs[guard], name
        first_use = next(
            i
            for i, run in enumerate(runs)
            if any(tool in run for tool in ("pytest", "coverage", "alembic", "ruff"))
        )
        assert locked < guard < first_use, name
