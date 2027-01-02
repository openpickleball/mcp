"""A made-up OPEN on this machine, for `run.py`. It knows no real player.

Each page is as large as OPEN's pages can be for the limits in `run.py`: with
every field that OPEN sends, because the server reads those before it drops them,
and with the longest names.
"""

import json
import sys
from typing import Any
from urllib.parse import parse_qs

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from open_mcp.tools import READS
from tests.api_stub import recorded

# The most characters that OPEN allows in each.
LONGEST = {"display_name": 64, "name": 200, "city": 100, "region": 100}
# OPEN writes each character outside ASCII as an escape. This one takes the most:
# 12 bytes.
WIDE = "\U00020000"


async def exchange(request: Request) -> Response:
    form = parse_qs((await request.body()).decode())
    [token] = form["subject_token"]
    if not token.startswith("load-player-"):
        return JSONResponse({"reason": "invalid_subject_token"}, status_code=400)
    return JSONResponse(
        {
            "access_token": f"api-{token}",
            "token_type": "Bearer",
            "scope": "players:read",
        }
    )


def with_long_names(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: WIDE * LONGEST[key] if key in LONGEST else with_long_names(each)
            for key, each in value.items()
        }
    if isinstance(value, list):
        return [with_long_names(each) for each in value]
    return value


def largest(operation: str) -> Any:
    """The recorded answer of the operation, as long as it gets."""
    body = with_long_names(recorded(operation).json())
    match operation:
        case "list_player_matches":
            # Doubles, so four players, and a best of five.
            match = body["items"][0]
            match["games"] = [match["games"][0] | {"number": n} for n in range(1, 6)]
            # The name of an app can be longer than the others.
            match["sent_by_app"] = {"name": WIDE * 255}
            return body | {"items": [match] * 50, "count": 5000}
        case "list_player_rating_history":
            return body | {"items": [body["items"][0]] * 50, "count": 5000}
        case "search_players":
            player = body["items"][0]
            player["ratings"]["doubles"] = player["ratings"]["singles"]
            return body | {"items": [player] * 20}
        case "list_my_memberships":
            return [body[0]] * 10
        case _:
            return body


def reading(operation: str) -> Any:
    content = json.dumps(largest(operation)).encode()
    print(f"{operation}: {len(content) / 1000:.1f} kB", flush=True)

    async def read(request: Request) -> Response:
        return Response(content, media_type="application/json")

    return read


def main() -> None:
    reads = [Route(read.path, reading(read.operation_id)) for read in READS]
    app = Starlette(
        routes=[Route("/oauth/exchange/", exchange, methods=["POST"]), *reads]
    )
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")


if __name__ == "__main__":
    main()
