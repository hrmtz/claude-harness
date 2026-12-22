#!/bin/bash
# Cross-build the tiny Go and Rust guards for linux/amd64, linux/arm64 and
# darwin/arm64 from one macOS host; print build time and stripped size.
# Every cache and temp file goes under OUT (default bench/out): HOME, Go's
# caches, CARGO_HOME, the cargo target dir and zig's caches. Toolchains are
# only read: rustup's from REAL_HOME (default: HOME at start).
#   build_tiny.sh [OUT]
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=${1:-$here/out}
real_home=${REAL_HOME:-$HOME}
mkdir -p "$out/home" "$out/go/cache" "$out/go/path" "$out/go/tmp" "$out/cargo/home" "$out/cargo/target" \
    "$out/zig" "$out/cache"
out=$(cd "$out" && pwd)
export PATH="$(brew --prefix rustup)/bin:$real_home/.cargo/bin:$PATH"
export RUSTUP_HOME=${RUSTUP_HOME:-$real_home/.rustup}
export HOME="$out/home" XDG_CACHE_HOME="$out/cache"
export GOCACHE="$out/go/cache" GOPATH="$out/go/path" GOMODCACHE="$out/go/path/pkg/mod" GOTMPDIR="$out/go/tmp" \
    GOENV=off GOFLAGS=-modcacherw GOTOOLCHAIN=local
export CARGO_HOME="$out/cargo/home" CARGO_TARGET_DIR="$out/cargo/target" \
    ZIG_GLOBAL_CACHE_DIR="$out/zig/global" ZIG_LOCAL_CACHE_DIR="$out/zig/local"

printf 'lang\ttarget\tbuild_s\tbytes\n'
for t in linux/amd64 linux/arm64 darwin/arm64; do
    os=${t%/*} arch=${t#*/}
    start=$(python3 -c 'import time;print(time.time())')
    (cd "$here/tiny-go" && CGO_ENABLED=0 GOOS=$os GOARCH=$arch \
        go build -trimpath -ldflags='-s -w' -o "$out/tiny-go-$os-$arch" .)
    end=$(python3 -c 'import time;print(time.time())')
    printf 'go\t%s\t%.1f\t%s\n' "$t" "$(python3 -c "print($end-$start)")" "$(wc -c <"$out/tiny-go-$os-$arch" | tr -d ' ')"
done

for t in linux/amd64 linux/arm64 darwin/arm64; do
    os=${t%/*} arch=${t#*/}
    case $t in
        linux/amd64) triple=x86_64-unknown-linux-musl ;;
        linux/arm64) triple=aarch64-unknown-linux-musl ;;
        darwin/arm64) triple=aarch64-apple-darwin ;;
    esac
    start=$(python3 -c 'import time;print(time.time())')
    if [ "$os" = darwin ]; then
        (cd "$here/tiny-rust" && cargo build -q --release --target "$triple")
    else
        (cd "$here/tiny-rust" && cargo zigbuild -q --release --target "$triple")
    fi
    end=$(python3 -c 'import time;print(time.time())')
    cp "$CARGO_TARGET_DIR/$triple/release/tinyguard" "$out/tiny-rust-$os-$arch"
    printf 'rust\t%s\t%.1f\t%s\n' "$t" "$(python3 -c "print($end-$start)")" "$(wc -c <"$out/tiny-rust-$os-$arch" | tr -d ' ')"
done
file "$out"/tiny-* | sed "s#$out/##"
