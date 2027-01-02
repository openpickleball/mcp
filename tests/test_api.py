"""The API client reads `/api/v1/` with GET, once, and explains each failure."""

import asyncio
import datetime as dt
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx2
import pytest

from open_mcp.api import ApiClient, ApiError, acting_with, retry_after_seconds
from open_mcp.settings import Settings
from open_mcp.transport import RefusedRequestError
from tests.api_stub import RecordingTransport, recorded

pytestmark = pytest.mark.anyio

ORIGIN = "https://api.example.org"
SETTINGS = Settings(api_origin=ORIGIN)
PLAYER = "/api/v1/players/{code}"


API_TOKEN = "planted-api-token-0001"


@asynccontextmanager
async def signed_in(
    settings: Settings, transport: httpx2.AsyncBaseTransport | None = None
) -> AsyncIterator[ApiClient]:
    """A client inside a call that has an API token."""
    with acting_with(API_TOKEN):
        async with ApiClient(settings, transport) as api:
            yield api


async def fail(*answers: httpx2.Response | Exception) -> ApiError:
    """The error a call ends with, after checking that it sent one request."""
    transport = RecordingTransport(*answers)
    async with signed_in(SETTINGS, transport) as api:
        with pytest.raises(ApiError) as caught:
            await api.get("/api/v1/clubs")
    assert len(transport.requests) == 1
    return caught.value


async def test_a_get_returns_the_json() -> None:
    transport = RecordingTransport(recorded("player"))
    async with signed_in(SETTINGS, transport) as api:
        body = await api.get(
            PLAYER,
            path={"code": "P7K2M9QX"},
            query={"limit": 5, "q": "a&b=c/../d", "cursor": None},
        )
    assert body == {
        "code": "P7K2M9QX",
        "display_name": "Made Up P.",
        "provisional": True,
    }
    [request] = transport.requests
    assert request.method == "GET"
    assert str(request.url).startswith(f"{ORIGIN}/api/v1/players/P7K2M9QX?")
    assert dict(request.url.params) == {"limit": "5", "q": "a&b=c/../d"}
    assert request.headers["user-agent"] == "OPEN-mcp"
    assert request.headers.get_list("authorization") == [f"Bearer {API_TOKEN}"]


# The token of this call, and no other


async def test_without_a_token_nothing_is_sent() -> None:
    transport = RecordingTransport(recorded("player"))
    async with ApiClient(SETTINGS, transport) as api:
        with pytest.raises(RefusedRequestError):
            await api.get("/api/v1/clubs")
        with acting_with(API_TOKEN):
            await api.get("/api/v1/clubs")
        # Neither the client nor the context keeps it.
        with pytest.raises(RefusedRequestError):
            await api.get("/api/v1/clubs")
    assert len(transport.requests) == 1
    assert "authorization" not in api._client.headers


async def test_calls_at_once_each_send_their_own_token() -> None:
    transport = RecordingTransport(recorded("player"))
    async with ApiClient(SETTINGS, transport) as api:

        async def call(number: int) -> None:
            with acting_with(f"token-{number}"):
                for _ in range(3):
                    await asyncio.sleep(0)
                    await api.get("/api/v1/clubs", query={"n": number})

        await asyncio.gather(*(call(number) for number in range(20)))
    assert len(transport.requests) == 60
    for request in transport.requests:
        number = request.url.params["n"]
        assert request.headers["authorization"] == f"Bearer token-{number}"


# Only GET, only to /api/v1/ on the configured address


@pytest.mark.parametrize(
    "method", ["POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE", "QUERY"]
)
async def test_no_other_method_is_sent(method: str) -> None:
    transport = RecordingTransport(recorded("player"))
    async with signed_in(SETTINGS, transport) as api:
        with pytest.raises(RefusedRequestError):
            await api._client.request(method, f"{ORIGIN}/api/v1/clubs")
    assert transport.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "https://other.example.org/api/v1/clubs",
        "http://api.example.org/api/v1/clubs",
        "https://api.example.org:8443/api/v1/clubs",
        "https://api.example.org.other.example/api/v1/clubs",
        "https://api.example.org@other.example/api/v1/clubs",
        f"{ORIGIN}/",
        f"{ORIGIN}/admin/",
        f"{ORIGIN}/api/v1",
        f"{ORIGIN}/api/v1/",
        f"{ORIGIN}/api/v10/clubs",
        f"{ORIGIN}/api/v1/../../admin/",
        f"{ORIGIN}/api/v1/%2e%2e/%2e%2e/admin/",
        f"{ORIGIN}/api/v1/clubs%2F..%2Fadmin",
        f"{ORIGIN}/api/v1//clubs",
        f"{ORIGIN}/api/v1/clubs\\admin",
        f"{ORIGIN}/api/v1/clubs;a=b",
    ],
)
async def test_no_other_address_or_path_is_sent(url: str) -> None:
    transport = RecordingTransport(recorded("player"))
    async with signed_in(SETTINGS, transport) as api:
        with pytest.raises(RefusedRequestError):
            await api._client.get(url)
    assert transport.requests == []


