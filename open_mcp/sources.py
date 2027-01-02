"""Limits failed tokens by who sent them, without locking players out.

Many players can share one address, such as that of their assistant's provider.
So an address over its limit is slowed and never shut out, and a token that
worked a short time ago is not slowed. Nothing here answers a request: OPEN
still checks each token.

Everything is in memory, is small, and is never logged.
"""

import hashlib
import os
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ipaddress import IPv6Address, IPv6Network, ip_address

from starlette.types import Scope

# Every request whose address cannot be read shares this source.
UNKNOWN = "unknown"

MOST_SOURCES = 10_000
MOST_TOKENS = 10_000
_KNOWN_SECONDS = 3600
# How many unproved tokens a source over its limit may have at OPEN at once.
SLOW_LANE = 2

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
    # One client can have a whole /48, so it could change its network freely.
    return str(IPv6Network((int(address), 48), strict=False))


class FailedTokens:
    """A bucket for each source. A failure takes one out, and it refills evenly."""

    def __init__(self, per_minute: int, clock: Clock) -> None:
        self._size = per_minute
        self._clock = clock
        # What is left and when, the source that failed longest ago first.
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._buckets)

    def over(self, source: str, at_once: int = 0) -> bool:
        """`at_once` tokens are still at OPEN, and count as failed until it answers.

        Else a source could send many more while OPEN is slow.
        """
        # Rounded, or a full second of refilling could fall just short of 1.
        return round(self._left(source) - at_once, 6) < 1

    def spend(self, source: str) -> None:
        self._buckets[source] = (max(self._left(source) - 1, 0), self._clock())
        self._buckets.move_to_end(source)
        if len(self._buckets) > MOST_SOURCES:
            self._buckets.popitem(last=False)

    def _left(self, source: str) -> float:
        left, since = self._buckets.get(source, (self._size, 0))
        refilled = (self._clock() - since) * self._size / 60
        return min(self._size, left + refilled)


class UnprovedTokens:
    """Places for the exchanges of tokens that are not known. Nobody waits for one.

    All of them together get only some of the server's slots, so that junk from
    many addresses leaves room for the players who are signed in. One source gets
    at most half of the places, so that it leaves room for the other sources.
    """

    def __init__(self, most: int, failed: FailedTokens) -> None:
        self._free = most
        self._most_of_one = max(1, most // 2)
        self._failed = failed
        self._at_once: Counter[str] = Counter()

    def __len__(self) -> int:
        return len(self._at_once)

    @contextmanager
    def place(self, source: str) -> Iterator[bool]:
        """Hold a place inside the block, or give False when there is none."""
        mine = self._at_once[source]
        slow = mine >= SLOW_LANE and self._failed.over(source, mine)
        if self._free < 1 or mine >= self._most_of_one or slow:
            yield False
            return
        self._free -= 1
        self._at_once[source] += 1
        try:
            yield True
        finally:
            self._free += 1
            self._at_once[source] -= 1
            if not self._at_once[source]:
                del self._at_once[source]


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
