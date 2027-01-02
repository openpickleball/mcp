"""Settings come from the environment, and a bad value never repeats itself."""

import tomllib
from pathlib import Path

import pytest

from open_mcp import VERSION
from open_mcp.settings import Settings, SettingsError

ROOT = Path(__file__).resolve().parent.parent
SECRET = "s" * 43
# The one variable without a default.
NEEDED = {"OPEN_EXCHANGE_SECRET": SECRET}


def test_the_version_matches_pyproject() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["version"] == VERSION


def test_the_defaults() -> None:
    settings = Settings.from_env(NEEDED)
    assert settings == Settings(exchange_secret=SECRET)
    assert settings.api_origin == "http://localhost:8000"
    assert (settings.host, settings.port) == ("127.0.0.1", 8080)
    assert settings.allowed_hosts == ("localhost:*", "127.0.0.1:*", "[::1]:*")
    assert settings.allowed_origins == ()
    assert settings.max_request_bytes == 65536
    assert settings.max_concurrent_requests == 32
    assert settings.request_timeout == 30
    assert settings.api_connect_timeout == 3
    assert settings.api_read_timeout == 10
    assert settings.api_total_timeout == 15
    assert settings.client_ip_header == ""
    assert settings.failed_tokens_per_minute == 60
    assert settings.max_requests_per_token == 8
    assert settings.sentry_dsn == ""


def test_every_variable_is_read() -> None:
    settings = Settings.from_env(
        {
            "OPEN_API_BASE_URL": "https://API.example.org:8443",
            "HOST": "0.0.0.0",  # noqa: S104 - a value to parse, nothing listens
            "PORT": "9000",
            "MCP_ALLOWED_HOSTS": "mcp.example.org, mcp.example.org:*",
            "MCP_ALLOWED_ORIGINS": "https://app.example.org,app://*",
            "MAX_REQUEST_BYTES": "10",
            "MAX_CONCURRENT_REQUESTS": "2",
            "REQUEST_TIMEOUT_SECONDS": "1.5",
            "API_CONNECT_TIMEOUT_SECONDS": "1",
            "API_READ_TIMEOUT_SECONDS": "2",
            "API_TOTAL_TIMEOUT_SECONDS": "3",
            "OPEN_EXCHANGE_SECRET": f" {SECRET} ",
            "CLIENT_IP_HEADER": "DO-Connecting-IP",
            "FAILED_TOKENS_PER_MINUTE": "4",
            "MAX_REQUESTS_PER_TOKEN": "5",
            "SENTRY_DSN": "https://key@sentry.example.org/1",
            "SENTRY_ENVIRONMENT": "production",
            "SENTRY_RELEASE": "abc123",
        }
    )
    assert settings == Settings(
        api_origin="https://api.example.org:8443",
        host="0.0.0.0",  # noqa: S104 - a value to compare, nothing listens
        port=9000,
        allowed_hosts=("mcp.example.org", "mcp.example.org:*"),
        allowed_origins=("https://app.example.org", "app://*"),
        max_request_bytes=10,
        max_concurrent_requests=2,
        request_timeout=1.5,
        api_connect_timeout=1,
        api_read_timeout=2,
        api_total_timeout=3,
        exchange_secret=SECRET,
        client_ip_header="do-connecting-ip",
        failed_tokens_per_minute=4,
        max_requests_per_token=5,
        sentry_dsn="https://key@sentry.example.org/1",
        sentry_environment="production",
        sentry_release="abc123",
    )


def test_an_empty_variable_means_the_default() -> None:
    names = (
        "OPEN_API_BASE_URL",
        "HOST",
        "PORT",
        "MCP_ALLOWED_HOSTS",
        "CLIENT_IP_HEADER",
        "SENTRY_DSN",
    )
    found = Settings.from_env(NEEDED | dict.fromkeys(names, " "))
    assert found == Settings(exchange_secret=SECRET)


@pytest.mark.parametrize("environ", [{}, {"OPEN_EXCHANGE_SECRET": " "}])
def test_the_exchange_secret_has_no_default(environ: dict[str, str]) -> None:
    with pytest.raises(SettingsError, match="OPEN_EXCHANGE_SECRET"):
        Settings.from_env(environ)


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:8000",
        "http://127.0.0.1",
        "http://127.8.9.1:80",
        "http://[::1]:8000",
        "https://api.example.org",
    ],
)
def test_an_origin_that_is_accepted(origin: str) -> None:
    assert (
        Settings.from_env(NEEDED | {"OPEN_API_BASE_URL": origin}).api_origin == origin
    )


