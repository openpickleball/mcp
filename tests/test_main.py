"""`python -m open_mcp` starts, answers, and stops, as the container runs it."""

import json
import os
import signal
import socket
import subprocess
import sys
from pathlib import Path

import httpx2

from tests.serving import MODERN, body, headers
from tests.test_leaks import free_port, wait_until_ready

ROOT = Path(__file__).resolve().parent.parent


def start(**variables: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "open_mcp"],
        cwd=ROOT,
        # Only what coverage needs to measure the process.
        env={k: v for k, v in os.environ.items() if k.startswith("COV")} | variables,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_it_serves_no_tools_yet_and_stops_cleanly() -> None:
    port = free_port()
    server = start(PORT=str(port))
    url = f"http://127.0.0.1:{port}"
    try:
        wait_until_ready(f"{url}/health")
        health = httpx2.get(f"{url}/health", trust_env=False)
        tools = httpx2.post(
            f"{url}/mcp",
            headers=headers(MODERN, "tools/list"),
            json=body(MODERN, "tools/list"),
            trust_env=False,
        )
    finally:
        server.send_signal(signal.SIGTERM)
        stdout, stderr = server.communicate(timeout=20)
    assert health.json() == {"status": "ok"}
    assert "server" not in health.headers
    assert tools.json()["result"]["tools"] == []
    assert stderr == ""
    [line] = [json.loads(line) for line in stdout.splitlines()]
    assert line["event"] == "server_started"


def test_a_bad_setting_stops_it_with_a_plain_message() -> None:
    server = start(PORT="planted")
    stdout, stderr = server.communicate(timeout=20)
    assert server.returncode == 1
    assert stdout == ""
    assert stderr == "PORT must be a whole number from 1 to 65535.\n"


def test_a_port_in_use_is_an_error() -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        server = start(PORT=str(taken.getsockname()[1]))
        stdout, stderr = server.communicate(timeout=20)
    assert server.returncode != 0
    assert stderr == ""
    assert '"level": "ERROR"' in stdout
