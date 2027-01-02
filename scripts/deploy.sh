#!/usr/bin/env bash
# Put one published image in the live app. Only a person runs it: docs/hosting.md.
#
#     scripts/deploy.sh <full SHA of a commit on main> <saved login of doctl>
#
# The login can change production too, because the app is in the same team. So it
# stays on the maintainer's computer, and this changes only the app open-mcp.
set -euo pipefail
cd "$(dirname "$0")/.."

APP=open-mcp
IMAGE=ghcr.io/openpickleball/mcp
REPOSITORY=openpickleball/mcp
SERVER=https://mcp.openpb.org

stop() {
  echo "$1" >&2
  exit 1
}

[ "$#" = 2 ] || stop "Give a commit and the name of a saved login of doctl."
commit=$1 context=$2
[[ "$commit" =~ ^[0-9a-f]{40}$ ]] || stop "Give the full SHA of a commit."
[ -n "$context" ] || stop "Give the name of a saved login of doctl."

git fetch --quiet origin main
git merge-base --is-ancestor "$commit" FETCH_HEAD || stop "The commit is not on main."

digest="$(docker buildx imagetools inspect "$IMAGE:$commit" \
  --format '{{json .Manifest}}' | jq --raw-output .digest)"
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || stop "The commit has no published image."
gh attestation verify "oci://$IMAGE@$digest" \
  --repo "$REPOSITORY" \
  --signer-workflow "$REPOSITORY/.github/workflows/ci.yml" \
  --source-ref refs/heads/main \
  --source-digest "$commit" \
  --deny-self-hosted-runners > /dev/null

app="$(doctl apps list --context "$context" --format ID,Spec.Name --no-header \
  | awk -v name="$APP" '$2 == name { print $1 }')"
[[ "$app" =~ ^[0-9a-f-]{36}$ ]] || stop "The login must see exactly one app $APP."

# The live spec holds the encrypted secrets, so it is never printed.
umask 077
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
doctl apps spec get "$app" --context "$context" --format json > "$work/live.json"
python3 scripts/deploy_spec.py "$digest" < "$work/live.json" > "$work/new.json"

echo "Deploying $IMAGE@$digest"
# An update that changes nothing starts no deployment, and doctl then fails while
# it waits for one.
if jq --exit-status --arg digest "$digest" \
  '.services[0].image.digest == $digest' "$work/live.json" > /dev/null; then
  doctl apps create-deployment "$app" --context "$context" --wait > /dev/null
else
  doctl apps update "$app" --context "$context" --spec "$work/new.json" --wait \
    > /dev/null
fi
active="$(doctl apps get "$app" --context "$context" --output json \
  | jq --raw-output '.[0].active_deployment.spec.services[0].image.digest')"
[ "$active" = "$digest" ] \
  || stop "The app does not run the new image. App Platform kept the old one."

metadata="$SERVER/.well-known/oauth-protected-resource/mcp"
curl --fail --silent --show-error --retry 10 --retry-delay 3 --retry-all-errors \
  --output /dev/null "$SERVER/health"
status="$(curl --silent --show-error --output /dev/null \
  --dump-header "$work/headers" --write-out '%{http_code}' \
  --request POST "$SERVER/mcp")"
[ "$status" = 401 ] || stop "A request with no token got $status and not a 401."
grep --ignore-case '^www-authenticate:' "$work/headers" \
  | grep --quiet --fixed-strings "resource_metadata=\"$metadata\"" \
  || stop "The 401 does not name the metadata."
curl --fail --silent --show-error "$metadata" \
  | jq --exit-status --arg resource "$SERVER/mcp" '.resource == $resource' > /dev/null \
  || stop "The metadata names another resource."
echo "Live: $SERVER/mcp runs $commit"
