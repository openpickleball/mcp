"""Limits failed tokens by who sent them, without locking players out.

Many players can share one address, such as that of their assistant's provider.
So a token that worked a short time ago passes even when its address is over
the limit. Nothing here answers a request: OPEN still checks each token.

Everything is in memory, is small, and is never logged.
"""

import hashlib
import math
import os
from collections import OrderedDict
from collections.abc import Callable
from ipaddress import IPv6Address, IPv6Network, ip_address

from starlette.types import Scope

# Every request whose address cannot be read shares this source.
UNKNOWN = "unknown"

MOST_SOURCES = 10_000
MOST_TOKENS = 10_000
_KNOWN_SECONDS = 3600

Clock = Callable[[], float]


def source(scope: Scope, header: str) -> str:
    """The address that a request came from.

    With a header's name, only that header counts, and it must hold one address.
    The client can forge every other one.
    """
    if header:
        name = header.encode("ascii")
        values = [value for key, value in scope["headers"] if key == name]
        text = values[0].decode("latin-1").strip() if len(values) == 1 else ""
    else:
        text = (scope.get("client") or ("",))[0]
    try:
        address = ip_address(text)
    except ValueError:
        return UNKNOWN
    if not isinstance(address, IPv6Address):
        return str(address)
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    # One client usually has a whole /64, so it could change its address freely.
    return str(IPv6Network((int(address), 64), strict=False))


class FailedTokens:
    """A bucket for each source. A failure takes one out, and it refills evenly."""

    def __init__(self, per_minute: int, clock: Clock) -> None:
        self._size = per_minute
        self._clock = clock
        # What is left and when, the source that failed longest ago first.
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._buckets)

    def wait(self, source: str) -> int:
        """The seconds until this source may send a new token. 0 means now."""
        left = self._left(source)
        # Rounded, or a full second of refilling could fall just short of 1.
        missing = round((1 - left) * 60 / self._size, 6)
        return max(0, math.ceil(missing))

    def spend(self, source: str) -> None:
        # Below 0, because requests at once all pass before the first one fails.
        left = max(self._left(source) - 1, -self._size)
        self._buckets[source] = (left, self._clock())
        self._buckets.move_to_end(source)
        if len(self._buckets) > MOST_SOURCES:
            self._buckets.popitem(last=False)

    def _left(self, source: str) -> float:
        left, since = self._buckets.get(source, (self._size, 0))
        refilled = (self._clock() - since) * self._size / 60
        return min(self._size, left + refilled)


class KnownTokens:
    """Remembers for an hour that a token worked, which makes it no guess."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._key = os.urandom(32)
        # When each digest is forgotten, the one that worked longest ago first.
        self._until: OrderedDict[bytes, float] = OrderedDict()

    def __len__(self) -> int:
        return len(self._until)

    def __contains__(self, token: str) -> bool:
        digest = self.digest(token)
        until = self._until.get(digest)
        if until is not None and until <= self._clock():
            del self._until[digest]
            return False
        return until is not None

    def add(self, token: str) -> None:
        digest = self.digest(token)
        self._until[digest] = self._clock() + _KNOWN_SECONDS
        self._until.move_to_end(digest)
        if len(self._until) > MOST_TOKENS:
            self._until.popitem(last=False)

    def forget(self, token: str) -> None:
        self._until.pop(self.digest(token), None)

    def digest(self, token: str) -> bytes:
        """Stands for the token in memory. Without the key it tells nothing."""
        return hashlib.blake2b(token.encode(), key=self._key, digest_size=16).digest()
