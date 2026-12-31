"""The MCP server and the one log line each tool call writes."""

import asyncio
import time
from collections.abc import Iterable
from typing import Any

from mcp import MCPError
from mcp.server.caching import CacheHint
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from mcp.types import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    CallToolResult,
    InputRequiredResult,
)
from pydantic import ValidationError

from open_mcp import VERSION
from open_mcp.api import ApiError
from open_mcp.logs import ToolOutcome, log_event, note_api_error, tool_outcome

# The tools are the same for everyone, and public in this repository.
_ONE_HOUR = CacheHint(ttl_ms=3_600_000, scope="public")


class OpenServer(MCPServer):
    """Tells the log line which API error ended a tool, if one did.

    A tool can catch an API error and then fail for another reason, so only the
    error that leaves the tool counts.
    """

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[Any, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as error:
            cause = error.__cause__
            note_api_error(cause.code if isinstance(cause, ApiError) else None)
            raise


def build_server(tools: Iterable[Tool]) -> MCPServer:
    """A server with these tools, always in the same order."""
    ordered = sorted(tools, key=lambda tool: tool.name)
    names = [tool.name for tool in ordered]
    for name in names:
        if names.count(name) > 1:
            raise ValueError(f"Two tools have the name {name}.")
    for tool in ordered:
        # A function that is not async runs in a thread, which nothing can stop,
        # so a request that times out could never give its slot back.
        if not tool.is_async:
            raise ValueError(f"The tool {tool.name} must be an async function.")
    return OpenServer(
        "open-mcp",
        title="OPEN",
        version=VERSION,
        tools=ordered,
        # The SDK would set up logging of its own.
        log_level=None,
        subscriptions=False,
        cache_hints={"tools/list": _ONE_HOUR, "server/discover": _ONE_HOUR},
    )


class ToolLogMiddleware:
    """Writes one line for each tool call: its name, result, and duration."""

    def __init__(self, server: MCPServer) -> None:
        self._server = server

    async def __call__(
        self, ctx: ServerRequestContext[Any, Any], call_next: CallNext
    ) -> HandlerResult:
        # A call without an id is a notification, and the SDK runs no tool for it.
        if ctx.method != "tools/call" or ctx.request_id is None:
            return await call_next(ctx)
        name = await self._registered_name((ctx.params or {}).get("name"))
        outcome = ToolOutcome()
        token = tool_outcome.set(outcome)
        start = time.perf_counter()
        # What an exception that is not listed below becomes.
        result = str(INTERNAL_ERROR)
        try:
            answer = await call_next(ctx)
            result = _result(answer, outcome)
            return answer
        except MCPError as error:
            result = str(error.error.code)
            raise
        except ValidationError:
            result = str(INVALID_PARAMS)
            raise
        except asyncio.CancelledError:
            result = "cancelled"
            raise
        finally:
            tool_outcome.reset(token)
            log_event(
                "tool_call",
                tool=name,
                result=result,
                duration_ms=round((time.perf_counter() - start) * 1000),
            )

    async def _registered_name(self, name: object) -> str:
        """The tool's name, or `unknown`: any other name is the caller's text."""
        for tool in await self._server.list_tools():
            if tool.name == name:
                return tool.name
        return "unknown"


def _result(answer: HandlerResult, outcome: ToolOutcome) -> str:
    if isinstance(answer, dict) and answer.get("isError"):
        return outcome.api_error or "tool_error"
    return "ok"
