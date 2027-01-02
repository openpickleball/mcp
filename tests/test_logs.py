"""A log line holds only what the formatter knows, never a message or a value."""

import json
import logging
import subprocess
import sys
import textwrap
import uuid
from typing import Any

import pytest

from open_mcp.logs import ExchangeCounts, JsonFormatter, log_event, request_id

PLANTED = "planted-text"


class Capture(logging.Handler):
    """Keeps the formatted lines of the loggers it is added to."""

    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(JsonFormatter())
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))

    def only(self) -> dict[str, Any]:
        [line] = self.lines
        assert "\n" not in line
        found: dict[str, Any] = json.loads(line)
        return found


@pytest.fixture
def capture(monkeypatch: pytest.MonkeyPatch) -> Capture:
    handler = Capture()
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [handler])
    monkeypatch.setattr(root, "level", logging.DEBUG)
    logging.getLogger("open_mcp").setLevel(logging.INFO)
    return handler


def test_an_event_of_this_package(capture: Capture) -> None:
    rid = str(uuid.uuid4())
    token = request_id.set(rid)
    try:
        log_event("tool_call", tool="get_player", result="ok", duration_ms=12)
    finally:
        request_id.reset(token)
    line = capture.only()
    assert line.pop("time").endswith("+00:00")
    assert line == {
        "level": "INFO",
        "logger": "open_mcp",
        "event": "tool_call",
        "tool": "get_player",
        "result": "ok",
        "duration_ms": 12,
        "request_id": rid,
    }


def test_the_counts_are_one_line_and_start_again(capture: Capture) -> None:
    counts = ExchangeCounts()
    counts.sent += 3
    counts.granted += 2
    counts.refused += 1
    counts.write()
    line = capture.only()
    assert (line["level"], line["event"]) == ("INFO", "exchange_counts")
    assert line["counts"] == {
        "sent": 3,
        "granted": 2,
        "refused": 1,
        "held": 0,
        "throttled": 0,
        "failed": 0,
        "broken": 0,
        "limited": 0,
        "malformed": 0,
    }
    counts.write()
    assert len(capture.lines) == 1
    assert counts == ExchangeCounts()


def test_a_broken_exchange_is_an_error(capture: Capture) -> None:
    counts = ExchangeCounts()
    counts.sent = counts.broken = 1
    counts.write()
    assert capture.only()["level"] == "ERROR"


def test_the_counts_of_a_library_are_not_written(capture: Capture) -> None:
    logging.getLogger("library").warning("x", extra={"counts": {"sent": PLANTED}})
    assert PLANTED not in capture.lines[0]


def test_counts_that_are_no_numbers_are_not_written(capture: Capture) -> None:
    counts = ExchangeCounts()
    counts.sent = PLANTED  # type: ignore[assignment]  # what a mistake would do
    counts.write()
    assert PLANTED not in capture.lines[0]


def test_a_message_of_this_package_is_not_written(capture: Capture) -> None:
    logging.getLogger("open_mcp.other").error("%s", PLANTED, extra={"note": PLANTED})
    assert PLANTED not in capture.lines[0]


def test_a_record_of_a_library(capture: Capture) -> None:
    logging.getLogger("library.part").warning(
        f"message {PLANTED} %s",
        PLANTED,
        extra={"event": PLANTED, "tool": PLANTED, "result": PLANTED, "x": PLANTED},
        stack_info=True,
    )
    assert PLANTED not in capture.lines[0]
    line = capture.only()
    del line["time"]
    at = line.pop("at")
    assert at.startswith(__file__)
    assert at.endswith(":test_a_record_of_a_library")
    assert line == {"level": "WARNING", "logger": "library.part"}


class MadeUpError(Exception):
    pass


def crash(depth: int = 0) -> None:
    """Raise a cause, a context, and a group, each holding the planted text."""
    if depth:
        crash(depth - 1)
    try:
        try:
            raise KeyError(PLANTED)
        except KeyError as error:
            raise MadeUpError(PLANTED) from error
    except MadeUpError:
        raise ExceptionGroup(  # noqa: B904 - the implicit context is the point
            PLANTED, [ValueError(PLANTED), ExceptionGroup("g", [OSError(PLANTED)])]
        )


