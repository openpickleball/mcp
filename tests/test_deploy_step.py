"""The script that changes the live app, run with made-up commands."""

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
COMMIT = "b" * 40
APP_ID = "00000000-0000-4000-8000-000000000001"
OTHER_ID = "00000000-0000-4000-8000-000000000002"
LOGIN = "made-up-login"
PLANTED = "planted-encrypted-value"
METADATA = "https://mcp.openpb.org/.well-known/oauth-protected-resource/mcp"

# Stands for every command that leaves the computer, under each one's name.
FAKE = """#!/bin/bash
name="$(basename "$0")"
echo "$name $*" >> "$FAKE/calls"
case "$name $*" in
  "git merge-base "*) exit "$(cat "$FAKE/not-on-main")" ;;
  "git fetch "*) ;;
  "docker buildx imagetools inspect "*) cat "$FAKE/manifest.json" ;;
  "gh attestation verify "*) exit "$(cat "$FAKE/not-signed")" ;;
  "doctl apps list "*) cat "$FAKE/apps" ;;
  "doctl apps spec get "*) cat "$FAKE/live.json" ;;
  "doctl apps update "*) cat "$FAKE/live.json"; cp "$7" "$FAKE/updated.json" ;;
  "doctl apps create-deployment "*) cat "$FAKE/live.json" ;;
  "doctl apps get "*) cat "$FAKE/app.json" ;;
  "curl "*"/health") ;;
  "curl "*"--request POST"*)
    while [ "$1" != --dump-header ]; do shift; done
    cp "$FAKE/headers" "$2"
    printf 401 ;;
  "curl "*"/oauth-protected-resource/mcp") cat "$FAKE/metadata.json" ;;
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
        self.apps = f"{OTHER_ID}    other-app\n{APP_ID}    open-mcp"
        self.active = NEW
        self.digest = NEW
        self.not_on_main = self.not_signed = 0
        self.challenge = f'Bearer resource_metadata="{METADATA}"'
        self.resource = "https://mcp.openpb.org/mcp"
        self.arguments = [COMMIT, LOGIN]

    def run(self) -> tuple[int, list[str]]:
        """The exit code, and what `doctl` was asked to do in turn."""
        service = {"image": {"digest": self.active}}
        app = [{"active_deployment": {"spec": {"services": [service]}}}]
        for name, text in {
            "apps": f"{self.apps}\n",
            "live.json": json.dumps(self.spec),
            "app.json": json.dumps(app),
            "manifest.json": json.dumps({"digest": self.digest}),
            "metadata.json": json.dumps({"resource": self.resource}),
            "headers": f"HTTP/2 401\r\nwww-authenticate: {self.challenge}\r\n",
            "not-on-main": str(self.not_on_main),
            "not-signed": str(self.not_signed),
            "calls": "",
        }.items():
            (self.folder / name).write_text(text)
        for name in ("git", "docker", "gh", "doctl", "curl"):
            command = self.folder / name
            command.write_text(FAKE)
            command.chmod(0o755)
        done = subprocess.run(
            [ROOT / "scripts" / "deploy.sh", *self.arguments],
            env={
                "PATH": f"{self.folder}:{os.environ['PATH']}",
                "FAKE": str(self.folder),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        # The live spec holds the encrypted secrets.
        assert PLANTED not in done.stdout + done.stderr
        doctl = [
            call.split()[1:]
            for call in (self.folder / "calls").read_text().splitlines()
            if call.startswith("doctl ")
        ]
        # Never the login that happens to be selected.
        assert all(call[call.index("--context") + 1] == LOGIN for call in doctl)
        return done.returncode, [" ".join(call[:2]) for call in doctl]


@pytest.fixture
def step(tmp_path: Path) -> Step:
    return Step(tmp_path)


def test_a_new_image_changes_the_spec_of_this_app_only(step: Step) -> None:
    code, calls = step.run()
    assert code == 0
    assert calls == ["apps list", "apps spec", "apps update", "apps get"]
    updated = json.loads((step.folder / "updated.json").read_text())
    assert updated["services"][0]["image"]["digest"] == NEW
    log = (step.folder / "calls").read_text()
    assert f"doctl apps update {APP_ID} " in log
    assert OTHER_ID not in log


def test_the_image_that_the_spec_names_already_is_deployed_again(step: Step) -> None:
    # An update that changes nothing starts no deployment, and doctl then fails.
    step.spec["services"][0]["image"]["digest"] = NEW
    code, calls = step.run()
    assert code == 0
    assert calls == ["apps list", "apps spec", "apps create-deployment", "apps get"]


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        [COMMIT],
        [COMMIT, ""],
        ["main", LOGIN],
        [COMMIT[:12], LOGIN],
        [COMMIT, LOGIN, "more"],
    ],
)
def test_wrong_arguments_change_nothing(step: Step, arguments: list[str]) -> None:
    step.arguments = arguments
    code, calls = step.run()
    assert code != 0
    assert calls == []


@pytest.mark.parametrize(
    "change", [{"not_on_main": 1}, {"not_signed": 1}, {"digest": None}]
)
def test_an_image_that_ci_did_not_make_on_main_changes_nothing(
    step: Step, change: dict[str, Any]
) -> None:
    vars(step).update(change)
    code, calls = step.run()
    assert code != 0
    assert calls == []


@pytest.mark.parametrize(
    "apps",
    [
        "",
        f"{OTHER_ID}    other-app",
        f"{OTHER_ID}    open-mcp-2",
        f"{APP_ID}    open-mcp\n{OTHER_ID}    open-mcp",
    ],
)
def test_a_login_that_does_not_see_the_one_app_changes_nothing(
    step: Step, apps: str
) -> None:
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


@pytest.mark.parametrize(
    "change",
    [
        {"active": OLD},
        {"challenge": "Bearer"},
        {"resource": "https://mcp.example.com/mcp"},
    ],
)
def test_an_app_that_is_not_right_afterwards_is_a_failure(
    step: Step, change: dict[str, Any]
) -> None:
    vars(step).update(change)
    code, _ = step.run()
    assert code != 0
