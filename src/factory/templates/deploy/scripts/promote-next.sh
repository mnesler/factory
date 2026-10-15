#!/bin/sh
# After a successful deploy and smoke check: dev opens the staging PR (auto-merged when STAGING_AUTO_MERGE is
# true); staging opens the prod PR, which always needs a human approval (branch protection).
set -eu
case "$1" in
  main) AUTO_MERGE="${STAGING_AUTO_MERGE:-false}" sh scripts/promote.sh main staging ;;
  staging) AUTO_MERGE=false sh scripts/promote.sh staging prod ;;
  *) echo "nothing to promote from $1" ;;
esac
