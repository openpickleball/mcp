"""Settings from environment variables.

An error names the variable and never its value, since a value can be a
secret. The errors are raised outside `except` blocks, so no earlier
exception that holds the value is attached to them.
"""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from ipaddress import ip_address

import httpx2
from sentry_sdk.utils import Dsn

_HOST_NAME = r"(?:[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\])"
_ORIGIN = re.compile(rf"https?://{_HOST_NAME}(?::[0-9]{{1,5}})?")
_ALLOWED_HOST = re.compile(rf"{_HOST_NAME}(?::(?:[0-9]{{1,5}}|\*))?")
# The SDK also takes `<scheme>://*` for a scheme that is not http or https,
# such as a browser extension's.
_ALLOWED_ORIGIN = re.compile(
    rf"[A-Za-z][A-Za-z0-9+.-]*://{_ALLOWED_HOST.pattern}|(?!https?:)[a-z][a-z0-9+.-]*://\*"
)
# What OPEN makes: 32 random bytes as URL-safe text.
_SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
_HEADER_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# A client can send any value in these, and proxies add to it.
_FORGEABLE = ("x-forwarded-for", "forwarded")


class SettingsError(ValueError):
    """A variable has a value the server cannot use."""

    def __init__(self, name: str, needs: str) -> None:
        super().__init__(f"{name} must be {needs}.")


@dataclass(frozen=True)
class Settings:
    """Everything that can be set, with its default."""

    api_origin: str = "http://localhost:8000"
    host: str = "127.0.0.1"
    port: int = 8080
    allowed_hosts: tuple[str, ...] = ("localhost:*", "127.0.0.1:*", "[::1]:*")
    allowed_origins: tuple[str, ...] = ()
    max_request_bytes: int = 65536
    max_concurrent_requests: int = 32
    request_timeout: float = 30
    api_connect_timeout: float = 3
    api_read_timeout: float = 10
    api_total_timeout: float = 15
    # Required in the environment. Empty is only for code that sends nothing.
    exchange_secret: str = field(default="", repr=False)
    client_ip_header: str = ""
    failed_tokens_per_minute: int = 60
    max_requests_per_token: int = 8
    sentry_dsn: str = field(default="", repr=False)
    sentry_environment: str = ""
    sentry_release: str = ""

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "Settings":
        """Read the variables. One that is missing or empty has its default.

        `OPEN_EXCHANGE_SECRET` has none: without it nobody could sign in.
        """
        env = _Reader(environ)
        return cls(
            api_origin=env.api_origin("OPEN_API_BASE_URL", cls.api_origin),
            host=env.text("HOST", cls.host),
            port=env.whole("PORT", cls.port, most=65535),
            allowed_hosts=env.items(
                "MCP_ALLOWED_HOSTS",
                cls.allowed_hosts,
                _ALLOWED_HOST,
                "a comma separated list of hosts, such as mcp.example.org or localhost:*",
            ),
            allowed_origins=env.items(
                "MCP_ALLOWED_ORIGINS",
                cls.allowed_origins,
                _ALLOWED_ORIGIN,
                "a comma separated list of origins, such as https://app.example.org",
            ),
            max_request_bytes=env.whole("MAX_REQUEST_BYTES", cls.max_request_bytes),
            max_concurrent_requests=env.whole(
                "MAX_CONCURRENT_REQUESTS", cls.max_concurrent_requests
            ),
            request_timeout=env.seconds("REQUEST_TIMEOUT_SECONDS", cls.request_timeout),
            api_connect_timeout=env.seconds(
                "API_CONNECT_TIMEOUT_SECONDS", cls.api_connect_timeout
            ),
            api_read_timeout=env.seconds(
                "API_READ_TIMEOUT_SECONDS", cls.api_read_timeout
            ),
            api_total_timeout=env.seconds(
                "API_TOTAL_TIMEOUT_SECONDS", cls.api_total_timeout
            ),
            exchange_secret=env.secret("OPEN_EXCHANGE_SECRET"),
            client_ip_header=env.ip_header("CLIENT_IP_HEADER"),
            failed_tokens_per_minute=env.whole(
                "FAILED_TOKENS_PER_MINUTE", cls.failed_tokens_per_minute
            ),
            max_requests_per_token=env.whole(
                "MAX_REQUESTS_PER_TOKEN", cls.max_requests_per_token
            ),
            sentry_dsn=env.dsn("SENTRY_DSN"),
            sentry_environment=env.text("SENTRY_ENVIRONMENT", ""),
            sentry_release=env.text("SENTRY_RELEASE", ""),
        )


class _Reader:
    def __init__(self, environ: Mapping[str, str]) -> None:
        self._environ = environ

    def text(self, name: str, default: str) -> str:
        return self._environ.get(name, "").strip() or default

    def whole(self, name: str, default: int, most: int = 2**31) -> int:
        text = self.text(name, str(default))
        value = int(text) if re.fullmatch(r"[0-9]{1,10}", text) else 0
        if not 1 <= value <= most:
            raise SettingsError(name, f"a whole number from 1 to {most}")
        return value

    def seconds(self, name: str, default: float) -> float:
        text = self.text(name, str(default))
        try:
            value = float(text)
        except ValueError:
            value = 0
        if not (math.isfinite(value) and value > 0):
            raise SettingsError(name, "a number of seconds above 0")
        return value

    def items(
        self,
        name: str,
        default: tuple[str, ...],
        pattern: re.Pattern[str],
        needs: str,
    ) -> tuple[str, ...]:
        text = self.text(name, "")
        if not text:
            return default
        items = tuple(item.strip() for item in text.split(",") if item.strip())
        if not items or not all(pattern.fullmatch(item) for item in items):
            raise SettingsError(name, needs)
        return items

    def api_origin(self, name: str, default: str) -> str:
        value = self.text(name, default).lower()
        if not _is_api_origin(value):
            raise SettingsError(
                name,
                "an origin with no path, such as https://api.example.org. "
                "http is only for a loopback host",
            )
        return value

    def secret(self, name: str) -> str:
        value = self.text(name, "")
        if not _SECRET.fullmatch(value):
            raise SettingsError(name, "set to the 43 characters that OPEN made")
        return value

    def ip_header(self, name: str) -> str:
        value = self.text(name, "").lower()
        if value and (not _HEADER_NAME.fullmatch(value) or value in _FORGEABLE):
            raise SettingsError(
                name,
                "the name of a header that only the proxy can set, "
                "never X-Forwarded-For or Forwarded",
            )
        return value

    def dsn(self, name: str) -> str:
        value = self.text(name, "")
        if value and not _is_dsn(value):
            raise SettingsError(name, "a Sentry DSN")
        return value


# Each check below reads the value with the object that will use it later. Those
# raise more than they document, and always a kind of these.
_UNREADABLE = (ValueError, httpx2.InvalidURL)


def _is_api_origin(value: str) -> bool:
    if not _ORIGIN.fullmatch(value):
        return False
    try:
        url = httpx2.URL(value)
        # Plain http is only for this machine. Any other name is no address, so
        # ip_address() refuses it.
        private = (
            url.scheme == "https"
            or url.host == "localhost"
            or ip_address(url.host).is_loopback
        )
    except _UNREADABLE:
        return False
    return private and (url.port is None or 1 <= url.port <= 65535)


def _is_dsn(value: str) -> bool:
    try:
        Dsn(value)
    except _UNREADABLE:
        return False
    return True
