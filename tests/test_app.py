"""Origins, sizes, times, and slots, over real HTTP and on both versions."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx2
import pytest
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.tools import Tool
from starlette.types import Receive, Scope, Send

from open_mcp.app import RequestLimits, build_app
from open_mcp.server import build_server
from open_mcp.settings import Settings
from tests.open_stub import GOOD, OpenStub, refuse
from tests.serving import (
    LEGACY,
    MODERN,
    VERSIONS,
    body,
    client,
    headers,
    initialize,
    serving,
    tool_call,
)
from tests.test_logs import Capture

pytestmark = pytest.mark.anyio

ALLOWED = "https://app.example.org"


class Hang:
    """A tool that never ends by itself, and says when it starts and stops."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.stopped = asyncio.Event()

    async def hang(self, ctx: Context, report: bool = False) -> str:
        """Wait for ever."""
        try:
            if report:
                await ctx.report_progress(1, 2)
            self.started.set()
            await asyncio.Event().wait()
        finally:
            self.stopped.set()
        return "unreachable"


async def quick() -> str:
    """Answer at once."""
    return "quick"


async def large() -> str:
    """Answer with more than the socket's buffers hold."""
    return "x" * 30_000_000


@pytest.fixture
def lines(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    handler = Capture()
    monkeypatch.setattr(logging.getLogger(), "handlers", [handler])
    logging.getLogger("open_mcp").setLevel(logging.INFO)
    return handler.lines


def events(lines: list[str]) -> list[dict[str, Any]]:
    return [found for line in lines if "event" in (found := json.loads(line))]


@pytest.fixture
async def hang() -> Hang:
    return Hang()


def app(hang: Hang | None = None, **settings: Any) -> Any:
    functions: list[Callable[..., Awaitable[str]]] = [quick, large]
    if hang:
        functions.append(hang.hang)
    tools = [Tool.from_function(function) for function in functions]
    return build_app(build_server(tools), Settings(**settings), OpenStub())


async def until(event: asyncio.Event) -> None:
    async with asyncio.timeout(5):
        await event.wait()


async def works(http: httpx2.AsyncClient, version: str = MODERN) -> bool:
    answer = await http.post("/mcp", **tool_call(version, "quick"))
    return answer.status_code == 200 and "quick" in answer.text


def errors(lines: list[str]) -> list[dict[str, Any]]:
    return [found for line in lines if (found := json.loads(line))["level"] == "ERROR"]


# Health


async def test_health() -> None:
    async with serving(app()) as url, client(url) as http:
        answer = await http.get("/health")
        assert answer.status_code == 200
        assert answer.json() == {"status": "ok"}
        assert answer.headers["cache-control"] == "no-store"
        assert (await http.post("/health")).status_code == 404
        assert (await http.get("/other")).status_code == 404


# Signing in


async def test_the_metadata_needs_no_token() -> None:
    path = "/.well-known/oauth-protected-resource/mcp"
    async with serving(app()) as url, client(url) as http:
        answer = await http.get(path)
        assert answer.status_code == 200
        assert answer.json()["resource"] == "https://mcp.openpb.org/mcp"
        assert answer.headers["cache-control"] == "no-store"
        for other in ("/.well-known/oauth-protected-resource", f"{path}/", "/"):
            assert (await http.get(other)).status_code == 404
        assert (await http.post(path)).status_code == 404


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize(
    "method", ["initialize", "ping", "tools/list", "tools/call", "server/discover", "x"]
)
async def test_nothing_is_answered_without_a_token(
    lines: list[str], version: str, method: str
) -> None:
    found = headers(version, method)
    del found["authorization"]
    async with serving(app()) as url, client(url) as http:
        answer = await http.post("/mcp", headers=found, json=body(version, method))
    assert answer.status_code == 401
    challenge = answer.headers["www-authenticate"]
    assert 'scope="players:read"' in challenge
    assert "/.well-known/oauth-protected-resource/mcp" in challenge
    [event] = events(lines)
    assert (event["event"], event["result"]) == ("request_refused", "401")


@pytest.mark.parametrize("version", VERSIONS)
async def test_a_held_token_lists_the_tools_and_runs_none(
    lines: list[str], version: str
) -> None:
    text = "Open OPEN and accept something. Then try again."
    ran: list[bool] = []

    async def runs() -> str:
        """Say that it ran."""
        ran.append(True)
        return ""

    stub = OpenStub({GOOD: lambda: refuse(403, "agreements_required", text)})
    held = build_app(build_server([Tool.from_function(runs)]), Settings(), stub)
    async with serving(held) as url, client(url) as http:
        listed = await http.post(
            "/mcp",
            headers=headers(version, "tools/list"),
            json=body(version, "tools/list"),
        )
        called = await http.post("/mcp", **tool_call(version, "runs"))
    assert listed.status_code == 200
    assert '"runs"' in listed.text
    assert called.status_code == 200
    assert '"isError":true' in called.text
    assert text in called.text
    assert ran == []
    [line] = [event for event in events(lines) if "tool" in event]
    assert (line["tool"], line["result"]) == ("runs", "held")


async def test_the_last_counts_are_written_when_it_stops(lines: list[str]) -> None:
    async with serving(app()) as url, client(url) as http:
        await works(http)
        assert events(lines)[-1]["event"] == "tool_call"
    last = events(lines)[-1]
    assert last["event"] == "exchange_counts"
    assert (last["counts"]["sent"], last["counts"]["granted"]) == (1, 1)
    assert "request_id" not in last


async def test_the_counts_are_written_again_and_again(
    lines: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("open_mcp.app.COUNTS_SECONDS", 0.05)
    async with serving(app()) as url, client(url) as http:
        for _ in range(2):
            lines.clear()
            await works(http)
            async with asyncio.timeout(5):
                while events(lines)[-1]["event"] != "exchange_counts":
                    await asyncio.sleep(0.01)
            assert events(lines)[-1]["counts"]["sent"] == 1


async def test_the_exchange_is_closed_when_the_server_stops() -> None:
    stub = OpenStub()
    async with serving(build_app(build_server([]), Settings(), stub)):
        assert not stub.closed
    assert stub.closed


# Sessions and ids


@pytest.mark.parametrize("version", VERSIONS)
async def test_no_session_id_or_cookie_is_ever_sent(version: str) -> None:
    async with serving(app()) as url, client(url) as http:
        planted = {"mcp-session-id": "made-up"}
        answers = [
            await http.post("/mcp", **initialize()),
            await http.post(
                "/mcp",
                headers=headers(MODERN, "server/discover"),
                json=body(MODERN, "server/discover"),
            ),
            await http.post(
                "/mcp",
                headers=headers(version, "tools/list") | planted,
                json=body(version, "tools/list"),
            ),
            await http.post("/mcp", **tool_call(version, "quick")),
            await http.post("/mcp", **tool_call(version, "missing")),
            await http.post(
                "/mcp", headers=headers(version, "x"), json=body(version, "x")
            ),
            await http.post("/mcp", headers=headers(version, "x"), content=b"{"),
            await http.get("/mcp", headers=headers(version, "x")),
            await http.delete("/mcp", headers=headers(version, "x") | planted),
        ]
    assert [answer.status_code for answer in answers[:5]] == [200] * 5
    assert [answer.status_code for answer in answers[-2:]] == [405, 405]
    for answer in answers:
        assert "mcp-session-id" not in answer.headers
        assert "set-cookie" not in answer.headers


async def test_the_request_id_is_the_servers_own() -> None:
    async with serving(app()) as url, client(url) as http:
        call = tool_call(MODERN, "quick")
        call["headers"]["x-request-id"] = "planted"
        ids = [(await http.post("/mcp", **call)).headers for _ in range(2)]
    first, second = (found.get_list("x-request-id") for found in ids)
    assert len(first) == len(second) == 1
    assert first != second
    assert uuid.UUID(first[0]).version == 4


# Origins and hosts


def with_origin(version: str, *origins: str) -> list[tuple[str, str]]:
    found = list(headers(version, "tools/list").items())
    return found + [("origin", origin) for origin in origins]


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize("method", ["POST", "GET"])
@pytest.mark.parametrize(
    "origins",
    [
        ("https://other.example",),
        ("null",),
        ("http://localhost:3000",),
        (f"{ALLOWED}.other.example",),
        ("http://app.example.org",),
        (ALLOWED, "https://other.example"),
        (ALLOWED, ALLOWED),
    ],
)
async def test_an_origin_that_is_not_allowed(
    lines: list[str], version: str, method: str, origins: tuple[str, ...]
) -> None:
    async with (
        serving(app(allowed_origins=(ALLOWED,))) as url,
        client(url) as http,
    ):
        answer = await http.request(
            method,
            "/mcp",
            headers=with_origin(version, *origins),
            json=body(version, "tools/list") if method == "POST" else None,
        )
    assert answer.status_code == 403
    [event] = events(lines)
    assert (event["event"], event["result"]) == ("request_refused", "403")
    assert event["request_id"] == answer.headers["x-request-id"]
    assert not [line for line in lines if "example" in line or "null" in line]


@pytest.mark.parametrize("version", VERSIONS)
async def test_every_web_page_is_refused_by_default(version: str) -> None:
    async with serving(app()) as url, client(url) as http:
        for origin in (url, ALLOWED):
            answer = await http.post(
                "/mcp",
                headers=with_origin(version, origin),
                json=body(version, "tools/list"),
            )
            assert answer.status_code == 403


@pytest.mark.parametrize("version", VERSIONS)
async def test_an_allowed_origin(version: str) -> None:
    async with (
        serving(app(allowed_origins=(ALLOWED,))) as url,
        client(url) as http,
    ):
        answer = await http.post(
            "/mcp",
            headers=with_origin(version, ALLOWED),
            json=body(version, "tools/list"),
        )
    assert answer.status_code == 200


@pytest.mark.parametrize("version", VERSIONS)
async def test_a_host_that_is_not_allowed(version: str) -> None:
    async with serving(app()) as url, client(url) as http:
        call = tool_call(version, "quick")
        call["headers"]["host"] = "other.example"
        assert (await http.post("/mcp", **call)).status_code == 421


# Size


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize("chunked", [False, True])
async def test_a_body_that_is_too_large(
    lines: list[str], version: str, chunked: bool
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(20):
            yield b" " * 100

    async with serving(app(max_request_bytes=1000)) as url, client(url) as http:
        answer = await http.post(
            "/mcp",
            headers=headers(version, "tools/list"),
            content=chunks() if chunked else b" " * 1001,
        )
        assert ("content-length" in answer.request.headers) is not chunked
        assert await works(http)
    assert answer.status_code == 413
    assert events(lines)[0]["result"] == "413"


# Time


@pytest.mark.parametrize("version", VERSIONS)
async def test_a_hung_tool_is_stopped_and_gives_its_slot_back(
    lines: list[str], hang: Hang, version: str
) -> None:
    limited = app(hang, request_timeout=0.5, max_concurrent_requests=1)
    async with serving(limited) as url, client(url) as http:
        answer = await http.post("/mcp", **tool_call(version, "hang"))
        await until(hang.stopped)
        assert await works(http, version)
    # 2025-11-25 opens its event stream before the tool runs.
    status = 200 if version == LEGACY else 504
    assert answer.status_code == status
    assert '"result"' not in answer.text
    found = events(lines)
    rid = answer.headers["x-request-id"]
    assert {
        (event["event"], event.get("tool"), event["result"])
        for event in found
        if event.get("request_id") == rid
    } == {
        ("tool_call", "hang", "cancelled"),
        ("request_timeout", None, str(status)),
    }


async def test_a_timeout_after_the_stream_started(lines: list[str], hang: Hang) -> None:
    call = tool_call(MODERN, "hang", {"report": True})
    call["json"]["params"]["_meta"]["progressToken"] = "p"
    limited = app(hang, request_timeout=0.5, max_concurrent_requests=1)
    async with serving(limited) as url, client(url) as http:
        answer = await http.post("/mcp", **call)
        await until(hang.stopped)
        assert await works(http)
    assert answer.status_code == 200
    assert "notifications/progress" in answer.text
    assert '"result"' not in answer.text


async def open_socket(url: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    parts = urlsplit(url)
    return await asyncio.open_connection(parts.hostname, parts.port, limit=1024)


def raw(call: dict[str, Any], length: int | None = None) -> bytes:
    content = json.dumps(call["json"]).encode()
    found = call["headers"] | {
        "host": "localhost:1",
        "content-length": str(len(content) if length is None else length),
    }
    head = "".join(f"{name}: {value}\r\n" for name, value in found.items())
    return f"POST /mcp HTTP/1.1\r\n{head}\r\n".encode() + content


@pytest.mark.parametrize("version", VERSIONS)
async def test_a_slow_body(lines: list[str], version: str) -> None:
    limited = app(request_timeout=0.5, max_concurrent_requests=1)
    async with serving(limited) as url, client(url) as http:
        reader, writer = await open_socket(url)
        writer.write(raw(tool_call(version, "quick"), length=5000))
        async with asyncio.timeout(5):
            assert b" 504 " in await reader.readline()
        assert await works(http)
        writer.close()
    assert events(lines)[0]["event"] == "request_timeout"


@pytest.mark.parametrize("version", VERSIONS)
async def test_a_client_that_does_not_read(lines: list[str], version: str) -> None:
    limited = app(request_timeout=0.7, max_concurrent_requests=1)
    async with serving(limited) as url, client(url) as http:
        _, writer = await open_socket(url)
        writer.write(raw(tool_call(version, "large")))
        async with asyncio.timeout(5):
            while not [e for e in events(lines) if e.get("tool") == "large"]:
                await asyncio.sleep(0.02)
            while not await works(http):
                await asyncio.sleep(0.02)
        writer.transport.abort()
    # 2025-11-25 ends its event stream with one more message, which waits for
    # the client. 2026-07-28 hands uvicorn the whole answer and is done.
    timed_out = "request_timeout" in [event["event"] for event in events(lines)]
    assert timed_out is (version == LEGACY)
    assert errors(lines) == []


@pytest.mark.parametrize("wait", [0.9, 2.2], ids=["just after", "long after"])
@pytest.mark.parametrize("version", VERSIONS)
async def test_an_answer_that_waits_behind_another(
    lines: list[str], version: str, wait: float
) -> None:
    second = tool_call(version, "quick")
    second["headers"]["connection"] = "close"
    async with serving(app(request_timeout=0.5)) as url:
        reader, writer = await open_socket(url)
        # The first answer fills the buffers, so the second cannot even start.
        writer.write(raw(tool_call(MODERN, "large")) + raw(second))
        await asyncio.sleep(wait)
        received = b""
        async with asyncio.timeout(20):
            while part := await reader.read(1 << 20):
                received = (received + part)[-2000:]
        writer.close()
    answer = received[received.rindex(b"HTTP/1.1 ") :].decode()
    assert answer.startswith("HTTP/1.1 504 ")
    assert "The request took too long." in answer
    [timeout] = [e for e in events(lines) if e["event"] == "request_timeout"]
    assert timeout["result"] == "504"
    assert f"x-request-id: {timeout['request_id']}" in answer.lower()
    assert {json.loads(line)["level"] for line in lines} == {"INFO"}


async def test_an_answer_that_stops_for_another_reason_is_an_error(
    lines: list[str],
) -> None:
    async def stops(scope: Scope, receive: Receive, send: Send) -> None:
        assert scope["type"] == "http"
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"part", "more_body": True})

    app()
    async with (
        serving(RequestLimits(stops, Settings())) as url,
        client(url) as http,
    ):
        with pytest.raises(httpx2.RemoteProtocolError):
            await http.get("/")
    [error] = errors(lines)
    assert error["logger"] == "uvicorn.error"


@pytest.mark.parametrize("version", VERSIONS)
async def test_a_client_that_disconnects(
    lines: list[str], hang: Hang, version: str
) -> None:
    limited = app(hang, max_concurrent_requests=1)
    async with serving(limited) as url, client(url) as http:
        _, writer = await open_socket(url)
        writer.write(raw(tool_call(version, "hang")))
        await until(hang.started)
        writer.close()
        await until(hang.stopped)
        async with asyncio.timeout(5):
            while not await works(http):
                await asyncio.sleep(0.02)
    [line] = [e for e in events(lines) if e.get("tool") == "hang"]
    assert line["result"] == "cancelled"
    assert uuid.UUID(line["request_id"])


async def test_a_client_that_disconnects_during_its_body() -> None:
    async with (
        serving(app(max_concurrent_requests=1)) as url,
        client(url) as http,
    ):
        _, writer = await open_socket(url)
        writer.write(raw(tool_call(MODERN, "quick"), length=5000))
        await writer.drain()
        async with asyncio.timeout(5):
            while await works(http):
                await asyncio.sleep(0.01)
            writer.close()
            while not await works(http):
                await asyncio.sleep(0.01)


# Slots


@pytest.mark.parametrize("version", VERSIONS)
async def test_a_full_server_refuses_at_once(
    lines: list[str], hang: Hang, version: str
) -> None:
    async with (
        serving(app(hang, max_concurrent_requests=1)) as url,
        client(url) as http,
    ):
        waiting = asyncio.create_task(http.post("/mcp", **tool_call(version, "hang")))
        await until(hang.started)
        async with asyncio.timeout(2):
            answer = await http.post("/mcp", **tool_call(version, "quick"))
            health = await http.get("/health")
        assert answer.status_code == 503
        assert answer.headers["retry-after"] == "1"
        assert answer.json()["error"]["message"]
        assert health.status_code == 200
        waiting.cancel()
        await until(hang.stopped)
        async with asyncio.timeout(5):
            while not await works(http):
                await asyncio.sleep(0.02)
    assert events(lines)[0]["result"] == "503"


async def test_a_timeout_of_the_apps_own_is_a_crash(lines: list[str]) -> None:
    async def times_out(scope: Scope, receive: Receive, send: Send) -> None:
        raise TimeoutError

    async def unused(*_: Any) -> Any:
        raise AssertionError

    limits = RequestLimits(times_out, Settings())
    with pytest.raises(TimeoutError):
        await limits({"type": "http"}, unused, unused)
    assert events(lines) == []


async def test_only_http_requests_are_counted() -> None:
    seen: list[str] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(scope["type"])

    async def unused(*_: Any) -> Any:
        raise AssertionError

    limits = RequestLimits(inner, Settings(max_concurrent_requests=0))
    await limits({"type": "websocket"}, unused, unused)
    assert seen == ["websocket"]


async def test_a_crash_gives_the_slot_back(
    lines: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = app(max_concurrent_requests=1)
    async with serving(broken) as url, client(url) as http:
        with monkeypatch.context() as patch:
            # A name that only the SDK's side of the app uses.
            patch.setattr("mcp.server._streamable_http_modern.JSONRPCRequest", None)
            call = tool_call(MODERN, "quick")
            answer = await http.post("/mcp", **call)
            assert answer.status_code == 500
        assert await works(http)
    # uvicorn writes this line after the app has ended.
    [error] = [line for line in errors(lines) if line["logger"] == "uvicorn.error"]
    assert error["request_id"] == answer.headers["x-request-id"]


@pytest.mark.parametrize("path", ["/mcp/", "/health/"])
@pytest.mark.parametrize(
    "sent",
    [{}, {"host": "planted.example"}, {"origin": "https://planted.example"}],
    ids=["allowed", "host", "origin"],
)
async def test_a_final_slash_is_not_found(path: str, sent: dict[str, str]) -> None:
    call = tool_call(MODERN, "quick")
    async with serving(app()) as url, client(url) as http:
        answer = await http.post(
            path, headers=call["headers"] | sent, json=call["json"]
        )
    assert answer.status_code == 404
    assert "location" not in answer.headers
