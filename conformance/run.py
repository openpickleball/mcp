"""Run the MCP conformance suite for one protocol version.

    npm ci --ignore-scripts --prefix conformance
    uv run python conformance/run.py 2026-07-28

It starts `serve.py` on a free port, runs every scenario the version requires,
and exits as the suite does: 0 only when the failures it scores are exactly the
ones in `expected-failures.<version>.yml`. Scenarios it does not score, such as
optional extensions, can fail without failing the run.
"""

import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUITE = HERE / "node_modules" / ".bin" / "conformance"
VERSIONS = ("2025-11-25", "2026-07-28")
_START_SECONDS = 30


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in VERSIONS:
        sys.exit(f"Give one version: {' or '.join(VERSIONS)}.")
    if not SUITE.exists():
        sys.exit("Install the suite: npm ci --ignore-scripts --prefix conformance")
    version, port = sys.argv[1], _free_port()
    server = subprocess.Popen(  # noqa: S603 - a fixed command
        [sys.executable, "-m", "conformance.serve", str(port)], cwd=HERE.parent
    )
    try:
        _wait_until_ready(server, port)
        return _run_suite(version, port)
    finally:
        server.terminate()
        server.wait(timeout=30)


def _run_suite(version: str, port: int) -> int:
    # The suite writes its results to the current directory.
    with tempfile.TemporaryDirectory() as results:
        command = [
            str(SUITE),
            "server",
            *("--url", f"http://localhost:{port}/mcp"),
            *("--requirements", version),
            *("--expected-failures", str(HERE / f"expected-failures.{version}.yml")),
        ]
        done = subprocess.run(command, cwd=results, check=False)  # noqa: S603 - a fixed command
        return done.returncode


def _free_port() -> int:
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        port: int = found.getsockname()[1]
        return port


def _wait_until_ready(server: subprocess.Popen[bytes], port: int) -> None:
    deadline = time.monotonic() + _START_SECONDS
    while time.monotonic() < deadline:
        if server.poll() is not None:
            sys.exit("The server stopped before the suite started.")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2):
                return
        except urllib.error.URLError:
            time.sleep(0.1)
    sys.exit("The server did not start.")


if __name__ == "__main__":
    sys.exit(main())
