"""The audit refuses other sources, known vulnerabilities, and old exceptions."""

import datetime as dt
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import audit_dependencies as audit

TODAY = dt.date(2026, 12, 31)
FILE = "https://files.pythonhosted.org/packages/aa/made_up-1.0.tar.gz"


def package(name: str = "made-up", **changes: Any) -> dict[str, Any]:
    return {
        "name": name,
        "version": "1.0",
        "source": {"registry": "https://pypi.org/simple"},
        "sdist": {"url": FILE},
        "wheels": [{"url": FILE}],
    } | changes


PROJECT = {"name": "open-mcp", "version": "0.1.0", "source": {"virtual": "."}}


def test_every_package_but_the_project_is_read() -> None:
    lock = {"package": [PROJECT, package(), package("other", version="2.0")]}
    assert audit.locked_packages(lock) == ["made-up==1.0", "other==2.0"]


@pytest.mark.parametrize(
    "changed",
    [
        {"source": {"registry": "https://packages.example.org/simple"}},
        {"source": {"git": "https://git.example.org/x"}},
        {"source": {"virtual": "../other"}},
        {"sdist": {"url": "https://files.example.org/x.tar.gz"}},
        {"wheels": [{"url": FILE}, {"url": "https://files.example.org/x.whl"}]},
        {"wheels": [{"path": "x.whl"}]},
        {"sdist": None, "wheels": []},
    ],
)
def test_a_package_from_elsewhere_is_refused(changed: dict[str, Any]) -> None:
    with pytest.raises(audit.AuditError, match="made-up"):
        audit.locked_packages({"package": [PROJECT, package(**changed)]})


def test_a_lock_without_packages_is_refused() -> None:
    with pytest.raises(audit.AuditError, match="no packages"):
        audit.locked_packages({"package": [PROJECT]})


def exception(**changes: Any) -> dict[str, Any]:
    return {
        "id": "GHSA-aaaa-bbbb-cccc",
        "package": "made-up",
        "reason": "The server never calls it.",
        "expires": TODAY,
    } | changes


def test_an_exception_counts_until_its_date() -> None:
    accepted = audit.accepted_exceptions({"exception": [exception()]}, TODAY)
    assert accepted == {("made-up", "GHSA-aaaa-bbbb-cccc")}
    assert audit.accepted_exceptions({}, TODAY) == set()


@pytest.mark.parametrize(
    "changed",
    [
        {"expires": TODAY - dt.timedelta(days=1)},
        {"expires": "2099-01-01"},
        {"expires": None},
        {"expires": dt.datetime(2099, 1, 1, tzinfo=dt.UTC)},
        {"reason": " "},
        {"id": ""},
        {"package": ""},
        {"extra": "x"},
    ],
)
def test_an_exception_that_breaks_the_rules(changed: dict[str, Any]) -> None:
    with pytest.raises(audit.AuditError, match="exception 1"):
        audit.accepted_exceptions({"exception": [exception(**changed)]}, TODAY)


def report(*vulnerabilities: dict[str, Any], name: str = "made-up") -> dict[str, Any]:
    return {
        "dependencies": [
            {"name": name, "version": "1.0", "vulns": list(vulnerabilities)}
        ]
    }


VULNERABLE = {
    "id": "PYSEC-2026-1",
    "aliases": ["GHSA-aaaa-bbbb-cccc"],
    "fix_versions": ["1.1"],
}


def test_a_vulnerability_is_a_problem() -> None:
    assert audit.problems(report(), ["made-up==1.0"], set()) == []
    [problem] = audit.problems(report(VULNERABLE), ["made-up==1.0"], set())
    assert problem == "made-up==1.0 has PYSEC-2026-1. Fixed in: 1.1"


@pytest.mark.parametrize("advisory", ["PYSEC-2026-1", "GHSA-aaaa-bbbb-cccc"])
def test_an_exception_covers_its_own_package_only(advisory: str) -> None:
    accepted = {("made-up", advisory)}
    assert audit.problems(report(VULNERABLE), ["made-up==1.0"], accepted) == []
    other = report(VULNERABLE, name="other")
    assert audit.problems(other, ["other==1.0"], accepted) != []


def test_a_package_that_was_not_checked_is_a_problem() -> None:
    skipped = {"dependencies": [{"name": "made-up", "skip_reason": "not found"}]}
    nothing: dict[str, Any] = {"dependencies": []}
    for found in (skipped, nothing):
        [problem] = audit.problems(found, ["made-up==1.0"], set())
        assert problem == "made-up==1.0 was not checked."


Install = Callable[[str, int], list[str]]


@pytest.fixture
def pip_audit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Install:
    """Answer in place of pip-audit, and keep the requirements it was given."""
    given: list[str] = []
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "pip-audit-exceptions.toml").write_text("")
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "made-up"\nversion = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        f'wheels = [{{ url = "{FILE}" }}]\n'
    )
    monkeypatch.setattr(audit, "ROOT", tmp_path)

    def install(stdout: str, status: int) -> list[str]:
        def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            given.append(Path(command[-1]).read_text())
            return subprocess.CompletedProcess(command, status, stdout, "made-up error")

        monkeypatch.setattr(subprocess, "run", run)
        return given

    return install


def test_main_passes(pip_audit: Install, capsys: pytest.CaptureFixture[str]) -> None:
    given = pip_audit(json.dumps(report()), 0)
    assert audit.main() == 0
    assert given == ["made-up==1.0\n"]
    assert "1 packages" in capsys.readouterr().out


def test_main_fails(pip_audit: Install, capsys: pytest.CaptureFixture[str]) -> None:
    pip_audit(json.dumps(report(VULNERABLE)), 1)
    assert audit.main() == 1
    assert "PYSEC-2026-1" in capsys.readouterr().err


def test_main_fails_when_pip_audit_does(
    pip_audit: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    pip_audit("", 1)
    assert audit.main() == 1
    assert "made-up error" in capsys.readouterr().err
