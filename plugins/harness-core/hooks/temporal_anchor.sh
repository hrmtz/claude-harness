#!/bin/bash
# SessionStart hook: temporal anchor output (= anti-hallucination structural rail).
#
# Injects absolute time coordinates (= today / project age / recent activity)
# at session start so temporal claims are grounded in git/file metadata instead
# of model memory. Optional memory-file context can be enabled with
# HARNESS_TEMPORAL_MEMORY_DIR.
#
# Output is emitted once via SessionStart additionalContext.

set -uo pipefail

read -r TODAY TODAY_TS <<<"$(date '+%Y-%m-%d %s')"

HOOK_INPUT=$(cat)
CWD=$(printf '%s' "$HOOK_INPUT" | jq -r '.cwd // .workspace.current_dir // empty' 2>/dev/null)
[ -z "$CWD" ] && CWD="$PWD"

PROJ_ROOT=$(cd "$CWD" 2>/dev/null && git rev-parse --show-toplevel 2>/dev/null || true)

if [ -z "$PROJ_ROOT" ]; then
    # Not in a git repo; avoid noisy context for generic sessions.
    exit 0
fi

here=$(dirname "${BASH_SOURCE[0]}")
if [[ -f "$here/../lib/portable.sh" ]]; then
    source "$here/../lib/portable.sh"
elif [[ -f "$here/portable.sh" ]]; then
    source "$here/portable.sh"
fi

# Keep traversal order even when author dates are out of order.
read -r FIRST_COMMIT LAST_COMMIT <<<"$(git -C "$PROJ_ROOT" log --format=%ai 2>/dev/null |
    awk 'NR == 1 { latest = $1 } END { if (NR) print $1, latest }')"

# age 日数
AGE_DAYS=""
if [ -n "$FIRST_COMMIT" ]; then
    if declare -F h_date_parse >/dev/null; then
        FIRST_TS=$(h_date_parse "$FIRST_COMMIT" 2>/dev/null || echo 0)
    else
        FIRST_TS=$(date -d "$FIRST_COMMIT" +%s 2>/dev/null \
            || date -j -f '%Y-%m-%d %H:%M:%S' "$FIRST_COMMIT 00:00:00" +%s 2>/dev/null \
            || echo 0)
    fi
    if [ "$FIRST_TS" -gt 0 ]; then
        AGE_DAYS=$(( (TODAY_TS - FIRST_TS) / 86400 ))
    fi
fi

# Avoid resolving a unique abbreviation per commit. Keep wc's platform-specific padding.
RECENT_COMMITS=$(git -C "$PROJ_ROOT" log --since "1 week ago" --oneline --no-abbrev-commit 2>/dev/null | wc -l)

# Optional memory file mtimes (= extra grounding for "recently" claims).
MEM_DIR="${HARNESS_TEMPORAL_MEMORY_DIR:-}"
RECENT_MEM=""
if [ -n "$MEM_DIR" ] && [ -d "$MEM_DIR" ]; then
    # sed -n 1,3p (and awk above) read to the end, unlike head: no SIGPIPE (#664).
    RECENT_MEM=$(ls -t "$MEM_DIR"/feedback_*.md 2>/dev/null | sed -n 1,3p | while read f; do
        basename=$(basename "$f" .md)
        if declare -F h_mtime >/dev/null; then
            mtime=$(h_mtime "$f" 2>/dev/null | jq -r 'strflocaltime("%Y-%m-%d")')
        else
            mtime=$(stat -c %y "$f" 2>/dev/null | awk '{print $1}') \
                || mtime=$(stat -f %Sm -t %Y-%m-%d "$f" 2>/dev/null)
        fi
        echo "  - ${basename} (${mtime})"
    done)
fi
[ -z "$RECENT_MEM" ] && RECENT_MEM="  - (none configured; set HARNESS_TEMPORAL_MEMORY_DIR to include memory mtimes)"

# output JSON for SessionStart additionalContext
CTX=$(cat <<EOF
## 📅 temporal anchor — hallucination 防止 structural rail

- **TODAY**: ${TODAY}
- **project root**: ${PROJ_ROOT}
- **project age**: ${AGE_DAYS:-?} days (= first commit ${FIRST_COMMIT:-?})
- **last commit**: ${LAST_COMMIT:-?}
- **last 7d activity**: ${RECENT_COMMITS} commits
- **recent memory files**:
${RECENT_MEM}

**時系列 claim (= 「N 日前」 「半年来」 「1 年前」 「最近」 等) は必ず ground-truth (= git log / memory mtime / file ctime / 上記 anchor) で verify、 感覚 fabrication 禁止 (= memory feedback_temporal_claims_require_grounding)**

禁止語彙 default (= verification 通過しない限り使うな):
- 「半年来」「半年がかり」「1 年来」「久しぶり」「ここ最近」 等の漠然 expression
- 「N 日前」 等の具体数字も memory / git log での裏付け必須
EOF
)

source "$here/lib.sh"
emit_context "SessionStart" "$CTX"
