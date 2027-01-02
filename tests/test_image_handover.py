"""The image that `publish` signs is the one that the `image` job tested."""

import hashlib
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def jobs() -> dict[str, Any]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    found: dict[str, Any] = workflow["jobs"]
    return found


def bash(script: str, folder: Path, **env: str) -> int:
    """Run a step with a `docker` that only notes what it was asked to do."""
    fake = folder / "docker"
    fake.write_text('#!/bin/bash\necho "$1" >> "$RUNNER_TEMP/calls"\necho "$IMAGE@x"\n')
    fake.chmod(0o755)
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        env={
            "PATH": f"{folder}:/usr/bin:/bin",
            "RUNNER_TEMP": str(folder),
            "GITHUB_OUTPUT": str(folder / "output"),
            "GITHUB_STEP_SUMMARY": str(folder / "summary"),
            "GITHUB_ACTOR": "made-up",
            "GITHUB_SHA": "0" * 40,
        }
        | env,
        capture_output=True,
        check=False,
    ).returncode


def test_the_image_is_built_without_a_shared_cache(jobs: dict[str, Any]) -> None:
    # Another workflow run could have filled the cache.
    [setup] = [
        step
        for step in jobs["image"]["steps"]
        if step.get("uses", "").startswith("astral-sh/setup-uv@")
    ]
    assert setup["with"]["enable-cache"] is False


@pytest.mark.parametrize("changed", [False, True])
def test_a_changed_image_is_never_loaded(
    jobs: dict[str, Any], tmp_path: Path, changed: bool
) -> None:
    [output] = jobs["image"].get("outputs", {"none": ""}).items()
    name, value = output
    [save] = [s for s in jobs["image"]["steps"] if f"steps.{s.get('id')}." in value]
    (tmp_path / "image.tar").write_bytes(b"made-up image")
    assert bash(save["run"], tmp_path) == 0
    digest = hashlib.sha256(b"made-up image").hexdigest()
    assert (tmp_path / "output").read_text() == f"{name}={digest}\n"

    [push] = [s for s in jobs["publish"]["steps"] if "docker load" in s.get("run", "")]
    [variable] = [
        key
        for key, text in push["env"].items()
        if text == f"${{{{ needs.image.outputs.{name} }}}}"
    ]
    (tmp_path / "calls").unlink()
    if changed:
        (tmp_path / "image.tar").write_bytes(b"another image")
    env = {variable: digest, "TOKEN": "x", "IMAGE": "ghcr.io/made/up"}
    assert bash(push["run"], tmp_path, **env) != 0
    # The made-up docker gives no real digest, so the step ends after the push.
    assert ((tmp_path / "calls").exists()) is not changed
