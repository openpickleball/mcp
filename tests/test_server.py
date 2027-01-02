"""The tool list is fixed, and each tool call writes one safe log line."""

import asyncio
import contextvars
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from mcp.types import CallToolResult, TextContent
from starlette.applications import Starlette

from open_mcp.api import ApiClient, ApiError
from open_mcp.app import build_app
from open_mcp.server import build_server
from open_mcp.settings import Settings
from tests.api_stub import RecordingTransport, recorded
from tests.open_stub import GOOD, OpenStub, api_token_for
from tests.serving import (
    LEGACY,
    MODERN,
    VERSIONS,
    bearer,
    body,
    client,
    headers,
    serving,
    tool_call,
)
from tests.test_logs import Capture

pytestmark = pytest.mark.anyio

PLANTED = "planted-text"


async def alpha(name: str) -> str:
    """Say a name."""
    return f"alpha {name}"


async def beta(count: int) -> dict[str, int]:
    """Give a count back."""
    return {"count": count}


async def gamma() -> str:
    """Do nothing."""
    return "gamma"


def tools(*functions: Any) -> list[Tool]:
    return [Tool.from_function(function) for function in functions]


def app(*functions: Any, settings: Settings | None = None) -> Starlette:
    return build_app(
        build_server(tools(*functions)), settings or Settings(), OpenStub()
    )


@pytest.fixture
def lines(capture_logs: Capture) -> list[str]:
    return capture_logs.lines


@pytest.fixture
def capture_logs(monkeypatch: pytest.MonkeyPatch) -> Capture:
    handler = Capture()
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [handler])
    logging.getLogger("open_mcp").setLevel(logging.INFO)
    return handler


def tool_lines(lines: list[str]) -> list[dict[str, Any]]:
    found = [json.loads(line) for line in lines]
    return [line for line in found if line.get("event") == "tool_call"]


@asynccontextmanager
async def connected(url: str, version: str) -> AsyncIterator[Client]:
    mode = "legacy" if version == LEGACY else MODERN
    async with (
        httpx2.AsyncClient(headers=bearer(GOOD), timeout=30) as http,
        Client(
            streamable_http_client(f"{url}/mcp", http_client=http), mode=mode
        ) as session,
    ):
        yield session


async def listed(app: Starlette, version: str) -> bytes:
    async with serving(app) as url, client(url) as http:
        answer = await http.post(
            "/mcp",
            headers=headers(version, "tools/list"),
            json=body(version, "tools/list"),
        )
        assert answer.status_code == 200
        return answer.content


@pytest.mark.parametrize("version", VERSIONS)
async def test_the_tool_list_has_a_fixed_order(version: str) -> None:
    first = await listed(app(gamma, alpha, beta), version)
    assert first == await listed(app(beta, gamma, alpha), version)
    assert first.index(b'"alpha"') < first.index(b'"beta"') < first.index(b'"gamma"')


async def test_the_tool_list_can_be_cached_by_one_client() -> None:
    result = json.loads(await listed(app(alpha), MODERN))["result"]
    assert result["ttlMs"] == 3_600_000
    assert result["cacheScope"] == "private"


async def test_discover_can_be_cached_by_one_client() -> None:
    async with serving(app(alpha)) as url, client(url) as http:
        answer = await http.post(
            "/mcp",
            headers=headers(MODERN, "server/discover"),
            json=body(MODERN, "server/discover"),
        )
    result = answer.json()["result"]
    assert (result["ttlMs"], result["cacheScope"]) == (3_600_000, "private")


async def test_subscriptions_are_not_served() -> None:
    async with serving(app(alpha)) as url, client(url) as http:
        answer = await http.post(
            "/mcp",
            headers=headers(MODERN, "subscriptions/listen"),
            json=body(MODERN, "subscriptions/listen", {"notifications": {}}),
        )
    assert answer.json()["error"]["code"] == -32601


