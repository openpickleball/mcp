"""The HTTP app: MCP at `/mcp` behind limits and the sign-in.

Only the health check and the sign-in's metadata are outside them.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar

import httpx2
from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from open_mcp.exchange import Exchange
from open_mcp.logs import ExchangeCounts, log_event, request_id
from open_mcp.server import ToolLogMiddleware
from open_mcp.settings import Settings
from open_mcp.sign_in import (
    GIVE_BACK,
    MCP_PATH,
    METADATA_PATH,
    SignIn,
    metadata,
    refusal,
    security_settings,
)

# How long a client may take to receive the last part of a started answer.
_LAST_SEND_SECONDS = 1
COUNTS_SECONDS: float = 60

_timed_out: ContextVar[bool] = ContextVar("timed_out", default=False)


def _is_news(record: logging.LogRecord) -> bool:
    """False for what uvicorn says about a request that this server gave up on.

    Its `request_timeout` line already tells what happened, and it is no crash.
    """
    return not _timed_out.get()


def build_app(
    server: MCPServer,
    settings: Settings,
    exchange_transport: httpx2.AsyncBaseTransport | None = None,
) -> Starlette:
    """Serve an MCP server without sessions, and log its tool calls.

    `exchange_transport` takes the place of the network to OPEN's exchange.
    """
    server.middleware.append(ToolLogMiddleware(server))
    mcp = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        max_request_body_size=settings.max_request_bytes,
        transport_security=security_settings(settings),
    )
    exchange = Exchange(settings, exchange_transport)

    # Also stops the records before Sentry sees them. Adding it again does nothing.
    logging.getLogger("uvicorn.error").addFilter(_is_news)

    # Starlette does not start a mounted app's own lifespan.
    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with exchange, mcp.router.lifespan_context(mcp):
            writing = asyncio.create_task(_write_counts(exchange.counts))
            try:
                yield
            finally:
                writing.cancel()
                await asyncio.gather(writing, return_exceptions=True)
                exchange.counts.write()

    app = Starlette(
        routes=[
            Route("/health", _health, methods=["GET"]),
            Route(METADATA_PATH, metadata, methods=["GET"]),
            Mount("/", RequestLimits(SignIn(mcp, exchange, settings), settings)),
        ],
        lifespan=lifespan,
    )
    # A redirect to the path without its final slash would name the caller's
    # Host, and would come before the Host and Origin checks.
    mcp.router.redirect_slashes = False
    app.router.redirect_slashes = False
    return app


async def _write_counts(counts: ExchangeCounts) -> None:
    while True:
        await asyncio.sleep(COUNTS_SECONDS)
        counts.write()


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
                await refusal(
                    503, "The server is busy. Try again in a moment.", wait=1
                )(scope, receive, answer.send)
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
        held = True

        def give_back() -> None:
            nonlocal held
            self._free_slots += held
            held = False

        self._free_slots -= 1
        try:
            async with asyncio.timeout(self._timeout) as limit:
                await self._app({**scope, GIVE_BACK: give_back}, receive, send)
        except TimeoutError:
            if not limit.expired():
                raise
        finally:
            give_back()
        return limit.expired()

    async def _finish(self, scope: Scope, receive: Receive, answer: "_Answer") -> None:
        """Send what is missing. The request holds no slot any more."""
        if answer.status is None:
            # No time limit: it can wait behind an answer that the client does not
            # read, and uvicorn would wait as long to send an error of its own.
            late = refusal(504, "The request took too long.")
            await late(scope, receive, answer.send)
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
