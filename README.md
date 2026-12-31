# OPEN MCP server

A read-only [Model Context Protocol](https://modelcontextprotocol.io) server for OPEN, the Open Pickleball Evaluation Network. It will let AI assistants read OPEN data through the public API.

This repository is being set up. The server runs, but it has no tools yet, and there is no release.

## What it does and does not do

- It sends only `GET` requests, only to `/api/v1/` of the OPEN API. It cannot change anything.
- It keeps nothing: no database, no files, no sessions, no cookies, and no cache of players' data.
- Its logs and error reports hold no input, no output, no token, and no client address. A log line names the tool, the result, and the time it took.
- It serves protocol versions 2026-07-28 and 2025-11-25 over Streamable HTTP, at `/mcp`. The SDK also accepts older versions, which nothing here tests. `GET /health` answers `{"status": "ok"}`.

## Run it

You need [uv](https://docs.astral.sh/uv/). It installs the right Python.

```bash
uv sync
uv run python -m open_mcp
```

Or in a container, which needs no root and no disk:

```bash
docker build -t open-mcp .
docker run --rm -p 127.0.0.1:8080:8080 --read-only --cap-drop ALL --security-opt no-new-privileges open-mcp
```

The server listens on `http://127.0.0.1:8080/mcp`.

## Settings

All settings are environment variables. `.env.example` lists them.

| Variable | Default | Meaning |
| --- | --- | --- |
| `OPEN_API_BASE_URL` | `http://localhost:8000` | The OPEN API: an origin with no path. `http` is only for the same machine |
| `HOST`, `PORT` | `127.0.0.1`, `8080` | Where the server listens. In the container, `HOST` is `0.0.0.0` |
| `MCP_ALLOWED_HOSTS` | `localhost:*,127.0.0.1:*,[::1]:*` | `Host` values to accept. `example.org` accepts no port, and `example.org:*` accepts any port but needs one |
| `MCP_ALLOWED_ORIGINS` | empty | Web pages that may call the server. Empty refuses every web page |
| `MAX_REQUEST_BYTES` | `65536` | A larger request gets a 413 |
| `MAX_CONCURRENT_REQUESTS` | `32` | One more gets a 503 at once |
| `REQUEST_TIMEOUT_SECONDS` | `30` | The time for a whole request. After it the tool stops, and the request gets a 504 or its stream ends |
| `API_CONNECT_TIMEOUT_SECONDS` | `3` | The time to connect to the API |
| `API_READ_TIMEOUT_SECONDS` | `10` | The time to wait for the next part of an answer |
| `API_TOTAL_TIMEOUT_SECONDS` | `15` | The time for a whole API call |
| `SENTRY_DSN` | empty | Error reports start only with a DSN |
| `SENTRY_ENVIRONMENT`, `SENTRY_RELEASE` | empty | Labels for the error reports |

A bad value stops the server with a message that names the variable. A `HOST` that this machine does not have, or a port in use, also stops it, but with an `ERROR` line that names neither. The `server_started` line comes only once the server listens.

### Put a proxy in front

The limits above start when a request's headers are complete. They do not cover a connection that never finishes its headers, that sends nothing, or that never reads its answer. Before anyone else can reach the server, put a proxy in front of it that limits those.

## Logs

The server writes one JSON object on each line of its standard output. Its own lines have an `event`: `server_started`, `tool_call`, `request_refused`, or `request_timeout`. A line from a library has only the place that wrote it, and the class and place of each exception. Sentry gets the `ERROR` lines, at most ten in any minute. The message is left out on purpose, because it can hold a player's data. `request_id` is the same as the `X-Request-ID` header of the answer.

## Contribute

See [CONTRIBUTING.md](CONTRIBUTING.md). To report a security problem, follow the organization's [security policy](https://github.com/openpickleball/.github/blob/main/SECURITY.md).

License: Apache-2.0. `conformance/everything_server.py` comes from the MCP Python SDK under the MIT license.
