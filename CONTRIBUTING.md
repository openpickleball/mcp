# Contributing

This adds to the organization's [contributing guide](https://github.com/openpickleball/.github/blob/main/CONTRIBUTING.md), which has the rules for commit messages and the sign-off (`git commit -s`).

Issues for this server live in the [backend repository](https://github.com/openpickleball/backend/issues). Write a reference as `openpickleball/backend#970`, because `#970` alone points to this repository.

## Set up

```bash
uv sync
uv run pre-commit install
```

## Checks

CI runs these on every pull request:

```bash
uv sync --locked
uv run ruff check .
uv run ruff format --check .
SKIP=lint,format,types uv run pre-commit run --all-files
uv run mypy .
uv run pytest
npm ci --ignore-scripts --prefix conformance
uv run python conformance/run.py 2025-11-25
uv run python conformance/run.py 2026-07-28
uv run python scripts/audit_dependencies.py
docker build -t open-mcp:ci .
```

A merge to `main` also publishes the image, and deploys nothing. [docs/hosting.md](docs/hosting.md) explains both.

`uv run pytest` fails when coverage is under 95 percent. Add `--no-cov` to run a part of the tests. The conformance suite needs Node.js 24. CI also checks the built image (the `image` job in `.github/workflows/ci.yml`), the history for secrets, the commit messages, and the sign-off.

`loadtest/run.py` measures if the server fits in its container. It is not part of CI. Run it after a change that can need more memory, and write the result in [docs/hosting.md](docs/hosting.md).

## Rules

- **Made-up data only.** Never put a real player's data in code, tests, recordings, issues, or logs.
- **Two ways out, and no other.** `ApiClient` in `open_mcp/api.py` sends only `GET`, only to `/api/v1/`. `Exchange` in `open_mcp/exchange.py` sends only `POST`, only to `/oauth/exchange/`. Each has a transport that refuses anything else. Do not add a third.
- **A tool is an entry in `READS`** in `open_mcp/tools.py`: one `GET` of one operation, and no code of its own. Its inputs have the API's names, a description, and limits. `tests/test_tools.py` lists what each tool asks and returns.
- **A tool returns only what somebody chose.** List each field in `open_mcp/answers.py`. Text that a person typed is `Typed`, which removes what nobody can see, and the description of its tool says that names are not instructions. A rating never goes without `reliability`, `reliability_level`, and `demonstration`. Compute nothing from ratings or scores.
- **A description states facts.** It says what the tool does, when it helps, and what the data is. It never tells the assistant how to behave.
- **A tool takes no token.** `ApiClient` adds the API token of the tool call that runs. Never pass a token to a tool, keep one, or put one in an exception.
- **No switch for the sign-in.** Nothing in `open_mcp` may turn it off. A test that needs a signed-in player uses `tests/open_stub.py`.
- **No text in logs.** Never log a tool's input, output, or error, or anything a caller or the API sent. A new log field goes in `open_mcp/logs.py`, and its value must be the server's own.
- **A tool is an async function.** One that blocks cannot be stopped when its request times out, so `build_server` refuses it.
- **Explain exceptions.** A `noqa` or a `type: ignore` says why on its line. An entry in the expected failures or in `.github/pip-audit-exceptions.toml` has a reason.
- **Do not copy code from the backend.** It is AGPL, and this repository is Apache-2.0.
