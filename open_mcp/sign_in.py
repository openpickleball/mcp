"""Lets a request in only with a player's token that OPEN takes, each time.

Not the SDK's own check: that one turns every failure into a 401, and a client
then signs the player out when OPEN is only down.
"""

import asyncio
import re
import time
from collections import Counter
from typing import Final

from mcp.server.transport_security import (
    TransportSecurityMiddleware,
    TransportSecuritySettings,
)
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from open_mcp.exchange import (
    Exchange,
    Granted,
    Held,
    Refused,
    Throttled,
    Unavailable,
)
from open_mcp.settings import Settings
from open_mcp.sources import (
    Clock,
    FailedTokens,
    KnownTokens,
    UnprovedTokens,
    source,
)

# Not settings. OPEN compares a token's resource with a constant of its own, so
# another value here could only be wrong.
RESOURCE: Final = "https://mcp.openpb.org/mcp"
AUTHORIZATION_SERVER: Final = "https://app.openpb.org"
SCOPE: Final = "players:read"
METADATA_PATH: Final = "/.well-known/oauth-protected-resource/mcp"
METADATA_URL: Final = f"https://mcp.openpb.org{METADATA_PATH}"

MCP_PATH: Final = "/mcp"

# Where a request's scope carries what OPEN said, a `Granted` or a `Held`.
OUTCOME: Final = "open_mcp.outcome"
# Where it carries the function that gives the request's slot back early.
GIVE_BACK: Final = "open_mcp.give_back"

_BEARER = re.compile(rb"(?i:bearer) +([A-Za-z0-9._~+/-]+=*)")
_SHORTEST_TOKEN, _LONGEST_TOKEN = 20, 128
_OUTAGE_WAIT = 5
# How long the whole body may take after the sign-in. A slow one holds a slot.
BODY_SECONDS: float = 3


def refusal(
    status: int, text: str, *, wait: int | None = None, challenge: str | None = None
) -> JSONResponse:
    """A JSON-RPC error without an id, as the SDK answers what it refuses."""
    headers = {"Cache-Control": "no-store"}
    if wait is not None:
        headers["Retry-After"] = str(wait)
    if challenge is not None:
        headers["WWW-Authenticate"] = challenge
    return JSONResponse(
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": text}},
        status_code=status,
        headers=headers,
    )


def sign_in_again(*, had_token: bool) -> JSONResponse:
    """The 401 that makes a client send the player to OPEN."""
    error = 'error="invalid_token", ' if had_token else ""
    challenge = f'Bearer {error}resource_metadata="{METADATA_URL}", scope="{SCOPE}"'
    return refusal(401, "Sign in to OPEN to use this server.", challenge=challenge)


async def metadata(request: Request) -> JSONResponse:
    """Where to sign in, and for what (RFC 9728)."""
    return JSONResponse(
        {
            "resource": RESOURCE,
            "resource_name": "OPEN",
            "authorization_servers": [AUTHORIZATION_SERVER],
            "scopes_supported": [SCOPE],
            "bearer_methods_supported": ["header"],
        },
        headers={"Cache-Control": "no-store"},
    )


def security_settings(settings: Settings) -> TransportSecuritySettings:
    return TransportSecuritySettings(
        allowed_hosts=list(settings.allowed_hosts),
        allowed_origins=list(settings.allowed_origins),
    )


