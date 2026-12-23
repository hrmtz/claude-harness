#!/bin/bash
# Host side (yoichi): cross-build harness-check for the VM's architecture and
# run the gate stages inside a fresh disposable container.
#   run_gates.sh OUT_DIR [stage...]   stages: gen diff capture measure gotest summary selftest
#   (default: all; exits non-zero when the gate fails). BUILD_ONLY=1 stops after
#   the build; HC_GOARCH skips asking docker for the VM architecture.
# Mounts: the repo and hippocampus-mcp read-only, OUT_DIR read-write. The
# container has its own HOME (/work/home); nothing on the host is written
# except OUT_DIR.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
proto=$(cd "$here/.." && pwd)
repo=$(cd "$proto/../.." && pwd)
hippo=${HIPPO_REPO:-$HOME/projects/hippocampus-mcp}
out=$(mkdir -p "$1" && cd "$1" && pwd)
shift
arch=${HC_GOARCH:-$(docker info --format '{{.Architecture}}')}
case $arch in aarch64|arm64) goarch=arm64 ;; x86_64|amd64) goarch=amd64 ;; *) echo "arch $arch" >&2; exit 1 ;; esac
mkdir -p "$out/bin" "$out/go/cache" "$out/go/path" "$out/go/tmp" "$out/go/home"
# The build writes only under OUT_DIR: its own Go cache, module cache and temp dir.
(cd "$proto" && env HOME="$out/go/home" GOCACHE="$out/go/cache" GOPATH="$out/go/path" GOMODCACHE="$out/go/path/pkg/mod" \
    GOTMPDIR="$out/go/tmp" GOENV=off GOFLAGS=-modcacherw \
    CGO_ENABLED=0 GOOS=linux GOARCH=$goarch go build -trimpath -ldflags='-s -w' \
    -o "$out/bin/harness-check" ./cmd/harness-check)
[ -z "${BUILD_ONLY:-}" ] || exit 0
# The shell baseline is the dev commit this branch is based on: the guard files
# must be exactly that commit's (the branch adds prototypes/ only).
base=$(git -C "$repo" merge-base HEAD origin/dev)
git -C "$repo" diff --quiet "$base" -- plugins/ \
    || { echo "plugins/ differs from origin/dev merge-base $base" >&2; exit 1; }
printf 'head %s\ndev_base %s\n' "$(git -C "$repo" rev-parse HEAD)" "$base" >"$out/baseline.txt"
docker run --rm --privileged --cpus 4 --memory 6g \
    -v "$repo:/repo:ro" -v "$hippo:/hippo:ro" -v "$out:/out" \
    hook-runner-7a bash /repo/prototypes/hook_runner/harness/in_container.sh "$@"
