#!/bin/bash
# Equivalence check for a bash_command_guard.sh change (lightening plan stage 3).
#
#   stage.sh PARENT_DIR [BASE] [MODE]   -> prints the new staging dir it made
# Makes a fresh `mktemp -d` directory under PARENT_DIR (never deletes anything)
# holding: old/ (BASE's plugins/, default origin/dev), new/ (this checkout's
# tracked plugins/ as on disk), the stage 7a gate-input generator pinned to
# S7A_REV (checks the fixture blob and the case count itself) and the
# hippocampus-mcp#297 fixture pinned to HIPPO_REV ($HIPPO_REPO, default
# ~/projects/hippocampus-mcp).
# MODE broken: new/ never walks the catalog (a known-wrong guard; must differ).
# MODE control: new/ is BASE as well (today's guard against itself).
# MODE lift:   old/ and new/ get the same edit raising the 3 s watchdog and the
#              step deadlines to 120 s, to read each case's verdict without timing.
#
# Linux (GNU grep), disposable container, nothing mounted:
#   tar -c -C DIR . | docker run --rm -i hook-runner-7a \
#       bash -c 'mkdir -p /x && tar -x -C /x && bash /x/in_ctr.sh' > out.txt
# macOS (BSD grep, /bin/bash 3.2): in_ctr.sh shows the steps; the generator
# writes under /work, so run it from a copy with /work replaced by a new
# scratch dir.
set -euo pipefail
S7A_REV=1e95dff45c12fd99ec05ad6d0cfbf33a9cc21570
HIPPO_REV=d145635
FIXTURE_BLOB=739a2881b03a06d96c5602d04ade5ecf9111962c
PARENT=$1
BASE=${2:-origin/dev}
MODE=${3:-}
here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
hippo=${HIPPO_REPO:-$HOME/projects/hippocampus-mcp}
[ "$(git -C "$hippo" rev-parse "$HIPPO_REV:scripts/test_scrub_fixtures.py")" = "$FIXTURE_BLOB" ] \
    || { echo "fixture blob is not $FIXTURE_BLOB" >&2; exit 1; }
D=$(mktemp -d "$PARENT/guard_equiv.XXXXXX")
mkdir "$D/old" "$D/new" "$D/hippo" "$D/hippo/scripts"
git -C "$repo" archive "$BASE" plugins | tar -x -C "$D/old"
git -C "$repo" ls-files -z plugins | (cd "$repo" && xargs -0 tar -c) | tar -x -C "$D/new"
git -C "$repo" archive "$S7A_REV" prototypes/hook_runner/harness | tar -x -C "$D"
git -C "$hippo" show "$HIPPO_REV:scripts/test_scrub_fixtures.py" > "$D/hippo/scripts/test_scrub_fixtures.py"
cp "$here"/equiv.py "$here"/forms.sh "$here"/in_ctr.sh "$here"/mac.sh "$here"/judge.py "$here"/judge_selftest.py "$here"/count.sh "$here"/timeit.sh "$D/"
g=plugins/harness-core/hooks/bash_command_guard.sh
case $MODE in
    "") ;;
    control)  # new/ is BASE too: today's guard against itself
        rm -r "$D/new"
        mkdir "$D/new"
        git -C "$repo" archive "$BASE" plugins | tar -x -C "$D/new" ;;
    broken)
        perl -0pi -e 's/\[ "\$CATALOG_RC" -eq 0 \] && for/[ "\$CATALOG_RC" -eq 7 ] && for/' "$D/new/$g"
        grep -q 'CATALOG_RC" -eq 7' "$D/new/$g" ;;
    lift)
        for side in old new; do
            perl -pi -e 's{^(\s+)/bin/sleep 3 &$}{$1/bin/sleep 120 &}; s/^GUARD_SCAN_SECONDS=2$/GUARD_SCAN_SECONDS=120/; s/^GUARD_DEADLINE=3$/GUARD_DEADLINE=120/' "$D/$side/$g"
            [ "$(grep -c -e '/bin/sleep 120 &$' -e '^GUARD_SCAN_SECONDS=120$' -e '^GUARD_DEADLINE=120$' "$D/$side/$g")" = 3 ] \
                || { echo "lift edit did not apply to $side" >&2; exit 1; }
        done ;;
    *) echo "unknown mode $MODE" >&2; exit 1 ;;
esac
echo "$D"