async def test_two_tools_with_one_name_are_refused() -> None:
    with pytest.raises(ValueError, match="alpha"):
        build_server(tools(alpha, beta, alpha))


async def test_a_tool_that_blocks_a_thread_is_refused() -> None:
    def blocking() -> str:
        return ""

    with pytest.raises(ValueError, match="blocking"):
        build_server(tools(blocking))


async def api_read() -> str:
    """Read from an API that says no."""
    transport = RecordingTransport(recorded("rate_limited"))
    async with ApiClient(Settings(), transport) as api:
        try:
            await api.get("/api/v1/clubs")
        finally:
            api_requests.append(len(transport.requests))
    return "unreachable"


api_requests: list[int] = []


async def recovers() -> str:
    """Read, fail, and answer anyway."""
    transport = RecordingTransport(recorded("not_found"))
    async with ApiClient(Settings(), transport) as api:
        try:
            await api.get("/api/v1/clubs")
        except ApiError:
            return "nothing there"
    return "unreachable"


async def recovers_then_crashes() -> str:
    """Read, fail, and then fail by accident."""
    await recovers()
    raise RuntimeError(PLANTED)


async def recovers_then_says_no() -> str:
    """Read, fail, and then fail on purpose."""
    await recovers()
    raise ToolError(PLANTED)


async def says_no() -> str:
    """Fail on purpose."""
    raise ToolError(PLANTED)


async def crashes() -> str:
    """Fail by accident."""
    raise RuntimeError(PLANTED)


async def protocol_error() -> str:
    """Answer with a JSON-RPC error."""
    raise MCPError(code=-32050, message=PLANTED)


CASES = [
    ("alpha", {"name": PLANTED}, "alpha", "ok"),
    ("alpha", {"name": [PLANTED]}, "alpha", "tool_error"),
    ("api_read", {}, "api_read", "rate_limited"),
    ("recovers", {}, "recovers", "ok"),
    ("recovers_then_crashes", {}, "recovers_then_crashes", "tool_error"),
    ("recovers_then_says_no", {}, "recovers_then_says_no", "tool_error"),
    ("says_no", {}, "says_no", "tool_error"),
    ("crashes", {}, "crashes", "tool_error"),
    ("protocol_error", {}, "protocol_error", "-32050"),
    (PLANTED, {}, "unknown", "tool_error"),
]


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize(("name", "arguments", "logged", "result"), CASES)
async def test_a_tool_call_writes_one_line(
    lines: list[str],
    version: str,
    name: str,
    arguments: dict[str, Any],
    logged: str,
    result: str,
) -> None:
    every = app(
        alpha,
        api_read,
        recovers,
        recovers_then_crashes,
        recovers_then_says_no,
        says_no,
        crashes,
        protocol_error,
    )
    async with serving(every) as url, client(url) as http:
        answer = await http.post("/mcp", **tool_call(version, name, arguments))
    [line] = tool_lines(lines)
    assert (line["tool"], line["result"]) == (logged, result)
    assert isinstance(line["duration_ms"], int)
    assert line["request_id"] == answer.headers["x-request-id"]
    assert not [line for line in lines if PLANTED in line]


@pytest.mark.parametrize("version", VERSIONS)
async def test_malformed_params_write_a_line(lines: list[str], version: str) -> None:
    async with serving(app(alpha)) as url, client(url) as http:
        await http.post(
            "/mcp",
            headers=headers(version, "tools/call", "alpha"),
            json=body(version, "tools/call", {"name": "alpha", "arguments": PLANTED}),
        )
    [line] = tool_lines(lines)
    assert (line["tool"], line["result"]) == ("alpha", "-32602")
    assert not [line for line in lines if PLANTED in line]


