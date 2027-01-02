"""Nothing a caller, a tool, or the API says reaches the logs or Sentry.

Each planted string goes through a real server, and the test reads back its
stdout, stderr, and Sentry envelopes. The same calls go to a server that uses
the libraries' defaults, which shows that the test can fail.
"""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx2
import pytest

from tests.envelopes import events
from tests.serving import VERSIONS, body, headers, tool_call

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Written:
    """All that a server wrote while it answered the calls."""

    stdout: str
    stderr: str
    envelopes: Path

    def planted(self) -> set[str]:
        sent = self.envelopes.read_bytes().decode() if self.envelopes.exists() else ""
        return set(
            re.findall(r"planted-[a-z-]*[a-z]", self.stdout + self.stderr + sent)
        )


def free_port() -> int:
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        port: int = found.getsockname()[1]
        return port


def wait_until_ready(url: str) -> None:
    for _ in range(200):
        try:
            httpx2.get(url, trust_env=False)
        except httpx2.TransportError:
            time.sleep(0.05)
        else:
            return
    raise AssertionError("The server did not start.")


def call_everything(url: str, version: str) -> None:
    with httpx2.Client(base_url=url, trust_env=False, timeout=20) as http:
        for name, arguments in (
            ("echo", {"text": "planted-input"}),
            ("count", {"number": "planted-invalid"}),
            ("says_no", {"text": "planted-input"}),
            ("crashes", {"text": "planted-input"}),
            ("reads", {"text": "planted-input"}),
            ("planted-tool", {"text": "planted-input"}),
        ):
            call = tool_call(version, name, arguments)
            call["headers"]["authorization"] = "Bearer planted-player-token"
            call["headers"]["mcp-param-text"] = "planted-param"
            call["headers"]["mcp-session-id"] = "planted-session"
            answer = http.post("/mcp?q=planted-query", **call)
            assert answer.status_code in (200, 400), answer.text
        for name, value in (
            ("origin", "https://planted-origin.example"),
            ("host", "planted-host.example"),
        ):
            call = tool_call(version, "echo", {"text": "planted-input"})
            call["headers"][name] = value
            assert http.post("/mcp", **call).status_code in (403, 421)
        method = "planted-method"
        http.post(
            "/mcp",
            headers=headers(version, method),
            json=body(version, method, {"text": "planted-input"}),
        )
        found = headers(version, "ping") | {"mcp-method": "planted-header"}
        http.post("/mcp", headers=found, json=body(version, "ping"))
        found = headers(version, "ping") | {"mcp-protocol-version": "planted-version"}
        http.post("/mcp", headers=found, json=body(version, "ping"))
        http.post("/mcp", headers=headers(version, "x"), content=b'{"planted-json')
        http.get("/planted-path?q=planted-query")


def written(mode: str, version: str, tmp_path: Path) -> Written:
    port, envelopes = free_port(), tmp_path / f"{mode}.envelopes"
    server = subprocess.Popen(
        [sys.executable, "-m", "tests.leak_server", mode, str(port), str(envelopes)],
        cwd=ROOT,
        # Sentry prints advice at exit when it finds a coding agent's variables.
        env=os.environ | {"SENTRY_AGENT_HINTS": "0"},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        url = f"http://127.0.0.1:{port}"
        wait_until_ready(url)
        call_everything(url, version)
    finally:
        server.send_signal(signal.SIGTERM)
        stdout, stderr = server.communicate(timeout=20)
    return Written(stdout, stderr, envelopes)


@pytest.mark.parametrize("version", VERSIONS)
def test_nothing_planted_is_written(version: str, tmp_path: Path) -> None:
    found = written("ours", version, tmp_path)
    assert found.planted() == set()
    assert found.stderr == ""

    lines = [json.loads(line) for line in found.stdout.splitlines()]
    calls = [
        (line["tool"], line["result"])
        for line in lines
        if line.get("event") == "tool_call"
    ]
    assert calls == [
        ("echo", "ok"),
        ("count", "tool_error"),
        ("says_no", "tool_error"),
        ("crashes", "tool_error"),
        ("reads", "forbidden"),
        ("unknown", "tool_error"),
    ]
    [crash] = [line for line in lines if "exceptions" in line]
    assert {item["type"] for item in crash["exceptions"]} >= {
        "ExceptionGroup",
        "KeyError",
        "OSError",
        "ValueError",
    }

    # The crash is in Sentry, as its classes, with the same request id.
    [event] = events(found.envelopes)
    assert event["tags"] == {"request_id": crash["request_id"]}
    assert event["logger"].startswith("mcp.")


@pytest.mark.parametrize("version", VERSIONS)
def test_the_defaults_do_write_what_is_planted(version: str, tmp_path: Path) -> None:
    found = written("defaults", version, tmp_path)
    expected = {
        "planted-input",
        "planted-output",
        "planted-tool-error",
        "planted-crash",
        "planted-cause",
        "planted-member",
        "planted-read",
        "planted-tool",
        "planted-query",
        "planted-origin",
        "planted-host",
        "planted-path",
        "planted-player-token",
        "planted-invalid",
        "planted-param",
        "planted-session",
        "planted-header",
        "planted-version",
    }
    assert found.planted() >= expected
