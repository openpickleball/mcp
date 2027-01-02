# Conformance

`run.py` runs the [MCP conformance suite](https://github.com/modelcontextprotocol/conformance) against OPEN's app, once for each protocol version it serves:

```bash
npm ci --ignore-scripts --prefix conformance
uv run python conformance/run.py 2025-11-25
uv run python conformance/run.py 2026-07-28
```

The suite needs a server with tools of its own. `serve.py` puts the MCP SDK's example server behind OPEN's `build_app`, so the suite tests how OPEN answers requests: the sign-in, no sessions, the limits, and the `Host` and `Origin` checks. The suite cannot sign in, so `serve.py` adds a made-up token to each request and answers the exchange itself. The tests in `tests/` cover `build_server`.

## Expected failures

`expected-failures.<version>.yml` lists single checks, each with its reason in a comment above it. The suite fails on any other failure that it scores, and also when a listed check starts to pass.

The suite also runs scenarios that it does not score, such as `tasks-*`, an optional extension. Their checks can fail without failing the run.

## Files from the MCP Python SDK

`everything_server.py` is `examples/servers/everything-server/mcp_everything_server/server.py` from [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk) at tag `v2.4.1`, unchanged. Its license is MIT, in `LICENSE` in this folder. To update it, copy the file from the tag of the `mcp` version in `uv.lock` and change the sha256 here, which a test checks:

`919efeca0037453ce9cda1187783da49987a7a93500c2455c7309d3c68eadb89`
