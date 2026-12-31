"""Keep what Sentry would send, exactly as it would go over the network."""

import json
from pathlib import Path
from typing import Any

from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

DSN = "https://madeup@sentry.example.org/1"


class FileTransport(Transport):
    """Adds each serialized envelope to a file instead of sending it."""

    def __init__(self, path: Path) -> None:
        super().__init__({"dsn": DSN})
        self.path = path

    def capture_envelope(self, envelope: Envelope) -> None:
        with self.path.open("ab") as file:
            file.write(envelope.serialize() + b"\n")


def events(path: Path) -> list[dict[str, Any]]:
    """The events in the file, after checking that it holds nothing else."""
    if not path.exists():
        return []
    lines = [json.loads(line) for line in path.read_bytes().splitlines() if line]
    found = []
    # Three lines each: the envelope's header, the item's header, the event.
    for header, item, event in zip(*[iter(lines)] * 3, strict=True):
        assert set(header) == {"event_id", "sent_at"}
        assert item["type"] == "event"
        found.append(event)
    return found
