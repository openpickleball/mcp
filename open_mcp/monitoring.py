"""Error reports to Sentry, with no text from a caller, a player, or the API.

Sentry's own defaults record a tool's input and output, local variables, and
the text of messages and exceptions. Everything that collects is off here, and
`before_send` builds a new event from the fields it knows.
"""

import logging
import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Any

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.transport import Transport

from open_mcp.logs import request_id, where
from open_mcp.settings import Settings

if TYPE_CHECKING:
    from sentry_sdk._types import DataCollectionUserOptions
    from sentry_sdk.types import Event, Hint

DATA_COLLECTION: "DataCollectionUserOptions" = {
    "mcp": {"inputs": False, "outputs": False},
    "gen_ai": {"inputs": False, "outputs": False},
    "graphql": {"document": False, "variables": False},
    "http_headers": {"request": {"mode": "off"}},
    "http_bodies": [],
    "cookies": {"mode": "off"},
    "url_query_params": {"mode": "off"},
    "user_info": False,
    "database_query_data": False,
    "queues": False,
    "stack_frame_variables": False,
    "frame_context_lines": 0,
}

_EVENT_FIELDS = (
    "event_id",
    "timestamp",
    "platform",
    "level",
    "logger",
    "environment",
    "release",
)
_FRAME_FIELDS = ("filename", "abs_path", "function", "module", "lineno", "in_app")


_MOST_EVENTS = 10
_PER_SECONDS = 60
_sent: deque[float] = deque(maxlen=_MOST_EVENTS)
_sent_lock = threading.Lock()


def init_sentry(settings: Settings, transport: Transport | None = None) -> None:
    """Start Sentry if there is a DSN. Call it after `configure_logging`.

    An `ERROR` record becomes an event. That covers uncaught exceptions, since
    `configure_logging` logs them.
    """
    if not settings.sentry_dsn:
        return
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        # Never None: Sentry would then look for a variable or a git commit.
        environment=settings.sentry_environment,
        release=settings.sentry_release,
        server_name="",
        transport=transport,
        default_integrations=False,
        auto_enabling_integrations=False,
        integrations=[
            LoggingIntegration(
                level=None, breadcrumb_level=None, event_level=logging.ERROR
            )
        ],
        data_collection=DATA_COLLECTION,
        before_send=before_send,
        before_send_log=lambda log, hint: None,
        before_send_metric=lambda metric, hint: None,
        traces_sample_rate=None,
        auto_session_tracking=False,
        send_client_reports=False,
        enable_backpressure_handling=False,
        max_breadcrumbs=0,
        attach_stacktrace=False,
        spotlight=False,
        debug=False,
    )


def before_send(event: "Event", hint: "Hint") -> "Event | None":
    """A new event with known fields only. Sentry sends nothing if this raises.

    A flood of errors would use up the quota that other errors need, so the rest
    of a minute's events are dropped. The logs keep every record.
    """
    if not _may_send():
        return None
    source: dict[str, Any] = dict(event)
    safe: dict[str, Any] = {
        name: source[name] for name in _EVENT_FIELDS if source.get(name)
    }
    rid = request_id.get()
    if rid is not None:
        safe["tags"] = {"request_id": rid}
    exceptions = (source.get("exception") or {}).get("values") or []
    if exceptions:
        safe["exception"] = {"values": [_exception(value) for value in exceptions]}
    else:
        # Sentry groups events by this. The record's own message is never sent.
        safe["message"] = f"{hint['log_record'].name} at {where(hint['log_record'])}"
    result: Event = safe  # type: ignore[assignment]  # built from an Event's own keys
    return result


def _may_send() -> bool:
    now = time.monotonic()
    with _sent_lock:
        if len(_sent) == _MOST_EVENTS and now - _sent[0] < _PER_SECONDS:
            return False
        _sent.append(now)
        return True


def _exception(value: dict[str, Any]) -> dict[str, Any]:
    frames = (value.get("stacktrace") or {}).get("frames") or []
    return {
        "type": value.get("type"),
        "module": value.get("module"),
        "stacktrace": {
            "frames": [
                {name: frame[name] for name in _FRAME_FIELDS if name in frame}
                for frame in frames
            ]
        },
    }
