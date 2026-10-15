#!/bin/sh
# Promotion is never a branch merge (spec Section 16.2): branch promote/<env>/<sha> from the TARGET branch,
# change only image.digest to the source branch's value, open or update a PR into the target.
# Usage: promote.sh SOURCE_BRANCH TARGET_BRANCH [REMOTE]
set -eu
SRC="$1"; DST="$2"; REMOTE="${3:-origin}"
git fetch -q "$REMOTE" "+refs/heads/$SRC:refs/remotes/$REMOTE/$SRC" "+refs/heads/$DST:refs/remotes/$REMOTE/$DST"
DIGEST=$(git show "refs/remotes/$REMOTE/$SRC:image.digest")
SHA=$(printf '%s' "$DIGEST" | sed -n 's/.*:\([0-9a-f]\{7,40\}\)@sha256:.*/\1/p')
ENV_NAME=$(sh scripts/env.sh "$DST" 2>/dev/null || echo "$DST")
BRANCH="promote/$ENV_NAME/${SHA:-$(printf '%s' "$DIGEST" | tail -c 12)}"
git checkout -q -B "$BRANCH" "refs/remotes/$REMOTE/$DST"
printf '%s\n' "$DIGEST" > image.digest   # the only change: a promotion PR's diff is exactly this line
git add image.digest
if git diff --cached --quiet; then
  echo "nothing to promote: $DST already runs $DIGEST"
  exit 0
fi
git -c user.name=deploy-bot -c user.email=deploy-bot@localhost commit -q -m "Promote ${SHA:-$DIGEST} to $ENV_NAME"
git push -q -f "$REMOTE" "$BRANCH"
if [ -n "${GITEA_URL:-}" ]; then
  API="$GITEA_URL/api/v1/repos/$DRONE_REPO"
  AUTH="Authorization: token $GITEA_TOKEN"
  PR=$(curl -fsS -H "$AUTH" "$API/pulls?state=open" | jq -r ".[] | select(.head.ref==\"$BRANCH\") | .number" | head -1)
  if [ -z "$PR" ]; then
    PR=$(curl -fsS -H "$AUTH" -H 'Content-Type: application/json' -X POST "$API/pulls" \
      -d "{\"head\":\"$BRANCH\",\"base\":\"$DST\",\"title\":\"Promote ${SHA:-image} to $ENV_NAME\",\"body\":\"image.digest only\"}" | jq -r .number)
  fi
  echo "promotion PR #$PR"
  if [ "${AUTO_MERGE:-false}" = "true" ]; then
    curl -fsS -H "$AUTH" -H 'Content-Type: application/json' -X POST "$API/pulls/$PR/merge" -d '{"Do":"merge"}'
  fi
fi
