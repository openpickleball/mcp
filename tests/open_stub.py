"""A made-up OPEN for the exchange: it knows tokens by name, and counts."""

import asyncio
from collections.abc import Callable, Mapping
from urllib.parse import parse_qs

import httpx2

Answer = httpx2.Response | Exception

GOOD = "planted-player-token-good"


def api_token_for(token: str) -> str:
    """The API token that the stub gives for a player's token."""
    return f"{token}-at-the-api".replace(".", "-")


def grant(token: str, api_token: str | None = None) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "access_token": api_token or api_token_for(token),
            "issued_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "token_type": "Bearer",
            "expires_in": 60,
            "scope": "players:read",
        },
    )


def refuse(status: int, reason: str, text: str | None = None) -> httpx2.Response:
    body = {"error": "x", "reason": reason}
    if text is not None:
        body["error_description"] = text
    return httpx2.Response(status, json=body)


class OpenStub(httpx2.AsyncBaseTransport):
    """Grants every token, except those with an answer of their own."""

    def __init__(
        self, answers: Mapping[str, Callable[[], Answer]] | None = None
    ) -> None:
        self.answers = dict(answers or {})
        self.requests: list[httpx2.Request] = []
        self.tokens: list[str] = []
        self.closed = False
        # Clear it to hold each exchange until it is set again.
        self.open = asyncio.Event()
        self.open.set()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        [token] = parse_qs(request.content.decode())["subject_token"]
        self.requests.append(request)
        self.tokens.append(token)
        await self.open.wait()
        answer = self.answers[token]() if token in self.answers else grant(token)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def aclose(self) -> None:
        self.closed = True
