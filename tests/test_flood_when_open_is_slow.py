"""A flood from one address leaves places for others, however slow OPEN is."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
import pytest
from starlette.responses import PlainTextResponse
from starlette.types import Receive, Scope, Send

from open_mcp.app import RequestLimits
from open_mcp.exchange import Exchange
from open_mcp.settings import Settings
from open_mcp.sign_in import SignIn
from tests.open_stub import OpenStub, refuse

pytestmark = pytest.mark.anyio

# One real second stands for ten, for OPEN, the clients, and the limit alike.
FASTER = 10
FLOODED, OTHER = "203.0.113.1", "203.0.113.2"


def clock() -> float:
    return time.monotonic() * FASTER


async def sleep(seconds: float) -> None:
    await asyncio.sleep(seconds / FASTER)


class SlowOpen(OpenStub):
    """Answers after some time, and refuses junk."""

    seconds = 0.0

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        answer = await super().handle_async_request(request)
        token = self.tokens[-1]
        await sleep(self.seconds)
        return refuse(400, "invalid_subject_token") if "junk" in token else answer


class Server:
    def __init__(self, http: httpx2.AsyncClient, stub: SlowOpen) -> None:
        self.http = http
        self.stub = stub
        self.junk = 0

    async def send(self, token: str, ip: str) -> httpx2.Response:
        headers = {"authorization": f"Bearer {token}", "x-test-ip": ip}
        return await self.http.post("/mcp", headers=headers)

    async def send_junk(self) -> int:
        self.junk += 1
        answer = await self.send(f"planted-junk-token-{self.junk:06}", FLOODED)
        return answer.status_code


@asynccontextmanager
async def server() -> AsyncIterator[Server]:
    async def behind(scope: Scope, receive: Receive, send: Send) -> None:
        await PlainTextResponse("behind")(scope, receive, send)

    settings, stub = Settings(client_ip_header="x-test-ip"), SlowOpen()
    async with Exchange(settings, stub) as exchange:
        app = RequestLimits(SignIn(behind, exchange, settings, clock), settings)
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://localhost:8080"
        ) as http:
            yield Server(http, stub)


@pytest.mark.parametrize("emptied", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("seconds", [1, 5])
async def test_a_flood_from_one_address_leaves_places_for_another(
    seconds: float, emptied: bool
) -> None:
    async with server() as found:
        if emptied:
            for _ in range(60):
                assert await found.send_junk() == 401
        found.stub.seconds = seconds

        async def flood() -> None:
            while True:
                await found.send_junk()
                await sleep(0.3)

        flooding = [asyncio.create_task(flood()) for _ in range(40)]
        await sleep(3)
        players = []
        for number in range(30):
            token = f"planted-new-player-{number:04}"
            players.append(asyncio.create_task(found.send(token, OTHER)))
            await sleep(1)
        answers = [(await player).status_code for player in players]
        for task in flooding:
            task.cancel()
        await asyncio.gather(*flooding, return_exceptions=True)
    assert answers == [200] * 30


async def test_many_new_players_at_one_address_after_a_restart() -> None:
    async with server() as found:
        found.stub.seconds = 1

        async def player(number: int) -> int:
            for attempt in range(1, 31):
                answer = await found.send(f"planted-new-player-{number:04}", FLOODED)
                if answer.status_code == 200:
                    return attempt
                assert answer.status_code == 429
                await sleep(int(answer.headers["retry-after"]))
            raise AssertionError("This player never got in.")

        tries = await asyncio.gather(*(player(number) for number in range(40)))
    assert max(tries) <= 12
