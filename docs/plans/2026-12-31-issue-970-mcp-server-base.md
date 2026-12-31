# Plan: MCP server base: API client, logging, container, and CI (openpickleball/backend#970)

Risk tier: High. The code decides what reaches logs and Sentry, checks `Origin`, limits requests, and is the base that players' tokens will pass through (backend ADR 0159, sections 6 to 11).

Approval: this run is autonomous. The owner approved the scope through the issue and ADR 0159, and this plan stays within both.

Domain skills: test-driven-development: invoke. django, django-ninja-api, django-allauth, django-celery, python-fastapi, React, design, and chart skills: not applicable, this is a Starlette app the MCP SDK makes. claude-api: not applicable, no model is called. sentry:opentelemetry: not applicable, nothing is exported through OpenTelemetry.

## Acceptance criteria

1. The conformance suite passes for protocol versions 2026-07-28 and 2025-11-25, each expected failure is listed with a reason, and a test shows no session id is ever sent.
2. A test shows the API client cannot send any method but `GET`, and only to `/api/v1/` on the configured address.
3. A test shows a tool call and a tool error send no input, output, or token to Sentry or the logs.
4. A test shows a 429 gives one tool error with the wait, and no retry.
5. A test shows an `Origin` that is not allowed gets a 403.
6. 403, 404, 422, and 429 become plain tool errors (`isError`) that say what to do next. So do an outage, a timeout, and an unexpected answer.
7. The request size, the time of each API call, the time of each request, and the number of requests at once are capped.
8. The tool list comes in a fixed order, with `ttlMs` and `cacheScope`.
9. The server keeps nothing: no database, disk, session, cookie, or cache of players' data.
10. There is a health check, and a container that runs without root and with a read-only file system, from images pinned by digest, with locked and audited packages. Every action is pinned to a commit.
11. CI runs lint, types, tests against recorded made-up responses, the conformance suite, the image checks, the package audit, the secret scan, and the organization's sign-off and pull request checks.

## Facts measured before planning

With `mcp` 2.4.1 and `@modelcontextprotocol/conformance` 0.2.0, the SDK's own example server (`examples/servers/everything-server`, tag v2.4.1) was run with `stateless_http=True`:

- `--requirements 2026-07-28`: every scored scenario passes. The `tasks-*` failures are an extension and are not scored.
- `--requirements 2025-11-25`: four fail, `tools-call-sampling`, `tools-call-elicitation`, `elicitation-sep1034-defaults`, and `elicitation-sep1330-enums`. Each needs the server to send the client a request, which needs a session.
- With `json_response=True`, `tools-call-with-logging` and `tools-call-with-progress` fail too. So `json_response` stays off.

What the libraries do by default, read in their code:

