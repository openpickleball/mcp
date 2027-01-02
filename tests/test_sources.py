"""Who sent a token, and how failed ones slow their source down."""

import pytest

from open_mcp import sources
from open_mcp.sources import UNKNOWN, FailedTokens, KnownTokens, UnprovedTokens, source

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
    assert found("2001:db8:1:1::1") == found("2001:DB8:1:ffff::2")
    assert found("2001:db8:1:1::1") != found("2001:db8:2:1::1")
    assert found("fe80::1%planted") == found("fe80::1")


# Failed tokens


def test_a_source_goes_over_its_limit(clock: Clock) -> None:
    failed = FailedTokens(3, clock)
    for _ in range(3):
        assert not failed.over("a")
        failed.spend("a")
    assert failed.over("a")
    assert not failed.over("b")


def test_the_limit_refills_evenly(clock: Clock) -> None:
    failed = FailedTokens(3, clock)
    for _ in range(3):
        failed.spend("a")
    clock.now += 19.5
    assert failed.over("a")
    clock.now += 0.5
    assert not failed.over("a")
    failed.spend("a")
    assert failed.over("a")
    clock.now += 10_000
    for _ in range(3):
        assert not failed.over("a")
        failed.spend("a")
    assert failed.over("a")


def test_many_failures_are_no_debt(clock: Clock) -> None:
    failed = FailedTokens(60, clock)
    for _ in range(1000):
        failed.spend("a")
    clock.now += 1
    assert not failed.over("a")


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
    assert [failed.over(name) for name in "abcd"] == [True, False, True, True]
    assert len(failed) == 3


def test_asking_keeps_nothing(clock: Clock) -> None:
    failed = FailedTokens(1, clock)
    failed.over("a")
    assert len(failed) == 0


# Unproved tokens


def test_a_source_over_its_limit_has_two_places(clock: Clock) -> None:
    failed = FailedTokens(1, clock)
    unproved = UnprovedTokens(10, failed)
    failed.spend("a")
    with (
        unproved.place("a") as one,
        unproved.place("a") as two,
        unproved.place("a") as late,
        unproved.place("b") as other,
    ):
        assert (one, two, late, other) == (True, True, False, True)
    with unproved.place("a") as again:
        assert again
    assert len(unproved) == 0


def test_a_token_counts_as_failed_until_open_answers(clock: Clock) -> None:
    unproved = UnprovedTokens(10, FailedTokens(3, clock))
    with unproved.place("a"), unproved.place("a"), unproved.place("a") as third:
        assert third
        with unproved.place("a") as fourth:
            assert not fourth
    # None of them failed, so nothing was spent.
    with unproved.place("a"), unproved.place("a"), unproved.place("a") as third:
        assert third


def test_one_source_gets_half_of_the_places(clock: Clock) -> None:
    unproved = UnprovedTokens(6, FailedTokens(60, clock))
    with (
        unproved.place("a"),
        unproved.place("a"),
        unproved.place("a") as third,
        unproved.place("a") as fourth,
        unproved.place("b") as other,
    ):
        assert (third, fourth, other) == (True, False, True)


def test_all_sources_together_have_an_end(clock: Clock) -> None:
    unproved = UnprovedTokens(2, FailedTokens(60, clock))
    with unproved.place("a"), unproved.place("b"):
        with unproved.place("c") as third:
            assert not third
        # One that got no place gives none back.
        with unproved.place("c") as third:
            assert not third
    with unproved.place("c") as third:
        assert third


def test_a_place_comes_back_after_a_crash(clock: Clock) -> None:
    unproved = UnprovedTokens(1, FailedTokens(60, clock))
    with pytest.raises(RuntimeError), unproved.place("a"):
        raise RuntimeError
    with unproved.place("a") as found:
        assert found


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