async def test_a_header_or_an_option_cannot_change_the_address() -> None:
    transport = RecordingTransport(recorded("player"))
    async with signed_in(SETTINGS, transport) as api:
        with pytest.raises(RefusedRequestError):
            await api._client.get(
                f"{ORIGIN}/api/v1/clubs", headers={"Host": "other.example"}
            )
        with pytest.raises(RefusedRequestError):
            await api._client.get(
                f"{ORIGIN}/api/v1/clubs", extensions={"target": b"/admin/"}
            )
    assert transport.requests == []


@pytest.mark.parametrize("origin", [f"{ORIGIN}:443", "http://localhost:8000"])
async def test_the_configured_address_can_name_its_port(origin: str) -> None:
    transport = RecordingTransport(recorded("player"))
    async with signed_in(Settings(api_origin=origin), transport) as api:
        await api.get("/api/v1/clubs")
    assert len(transport.requests) == 1


@pytest.mark.parametrize(
    "value",
    [
        "",
        ".",
        "..",
        "X/rating-history",
        "X%2Frating-history",
        "X?limit=1",
        "X#planted",
        "X\\planted",
        "X planted",
        "X\nplanted",
        "X\n",
        "planted.",
        "plantéd",
        "٣",
        "p" * 65,
    ],
)
async def test_a_hostile_path_value_is_refused_and_not_repeated(value: str) -> None:
    transport = RecordingTransport(recorded("player"))
    async with signed_in(SETTINGS, transport) as api:
        with pytest.raises(ApiError) as caught:
            await api.get(PLAYER, path={"code": value})
    assert caught.value.code == "invalid_input"
    assert str(caught.value) == (
        "OPEN did not accept the value for code. Check it and try again."
    )
    assert transport.requests == []


@pytest.mark.parametrize("path", [{}, {"other": "X"}, {"code": "X", "other": "X"}])
async def test_the_path_values_must_match_the_template(path: dict[str, str]) -> None:
    transport = RecordingTransport(recorded("player"))
    async with signed_in(SETTINGS, transport) as api:
        with pytest.raises(ValueError, match="path values"):
            await api.get(PLAYER, path=path)
    assert transport.requests == []


# Nothing is followed, kept, or read from the environment


async def test_a_redirect_is_not_followed() -> None:
    error = await fail(
        httpx2.Response(302, headers={"location": f"{ORIGIN}/api/v1/clubs/X"})
    )
    assert error.code == "unavailable"


async def test_no_cookie_is_kept() -> None:
    first = recorded("player")
    first.headers["set-cookie"] = "session=planted; Path=/"
    transport = RecordingTransport(first, recorded("player"))
    async with signed_in(SETTINGS, transport) as api:
        await api.get("/api/v1/clubs")
        await api.get("/api/v1/clubs")
        assert len(api._client.cookies) == 0
    assert "cookie" not in transport.requests[1].headers


