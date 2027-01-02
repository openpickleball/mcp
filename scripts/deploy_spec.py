"""Put an image's digest in the live app's spec, and change nothing else.

    doctl apps spec get "$app" --format json \\
      | python3 scripts/deploy_spec.py sha256:... > new.json

scripts/deploy.sh runs it.

It refuses an app that is not the one small container that was decided on. The
spec holds encrypted secrets, so an error names keys and never a value. Only the
standard library, because it runs beside a login that can change production.
"""

import json
import re
import sys
from typing import Any, Final

APP: Final = "open-mcp"
SIZE: Final = "apps-s-1vcpu-0.5gb"
IMAGE: Final = {
    "registry_type": "GHCR",
    "registry": "openpickleball",
    "repository": "mcp",
}
# A list of what is allowed, so a new kind of component is refused too.
_APP_KEYS = frozenset(
    ("name", "region", "services", "domains", "alerts", "ingress", "features")
)
_OTHER_SOURCES = ("git", "github", "gitlab", "bitbucket", "dockerfile_path")


def main() -> None:
    digest = sys.argv[1] if len(sys.argv) == 2 else ""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        sys.exit("Give one digest: sha256: and 64 hexadecimal digits.")
    spec = json.load(sys.stdin)
    problems = find_problems(spec)
    if problems:
        sys.exit("Not deployed. " + " ".join(problems))
    spec["services"][0]["image"] = {**IMAGE, "digest": digest}
    json.dump(spec, sys.stdout)


def find_problems(spec: Any) -> list[str]:
    if not isinstance(spec, dict) or spec.get("name") != APP:
        return [f"This is not the spec of the app {APP}."]
    found = [
        f"The app has {key}, which nobody decided on."
        for key in sorted(set(spec) - _APP_KEYS)
        if spec[key]
    ]
    services = spec.get("services") or []
    if len(services) != 1:
        return [*found, "The app must have exactly one service."]
    [service] = services
    if service.get("instance_count") != 1 or service.get("autoscaling"):
        found.append("The service must have exactly one container.")
    if service.get("instance_size_slug") != SIZE:
        found.append(f"The container must have the size {SIZE}.")
    image = service.get("image") or {}
    if any(image.get(key) != value for key, value in IMAGE.items()):
        found.append("The service must run this repository's image.")
    if any(service.get(key) for key in _OTHER_SOURCES):
        found.append("The service must run an image, not build one.")
    return found


if __name__ == "__main__":
    main()
