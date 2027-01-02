# Host the server

OPEN hosts this server at `https://mcp.openpb.org/mcp`, in one small container on DigitalOcean App Platform, for $5.00 a month. The app is `open-mcp`, in the project OPEN-MCP.

**The project is in the same DigitalOcean team as OPEN's production** (the owner's decision of 2027-01-02, backend ADR 0159). DigitalOcean describes no way to limit a token to one app, so a token that can deploy this server could also change production. That is why:

- **This repository has no DigitalOcean token** in its settings on GitHub, and no workflow deploys. A test checks the workflows. Never add one.
- **A maintainer deploys by hand,** with their own login, and a script that changes only this app. See [Deploy](#deploy).
- **The server itself holds no DigitalOcean token.** Somebody who takes over the container gets no way to production from it.

Steps 1 to 4 below were done on 2027-01-02. Step 5 needs a backend release with the token exchange (openpickleball/backend#945), and step 6 needs step 5.

**No player can connect until OPEN approves an assistant** for this server, which a moderator does in the backend. That must wait until every step here has passed. So a step that fails locks nobody out. If you cannot repair it, see [Cut it off](#cut-it-off).

## What a merge does

| Step | What runs | Who |
| --- | --- | --- |
| A pull request | The checks in `ci.yml`. They build the image and test it | Anyone |
| A merge to `main` | The same checks. Then `publish` pushes the image that passed to `ghcr.io/openpickleball/mcp:<commit>`, and signs where it came from | GitHub |
| A deploy | `scripts/deploy.sh`, for one commit that you name | A maintainer, by hand |

**A merge deploys nothing.** `publish` does not run on a pull request, so never make it a required check.

## Set it up

Do these in order. Each has a check. Do not go on until it passes.

### 1. Make the image public

The first merge publishes the image as private. On the package's page (organization, Packages, `mcp`, Package settings), change its visibility to public. It holds only what is in this repository.

Check, with a commit on `main`. It prints the digest, which step 3 needs:

```bash
docker logout ghcr.io; docker buildx imagetools inspect ghcr.io/openpickleball/mcp:<commit>
```

### 2. Make the project

In OPEN's DigitalOcean team, make the project `OPEN-MCP`. A project only groups things: it keeps nobody out.

Check: it is in the list, with its id, which step 3 needs. `<login>` is the name of your saved login of `doctl` for that team (`doctl auth list`):

```bash
doctl projects list --context <login> --format ID,Name
```

### 3. Make the app

The app starts with a made-up secret, so the real one is never in a file. With it nobody can sign in.

1. Copy the app's description: `cp .do/app.yaml ~/open-mcp-app.yaml`. In the copy, set the digest from step 1, give `OPEN_EXCHANGE_SECRET` a `value` of 43 zeros in quotes, and leave `SENTRY_DSN` out.
2. See what it costs. This makes nothing. It must say 5.00 a month:

```bash
doctl apps propose --context <login> --spec ~/open-mcp-app.yaml
```

3. Make the app. **The $5.00 a month starts here:**

```bash
doctl apps create --context <login> --project-id <project> --spec ~/open-mcp-app.yaml --wait --format ID,DefaultIngress
```

4. If that fails, look for `open-mcp` with `doctl apps list --context <login>` before you try again. If it is there, repair that one in App Platform. Do not make a second one.

Check:

- The app is live with one container of the size `apps-s-1vcpu-0.5gb`, and the secret shows as encrypted.
- `https://<the app's own address>/health` answers `{"status":"ok"}`.
- OPEN's other apps are as they were.

### 4. Point the domain at it

At the DNS host of `openpb.org`, add a `CNAME` record from `mcp` to the app's own address. Make it a plain record ("DNS only" at Cloudflare). **Never turn on the DNS host's own proxy for it.** With that proxy, every player seems to come from the proxy's address, and the limit on failed tokens counts them all as one.

Check. `dig +short mcp.openpb.org` shows the app's own address, which ends in `ondigitalocean.app`. Of the next two, the first answers `{"status":"ok"}`. The second answers 401, with a `www-authenticate` line that names the metadata:

```bash
curl https://mcp.openpb.org/health
curl --include --request POST https://mcp.openpb.org/mcp
```

### 5. Put in the secret

In a console of OPEN's backend in production:

```bash
python manage.py mcp_server_secret rotate
```

It shows the secret once. Put it straight into the app's settings in App Platform, as the value of `OPEN_EXCHANGE_SECRET`, encrypted. Never paste it into an issue, a chat, or a file. To get error reports, add `SENTRY_DSN` there in the same way.

Check: `python manage.py mcp_server_secret status` shows one current secret. Then do the three checks under [Change the secret](#change-the-secret).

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

Any other answer, such as a 504, says nothing about this. Look at the server's log, wait two minutes so that the limit is full again, and do the half again.

## Deploy

You need `doctl` with a saved login for OPEN's team, `gh`, `docker` with buildx, and `jq`. From a checkout of this repository, on the newest `main`:

```bash
scripts/deploy.sh <full SHA of a commit on main> <login>
```

It does this in order, and stops at the first thing that is wrong:

1. The commit is on `main`, and CI on `main` built and signed the image for it.
2. The login sees exactly one app `open-mcp`. The script changes that one and no other.
3. The live app is still the one small container. It refuses an app with a second container, a larger one, or anything else in it.
4. It changes only the digest, and waits. If the app's spec names that digest already, it deploys the same image again.
5. The app runs the new image, and the health, the 401, and the metadata are right.

To change something else, such as a setting, a maintainer changes it in App Platform by hand, and `.do/app.yaml` in the same way in a pull request.

**Look after the login.** It can change production too. Keep it on your own computer, never in GitHub, and delete it at DigitalOcean if it leaks.

If the new container does not become healthy, App Platform keeps the old one, and the script fails. The app's spec still names the bad image, though, so the next change of any kind would start it again. **Go back at once, before you change anything else**, a setting or the secret included.

**Go back.** Run the script with the commit that worked before. Its image is still there.

## Change the secret

**Did the secret leak? Cut it off first:** run `python manage.py mcp_server_secret revoke` in a console of the backend in production. `rotate` alone lets the old secret work for one more hour. After `revoke` nobody can use the server until it has a new secret from the steps below. The backend's runbook says what else to do.

1. In a console of the backend in production, run `python manage.py mcp_server_secret rotate`.
2. **Within one hour**, put the new secret, and not the old one again, in the app's `OPEN_EXCHANGE_SECRET`, as an encrypted value. App Platform then starts a new container. After that hour the old secret stops.
3. Do not run `rotate` again in that hour.

Check, in this order:

1. App Platform shows the new deployment as live, and the server's log has a `server_started` line from **after** the change. Wait two more minutes, so that the old container is gone. Until then it can answer the next check, and it passes only because the old secret works for the rest of the hour.
2. A made-up token gets a **401**, because OPEN took the secret and refused the token. A 504 most often means that OPEN did not take the secret, or that it is down. (The server answers 503, and App Platform puts a 504 and a page of its own in its place. The server's log has the 503.) After a 429, wait a minute and try again:

```bash
curl --include --request POST --header "Authorization: Bearer $(printf %030d 0)" https://mcp.openpb.org/mcp
```

3. Wait two minutes. The newest `exchange_counts` line in the log is from after that request, and its level is not `ERROR`.

A wrong secret signs nobody out. Every token that the server sends to OPEN gets a 503, which the client sees as a 504. While tokens arrive, each minute has an `exchange_counts` line with the level `ERROR` and `broken` above 0. Sentry gets it only if `SENTRY_DSN` is set.

## Cut it off

- **Everything, at once:** run `python manage.py mcp_server_secret revoke` in a console of the backend in production. No request reads a player's data after that. The backend's runbook has the rest.
- **One assistant:** suspend it in the backend's admin.
- **A login that deploys:** delete its token in the DigitalOcean team. The server keeps running.

## Does it fit?

The container has 512 MiB and one shared processor. Measured on 2027-01-02 with `loadtest/run.py`, which runs the real image with `--memory 512m --cpus 1`, a made-up OPEN, and a tool that returns 500 kB:

| Load | Requests | At once | A second | Memory at most |
| --- | --- | --- | --- | --- |
| Players who are new to the server | 12,000 | 32 | 1,324 | 69 MiB |
| Tokens that fail, each from its own address | 12,000 | 32 | 2,036 | 71 MiB |
| Tool calls with a large answer | 3,000 | 32 | 61 | 156 MiB |
| All of these mixed, and more at once than the 32 slots | 3,000 | 100 | 107 | 157 MiB |

The memory is the highest since the start, cached files included. Another run reached 176 MiB. So the server fits, with about 330 MiB to spare. It never ran out of memory or restarted, and every request that got a slot was answered. Requests that found no free slot got a 503, new tokens beyond half of the slots got a 429, and both tried again. The processor of this machine is faster than the container's, so the rates are only a guide.

The real tools can need more. Measure again when they are here:

```bash
docker build -t open-mcp:load . && uv run python -m loadtest.run
```
