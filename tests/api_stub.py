"""Recorded, made-up API answers, and a transport that records each request."""

import json
from pathlib import Path

import httpx2

RECORDINGS = Path(__file__).resolve().parent / "recordings"


def recorded(name: str) -> httpx2.Response:
    """The answer in `recordings/<name>.json`."""
    answer = json.loads((RECORDINGS / f"{name}.json").read_text())
    return httpx2.Response(
        answer["status"],
        headers=answer["headers"],
        content=json.dumps(answer["body"]).encode(),
    )


class RecordingTransport(httpx2.AsyncBaseTransport):
    """Gives the answers in order, the last one again, and keeps the requests."""

    def __init__(self, *answers: httpx2.Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx2.Request] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer
