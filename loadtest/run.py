"""Does the server fit in its container? Not part of CI.

    docker build -t open-mcp:load .
    uv run python -m loadtest.run

It runs the image with the memory and the processor of the smallest container at
the host, a made-up OPEN, and made-up clients. Everything is on this machine's
loopback, which needs Docker on Linux. It fails if the server ran out of memory,
restarted, or gave an answer that the phase does not expect.
"""

import asyncio
import json
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from itertools import count
from pathlib import Path
from typing import Any

import httpx2

from conformance.run import free_port
from open_mcp.tools import READS, Read

ROOT = Path(__file__).resolve().parent.parent
IMAGE, NAME = "open-mcp:load", "open-mcp-load"
MEMORY = "512m"
# More than the 10,000 sources and the 10,000 tokens that the server remembers.
MANY = 12_000

Call = Callable[[int], dict[str, Any]]

GIVEN = {"code": "P-7K3M-QX9H", "q": "mad", "region": "Example State"}


def largest_page(read: Read) -> dict[str, Any]:
    fields = read.inputs.model_json_schema()["properties"]
    found: dict[str, Any] = {k: v for k, v in GIVEN.items() if k in fields}
    if "limit" in fields:
        found["limit"] = fields["limit"]["maximum"]
    return found


TOOLS = [(read.tool, largest_page(read)) for read in READS]
LARGEST = [read.tool for read in READS].index("list_player_matches")


def request(
    token: str, method: str, number: int, version: str, tool: int = 0
) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if method == "tools/call":
        name, arguments = TOOLS[tool]
        params = {"name": name, "arguments": arguments}
    headers = {
        "accept": "application/json, text/event-stream",
        "authorization": f"Bearer {token}",
        "mcp-protocol-version": version,
        # A source of its own, from the range for documentation and tests.
        "do-connecting-ip": f"2001:db8:{number & 0xFFFF:x}::1",
    }
    if version == "2026-07-28":
        headers["mcp-method"] = method
        if params:
            headers["mcp-name"] = params["name"]
        params["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": version,
            "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {"name": "load", "version": "1"},
        }
    body = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
    return {"headers": headers, "json": body}


def version_of(number: int) -> str:
    return "2026-07-28" if number % 2 else "2025-11-25"


def players_list(number: int) -> dict[str, Any]:
    token = f"load-player-{number:08}"
    return request(token, "tools/list", number, "2026-07-28")


def junk(number: int) -> dict[str, Any]:
    return request(f"load-junk-{number:010}", "tools/list", number, "2026-07-28")


def players_call(number: int) -> dict[str, Any]:
    token = f"load-player-{number % 500:08}"
    tool = number % len(TOOLS)
    return request(token, "tools/call", number, version_of(number), tool)


def matches_call(number: int) -> dict[str, Any]:
    """The largest page that there is."""
    token = f"load-player-{number % 500:08}"
    return request(token, "tools/call", number, version_of(number), LARGEST)


def mixed(number: int) -> dict[str, Any]:
    return (players_call, players_call, players_list, junk)[number % 4](number)


async def phase(
    url: str, name: str, call: Call, at_once: int, total: int, expected: set[int | str]
) -> bool:
    numbers, statuses, times = count(), Counter[int | str](), list[float]()
    waits = 0
    limits = httpx2.Limits(max_connections=at_once, max_keepalive_connections=at_once)

    async def client(http: httpx2.AsyncClient) -> None:
        nonlocal waits
        while (number := next(numbers)) < total:
            while True:
                start = time.perf_counter()
                answer = await http.post("/mcp", **call(number))
                if answer.headers.get("retry-after") != "1":
                    break
                # No free slot, or no place for a new token: wait and try again.
                waits += 1
                await asyncio.sleep(0.1)
            times.append(time.perf_counter() - start)
            failed = '"isError":true' in answer.text
            statuses["tool error" if failed else answer.status_code] += 1

    start = time.perf_counter()
    async with httpx2.AsyncClient(
        base_url=url, trust_env=False, timeout=60, limits=limits
    ) as http:
        await asyncio.gather(*(client(http) for _ in range(at_once)))
    seconds = time.perf_counter() - start
    slow = sorted(times)[int(len(times) * 0.95)]
    print(
        f"{name}: {total} requests, {at_once} at once, {total / seconds:.0f} a second, "
        f"95% under {slow * 1000:.0f} ms, answers {dict(statuses)}, "
        f"{waits} times no free place, "
        f"memory {used('memory.peak')} MiB at most, {used('anon')} MiB now",
        flush=True,
    )
    return set(statuses) <= expected


def docker(*arguments: str) -> str:
    done = subprocess.run(  # noqa: S603 - fixed commands
        ["docker", *arguments],  # noqa: S607 - whichever docker the developer uses
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def used(what: str) -> int:
    """MiB that the container uses. The peak also counts cached files."""
    if what == "anon":
        stat = docker("exec", NAME, "cat", "/sys/fs/cgroup/memory.stat")
        value = dict(line.split() for line in stat.splitlines())["anon"]
    else:
        value = docker("exec", NAME, "cat", f"/sys/fs/cgroup/{what}")
    return round(int(value) / 2**20)


async def every_phase(url: str) -> bool:
    results = [
        await phase(url, "Warm up", players_list, 8, 200, {200}),
        await phase(url, "New players", players_list, 32, MANY, {200}),
        await phase(url, "Junk tokens", junk, 32, MANY, {401}),
        await phase(url, "Every tool", players_call, 32, 3500, {200}),
        await phase(url, "Largest page", matches_call, 32, 3000, {200}),
        await phase(url, "Too many", mixed, 100, 3000, {200, 401}),
    ]
    return all(results)


async def wait_until_ready(url: str) -> None:
    async with httpx2.AsyncClient(base_url=url, trust_env=False) as http:
        for _ in range(300):
            try:
                if (await http.get("/health")).status_code == 200:
                    return
            except httpx2.TransportError:
                pass
            await asyncio.sleep(0.1)
    sys.exit("The server did not start.")


def start_server(port: int, open_port: int) -> None:
    settings = {
        "HOST": "127.0.0.1",
        "PORT": str(port),
        "OPEN_API_BASE_URL": f"http://127.0.0.1:{open_port}",
        "OPEN_EXCHANGE_SECRET": "0" * 43,
        "CLIENT_IP_HEADER": "do-connecting-ip",
    }
    docker(
        *("run", "--detach", "--name", NAME, "--network", "host"),
        *("--memory", MEMORY, "--memory-swap", MEMORY, "--cpus", "1"),
        *("--read-only", "--cap-drop", "ALL"),
        *("--security-opt", "no-new-privileges"),
        *(part for each in settings.items() for part in ("--env", "=".join(each))),
        IMAGE,
    )


def main() -> None:
    port, open_port = free_port(), free_port()
    stub = subprocess.Popen(  # noqa: S603 - a fixed command
        [sys.executable, "-m", "loadtest.stub", str(open_port)],
        cwd=ROOT,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        start_server(port, open_port)
        asyncio.run(wait_until_ready(url))
        good = asyncio.run(every_phase(url))
        [state] = json.loads(docker("inspect", NAME))
        killed = state["State"]["OOMKilled"] or not state["State"]["Running"]
    finally:
        docker("rm", "--force", NAME)
        stub.terminate()
        stub.wait(timeout=10)
    print(f"Out of memory: {'yes' if killed else 'no'}")
    sys.exit(0 if good and not killed else 1)


if __name__ == "__main__":
    main()
