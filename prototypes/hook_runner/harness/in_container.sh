#!/bin/bash
# Synthetic inputs only. /out and /work are private, throwaway tmpfs mounts.
set -euo pipefail
umask 077
h=/runner/harness
mkdir -p /work/{home,tmp,bin,x}
export HOME=/work/home TMPDIR=/work/tmp PYTHONDONTWRITEBYTECODE=1
cp /build/harness-check /work/bin/harness-check
printf '%s\n' "$1" >/out/baseline.json
python3 -IB "$h/gen_inputs.py" --repo /repo --hippo /hippo --fx /work/fx --out /out/cases.jsonl >&2
python3 -IB "$h/run_diff.py" --cases /out/cases.jsonl --repo /repo --bin /work/bin/harness-check \
    --catalog /runner/guard/catalog.json --calls /out/calls >&2
bash "$h/capture_tests.sh" >&2
python3 -IB "$h/ere_lines.py" /out/cases.jsonl /out/capture /work/ere_lines.txt /out/ere_excluded.tsv \
    /out/ere_payloads.json >&2
ln -s /repo/plugins /work/plugins
cp -R /build/src /work/x/hook_runner
(cd /work/x/hook_runner && HC_ERE_LINES=/work/ere_lines.txt CGO_ENABLED=0 GOFLAGS=-mod=vendor \
    GOTOOLCHAIN=local GOPROXY=off go test -count=1 -v ./...) >/out/go_test.txt 2>&1
python3 -IB "$h/summarize.py" "$1"
