"""A server whose tools handle planted text, for `test_leaks.py`.

Run it as `python -m tests.leak_server <mode> <port> <file for the envelopes>`.
The mode `ours` starts it the way `python -m open_mcp` does. The mode
`defaults` starts the same tools with the libraries' own defaults.
"""

import logging
import sys
from collections.abc import Awaitable, Callable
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
from open_mcp.api import ApiClient
from open_mcp.app import build_app
from open_mcp.logs import configure_logging
from open_mcp.monitoring import init_sentry
from open_mcp.server import build_server
from open_mcp.settings import Settings
from tests.api_stub import RecordingTransport, recorded
from tests.envelopes import DSN, FileTransport
from tests.open_stub import OpenStub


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


async def reads(text: str) -> list[TextContent]:
    """Read the API, which refuses with text of its own."""
    transport = RecordingTransport(recorded("forbidden"))
    if DEFAULTS:
        async with httpx2.AsyncClient(transport=transport) as plain:
            await plain.get("https://api.example.org/", params={"q": "planted-read"})
    async with ApiClient(Settings(), transport) as api:
        await api.get("/api/v1/players/search", query={"q": "planted-read"})
    return []


TOOLS: list[Callable[..., Awaitable[object]]] = [echo, count, says_no, crashes, reads]
DEFAULTS = sys.argv[1] == "defaults"


def main() -> None:
    port, transport = int(sys.argv[2]), FileTransport(Path(sys.argv[3]))
    tools = [Tool.from_function(function) for function in TOOLS]
    if DEFAULTS:
        logging.basicConfig(level=logging.INFO)
        sentry_sdk.init(
            DSN,
            transport=transport,
            traces_sample_rate=1.0,
            integrations=[LoggingIntegration(event_level=logging.ERROR)],
        )
        app = MCPServer("leaks", tools=tools).streamable_http_app(stateless_http=True)
        uvicorn.run(app, port=port)
    else:
        settings = Settings(port=port, sentry_dsn=DSN)
        configure_logging()
        init_sentry(settings, transport)
        serve(build_app(build_server(tools), settings, OpenStub()), settings)


if __name__ == "__main__":
    main()
