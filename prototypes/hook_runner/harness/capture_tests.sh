#!/bin/bash
# Run today's guard tests twice in throwaway copies of the repo: once as they
# are (baseline) and once with the capture shim in place of
# bash_command_guard.sh. The shim's per-call directories go to /out/capture
# as they are (summarize.py compares them); test outcomes go to
# /out/capture_tests.json. Container only: writes /work/* and /out/capture*.
set -euo pipefail
h=/runner/harness
TESTS="test_audit0803_guard_holes.py test_codex_hook_contract_smoke.py test_guard_deobf_and_ack.py
       test_guard_scanner_failclosed.py test_ps_argv_guard.py test_systemctl_status_guard.py
       test_tmux_isolation.py test_agy_hooks.py test_credential_eradication.py
       test_bcg_template_exempt.sh test_credential_guard.sh test_lib_agy_compat.sh test_lib_grok_compat.sh"
git config --global user.email t@example.test >/dev/null
git config --global user.name test >/dev/null
git config --global --add safe.directory '*'

run_tests() {  # repo_copy log_dir
    local t f rc
    for t in $TESTS; do
        f="$1/plugins/harness-core/tests/$t"
        printf '%s' "$t" >/work/capture/.current_test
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
            printf 'test failed %s rc=%s\n' "$t" "$rc" >&2
            exit 1
        fi
        printf '%s\t%s\n' "$t" "$rc" >>"$2/rc.tsv"
    done
}


# The started test list, before any test runs: summarize.py requires a
# baseline and a shim outcome for each.
printf '%s\n' $TESTS >/out/capture_tests_started.txt
mkdir -p /work/capture /work/logs/base /work/logs/shim
cp -a /repo /work/base
run_tests /work/base /work/logs/base

cp -a /repo /work/repo
hooks=/work/repo/plugins/harness-core/hooks
mv "$hooks/bash_command_guard.sh" "$hooks/bash_command_guard.real.sh"
cp "$h/capture_shim.sh" "$hooks/bash_command_guard.sh"
chmod +x "$hooks/bash_command_guard.sh"
run_tests /work/repo /work/logs/shim

# Detached writers commit their hash after the last byte.
for _ in $(seq 60); do
    if /usr/bin/python3 -IB - <<'PY'
from pathlib import Path
import sys
root = Path("/work/capture")
for line in (root / "started.tsv").read_text().splitlines():
    d = root / line.split("\t")[0]
    if not all((d / (side + ".sha256")).exists() for side in
               ["old", "new"] + (["new_fault"] if (d / "standin").exists() else [])):
        sys.exit(1)
PY
    then break; fi
    sleep 0.5
done
cp -a /work/capture /out/capture
rm -f /out/capture/.current_test
python3 "$h/collect_capture.py" /work/logs /out/capture_tests.json