PLANTED = "planted-secret"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OPEN_API_BASE_URL", f"http://{PLANTED}.example.org"),
        ("OPEN_API_BASE_URL", f"http://localhost.{PLANTED}.org"),
        ("OPEN_API_BASE_URL", "http://10.0.0.1"),
        ("OPEN_API_BASE_URL", f"https://user:{PLANTED}@example.org"),
        ("OPEN_API_BASE_URL", "https://@example.org"),
        ("OPEN_API_BASE_URL", f"https://example.org/{PLANTED}"),
        ("OPEN_API_BASE_URL", "https://example.org/"),
        ("OPEN_API_BASE_URL", f"https://example.org?{PLANTED}"),
        ("OPEN_API_BASE_URL", "https://example.org?"),
        ("OPEN_API_BASE_URL", f"https://example.org#{PLANTED}"),
        ("OPEN_API_BASE_URL", "https://exam ple.org"),
        ("OPEN_API_BASE_URL", "https://example.org\\@other.example"),
        ("OPEN_API_BASE_URL", "https://example.org:99999"),
        ("OPEN_API_BASE_URL", "https://example.org:0"),
        ("OPEN_API_BASE_URL", f"https://[{PLANTED}"),
        ("OPEN_API_BASE_URL", f"ftp://{PLANTED}"),
        ("OPEN_API_BASE_URL", PLANTED),
        # The HTTP client refuses these when it starts.
        ("OPEN_API_BASE_URL", "https://999.999.999.999"),
        ("OPEN_API_BASE_URL", "https://[1::2::3]"),
        ("PORT", PLANTED),
        ("PORT", "0"),
        ("PORT", "65536"),
        ("MAX_REQUEST_BYTES", "0"),
        ("MAX_REQUEST_BYTES", "1.5"),
        ("MAX_CONCURRENT_REQUESTS", "-1"),
        ("REQUEST_TIMEOUT_SECONDS", "0"),
        ("REQUEST_TIMEOUT_SECONDS", "nan"),
        ("REQUEST_TIMEOUT_SECONDS", "inf"),
        ("API_CONNECT_TIMEOUT_SECONDS", PLANTED),
        ("API_READ_TIMEOUT_SECONDS", "-2"),
        ("API_TOTAL_TIMEOUT_SECONDS", "0"),
        ("MCP_ALLOWED_HOSTS", f"https://{PLANTED}"),
        ("MCP_ALLOWED_HOSTS", "*"),
        ("MCP_ALLOWED_HOSTS", ","),
        ("MCP_ALLOWED_ORIGINS", " , "),
        ("MCP_ALLOWED_ORIGINS", PLANTED),
        ("MCP_ALLOWED_ORIGINS", "*"),
        ("MCP_ALLOWED_ORIGINS", "null"),
        ("MCP_ALLOWED_ORIGINS", "https://*"),
        ("MCP_ALLOWED_ORIGINS", "https://app.example.org/"),
        ("OPEN_EXCHANGE_SECRET", PLANTED),
        ("OPEN_EXCHANGE_SECRET", PLANTED + "s" * 28),
        ("OPEN_EXCHANGE_SECRET", PLANTED + "s" * 30),
        ("OPEN_EXCHANGE_SECRET", PLANTED + "s" * 28 + "+"),
        ("OPEN_EXCHANGE_SECRET", PLANTED + "s" * 28 + "\u00e9"),
        ("CLIENT_IP_HEADER", "X-Forwarded-For"),
        ("CLIENT_IP_HEADER", "forwarded"),
        ("CLIENT_IP_HEADER", f"{PLANTED}:"),
        ("CLIENT_IP_HEADER", f"{PLANTED},other"),
        ("CLIENT_IP_HEADER", "-ip"),
        ("FAILED_TOKENS_PER_MINUTE", "0"),
        ("MAX_REQUESTS_PER_TOKEN", "0"),
        ("SENTRY_DSN", PLANTED),
        ("SENTRY_DSN", f"https://{PLANTED}.example.org/1"),
        ("SENTRY_DSN", f"https://key@sentry.example.org:{PLANTED}/1"),
        ("SENTRY_DSN", f"https://[{PLANTED}@sentry.example.org/1"),
    ],
)
def test_a_bad_value_is_named_and_never_repeated(name: str, value: str) -> None:
    with pytest.raises(SettingsError) as caught:
        Settings.from_env(NEEDED | {name: value})
    assert name in str(caught.value)
    chain: BaseException | None = caught.value
    while chain is not None:
        assert PLANTED not in repr(chain)
        chain = chain.__cause__ or chain.__context__


def test_no_secret_is_in_the_repr() -> None:
    settings = Settings(sentry_dsn=PLANTED, exchange_secret=PLANTED)
    assert PLANTED not in repr(settings)
