#!/bin/bash
# Container side: stdin is a tar of the staged dir. Prints the summary, then the result JSON after a marker.
set -euo pipefail
mkdir -p /work/home
python3 /x/prototypes/hook_runner/harness/gen_inputs.py --repo /x/new --hippo /x/hippo --fx /work/fx --out /work/cases.jsonl >&2
grep --version | head -1 >&2
rc=0
python3 /x/equiv.py --cases /work/cases.jsonl --old /x/old/plugins/harness-core/hooks/bash_command_guard.sh \
    --new /x/new/plugins/harness-core/hooks/bash_command_guard.sh --work /work --forms /x/forms.sh --out /work/result.json ${LIMIT:+--limit $LIMIT} >&2 || rc=$?
echo "__RESULT__"
cat /work/result.json
exit $rc
