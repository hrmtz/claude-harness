#!/bin/bash
# Equivalence check for a bash_command_guard.sh change (lightening plan stage 3).
#
#   stage.sh DIR [BASE] [BROKEN]
# lays out under DIR: old/ (BASE's plugins/, default origin/dev), new/ (this
# checkout's tracked plugins/ as on disk), the stage 7a gate-input generator
# (origin/lighten/stage7a-prototype) and the hippocampus-mcp#297 fixture file
# ($HIPPO_REPO, default ~/projects/hippocampus-mcp). BROKEN=1 makes new/ skip
# the catalog walk, a known-wrong guard that must show differences.
#
# Linux (GNU grep), disposable container, nothing mounted:
#   tar -c -C DIR . | docker run --rm -i hook-runner-7a \
#       bash -c 'mkdir -p /x && tar -x -C /x && bash /x/in_ctr.sh' > out.txt
# macOS (BSD grep, /bin/bash 3.2): generate the cases with /work replaced by a
# scratch dir in gen_inputs.py, then run equiv.py directly (see in_ctr.sh).
set -euo pipefail
D=$1
BASE=${2:-origin/dev}
here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
hippo=${HIPPO_REPO:-$HOME/projects/hippocampus-mcp}
rm -rf "$D" && mkdir -p "$D/old" "$D/new" "$D/hippo/scripts"
git -C "$repo" archive "$BASE" plugins | tar -x -C "$D/old"
git -C "$repo" ls-files -z plugins | (cd "$repo" && xargs -0 tar -c) | tar -x -C "$D/new"
git -C "$repo" archive origin/lighten/stage7a-prototype prototypes/hook_runner/harness | tar -x -C "$D"
git -C "$hippo" show HEAD:scripts/test_scrub_fixtures.py > "$D/hippo/scripts/test_scrub_fixtures.py"
cp "$here"/equiv.py "$here"/forms.sh "$here"/in_ctr.sh "$here"/count.sh "$here"/timeit.sh "$D/"
if [ "${3:-}" = 1 ]; then
    perl -0pi -e 's/\[ "\$CATALOG_RC" -eq 0 \] && for/[ "\$CATALOG_RC" -eq 7 ] && for/' "$D/new/plugins/harness-core/hooks/bash_command_guard.sh"
    grep -q 'CATALOG_RC" -eq 7' "$D/new/plugins/harness-core/hooks/bash_command_guard.sh"
fi
