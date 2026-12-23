#!/bin/bash
# Container side (staged dir extracted at /x, see stage.sh). Generates the gate
# inputs (the pinned generator checks the fixture blob and the 2,367 count),
# writes the call plan (equiv.py --plan-only), runs equiv.py --record, then
# prints "__RESULT__", the result JSON, "__PLAN__" and the plan.
# macOS: mac.sh runs the same steps on the host.
set -euo pipefail
mkdir -p /work/home
python3 /x/prototypes/hook_runner/harness/gen_inputs.py --repo /x/new --hippo /x/hippo --fx /work/fx --out /work/cases.jsonl >&2
grep --version | head -1 >&2
bash --version | head -1 >&2
sel=(--expect-cases 2367 ${IDS:+--ids /x/$IDS})
python3 /x/equiv.py --cases /work/cases.jsonl --old /x/old --new /x/new --work /work --forms /x/forms.sh \
    --out /work/plan.txt --plan-only "${sel[@]}" >&2
rc=0
python3 /x/equiv.py --cases /work/cases.jsonl --old /x/old --new /x/new --work /work --forms /x/forms.sh \
    --out /work/result.json --record "${sel[@]}" >&2 || rc=$?
echo "__RESULT__"
[ -f /work/result.json ] && cat /work/result.json
echo "__PLAN__"
cat /work/plan.txt
exit $rc
