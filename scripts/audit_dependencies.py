"""Check that every locked package comes from PyPI and has no known problem.

    uv run python scripts/audit_dependencies.py

It reads `uv.lock`, so it covers packages for every platform, and asks
pip-audit about each one. A vulnerability passes only with an exception in
`.github/pip-audit-exceptions.toml` whose date has not passed. `uv sync
--locked` checks that the lock matches `pyproject.toml`; run it first.
"""

import datetime as dt
import json
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
_INDEX = "https://pypi.org/simple"
_FILES = "https://files.pythonhosted.org/"
_EXCEPTION_KEYS = {"id", "package", "reason", "expires"}


class AuditError(Exception):
    """The lock or the exceptions break a rule, or the audit did not run."""


def locked_packages(lock: dict[str, Any]) -> list[str]:
    """Each package as `name==version`, except this project."""
    found = []
    for package in lock.get("package", []):
        if package["source"] == {"virtual": "."}:
            continue
        name = f"{package['name']}=={package['version']}"
        urls = list(_file_urls(package))
        from_pypi = package["source"] == {"registry": _INDEX}
        if not (from_pypi and urls and all(url.startswith(_FILES) for url in urls)):
            raise AuditError(f"{name} does not come from PyPI.")
        found.append(name)
    if not found:
        raise AuditError("uv.lock has no packages.")
    return found


def _file_urls(package: dict[str, Any]) -> Iterator[str]:
    if package.get("sdist"):
        yield package["sdist"].get("url", "")
    for wheel in package.get("wheels", []):
        yield wheel.get("url", "")


def accepted_exceptions(data: dict[str, Any], today: dt.date) -> set[tuple[str, str]]:
    """The package and advisory of each exception."""
    found = set()
    for number, entry in enumerate(data.get("exception", []), start=1):
        texts = [entry.get(key) for key in ("id", "package", "reason")]
        if set(entry) != _EXCEPTION_KEYS or not all(
            isinstance(text, str) and text.strip() for text in texts
        ):
            raise AuditError(
                f"exception {number} needs an id, a package, a reason, and a date."
            )
        expires = entry["expires"]
        # A TOML date with a time is also a dt.date, and cannot be compared.
        if type(expires) is not dt.date or expires < today:
            raise AuditError(f"exception {number} has expired or has no date.")
        found.add((entry["package"], entry["id"]))
    return found


def problems(
    report: dict[str, Any], packages: list[str], accepted: set[tuple[str, str]]
) -> list[str]:
    """What pip-audit found that no exception covers, and what it left out."""
    checked = {
        f"{found['name']}=={found['version']}": found
        for found in report["dependencies"]
        if "vulns" in found
    }
    lines = []
    for package in packages:
        if package not in checked:
            lines.append(f"{package} was not checked.")
            continue
        for vulnerability in checked[package]["vulns"]:
            names = [vulnerability["id"], *vulnerability["aliases"]]
            if any((checked[package]["name"], name) in accepted for name in names):
                continue
            fixed = ", ".join(vulnerability["fix_versions"]) or "no version yet"
            lines.append(f"{package} has {vulnerability['id']}. Fixed in: {fixed}")
    return lines


def _ask_pip_audit(packages: list[str]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as folder:
        requirements = Path(folder) / "requirements.txt"
        requirements.write_text("".join(f"{package}\n" for package in packages))
        command = [sys.executable, "-m", "pip_audit", "--format", "json"]
        command += ["--progress-spinner", "off", "--no-deps", "--disable-pip"]
        done = subprocess.run(  # noqa: S603 - a fixed command, and names from uv.lock
            [*command, "--requirement", str(requirements)],
            capture_output=True,
            text=True,
            check=False,
        )
    # Its status is 1 both for a vulnerability and for a failure.
    try:
        report: dict[str, Any] = json.loads(done.stdout)
    except json.JSONDecodeError:
        raise AuditError(f"pip-audit did not finish.\n{done.stderr}") from None
    return report


def main() -> int:
    try:
        packages = locked_packages(tomllib.loads((ROOT / "uv.lock").read_text()))
        exceptions = ROOT / ".github" / "pip-audit-exceptions.toml"
        accepted = accepted_exceptions(
            tomllib.loads(exceptions.read_text()), dt.datetime.now(dt.UTC).date()
        )
        found = problems(_ask_pip_audit(packages), packages, accepted)
    except AuditError as error:
        found = [str(error)]
    for line in found:
        print(line, file=sys.stderr)
    if not found:
        print(f"{len(packages)} packages checked. No known vulnerability.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
