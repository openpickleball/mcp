"""Serve the SDK's example server through OPEN's app.

The settings are the defaults, but the suite's own web page may call it. Its
`dns-rebinding-protection` scenario needs a local `Origin` that is accepted.

`everything_server.py` makes its own `MCPServer`, with the tools the suite
calls. So the suite tests `build_app` and everything around it here, and the
tests in `tests/` cover `build_server`.
"""

import sys

from conformance import everything_server
from open_mcp.__main__ import serve
from open_mcp.app import build_app
from open_mcp.logs import configure_logging
from open_mcp.settings import Settings


def main() -> None:
    settings = Settings(port=int(sys.argv[1]), allowed_origins=("http://localhost:*",))
    configure_logging()
    serve(build_app(everything_server.mcp, settings), settings)


if __name__ == "__main__":
    main()
