#!/bin/bash
# mac.sh STAGED_DIR [IDS_FILE] -> runs in_ctr.sh's steps on this host (BSD grep,
# /bin/bash 3.2) inside a new `mktemp -d` work dir under STAGED_DIR (the
# generator's /work paths are rewritten to it). Prints the work dir first; it
# then holds cases.jsonl, plan.txt and result.json.
set -euo pipefail
D=$(cd "$1" && pwd)
W=$(mktemp -d "$D/macwork.XXXXXX")
echo "$W"
mkdir "$W/home" "$W/gen"
sed "s#/work#$W#g" "$D/prototypes/hook_runner/harness/gen_inputs.py" > "$W/gen/gen_inputs.py"
(cd "$W" && python3 "$W/gen/gen_inputs.py" --repo "$D/new" --hippo "$D/hippo" --fx "$W/fx" --out "$W/cases.jsonl")
grep --version | head -1
/bin/bash --version | head -1
run() {
    EQ_PATH=/usr/bin:/bin:/usr/sbin:/sbin python3 "$D/equiv.py" --cases "$W/cases.jsonl" --old "$D/old" --new "$D/new" \
        --work "$W" --forms "$D/forms.sh" --expect-cases 2367 ${IDS:+--ids "$IDS"} "$@"
}
IDS=${2:-}
run --out "$W/plan.txt" --plan-only
run --out "$W/result.json" --record
