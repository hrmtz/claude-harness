#!/bin/bash
# Synthetic inputs only. /out and /work are private, throwaway tmpfs mounts.
# The native lane runs the same plan below STAGE7_ROOT; containers leave it unset.
set -euo pipefail
umask 077
# #753: on failure name the stage by a fixed code (sandbox.STEPS); no other text.
step=setup
trap 'rc=$?; if [ "$rc" -ne 0 ]; then printf "stage7-step %s\n" "$step" >&2; fi' EXIT
r=${STAGE7_ROOT:-}
h="$r/runner/harness"
# The harness interpreter. The guard under test still finds python3 on PATH.
py=${STAGE7_PYTHON:-python3}
if [[ -n $r ]]; then  # the native lane proves its sandbox before any guard runs
    step=isolation
    # bash exports PWD, SHLVL and _ to every child; the launcher's env never has them
    # (NativeSandbox.environment), so drop exactly these three and keep the exact key check.
    /usr/bin/env -u PWD -u SHLVL -u _ "$py" -IB -c 'import sys; sys.path.insert(0, sys.argv[1]); import replay_worker as w
sys.exit(0 if w.native_isolated() else 1)' "$h"
    step=setup
fi
mkdir -p "$r"/work/{home,tmp,bin,x}
export HOME="$r/work/home" TMPDIR="$r/work/tmp" PYTHONDONTWRITEBYTECODE=1
cp "$r/build/harness-check" "$r/work/bin/harness-check"
printf '%s\n' "$1" >"$r/out/baseline.json"
step=gen_inputs
"$py" -IB "$h/gen_inputs.py" --repo "$r/repo" --hippo "$r/hippo" --fx "$r/work/fx" --out "$r/out/cases.jsonl" >&2
step=run_diff
"$py" -IB "$h/run_diff.py" --cases "$r/out/cases.jsonl" --repo "$r/repo" --bin "$r/work/bin/harness-check" \
    --catalog "$r/runner/guard/catalog.json" --calls "$r/out/calls" >&2
step=capture_tests
bash "$h/capture_tests.sh" >&2
step=ere_lines
"$py" -IB "$h/ere_lines.py" "$r/out/cases.jsonl" "$r/out/capture" "$r/work/ere_lines.txt" "$r/out/ere_excluded.tsv" \
    "$r/out/ere_payloads.json" >&2
step=go_test
ln -s "$r/repo/plugins" "$r/work/plugins"
cp -R "$r/build/src" "$r/work/x/hook_runner"
(cd "$r/work/x/hook_runner" && HC_ERE_LINES="$r/work/ere_lines.txt" CGO_ENABLED=0 GOFLAGS=-mod=vendor \
    GOTOOLCHAIN=local GOPROXY=off go test -count=1 -v ./...) >"$r/out/go_test.txt" 2>&1
step=summarize
"$py" -IB "$h/summarize.py" "$1"
