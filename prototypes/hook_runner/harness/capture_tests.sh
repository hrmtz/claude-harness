#!/bin/bash
# Run today's guard tests in a writable copy of the repo with the capture shim
# in place of bash_command_guard.sh, then collect old-vs-new answers.
# Container only: writes /work/repo, /work/capture and /out/capture*.
set -uo pipefail
h=/repo/prototypes/hook_runner/harness
rm -rf /work/repo /work/capture
mkdir -p /work/capture
cp -a /repo /work/repo
hooks=/work/repo/plugins/harness-core/hooks
mv "$hooks/bash_command_guard.sh" "$hooks/bash_command_guard.real.sh"
cp "$h/capture_shim.sh" "$hooks/bash_command_guard.sh"
chmod +x "$hooks/bash_command_guard.sh"
git config --global user.email t@example.test >/dev/null
git config --global user.name test >/dev/null
git config --global --add safe.directory '*'
cd /work/repo
: >/out/capture_tests.txt
for t in test_audit0803_guard_holes.py test_codex_hook_contract_smoke.py test_guard_deobf_and_ack.py \
         test_guard_scanner_failclosed.py test_ps_argv_guard.py test_systemctl_status_guard.py \
         test_tmux_isolation.py test_agy_hooks.py test_credential_eradication.py \
         test_bcg_template_exempt.sh test_credential_guard.sh test_lib_agy_compat.sh test_lib_grok_compat.sh; do
    f=plugins/harness-core/tests/$t
    case $t in
        *.py) if grep -q __main__ "$f"; then
                  python3 "$h/with_timeout.py" 900 python3 "$f" >/work/capture/"$t".log 2>&1
              else  # plain test_* functions, no runner: call them in order
                  python3 "$h/with_timeout.py" 900 python3 -c 'import runpy, sys
ns = runpy.run_path(sys.argv[1])
bad = 0
for name, fn in list(ns.items()):
    if name.startswith("test") and callable(fn):
        try:
            fn()
        except Exception as exc:
            bad += 1
            print(name, "FAILED", type(exc).__name__)
sys.exit(1 if bad else 0)' "$f" >/work/capture/"$t".log 2>&1
              fi ;;
        *.sh) python3 "$h/with_timeout.py" 900 bash "$f" >/work/capture/"$t".log 2>&1 ;;
    esac
    rc=$?
    printf '%s\trc=%s\tcalls=%s\n' "$t" "$rc" "$(ls -d /work/capture/*-* 2>/dev/null | wc -l)" | tee -a /out/capture_tests.txt
done
python3 "$h/collect_capture.py" /work/capture /out/capture.jsonl
