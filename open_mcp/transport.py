"""What both ways out of this server share: one address, and nothing kept.

`ApiClient` and `Exchange` are the only two. Every request passes a
`NarrowTransport`, so code that uses an inner client directly is held to the
same rule.
"""

import re
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import ClassVar

import httpx2

from open_mcp.settings import Settings

USER_AGENT = "OPEN-mcp"


class RefusedRequestError(Exception):
    """This server's own code tried to send something it must never send."""


class NarrowTransport(httpx2.AsyncBaseTransport):
    """Sends a request only with one method, to one kind of path on one origin."""

    method: ClassVar[str]
    # Matches the path as it is sent, a query included.
    target: ClassVar[re.Pattern[str]]

    def __init__(self, transport: httpx2.AsyncBaseTransport, origin: str) -> None:
        self._transport = transport
        self._origin = httpx2.URL(origin)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if not self._is_allowed(request):
            raise RefusedRequestError
        return await self._transport.handle_async_request(request)

    async def aclose(self) -> None:
        await self._transport.aclose()

    def _is_allowed(self, request: httpx2.Request) -> bool:
        url, origin = request.url, self._origin
        return (
            request.method == self.method
            and (url.scheme, url.host, url.port)
            == (origin.scheme, origin.host, origin.port)
            and self.target.fullmatch(url.raw_path.decode("ascii")) is not None
            # The transport sends these instead of the address in the URL.
            and request.headers.get_list("host") == [origin.netloc.decode("ascii")]
            and "target" not in request.extensions
        )


def build_client(
    kind: type[NarrowTransport],
    settings: Settings,
    transport: httpx2.AsyncBaseTransport | None,
    auth: httpx2.Auth | None = None,
) -> httpx2.AsyncClient:
    """A client that goes through `kind`, and keeps and follows nothing."""
    return httpx2.AsyncClient(
        transport=kind(
            transport or httpx2.AsyncHTTPTransport(trust_env=False),
            settings.api_origin,
        ),
        auth=auth,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        # Allows no domain, so no cookie is stored or sent.
        cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
        timeout=httpx2.Timeout(
            settings.api_read_timeout, connect=settings.api_connect_timeout
        ),
        follow_redirects=False,
        trust_env=False,
    )
