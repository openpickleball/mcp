"""A deploy changes one digest, and only behind a person's approval."""

import io
import json
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import check_environment, deploy_spec

ROOT = Path(__file__).resolve().parent.parent
OLD = f"sha256:{'0' * 64}"
NEW = f"sha256:{'a' * 64}"
PLANTED = "planted-encrypted-value"


@pytest.fixture
def spec() -> dict[str, Any]:
    """The app as the repository describes it, with its secret set."""
    found: dict[str, Any] = yaml.safe_load((ROOT / ".do" / "app.yaml").read_text())
    for env in found["services"][0]["envs"]:
        if env.get("type") == "SECRET":
            env["value"] = PLANTED
    return found


def deploy(
    monkeypatch: pytest.MonkeyPatch, spec: object, digest: str = NEW
) -> dict[str, Any]:
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(spec)))
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "argv", ["deploy_spec.py", digest])
    deploy_spec.main()
    found: dict[str, Any] = json.loads(out.getvalue())
    return found


def test_only_the_digest_changes(
    monkeypatch: pytest.MonkeyPatch, spec: dict[str, Any]
) -> None:
    expected = deepcopy(spec)
    assert expected["services"][0]["image"]["digest"] == OLD
    expected["services"][0]["image"]["digest"] = NEW
    assert deploy(monkeypatch, spec) == expected


def test_a_tag_gives_way_to_the_digest(
    monkeypatch: pytest.MonkeyPatch, spec: dict[str, Any]
) -> None:
    image = spec["services"][0]["image"]
    del image["digest"]
    image["tag"] = "latest"
    found = deploy(monkeypatch, spec)["services"][0]["image"]
    assert found == {
        "registry_type": "GHCR",
        "registry": "openpickleball",
        "repository": "mcp",
        "digest": NEW,
    }


@pytest.mark.parametrize(
    "digest", ["", "latest", "sha256:abc", f"{NEW}0", f"{NEW}\n", "a" * 64]
)
def test_a_digest_that_is_none(
    monkeypatch: pytest.MonkeyPatch, spec: dict[str, Any], digest: str
) -> None:
    with pytest.raises(SystemExit, match="digest"):
        deploy(monkeypatch, spec, digest)


SERVICE_CHANGES: list[dict[str, Any]] = [
    {"instance_count": 2},
    {"instance_count": None},
    {"instance_size_slug": "apps-s-1vcpu-1gb"},
    {"instance_size_slug": None},
    {"autoscaling": {"min_instance_count": 1, "max_instance_count": 3}},
    {"image": None},
    {"image": {"registry_type": "DOCR", "repository": "mcp"}},
    {"image": {"registry_type": "GHCR", "registry": "other", "repository": "mcp"}},
    {"github": {"repo": "other/other"}},
]


@pytest.mark.parametrize("change", SERVICE_CHANGES)
def test_a_service_that_is_larger_or_another(
    monkeypatch: pytest.MonkeyPatch, spec: dict[str, Any], change: dict[str, Any]
) -> None:
    spec["services"][0] |= change
    with pytest.raises(SystemExit) as caught:
        deploy(monkeypatch, spec)
    assert PLANTED not in str(caught.value)


@pytest.mark.parametrize(
    "key",
    ["workers", "jobs", "databases", "static_sites", "functions", "egress", "new"],
)
def test_anything_more_than_the_one_service(
    monkeypatch: pytest.MonkeyPatch, spec: dict[str, Any], key: str
) -> None:
    spec[key] = [{"name": PLANTED}]
    with pytest.raises(SystemExit, match=key) as caught:
        deploy(monkeypatch, spec)
    assert PLANTED not in str(caught.value)


@pytest.mark.parametrize("count", [0, 2])
def test_no_service_or_two(
    monkeypatch: pytest.MonkeyPatch, spec: dict[str, Any], count: int
) -> None:
    spec["services"] *= count
    with pytest.raises(SystemExit, match="one service"):
        deploy(monkeypatch, spec)


