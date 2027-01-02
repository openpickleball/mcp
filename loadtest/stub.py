"""A made-up OPEN on this machine, for `run.py`. It knows no real player."""

import json
import sys
from urllib.parse import parse_qs

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route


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


def main() -> None:
    port, kilobytes = int(sys.argv[1]), int(sys.argv[2])
    player = {"code": "P7K2M9QX", "display_name": "Made Up P.", "rating": 1234}
    count = kilobytes * 1000 // len(json.dumps(player))
    answer = json.dumps({"items": [player] * count}).encode()

    async def search(request: Request) -> Response:
        return Response(answer, media_type="application/json")

    app = Starlette(
        routes=[
            Route("/oauth/exchange/", exchange, methods=["POST"]),
            Route("/api/v1/players/search", search),
        ]
    )
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
