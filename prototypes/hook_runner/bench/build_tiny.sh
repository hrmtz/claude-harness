#!/bin/bash
# Cross-build the tiny Go and Rust guards for linux/amd64, linux/arm64 and
# darwin/arm64 from one macOS host; print build time and stripped size.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out="$here/out"
mkdir -p "$out"
export PATH="$(brew --prefix rustup)/bin:$HOME/.cargo/bin:$PATH"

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
    cp "$here/tiny-rust/target/$triple/release/tinyguard" "$out/tiny-rust-$os-$arch"
    printf 'rust\t%s\t%.1f\t%s\n' "$t" "$(python3 -c "print($end-$start)")" "$(wc -c <"$out/tiny-rust-$os-$arch" | tr -d ' ')"
done
file "$out"/* | sed "s#$out/##"
