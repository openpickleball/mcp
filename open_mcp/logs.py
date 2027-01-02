"""Logs that hold only what the formatter knows.

A library can put a caller's text in a message, an argument, or an exception.
So the formatter writes a short list of known fields and leaves out the rest,
instead of looking for text to remove.
"""

import datetime as dt
import json
import logging
import sys
import threading
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import asdict, dataclass, fields
from types import TracebackType
from typing import Any

PACKAGE = "open_mcp"

_OWN_FIELDS = ("event", "tool", "result", "duration_ms")
_MOST_EXCEPTIONS = 20
_MOST_FRAMES = 50

_logger = logging.getLogger(PACKAGE)

# The id the server makes for each HTTP request, never the client's.
request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


@dataclass
class ToolOutcome:
    """Carries an API error's code from the failed tool to the tool call's log line.

    A tool can run in another task, whose context is a copy. The object in the
    copy is the same one, so a change to it is seen outside.
    """

    api_error: str | None = None


tool_outcome: ContextVar[ToolOutcome | None] = ContextVar("tool_outcome", default=None)


def note_api_error(code: str | None) -> None:
    """Keep the code of the API error that ended the tool, or None for another."""
    outcome = tool_outcome.get()
    if outcome is not None:
        outcome.api_error = code


def log_event(
    event: str,
    *,
    tool: str | None = None,
    result: str | None = None,
    duration_ms: int | None = None,
) -> None:
    """Write one line. Every value must be this server's own, never a caller's."""
    fields = {
        "event": event,
        "tool": tool,
        "result": result,
        "duration_ms": duration_ms,
    }
    _logger.info(event, extra=fields)


@dataclass
class ExchangeCounts:
    """What became of the tokens since the last line, as numbers only.

    `sent` is every exchange asked for. One that the client did not wait for has
    no outcome. `limited` and `malformed` tokens were not sent.
    """

    sent: int = 0
    granted: int = 0
    refused: int = 0
    held: int = 0
    throttled: int = 0
    failed: int = 0
    broken: int = 0
    limited: int = 0
    malformed: int = 0

    def write(self) -> None:
        """Write one line and start again at 0. Nothing to count writes nothing."""
        counts = asdict(self)
        if not any(counts.values()):
            return
        # Broken is a wrong secret or a defect, which somebody has to repair, so
        # it must reach Sentry.
        level = logging.ERROR if self.broken else logging.INFO
        event = "exchange_counts"
        _logger.log(level, event, extra={"event": event, "counts": counts})
        for each in fields(self):
            setattr(self, each.name, 0)


class JsonFormatter(logging.Formatter):
    """One JSON object for each record, without its message or arguments."""

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "time": dt.datetime.fromtimestamp(record.created, dt.UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
        }
        own = record.name == PACKAGE or record.name.startswith(f"{PACKAGE}.")
        if own:
            for name in _OWN_FIELDS:
                value = getattr(record, name, None)
                if value is not None:
                    line[name] = value
            counts = getattr(record, "counts", None)
            if counts is not None:
                line["counts"] = {
                    name: value
                    for name, value in counts.items()
                    if isinstance(value, int)
                }
        if "event" not in line:
            line["at"] = where(record)
        rid = request_id.get()
        if rid is not None:
            line["request_id"] = rid
        if isinstance(record.exc_info, tuple) and record.exc_info[1] is not None:
            line["exceptions"] = [
                {"type": _class_name(error), "frames": _frames(error.__traceback__)}
                for error in _related(record.exc_info[1])
            ]
        return json.dumps(line)


def where(record: logging.LogRecord) -> str:
    """The place in the code that wrote the record."""
    return f"{record.pathname}:{record.lineno}:{record.funcName}"


def _class_name(error: BaseException) -> str:
    kind = type(error)
    if kind.__module__ == "builtins":
        return kind.__qualname__
    return f"{kind.__module__}.{kind.__qualname__}"


def _related(error: BaseException) -> list[BaseException]:
    """The exception, then its causes, contexts, and group members, each once."""
    found: list[BaseException] = []
    waiting = [error]
    while waiting and len(found) < _MOST_EXCEPTIONS:
        current = waiting.pop(0)
        if any(current is known for known in found):
            continue
        found.append(current)
        if isinstance(current, BaseExceptionGroup):
            waiting.extend(current.exceptions)
        waiting.extend(
            linked
            for linked in (current.__cause__, current.__context__)
            if linked is not None
        )
    return found


def _frames(traceback: TracebackType | None) -> list[str]:
    return list(_each_frame(traceback))[-_MOST_FRAMES:]


def _each_frame(traceback: TracebackType | None) -> Iterator[str]:
    while traceback is not None:
        code = traceback.tb_frame.f_code
        yield f"{code.co_filename}:{traceback.tb_lineno}:{code.co_name}"
        traceback = traceback.tb_next


def configure_logging() -> None:
    """Send every record, warning, and uncaught exception through the formatter."""
    # Otherwise logging prints a record it could not write, message included.
    logging.raiseExceptions = False
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.WARNING)
    _logger.setLevel(logging.INFO)
    logging.captureWarnings(True)
    # Python prints these with their text. As ERROR records they reach Sentry too.
    sys.excepthook = _log_uncaught
    sys.unraisablehook = lambda args: _log_uncaught(
        args.exc_type, args.exc_value, args.exc_traceback
    )
    threading.excepthook = lambda args: _log_uncaught(
        args.exc_type, args.exc_value, args.exc_traceback
    )


def _log_uncaught(
    kind: type[BaseException],
    error: BaseException | None,
    traceback: TracebackType | None,
) -> None:
    logging.getLogger("uncaught").error(
        "uncaught exception", exc_info=(kind, error or kind(), traceback)
    )
