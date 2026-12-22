#!/bin/bash
# M7 check (host): the harness-check build writes nothing outside OUT_DIR.
# Runs run_gates.sh's build step with an empty HOME and requires it to stay empty.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
home=$(mktemp -d)
out=$(mktemp -d)
trap 'rm -rf "$home" "$out"' EXIT
HOME=$home HC_GOARCH=arm64 BUILD_ONLY=1 "$here/run_gates.sh" "$out/o"
test -x "$out/o/bin/harness-check" || { echo "FAIL no binary"; exit 1; }
left=$(find "$home" -mindepth 1 | head -5)
if [ -n "$left" ]; then
    printf 'FAIL build wrote outside OUT_DIR:\n%s\n' "$left"
    exit 1
fi
echo "ok   build writes only under OUT_DIR"
