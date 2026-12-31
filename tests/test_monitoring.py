"""Sentry gets the classes and places of errors, and no text at all.

Sentry patches global state, so each case runs in its own process.
"""

import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.envelopes import events

PLANTED = "planted-text"

SETUP = """
import logging, sys
from pathlib import Path
import sentry_sdk
from open_mcp.logs import configure_logging, request_id
from open_mcp.monitoring import init_sentry
from open_mcp.settings import Settings
from tests.envelopes import DSN, FileTransport
PLANTED = "planted-" + "text"
transport = FileTransport(Path(sys.argv[1]))
"""
OURS = """
configure_logging()
init_sentry(
    Settings(sentry_dsn=DSN, sentry_environment="test", sentry_release="abc123"),
    transport,
)
"""
# Sentry with its own defaults, and with log records as events, as here.
DEFAULTS = """
from sentry_sdk.integrations.logging import LoggingIntegration
sentry_sdk.init(
    DSN,
    transport=transport,
    integrations=[LoggingIntegration(event_level=logging.ERROR)],
)
"""

Run = Callable[..., Path]


@pytest.fixture
def run(tmp_path: Path) -> Run:
    def run_code(init: str, code: str, status: int = 0) -> Path:
        path = tmp_path / f"envelopes-{len(list(tmp_path.iterdir()))}"
        done = subprocess.run(
            [sys.executable, "-c", SETUP + init + textwrap.dedent(code), str(path)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.returncode == status, done.stderr
        return path

    return run_code


CRASH = """
request_id.set("made-by-the-server")
sentry_sdk.set_user({"id": PLANTED})
sentry_sdk.set_tag("tag", PLANTED)
sentry_sdk.set_extra("extra", PLANTED)
sentry_sdk.set_context("context", {"x": PLANTED})
sentry_sdk.add_breadcrumb(message=PLANTED)
def crash(argument):
    try:
        raise KeyError(argument)
    except KeyError as error:
        raise ExceptionGroup(argument, [ValueError(argument)]) from error
try:
    crash(PLANTED)
except ExceptionGroup:
    logging.getLogger("library").exception("%s", PLANTED, extra={"x": PLANTED})
"""


def test_an_error_arrives_without_its_text(run: Run) -> None:
    control = run(DEFAULTS, CRASH)
    assert control.read_text().count(PLANTED) > 5

    path = run(OURS, CRASH)
    assert PLANTED not in path.read_text()
    [event] = events(path)
    assert set(event) == {
        "event_id",
        "timestamp",
        "platform",
        "level",
        "logger",
        "environment",
        "release",
        "tags",
        "exception",
    }
    assert event["level"] == "error"
    assert event["logger"] == "library"
    assert event["environment"] == "test"
    assert event["release"] == "abc123"
    assert event["tags"] == {"request_id": "made-by-the-server"}
    values = event["exception"]["values"]
    assert sorted(value["type"] for value in values) == [
        "ExceptionGroup",
        "KeyError",
        "ValueError",
    ]
    assert all(set(value) <= {"type", "module", "stacktrace"} for value in values)
    [frames] = [
        value["stacktrace"]["frames"]
        for value in values
        if value["type"] == "ExceptionGroup"
    ]
    assert [frame["function"] for frame in frames] == ["<module>", "crash"]
    assert all(
        set(frame) <= {"filename", "abs_path", "function", "module", "lineno", "in_app"}
        for frame in frames
    )


def test_an_error_without_an_exception_names_its_place(run: Run) -> None:
    code = "logging.getLogger('library').error('%s', PLANTED)"
    assert PLANTED in run(DEFAULTS, code).read_text()
    path = run(OURS, code)
    assert PLANTED not in path.read_text()
    [event] = events(path)
    assert event["message"].startswith("library at <string>:")
    assert "exception" not in event
    assert "tags" not in event


def test_an_uncaught_exception_arrives_once(run: Run) -> None:
    path = run(OURS, "raise ValueError(PLANTED)", status=1)
    [event] = events(path)
    assert event["exception"]["values"][0]["type"] == "ValueError"
    assert PLANTED not in path.read_text()


def test_nothing_below_error_and_nothing_else_is_sent(run: Run) -> None:
    code = """
    from sentry_sdk import metrics
    logging.getLogger("library").warning(PLANTED)
    logging.getLogger("open_mcp").info(PLANTED)
    sentry_sdk.logger.error(PLANTED)
    metrics.count(PLANTED, 1)
    with sentry_sdk.start_span(name=PLANTED):
        pass
    sentry_sdk.flush()
    """
    assert events(run(OURS, code)) == []


def test_nothing_is_sent_when_the_filter_fails(run: Run) -> None:
    code = """
    import open_mcp.monitoring as monitoring
    def broken(record): raise RuntimeError(PLANTED)
    monitoring.where = broken
    logging.getLogger("library").error(PLANTED)
    """
    assert events(run(OURS, code)) == []


def test_only_the_log_integration_is_on(run: Run) -> None:
    code = """
    client = sentry_sdk.get_client()
    assert client.is_active()
    assert set(client.integrations) == {"logging"}, client.integrations
    options = client.options
    assert options["traces_sample_rate"] is None
    assert options["auto_session_tracking"] is False
    assert options["max_breadcrumbs"] == 0
    assert options["server_name"] == ""
    collected = options["data_collection"]
    assert collected["mcp"] == {"inputs": False, "outputs": False}
    assert collected["gen_ai"] == {"inputs": False, "outputs": False}
    assert collected["graphql"] == {"document": False, "variables": False}
    assert collected["http_headers"] == {"request": {"mode": "off"}}
    for name in ("cookies", "url_query_params"):
        assert collected[name] == {"mode": "off"}
    for name in (
        "user_info", "http_bodies", "database_query_data", "queues",
        "stack_frame_variables", "frame_context_lines",
    ):
        assert not collected[name], name
    known = {
        "mcp", "gen_ai", "graphql", "http_headers", "cookies", "url_query_params",
        "user_info", "http_bodies", "database_query_data", "queues",
        "stack_frame_variables", "frame_context_lines",
    }
    assert set(collected) == known, "Sentry has a new category: turn it off"
    """
    run(OURS, code)


def test_the_environment_cannot_turn_more_on(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SENTRY_SPOTLIGHT", "true")
    monkeypatch.setenv("SENTRY_DEBUG", "true")
    code = """
    client = sentry_sdk.get_client()
    assert client.spotlight is None
    assert client.options["debug"] is False
    """
    run(OURS, code)


def test_sentry_starts_only_with_a_dsn(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SENTRY_DSN", "https://madeup@sentry.example.org/2")
    code = """
    init_sentry(Settings(), transport)
    assert not sentry_sdk.get_client().is_active()
    """
    run("", code)


def test_a_flood_of_errors_is_cut_to_ten_a_minute(run: Run) -> None:
    code = """
    import time
    real = time.monotonic
    def flood():
        for _ in range(25):
            logging.getLogger("library").error(PLANTED)
    flood()
    time.monotonic = lambda: real() + 59
    flood()
    time.monotonic = lambda: real() + 61
    flood()
    """
    assert len(events(run(OURS, code))) == 20
