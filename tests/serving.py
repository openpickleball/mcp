"""Run an app on a real port, and speak raw MCP to it."""

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import uvicorn
from starlette.types import ASGIApp

from tests.open_stub import GOOD

LEGACY = "2025-11-25"
MODERN = "2026-07-28"
VERSIONS = (LEGACY, MODERN)


@asynccontextmanager
async def serving(app: ASGIApp) -> AsyncIterator[str]:
    """Serve the app on a free port and give its address."""
    config = uvicorn.Config(
        app, port=0, log_config=None, access_log=False, timeout_graceful_shutdown=1
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


def bearer(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


def headers(version: str, method: str, name: str | None = None) -> dict[str, str]:
    """What a client that is signed in sends."""
    found = {
        **bearer(GOOD),
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
        "mcp-protocol-version": version,
    }
    if version == MODERN:
        found["mcp-method"] = method
        if name is not None:
            found["mcp-name"] = name
    return found


def body(
    version: str, method: str, params: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    fields = dict(params or {})
    if version == MODERN:
        fields["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": version,
            "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
        }
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": fields}


def tool_call(
    version: str, name: str, arguments: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The `headers` and `json` of a request that calls a tool."""
    return {
        "headers": headers(version, "tools/call", name),
        "json": body(
            version, "tools/call", {"name": name, "arguments": dict(arguments or {})}
        ),
    }


def initialize() -> dict[str, Any]:
    params = {
        "protocolVersion": LEGACY,
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    }
    return {
        "headers": headers(LEGACY, "initialize"),
        "json": body(LEGACY, "initialize", params),
    }


def client(url: str) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(base_url=url, trust_env=False, timeout=10)
