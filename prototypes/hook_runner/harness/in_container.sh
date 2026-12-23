#!/bin/bash
# Container side of run_gates.sh. Everything it writes goes to /work (the
# container's own filesystem, HOME=/work/home) or /out.
set -euo pipefail
h=/repo/prototypes/hook_runner/harness
stages=("$@")
[ ${#stages[@]} -gt 0 ] || stages=(gen diff capture measure gotest summary selftest)
mkdir -p /work/home /work/bin
cp /out/bin/harness-check /work/bin/harness-check
/work/bin/harness-check rules >/out/rules.txt
# Drift: the files the binary was generated from vs the repo's (summarize.py compares).
/work/bin/harness-check sources >/out/sources_binary.txt
python3 -c 'import hashlib, sys
for n in sys.argv[2:]:
    print(hashlib.sha256(open(sys.argv[1] + "/" + n, "rb").read()).hexdigest() + "  " + n)' \
    /repo/plugins/harness-core/hooks bash_command_guard.sh credential_file_read_guard.sh \
    credential_patterns.sh guard_heredocs.py lib.sh >/out/sources_repo.txt
for stage in "${stages[@]}"; do
    case $stage in
        gen)
            python3 "$h/gen_inputs.py" --repo /repo --hippo /hippo --fx /work/fx --out /out/cases.jsonl ;;
        diff)
            rm -rf /out/calls /work/stubs
            [ -d /work/fx ] || python3 "$h/gen_inputs.py" --repo /repo --hippo /hippo --fx /work/fx --out /work/cases.jsonl >/dev/null
            python3 "$h/run_diff.py" --cases /out/cases.jsonl --repo /repo --bin /work/bin/harness-check \
                --catalog /repo/prototypes/hook_runner/guard/catalog.json --calls /out/calls ;;
        capture)
            bash "$h/capture_tests.sh" ;;
        measure)
            [ -d /work/fx ] || python3 "$h/gen_inputs.py" --repo /repo --hippo /hippo --fx /work/fx --out /work/cases.jsonl >/dev/null
            python3 "$h/measure.py" --cases /out/cases.jsonl --repo /repo --bin /work/bin/harness-check --out /out/measure.json ;;
        gotest)
            # Unit tests on Linux, plus every catalog ERE against GNU grep on
            # each line of every command today's guard would match (ere_lines.py).
            python3 "$h/ere_lines.py" /out/cases.jsonl /out/capture /work/ere_lines.txt /out/ere_excluded.tsv \
                /out/ere_payloads.json
            # gen_catalog.sh finds the hooks at ../../plugins from its own directory.
            rm -rf /work/x && mkdir -p /work/x && ln -sfn /repo/plugins /work/plugins
            cp -a /repo/prototypes/hook_runner /work/x/hook_runner && rm -rf /work/x/hook_runner/harness/out /work/x/hook_runner/bench
            (cd /work/x/hook_runner && HC_ERE_LINES=/work/ere_lines.txt GOFLAGS=-mod=mod go test -count=1 -v ./... 2>&1) \
                | grep -v '^=== RUN\|P[0-9]* matched [0-9]* lines' >/out/go_test.txt || true
            tail -20 /out/go_test.txt ;;
        summary)
            python3 "$h/summarize.py" --out /out ;;
        selftest)
            python3 "$h/selftest.py" /out ;;
        shell)
            bash ;;
        *) echo "unknown stage $stage" >&2; exit 1 ;;
    esac
done