async def test_proxies_and_netrc_are_not_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    netrc = tmp_path_factory.mktemp("home") / "netrc"
    netrc.write_text("machine 127.0.0.1 login planted password planted\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    seen: list[bytes] = []

    async def answer(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        seen.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
        await writer.drain()

    async with (
        listening(answer) as origin,
        signed_in(Settings(api_origin=origin)) as api,
    ):
        assert await api.get("/api/v1/clubs") == {}
    assert b"basic" not in seen[0].lower()


# Each failure, from the recorded answers


async def test_403() -> None:
    error = await fail(recorded("forbidden"))
    assert error.code == "forbidden"
    assert "Do not try again" in str(error)


async def test_404() -> None:
    error = await fail(recorded("not_found"))
    assert error.code == "not_found"
    assert "Check the code" in str(error)


async def test_422_names_the_fields() -> None:
    error = await fail(recorded("invalid_input"))
    assert error.code == "invalid_input"
    assert str(error) == (
        "OPEN did not accept the value for query.limit, query.team.0. "
        "Check it and try again."
    )


def invalid(*fields: object) -> httpx2.Response:
    return httpx2.Response(422, json={"errors": [{"field": name} for name in fields]})


async def test_422_leaves_out_a_field_that_is_not_a_name() -> None:
    error = await fail(invalid("limit", "planted text", "p" * 65, "x\n", 7, None, ""))
    assert "value for limit. Check" in str(error)


async def test_422_names_a_field_once() -> None:
    error = await fail(invalid("q", "limit", "q", "q", "limit", "a", "b", "c"))
    assert "value for q, limit, a, b, c. Check" in str(error)


async def test_422_names_at_most_five_fields() -> None:
    error = await fail(invalid(*"abcdefg"))
    assert "value for a, b, c, d, e. Check" in str(error)


@pytest.mark.parametrize(
    "body",
    [b"", b"planted", b"[]", b"{}", b'{"errors": 5}', b'{"errors": ["planted"]}'],
)
async def test_422_without_usable_fields(body: bytes) -> None:
    error = await fail(httpx2.Response(422, content=body))
    assert error.code == "invalid_input"
    assert str(error) == "OPEN did not accept a value. Check them and try again."


@pytest.mark.parametrize("status", [400, 414, 431])
async def test_other_answers_that_refuse_the_input(status: int) -> None:
    error = await fail(httpx2.Response(status, content=b"planted"))
    assert error.code == "invalid_input"
    assert str(error) == "OPEN did not accept a value. Check them and try again."


@pytest.mark.parametrize(
    "query",
    [
        {"q": "a" * 70_000},
        # Under the limit until it is encoded.
        {"q": "\u00e9" * 11_000},
        {"q": "\ud800"},
        {"\ud800": "q"},
    ],
    ids=["long", "long once encoded", "surrogate", "surrogate name"],
)
async def test_a_query_that_cannot_be_an_address(query: dict[str, str]) -> None:
    transport = RecordingTransport(recorded("player"))
    async with signed_in(SETTINGS, transport) as api:
        with pytest.raises(ApiError) as caught:
            await api.get("/api/v1/clubs", query=query)
    assert caught.value.code == "invalid_input"
    assert transport.requests == []


async def test_429_gives_the_wait() -> None:
    error = await fail(recorded("rate_limited"))
    assert error.code == "rate_limited"
    # Search has limits of its own, so the other tools may still work.
    assert str(error) == (
        "OPEN is getting too many requests. "
        "Wait 42 seconds before you call this tool again."
    )


async def test_429_without_a_wait() -> None:
    assert "Wait 60 seconds" in str(await fail(httpx2.Response(429)))


NOW = dt.datetime(2026, 12, 31, 12, 0, 0, tzinfo=dt.UTC)


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (None, 60),
        ("", 60),
        ("soon", 60),
        ("-5", 60),
        ("1.5", 60),
        ("٣", 60),
        ("0", 1),
        ("1", 1),
        (" 90 ", 90),
        ("86400", 86400),
        ("86401", 86400),
        ("9" * 5000, 86400),
        ("Thu, 31 Dec 2026 12:02:00 GMT", 120),
        ("Thu, 31 Dec 2026 12:02:00 -0000", 120),
        ("Thu, 31 Dec 2026 11:00:00 GMT", 1),
        ("Thu, 31 Dec 2099 11:00:00 GMT", 86400),
        ("Thu, 99 Dec 2026 11:00:00 GMT", 60),
        ("Thu, 31 Dec 2026 12:02:00 +99999999999999", 60),
    ],
)
async def test_retry_after(value: str | None, seconds: int) -> None:
    assert retry_after_seconds(value, NOW) == seconds


@pytest.mark.parametrize(
    "answer",
    [
        recorded("server_error"),
        httpx2.Response(401, json={"message": "planted"}),
        httpx2.Response(204),
        httpx2.Response(302, headers={"location": "https://planted.example/"}),
        # The HTTP client reads this address although it follows none.
        httpx2.Response(302, headers={"location": "//:80"}),
        httpx2.Response(200, content=b"<html>planted</html>"),
        httpx2.Response(200, content=b"\xff\xfe\xfa"),
        httpx2.Response(200, content=b"[" * 200_000),
        httpx2.ConnectError("planted"),
        httpx2.RemoteProtocolError("planted"),
        httpx2.DecodingError("planted"),
    ],
)
async def test_an_outage_or_an_unexpected_answer(
    answer: httpx2.Response | Exception,
) -> None:
    error = await fail(answer)
    assert error.code == "unavailable"
    assert "planted" not in str(error)
    assert "Try again later" in str(error)


async def test_a_timeout() -> None:
    error = await fail(httpx2.ReadTimeout("planted"))
    assert error.code == "timeout"
    assert "planted" not in str(error)


# Real sockets

Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


@asynccontextmanager
async def listening(handler: Handler) -> AsyncIterator[str]:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await handler(reader, writer)
        except ConnectionError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.close()


async def closes(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await reader.readuntil(b"\r\n\r\n")


async def hangs(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await reader.read()


async def drips(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
    while not reader.at_eof():
        writer.write(b" ")
        await writer.drain()
        await asyncio.sleep(0.02)


@pytest.mark.parametrize(
    ("handler", "code"), [(closes, "unavailable"), (hangs, "timeout")]
)
async def test_a_server_that_closes_or_hangs(handler: Handler, code: str) -> None:
    async with listening(handler) as origin:
        settings = Settings(api_origin=origin, api_read_timeout=0.2)
        async with signed_in(settings) as api:
            with pytest.raises(ApiError) as caught:
                await api.get("/api/v1/clubs")
    assert caught.value.code == code


async def test_a_slow_answer_ends_at_the_total_time() -> None:
    async with listening(drips) as origin:
        settings = Settings(
            api_origin=origin, api_read_timeout=5, api_total_timeout=0.3
        )
        async with signed_in(settings) as api:
            start = time.monotonic()
            with pytest.raises(ApiError) as caught:
                await api.get("/api/v1/clubs")
    assert caught.value.code == "timeout"
    assert time.monotonic() - start < 3


async def test_no_server_at_all() -> None:
    async with listening(closes) as origin:
        pass
    async with signed_in(Settings(api_origin=origin)) as api:
        with pytest.raises(ApiError) as caught:
            await api.get("/api/v1/clubs")
    assert caught.value.code == "unavailable"
