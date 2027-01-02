"""The step that changes the live app, run with a made-up `doctl`."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
OLD = f"sha256:{'0' * 64}"
NEW = f"sha256:{'a' * 64}"
APP_ID = "made-up-app"
PLANTED = "planted-encrypted-value"

DOCTL = """#!/bin/bash
echo "$*" >> "$FAKE/calls"
case "$*" in
  "apps list "*) cat "$FAKE/apps" ;;
  "apps spec get "*) cat "$FAKE/live.json" ;;
  "apps update "*) cat "$FAKE/live.json"; cp "$5" "$FAKE/updated.json" ;;
  "apps create-deployment "*) cat "$FAKE/live.json" ;;
  "apps get "*) cat "$FAKE/app.json" ;;
  *) exit 1 ;;
esac
"""


class Step:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.spec: dict[str, Any] = yaml.safe_load(
            (ROOT / ".do" / "app.yaml").read_text()
        )
        self.spec["services"][0]["envs"][0]["value"] = PLANTED
        self.apps = APP_ID
        self.active = NEW

    def run(self) -> tuple[int, list[str]]:
        """The exit code, and what `doctl` was asked to do in turn."""
        service = {"image": {"digest": self.active}}
        app = [{"active_deployment": {"spec": {"services": [service]}}}]
        (self.folder / "apps").write_text(f"{self.apps}\n")
        (self.folder / "live.json").write_text(json.dumps(self.spec))
        (self.folder / "app.json").write_text(json.dumps(app))
        doctl = self.folder / "doctl"
        doctl.write_text(DOCTL)
        doctl.chmod(0o755)
        workflow = yaml.safe_load((ROOT / ".github/workflows/deploy.yml").read_text())
        [script] = [
            step["run"]
            for step in workflow["jobs"]["deploy"]["steps"]
            if step.get("name") == "Put the image in the live app"
        ]
        done = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
            cwd=ROOT,
            env={
                "PATH": f"{self.folder}:{os.environ['PATH']}",
                "FAKE": str(self.folder),
                "DIGITALOCEAN_ACCESS_TOKEN": "made-up",
                "APP_ID": APP_ID,
                "DIGEST": NEW,
            },
            capture_output=True,
            text=True,
            check=False,
        )
        # The live spec holds the encrypted secrets.
        assert PLANTED not in done.stdout + done.stderr
        calls = (self.folder / "calls").read_text().splitlines()
        return done.returncode, [" ".join(call.split()[:2]) for call in calls]


@pytest.fixture
def step(tmp_path: Path) -> Step:
    return Step(tmp_path)


def test_a_new_image_changes_the_spec(step: Step) -> None:
    code, calls = step.run()
    assert code == 0
    assert calls == ["apps list", "apps spec", "apps update", "apps get"]
    updated = json.loads((step.folder / "updated.json").read_text())
    assert updated["services"][0]["image"]["digest"] == NEW


def test_the_image_that_the_spec_names_already_is_deployed_again(step: Step) -> None:
    # An update that changes nothing starts no deployment, and doctl then fails.
    step.spec["services"][0]["image"]["digest"] = NEW
    code, calls = step.run()
    assert code == 0
    assert calls == ["apps list", "apps spec", "apps create-deployment", "apps get"]
    assert f"apps create-deployment {APP_ID} --wait" in (
        (step.folder / "calls").read_text()
    )


@pytest.mark.parametrize("apps", ["", "other-app", f"{APP_ID}\nother-app"])
def test_a_token_that_sees_other_apps_changes_nothing(step: Step, apps: str) -> None:
    step.apps = apps
    code, calls = step.run()
    assert code != 0
    assert calls == ["apps list"]


@pytest.mark.parametrize("digest", [OLD, NEW])
def test_an_app_that_nobody_decided_on_changes_nothing(step: Step, digest: str) -> None:
    step.spec["services"][0]["image"]["digest"] = digest
    step.spec["workers"] = [{"name": "planted"}]
    code, calls = step.run()
    assert code != 0
    assert calls == ["apps list", "apps spec"]


def test_an_app_that_kept_the_old_image_is_a_failure(step: Step) -> None:
    step.active = OLD
    code, _ = step.run()
    assert code != 0