async def test_a_call_without_an_id_writes_no_line(lines: list[str]) -> None:
    ran: list[bool] = []

    async def runs() -> str:
        """Say that it ran."""
        ran.append(True)
        return ""

    call = tool_call(LEGACY, "runs")
    del call["json"]["id"]
    async with serving(app(alpha, runs)) as url, client(url) as http:
        assert (await http.post("/mcp", **call)).status_code == 202
        await http.post("/mcp", **tool_call(LEGACY, "alpha", {"name": "a"}))
    assert ran == []
    assert [line["tool"] for line in tool_lines(lines)] == ["alpha"]


@pytest.mark.parametrize("version", VERSIONS)
async def test_a_429_is_one_tool_error_with_the_wait(version: str) -> None:
    api_requests.clear()
    async with serving(app(api_read)) as url, connected(url, version) as session:
        result = await session.call_tool("api_read", {})
    assert isinstance(result, CallToolResult)
    assert result.is_error
    [content] = result.content
    assert isinstance(content, TextContent)
    assert "Wait 42 seconds" in content.text
    assert api_requests == [1]


@pytest.mark.parametrize("version", VERSIONS)
async def test_the_sdk_client_can_call_a_tool(version: str) -> None:
    async with serving(app(alpha, beta)) as url, connected(url, version) as session:
        assert [tool.name for tool in (await session.list_tools()).tools] == [
            "alpha",
            "beta",
        ]
        result = await session.call_tool("beta", {"count": 3})
    assert isinstance(result, CallToolResult)
    assert result.structured_content == {"count": 3}


# The token of each call


@pytest.mark.parametrize("version", VERSIONS)
async def test_calls_at_once_never_share_a_token(version: str) -> None:
    """Each tool call waits until all have started, so they all overlap."""
    everyone = asyncio.Barrier(8)
    transport = RecordingTransport(recorded("player"))

    async def reads(name: str) -> str:
        """Read as the player."""
        async with ApiClient(Settings(), transport) as api:
            await everyone.wait()
            await api.get("/api/v1/clubs", query={"name": name})
            await everyone.wait()
            await api.get("/api/v1/clubs", query={"name": name})
        return name

    async with serving(app(reads)) as url, client(url) as http:

        async def call(name: str) -> httpx2.Response:
            found = tool_call(version, "reads", {"name": name})
            found["headers"] |= bearer(f"{GOOD}-{name}")
            return await http.post("/mcp", **found)

        names = [f"player-{number}" for number in range(8)]
        answers = await asyncio.gather(*(call(name) for name in names))
    for name, answer in zip(names, answers, strict=True):
        assert name in answer.text
    assert len(transport.requests) == 16
    for request in transport.requests:
        expected = api_token_for(f"{GOOD}-{request.url.params['name']}")
        assert request.headers.get_list("authorization") == [f"Bearer {expected}"]


@pytest.mark.parametrize("version", VERSIONS)
async def test_a_tool_cannot_find_the_players_token(version: str) -> None:
    found: list[str] = []

    async def looks(ctx: Context) -> str:
        """Look everywhere that a tool can."""
        request = ctx.request_context.request
        found.append(repr(dict(ctx.headers or {})))
        found.append(repr(request.scope if request else None))
        found.append(repr(list(contextvars.copy_context().items())))
        return ""

    async with serving(app(looks)) as url, client(url) as http:
        await http.post("/mcp", **tool_call(version, "looks"))
    assert len(found) == 3
    assert GOOD not in "".join(found).replace(api_token_for(GOOD), "")


async def test_a_call_that_passed_no_sign_in_runs_no_tool() -> None:
    ran: list[bool] = []

    async def runs() -> str:
        """Say that it ran."""
        ran.append(True)
        return ""

    server = build_server(tools(runs))
    with pytest.raises(RuntimeError, match="sign-in"):
        await server.call_tool("runs", {})
    async with Client(server) as session:
        result = await session.call_tool("runs", {})
    assert isinstance(result, CallToolResult)
    assert result.is_error
    assert ran == []
