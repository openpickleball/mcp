"""The exchange sends one narrow POST, and every answer becomes one outcome."""

import asyncio
import base64
import traceback
from typing import Any
from urllib.parse import parse_qsl

import httpx2
import pytest

from open_mcp import exchange
from open_mcp.exchange import (
    Exchange,
    Granted,
    Held,
    Outcome,
    Refused,
    Throttled,
    Unavailable,
)
from open_mcp.settings import Settings
from open_mcp.transport import RefusedRequestError
from tests.api_stub import RecordingTransport
from tests.test_api import drips, hangs, listening

pytestmark = pytest.mark.anyio

ORIGIN = "https://api.example.org"
URL = f"{ORIGIN}/oauth/exchange/"
SECRET = "s" * 43
SETTINGS = Settings(api_origin=ORIGIN, exchange_secret=SECRET)
TOKEN = "planted-player-token-1"
API_TOKEN = "planted-api-token-0001"


def granted(**changes: Any) -> httpx2.Response:
    answer = {
        "access_token": API_TOKEN,
        "issued_token_type": "urn:ietf:params:oauth:token-type:access_token",
        "token_type": "Bearer",
        "expires_in": 60,
        "scope": "players:read",
    } | changes
    return httpx2.Response(200, json=answer)


def refusal(status: int, reason: str, **fields: Any) -> httpx2.Response:
    return httpx2.Response(status, json={"error": "x", "reason": reason} | fields)


async def outcome(answer: httpx2.Response | Exception) -> Outcome:
    """What one exchange ends with, after checking that it sent one request."""
    transport = RecordingTransport(answer)
    async with Exchange(SETTINGS, transport) as opened:
        found = await opened.trade(TOKEN)
    assert len(transport.requests) == 1
    return found


async def test_it_sends_what_open_asks_for() -> None:
    transport = RecordingTransport(granted())
    async with Exchange(SETTINGS, transport) as opened:
        assert await opened.trade(TOKEN) == Granted(API_TOKEN)
    [request] = transport.requests
    assert (request.method, str(request.url)) == ("POST", URL)
    pair = base64.b64encode(f"open-mcp:{SECRET}".encode()).decode()
    assert request.headers.get_list("authorization") == [f"Basic {pair}"]
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qsl(request.content.decode(), strict_parsing=True) == [
        ("grant_type", "urn:ietf:params:oauth:grant-type:token-exchange"),
        ("subject_token", TOKEN),
        ("subject_token_type", "urn:ietf:params:oauth:token-type:access_token"),
    ]


# Only POST, only to the exchange


@pytest.mark.parametrize(
    "method", ["GET", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "QUERY"]
)
async def test_no_other_method_is_sent(method: str) -> None:
    transport = RecordingTransport(granted())
    async with Exchange(SETTINGS, transport) as opened:
        with pytest.raises(RefusedRequestError):
            await opened._client.request(method, URL)
    assert transport.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "https://other.example.org/oauth/exchange/",
        "http://api.example.org/oauth/exchange/",
        "https://api.example.org:8443/oauth/exchange/",
        "https://api.example.org@other.example/oauth/exchange/",
        f"{ORIGIN}/oauth/exchange",
        f"{ORIGIN}/oauth/exchange//",
        f"{ORIGIN}/oauth/token/",
        f"{ORIGIN}/api/v1/me",
        f"{ORIGIN}/oauth/exchange/?",
        f"{ORIGIN}/oauth/exchange/?a=b",
        f"{ORIGIN}/oauth/exchange/%2e%2e/",
    ],
)
async def test_no_other_address_is_sent(url: str) -> None:
    transport = RecordingTransport(granted())
    async with Exchange(SETTINGS, transport) as opened:
        with pytest.raises(RefusedRequestError):
            await opened._client.post(url)
    assert transport.requests == []


async def test_a_header_or_an_option_cannot_change_the_address() -> None:
    transport = RecordingTransport(granted())
    async with Exchange(SETTINGS, transport) as opened:
        with pytest.raises(RefusedRequestError):
            await opened._client.post(URL, headers={"Host": "other.example"})
        with pytest.raises(RefusedRequestError):
            await opened._client.post(URL, extensions={"target": b"/admin/"})
    assert transport.requests == []


# Each answer


async def test_a_bad_token_is_refused() -> None:
    assert await outcome(refusal(400, "invalid_subject_token")) == Refused()


@pytest.mark.parametrize("reason", ["mfa_required", "agreements_required"])
async def test_a_held_token_has_opens_text(reason: str) -> None:
    text = "Open OPEN and set something up. Then try again."
    found = await outcome(refusal(403, reason, error_description=text))
    assert found == Held(text)


@pytest.mark.parametrize(
    "text", [None, 7, "", "a\nb", "a\u202eb", "a\u200bb", "x" * 501, ["a"]]
)
async def test_a_held_token_without_usable_text(text: object) -> None:
    found = await outcome(refusal(403, "mfa_required", error_description=text))
    assert found == Held(exchange.HELD_TEXT)


