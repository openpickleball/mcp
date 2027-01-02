"""Serve the SDK's example server through OPEN's app.

The settings are the defaults, but the suite's own web page may call it. Its
`dns-rebinding-protection` scenario needs a local `Origin` that is accepted.

The suite cannot sign in, so `SignedIn` adds a made-up token to each request,
and `Grants` answers the exchange inside this process. The sign-in itself stays
in the path: nothing in `open_mcp` can turn it off.

`everything_server.py` makes its own `MCPServer`, with the tools the suite
calls. So the suite tests `build_app` and everything around it here, and the
tests in `tests/` cover `build_server`.
"""

import sys

import httpx2
from starlette.types import ASGIApp, Receive, Scope, Send

from conformance import everything_server
from open_mcp.__main__ import serve
from open_mcp.app import build_app
from open_mcp.logs import configure_logging
from open_mcp.settings import Settings


class SignedIn:
    """Sends each request on with a made-up token."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            token = (b"authorization", b"Bearer made-up-player-token")
            scope = {**scope, "headers": [*scope["headers"], token]}
        await self._app(scope, receive, send)


class Grants(httpx2.AsyncBaseTransport):
    """An OPEN that takes every token."""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        answer = {
            "access_token": "made-up-api-token-0001",
            "token_type": "Bearer",
            "scope": "players:read",
        }
        return httpx2.Response(200, json=answer)


def main() -> None:
    settings = Settings(port=int(sys.argv[1]), allowed_origins=("http://localhost:*",))
    configure_logging()
    app = build_app(everything_server.mcp, settings, Grants())
    serve(SignedIn(app), settings)


if __name__ == "__main__":
    main()