- The SDK logs the text of a tool error at INFO, the name of an unknown tool (the caller's text), rejected `Host` and `Origin` values, and a traceback for a crash.
- `httpx2` logs each URL with its query at INFO, keeps cookies between requests, and reads proxy settings and `.netrc` from the environment.
- uvicorn's access log holds the path, the query, and the client's address.
- `logging` prints a record's message and arguments to stderr when a handler fails, unless `logging.raiseExceptions` is off.
- `sentry-sdk` 3 turns on an MCP and an `httpx2` integration by itself. The first records inputs and outputs unless `data_collection["mcp"]` turns both off.

## Files that change

Python 3.13, uv with `package = false`, the package at the root as `open_mcp/`, tests in `tests/`.

- `pyproject.toml`, `uv.lock`, `.python-version`. Runtime: `mcp>=2.4.1,<3`, `httpx2`, `starlette`, `uvicorn`, `sentry-sdk>=3.1,<4`. Dev: ruff, mypy (strict), pytest, pytest-cov, pre-commit, pip-audit, pyyaml, types-pyyaml. ruff rules and mypy settings follow the backend's `pyproject.toml`, without its Django parts. Coverage floor 95.
- `open_mcp/__init__.py`: `VERSION`. A test keeps it equal to `pyproject.toml`.
- `open_mcp/settings.py`: a frozen dataclass, `Settings.from_env(environ)`. An invalid value raises an error that names the variable and never its value. An address or a DSN is checked with the object that will use it, and a list with no items is refused.

| Variable | Default | Meaning |
| --- | --- | --- |
| `OPEN_API_BASE_URL` | `http://localhost:8000` | An origin only: no path, query, or user info. `https`, or `http` on a loopback host |
| `HOST`, `PORT` | `127.0.0.1`, `8080` | Where it listens. The image sets `HOST=0.0.0.0` |
| `MCP_ALLOWED_HOSTS` | `localhost:*,127.0.0.1:*,[::1]:*` | Comma separated `Host` values |
| `MCP_ALLOWED_ORIGINS` | empty | Comma separated `Origin` values. Empty refuses every web page |
| `MAX_REQUEST_BYTES` | 65536 | 413 above it |
| `MAX_CONCURRENT_REQUESTS` | 32 | 503 with `Retry-After` above it, never a queue |
| `REQUEST_TIMEOUT_SECONDS` | 30 | The whole request, a slow body or a slow reader of an event stream included. A 2026-07-28 answer goes to uvicorn whole, so its request ends without waiting for the client |
| `API_CONNECT_TIMEOUT_SECONDS`, `API_READ_TIMEOUT_SECONDS`, `API_TOTAL_TIMEOUT_SECONDS` | 3, 10, 15 | Each API call |
| `SENTRY_DSN`, `SENTRY_ENVIRONMENT`, `SENTRY_RELEASE` | empty | Sentry starts only with a DSN |

- `open_mcp/api.py`: `ApiClient`, whose only request method is `get(template, *, path, query)`.
  - `GetOnlyTransport` wraps the real transport and raises before anything is sent unless the method is `GET`, the origin is the configured one, and the path starts with `/api/v1/` with no dot segment. So a direct use of the inner client is refused too. It also refuses another `Host` header and the `target` option, which would replace the address in the URL.
  - A path value must match `[A-Za-z0-9_-]{1,64}`. Otherwise an assistant could turn one operation into another with a value such as `X/rating-history`, since Django decodes `%2F`. A bad value is a tool error that never repeats the value.
  - `follow_redirects=False`, `trust_env=False`, a cookie jar that accepts nothing, `User-Agent: OPEN-mcp`, no retry, and `asyncio.timeout` for the total time. No parameter takes a token: signing in is openpickleball/backend#251.
  - `ApiError(ToolError)` has a fixed `code` and fixed text: `forbidden` (403), `not_found` (404), `invalid_input` (400, 414, 422, 431, or a query that cannot be put in an address), `rate_limited` (429), `unavailable` (any other status, a redirect, a network error, or an answer that is not JSON), and `timeout`. 401 is `unavailable` until #251.
  - 422 names at most five fields from the body's `errors[].field`, each once and only when it matches `[A-Za-z0-9_.\[\]-]{1,64}`, and never the API's message or the value.
  - 429 reads `Retry-After` as seconds or an HTTP date, uses 60 when it is missing, malformed, or too large for a date, keeps it between 1 and 86400, and says to wait that long and not to call an OPEN tool before then.
- `open_mcp/logs.py`: a JSON formatter that allows only what it knows. This package's own records carry `event`, `tool`, `result`, `duration_ms`, and `request_id`. For any other record it writes the logger, the level, the place in the code that wrote it, the request id, the class name of an exception and of those linked to it, and their frames as file, line, and function: never the message or arguments. It sets `logging.raiseExceptions = False`, replaces the root handlers, and logs to stdout, from `WARNING` for libraries and `INFO` for this package. Warnings and uncaught exceptions go through it too, since Python prints them to stderr with their text. A `request_id` context variable holds a UUID4 the server makes, never the client's.
- `open_mcp/monitoring.py`: `init_sentry(settings, transport=None)`. No default or auto-enabled integration, except the one for `ERROR` log records. That covers uncaught exceptions, which `logs.py` writes as `ERROR` records. No tracing, logs, sessions, or breadcrumbs. `DATA_COLLECTION` turns every category off, `mcp` inputs and outputs by name. `before_send` builds a new event from an allowlist: exception classes, modules, and frames without variables or source lines, the logger, level, release, environment, and request id. It never copies a message or an exception's text. An event without an exception says which place in the code logged it. If it fails, nothing is sent. At most ten events are sent in any minute, and the logs keep every record.
- `open_mcp/server.py`: `build_server(tools)` makes the `MCPServer` with `log_level=None`, `subscriptions=False`, tools sorted by name, duplicate names refused, tools that are not async functions refused (one that blocks a thread cannot be stopped, so it would never give its slot back), and cache hints for `tools/list` and `server/discover` (one hour, `public`, since the list is the same for everyone and public in this repository). `ToolLogMiddleware` writes one line for each `tools/call`: a tool's name only if it is registered (else `unknown`), and the result (`ok`, the `ApiError` code, `tool_error`, `cancelled`, or the JSON-RPC code). A small `MCPServer` subclass notes the code of the `ApiError` that ended a tool, in a mutable object that a context variable holds, so an API error that the tool caught is not logged as its result. A call without an id writes no line, since the SDK runs nothing for it.
- `open_mcp/app.py`: `build_app(server, settings)`: `streamable_http_app` with `stateless_http=True`, the size limit, and `TransportSecuritySettings`. Around it, plain ASGI middleware sets the request id (and `X-Request-ID` on the answer), then caps requests at once and the time of each. `GET /health` answers `{"status": "ok"}` with `Cache-Control: no-store`, outside those caps, and calls nothing. A refused or timed out request logs one line with its status. A request cut off before its answer started gets a 504, and an event stream that had started ends. A 2025-11-25 stream starts before the tool runs, so there the client sees the stream end. `build_app` adds the logging middleware to any server it gets, so the conformance server runs through it too. Neither router redirects a path with a final slash, since that answer came before the `Host` and `Origin` checks. The request id is not reset, because uvicorn logs an escaped exception after the app ends. What uvicorn logs about a request that timed out here is dropped, since its `request_timeout` line tells it. The status and end of an answer count only once uvicorn has taken them, so a 504 that waits behind an unread answer is still sent.
- `open_mcp/__main__.py`: reads settings, starts logging, then Sentry, then uvicorn with `log_config=None`, `access_log=False`, `server_header=False`, `proxy_headers=False`, and a graceful shutdown limit of 5 seconds, so a hung request and the last reports fit in the 10 of `docker stop`. Its handlers for SIGINT and SIGTERM exit with 0, so the last reports are sent. It logs `server_started` once it listens. It serves no tools: they are openpickleball/backend#252.
- `tests/`: a test module for each module, `tests/recordings/*.json` (recorded answers in the shape of the backend's OpenAPI document, made-up data), and `tests/test_supply_chain.py` (actions pinned to a SHA with a version comment, top-level read-only permissions, every `uv sync` locked, images pinned by digest, one Python version everywhere).
- `conformance/`: `package.json` and `package-lock.json` pin the suite, `everything_server.py` is the SDK's example server at v2.4.1, unchanged, with `LICENSE` (MIT) and a note of its source, `serve.py` runs it through `build_app` with the default settings and `http://localhost:*` as an allowed origin (the suite's `dns-rebinding-protection` scenario needs a local `Origin` that is accepted), `run.py <version>` starts it on a free port, runs `--requirements <version>` with `--expected-failures`, and stops it, and `expected-failures.<version>.yml` list single checks with a reason each: the four above, and for 2025-11-25 one warning, because the suite skips its test of several streams without a session id. ruff and mypy skip `everything_server.py` only.
- `Dockerfile`, `.dockerignore`: two stages, both pinned by digest as in the backend, `uv sync --locked --no-dev`, user 10001, code owned by root, no `syntax` line (it loads an image without a digest), and no pip or ensurepip in the last stage.
- `scripts/audit_dependencies.py`, `.github/pip-audit-exceptions.toml`: the check the backend has, written smaller for this repository and not copied (the backend is AGPL): every locked package comes from PyPI, and pip-audit knows no vulnerability in any of them that is not an accepted exception with a reason and an expiry date.
- `.github/workflows/`: `ci.yml` (jobs `lint`, `types`, `test`, `conformance` for each version, `image`), `audit.yml` (also weekly), `secrets.yml` and `pull-request.yml` (the organization's shared workflows), and `dco.yml`. `.github/dependabot.yml` for uv, npm, actions, Docker, and pre-commit. `.github/CODEOWNERS`.
- `.pre-commit-config.yaml` (the large file and merge conflict hooks take the arguments that make them check every file), `.editorconfig`, `.gitignore`, `.env.example`, `README.md` (which also names what the limits do not cover, so a proxy must come first), `CONTRIBUTING.md`.

No file is copied from the backend: it is AGPL and this repository is Apache-2.0 (ADR 0159, section 10). Small configuration of the same shape is written new.

## Order of work

1. Project, settings, lint, types, and test setup.
2. The API client and its errors.
3. Logs and Sentry.
4. The server, the app and its limits, and the entry point.
5. The conformance suite, the image, the workflows, and the docs.

## Risks

- A library writes a caller's text somewhere new. The formatter and `before_send` therefore allow known fields only, instead of removing known bad ones.
- On the 2025-11-25 path the SDK runs the tool in another task. A request that times out must also stop its tool, and the request id must reach its log line. Test both on both versions.
- Middleware that buffers would break event streams. The middleware is plain ASGI and buffers nothing.
- A slow or stuck client must give its slot back, and so must a client that disconnects.
- The MCP middleware signature can change in a 2.x release. `uv.lock` pins the version, and the tests cover it.

Not done here: signing in, the token exchange, publishing the image (#251), the tools and cleaning names (#252), the OpenAPI check (#256), a limit for each player (it needs sign-in, #251), CORS, and rate limits by source (#251).

## Proof

| Criterion | Proof |
| --- | --- |
| 1 | `conformance/run.py` for both versions, and a test that reads the headers of every answer: `initialize`, discover, list, call, error, `GET`, and `DELETE` |
| 2 | Every other method through the inner client, another origin, another path, and hostile path values, with a transport that records what was sent |
| 3 | Planted strings in the input, output, error text, crash text, unknown tool name, headers, and query, on both versions, read back from stdout, stderr, and the real Sentry envelopes. Controls: an event does arrive, and Sentry's own defaults do leak the planted strings |
| 4 | A counting transport: one request, one `isError` result with the seconds |
| 5 | A foreign origin, `null`, and two `Origin` headers, for `POST` and `GET`, on both versions |
| 6 | Recorded answers, and a real socket that closes, hangs, and sends bytes slowly |
| 7 | An oversized body with and without `Content-Length`, a slow body, a hung tool, a full server that still answers `/health`, and a slot that comes back after each |
| 8 | Two servers built with tools in different order give the same bytes |
| 9 | `Set-Cookie` from one answer is not sent with the next call. The container runs read-only |
| 10 | The `image` job's commands |
| 11 | `tests/test_supply_chain.py` and the pull request's checks |

The live drive runs `python -m open_mcp` and the container, and calls a made-up tool against a made-up local API over real HTTP: a success, each error, a refused origin, an oversized body, and a timeout. It then reads the logs.

There is no "behave alike" or "phrase absent" test against the default branch, which holds only a license and a README.
