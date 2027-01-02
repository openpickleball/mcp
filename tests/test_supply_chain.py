"""What runs in CI and in the image is pinned, locked, and explained."""

import hashlib
import json
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())
DOCKERFILE = (ROOT / "Dockerfile").read_text()
CONFORMANCE = ROOT / "conformance"

each_workflow = pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)


def tracked(pattern: str) -> list[Path]:
    found = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", pattern],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return [ROOT / name for name in found.stdout.splitlines()]


def jobs(path: Path) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = yaml.safe_load(path.read_text())["jobs"]
    return found


def test_the_workflows_are_all_here() -> None:
    names = [path.stem for path in WORKFLOWS]
    assert names == ["audit", "ci", "dco", "deploy", "pull-request", "secrets"]
    assert set(jobs(ROOT / ".github/workflows/ci.yml")) == {
        "lint",
        "types",
        "test",
        "conformance",
        "image",
        "publish",
    }


@each_workflow
def test_every_action_is_pinned_to_a_commit_with_its_version(path: Path) -> None:
    lines = re.findall(r"^\s*(?:- )?uses:\s*(.+)$", path.read_text(), re.MULTILINE)
    for line in lines:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", line), line


@each_workflow
def test_only_publishing_can_write(path: Path) -> None:
    workflow = yaml.safe_load(path.read_text())
    assert set(workflow["permissions"].values()) == {"read"}
    writes = {
        name: job["permissions"]
        for name, job in workflow["jobs"].items()
        if "permissions" in job
    }
    expected = {
        "publish": {
            "contents": "read",
            "packages": "write",
            "id-token": "write",
            "attestations": "write",
        }
    }
    assert writes == (expected if path.name == "ci.yml" else {})


@each_workflow
def test_no_value_is_written_into_a_script(path: Path) -> None:
    # A value in the text of a script is run as code. It goes through env.
    for job in jobs(path).values():
        for step in job.get("steps", []):
            assert "${{" not in step.get("run", "")


def triggers(path: Path) -> dict[str, Any]:
    # YAML reads the key "on" as true.
    found: dict[str, Any] = yaml.safe_load(path.read_text())[True]
    return found


CI = ROOT / ".github/workflows/ci.yml"
DEPLOY = ROOT / ".github/workflows/deploy.yml"
ONLY_ON_MAIN = "github.event_name == 'push' && github.ref == 'refs/heads/main'"


