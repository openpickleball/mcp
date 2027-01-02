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
from open_mcp.api import ApiError, acting_with
from open_mcp.exchange import Granted, Held
from open_mcp.logs import ToolOutcome, log_event, note_api_error, tool_outcome
from open_mcp.sign_in import OUTCOME

# The tools are the same for everyone. Private all the same, because a shared
# cache would also answer someone who has no token.
_ONE_HOUR = CacheHint(ttl_ms=3_600_000, scope="private")


class OpenServer(MCPServer):
    """Runs a tool with the API token of its request, and no other.

    It also tells the log line which API error ended a tool, if one did. A tool
    can catch an API error and then fail for another reason, so only the error
    that leaves the tool counts.
    """

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[Any, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        outcome = _sign_in_of(context)
        if isinstance(outcome, Held):
            note_api_error("held")
            raise ApiError("held", outcome.text)
        try:
            with acting_with(outcome.api_token):
                return await super().call_tool(name, arguments, context)
        except ToolError as error:
            cause = error.__cause__
            note_api_error(cause.code if isinstance(cause, ApiError) else None)
            raise


def _sign_in_of(context: Context[Any, Any] | None) -> Granted | Held:
    """What OPEN said about the request's token. Without that, nothing runs."""
    request = context.request_context.request if context is not None else None
    scope = getattr(request, "scope", None) or {}
    outcome = scope.get(OUTCOME)
    if not isinstance(outcome, Granted | Held):
        raise RuntimeError("This call did not pass the sign-in.")
    return outcome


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
