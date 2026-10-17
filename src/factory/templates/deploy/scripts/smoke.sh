#!/bin/sh
# Calls the environment's health and smoke endpoints (env/<env>.yaml: url, smoke: [paths]).
set -eu
ENV="$1"
URL=$(sed -n 's/^url: *//p' "env/$ENV.yaml")
for path in /healthz $(sed -n 's/^smoke: *//p' "env/$ENV.yaml" | tr -d '[],"'); do
  ok=0
  for i in 1 2 3 4 5 6 7 8 9 10; do
    if curl -fsS "$URL$path" >/dev/null; then ok=1; break; fi
    sleep 3
  done
  [ "$ok" = 1 ] || { echo "smoke check failed: $URL$path" >&2; exit 1; }
done