def test_an_image_is_published_only_from_main_after_every_check() -> None:
    found = jobs(CI)
    publish = found.pop("publish")
    assert publish["if"] == ONLY_ON_MAIN
    assert set(publish["needs"]) == set(found)
    # It has a token that writes, so it runs nothing from the repository.
    used = [step["uses"].split("@")[0] for step in publish["steps"] if "uses" in step]
    assert used == ["actions/download-artifact", "actions/attest"]
    scripts = "".join(step.get("run", "") for step in publish["steps"])
    assert "docker run" not in scripts
    assert "docker build" not in scripts
    [upload] = [
        step
        for step in found["image"]["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    ]
    assert upload["if"] == ONLY_ON_MAIN
    assert upload["with"]["retention-days"] == 1


def test_a_deploy_starts_only_by_hand_and_waits_for_a_person() -> None:
    assert set(triggers(DEPLOY)) == {"workflow_dispatch"}
    found = jobs(DEPLOY)
    assert set(found) == {"check", "deploy"}
    # GitHub makes an environment without protection when a job first names it.
    # So the job that checks the protection comes first and names none.
    assert "environment" not in found["check"]
    assert "secrets." not in str(found["check"])
    assert found["deploy"]["needs"] == "check"
    assert found["deploy"]["environment"] == "production"
    assert found["deploy"]["concurrency"]["cancel-in-progress"] is False
    for job in found.values():
        assert "if" not in job
        assert "continue-on-error" not in str(job)


def test_the_reviewer_sees_the_commit() -> None:
    assert yaml.safe_load(DEPLOY.read_text())["run-name"].endswith(
        "${{ inputs.commit }}"
    )
    steps = jobs(DEPLOY)["check"]["steps"]
    [step] = [step for step in steps if "GITHUB_STEP_SUMMARY" in step.get("run", "")]
    summary = step["run"][step["run"].rindex("{\n") :]
    assert "/commit/$COMMIT" in summary
    assert "$IMAGE@$digest" in summary


@pytest.mark.parametrize(
    "command",
    [
        "git merge-base --is-ancestor",
        "python3 scripts/check_environment.py",
        "gh attestation verify",
    ],
)
def test_a_deploy_is_checked_before_it_can_use_the_environment(command: str) -> None:
    # The job with the environment needs this one.
    steps = jobs(DEPLOY)["check"]["steps"]
    found = [
        line
        for step in steps
        for line in step.get("run", "").splitlines()
        if line.strip().startswith(command)
    ]
    assert len(found) == 1
    # Nothing may hide that a check failed.
    assert "|| " not in "".join(step.get("run", "") for step in steps)


def test_the_first_check_of_a_deploy_is_the_branch() -> None:
    first = jobs(DEPLOY)["check"]["steps"][0]
    assert first["env"]["REF"] == "${{ github.ref }}"
    assert 'test "$REF" = refs/heads/main' in first["run"]


def test_a_deploy_installs_the_one_doctl_action_that_is_allowed() -> None:
    # The organization allows only this commit, so another one could not run.
    [step] = [
        step
        for step in jobs(DEPLOY)["deploy"]["steps"]
        if step.get("uses", "").startswith("digitalocean/")
    ]
    sha = "3cb3953159719656269e044e0e24ca16dd2a690f"
    assert step["uses"] == f"digitalocean/action-doctl@{sha}"
    assert step["with"]["no_auth"] is True
    assert re.fullmatch(r"\d+\.\d+\.\d+", step["with"]["version"])


@each_workflow
def test_a_workflow_always_runs_and_always_ends(path: Path) -> None:
    text = path.read_text()
    assert not re.search(r"^\s*paths(-ignore)?:", text, re.MULTILINE)
    assert "pull_request_target" not in text
    for job in jobs(path).values():
        # A shared workflow sets its own limit.
        assert "uses" in job or job["timeout-minutes"] <= 30
        for step in job.get("steps", []):
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False


@each_workflow
def test_a_run_cannot_cancel_that_of_another_pull_request(path: Path) -> None:
    # Two forks can use the same branch name.
    for group in re.findall(r"^\s*group:.*", path.read_text(), re.MULTILINE):
        assert "head_ref" not in group
        assert "github.ref" in group


@pytest.mark.parametrize(
    "path", [*WORKFLOWS, ROOT / "Dockerfile"], ids=lambda path: path.name
)
def test_every_install_uses_the_lock(path: Path) -> None:
    text = re.sub(r"\\\n", " ", path.read_text())
    commands = [line for line in text.splitlines() if not line.strip().startswith("#")]
    for line in commands:
        if "uv sync" in line:
            assert "--locked" in line, line
        assert not re.search(r"\bnpm (install|i)\b|\bnpx\b|\bpip install\b", line), line
        if "npm ci" in line:
            assert "--ignore-scripts" in line, line


def test_the_shared_workflows_and_the_hook_are_one_release() -> None:
    texts = [path.read_text() for path in WORKFLOWS]
    pins = re.findall(r"openpickleball/\.github/\S+@(\S+)", "\n".join(texts))
    hooks = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())["repos"]
    [hook] = [repo["rev"] for repo in hooks if "openpickleball" in repo["repo"]]
    assert len(pins) == 2
    assert set(pins) == {hook}


def test_the_dockerfile_loads_no_other_syntax() -> None:
    # This comment makes Docker download an image and build with it.
    assert not re.search(r"^#\s*syntax\s*=", DOCKERFILE, re.MULTILINE | re.IGNORECASE)


def test_the_images_are_pinned_by_digest() -> None:
    images = re.findall(r"^FROM (\S+)", DOCKERFILE, re.MULTILINE)
    assert len(images) == 3
    for image in images:
        assert re.fullmatch(r"[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}", image), image
    assert len({image for image in images if image.startswith("python:")}) == 1


def test_there_is_one_python_version() -> None:
    version = (ROOT / ".python-version").read_text().strip()
    assert set(re.findall(r"python:?(\d+\.\d+)", DOCKERFILE)) == {version}
    assert PROJECT["project"]["requires-python"] == f">={version}"
    assert PROJECT["tool"]["mypy"]["python_version"] == version
    assert PROJECT["tool"]["ruff"]["target-version"] == f"py{version.replace('.', '')}"


def test_the_conformance_suite_is_pinned() -> None:
    package = json.loads((CONFORMANCE / "package.json").read_text())
    [version] = package["dependencies"].values()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    lock = json.loads((CONFORMANCE / "package-lock.json").read_text())
    for name, found in lock["packages"].items():
        if name:
            assert found["resolved"].startswith("https://registry.npmjs.org/"), name
            assert found["integrity"].startswith("sha512-"), name


def test_the_example_server_is_unchanged() -> None:
    digest = hashlib.sha256((CONFORMANCE / "everything_server.py").read_bytes())
    assert digest.hexdigest() in (CONFORMANCE / "README.md").read_text()


@pytest.mark.parametrize("version", ["2025-11-25", "2026-07-28"])
def test_each_expected_failure_is_one_check_with_a_reason(version: str) -> None:
    text = (CONFORMANCE / f"expected-failures.{version}.yml").read_text()
    entries = yaml.safe_load(text)["server"]
    lines = text.splitlines()
    for entry in entries:
        assert re.fullmatch(r"[a-z0-9-]+:[a-z0-9-]+", entry), entry
        before = lines[lines.index(f"  - {entry}") - 1]
        assert re.match(r"  # \w.{10}", before), entry


def test_every_code_owner_path_exists() -> None:
    lines = (ROOT / ".github" / "CODEOWNERS").read_text().splitlines()
    rules = [line.split() for line in lines if line and not line.startswith("#")]
    assert rules[0] == ["*", "@openpickleball/maintainers"]
    for path, *owners in rules:
        assert owners == ["@openpickleball/maintainers"]
        assert path == "*" or (ROOT / path.lstrip("/")).exists(), path


def test_every_exception_to_a_check_says_why() -> None:
    vendored = CONFORMANCE / "everything_server.py"
    for path in tracked("*.py"):
        if path in (vendored, Path(__file__)):
            continue
        for line in path.read_text().splitlines():
            if "# noqa" in line:
                assert re.search(r"# noqa: [A-Z]+\d+ - \w", line), f"{path}: {line}"
            if "# type: ignore" in line:
                assert re.search(r"# type: ignore\[[\w-]+\]  # \w", line), line


def test_no_emoji_and_no_em_dash() -> None:
    vendored = {CONFORMANCE / name for name in ("everything_server.py", "LICENSE")}
    for path in set(tracked("*")) - vendored - {ROOT / "LICENSE"}:
        found = re.findall(
            "[\u2013\u2014\u2600-\u27bf\U0001f000-\U0001faff]", path.read_text()
        )
        assert not found, path
