"""A made-up OPEN on this machine, for `run.py`. It knows no real player.

Each page is as large as OPEN's pages can be for the limits in `run.py`, with
every field that OPEN sends, because the server reads those before it drops them.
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

from tests.api_stub import recorded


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


def largest(operation: str) -> Any:
    """The recorded answer of the operation, as long as it gets."""
    body = recorded(operation).json()
    match operation:
        case "list_player_matches":
            # Doubles, so four players, and a best of five.
            match = body["items"][0]
            match["games"] = [match["games"][0] | {"number": n} for n in range(1, 6)]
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


PATHS = {
    "/me/player-code": "get_my_player_code",
    "/me/clubs": "list_my_memberships",
    "/players/search": "search_players",
    "/players/{code}": "get_player",
    "/players/{code}/ratings": "get_player_ratings",
    "/players/{code}/rating-history": "list_player_rating_history",
    "/players/{code}/matches": "list_player_matches",
}


def reading(operation: str) -> Any:
    content = json.dumps(largest(operation)).encode()
    print(f"{operation}: {len(content) / 1000:.1f} kB", flush=True)

    async def read(request: Request) -> Response:
        return Response(content, media_type="application/json")

    return read


def main() -> None:
    reads = [
        Route(f"/api/v1{path}", reading(operation)) for path, operation in PATHS.items()
    ]
    app = Starlette(
        routes=[Route("/oauth/exchange/", exchange, methods=["POST"]), *reads]
    )
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")


if __name__ == "__main__":
    main()
