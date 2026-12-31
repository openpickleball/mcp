"""Start the server: `python -m open_mcp`."""

import os
import sys

import sentry_sdk
import uvicorn
from starlette.types import ASGIApp

from open_mcp.app import build_app
from open_mcp.logs import configure_logging, log_event
from open_mcp.monitoring import init_sentry
from open_mcp.server import build_server
from open_mcp.settings import Settings, SettingsError

# How long open requests may take to end when the server stops.
_SHUTDOWN_SECONDS = 10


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
        # Nothing here uses the client's address.
        proxy_headers=False,
        ws="none",
        timeout_graceful_shutdown=_SHUTDOWN_SECONDS,
    )
    log_event("server_started")
    try:
        uvicorn.Server(config).run()
    finally:
        sentry_sdk.flush(timeout=2)


def main() -> None:
    try:
        settings = Settings.from_env(os.environ)
    except SettingsError as error:
        sys.exit(str(error))
    configure_logging()
    init_sentry(settings)
    # The tools are openpickleball/backend#252.
    serve(build_app(build_server([]), settings), settings)


if __name__ == "__main__":
    main()