class SignIn:
    """Stands before the whole MCP app. Whatever it does not know, it refuses."""

    def __init__(
        self,
        app: ASGIApp,
        exchange: Exchange,
        settings: Settings,
        clock: Clock = time.monotonic,
    ) -> None:
        self._app = app
        self._exchange = exchange
        self._security = TransportSecurityMiddleware(security_settings(settings))
        self._ip_header = settings.client_ip_header
        self._largest_body = settings.max_request_bytes
        self._most_at_once = settings.max_requests_per_token
        self._at_once: Counter[bytes] = Counter()
        self._failed = FailedTokens(settings.failed_tokens_per_minute, clock)
        self._unproved = UnprovedTokens(
            max(1, settings.max_concurrent_requests // 2), self._failed
        )
        self._known = KnownTokens(clock)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        token = await self._token(scope)
        if isinstance(token, JSONResponse):
            await _refuse(token, scope, receive, send)
            return
        digest = self._known.digest(token)
        if self._at_once[digest] >= self._most_at_once:
            busy = refusal(429, "Too many requests at once. Try again soon.", wait=1)
            await _refuse(busy, scope, receive, send)
            return
        self._at_once[digest] += 1
        try:
            outcome = await self._trade(token, scope)
            if isinstance(outcome, JSONResponse):
                await _refuse(outcome, scope, receive, send)
            else:
                await self._pass_on(_signed_in(scope, outcome), receive, send)
        finally:
            self._at_once[digest] -= 1
            if not self._at_once[digest]:
                del self._at_once[digest]

    async def _pass_on(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            async with asyncio.timeout(BODY_SECONDS):
                first = await self._body(scope, receive)
        except TimeoutError:
            slow = refusal(408, "The request took too long to arrive.")
            # The rest of the body would else come before the next request.
            slow.headers["Connection"] = "close"
            await _refuse(slow, scope, receive, send)
            return
        waiting = [first] if first is not None else []

        async def again() -> Message:
            return waiting.pop() if waiting else await receive()

        await self._app(scope, again, send)

    async def _body(self, scope: Scope, receive: Receive) -> Message | None:
        """The whole body as one message, or None if the SDK must not wait for it.

        One that is too large stops early. The SDK then answers it with its 413.
        """
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdecimal() and int(declared) > self._largest_body:
            return None
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return message
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if not more or len(body) > self._largest_body:
                return {**message, "body": bytes(body), "more_body": more}

    async def _token(self, scope: Scope) -> str | JSONResponse:
        """The token, or why there is none to ask OPEN about."""
        # Compared here and not left to the SDK's route, which also takes
        # "/mcp\n". No path is ever let in without a token.
        if scope["path"] != MCP_PATH:
            return refusal(404, "Nothing is here.")
        found = await self._security.validate_request(Request(scope))
        if found is not None:
            return refusal(
                found.status_code, "The Host or the Origin header is not allowed."
            )
        values = [value for name, value in scope["headers"] if name == b"authorization"]
        if not values:
            return sign_in_again(had_token=False)
        match = _BEARER.fullmatch(values[0]) if len(values) == 1 else None
        if match is None or not _SHORTEST_TOKEN <= len(match[1]) <= _LONGEST_TOKEN:
            self._exchange.counts.malformed += 1
            return sign_in_again(had_token=True)
        return match[1].decode("ascii")

    async def _trade(self, token: str, scope: Scope) -> Granted | Held | JSONResponse:
        if token in self._known:
            return await self._ask(token, None)
        sender = source(scope, self._ip_header)
        with self._unproved.place(sender) as found:
            if found:
                return await self._ask(token, sender)
        self._exchange.counts.limited += 1
        return refusal(429, "Too many sign-ins at once. Try again soon.", wait=1)

    async def _ask(
        self, token: str, sender: str | None
    ) -> Granted | Held | JSONResponse:
        """Ask OPEN. `sender` pays for a failure, and a known token has none."""
        match await self._exchange.trade(token):
            case (Granted() | Held()) as outcome:
                self._known.add(token)
                return outcome
            case Refused():
                # Every good token ends one day, so its first refusal is no guess.
                if sender is None:
                    self._known.forget(token)
                else:
                    self._failed.spend(sender)
                return sign_in_again(had_token=True)
            case Throttled(wait):
                return refusal(
                    429,
                    "OPEN is getting too many requests. Try again later.",
                    wait=wait,
                )
            case Unavailable():
                return refusal(
                    503, "OPEN cannot answer now. Try again soon.", wait=_OUTAGE_WAIT
                )


async def _refuse(
    answer: JSONResponse, scope: Scope, receive: Receive, send: Send
) -> None:
    """Send a refusal without a slot, because the client may never read it."""
    if give_back := scope.get(GIVE_BACK):
        give_back()
    await answer(scope, receive, send)


def _signed_in(scope: Scope, outcome: Granted | Held) -> Scope:
    """The same request with OPEN's answer in place of the player's token."""
    headers = [pair for pair in scope["headers"] if pair[0] != b"authorization"]
    return {**scope, "headers": headers, OUTCOME: outcome}
