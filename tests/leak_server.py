"""A server whose tools handle planted text, for `test_leaks.py`.

Run it as `python -m tests.leak_server <mode> <port> <file for the envelopes>`.
The mode `ours` starts it the way `python -m open_mcp` does. The mode
`defaults` starts the same tools with the libraries' own defaults.
"""

import logging
import sys
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from pathlib import Path

import httpx2
import sentry_sdk
import uvicorn
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from mcp.types import TextContent
from sentry_sdk.integrations.logging import LoggingIntegration

from open_mcp.__main__ import serve
from open_mcp.api import ApiClient, acting_with
from open_mcp.app import build_app
from open_mcp.exchange import CLIENT_ID
from open_mcp.logs import configure_logging
from open_mcp.monitoring import init_sentry
from open_mcp.server import build_server
from open_mcp.settings import Settings
from open_mcp.tools import build_tools
from tests.api_stub import RecordingTransport, recorded
from tests.envelopes import DSN, FileTransport
from tests.open_stub import Answer, OpenStub, grant, refuse


async def echo(text: str, ctx: Context) -> str:
    """Answer with text of its own, after a library logs the input and the token."""
    token = (ctx.headers or {}).get("authorization")
    logging.getLogger("library").warning("%s %s", text, token, extra={"text": text})
    return "planted-output"


async def count(number: int) -> str:
    """Take a number."""
    return str(number)


async def says_no(text: str) -> str:
    """Fail on purpose."""
    raise ToolError("planted-tool-error")


async def crashes(text: str, ctx: Context) -> str:
    """Fail by accident, with a cause and a group."""
    try:
        raise KeyError("planted-cause")
    except KeyError as error:
        members = [ValueError("planted-member"), OSError("planted-member")]
        raise ExceptionGroup("planted-crash", members) from error


def exchange_pair() -> httpx2.BasicAuth:
    return httpx2.BasicAuth(CLIENT_ID, EXCHANGE_SECRET)


async def reads(text: str) -> list[TextContent]:
    """Read the API, which refuses with text of its own."""
    transport = RecordingTransport(recorded("forbidden"))
    if DEFAULTS:
        async with httpx2.AsyncClient(transport=transport) as plain:
            await plain.get("https://api.example.org/", params={"q": "planted-read"})
        try:
            async with httpx2.AsyncClient(transport=RaisesTheRequest()) as plain:
                await plain.post("https://api.example.org/", auth=exchange_pair())
        except RuntimeError:
            logging.getLogger("library").exception("The exchange failed.")
    with acting_with(API_TOKEN) if DEFAULTS else nullcontext():
        async with ApiClient(Settings(), transport) as api:
            await api.get("/api/v1/players/search", query={"q": "planted-read"})
    return []


class RaisesTheRequest(httpx2.AsyncBaseTransport):
    """Fails with all that it was sent in the exception."""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError(
            request.headers.get("authorization"), request.content, "planted-network"
        )


async def reads_badly() -> str:
    """Read the API, and crash with the request and its token in the exception."""
    with acting_with(API_TOKEN) if DEFAULTS else nullcontext():
        async with ApiClient(Settings(), RaisesTheRequest()) as api:
            await api.get("/api/v1/clubs")
    return "unreachable"


class NamesPlayers(httpx2.AsyncBaseTransport):
    """Names a player. What a search finds has no code, which fits no tool."""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/search"):
            found = {"items": [{"display_name": "planted-misfit"}], "has_more": None}
            return httpx2.Response(200, json=found)
        player = {"code": "P-7K3M-QX9H", "display_name": "planted-display-name"}
        return httpx2.Response(200, json=player | {"city": None, "region": None})


API_TOKEN = "planted-api-token-abcdef"
EXCHANGE_SECRET = "planted-secret"


class LeakyOpen(OpenStub):
    """Crashes for one token, with the secret and that token in the exception."""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        answer = await super().handle_async_request(request)
        if self.tokens[-1] == "planted-token-of-crash-player":
            raise RuntimeError(
                request.headers["authorization"], request.content, "planted-network"
            )
        return answer


# Each way an exchange can end, for a token of its own.
OPEN: dict[str, Callable[[], Answer]] = {
    "planted-player-token": lambda: grant("x", API_TOKEN),
    "planted-token-of-held-player": lambda: refuse(
        403, "mfa_required", "planted-held-text"
    ),
    "planted-token-of-refused-player": lambda: refuse(
        400, "invalid_subject_token", "planted-answer"
    ),
    "planted-token-of-limited-player": lambda: httpx2.Response(
        429, text="planted-answer", headers={"retry-after": "planted-wait"}
    ),
    "planted-token-of-broken-player": lambda: refuse(
        401, "planted-reason", "planted-answer"
    ),
    "planted-token-of-down-player": lambda: httpx2.ConnectError("planted-network"),
}


TOOLS: list[Callable[..., Awaitable[object]]] = [
    echo,
    count,
    says_no,
    crashes,
    reads,
    reads_badly,
]
DEFAULTS = sys.argv[1] == "defaults"


def main() -> None:
    port, transport = int(sys.argv[2]), FileTransport(Path(sys.argv[3]))
    tools = [Tool.from_function(function) for function in TOOLS]
    # And the real ones, which answer with names.
    tools += build_tools(ApiClient(Settings(), NamesPlayers()))
    if DEFAULTS:
        logging.basicConfig(level=logging.INFO)
        sentry_sdk.init(
            DSN,
            transport=transport,
            traces_sample_rate=1.0,
            integrations=[LoggingIntegration(event_level=logging.ERROR)],
        )
        app = MCPServer("leaks", tools=tools).streamable_http_app(stateless_http=True)
        # The real tools look for the token of the call, which only ours sets.
        with acting_with(API_TOKEN):
            uvicorn.run(app, port=port)
    else:
        settings = Settings(port=port, sentry_dsn=DSN, exchange_secret=EXCHANGE_SECRET)
        configure_logging()
        init_sentry(settings, transport)
        serve(build_app(build_server(tools), settings, LeakyOpen(OPEN)), settings)


if __name__ == "__main__":
    main()
