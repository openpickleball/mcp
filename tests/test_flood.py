"""Junk tokens slow down who shares their address, and lock nobody out."""

import asyncio
from collections.abc import Iterable
from typing import Any

import httpx2
import pytest

from open_mcp.app import build_app
from open_mcp.server import build_server
from open_mcp.settings import Settings
from tests.open_stub import OpenStub, refuse
from tests.serving import MODERN, body, client, headers, serving

pytestmark = pytest.mark.anyio

IP = "x-test-ip"


class SlowOpen(OpenStub):
    """Takes its time, and refuses junk. Junk in `held` gets no answer at all."""

    def __init__(self, seconds: float, held: Iterable[str] = ()) -> None:
        super().__init__()
        self._seconds = seconds
        self._held = set(held)
        self.waiting = 0

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        answer = await super().handle_async_request(request)
        token = self.tokens[-1]
        if token in self._held:
            self.waiting += 1
            await asyncio.Event().wait()
        await asyncio.sleep(self._seconds)
        return refuse(400, "invalid_subject_token") if "junk" in token else answer


def app(stub: OpenStub, **settings: Any) -> Any:
    return build_app(build_server([]), Settings(client_ip_header=IP, **settings), stub)


async def send(http: httpx2.AsyncClient, token: str, ip: str) -> httpx2.Response:
    found = headers(MODERN, "tools/list")
    found |= {"authorization": f"Bearer {token}", IP: ip}
    return await http.post("/mcp", headers=found, json=body(MODERN, "tools/list"))


async def test_new_players_get_in_while_their_address_is_flooded() -> None:
    ip, statuses, tries = "203.0.113.1", list[int](), list[int]()
    async with (
        serving(app(SlowOpen(0.02), failed_tokens_per_minute=5)) as url,
        client(url) as http,
        asyncio.TaskGroup() as flood,
    ):

        async def junk() -> None:
            async with asyncio.TaskGroup() as group:
                number = 0
                while True:
                    token = f"planted-junk-token-{number:06}"
                    group.create_task(send(http, token, ip))
                    number += 1
                    await asyncio.sleep(0.02)

        async def player(number: int) -> None:
            for attempt in range(1, 21):
                answer = await send(http, f"planted-new-player-{number:04}", ip)
                statuses.append(answer.status_code)
                if answer.status_code != 429:
                    tries.append(attempt)
                    return
                # A tenth of the wait, so that the test is short.
                await asyncio.sleep(min(int(answer.headers["retry-after"]), 1) / 10)

        flooding = flood.create_task(junk())
        await asyncio.sleep(0.5)
        async with asyncio.TaskGroup() as group:
            for number in range(40):
                group.create_task(player(number))
                await asyncio.sleep(0.05)
        flooding.cancel()

    assert set(statuses) <= {200, 429}
    assert statuses.count(200) == 40
    assert sorted(tries)[20] <= 3


async def test_junk_from_many_addresses_leaves_slots_for_known_tokens() -> None:
    junk = [f"planted-junk-token-{number:04}" for number in range(40)]
    stub = SlowOpen(0, held=junk)
    async with (
        serving(app(stub, max_concurrent_requests=8)) as url,
        client(url) as http,
    ):
        good = "planted-known-player-token"
        assert (await send(http, good, "203.0.113.200")).status_code == 200
        flood = [
            asyncio.create_task(send(http, token, f"203.0.113.{number}"))
            for number, token in enumerate(junk)
        ]
        async with asyncio.timeout(5):
            while stub.waiting + sum(task.done() for task in flood) < len(junk):
                await asyncio.sleep(0.01)
        assert (await send(http, good, "203.0.113.200")).status_code == 200
        for task in flood:
            task.cancel()
        await asyncio.gather(*flood, return_exceptions=True)


async def test_a_client_with_a_whole_ipv6_block_is_one_source() -> None:
    junk = [f"planted-junk-token-{number:04}" for number in range(8)]
    stub = SlowOpen(0, held=junk[3:])
    async with (
        serving(app(stub, failed_tokens_per_minute=3)) as url,
        client(url) as http,
    ):
        for number in range(3):
            await send(http, junk[number], f"2001:db8:1:{number}::1")
        flood = [
            asyncio.create_task(send(http, junk[number], f"2001:db8:1:{number}::1"))
            for number in range(3, 8)
        ]
        async with asyncio.timeout(5):
            while stub.waiting + sum(task.done() for task in flood) < len(flood):
                await asyncio.sleep(0.01)
        assert stub.waiting == 2
        for task in flood:
            task.cancel()
        await asyncio.gather(*flood, return_exceptions=True)
