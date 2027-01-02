# Host the server

OPEN hosts this server at `https://mcp.openpb.org/mcp`, in one small container on DigitalOcean App Platform, for $5.00 a month. It has its own DigitalOcean team, so nothing that deploys it can reach OPEN's production.

Nothing here is set up yet. A maintainer does it once, by hand, in the order below.

## What a merge does

| Step | What runs | Who |
| --- | --- | --- |
| A pull request | The checks in `ci.yml`. They build the image and test it | Anyone |
| A merge to `main` | The same checks. Then `publish` pushes the image that passed to `ghcr.io/openpickleball/mcp:<commit>`, and signs where it came from | GitHub |
| A deploy | `deploy.yml`, for one commit that you name | A maintainer starts it, and a reviewer approves it |

**A merge deploys nothing.** `publish` does not run on a pull request, so never make it a required check.

## Set it up

Do these in order. Each has a check. Do not go on until it passes.

### 1. Make the image public

The first merge publishes the image as private. On the package's page (organization, Packages, `mcp`, Package settings), change its visibility to public. It holds only what is in this repository. Until then every deploy stops at its first job.

Check, with a commit on `main`. It prints the digest, which step 4 needs:

```bash
docker logout ghcr.io; docker buildx imagetools inspect ghcr.io/openpickleball/mcp:<commit>
```

### 2. Make the DigitalOcean team

Make a new team, only for this server. Turn on the rule that every member needs two-factor sign-in. Never add production or its tokens to this team.

Check: the team's Apps page is empty, and its settings show that two-factor is required.

### 3. Make the secret

In a console of OPEN's backend in production:

```bash
python manage.py mcp_server_secret rotate
```

It shows the secret once. Put it straight into step 4. Never paste it into an issue, a chat, or a file that stays.

Check: `python manage.py mcp_server_secret status` shows one current secret.

### 4. Make the app

Copy `.do/app.yaml` to a private file outside this repository. In the copy, set the digest from step 1, and add a `value` to `OPEN_EXCHANGE_SECRET` and to `SENTRY_DSN`. Leave `SENTRY_DSN` out if there is no Sentry project yet. Create the app in the new team from that file, then delete the file. App Platform encrypts both values.

Check: the app is live with one container of the size `apps-s-1vcpu-0.5gb`, and both values show as encrypted. `https://<the app's own address>/health` answers `{"status": "ok"}`.

### 5. Point the domain at it

At the DNS host of `openpb.org`, add a `CNAME` record from `mcp` to the app's own address.

Check. The first answers `{"status":"ok"}`. The second answers 401, with a `www-authenticate` line that names the metadata:

```bash
curl https://mcp.openpb.org/health
curl --include --request POST https://mcp.openpb.org/mcp
```

### 6. Check the client's address

The limit on failed tokens counts by the header `do-connecting-ip`. It works only if App Platform replaces one that a client sends. This sends 200 made-up tokens, each with another forged address:

```bash
for i in $(seq 200); do printf 'header = "Authorization: Bearer %030d"\nheader = "do-connecting-ip: 203.0.113.%d"\n' "$i" "$i" | curl --config - --silent --output /dev/null --write-out '%{http_code}\n' --request POST https://mcp.openpb.org/mcp & done | sort | uniq --count
```

Check: some answers are 401 and **many are 429**. If all are 401, the forged address counts and the limit does not work. Stop, and do not open the server to players.

### 7. Make the token that deploys

In the new team, make a custom token with only `app:read` and `app:update`. If DigitalOcean adds read scopes that these two need, keep them. Give it an end date, and write that date in a calendar. It can never create or delete an app.

Check: it sees this one app, and no other. Type a space before the command, or use a shell that keeps no history:

```bash
DIGITALOCEAN_ACCESS_TOKEN=<the token> doctl apps list --format ID,Spec.Name
```

### 8. Make the GitHub environment

In this repository's settings, make the environment `production`:

- Required reviewers: at least one maintainer, by name.
- "Allow administrators to bypass configured protection rules": off.
- Deployment branches: selected branches, and only `main`.
- An environment secret `DIGITALOCEAN_ACCESS_TOKEN`, with the token from step 7. Never a repository or an organization secret.
- An environment variable `DIGITALOCEAN_APP_ID`, with the app's id.

Check. It prints nothing when all is right:

```bash
e=repos/openpickleball/mcp/environments/production; gh api $e > /tmp/e.json && gh api $e/deployment-branch-policies > /tmp/p.json && python3 scripts/check_environment.py /tmp/e.json /tmp/p.json
```

Each deploy checks this again before it uses the environment.

### 9. Deploy once

Follow "Deploy" below with the newest commit on `main`.

Check: the run is green, and it waited for the reviewer.

## Deploy

1. Open Actions, Deploy, "Run workflow", on the branch `main`. Give the full SHA of the commit.
2. The job `check` makes sure that the commit is on `main`, that the environment waits for a person, and that CI on `main` built and signed the image for that commit.
3. A reviewer looks at the commit and approves.
4. The job `deploy` changes the digest in the live app, waits, and checks the health, the 401, and the metadata.

It changes only the digest. It refuses an app with a second container, a larger one, or anything else in it, and a token that sees another app. To change something else, such as a setting, a maintainer changes it in App Platform by hand, and `.do/app.yaml` in the same way in a pull request.

If the new container does not become healthy, App Platform keeps the old one, and the run fails.

**Go back.** Run Deploy with the commit that worked before. Its image is still there.

## Change the secret

1. In a console of the backend in production, run `python manage.py mcp_server_secret rotate`.
2. **Within one hour**, put the new secret in the app's `OPEN_EXCHANGE_SECRET`, as an encrypted value. App Platform then restarts the server. After that hour the old secret stops.
3. Do not run `rotate` again in that hour.

Check: the server's log has an `exchange_counts` line with `granted` above 0, and none with the level `ERROR`.

A wrong secret signs nobody out. Every request gets a 503, and `broken` in the counts goes to Sentry.

## Cut it off

- **Everything, at once:** run `python manage.py mcp_server_secret revoke` in a console of the backend in production. No request reads a player's data after that. The backend's runbook has the rest.
- **One assistant:** suspend it in the backend's admin.
- **The token that deploys:** delete it in the DigitalOcean team. The server keeps running.

## Does it fit?

The container has 512 MiB and one shared processor. Measured on 2027-01-02 with `loadtest/run.py`, which runs the real image with `--memory 512m --cpus 1`, a made-up OPEN, and a tool that returns 500 kB:

| Load | Requests | At once | A second | Memory at most |
| --- | --- | --- | --- | --- |
| Players who are new to the server | 12,000 | 32 | 850 | 69 MiB |
| Tokens that fail, each from its own address | 12,000 | 32 | 1,297 | 71 MiB |
| Tool calls with a large answer | 3,000 | 32 | 34 | 165 MiB |
| All of these mixed, and more at once than the 32 slots | 3,000 | 100 | 60 | 165 MiB |

The memory is the highest since the start, cached files included. Another run reached 174 MiB. So the server fits, with about 340 MiB to spare. It never ran out of memory or restarted, and every request that got a slot was answered. Requests that found no free slot got a 503 and tried again. The processor of this machine is faster than the container's, so the rates are only a guide.

The real tools can need more. Measure again when they are here:

```bash
docker build -t open-mcp:load . && uv run python -m loadtest.run
```
