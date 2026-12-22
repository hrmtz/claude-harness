#!/bin/bash
# M7 check (host): the harness-check build and the tiny bench build write
# nothing outside their OUT_DIR. Both run with an empty HOME and an empty
# TMPDIR, which must stay empty.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
home=$(mktemp -d)
tmp=$(mktemp -d)
out=$(mktemp -d)
trap 'rm -rf "$home" "$tmp" "$out"' EXIT
check() {  # what
    left=$(find "$home" "$tmp" -mindepth 1 | head -5)
    if [ -n "$left" ]; then
        printf 'FAIL %s wrote outside OUT_DIR:\n%s\n' "$1" "$left"
        exit 1
    fi
    echo "ok   $1 writes only under OUT_DIR"
}
REAL_HOME=$HOME HOME=$home TMPDIR=$tmp HC_GOARCH=arm64 BUILD_ONLY=1 "$here/run_gates.sh" "$out/o"
test -x "$out/o/bin/harness-check" || { echo "FAIL no binary"; exit 1; }
check "harness-check build"
REAL_HOME=$HOME HOME=$home TMPDIR=$tmp "$here/../bench/build_tiny.sh" "$out/bench" >/dev/null
for t in linux-amd64 linux-arm64 darwin-arm64; do
    test -s "$out/bench/tiny-go-$t" && test -s "$out/bench/tiny-rust-$t" || { echo "FAIL no tiny $t"; exit 1; }
done
check "tiny bench build"
