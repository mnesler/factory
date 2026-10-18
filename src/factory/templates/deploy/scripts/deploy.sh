#!/bin/sh
# Deploys image.digest to the environment named in $1, by target (env/<env>.yaml: target: cloudrun|docker).
set -eu
ENV="$1"
APP=$(sed -n 's/^app: *//p' "env/$ENV.yaml")
TARGET=$(sed -n 's/^target: *//p' "env/$ENV.yaml")
IMAGE=$(cat image.digest)   # registry/app:<git sha>@sha256:<digest>: pinned by digest, tagged with the SHA
SHA=$(printf '%s' "$IMAGE" | sed -n 's/.*:\([0-9a-f]\{7,40\}\)@sha256:.*/\1/p')
case "$TARGET" in
  cloudrun)
    PROJECT=$(sed -n 's/^project: *//p' "env/$ENV.yaml")
    REGION=$(sed -n 's/^region: *//p' "env/$ENV.yaml")
    echo "$GOOGLE_CREDENTIALS" > /tmp/creds.json
    gcloud auth activate-service-account --key-file /tmp/creds.json
    sed -e "s|__IMAGE__|$IMAGE|g" -e "s|__SERVICE__|$APP-$ENV|g" -e "s|__GIT_SHA__|$SHA|g" service.yaml > /tmp/service.yaml
    python3 scripts/app_env.py "$ENV" cloudrun /tmp/service.yaml
    # Cloud Run sends no traffic to a revision that fails its startup probe.
    gcloud run services replace /tmp/service.yaml --project "$PROJECT" --region "$REGION"
    ;;
  docker)
    python3 scripts/app_env.py "$ENV" compose /tmp/app-env.json
    IMAGE="$IMAGE" GIT_SHA="$SHA" SERVICE="$APP-$ENV" \
      docker compose -p "$APP-$ENV" -f compose.yaml -f /tmp/app-env.json up -d --wait
    ;;
  *) echo "unknown target $TARGET" >&2; exit 1 ;;
esac
