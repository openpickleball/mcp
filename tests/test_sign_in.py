"""Nothing behind the sign-in is reached without a token that OPEN took."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.types import Receive, Scope, Send

from open_mcp.exchange import Exchange, Granted, Held
from open_mcp.settings import Settings
from open_mcp.sign_in import OUTCOME, SignIn, metadata
from tests.open_stub import GOOD, Answer, OpenStub, api_token_for, refuse

pytestmark = pytest.mark.anyio

URL = "http://localhost:8080"
ALLOWED = "https://app.example.org"
METADATA = "https://mcp.openpb.org/.well-known/oauth-protected-resource/mcp"
CHALLENGE = f'Bearer resource_metadata="{METADATA}", scope="players:read"'
INVALID = (
    f'Bearer error="invalid_token", resource_metadata="{METADATA}", '
    'scope="players:read"'
)
BAD = "planted-player-token-bad"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Door:
    """A `SignIn` with a made-up OPEN before it and an app behind it."""

    def __init__(
        self, answers: Mapping[str, Callable[[], Answer]] | None = None, **settings: Any
    ) -> None:
        bad = {BAD: lambda: refuse(400, "invalid_subject_token")}
        self.open = OpenStub(bad | dict(answers or {}))
        self.clock = Clock()
        self.passed: list[Scope] = []
        self.inside = asyncio.Event()
        self.leave = asyncio.Event()
        self.leave.set()
        found = Settings(
            exchange_secret="s" * 43,
            client_ip_header="x-test-ip",
            allowed_origins=(ALLOWED,),
            **settings,
        )
        self.exchange = Exchange(found, self.open)
        self.app = SignIn(self.behind, self.exchange, found, self.clock)

    async def behind(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.passed.append(scope)
        self.inside.set()
        await self.leave.wait()
        await PlainTextResponse("behind")(scope, receive, send)

    async def ask(
        self,
        authorization: str | None = None,
        *,
        method: str = "POST",
        path: str = "/mcp",
        ip: str = "203.0.113.1",
        headers: dict[str, str] | None = None,
    ) -> httpx2.Response:
        found = {"x-test-ip": ip} | (headers or {})
        if authorization is not None:
            found["authorization"] = authorization
        transport = httpx2.ASGITransport(app=self.app)
        async with httpx2.AsyncClient(transport=transport, base_url=URL) as http:
            return await http.request(method, path, headers=found)

    async def send(self, token: str, ip: str = "203.0.113.1") -> httpx2.Response:
        return await self.ask(f"Bearer {token}", ip=ip)


def check_refusal(answer: httpx2.Response, status: int) -> None:
    assert answer.status_code == status
    assert answer.headers["cache-control"] == "no-store"
    error = answer.json()
    assert (error["jsonrpc"], error["id"]) == ("2.0", None)
    assert error["error"]["message"]
    assert "planted" not in answer.text + str(answer.headers)


# What gets in


async def test_a_good_token_gets_in_without_itself() -> None:
    door = Door()
    answer = await door.ask(f"Bearer {GOOD}", headers={"x-other": "kept"})
    assert answer.text == "behind"
    [scope] = door.passed
    assert scope[OUTCOME] == Granted(api_token_for(GOOD))
    names = [name for name, _ in scope["headers"]]
    assert b"authorization" not in names
    assert b"x-other" in names
    assert GOOD not in repr(scope)
    assert api_token_for(GOOD) not in repr(scope)


@pytest.mark.parametrize("scheme", ["bearer", "BEARER", "Bearer  "])
async def test_the_scheme_can_have_any_case(scheme: str) -> None:
    door = Door()
    assert (await door.ask(f"{scheme} {GOOD}")).status_code == 200


@pytest.mark.parametrize("reason", ["mfa_required", "agreements_required"])
async def test_a_held_token_gets_in_with_its_text(reason: str) -> None:
    door = Door({GOOD: lambda: refuse(403, reason, "Do something.")})
    assert (await door.send(GOOD)).status_code == 200
    assert door.passed[0][OUTCOME] == Held("Do something.")


async def test_every_request_is_exchanged() -> None:
    door = Door()
    for _ in range(3):
        await door.send(GOOD)
    assert door.open.tokens == [GOOD] * 3


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE", "HEAD", "OPTIONS", "X"])
async def test_every_method_needs_a_token(method: str) -> None:
    door = Door()
    answer = await door.ask(method=method)
    assert answer.status_code == 401
    assert answer.headers["www-authenticate"] == CHALLENGE
    assert door.passed == []


# What does not


async def test_no_token() -> None:
    door = Door()
    answer = await door.ask()
    check_refusal(answer, 401)
    assert answer.headers["www-authenticate"] == CHALLENGE
    assert (door.passed, door.open.tokens) == ([], [])
    assert door.exchange.counts.malformed == 0


async def test_a_token_that_open_refuses() -> None:
    door = Door()
    answer = await door.send(BAD)
    check_refusal(answer, 401)
    assert answer.headers["www-authenticate"] == INVALID
    assert door.passed == []


@pytest.mark.parametrize(
    "value",
    [
        "",
        "Bearer",
        "Bearer ",
        GOOD,
        f"Basic {GOOD}",
        f"Bearer{GOOD}",
        f"Bearer\t{GOOD}",
        f"Bearer {GOOD} {GOOD}",
        f"Bearer {GOOD},",
        f"Bearer {GOOD}, Bearer {GOOD}",
        f'Bearer "{GOOD}"',
        f"Bearer {GOOD}=x",
        "Bearer " + "x" * 19,
        "Bearer " + "x" * 129,
        "Bearer " + "=" * 20,
        f"Bearer {GOOD}%",
    ],
)
async def test_a_token_of_the_wrong_shape_never_reaches_open(value: str) -> None:
    door = Door()
    answer = await door.ask(value)
    check_refusal(answer, 401)
    assert answer.headers["www-authenticate"] == INVALID
    assert (door.passed, door.open.tokens) == ([], [])
    assert door.exchange.counts.malformed == 1


@pytest.mark.parametrize("length", [20, 128])
async def test_the_shortest_and_the_longest_token(length: int) -> None:
    door = Door()
    assert (await door.send("x" * length)).status_code == 200


async def raw(door: Door, scope: dict[str, Any]) -> list[Any]:
    """Call the app with a scope that the HTTP client would not make."""
    sent: list[Any] = []

    async def receive() -> Any:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Any) -> None:
        sent.append(message)

    base = {"type": "http", "method": "POST", "path": "/mcp", "query_string": b""}
    host = [(b"host", b"localhost:80")]
    await door.app(
        base | scope | {"headers": host + scope.get("headers", [])}, receive, send
    )
    return sent


async def test_two_authorization_headers() -> None:
    door = Door()
    pair = (b"authorization", f"Bearer {GOOD}".encode())
    sent = await raw(door, {"headers": [pair, pair]})
    assert sent[0]["status"] == 401
    sent = await raw(
        door, {"headers": [(b"authorization", b"Bearer \xff" + b"x" * 30)]}
    )
    assert sent[0]["status"] == 401
    assert (door.passed, door.open.tokens) == ([], [])


async def test_a_token_in_the_query_or_another_header_is_no_token() -> None:
    door = Door()
    answer = await door.ask(
        path=f"/mcp?access_token={GOOD}", headers={"x-authorization": f"Bearer {GOOD}"}
    )
    check_refusal(answer, 401)
    assert answer.headers["www-authenticate"] == CHALLENGE
    assert door.open.tokens == []


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/mcp/",
        "/mcp%0A",
        "/MCP",
        "//mcp",
        "/mcp/x",
        "/x/../mcp/",
        "/other",
        "/mcp;a",
    ],
)
async def test_any_other_path_is_not_found_with_a_token_too(path: str) -> None:
    door = Door()
    for authorization in (None, f"Bearer {GOOD}"):
        check_refusal(await door.ask(authorization, path=path), 404)
    assert (door.passed, door.open.tokens) == ([], [])


async def test_an_encoded_path_needs_a_token() -> None:
    door = Door()
    assert (await door.ask(path="/%6Dcp")).status_code == 401
    assert door.passed == []


async def test_only_http_gets_in() -> None:
    door = Door()
    pair = (b"authorization", f"Bearer {GOOD}".encode())
    for kind in ("websocket", "lifespan", "other"):
        assert await raw(door, {"type": kind, "headers": [pair]}) == []
    assert (door.passed, door.open.tokens) == ([], [])


@pytest.mark.parametrize(
    ("name", "value", "status"),
    [
        ("host", "planted.example", 421),
        ("origin", "https://planted.example", 403),
        ("origin", "null", 403),
    ],
)
async def test_a_bad_host_or_origin_comes_before_the_exchange(
    name: str, value: str, status: int
) -> None:
    door = Door()
    check_refusal(await door.ask(f"Bearer {GOOD}", headers={name: value}), status)
    assert (door.passed, door.open.tokens) == ([], [])


async def test_an_allowed_origin_still_needs_a_token() -> None:
    door = Door()
    assert (await door.ask(headers={"origin": ALLOWED})).status_code == 401


# Trouble that says nothing about the token


@pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
@pytest.mark.parametrize(
    "answer",
    [
        lambda: httpx2.ConnectError("planted"),
        lambda: httpx2.ReadTimeout("planted"),
        lambda: httpx2.Response(500),
        lambda: refuse(401, "invalid_client"),
        lambda: refuse(400, "malformed_request"),
        lambda: httpx2.Response(200, json={}),
    ],
)
async def test_an_outage_is_never_a_401(
    method: str, answer: Callable[[], Answer]
) -> None:
    door = Door({GOOD: answer})
    found = await door.ask(f"Bearer {GOOD}", method=method)
    check_refusal(found, 503)
    assert found.headers["retry-after"] == "5"
    assert "www-authenticate" not in found.headers
    assert door.passed == []


async def test_a_limit_at_open_is_a_429_with_its_wait() -> None:
    def limited() -> httpx2.Response:
        return httpx2.Response(429, headers={"retry-after": "42"})

    door = Door({GOOD: limited})
    await door.send(f"{GOOD}-first")
    door.passed.clear()
    found = await door.send(GOOD)
    check_refusal(found, 429)
    assert found.headers["retry-after"] == "42"
    assert "www-authenticate" not in found.headers
    assert door.passed == []


# Requests at once


async def test_one_token_cannot_hold_every_slot() -> None:
    door = Door(max_requests_per_token=2)
    door.leave.clear()
    async with asyncio.TaskGroup() as group:
        waiting = [group.create_task(door.send(GOOD)) for _ in range(2)]
        while len(door.passed) < 2:
            await asyncio.sleep(0)
        answer = await door.send(GOOD)
        check_refusal(answer, 429)
        assert answer.headers["retry-after"] == "1"
        other = group.create_task(door.send(f"{GOOD}-2"))
        while len(door.passed) < 3:
            await asyncio.sleep(0)
        door.leave.set()
    assert [task.result().status_code for task in [*waiting, other]] == [200] * 3
    assert len(door.open.tokens) == 3
    assert (await door.send(GOOD)).status_code == 200


async def test_a_request_that_is_stopped_gives_its_place_back() -> None:
    door = Door(max_requests_per_token=1)
    door.open.open.clear()
    task = asyncio.create_task(door.send(GOOD))
    while not door.open.tokens:
        await asyncio.sleep(0)
    assert (await door.send(GOOD)).status_code == 429
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    door.open.open.set()
    assert (await door.send(GOOD)).status_code == 200


# Failed tokens


def junk(number: int) -> str:
    return f"planted-junk-token-{number:04}"


def with_junk(**settings: Any) -> Door:
    refused = {
        junk(number): lambda: refuse(400, "invalid_subject_token")
        for number in range(50)
    }
    return Door(refused, **settings)


async def over_its_limit(door: Door, ip: str = "203.0.113.1") -> None:
    """Fail until this source has only its two places."""
    for number in range(40, 43):
        await door.send(junk(number), ip=ip)


@asynccontextmanager
async def busy(door: Door, *tokens: str, **more: Any) -> AsyncIterator[None]:
    """Keep these tokens waiting for OPEN inside the block."""
    before = len(door.open.tokens)
    door.open.open.clear()
    async with asyncio.TaskGroup() as group:
        for token in tokens:
            group.create_task(door.ask(f"Bearer {token}", **more))
        while len(door.open.tokens) < before + len(tokens):
            await asyncio.sleep(0)
        try:
            yield
        finally:
            door.open.open.set()


async def test_a_source_over_its_limit_is_slowed_and_still_asked_about() -> None:
    door = with_junk(failed_tokens_per_minute=3)
    await over_its_limit(door)
    assert (await door.send(junk(0))).status_code == 401
    async with busy(door, junk(1), junk(2)):
        limited = await door.send(junk(3))
        check_refusal(limited, 429)
        assert limited.headers["retry-after"] == "1"
        assert "www-authenticate" not in limited.headers
        assert junk(3) not in door.open.tokens
        assert door.exchange.counts.limited == 1
    # A new good token gets in as soon as there is a place.
    assert (await door.send(GOOD)).status_code == 200


async def test_a_source_under_its_limit_has_more_places() -> None:
    door = with_junk(failed_tokens_per_minute=6)
    await over_its_limit(door)
    async with busy(door, junk(1), junk(2), junk(3)):
        pass
    assert door.exchange.counts.limited == 0


async def test_another_source_is_not_slowed() -> None:
    door = with_junk(failed_tokens_per_minute=3)
    await over_its_limit(door)
    async with busy(door, junk(1), junk(2)):
        other = asyncio.create_task(door.send(junk(3), ip="203.0.113.2"))
        while junk(3) not in door.open.tokens:
            await asyncio.sleep(0)
    assert (await other).status_code == 401


async def test_a_forged_header_does_not_avoid_the_limit() -> None:
    door = with_junk(failed_tokens_per_minute=3)
    await over_its_limit(door)
    async with busy(door, junk(1), junk(2)):
        for number in range(1, 5):
            forged = {
                "x-forwarded-for": f"198.51.100.{number}",
                "forwarded": f"for=198.51.100.{number}",
                "do-connecting-ip": f"198.51.100.{number}",
            }
            answer = await door.ask(f"Bearer {junk(3)}", headers=forged)
            assert answer.status_code == 429


async def test_a_known_token_is_never_slowed() -> None:
    door = with_junk(failed_tokens_per_minute=3, max_concurrent_requests=2)
    assert (await door.send(GOOD)).status_code == 200
    await over_its_limit(door)
    # Every place for unproved tokens is taken too.
    async with busy(door, junk(1)):
        known = asyncio.create_task(door.send(GOOD))
        while door.open.tokens[-1] != GOOD:
            await asyncio.sleep(0)
    # Still exchanged: a token that is known is not a token that is good.
    assert (await known).status_code == 200


async def test_unproved_tokens_get_half_of_the_slots() -> None:
    door = with_junk(max_concurrent_requests=5)
    async with busy(door, junk(1)), busy(door, junk(2), ip="203.0.113.2"):
        limited = await door.send(junk(3), ip="203.0.113.3")
        check_refusal(limited, 429)
        assert limited.headers["retry-after"] == "1"
    assert (await door.send(GOOD)).status_code == 200


async def test_a_held_token_is_no_guess() -> None:
    held = f"{GOOD}-held"
    door = Door(
        {held: lambda: refuse(403, "mfa_required", "x")}, max_concurrent_requests=2
    )
    await door.send(held)
    async with busy(door, BAD):
        known = asyncio.create_task(door.send(held))
        while door.open.tokens[-1] != held:
            await asyncio.sleep(0)
    assert (await known).status_code == 200


async def test_an_outage_and_a_limit_cost_the_source_nothing() -> None:
    down = f"{GOOD}-down"
    over = f"{GOOD}-over"
    door = Door(
        {down: lambda: httpx2.Response(500), over: lambda: httpx2.Response(429)},
        failed_tokens_per_minute=3,
    )
    # A 429 is about a player only once the secret has worked.
    assert (await door.send(GOOD)).status_code == 200
    for _ in range(3):
        assert (await door.send(down)).status_code == 503
        assert (await door.send(over)).status_code == 429
    async with busy(door, down, over, f"{GOOD}-new"):
        pass
    assert door.exchange.counts.limited == 0


async def test_a_token_that_ends_costs_its_source_nothing_once() -> None:
    door = Door(failed_tokens_per_minute=3)
    await door.send(GOOD)
    door.open.answers[GOOD] = lambda: refuse(400, "invalid_subject_token")
    assert (await door.send(GOOD)).status_code == 401
    async with busy(door, *(f"{GOOD}-{number}" for number in range(3))):
        pass
    # Now it is a token like any other, so the second failure counts.
    assert (await door.send(GOOD)).status_code == 401
    async with busy(door, f"{GOOD}-4", f"{GOOD}-5"):
        assert (await door.send(f"{GOOD}-6")).status_code == 429


async def test_tokens_from_unreadable_addresses_share_one_limit() -> None:
    door = with_junk(failed_tokens_per_minute=3)
    await over_its_limit(door, ip="planted")
    async with busy(door, junk(1), junk(2), ip="other"):
        assert (await door.send(junk(3), ip="third")).status_code == 429


# The metadata


async def test_the_metadata() -> None:
    answer = await metadata(Request({"type": "http"}))
    assert answer.headers["cache-control"] == "no-store"
    found = json.loads(bytes(answer.body))
    assert found["resource"] == "https://mcp.openpb.org/mcp"
    assert found["authorization_servers"] == ["https://app.openpb.org"]
    assert found["scopes_supported"] == ["players:read"]
    assert found["bearer_methods_supported"] == ["header"]