def test_another_app(monkeypatch: pytest.MonkeyPatch, spec: dict[str, Any]) -> None:
    spec["name"] = "other"
    with pytest.raises(SystemExit, match="open-mcp"):
        deploy(monkeypatch, spec)


@pytest.mark.parametrize("found", [[], None, {}])
def test_no_spec(monkeypatch: pytest.MonkeyPatch, found: object) -> None:
    with pytest.raises(SystemExit):
        deploy(monkeypatch, found)


# The app in the repository


def test_the_app_holds_no_secret_and_has_every_setting_it_needs() -> None:
    from open_mcp.settings import Settings

    app = yaml.safe_load((ROOT / ".do" / "app.yaml").read_text())
    [service] = app["services"]
    secret = {env["key"]: env for env in service["envs"] if env.get("type") == "SECRET"}
    assert set(secret) == {"OPEN_EXCHANGE_SECRET", "SENTRY_DSN"}
    assert all("value" not in env for env in secret.values())
    plain = {env["key"]: env["value"] for env in service["envs"] if "value" in env}
    settings = Settings.from_env(plain | {"OPEN_EXCHANGE_SECRET": "s" * 43})
    assert settings.api_origin == "https://api.openpb.org"
    assert settings.allowed_hosts == ("mcp.openpb.org",)
    assert settings.client_ip_header == "do-connecting-ip"
    assert service["http_port"] == settings.port
    assert service["health_check"]["http_path"] == "/health"
    assert [domain["domain"] for domain in app["domains"]] == ["mcp.openpb.org"]


# The environment that a person has to approve

REVIEWERS = {
    "type": "required_reviewers",
    "reviewers": [{"type": "User", "reviewer": {"login": "made-up"}}],
}
ENVIRONMENT = {
    "name": "production",
    "can_admins_bypass": False,
    "protection_rules": [{"type": "branch_policy"}, REVIEWERS],
    "deployment_branch_policy": {
        "protected_branches": False,
        "custom_branch_policies": True,
    },
}
POLICIES = {"total_count": 1, "branch_policies": [{"name": "main", "type": "branch"}]}


def check(tmp_path: Path, environment: object, policies: object) -> None:
    files = [tmp_path / "environment.json", tmp_path / "policies.json"]
    for file, content in zip(files, (environment, policies), strict=True):
        file.write_text(json.dumps(content))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", ["check_environment.py", *map(str, files)])
        check_environment.main()


def test_a_protected_environment(tmp_path: Path) -> None:
    check(tmp_path, ENVIRONMENT, POLICIES)


BAD_ENVIRONMENTS: list[dict[str, Any]] = [
    {"name": "other"},
    {"can_admins_bypass": True},
    {"can_admins_bypass": None},
    {"protection_rules": []},
    {"protection_rules": None},
    {"protection_rules": [{"type": "required_reviewers", "reviewers": []}]},
    {"protection_rules": [{"type": "wait_timer", "wait_timer": 30}]},
    {"deployment_branch_policy": None},
    {
        "deployment_branch_policy": {
            "protected_branches": True,
            "custom_branch_policies": False,
        }
    },
]


@pytest.mark.parametrize("change", BAD_ENVIRONMENTS)
def test_an_environment_that_is_not_protected(
    tmp_path: Path, change: dict[str, Any]
) -> None:
    with pytest.raises(SystemExit, match="production"):
        check(tmp_path, ENVIRONMENT | change, POLICIES)


@pytest.mark.parametrize(
    "branches",
    [
        [],
        None,
        [{"name": "*", "type": "branch"}],
        [{"name": "main", "type": "tag"}],
        [{"name": "main", "type": "branch"}, {"name": "x", "type": "branch"}],
    ],
)
def test_an_environment_that_another_branch_can_use(
    tmp_path: Path, branches: object
) -> None:
    with pytest.raises(SystemExit, match="main"):
        check(tmp_path, ENVIRONMENT, {"branch_policies": branches})


@pytest.mark.parametrize("content", [[], None, {}, {"message": "Not Found"}])
def test_an_answer_that_is_no_environment(tmp_path: Path, content: object) -> None:
    with pytest.raises(SystemExit):
        check(tmp_path, content, content)
