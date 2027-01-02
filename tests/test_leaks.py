"""Nothing a caller, a tool, or the API says reaches the logs or Sentry.

Each planted string goes through a real server, and the test reads back its
stdout, stderr, and Sentry envelopes. The same calls go to a server that uses
the libraries' defaults, which shows that the test can fail.
"""

import base64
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


# How the server's secret looks when it goes to OPEN.
PAIR = base64.b64encode(b"open-mcp:planted-secret").decode()

# What the sign-in answers to each, in the mode `ours`.
TOKENS = {
    "Bearer planted-token-of-held-player": 200,
    "Bearer planted-token-of-refused-player": 401,
    "Bearer planted-token-of-limited-player": 429,
    "Bearer planted-token-of-broken-player": 503,
    "Bearer planted-token-of-down-player": 503,
    "Bearer planted-token-of-crash-player": 503,
    "Bearer planted-short": 401,
    "Basic planted-wrong-scheme": 401,
}


@dataclass(frozen=True)
class Written:
    """All that a server wrote while it answered the calls."""

    stdout: str
    stderr: str
    envelopes: Path

    def planted(self) -> set[str]:
        sent = self.envelopes.read_bytes().decode() if self.envelopes.exists() else ""
        text = self.stdout + self.stderr + sent
        found = set(re.findall(r"planted-[a-z-]*[a-z]", text))
        return found | {PAIR} if PAIR in text else found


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


def call_everything(mode: str, url: str, version: str) -> None:
    with httpx2.Client(base_url=url, trust_env=False, timeout=20) as http:
        for name, arguments in (
            ("echo", {"text": "planted-input"}),
            ("count", {"number": "planted-invalid"}),
            ("says_no", {"text": "planted-input"}),
            ("crashes", {"text": "planted-input"}),
            ("reads", {"text": "planted-input"}),
            ("reads_badly", {}),
            ("planted-tool", {"text": "planted-input"}),
            ("get_player", {"code": "P-7K3M-QX9H"}),
            ("get_player", {"code": "planted-code"}),
            ("get_player", {"code": "P-7K3M-QX9H", "planted-key": "planted-more"}),
            ("search_players", {"q": "planted-search", "region": "planted-region"}),
        ):
            call = tool_call(version, name, arguments)
            call["headers"]["authorization"] = "Bearer planted-player-token"
            call["headers"]["mcp-param-text"] = "planted-param"
            call["headers"]["mcp-session-id"] = "planted-session"
            answer = http.post("/mcp?q=planted-query", **call)
            assert answer.status_code in (200, 400), answer.text
        for token, status in TOKENS.items():
            call = tool_call(version, "echo", {"text": "planted-input"})
            call["headers"]["authorization"] = token
            answer = http.post("/mcp", **call)
            # The defaults have no sign-in.
            assert mode == "defaults" or answer.status_code == status, token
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
        call_everything(mode, url, version)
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
        ("reads_badly", "tool_error"),
        ("unknown", "tool_error"),
        ("get_player", "ok"),
        ("get_player", "tool_error"),
        ("get_player", "tool_error"),
        ("search_players", "tool_error"),
        ("echo", "held"),
    ]
    [counts] = [line["counts"] for line in lines if "counts" in line]
    assert counts == {
        "sent": 21,
        # Eleven tool calls, and the four unusual requests after them.
        "granted": 15,
        "refused": 1,
        "held": 1,
        "throttled": 1,
        "failed": 1,
        "broken": 2,
        "limited": 0,
        "malformed": 2,
    }
    [crash, other, misfit] = [line for line in lines if "exceptions" in line]
    assert {item["type"] for item in crash["exceptions"]} >= {
        "ExceptionGroup",
        "KeyError",
        "OSError",
        "ValueError",
    }

    assert {item["type"] for item in other["exceptions"]} >= {"RuntimeError"}
    # An answer without one of its fields is an error that somebody has to see.
    assert {item["type"] for item in misfit["exceptions"]} >= {
        "pydantic_core._pydantic_core.ValidationError"
    }
    assert misfit["level"] == "ERROR"

    # The crashes are in Sentry, as their classes, with the same request ids. So
    # are the counts, because an exchange was broken.
    first, second, third, last = events(found.envelopes)
    assert first["tags"] == {"request_id": crash["request_id"]}
    assert second["tags"] == {"request_id": other["request_id"]}
    assert third["tags"] == {"request_id": misfit["request_id"]}
    assert first["logger"].startswith("mcp.")
    assert last["logger"] == "open_mcp"
    assert "tags" not in last


@pytest.mark.parametrize("version", VERSIONS)
def test_the_defaults_do_write_what_is_planted(version: str, tmp_path: Path) -> None:
    found = written("defaults", version, tmp_path)
    expected = {
        PAIR,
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
        "planted-api-token-abcdef",
        "planted-network",
        "planted-invalid",
        "planted-param",
        "planted-session",
        "planted-header",
        "planted-version",
        "planted-search",
        "planted-region",
        "planted-misfit",
    }
    assert found.planted() >= expected
