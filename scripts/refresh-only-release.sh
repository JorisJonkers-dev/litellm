#!/bin/sh
# Exit 0 when every commit subject on stdin is an hourly model refresh, so the release PR that
# carries them may merge itself; exit 1 when any other change is in it, or when there is none.
# A release that holds anything else waits for the owner.
set -eu
seen=0
while IFS= read -r subject; do
  [ -z "$subject" ] && continue
  case "$subject" in
    "fix(models): refresh the generated model deployments" | "fix(models): refresh the generated model deployments (#"*")") seen=1 ;;
    *) exit 1 ;;
  esac
done
[ "$seen" = 1 ]
