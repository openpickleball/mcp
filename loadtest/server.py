"""The real server with one made-up tool, for `run.py`. It runs in the image."""

import os
from typing import Any

from mcp.server.mcpserver.tools import Tool

from open_mcp.__main__ import serve
from open_mcp.api import ApiClient
from open_mcp.app import build_app
from open_mcp.logs import configure_logging
from open_mcp.server import build_server
from open_mcp.settings import Settings


def main() -> None:
    settings = Settings.from_env(os.environ)
    api = ApiClient(settings)

    async def reads() -> dict[str, Any]:
        """Read a large answer and give it back."""
        answer: dict[str, Any] = await api.get("/api/v1/players/search")
        return answer

    configure_logging()
    serve(build_app(build_server([Tool.from_function(reads)]), settings), settings)


if __name__ == "__main__":
    main()
