"""The HTTP app: MCP at `/mcp` behind limits, and a health check outside them."""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from open_mcp.logs import log_event, request_id
from open_mcp.server import ToolLogMiddleware
from open_mcp.settings import Settings

# How long a client may take to receive the end of a request that timed out.
_LAST_SEND_SECONDS = 1


def build_app(server: MCPServer, settings: Settings) -> Starlette:
    """Serve an MCP server without sessions, and log its tool calls."""
    server.middleware.append(ToolLogMiddleware(server))
    mcp = server.streamable_http_app(
        stateless_http=True,
        max_request_body_size=settings.max_request_bytes,
        transport_security=TransportSecuritySettings(
            allowed_hosts=list(settings.allowed_hosts),
            allowed_origins=list(settings.allowed_origins),
        ),
    )

    # Starlette does not start a mounted app's own lifespan.
    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with mcp.router.lifespan_context(mcp):
            yield

    return Starlette(
        routes=[
            Route("/health", _health, methods=["GET"]),
            Mount("/", RequestLimits(mcp, settings)),
        ],
        lifespan=lifespan,
    )


async def _health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})


class RequestLimits:
    """Gives each request an id, a slot, and a time limit. It buffers nothing.

    A request that finds no free slot is refused at once and never waits.
    """

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self._app = app
        self._free_slots = settings.max_concurrent_requests
        self._timeout = settings.request_timeout

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        rid = str(uuid.uuid4())
        token = request_id.set(rid)
        answer = _Answer(send, rid)
        start = time.perf_counter()
        event = "request_refused"
        try:
            if self._free_slots < 1:
                await _refusal(503, "The server is busy. Try again in a moment.")(
                    scope, receive, answer.send
                )
            elif await self._times_out(scope, receive, answer.send):
                event = "request_timeout"
                await self._finish(scope, receive, answer)
        finally:
            if event == "request_timeout" or (answer.status or 0) >= 400:
                log_event(
                    event,
                    result=str(answer.status),
                    duration_ms=round((time.perf_counter() - start) * 1000),
                )
            request_id.reset(token)

    async def _times_out(self, scope: Scope, receive: Receive, send: Send) -> bool:
        """Run the request in a slot. The time covers the body and the answer."""
        self._free_slots -= 1
        try:
            async with asyncio.timeout(self._timeout) as limit:
                await self._app(scope, receive, send)
        except TimeoutError:
            if not limit.expired():
                raise
        finally:
            self._free_slots += 1
        return limit.expired()

    async def _finish(self, scope: Scope, receive: Receive, answer: "_Answer") -> None:
        # A client that does not read would hold this for ever.
        with suppress(TimeoutError):
            async with asyncio.timeout(_LAST_SEND_SECONDS):
                if answer.status is None:
                    refusal = _refusal(504, "The request took too long.")
                    await refusal(scope, receive, answer.send)
                elif not answer.finished:
                    await answer.send({"type": "http.response.body", "body": b""})


class _Answer:
    """Adds the request id to an answer, and knows how far the answer got."""

    def __init__(self, send: Send, rid: str) -> None:
        self._send = send
        self._rid = rid
        self.status: int | None = None
        self.finished = False

    async def send(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            MutableHeaders(scope=message)["X-Request-ID"] = self._rid
        elif message["type"] == "http.response.body":
            self.finished = not message.get("more_body", False)
        await self._send(message)


def _refusal(status: int, text: str) -> JSONResponse:
    """A JSON-RPC error without an id, as the SDK answers what it refuses."""
    return JSONResponse(
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": text}},
        status_code=status,
        headers={"Retry-After": "1"} if status == 503 else None,
    )
