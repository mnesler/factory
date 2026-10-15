#!/bin/sh
# Maps an environment branch to its environment name.
case "$1" in
  main) echo dev ;;
  staging) echo staging ;;
  prod) echo prod ;;
  *) echo "unknown branch $1" >&2; exit 1 ;;
esac
