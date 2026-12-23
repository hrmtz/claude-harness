#!/bin/bash
# Build from only the Dockerfile. No checkout or transcript enters the build context.
set -euo pipefail
file="$(dirname "$0")/Dockerfile"
case $(uname -s) in
  Darwin) socket=$HOME/.colima/default/docker.sock ;;
  Linux) socket=/var/run/docker.sock ;;
  *) exit 2 ;;
esac
test -S "$socket"
digest=$(python3 -IB -c 'import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())' < "$file")
docker --host "unix://$socket" build --label "stage7.dockerfile=$digest" \
    -t "hook-runner-7b:$digest" - < "$file"
