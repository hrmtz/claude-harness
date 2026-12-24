#!/bin/bash
# Run today's guard tests twice in throwaway copies of the repo: once as they
# are (baseline) and once with the capture shim in place of
# bash_command_guard.sh. The shim's per-call directories go to /out/capture
# as they are (summarize.py compares them); test outcomes go to
# /out/capture_tests.json. Container only: writes /work/* and /out/capture*.
set -euo pipefail
r=${STAGE7_ROOT:-}  # the native lane's plan root; empty in containers
h="$r/runner/harness"
if [[ -n $r ]]; then
    # Native lane: git looks for a repository above the cwd, and the sandbox answers EPERM
    # (not ENOENT) for the root's parent, which aborts git. Stop the search at the root,
    # as / ends it in a container. The guard tests run git too, so this is exported.
    export GIT_CEILING_DIRECTORIES="${r%/*}"
fi
TESTS="test_audit0803_guard_holes.py test_codex_hook_contract_smoke.py test_guard_deobf_and_ack.py
       test_guard_scanner_failclosed.py test_ps_argv_guard.py test_systemctl_status_guard.py
       test_tmux_isolation.py test_agy_hooks.py test_credential_eradication.py
       test_bcg_template_exempt.sh test_credential_guard.sh test_lib_agy_compat.sh test_lib_grok_compat.sh"
ALL_TESTS=$TESTS
# Native lane (lead decision (iii)): the one test that runs the setuid process lister runs
# outside sandbox-exec first (STAGE7_PART=outside), the other 12 inside (inside).
# Containers leave STAGE7_PART unset and run all 13 here.
OUTSIDE=test_guard_scanner_failclosed.py
part=${STAGE7_PART:-}
unset STAGE7_PART  # the guard tests never see it
copy=
if [[ -n $r ]]; then
    case $part in
        outside) TESTS=$OUTSIDE; copy=-outside ;;
        inside) TESTS=$(printf '%s\n' $ALL_TESTS | grep -vxF "$OUTSIDE") ;;
        *) printf 'stage7-step capture_tests\n' >&2; exit 2 ;;
    esac
elif [[ -n $part ]]; then
    printf 'stage7-step capture_tests\n' >&2; exit 2
fi
git config --global user.email t@example.test >/dev/null
git config --global user.name test >/dev/null
git config --global --add safe.directory '*'

run_tests() {  # repo_copy log_dir
    local t f rc
    for t in $TESTS; do
        f="$1/plugins/harness-core/tests/$t"
        printf '%s' "$t" >"$r/work/capture/.current_test"
        set +e
        case $t in
            *.py) if grep -q __main__ "$f"; then
                      (cd "$1" && python3 "$h/with_timeout.py" 900 python3 "$f") >"$2/$t.log" 2>&1
                  else  # plain test_* functions, no runner: call them in order
                      (cd "$1" && python3 "$h/with_timeout.py" 900 python3 -c 'import runpy, sys
ns = runpy.run_path(sys.argv[1])
bad = 0
for name, fn in list(ns.items()):
    if name.startswith("test") and callable(fn):
        try:
            fn()
        except Exception as exc:
            bad += 1
            print("FAIL:", name, type(exc).__name__)
sys.exit(1 if bad else 0)' "$f") >"$2/$t.log" 2>&1
                  fi ;;
            *.sh) (cd "$1" && python3 "$h/with_timeout.py" 900 bash "$f") >"$2/$t.log" 2>&1 ;;
        esac
        rc=$?
        set -e
        if [ "$rc" -ne 0 ] && { [ "$rc" -ne 1 ] || [ "$t" != test_audit0803_guard_holes.py ]; }; then
            printf 'test failed %s rc=%s\nstage7-step capture_tests:%s\n' "$t" "$rc" "$t" >&2
            exit 1
        fi
        printf '%s\t%s\n' "$t" "$rc" >>"$2/rc.tsv"
    done
}


writers_done() {  # Detached writers commit their hash after the last byte.
    "$py" -IB - <<'PY'
import os
from pathlib import Path
import sys
root = Path(os.environ.get("STAGE7_ROOT", "") + "/work/capture")
for line in (root / "started.tsv").read_text().splitlines():
    d = root / line.split("\t")[0]
    if not all((d / (side + ".sha256")).exists() for side in
               ["old", "new"] + (["new_fault"] if (d / "standin").exists() else [])):
        sys.exit(1)
PY
}

# The started test list, before any test runs: summarize.py requires a
# baseline and a shim outcome for each. The outside part adds none: the
# inside part writes all 13.
if [[ $part != outside ]]; then
    printf '%s\n' $ALL_TESTS >"$r/out/capture_tests_started.txt"
fi
mkdir -p "$r/work/capture" "$r/work/logs/base" "$r/work/logs/shim"
cp -a "$r/repo" "$r/work/base$copy"
run_tests "$r/work/base$copy" "$r/work/logs/base"

cp -a "$r/repo" "$r/work/repo$copy"
hooks="$r/work/repo$copy/plugins/harness-core/hooks"
mv "$hooks/bash_command_guard.sh" "$hooks/bash_command_guard.real.sh"
# The shim names the runner by absolute path. The prefix is empty in containers.
py=${STAGE7_PYTHON:-/usr/bin/python3}
sed -e "s#/runner/harness/#$h/#" -e "s#^exec /usr/bin/python3 #exec $py #" "$h/capture_shim.sh" \
    >"$hooks/bash_command_guard.sh"
chmod +x "$hooks/bash_command_guard.sh"
run_tests "$r/work/repo$copy" "$r/work/logs/shim"

for _ in $(seq 60); do
    if writers_done; then break; fi
    sleep 0.5
done
if [[ $part == outside ]]; then
    # capture.py names a call's test by .current_test: no outside writer may outlive this part.
    writers_done || { printf 'stage7-step capture_tests\n' >&2; exit 1; }
    exit 0
fi
cp -a "$r/work/capture" "$r/out/capture"
rm -f "$r/out/capture/.current_test"
"${STAGE7_PYTHON:-python3}" "$h/collect_capture.py" "$r/work/logs" "$r/out/capture_tests.json"
