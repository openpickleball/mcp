"""OPEN limits a caller without the secret too, which says nothing about a player."""

import httpx2
import pytest

from open_mcp.exchange import Exchange, Outcome, Throttled, Unavailable
from tests.api_stub import RecordingTransport
from tests.test_exchange import SETTINGS, TOKEN, granted, refusal

pytestmark = pytest.mark.anyio

LIMITED = httpx2.Response(429, headers={"retry-after": "70000"})
NOT_OURS = refusal(401, "invalid_client")
BROKEN = Unavailable(broken=True)


async def trades(*answers: httpx2.Response) -> tuple[list[Outcome], int]:
    """What each exchange ends with, and how many were counted as broken."""
    async with Exchange(SETTINGS, RecordingTransport(*answers)) as opened:
        found = [await opened.trade(TOKEN) for _ in answers]
    return found, opened.counts.broken


async def test_a_limit_after_a_refused_secret_is_still_a_broken_secret() -> None:
    assert await trades(NOT_OURS, LIMITED, LIMITED) == ([BROKEN] * 3, 3)


async def test_a_limit_before_the_secret_ever_worked() -> None:
    assert await trades(LIMITED) == ([BROKEN], 1)


async def test_a_secret_that_worked_and_then_stopped() -> None:
    found, broken = await trades(granted(), LIMITED, NOT_OURS, LIMITED)
    assert found[1:] == [Throttled(70000), BROKEN, BROKEN]
    assert broken == 2


@pytest.mark.parametrize(
    "answer",
    [
        granted(),
        refusal(403, "mfa_required"),
        refusal(400, "invalid_subject_token"),
    ],
)
async def test_an_answer_about_a_token_shows_that_the_secret_works(
    answer: httpx2.Response,
) -> None:
    found, _ = await trades(NOT_OURS, answer, LIMITED)
    assert found[2] == Throttled(70000)


@pytest.mark.parametrize(
    "answer", [httpx2.Response(500), refusal(400, "malformed_request")]
)
async def test_an_answer_that_shows_nothing_changes_nothing(
    answer: httpx2.Response,
) -> None:
    found, _ = await trades(granted(), answer, LIMITED, NOT_OURS, answer, LIMITED)
    assert found[2] == Throttled(70000)
    assert found[5] == BROKEN
