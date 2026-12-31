#!/usr/bin/env bash
# Use local execution for contributions and when no BuildBuddy key is configured.
set -euo pipefail
startup=()
flags=(--lockfile_mode=error)
if [[ -n "${BUILDBUDDY_API_KEY:-}" ]]; then
  umask 077
  auth=$(mktemp)
  trap 'rm -f "$auth"' EXIT
  printf 'build:buildbuddy --%s_header=x-buildbuddy-api-key=%s\n' \
    remote "$BUILDBUDDY_API_KEY" bes "$BUILDBUDDY_API_KEY" > "$auth"
  unset BUILDBUDDY_API_KEY
  startup+=(--experimental_remote_repo_contents_cache --bazelrc="$auth")
  flags+=(--config=remote)
fi

bazel "${startup[@]}" build "${flags[@]}" //...
bazel "${startup[@]}" test "${flags[@]}" //...
