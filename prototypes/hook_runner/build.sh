#!/bin/bash
# Build in a new directory. Only the preparation step needs module access.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd -P)
mkdir "$1"
out=$(cd "$1" && pwd -P)
mkdir "$out/home" "$out/cache" "$out/path" "$out/tmp" "$out/src"
cp -R "$here"/{cmd,guard,go.mod,go.sum,gen_catalog.sh} "$out/src/"
cd "$out/src"
export HOME="$out/home" TMPDIR="$out/tmp" GOCACHE="$out/cache" GOPATH="$out/path"
export GOMODCACHE="$out/path/pkg/mod" GOTMPDIR="$TMPDIR" GOENV=off GOWORK=off
export CGO_ENABLED=0 GOTOOLCHAIN=local GOOS=linux GOFLAGS=-modcacherw
go mod vendor
go mod verify
for arch in arm64 amd64; do
    GOARCH="$arch" GOFLAGS=-mod=vendor go build -trimpath -buildvcs=false -ldflags='-s -w' \
        -o "$out/harness-check-$arch" ./cmd/harness-check
done
# Lane YD runs this one natively on Darwin arm64.
GOOS=darwin GOARCH=arm64 GOFLAGS=-mod=vendor go build -trimpath -buildvcs=false -ldflags='-s -w' \
    -o "$out/harness-check-darwin-arm64" ./cmd/harness-check
(cd "$out" && shasum -a 256 harness-check-*)
