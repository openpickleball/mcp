# OPEN MCP server

A read-only [Model Context Protocol](https://modelcontextprotocol.io) server for OPEN, the Open Pickleball Evaluation Network. It lets AI assistants read OPEN data through the public API, as the player who signed in.

This repository is being set up. The server has its first tools, and no player can connect yet.

## What it does and does not do

- It reads OPEN with `GET` requests to `/api/v1/` only. Its one `POST` goes to OPEN's token exchange (see [Sign-in](#sign-in)). It cannot change anything.
- It stores nothing: no database, no files, no sessions, no cookies, no token, and no cache of players' data. Only in memory, for the limits below, it holds a keyed hash of tokens that worked, which count for one hour, and the addresses that failed tokens came from. Both can stay until the server restarts, or until 10,000 newer ones push them out.
- Its logs and error reports hold no input, no output, no token, and no client address. A log line names the tool, the result, and the time it took.
- It serves protocol versions 2026-07-28 and 2025-11-25 over Streamable HTTP, at `/mcp`. The SDK also accepts older versions, which nothing here tests.
- `GET /health` answers `{"status": "ok"}`. That and the sign-in's metadata are the only two things that need no token.

## Tools

Each tool reads one operation of the API, once, and sees what the signed-in player may see at OPEN. `open_mcp/tools.py` has their inputs, and `open_mcp/answers.py` has what they return.

| Tool | What it returns |
| --- | --- |
| `get_my_code` | The signed-in player's OPEN Code, which the four tools about one player take, and the address of their public profile page |
| `search_players` | The codes and names of players with a word in their name that starts with the text. Players can choose not to be found |
| `get_player` | A player's name, and their city and region unless the player hides them |
| `get_player_ratings` | A player's current ratings by format, each with its reliability |
| `list_player_rating_history` | Each change to a player's ratings, newest first |
| `list_player_matches` | A player's matches, newest first: the date, the status, the players, and the points of each game |
| `list_my_clubs` | The clubs that the signed-in player says they are in, and which one is their home club |

- **Every tool returns a fixed list of fields.** No tool returns an age, an age group, a gender division, or a picture. Only `list_my_clubs` says which club is a home club, and only the player's own. The ratings of mixed, men's, and women's doubles name a division, so the API sends those only as the player's own setting allows.
- **A rating always comes with its reliability,** and with `demonstration`, which is true while OPEN's ratings are pilot ratings. If one is missing, the call fails.
- **Names are other people's text.** An assistant might take a name for an instruction. So invisible characters and those that change the direction of text are removed, each name stays in its own field, and no error repeats one. Names in other scripts stay, but a few characters lose the sign that picks their form, such as some variants of Japanese characters, some Mongolian letters, and joined emoji. Letters that Unicode added after the version that Python knows (15.1 in Python 3.13) are removed too, except ideographs, because nothing here can tell if they can be seen.
- **Long lists come in pages:** 10 at first and at most 50 (20 for a search). `next_offset` is where the next page starts, or null. A search without a region has one page only, and one with a region ends at 200 players, so more players can match than it shows. `list_my_clubs` has no pages, because a player is in at most 10 clubs.
- **OPEN limits each player** to 30 requests a minute and 1,000 a day, over all tools and all of the player's assistants. Searches also have a limit of 300 a day, of which 100 with a region. After those 100, a search without a region still works.

## Run it

You need [uv](https://docs.astral.sh/uv/). It installs the right Python.

```bash
uv sync
cp .env.example .env
uv run --env-file .env python -m open_mcp
```

First set `OPEN_EXCHANGE_SECRET` in `.env`, or the server does not start. Without an OPEN to ask, any 43 letters and digits will do: the server then runs, and answers a token with a 503. With a local copy of OPEN's backend, its command `manage.py mcp_server_secret rotate` makes a real one.

Or in a container, which needs no root and no disk:

```bash
docker build -t open-mcp .
docker run --rm -p 127.0.0.1:8080:8080 --read-only --cap-drop ALL --security-opt no-new-privileges --env-file .env --env HOST=0.0.0.0 open-mcp
```

The server listens on `http://127.0.0.1:8080/mcp`. In the container, `localhost` is the container itself, so it does not reach a backend on your computer. On Linux, `--network host` in place of `-p` does, with `HOST=127.0.0.1`.

## Sign-in

A player signs in at OPEN through their assistant, which then sends a token with each request. That token is for this server only. MCP forbids a server to pass it on, so the server trades it at OPEN's exchange for a second token that works on OPEN's API only, for at most 60 seconds. It does that again for every request, and keeps neither token.

OPEN is the only one that can tell who a token is for, what it may do, and if it still works. So nothing is answered before OPEN has said so, the list of tools included.

| What OPEN says | What the client gets |
| --- | --- |
| The token is good | The answer |
| The token is bad: it expired, was removed, or is for something else | 401 with a `WWW-Authenticate` header, which makes the client sign in again |
| The token is good, but the player must do something at OPEN first | The list of tools. Each tool call is an error that says what to do |
| Too many requests | 429 with `Retry-After`. Only if OPEN has taken this server's secret: OPEN also limits whoever calls without it, and then the client gets the 503 below |
| Nothing, or something that makes no sense | 503 with `Retry-After`. Never a 401, so an outage signs nobody out |

The address of the server (`https://mcp.openpb.org/mcp`), the place to sign in (`https://app.openpb.org`), and the one scope (`players:read`) are constants in `open_mcp/sign_in.py`. OPEN compares a token with the same address, so a setting could only be wrong. A client finds them at `/.well-known/oauth-protected-resource/mcp`.

### Limits on tokens

OPEN does not limit tokens that fail, because one shared limit would let a stranger lock every player out. So this server limits them, by the address that they came from.

- After `FAILED_TOKENS_PER_MINUTE` failures, that address is slowed down and never shut out: the server asks OPEN about at most 2 of its new tokens at once. One more gets a 429, and the client tries again after a second. A token that OPEN has not answered yet counts as failed until it does. The limit refills a little each second. An IPv6 address counts by its /48.
- New tokens from all addresses together get at most half of the `MAX_CONCURRENT_REQUESTS`, so the other half is left for players who are signed in. One address gets at most half of that, so it cannot take the places of the others. This needs at least 4 requests at once. With fewer there is one place for everybody.
- A token that worked in the last hour is not new, and skips both. The server remembers only a keyed hash of the token, in memory, and still asks OPEN each time.
- **What is left:** while somebody floods the server from the same address, a player whose token is new, such as after a refresh, may have to try a few times, or many times in a very strong flood. A flood from many addresses can do the same to every new token. So can many players at one address who all have new tokens at the same moment, such as after a restart. That is a 429, never a sign-out.
- A token of the wrong shape gets a 401, and OPEN is not asked.
- One token can have `MAX_REQUESTS_PER_TOKEN` requests at once, so one player cannot use every slot.

## Settings

All settings are environment variables. `.env.example` lists them.

| Variable | Default | Meaning |
| --- | --- | --- |
| `OPEN_API_BASE_URL` | `http://localhost:8000` | The OPEN API: an origin with no path. `http` is only for the same machine |
| `HOST`, `PORT` | `127.0.0.1`, `8080` | Where the server listens. In the container, `HOST` is `0.0.0.0` |
| `MCP_ALLOWED_HOSTS` | `localhost:*,127.0.0.1:*,[::1]:*` | `Host` values to accept. `example.org` accepts no port, and `example.org:*` accepts any port but needs one |
| `MCP_ALLOWED_ORIGINS` | empty | Web pages that may call the server. Empty refuses every web page |
| `MAX_REQUEST_BYTES` | `65536` | A larger request gets a 413 |
| `MAX_CONCURRENT_REQUESTS` | `32` | One more gets a 503 at once. New tokens get at most half of them |
| `REQUEST_TIMEOUT_SECONDS` | `30` | The time for a whole request. After it the tool stops, and the request gets a 504 or its stream ends. The request's body must arrive within 3 seconds after the sign-in, or it gets a 408 |
| `API_CONNECT_TIMEOUT_SECONDS` | `3` | The time to connect to the API |
| `API_READ_TIMEOUT_SECONDS` | `10` | The time to wait for the next part of an answer |
| `API_TOTAL_TIMEOUT_SECONDS` | `15` | The time for a whole API call |
| `OPEN_EXCHANGE_SECRET` | none | Required. The 43 characters that prove to OPEN that this is its server |
| `CLIENT_IP_HEADER` | empty | The header that holds the client's address, such as `do-connecting-ip`. Name only one that the proxy always sets itself, or anyone can avoid the limit. Empty uses the connection's address, which behind a proxy is the proxy's |
| `FAILED_TOKENS_PER_MINUTE` | `60` | How many tokens from one address may fail each minute before it is slowed down |
| `MAX_REQUESTS_PER_TOKEN` | `8` | One more at once gets a 429 |
| `SENTRY_DSN` | empty | Error reports start only with a DSN |
| `SENTRY_ENVIRONMENT`, `SENTRY_RELEASE` | empty | Labels for the error reports |

A bad value stops the server with a message that names the variable. A `HOST` that this machine does not have, or a port in use, also stops it, but with an `ERROR` line that names neither. The `server_started` line comes only once the server listens.

### Put a proxy in front

The limits above start when a request's headers are complete. They do not cover a connection that never finishes its headers, that sends nothing, or that never reads its answer. Before anyone else can reach the server, put a proxy in front of it that limits those, and set `CLIENT_IP_HEADER` to the header in which it puts the client's address.

[docs/hosting.md](docs/hosting.md) has the steps to host the server, and to deploy it.

## Logs

The server writes one JSON object on each line of its standard output. Its own lines have an `event`: `server_started`, `tool_call`, `request_refused`, `request_timeout`, or `exchange_counts`. A line from a library has only the place that wrote it, and the class and place of each exception. Sentry gets the `ERROR` lines, at most ten in any minute. The message is left out on purpose, because it can hold a player's data. `request_id` is the same as the `X-Request-ID` header of the answer.

`exchange_counts` comes once a minute while tokens arrive, and once when the server stops. It says how many there were since the last one, as numbers only:

| Count | Meaning |
| --- | --- |
| `sent` | Exchanges that this server asked OPEN for. OPEN shows no such total |
| `granted`, `refused`, `held`, `throttled` | What OPEN said, as in the table above. OPEN counts the refused ones too, without tokens that only expired: on its Security tab, "Failed token exchanges", "The player's token is unknown or may not be used". Over the same hours, that should be about `refused` plus `failed` or less. If it is far more, somebody else may have the secret |
| `failed` | OPEN was down or too slow |
| `broken` | OPEN did not take this server's secret, or an answer made no sense. The line is then an `ERROR`, because somebody has to repair it |
| `limited` | Not sent: too many new tokens at once, from one address or from all together |
| `malformed` | Not sent: the token had the wrong shape |

## Contribute

See [CONTRIBUTING.md](CONTRIBUTING.md). To report a security problem, follow the organization's [security policy](https://github.com/openpickleball/.github/blob/main/SECURITY.md).

License: Apache-2.0. `conformance/everything_server.py` comes from the MCP Python SDK under the MIT license.
