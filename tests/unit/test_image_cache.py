"""The image that ships is never built from a cached `apt-get upgrade` (RGM-27)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[2]


def _builds(workflow: str) -> list[dict[str, Any]]:
    text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    return [
        step["with"]
        for job in yaml.safe_load(text)["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("docker/build-push-action@")
    ]


@pytest.mark.parametrize("workflow", ["deploy.yml", "security.yml"])
def test_the_stage_that_upgrades_packages_is_built_afresh(workflow: str) -> None:
    builds = _builds(workflow)
    assert builds
    for build in builds:
        assert build["target"] == build["no-cache-filters"] == "runtime"


def test_that_stage_is_the_one_that_upgrades() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "apt-get upgrade -y" in dockerfile.split(" AS runtime", 1)[1]
