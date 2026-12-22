#!/bin/bash
# Container side of run_gates.sh. Everything it writes goes to /work (the
# container's own filesystem, HOME=/work/home) or /out.
set -euo pipefail
h=/repo/prototypes/hook_runner/harness
stages=("$@")
[ ${#stages[@]} -gt 0 ] || stages=(gen diff capture measure gotest summary)
mkdir -p /work/home /work/bin
cp /out/bin/harness-check /work/bin/harness-check
for stage in "${stages[@]}"; do
    case $stage in
        gen)
            python3 "$h/gen_inputs.py" --repo /repo --hippo /hippo --fx /work/fx --out /out/cases.jsonl ;;
        diff)
            [ -d /work/fx ] || python3 "$h/gen_inputs.py" --repo /repo --hippo /hippo --fx /work/fx --out /work/cases.jsonl >/dev/null
            python3 "$h/run_diff.py" --cases /out/cases.jsonl --repo /repo --bin /work/bin/harness-check \
                --catalog /repo/prototypes/hook_runner/guard/catalog.json --out /out/diff.jsonl ;;
        capture)
            bash "$h/capture_tests.sh" ;;
        measure)
            [ -d /work/fx ] || python3 "$h/gen_inputs.py" --repo /repo --hippo /hippo --fx /work/fx --out /work/cases.jsonl >/dev/null
            python3 "$h/measure.py" --cases /out/cases.jsonl --repo /repo --bin /work/bin/harness-check --out /out/measure.json ;;
        gotest)
            # Unit tests on Linux, plus every catalog ERE against GNU grep on
            # each line of every gate input command.
            python3 -c 'import json, sys
with open(sys.argv[2], "w") as out:
    for l in open(sys.argv[1]):
        c = json.loads(l)
        try:
            o = json.loads(c["payload"])
            cmd = (o.get("tool_input", {}).get("command") or o.get("toolInput", {}).get("command")
                   or o.get("toolCall", {}).get("args", {}).get("CommandLine"))
        except (ValueError, AttributeError):
            continue
        if isinstance(cmd, str) and not any(0xD800 <= ord(ch) <= 0xDFFF for ch in cmd):
            out.write(cmd.replace("\0", "") + "\n")' /out/cases.jsonl /work/ere_lines.txt
            # gen_catalog.sh finds the hooks at ../../plugins from its own directory.
            rm -rf /work/x && mkdir -p /work/x && ln -sfn /repo/plugins /work/plugins
            cp -a /repo/prototypes/hook_runner /work/x/hook_runner && rm -rf /work/x/hook_runner/harness/out /work/x/hook_runner/bench
            (cd /work/x/hook_runner && HC_ERE_LINES=/work/ere_lines.txt GOFLAGS=-mod=mod go test -count=1 -v ./... 2>&1) \
                | grep -v '^=== RUN\|matched [0-9]* lines' >/out/go_test.txt
            tail -20 /out/go_test.txt ;;
        summary)
            python3 "$h/summarize.py" --out /out ;;
        shell)
            bash ;;
        *) echo "unknown stage $stage" >&2; exit 1 ;;
    esac
done
