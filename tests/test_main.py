"""`python -m open_mcp` starts, answers, and stops, as the container runs it."""

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import httpx2
import pytest

from open_mcp.tools import READS
from tests.open_stub import grant
from tests.serving import MODERN, body, headers
from tests.test_leaks import free_port, wait_until_ready

ROOT = Path(__file__).resolve().parent.parent


def start(*code: str, **variables: str) -> subprocess.Popen[str]:
    variables = {"OPEN_EXCHANGE_SECRET": "s" * 43} | variables
    return subprocess.Popen(
        [sys.executable, *(code or ("-m", "open_mcp"))],
        cwd=ROOT,
        # Only what coverage needs to measure the process.
        env={k: v for k, v in os.environ.items() if k.startswith("COV")} | variables,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


class RealOpen(ThreadingHTTPServer):
    """A made-up OPEN on this machine that grants every token."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), RealOpenHandler)
        self.paths: list[str] = []


class RealOpenHandler(BaseHTTPRequestHandler):
    server: RealOpen

    def do_POST(self) -> None:
        self.server.paths.append(self.path)
        form = self.rfile.read(int(self.headers["content-length"])).decode()
        [token] = parse_qs(form)["subject_token"]
        content = grant(token).content
        self.send_response(200)
        self.send_header("content-length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format: str, *args: object) -> None:
        """Print nothing."""


@pytest.fixture
def real_open() -> Iterator[RealOpen]:
    server = RealOpen()
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


each_signal = pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])


@each_signal
def test_it_serves_its_tools_and_stops_cleanly(
    stop: signal.Signals, real_open: RealOpen
) -> None:
    port = free_port()
    origin = f"http://127.0.0.1:{real_open.server_port}"
    server = start(PORT=str(port), OPEN_API_BASE_URL=origin)
    url = f"http://127.0.0.1:{port}"
    try:
        wait_until_ready(f"{url}/health")
        health = httpx2.get(f"{url}/health", trust_env=False)
        signed_in = headers(MODERN, "tools/list")
        stranger = {k: v for k, v in signed_in.items() if k != "authorization"}
        tools, refused = (
            httpx2.post(
                f"{url}/mcp",
                headers=found,
                json=body(MODERN, "tools/list"),
                trust_env=False,
            )
            for found in (signed_in, stranger)
        )
    finally:
        server.send_signal(stop)
        stdout, stderr = server.communicate(timeout=20)
    assert health.json() == {"status": "ok"}
    assert "server" not in health.headers
    found = [tool["name"] for tool in tools.json()["result"]["tools"]]
    assert found == sorted(read.tool for read in READS)
    assert refused.status_code == 401
    assert real_open.paths == ["/oauth/exchange/"]
    assert server.returncode == 0
    assert stderr == ""
    lines = [json.loads(line) for line in stdout.splitlines()]
    assert [line["event"] for line in lines] == [
        "server_started",
        "request_refused",
        "exchange_counts",
    ]
    assert lines[-1]["counts"]["granted"] == 1


def test_a_bad_setting_stops_it_with_a_plain_message() -> None:
    server = start(PORT="planted")
    stdout, stderr = server.communicate(timeout=20)
    assert server.returncode == 1
    assert stdout == ""
    assert stderr == "PORT must be a whole number from 1 to 65535.\n"


def test_it_does_not_start_without_the_exchange_secret() -> None:
    server = start(OPEN_EXCHANGE_SECRET="")
    stdout, stderr = server.communicate(timeout=20)
    assert server.returncode == 1
    assert stdout == ""
    assert stderr == (
        "OPEN_EXCHANGE_SECRET must be set to the 43 characters that OPEN made.\n"
    )


def test_a_port_in_use_is_an_error() -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        server = start(PORT=str(taken.getsockname()[1]))
        stdout, stderr = server.communicate(timeout=20)
    assert server.returncode != 0
    assert stderr == ""
    assert '"level": "ERROR"' in stdout
    assert "server_started" not in stdout


class SlowSentry(ThreadingHTTPServer):
    """A made-up Sentry on this machine that holds each report until told."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), SlowSentryHandler)
        self.arrived = threading.Event()
        self.release = threading.Event()
        self.reports: list[int] = []


class SlowSentryHandler(BaseHTTPRequestHandler):
    server: SlowSentry

    def do_POST(self) -> None:
        size = len(self.rfile.read(int(self.headers["content-length"])))
        self.server.arrived.set()
        self.server.release.wait(10)
        self.server.reports.append(size)
        self.send_response(200)
        self.send_header("content-length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Print nothing."""


@pytest.fixture
def sentry() -> Iterator[SlowSentry]:
    server = SlowSentry()
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield server
    server.release.set()
    server.shutdown()
    thread.join()
    server.server_close()


FAILS_THEN_SERVES = """
import logging, os
from open_mcp.__main__ import serve
from open_mcp.app import build_app
from open_mcp.logs import configure_logging
from open_mcp.monitoring import init_sentry
from open_mcp.server import build_server
from open_mcp.settings import Settings
settings = Settings.from_env(os.environ)
configure_logging()
init_sentry(settings)
for _ in range(3):
    logging.getLogger("made-up").error("made up")
serve(build_app(build_server([]), settings), settings)
"""


@each_signal
def test_errors_that_wait_are_sent_before_it_stops(
    stop: signal.Signals, sentry: SlowSentry
) -> None:
    port = free_port()
    dsn = f"http://key@127.0.0.1:{sentry.server_port}/1"
    server = start("-c", FAILS_THEN_SERVES, PORT=str(port), SENTRY_DSN=dsn)
    try:
        wait_until_ready(f"http://127.0.0.1:{port}/health")
        # The first report is on its way, and the others wait behind it.
        assert sentry.arrived.wait(5)
    finally:
        server.send_signal(stop)
        time.sleep(0.5)
        sentry.release.set()
        stdout, stderr = server.communicate(timeout=20)
    assert server.returncode == 0
    assert stderr == ""
    lines = [json.loads(line) for line in stdout.splitlines()]
    found = [line["logger"] for line in lines if line["level"] == "ERROR"]
    assert found == ["made-up"] * 3
    assert len(sentry.reports) == 3
