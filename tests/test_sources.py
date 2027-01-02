"""Who sent a token, and how many failed ones each source may send."""

import pytest

from open_mcp import sources
from open_mcp.sources import UNKNOWN, FailedTokens, KnownTokens, source

HEADER = "do-connecting-ip"


def scope(
    *values: str, peer: str | None = "192.0.2.1", **others: str
) -> dict[str, object]:
    found = [(HEADER.encode(), value.encode("latin-1")) for value in values]
    found += [(k.replace("_", "-").encode(), v.encode()) for k, v in others.items()]
    return {
        "type": "http",
        "headers": found,
        "client": (peer, 1234) if peer else None,
    }


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


# The source


def test_the_proxys_header_names_the_source() -> None:
    assert source(scope("203.0.113.7"), HEADER) == "203.0.113.7"
    assert source(scope(" 203.0.113.7 "), HEADER) == "203.0.113.7"


@pytest.mark.parametrize(
    "values",
    [
        (),
        ("",),
        ("planted",),
        ("203.0.113.7, 203.0.113.8",),
        ("203.0.113.7", "203.0.113.7"),
        ("203.0.113.7:80",),
        ("203.0.113.07",),
        ("203.0.113.0/24",),
        ("\xe9",),
    ],
)
def test_a_header_that_is_not_one_address_is_one_shared_source(
    values: tuple[str, ...],
) -> None:
    assert source(scope(*values), HEADER) == UNKNOWN


def test_no_other_header_is_ever_read() -> None:
    forged = {"x_forwarded_for": "203.0.113.9", "forwarded": "for=203.0.113.9"}
    assert source(scope("203.0.113.7", **forged), HEADER) == "203.0.113.7"
    assert source(scope(**forged), HEADER) == UNKNOWN
    assert source(scope("203.0.113.9", **forged), "") == "192.0.2.1"


def test_without_a_header_it_is_the_connection() -> None:
    assert source(scope(), "") == "192.0.2.1"
    assert source(scope(peer=None), "") == UNKNOWN


def test_an_address_has_one_source_however_it_is_written() -> None:
    def found(text: str) -> str:
        return source(scope(text), HEADER)

    assert found("::ffff:203.0.113.7") == "203.0.113.7"
    assert found("2001:db8:0:1::1") == found("2001:DB8:0:1:ffff::2")
    assert found("2001:db8:0:1::1") != found("2001:db8:0:2::1")
    assert found("fe80::1%planted") == found("fe80::1")


# Failed tokens


def test_a_source_over_its_limit_waits(clock: Clock) -> None:
    failed = FailedTokens(3, clock)
    for _ in range(3):
        assert failed.wait("a") == 0
        failed.spend("a")
    assert failed.wait("a") == 20
    assert failed.wait("b") == 0


def test_the_limit_refills_evenly(clock: Clock) -> None:
    failed = FailedTokens(3, clock)
    for _ in range(3):
        failed.spend("a")
    clock.now += 19.5
    assert failed.wait("a") == 1
    clock.now += 0.5
    assert failed.wait("a") == 0
    failed.spend("a")
    assert failed.wait("a") == 20
    clock.now += 10_000
    for _ in range(3):
        failed.spend("a")
    assert failed.wait("a") == 20


def test_failures_at_once_are_paid_back(clock: Clock) -> None:
    # Requests that run at once all pass before the first of them fails.
    failed = FailedTokens(60, clock)
    for _ in range(60 + 32):
        failed.spend("a")
    assert failed.wait("a") == 33


def test_the_debt_has_an_end(clock: Clock) -> None:
    failed = FailedTokens(60, clock)
    for _ in range(1000):
        failed.spend("a")
    assert failed.wait("a") == 61


def test_only_so_many_sources_are_kept(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sources, "MOST_SOURCES", 3)
    failed = FailedTokens(1, clock)
    for name in "abc":
        failed.spend(name)
    failed.spend("a")
    failed.spend("d")
    # b was the one that failed longest ago.
    assert [failed.wait(name) > 0 for name in "abcd"] == [True, False, True, True]
    assert len(failed) == 3


def test_asking_keeps_nothing(clock: Clock) -> None:
    failed = FailedTokens(1, clock)
    failed.wait("a")
    assert len(failed) == 0


# Known tokens


def test_a_token_is_known_for_an_hour(clock: Clock) -> None:
    known = KnownTokens(clock)
    assert "planted-token" not in known
    known.add("planted-token")
    assert "planted-token" in known
    assert "planted-token-2" not in known
    clock.now += 3599
    assert "planted-token" in known
    clock.now += 1
    assert "planted-token" not in known
    assert len(known) == 0


def test_a_token_that_works_again_is_known_for_longer(clock: Clock) -> None:
    known = KnownTokens(clock)
    known.add("planted-token")
    clock.now += 3000
    known.add("planted-token")
    clock.now += 3000
    assert "planted-token" in known


def test_a_forgotten_token(clock: Clock) -> None:
    known = KnownTokens(clock)
    known.add("planted-token")
    known.forget("planted-token")
    known.forget("planted-other")
    assert "planted-token" not in known


def test_only_so_many_tokens_are_kept(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sources, "MOST_TOKENS", 2)
    known = KnownTokens(clock)
    for token in ("one", "two", "one", "three"):
        known.add(token)
    assert ["one" in known, "two" in known, "three" in known] == [True, False, True]


def test_no_token_is_kept_or_can_be_recomputed(clock: Clock) -> None:
    first, second = KnownTokens(clock), KnownTokens(clock)
    assert first.digest("planted-token") == first.digest("planted-token")
    # Each server has its own random key.
    assert first.digest("planted-token") != second.digest("planted-token")
    first.add("planted-token")
    assert "planted-token" not in repr(vars(first))
