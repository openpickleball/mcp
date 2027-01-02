"""A client that sends slowly, or does not read, cannot hold the server's slots."""

import asyncio
import logging

import pytest

from tests.serving import MODERN, VERSIONS, client, serving, tool_call
from tests.test_app import app, errors, events, open_socket, raw, works
from tests.test_logs import Capture

pytestmark = pytest.mark.anyio


@pytest.fixture
def lines(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    handler = Capture()
    monkeypatch.setattr(logging.getLogger(), "handlers", [handler])
    logging.getLogger("open_mcp").setLevel(logging.INFO)
    return handler.lines


@pytest.fixture
def short(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("open_mcp.sign_in.BODY_SECONDS", 0.5, raising=False)


def unfinished(version: str, player: int = 0) -> bytes:
    """A request whose body stops after its first part."""
    call = tool_call(version, "quick")
    call["headers"]["authorization"] = f"Bearer planted-slow-player-{player}"
    return raw(call, length=5000)


@pytest.mark.parametrize("version", VERSIONS)
async def test_a_body_that_does_not_arrive_ends_the_connection(
    lines: list[str], short: None, version: str
) -> None:
    async with serving(app()) as url:
        reader, writer = await open_socket(url)
        writer.write(unfinished(version))
        async with asyncio.timeout(3):
            received = (await reader.read()).decode()
        writer.close()
    assert received.startswith("HTTP/1.1 408 ")
    assert "connection: close" in received.lower()
    assert "www-authenticate" not in received.lower()
    event = events(lines)[0]
    assert (event["event"], event["result"]) == ("request_refused", "408")
    assert errors(lines) == []


async def test_a_body_in_small_parts_has_no_more_time(short: None) -> None:
    async with serving(app()) as url:
        reader, writer = await open_socket(url)
        writer.write(unfinished(MODERN))

        async def drip() -> None:
            while True:
                writer.write(b" ")
                await asyncio.sleep(0.1)

        dripping = asyncio.create_task(drip())
        async with asyncio.timeout(3):
            assert b" 408 " in await reader.readline()
        dripping.cancel()
        writer.close()


async def test_four_players_cannot_hold_every_slot(short: None) -> None:
    async with serving(app()) as url, client(url) as http:
        writers = []
        for number in range(32):
            _, writer = await open_socket(url)
            writer.write(unfinished(MODERN, number % 4))
            writers.append(writer)
        async with asyncio.timeout(3):
            while await works(http):
                await asyncio.sleep(0.01)
            while not await works(http):
                await asyncio.sleep(0.05)
        for writer in writers:
            writer.close()


async def test_refusals_that_nobody_reads_hold_no_slot(lines: list[str]) -> None:
    call = tool_call(MODERN, "quick")
    del call["headers"]["authorization"]
    many = raw(call) * 30_000
    async with (
        serving(app(max_concurrent_requests=4)) as url,
        client(url) as http,
    ):
        writers = []
        for _ in range(8):
            _, writer = await open_socket(url)
            writer.write(many)
            writers.append(writer)
        # Wait until the answers fill the buffers, and no more are written.
        before = -1
        async with asyncio.timeout(20):
            while before != len(lines):
                before = len(lines)
                await asyncio.sleep(0.5)
        for _ in range(5):
            assert await works(http)
        for writer in writers:
            writer.transport.abort()
        await asyncio.sleep(0.2)
    assert before < 8 * 30_000
    assert errors(lines) == []


async def test_an_answer_that_nobody_reads_is_no_crash(lines: list[str]) -> None:
    call = tool_call(MODERN, "quick")
    del call["headers"]["authorization"]
    async with serving(app(request_timeout=0.5)) as url:
        _, writer = await open_socket(url)
        writer.write(raw(call) * 30_000)
        async with asyncio.timeout(20):
            while "request_timeout" not in [event["event"] for event in events(lines)]:
                await asyncio.sleep(0.1)
        writer.transport.abort()
        await asyncio.sleep(0.2)
    assert errors(lines) == []
