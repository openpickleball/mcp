"""Check that a deploy waits for a person, before a job names the environment.

    python3 scripts/check_environment.py environment.json policies.json

The files are GitHub's answers about the environment `production` and about its
deployment branch policies. GitHub makes an environment with no protection when
a job first names one that does not exist, so a missing one must stop here.
"""

import json
import sys
from pathlib import Path
from typing import Any, Final

NAME: Final = "production"


def main() -> None:
    environment, policies = (
        json.loads(Path(name).read_text()) for name in sys.argv[1:]
    )
    problems = find_problems(environment, policies)
    if problems:
        sys.exit(f"The environment {NAME} is not ready. " + " ".join(problems))


def find_problems(environment: Any, policies: Any) -> list[str]:
    if not isinstance(environment, dict) or environment.get("name") != NAME:
        return ["It does not exist."]
    found = []
    rules = environment.get("protection_rules") or []
    if not any(
        rule.get("type") == "required_reviewers" and rule.get("reviewers")
        for rule in rules
    ):
        found.append("It needs a required reviewer.")
    if environment.get("can_admins_bypass") is not False:
        found.append("Administrators must not be able to bypass its rules.")
    branches = policies.get("branch_policies") if isinstance(policies, dict) else None
    allowed = [(each.get("name"), each.get("type")) for each in branches or []]
    policy = environment.get("deployment_branch_policy") or {}
    if not policy.get("custom_branch_policies") or allowed != [("main", "branch")]:
        found.append("Only the branch main may deploy to it.")
    return found


if __name__ == "__main__":
    main()