def test_an_exception_is_its_classes_and_frames(capture: Capture) -> None:
    try:
        crash()
    except ExceptionGroup:
        logging.getLogger("library").exception("%s", PLANTED)
    assert PLANTED not in capture.lines[0]
    exceptions = capture.only()["exceptions"]
    assert sorted(item["type"] for item in exceptions) == [
        "ExceptionGroup",
        "ExceptionGroup",
        "KeyError",
        "OSError",
        "ValueError",
        f"{__name__}.MadeUpError",
    ]
    frames = exceptions[0]["frames"]
    assert [frame.rsplit(":", 1)[1] for frame in frames] == [
        "test_an_exception_is_its_classes_and_frames",
        "crash",
    ]
    assert frames[0].startswith(f"{__file__}:")


def test_a_loop_of_exceptions_ends(capture: Capture) -> None:
    first, second = ValueError(PLANTED), KeyError(PLANTED)
    first.__cause__, second.__cause__ = second, first
    logging.getLogger("library").error("x", exc_info=first)
    assert [item["type"] for item in capture.only()["exceptions"]] == [
        "ValueError",
        "KeyError",
    ]


def test_many_exceptions_and_frames_are_cut(capture: Capture) -> None:
    group = ExceptionGroup("g", [ValueError() for _ in range(500)])

    def deep(left: int) -> None:
        if left:
            deep(left - 1)
        raise group

    try:
        deep(200)
    except ExceptionGroup:
        logging.getLogger("library").exception("x")
    exceptions = capture.only()["exceptions"]
    assert len(exceptions) == 20
    assert len(exceptions[0]["frames"]) == 50


def test_error_with_no_exception(capture: Capture) -> None:
    logging.getLogger("library").error("x", exc_info=True)
    assert "exceptions" not in capture.only()


def run(body: str) -> subprocess.CompletedProcess[str]:
    """Run code in its own process, since it changes this one's global state."""
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(body)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


SETUP = """
import logging, sys, threading, warnings
PLANTED = "planted-" + "text"
old = logging.StreamHandler(sys.stderr)
logging.basicConfig(handlers=[old], level=logging.DEBUG)
if {configured}:
    from open_mcp.logs import configure_logging
    configure_logging()
"""

LEAKS = {
    "a record": "logging.getLogger('library').error('%s', PLANTED)",
    "a record that cannot be formatted": (
        "logging.getLogger('library').error('%d', PLANTED)"
    ),
    "a warning": "warnings.warn(PLANTED)",
    "an uncaught exception": "raise ValueError(PLANTED)",
    "an uncaught exception in a thread": """
def work(): raise ValueError(PLANTED)
thread = threading.Thread(target=work); thread.start(); thread.join()
""",
    "an exception nobody can catch": """
class Bad:
    def __del__(self): raise ValueError(PLANTED)
bad = Bad(); del bad
""",
}


@pytest.mark.parametrize("code", LEAKS.values(), ids=LEAKS.keys())
def test_a_process_writes_only_json_lines_to_stdout(code: str) -> None:
    control = run(SETUP.format(configured=False) + code)
    assert PLANTED in control.stderr

    done = run(SETUP.format(configured=True) + code)
    assert done.stderr == ""
    assert PLANTED not in done.stdout
    line = json.loads(done.stdout)
    assert line["level"] in ("WARNING", "ERROR", "CRITICAL")


def test_a_handler_that_fails_prints_nothing() -> None:
    code = """
    class Broken(logging.Handler):
        def emit(self, record):
            try: raise OSError(PLANTED)
            except OSError: self.handleError(record)
    logging.getLogger().addHandler(Broken())
    logging.getLogger("library").error(PLANTED)
    """
    setup = textwrap.dedent(SETUP)
    body = textwrap.dedent(code)
    assert PLANTED in run(setup.format(configured=False) + body).stderr
    done = run(setup.format(configured=True) + body)
    assert done.stderr == ""
    assert PLANTED not in done.stdout


def test_info_of_a_library_is_left_out() -> None:
    done = run(
        SETUP.format(configured=True)
        + """
logging.getLogger("httpx2").info("GET http://x/?q=%s", PLANTED)
from open_mcp.logs import log_event
log_event("server_started")
"""
    )
    assert json.loads(done.stdout)["event"] == "server_started"
