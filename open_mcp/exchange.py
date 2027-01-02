"""Trades a player's token for a short one that works on OPEN's API only.

This is the server's only `POST`, and the only check of who a token is for. A
token is random text, so only OPEN can tell. The exchange runs for every MCP
request, and nothing here keeps either token.

`trade` never raises for what OPEN or the network does: an exception of the HTTP
client holds the request, and so both tokens.
"""

import asyncio
import datetime as dt
import re
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Self

import httpx2

from open_mcp.api import retry_after_seconds
from open_mcp.logs import ExchangeCounts
from open_mcp.settings import Settings
from open_mcp.transport import NarrowTransport, build_client

CLIENT_ID = "open-mcp"
PATH = "/oauth/exchange/"
# With an API call after it, this still fits in the time of a whole request.
TOTAL_SECONDS: float = 10

HELD_TEXT = (
    "Open OPEN at https://app.openpb.org to see what it needs from you. Then try again."
)

_GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"  # noqa: S105 - the name of a type
_SCOPE = "players:read"
_API_TOKEN = re.compile(r"[A-Za-z0-9_-]{20,256}")
_HOLDS = ("mfa_required", "agreements_required")
_LONGEST_TEXT = 500


@dataclass(frozen=True)
class Granted:
    """OPEN took the player's token, and gave this one for its API."""

    api_token: str = field(repr=False)


@dataclass(frozen=True)
class Refused:
    """The player's token is bad: the client has to sign in again."""


@dataclass(frozen=True)
class Held:
    """The token is good, but the player has to do something at OPEN first."""

    text: str


@dataclass(frozen=True)
class Throttled:
    """Over a limit of OPEN's. This says nothing about the token."""

    wait: int


@dataclass(frozen=True)
class Unavailable:
    """No usable answer. This says nothing about the token.

    `broken` is a wrong secret or a defect, which somebody has to repair. Else it
    is an outage, which can end by itself.
    """

    broken: bool


Outcome = Granted | Refused | Held | Throttled | Unavailable


class ExchangeOnlyTransport(NarrowTransport):
    """Sends a request only if it is a `POST` to the exchange, with no query."""

    method = "POST"
    target = re.compile(re.escape(PATH))


class Exchange:
    """Asks OPEN about a player's token. Its only request method is `trade`."""

    def __init__(
        self, settings: Settings, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self.counts = ExchangeCounts()
        # What the last answer showed that could only come with a good secret, or
        # only with a bad one. False until the first.
        self._secret_works = False
        self._url = settings.api_origin + PATH
        self._client = build_client(
            ExchangeOnlyTransport,
            settings,
            transport,
            httpx2.BasicAuth(CLIENT_ID, settings.exchange_secret),
        )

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

    async def trade(self, token: str) -> Outcome:
        """Ask once, and never try again."""
        self.counts.sent += 1
        outcome = await self._ask(token)
        match outcome:
            case Granted():
                self.counts.granted += 1
            case Refused():
                self.counts.refused += 1
            case Held():
                self.counts.held += 1
            case Throttled():
                self.counts.throttled += 1
            case Unavailable(broken=True):
                self.counts.broken += 1
            case Unavailable():
                self.counts.failed += 1
        return outcome

    async def _ask(self, token: str) -> Outcome:
        form = {
            "grant_type": _GRANT,
            "subject_token": token,
            "subject_token_type": _TOKEN_TYPE,
        }
        try:
            async with asyncio.timeout(TOTAL_SECONDS):
                answer = await self._client.post(self._url, data=form)
        except (TimeoutError, httpx2.TransportError):
            return Unavailable(broken=False)
        except Exception:
            # Also an answer that the client cannot read, and a request that its
            # transport refused. The count makes it an error in the logs.
            return Unavailable(broken=True)
        outcome = _outcome(answer, token)
        if isinstance(outcome, Granted | Held | Refused):
            self._secret_works = True
        elif answer.status_code == 401:
            self._secret_works = False
        elif isinstance(outcome, Throttled) and not self._secret_works:
            # OPEN also limits whoever calls without the secret, for up to a day.
            # That is no news about a player, and somebody has to repair it.
            return Unavailable(broken=True)
        return outcome


def _outcome(answer: httpx2.Response, token: str) -> Outcome:
    status = answer.status_code
    if status == 429:
        now = dt.datetime.now(dt.UTC)
        return Throttled(retry_after_seconds(answer.headers.get("retry-after"), now))
    if status >= 500:
        return Unavailable(broken=False)
    body = _json(answer)
    reason = body.get("reason")
    if status == 200:
        api_token = _api_token(body)
        if api_token is not None and api_token != token:
            return Granted(api_token)
    elif status == 400 and reason == "invalid_subject_token":
        return Refused()
    elif status == 403 and reason in _HOLDS:
        return Held(_held_text(body.get("error_description")))
    return Unavailable(broken=True)


def _json(answer: httpx2.Response) -> dict[str, Any]:
    try:
        body = answer.json()
    except (ValueError, RecursionError):
        return {}
    return body if isinstance(body, dict) else {}


def _api_token(body: dict[str, Any]) -> str | None:
    """The token, only if the answer is just what this server asks for."""
    token, kind = body.get("access_token"), body.get("token_type")
    if (
        isinstance(token, str)
        and _API_TOKEN.fullmatch(token)
        and isinstance(kind, str)
        and kind.lower() == "bearer"
        and body.get("scope") == _SCOPE
    ):
        return token
    return None


def _held_text(text: object) -> str:
    usable = (
        isinstance(text, str) and 1 <= len(text) <= _LONGEST_TEXT and text.isprintable()
    )
    return str(text) if usable else HELD_TEXT
