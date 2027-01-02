"""The only way this server reads OPEN: `GET` requests to `/api/v1/`.

Each request carries the API token of the tool call it is part of, so a tool
need not touch a token. It could still reach this one, through its request. The
player's own token is what it cannot reach: the sign-in takes that one out.

A failure becomes an `ApiError` with fixed
text that says what to do next. It never repeats what the caller or the API
sent, apart from the names of the fields the API did not accept.
"""

import asyncio
import datetime as dt
import math
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from email.utils import parsedate_to_datetime
from types import TracebackType
from typing import Any, Literal, Self

import httpx2
from mcp.server.mcpserver.exceptions import ToolError

from open_mcp.settings import Settings
from open_mcp.transport import NarrowTransport, RefusedRequestError, build_client

ErrorCode = Literal[
    "forbidden",
    "not_found",
    "invalid_input",
    "rate_limited",
    "unavailable",
    "timeout",
    "held",
]

# No dot, percent sign, or empty segment can pass, so a path cannot leave
# /api/v1/ and an encoded slash cannot name another operation.
_API_TARGET = re.compile(r"/api/v1(?:/[A-Za-z0-9_-]+)+/?(?:\?.*)?")
_PATH_VALUE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_FIELD_NAME = re.compile(r"[A-Za-z0-9_.\[\]-]{1,64}")
_PLACEHOLDER = re.compile(r"\{(\w+)\}")
_MOST_FIELDS = 5

_DEFAULT_WAIT = 60
_LONGEST_WAIT = 86400

_FORBIDDEN = (
    "OPEN does not allow this read. Do not try again with the same input: "
    "the answer will not change."
)
_NOT_FOUND = "OPEN has nothing with that code, or it is not public. Check the code."
_UNAVAILABLE = (
    "OPEN could not answer. Try again later, and tell the person if it goes on."
)
_TIMEOUT = "OPEN took too long to answer. Try again later, or ask for less at once."


# A copy of the context goes to each task, so calls at once never share it.
_api_token: ContextVar[str | None] = ContextVar("api_token", default=None)


@contextmanager
def acting_with(api_token: str) -> Iterator[None]:
    """Everything read inside the block uses this token."""
    reset = _api_token.set(api_token)
    try:
        yield
    finally:
        _api_token.reset(reset)


class ApiError(ToolError):
    """A failed read, with a fixed code for the logs and fixed text for the caller."""

    def __init__(self, code: ErrorCode, text: str) -> None:
        super().__init__(text)
        self.code: ErrorCode = code


class GetOnlyTransport(NarrowTransport):
    """Sends a request only if it is a `GET` to `/api/v1/` on the configured origin."""

    method = "GET"
    target = _API_TARGET


class ApiClient:
    """Reads the OPEN API. Its only request method is `get`."""

    def __init__(
        self, settings: Settings, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self._origin = settings.api_origin
        self._total_timeout = settings.api_total_timeout
        self._client = build_client(GetOnlyTransport, settings, transport)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get(
        self,
        template: str,
        *,
        path: Mapping[str, str] | None = None,
        query: Mapping[str, str | int | bool | None] | None = None,
    ) -> Any:
        """Read one path, such as `/api/v1/players/{code}`, and return its JSON.

        `path` fills the names in braces. A query value of `None` is left out.
        Raises `ApiError`, and never tries again. A 401 is `unavailable`: the
        token is this server's, and the client's next request gets a real 401 if
        the player's own token has ended.
        """
        address = httpx2.URL(self._origin + _fill(template, path or {}))
        params = {k: v for k, v in (query or {}).items() if v is not None}
        return _read(await self._send(_with_query(address, params)))

    async def _send(self, url: httpx2.URL) -> httpx2.Response:
        token = _api_token.get()
        if token is None:
            raise RefusedRequestError
        headers = {"Authorization": f"Bearer {token}"}
        try:
            async with asyncio.timeout(self._total_timeout):
                return await self._client.get(url, headers=headers)
        except (TimeoutError, httpx2.TimeoutException):
            raise ApiError("timeout", _TIMEOUT) from None
        except (httpx2.RequestError, httpx2.InvalidURL, ValueError):
            # The client reads the address of a redirect that it does not
            # follow, and one it cannot read can be a plain ValueError.
            raise ApiError("unavailable", _UNAVAILABLE) from None


def _fill(template: str, values: Mapping[str, str]) -> str:
    if set(_PLACEHOLDER.findall(template)) != set(values):
        raise ValueError("The path values do not match the names in the template.")
    for name, value in values.items():
        if not _PATH_VALUE.fullmatch(value):
            raise _invalid_input([name])
    return _PLACEHOLDER.sub(lambda match: values[match[1]], template)


def _with_query(
    address: httpx2.URL, params: Mapping[str, str | int | bool]
) -> httpx2.URL:
    if not params:
        return address
    try:
        return address.copy_merge_params(params)
    except (httpx2.InvalidURL, UnicodeError):
        # Too long once encoded, or text that UTF-8 cannot hold.
        raise _invalid_input([]) from None


def _read(response: httpx2.Response) -> Any:
    match response.status_code:
        case 200:
            try:
                return response.json()
            except (ValueError, RecursionError):
                raise ApiError("unavailable", _UNAVAILABLE) from None
        case 403:
            raise ApiError("forbidden", _FORBIDDEN)
        case 404:
            raise ApiError("not_found", _NOT_FOUND)
        case 400 | 414 | 422 | 431:
            raise _invalid_input(_field_names(response))
        case 429:
            wait = retry_after_seconds(
                response.headers.get("retry-after"), dt.datetime.now(dt.UTC)
            )
            raise ApiError(
                "rate_limited",
                # Some operations have limits of their own, so the others may
                # still work.
                f"OPEN is getting too many requests. Wait {wait} seconds "
                "before you call this tool again.",
            )
        case _:
            raise ApiError("unavailable", _UNAVAILABLE)


def _invalid_input(names: list[str]) -> ApiError:
    if not names:
        text = "OPEN did not accept a value. Check them and try again."
    else:
        text = (
            f"OPEN did not accept the value for {', '.join(names)}. "
            "Check it and try again."
        )
    return ApiError("invalid_input", text)


def _field_names(response: httpx2.Response) -> list[str]:
    try:
        body = response.json()
    except (ValueError, RecursionError):
        return []
    errors = body.get("errors") if isinstance(body, dict) else None
    if not isinstance(errors, list):
        return []
    fields = [error.get("field") for error in errors if isinstance(error, dict)]
    names = [
        name for name in fields if isinstance(name, str) and _FIELD_NAME.fullmatch(name)
    ]
    return list(dict.fromkeys(names))[:_MOST_FIELDS]


def retry_after_seconds(value: str | None, now: dt.datetime) -> int:
    """The wait a `Retry-After` header asks for, from 1 second to a day."""
    text = (value or "").strip()
    if re.fullmatch(r"[0-9]+", text):
        # A longer number is over the limit, and int() refuses a very long one.
        seconds = int(text) if len(text) <= 9 else _LONGEST_WAIT
    else:
        try:
            when = parsedate_to_datetime(text)
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt.UTC)
            seconds = math.ceil((when - now).total_seconds())
        except (ValueError, OverflowError):
            return _DEFAULT_WAIT
    return min(max(seconds, 1), _LONGEST_WAIT)
