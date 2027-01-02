"""Start the server: `python -m open_mcp`."""

import os
import signal
import socket
import sys
from types import FrameType

import sentry_sdk
import uvicorn
from starlette.types import ASGIApp

from open_mcp.api import ApiClient
from open_mcp.app import build_app
from open_mcp.logs import configure_logging, log_event
from open_mcp.monitoring import init_sentry
from open_mcp.server import build_server
from open_mcp.settings import Settings, SettingsError
from open_mcp.tools import build_tools

# How long open requests may take to end when the server stops. `docker stop`
# kills after 10 seconds, and the last error reports need some of them.
_SHUTDOWN_SECONDS = 5


class _Server(uvicorn.Server):
    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        # A port in use has ended the process by now.
        log_event("server_started")


def _stop(number: int, frame: FrameType | None) -> None:
    sys.exit(0)


def serve(app: ASGIApp, settings: Settings) -> None:
    """Run the app until a signal stops it."""
    config = uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        # uvicorn's own logs hold the path, the query, and the client's address.
        log_config=None,
        access_log=False,
        server_header=False,
        # Else uvicorn takes the client's address from X-Forwarded-For, which a
        # client can forge. `CLIENT_IP_HEADER` names the one header that counts.
        proxy_headers=False,
        ws="none",
        timeout_graceful_shutdown=_SHUTDOWN_SECONDS,
    )
    # uvicorn stops cleanly at these signals, puts these handlers back, and sends
    # itself the signal again. Python's own handlers would then end the process
    # with an error, or before the last reports are sent.
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    try:
        _Server(config).run()
    finally:
        sentry_sdk.flush(timeout=2)


def main() -> None:
    try:
        settings = Settings.from_env(os.environ)
    except SettingsError as error:
        sys.exit(str(error))
    configure_logging()
    init_sentry(settings)
    tools = build_tools(ApiClient(settings))
    serve(build_app(build_server(tools), settings), settings)


if __name__ == "__main__":
    main()
