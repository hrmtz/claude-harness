#!/bin/bash
# Container side (staged dir extracted at /x, see stage.sh). Generates the gate
# inputs (the pinned generator checks the fixture blob and the 2,367 count),
# runs equiv.py, then prints "__RESULT__" and the result JSON.
# macOS: same two python3 steps with /work replaced by a new scratch dir.
set -euo pipefail
mkdir -p /work/home
python3 /x/prototypes/hook_runner/harness/gen_inputs.py --repo /x/new --hippo /x/hippo --fx /work/fx --out /work/cases.jsonl >&2
grep --version | head -1 >&2
bash --version | head -1 >&2
rc=0
python3 /x/equiv.py --cases /work/cases.jsonl --old /x/old --new /x/new --work /work --forms /x/forms.sh \
    --out /work/result.json --expect-cases 2367 --record ${IDS:+--ids /x/$IDS} >&2 || rc=$?
echo "__RESULT__"
[ -f /work/result.json ] && cat /work/result.json
exit $rc
