"""The HTTP app: MCP at `/mcp` behind limits, and a health check outside them."""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar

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

# How long a client may take to receive the last part of a started answer.
_LAST_SEND_SECONDS = 1

_timed_out: ContextVar[bool] = ContextVar("timed_out", default=False)


def _is_news(record: logging.LogRecord) -> bool:
    """False for what uvicorn says about a request that this server gave up on.

    Its `request_timeout` line already tells what happened, and it is no crash.
    """
    return not _timed_out.get()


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

    # Also stops the records before Sentry sees them. Adding it again does nothing.
    logging.getLogger("uvicorn.error").addFilter(_is_news)

    # Starlette does not start a mounted app's own lifespan.
    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with mcp.router.lifespan_context(mcp):
            yield

    app = Starlette(
        routes=[
            Route("/health", _health, methods=["GET"]),
            Mount("/", RequestLimits(mcp, settings)),
        ],
        lifespan=lifespan,
    )
    # A redirect to the path without its final slash would name the caller's
    # Host, and would come before the Host and Origin checks.
    mcp.router.redirect_slashes = False
    app.router.redirect_slashes = False
    return app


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
        # Not reset at the end: uvicorn runs each request in its own task, and logs
        # an exception that leaves this app in that task. So both are set here,
        # since the next request's task can start with a copy of this one's.
        request_id.set(rid)
        _timed_out.set(False)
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
                _timed_out.set(True)
        finally:
            status = answer.status or (504 if event == "request_timeout" else 0)
            if event == "request_timeout" or status >= 400:
                log_event(
                    event,
                    result=str(status),
                    duration_ms=round((time.perf_counter() - start) * 1000),
                )
        if event == "request_timeout":
            await self._finish(scope, receive, answer)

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
        """Send what is missing. The request holds no slot any more."""
        if answer.status is None:
            # No time limit: it can wait behind an answer that the client does not
            # read, and uvicorn would wait as long to send an error of its own.
            refusal = _refusal(504, "The request took too long.")
            await refusal(scope, receive, answer.send)
        elif not answer.finished:
            # uvicorn closes the connection if the client does not read in time.
            with suppress(TimeoutError):
                async with asyncio.timeout(_LAST_SEND_SECONDS):
                    await answer.send({"type": "http.response.body", "body": b""})


class _Answer:
    """Adds the request id to an answer, and knows how far the answer got.

    uvicorn waits for room before it takes a message, so a message counts only
    when `send` has returned. One that was stopped while it waited was not sent.
    """

    def __init__(self, send: Send, rid: str) -> None:
        self._send = send
        self._rid = rid
        self.status: int | None = None
        self.finished = False

    async def send(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            MutableHeaders(scope=message)["X-Request-ID"] = self._rid
        await self._send(message)
        if message["type"] == "http.response.start":
            self.status = message["status"]
        elif message["type"] == "http.response.body":
            self.finished = not message.get("more_body", False)


def _refusal(status: int, text: str) -> JSONResponse:
    """A JSON-RPC error without an id, as the SDK answers what it refuses."""
    return JSONResponse(
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": text}},
        status_code=status,
        headers={"Retry-After": "1"} if status == 503 else None,
    )
