#!/bin/bash
# Hooks and the Codex launcher must run under macOS /bin/bash 3.2 and BSD
# userland as well as GNU/Linux. Each case below was silently broken on macOS:
# the hook exited without its effect and no test noticed, because CI only ran
# on Linux. The macOS CI job runs this file under /bin/bash 3.2.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
CORE="$ROOT/plugins/harness-core/hooks"
RAILS="$ROOT/plugins/harness-rails/hooks"
FIXTURE="$(mktemp -d)"
trap 'rm -rf "$FIXTURE"' EXIT

fails=0
pass() { printf '  ok   %s\n' "$1"; }
fail() { printf '  FAIL %s\n' "$1"; fails=$((fails + 1)); }

# --- 1. no bash 4+ only syntax in hooks that every session runs ---------------
# grok_tmux_self_name.sh reads Linux /proc and runs only under Grok on Linux.
lint_targets=()
for f in "$CORE"/*.sh "$RAILS"/*.sh "$ROOT/plugins/harness-core/bin/codex-cache-safe"; do
    case "${f##*/}" in grok_tmux_self_name.sh) continue ;; esac
    lint_targets+=("$f")
done
bash4='(declare|local|typeset) -[a-zA-Z]*A|(^|[^a-z_])(mapfile|readarray)[[:space:]]|exec[[:space:]]+\{[a-z_]+\}[<>]|\$\{[A-Za-z_]+(,,|\^\^)\}|wait -n|(local|declare) -n |\[\[ -v '
if hits=$(grep -nHE "$bash4" "${lint_targets[@]}" | grep -vE '^[^:]+:[0-9]+:[[:space:]]*#'); then
    fail "bash 4+ syntax in runtime hooks:"; printf '%s\n' "$hits" | sed 's/^/       /'
else
    pass "runtime hooks use bash 3.2 syntax only"
fi

# --- 2. admission_reminder: catalog loads and matches ------------------------
out=$(printf '%s' '{"prompt":"credential leak found"}' | bash "$CORE/admission_reminder.sh" 2>"$FIXTURE/ar.err")
if [[ "$out" == *additionalContext* && ! -s "$FIXTURE/ar.err" ]]; then
    pass "admission_reminder emits a reminder"
else
    fail "admission_reminder: no reminder or stderr: $(head -c 200 "$FIXTURE/ar.err")"
fi
printf '%s' '{"prompt":"ordinary question with no keyword"}' | bash "$CORE/admission_reminder.sh" >/dev/null 2>"$FIXTURE/ar2.err"
if [[ -s "$FIXTURE/ar2.err" ]]; then
    fail "admission_reminder: regex error on no-match: $(head -c 200 "$FIXTURE/ar2.err")"
else
    pass "admission_reminder no-match is quiet (no regex errors)"
fi

# --- 3. temporal_anchor: project age is a number -----------------------------
repo="$FIXTURE/repo"
git init -q "$repo"
GIT_AUTHOR_DATE='2020-01-01T12:00:00' GIT_COMMITTER_DATE='2020-01-01T12:00:00' \
    git -C "$repo" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m init
out=$(printf '{"cwd":"%s"}' "$repo" | bash "$CORE/temporal_anchor.sh" 2>/dev/null)
if [[ "$out" =~ project\ age\*\*:\ [0-9]+\ days ]]; then
    pass "temporal_anchor computes project age"
else
    fail "temporal_anchor: project age not numeric"
fi

# --- 4. preflight/phase gates honor a fresh ack ------------------------------
gate_rc() {  # $1 = hook, $2 = command; HOME is the fixture
    jq -cn --arg c "$2" '{tool_name:"Bash",tool_input:{command:$c}}' \
        | HOME="$FIXTURE/home" bash "$1" >/dev/null 2>&1
    echo $?
}
mkdir -p "$FIXTURE/home/.local/state/pipeline-preflight" "$FIXTURE/home/.local/state/phase-review"
cmd='vastai create instance 123'
[[ "$(gate_rc "$RAILS/pipeline_preflight_gate.sh" "$cmd")" == 2 ]] \
    && pass "pipeline_preflight_gate blocks without ack" \
    || fail "pipeline_preflight_gate did not block without ack"
touch "$FIXTURE/home/.local/state/pipeline-preflight/cloud-instance-create.ack"
[[ "$(gate_rc "$RAILS/pipeline_preflight_gate.sh" "$cmd")" == 0 ]] \
    && pass "pipeline_preflight_gate honors a fresh ack" \
    || fail "pipeline_preflight_gate ignored a fresh ack"
cmd='bash scripts/phase3_load.sh'
[[ "$(gate_rc "$RAILS/phase_review_gate.sh" "$cmd")" == 2 ]] \
    && pass "phase_review_gate blocks without ack" \
    || fail "phase_review_gate did not block without ack"
touch "$FIXTURE/home/.local/state/phase-review/phase3.ack"
[[ "$(gate_rc "$RAILS/phase_review_gate.sh" "$cmd")" == 0 ]] \
    && pass "phase_review_gate honors a fresh ack" \
    || fail "phase_review_gate ignored a fresh ack"

# --- 5. lib.sh reverse_lines (tac is GNU-only) -------------------------------
printf '1\n2\n3\n' >"$FIXTURE/lines"
got=$(bash -c 'source "$1/lib.sh"; reverse_lines "$2" | tr "\n" " "' _ "$CORE" "$FIXTURE/lines")
[[ "$got" == "3 2 1 " ]] && pass "reverse_lines reverses" || fail "reverse_lines gave [$got]"

if [[ "$fails" -gt 0 ]]; then
    echo "test_portable_userland: $fails FAIL"
    exit 1
fi
echo "test_portable_userland: PASS"