async def test_a_limit_has_its_wait() -> None:
    limited = refusal(429, "throttled")
    limited.headers["retry-after"] = "42"
    answers = [granted(), limited, httpx2.Response(429)]
    async with Exchange(SETTINGS, RecordingTransport(*answers)) as opened:
        found = [await opened.trade(TOKEN) for _ in answers]
    assert found[1:] == [Throttled(42), Throttled(60)]


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(500),
        httpx2.Response(503, json={"reason": "invalid_subject_token"}),
        httpx2.ConnectError("planted"),
        httpx2.ReadTimeout("planted"),
        httpx2.RemoteProtocolError("planted"),
    ],
)
async def test_an_outage(answer: httpx2.Response | Exception) -> None:
    assert await outcome(answer) == Unavailable(broken=False)


@pytest.mark.parametrize(
    "answer",
    [
        refusal(401, "invalid_client"),
        refusal(401, "invalid_subject_token"),
        refusal(400, "malformed_request"),
        refusal(400, "unsupported_grant_type"),
        httpx2.Response(400),
        httpx2.Response(400, content=b"[" * 200_000),
        httpx2.Response(400, json=["invalid_subject_token"]),
        refusal(403, "invalid_subject_token"),
        refusal(403, "other"),
        refusal(400, "mfa_required"),
        httpx2.Response(403, content=b"<html>"),
        refusal(404, "invalid_subject_token"),
        refusal(405, "method_not_allowed"),
        httpx2.Response(302, headers={"location": URL}),
        httpx2.Response(204),
        httpx2.Response(200, content=b"<html>"),
        httpx2.Response(200, content=b"\xff\xfe\xfa"),
        httpx2.Response(200, json=[]),
        httpx2.DecodingError("planted"),
        ValueError("planted"),
        RuntimeError("planted"),
    ],
)
async def test_an_answer_that_nobody_expects(
    answer: httpx2.Response | Exception,
) -> None:
    assert await outcome(answer) == Unavailable(broken=True)


@pytest.mark.parametrize(
    "changes",
    [
        {"access_token": None},
        {"access_token": "short"},
        {"access_token": "x" * 257},
        {"access_token": "planted api token 0001"},
        {"access_token": f"{API_TOKEN}\n"},
        # The player's own token back again, which must never reach the API.
        {"access_token": TOKEN},
        {"token_type": "Basic"},
        {"token_type": None},
        {"scope": "players:read profile:read"},
        {"scope": ""},
        {"scope": None},
    ],
)
async def test_a_200_that_is_not_the_token_asked_for(changes: dict[str, Any]) -> None:
    assert await outcome(granted(**changes)) == Unavailable(broken=True)


async def test_the_token_type_can_have_any_case() -> None:
    assert await outcome(granted(token_type="bearer")) == Granted(API_TOKEN)


# Time


@pytest.mark.parametrize("handler", [hangs, drips])
async def test_an_exchange_ends_at_its_total_time(
    handler: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(exchange, "TOTAL_SECONDS", 0.3)
    async with listening(handler) as origin:
        settings = Settings(api_origin=origin, exchange_secret=SECRET)
        async with asyncio.timeout(5), Exchange(settings) as opened:
            assert await opened.trade(TOKEN) == Unavailable(broken=False)


def test_an_exchange_and_an_api_call_fit_in_a_request() -> None:
    defaults = Settings()
    total = exchange.TOTAL_SECONDS + defaults.api_total_timeout
    assert total < defaults.request_timeout


# Nothing is kept or shown


async def test_no_cookie_is_kept() -> None:
    first = granted()
    first.headers["set-cookie"] = "session=planted; Path=/"
    transport = RecordingTransport(first, granted())
    async with Exchange(SETTINGS, transport) as opened:
        await opened.trade(TOKEN)
        await opened.trade(TOKEN)
    assert "cookie" not in transport.requests[1].headers


def test_no_outcome_shows_a_token() -> None:
    assert API_TOKEN not in repr(Granted(API_TOKEN))


async def test_what_stops_an_exchange_holds_no_token() -> None:
    async with listening(hangs) as origin:
        settings = Settings(api_origin=origin, exchange_secret=SECRET)
        async with Exchange(settings) as opened:
            task = asyncio.create_task(opened.trade(TOKEN))
            await asyncio.sleep(0.1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError) as caught:
                await task
    text = "".join(traceback.format_exception(caught.value))
    assert TOKEN not in text
    assert SECRET not in text


# Counts


async def test_each_outcome_is_counted() -> None:
    answers = [
        granted(),
        refusal(400, "invalid_subject_token"),
        refusal(403, "mfa_required"),
        httpx2.Response(429),
        httpx2.Response(500),
        refusal(401, "invalid_client"),
    ]
    async with Exchange(SETTINGS, RecordingTransport(*answers)) as opened:
        for _ in answers:
            await opened.trade(TOKEN)
    counts = opened.counts
    assert counts.sent == 6
    assert (counts.granted, counts.refused, counts.held) == (1, 1, 1)
    assert (counts.throttled, counts.failed, counts.broken) == (1, 1, 1)
