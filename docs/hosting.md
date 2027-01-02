# Host the server

OPEN hosts this server at `https://mcp.openpb.org/mcp`, in one small container on DigitalOcean App Platform, for $5.00 a month. It has its own DigitalOcean team, so nothing that deploys it can reach OPEN's production.

Nothing here is set up yet. A maintainer does it once, by hand, in the order below.

**No player can connect until OPEN approves an assistant** for this server, which a moderator does in the backend. That must wait until every step here has passed. So a step that fails locks nobody out. If you cannot repair it, see [Cut it off](#cut-it-off).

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

1. In the new team, make a custom token with `app:create` and `app:read`, and the shortest end date there is. If DigitalOcean adds read scopes that these two need, keep them. It is only for this step.
2. Copy the app's description to a file that only you can read: `install -m 600 .do/app.yaml ~/open-mcp-app.yaml`. In the copy, set the digest from step 1, and add a `value` to `OPEN_EXCHANGE_SECRET` and to `SENTRY_DSN`. Leave `SENTRY_DSN` out if there is no Sentry project yet.
3. Give the token to this terminal. Run this line alone. It waits and shows nothing: paste the token, and press Enter. So the token does not reach the shell's history:

```bash
read -rs DIGITALOCEAN_ACCESS_TOKEN
```

Then list the team's apps. `--context default` matters: when another saved login of `doctl` is selected, `doctl` uses that one and ignores this token.

```bash
export DIGITALOCEAN_ACCESS_TOKEN
doctl apps list --context default --format ID,Spec.Name
```

4. **The list must be empty.** If it shows any app, the token is for the wrong team: stop. Else create the app:

```bash
doctl apps create --context default --spec ~/open-mcp-app.yaml --wait --format ID,DefaultIngress
```

5. If that fails, list the apps again. With no app in the list, correct the file and create it again. With `open-mcp` in the list, the app exists: look at its deployment in App Platform. If it still runs, wait. If it failed, read its log and repair it there. Do not create a second one. If you give up, still do the next step, and delete the token in the team's settings.
6. When the app is live, delete the file:

```bash
rm ~/open-mcp-app.yaml; unset DIGITALOCEAN_ACCESS_TOKEN
```

App Platform encrypts both values.

Check all of these:

- The app is live with one container of the size `apps-s-1vcpu-0.5gb`, and both values show as encrypted.
- `https://<the app's own address>/health` answers `{"status":"ok"}`.
- The file is gone, and **the token is deleted** in the team's settings. It could create apps that cost money.

### 5. Point the domain at it

At the DNS host of `openpb.org`, add a `CNAME` record from `mcp` to the app's own address. Make it a plain record ("DNS only" at Cloudflare). **Never turn on the DNS host's own proxy for it.** With that proxy, every player seems to come from the proxy's address, and the limit on failed tokens counts them all as one.

Check. `dig +short mcp.openpb.org` shows the app's own address, which ends in `ondigitalocean.app`. Of the next two, the first answers `{"status":"ok"}`. The second answers 401, with a `www-authenticate` line that names the metadata:

```bash
curl https://mcp.openpb.org/health
curl --include --request POST https://mcp.openpb.org/mcp
```

### 6. Check the client's address

The limit on failed tokens counts by the header `do-connecting-ip`. Two things must be true: App Platform replaces one that a client sends, and it puts the client's real address there. Each half below checks one of them. Both use made-up tokens only.

**This can set off the backend's alert "The MCP server's exchange fails far more often than usual".** Tell the other maintainers first.

**First half: a forged address does not count.** This sends 400 tokens, each with another forged address:

```bash
seq 400 | xargs -P 15 -I{} sh -c 'curl --silent --output /dev/null --write-out "%{http_code}\n" --request POST --header "Authorization: Bearer $(printf %030d {})" --header "do-connecting-ip: 2001:db8:{}::1" https://mcp.openpb.org/mcp' | sort | uniq -c
```

Check: every answer is a 401 or a 429, and **some are 429**. How many depends on how fast OPEN answers: in tests it was from about 40 to more than 300. If all 400 are 401, the forged address counts and the limit does not work. Stop: no assistant may be approved until this is repaired.

**Second half: two networks are counted apart.** The first half also passes when the header is missing and the whole world shares one limit. So use two computers on two networks, such as one at home and one on a phone's connection.

1. On the first computer, run the command above again, with `seq 2000` in place of `seq 400`. It takes about a minute.
2. Fifteen seconds later, while it still runs, run the command on the second computer, with `seq 50` and `-P 5`.

Check: on the second computer **all 50 answers are 401**, and the first computer has some 429 at the end. If the second computer has any 429, both share one limit. Stop here too, and look at which header App Platform sets. In tests, a second computer that shared the limit got from about 10 to nearly 50 answers of 429, and one that did not got none, also when OPEN was slow.

Any other answer, such as a 503, says nothing about this. Look at the server's log, wait two minutes so that the limit is full again, and do the half again.

### 7. Make the token that deploys

In the new team, make a custom token with only `app:read` and `app:update`. If DigitalOcean adds read scopes that these two need, keep them. Give it an end date, and write that date in a calendar. It can never create or delete an app.

Check: it sees this one app, and no other. Run this line alone. It waits and shows nothing: paste the token, and press Enter.

```bash
read -rs DIGITALOCEAN_ACCESS_TOKEN
```

Then, with `--context default` as in step 4:

```bash
export DIGITALOCEAN_ACCESS_TOKEN
doctl apps list --context default --format ID,Spec.Name; unset DIGITALOCEAN_ACCESS_TOKEN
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
3. A reviewer looks at the commit, which the run's name and its summary show, and approves.
4. The job `deploy` changes the digest in the live app, waits, and checks the health, the 401, and the metadata. If the app's spec names that digest already, it deploys the same image again.

It changes only the digest. It refuses an app with a second container, a larger one, or anything else in it, and a token that sees another app. To change something else, such as a setting, a maintainer changes it in App Platform by hand, and `.do/app.yaml` in the same way in a pull request.

**A deploy that waits for approval holds up the next one.** If you need another one now, such as to go back, reject the one that waits first.

If the new container does not become healthy, App Platform keeps the old one, and the run fails. The app's spec still names the bad image, though, so the next change of any kind would start it again. **Go back at once, before you change anything else**, a setting or the secret included.

**Go back.** Run Deploy with the commit that worked before. Its image is still there.

## Change the secret

**Did the secret leak? Cut it off first:** run `python manage.py mcp_server_secret revoke` in a console of the backend in production. `rotate` alone lets the old secret work for one more hour. After `revoke` nobody can use the server until it has a new secret from the steps below. The backend's runbook says what else to do.

1. In a console of the backend in production, run `python manage.py mcp_server_secret rotate`.
2. **Within one hour**, put the new secret, and not the old one again, in the app's `OPEN_EXCHANGE_SECRET`, as an encrypted value. App Platform then starts a new container. After that hour the old secret stops.
3. Do not run `rotate` again in that hour.

Check, in this order:

1. App Platform shows the new deployment as live, and the server's log has a `server_started` line from **after** the change. Wait two more minutes, so that the old container is gone. Until then it can answer the next check, and it passes only because the old secret works for the rest of the hour.
2. A made-up token gets a **401**, because OPEN took the secret and refused the token. A 503 most often means that OPEN did not take the secret, or that it is down. After a 429, wait a minute and try again:

```bash
curl --include --request POST --header "Authorization: Bearer $(printf %030d 0)" https://mcp.openpb.org/mcp
```

3. Wait two minutes. The newest `exchange_counts` line in the log is from after that request, and its level is not `ERROR`.

A wrong secret signs nobody out. Every token that the server sends to OPEN gets a 503. While tokens arrive, each minute has an `exchange_counts` line with the level `ERROR` and `broken` above 0. Sentry gets it only if `SENTRY_DSN` is set.

## Cut it off

- **Everything, at once:** run `python manage.py mcp_server_secret revoke` in a console of the backend in production. No request reads a player's data after that. The backend's runbook has the rest.
- **One assistant:** suspend it in the backend's admin.
- **The token that deploys:** delete it in the DigitalOcean team. The server keeps running.

## Does it fit?

The container has 512 MiB and one shared processor. Measured on 2027-01-02 with `loadtest/run.py`, which runs the real image with `--memory 512m --cpus 1`, and a made-up OPEN that answers with pages as large as they get. Every name in them is as long as OPEN allows, in characters that take the most bytes:

| Load | Requests | At once | A second | Memory at most |
| --- | --- | --- | --- | --- |
| Players who are new to the server | 12,000 | 32 | 592 | 71 MiB |
| Tokens that fail, each from its own address | 12,000 | 32 | 1,206 | 72 MiB |
| Calls of every tool, in turn | 3,500 | 32 | 225 | 81 MiB |
| Calls with the largest page: 50 doubles matches of five games, 627 kB from OPEN | 3,000 | 32 | 88 | 97 MiB |
| Every tool, the list of tools, and tokens that fail, mixed, and more at once than the 32 slots | 3,000 | 100 | 278 | 97 MiB |

The memory is the highest since the start, cached files included. So the server fits, with about 415 MiB to spare. It never ran out of memory or restarted, and every request that got a slot was answered, with no tool error. Requests that found no free slot got a 503, new tokens beyond half of the slots got a 429, and both tried again. The rates are only a guide: this machine has a faster processor than the container, and it was busy with other work. Earlier the same day, the first two were more than half as high again.

Measure again after a change that can need more, such as a tool with larger pages:

```bash
docker build -t open-mcp:load . && uv run python -m loadtest.run
```
