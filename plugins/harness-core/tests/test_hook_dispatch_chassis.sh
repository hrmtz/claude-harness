#!/usr/bin/env bash
# test_hook_dispatch_chassis.sh — the layer every other identity test skips.
#
# #177 lived for weeks with every unit suite green. It could not have been
# caught by them: test_identity_owner.sh and test_formation_identity.sh call the
# core (or an adapter) directly, and the defect was in the two components those
# calls bypass — the wrapper that chooses an adapter, and the dispatcher that
# sets the environment the wrapper reads. Claude's settings.json goes
# hook -> harness-hook -> tmux_self_name.sh -> adapter, and only the whole chain
# shows that harness-hook's PLUGIN_ROOT export made every Claude session run the
# codex adapter.
#
# So this suite asserts on the chain, in a real tmux pane, from the entry point
# a real session uses. It is deliberately slower and less isolated than the unit
# suites; that is the point.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
DISPATCH="$ROOT/plugins/harness-core/bin/harness-hook"
WRAPPER="$ROOT/plugins/harness-core/hooks/tmux_self_name.sh"
HIPPO="$ROOT/plugins/harness-core/hooks/codex_hippocampus_session_start.sh"

PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf '  FAIL %s\n     %s\n' "$1" "${2:-}"; }
check() { [ "$2" = "$3" ] && ok "$1" || bad "$1" "expected '$2', got '$3'"; }

# A suite that skips is indistinguishable from a suite that passes, and this one
# exists precisely because a gate that never runs looks green. CI sets
# HARNESS_TEST_REQUIRE_TMUX=1 so an environment without tmux is a failure there,
# while a developer without tmux installed still gets a skip.
if ! command -v tmux >/dev/null 2>&1; then
    if [ "${HARNESS_TEST_REQUIRE_TMUX:-0}" = "1" ]; then
        echo "test_hook_dispatch_chassis: tmux is required here and is unavailable." >&2
        echo "  This suite drives real panes; skipping it would hide the very class of" >&2
        echo "  defect it was written for (#177). Install tmux." >&2
        exit 1
    fi
    echo "test_hook_dispatch_chassis: tmux unavailable; skipping (this suite is about real panes)"
    echo "  set HARNESS_TEST_REQUIRE_TMUX=1 to make that a failure instead"
    exit 0
fi

WORK="$(mktemp -d)" || exit 1
source "$ROOT/plugins/harness-formation/tests/shell_fixture.sh" "$WORK" || exit 1
unset FORMATION_SELF HARNESS_CHASSIS PLUGIN_ROOT GROK_HOOK_EVENT GROK_SESSION_ID
tmux() { command tmux -S "$WORK/socket" "$@"; }
SESSION="hookchassis-$$"
cleanup() { tmux kill-session -t "$SESSION" 2>/dev/null; rm -rf "$WORK"; }
trap cleanup EXIT

export HARNESS_IDENTITY_SENTINEL_DIR="$WORK/sentinels"
mkdir -p "$HARNESS_IDENTITY_SENTINEL_DIR"

# A pane per case: identity is per-pane state, and reusing one would let an
# earlier claim decide a later case.
new_pane() {
    local name="$1"
    if tmux has-session -t "$SESSION" 2>/dev/null; then
        tmux new-window -d -t "$SESSION" -n "$name" bash --noprofile --norc >/dev/null
    else
        tmux -f /dev/null new-session -d -s "$SESSION" -n "$name" -x 120 -y 30 bash --noprofile --norc >/dev/null
    fi
    tmux list-panes -t "$SESSION:$name" -F '#{pane_id}' | head -1
}

# Run the chain the way a session does, and wait for the run to actually finish
# rather than for its command line to echo — a marker grep on the pane matches
# the typed text before anything has executed, which is how an earlier version
# of this harness reported drift that had not happened yet.
run_chain() { # pane env... --
    local pane="$1"; shift
    local done_file
    done_file=$(mktemp "$WORK/done.XXXXXXXX") || return 1
    tmux send-keys -t "$pane" "printf '{}' | $* >$WORK/out.$$ 2>&1; echo \$? >$done_file" Enter
    local n=0
    while [ "$n" -lt 40 ]; do
        if [ -s "$done_file" ]; then return "$(<"$done_file")"; fi
        sleep 0.5; n=$((n+1))
    done
    return 1
}

pane_state() { tmux display-message -p -t "$1" '#{window_name}|#{@harness_chassis}'; }

echo "dispatcher -> wrapper -> adapter, on real panes"

# ── the regression itself ────────────────────────────────────────────────────
P=$(new_pane claude-path)
run_chain "$P" "HARNESS_IDENTITY_SENTINEL_DIR=$HARNESS_IDENTITY_SENTINEL_DIR" \
    "$DISPATCH" harness-core hooks/tmux_self_name.sh || bad "claude chain timed out" ""
S=$(pane_state "$P")
check "a Claude session through harness-hook lands on the claude adapter" "claude" "${S#*|}"
case "${S%%|*}" in
    claude-*) ok "and the pane is named claude-<codename>" ;;
    *)        bad "and the pane is named claude-<codename>" "window_name=${S%%|*}" ;;
esac

P=$(new_pane formation-anchor)
tmux set-option -p -t "$P" @formation_identity_locked fixture-wren
run_chain "$P" "FORMATION_SELF=fixture-wren" "$DISPATCH" harness-core hooks/tmux_self_name.sh \
    || bad "Formation startup failed"
cat >"$WORK/expected" <<EOF
{
  "hookSpecificOutput": {
    "hookEventName": "SessionStart",
    "additionalContext": "## Formation identity anchor (tmux pane $P)\n\nあなたの Formation identity は **fixture-wren** デス (= routing id / self-reference の source of truth、 claude chassis)。 window/pane title は **claude-fixture-wren**。 user への第一声と以降の self-reference には **fixture-wren** を使う。 compact/resume 後も変更禁止。"
  }
}
EOF
if cmp -s "$WORK/expected" "$WORK/out.$$"; then
    ok "Formation startup emits the exact Claude identity anchor"
else
    bad "Formation startup output changed"
fi

# ── the dispatcher must not fabricate a plugin host ──────────────────────────
P=$(new_pane no-fabricate)
run_chain "$P" "$DISPATCH" harness-core hooks/tmux_self_name.sh >/dev/null
tmux send-keys -t "$P" "printf '%s' \"\${PLUGIN_ROOT:-UNSET}\" > $WORK/plugin_root; $DISPATCH harness-core hooks/tmux_self_name.sh </dev/null >/dev/null 2>&1; touch $WORK/pr.done" Enter
n=0; while [ $n -lt 40 ]; do [ -f "$WORK/pr.done" ] && break; sleep 0.5; n=$((n+1)); done
check "PLUGIN_ROOT is not set in the caller's own environment" "UNSET" "$(cat "$WORK/plugin_root" 2>/dev/null)"
if grep -q 'PLUGIN_ROOT' "$DISPATCH" && grep -q '\[ -n "\${PLUGIN_ROOT:-}" \] && export PLUGIN_ROOT' "$DISPATCH"; then
    ok "harness-hook passes PLUGIN_ROOT through instead of inventing it"
else
    bad "harness-hook passes PLUGIN_ROOT through instead of inventing it" \
        "the export is unconditional again — this is exactly #177"
fi

# ── the explicit chassis ─────────────────────────────────────────────────────
P=$(new_pane codex-explicit)
run_chain "$P" "HARNESS_IDENTITY_SENTINEL_DIR=$HARNESS_IDENTITY_SENTINEL_DIR HARNESS_CHASSIS=codex" \
    "$DISPATCH" harness-core hooks/tmux_self_name.sh || bad "codex chain timed out" ""
S=$(pane_state "$P")
check "HARNESS_CHASSIS=codex routes to the codex adapter" "codex" "${S#*|}"

P=$(new_pane claude-explicit)
run_chain "$P" "HARNESS_IDENTITY_SENTINEL_DIR=$HARNESS_IDENTITY_SENTINEL_DIR HARNESS_CHASSIS=claude PLUGIN_ROOT=$ROOT/plugins/harness-core" \
    "$DISPATCH" harness-core hooks/tmux_self_name.sh || bad "explicit claude chain timed out" ""
S=$(pane_state "$P")
check "an explicit claude chassis wins over a stray PLUGIN_ROOT" "claude" "${S#*|}"

# ── Grok's Claude-compat path has runtime signal but no installer stamp ──────
# Grok injects these variables for every hook process, including entries loaded
# from ~/.claude/settings.json. The compat hook may run before the native grok
# identity hook, so it must claim grok directly instead of defaulting to claude.
P=$(new_pane grok-compat)
run_chain "$P" "HARNESS_IDENTITY_SENTINEL_DIR=$HARNESS_IDENTITY_SENTINEL_DIR GROK_HOOK_EVENT=session_start GROK_SESSION_ID=compat-test" \
    "$DISPATCH" harness-core hooks/tmux_self_name.sh || bad "grok compat chain timed out" ""
S=$(pane_state "$P")
check "an unstamped Grok compat hook lands on the grok adapter" "grok" "${S#*|}"
case "${S%%|*}" in
    grok-*) ok "and the compat pane is named grok-<codename>" ;;
    *)      bad "and the compat pane is named grok-<codename>" "window_name=${S%%|*}" ;;
esac

# Simulate a bare Grok CLI whose SessionStart hook receives no prompt flags.
cat > "$WORK/grok" <<'SH'
#!/bin/bash
export GROK_HOOK_EVENT=session_start
"$JUDGE_DISPATCH" harness-core "$JUDGE_HOOK"
exit $?
SH
chmod +x "$WORK/grok"
judge_pane_state() {
    tmux display-message -p -t "$1" \
        '#{window_name}|#{pane_title}|#{@harness_chassis}|#{@harness_owner_key}|#{@formation_identity_locked}|#{@formation_id}'
}
for entry in grok_tmux_self_name tmux_self_name; do
    P=$(new_pane "claude-$entry")
    tmux select-pane -t "$P" -T claude-judge-host
    tmux set-option -p -t "$P" @harness_chassis claude
    tmux set-option -p -t "$P" @harness_owner_key 1:stale
    tmux set-option -p -t "$P" @formation_identity_locked "judge-$entry"
    tmux set-option -p -t "$P" @formation_id "judge-$entry"
    before=$(judge_pane_state "$P")
    for launch in "$WORK/grok -p fixture" "bash $WORK/grok --prompt-file=fixture"; do
        run_chain "$P" "HARNESS_IDENTITY_SENTINEL_DIR=$HARNESS_IDENTITY_SENTINEL_DIR" \
            "JUDGE_DISPATCH=$DISPATCH JUDGE_HOOK=hooks/$entry.sh" \
            "$launch" --no-subagents --max-turns 5 || bad "judge launch timed out"
        check "headless Grok via $entry preserves the parent pane" "$before" "$(judge_pane_state "$P")"
        [ ! -s "$WORK/out.$$" ] || bad "headless Grok emitted an identity anchor"
    done
done
# A real interactive handoff after the old owner exited must still work.
run_chain "$P" "HARNESS_IDENTITY_SENTINEL_DIR=$HARNESS_IDENTITY_SENTINEL_DIR" \
    "JUDGE_DISPATCH=$DISPATCH JUDGE_HOOK=hooks/grok_tmux_self_name.sh" \
    "$WORK/grok" || bad "interactive Grok timed out"
check "interactive Grok can reuse a pane after the previous owner exited" \
    "grok-judge-$entry|grok" "$(pane_state "$P")"

P=$(new_pane claude-over-grok-env)
run_chain "$P" "HARNESS_IDENTITY_SENTINEL_DIR=$HARNESS_IDENTITY_SENTINEL_DIR HARNESS_CHASSIS=claude GROK_HOOK_EVENT=session_start GROK_SESSION_ID=compat-test" \
    "$DISPATCH" harness-core hooks/tmux_self_name.sh || bad "explicit claude with grok env timed out" ""
S=$(pane_state "$P")
check "an explicit chassis stamp outranks Grok runtime inference" "claude" "${S#*|}"

P=$(new_pane unknown-explicit)
run_chain "$P" "HARNESS_IDENTITY_SENTINEL_DIR=$HARNESS_IDENTITY_SENTINEL_DIR HARNESS_CHASSIS=unknown" \
    "$DISPATCH" harness-core hooks/tmux_self_name.sh || bad "unknown chassis chain timed out" ""
S=$(pane_state "$P")
check "an unsupported explicit chassis does not fabricate a claude identity" "" "${S#*|}"

# ── back-compat for a genuine plugin host ────────────────────────────────────
# A native Codex plugin install that predates HARNESS_CHASSIS still has to reach
# the codex adapter, so PLUGIN_ROOT remains a signal — just no longer a
# fabricated one.
P=$(new_pane legacy-plugin-host)
run_chain "$P" "HARNESS_IDENTITY_SENTINEL_DIR=$HARNESS_IDENTITY_SENTINEL_DIR PLUGIN_ROOT=$ROOT/plugins/harness-core" \
    bash "$WRAPPER" || bad "legacy host chain timed out" ""
S=$(pane_state "$P")
check "a genuine plugin host still reaches the codex adapter" "codex" "${S#*|}"

# ── the second instance of the same misread ──────────────────────────────────
# codex_hippocampus_session_start.sh read PLUGIN_ROOT the same way, so it also
# ran inside Claude sessions instead of no-opping.
OUT=$(printf '{}' | env -u PLUGIN_ROOT HARNESS_CHASSIS=claude bash "$HIPPO" 2>&1; echo "rc=$?")
case "$OUT" in
    rc=0) ok "the codex companion adapter no-ops on a claude chassis" ;;
    *)    bad "the codex companion adapter no-ops on a claude chassis" "$OUT" ;;
esac
OUT=$(printf '{}' | env -u PLUGIN_ROOT -u HARNESS_CHASSIS bash "$HIPPO" 2>&1; echo "rc=$?")
case "$OUT" in
    rc=0) ok "and still no-ops with neither signal present" ;;
    *)    bad "and still no-ops with neither signal present" "$OUT" ;;
esac

# ── the stamp has to survive the command it is attached to ──────────────────
# Grepping an installer for the literal stamp is what the first version of this
# suite did, and it passed while the value was dynamically absent at the
# adapter: `HARNESS_CHASSIS=codex <cmd>` is an assignment prefix, scoped to the
# first simple command, and every generated command is compound. So execute a
# stamped command and ask what the *last* thing in the chain saw.
for chassis in codex grok kimi; do
    STAMPED=$(python3 -c "
import sys; sys.path.insert(0, '$ROOT/scripts/lib')
import chassis_stamp
print(chassis_stamp.stamp('test -x /bin/true && grep -q nomatch /dev/null || printf \"\"; printf %s \"\${HARNESS_CHASSIS:-UNSET}\"', '$chassis'))
")
    SEEN=$(sh -lc "$STAMPED" 2>/dev/null)
    check "a compound $chassis command still carries the chassis to its last command" "$chassis" "$SEEN"
done

# The real generated shape, taken from the SSOT rather than invented here.
REAL_CMD=$(python3 -c "
import json, sys
h = json.load(open('$ROOT/plugins/harness-core/hooks/hooks.json'))
for blocks in h['hooks'].values():
    for blk in blocks:
        for hook in blk.get('hooks', []):
            c = hook['command']
            if '||' in c or ';' in c:
                print(c); raise SystemExit
")
if [ -n "$REAL_CMD" ]; then
    STAMPED=$(python3 -c "
import sys; sys.path.insert(0, '$ROOT/scripts/lib')
import chassis_stamp
print(chassis_stamp.stamp('printf %s \"\${HARNESS_CHASSIS:-UNSET}\" >&2; true', 'codex'))
")
    SEEN=$(sh -lc "$STAMPED" 2>&1 >/dev/null)
    check "a real compound command from hooks.json keeps the chassis" "codex" "$SEEN"
else
    bad "found a compound command in hooks.json to test against" "none matched"
fi

# The installers must go through the shared helper, not re-invent a prefix.
# (Codex has no installer: its native plugin host sets PLUGIN_ROOT instead.)
for f in install-grok-hooks.sh install-kimi-hooks.sh; do
    if [ "$f" = "install-kimi-hooks.sh" ]; then
        if grep -q "render_kimi_hooks.py" "$ROOT/$f" \
           && grep -q "chassis_stamp.stamp(" "$ROOT/scripts/lib/render_kimi_hooks.py"; then
            ok "$f stamps through the shared renderer/helper"
        else
            bad "$f stamps through the shared renderer/helper" \
                "installer no longer delegates to the stamped renderer"
        fi
    elif grep -q "chassis_stamp.stamp(" "$ROOT/$f"; then
        ok "$f stamps through the shared helper"
    else
        bad "$f stamps through the shared helper" "rolled its own prefix again"
    fi
    if grep -qE 'HARNESS_CHASSIS=[a-z]+ \{?[a-z]' "$ROOT/$f"; then
        bad "$f avoids a bare assignment prefix" "found one — it scopes to the first simple command only"
    else
        ok "$f avoids a bare assignment prefix"
    fi
done

# ── the drift checker has to understand the stamp ───────────────────────────
# Stamping changes every generated command, so a checker comparing live config
# against the overlay reads a whole managed block as missing-and-extra once an
# installer is re-run. A gate that is always red gets ignored, and then the
# drift it was watching for arrives unobserved — the #177 lesson one level over.
UNSTAMPED=$(printf 'export HARNESS_CHASSIS=codex; bash /x/y.sh\nHARNESS_CHASSIS=grok bash /a/b.sh\nbash /plain.sh\n' \
    | python3 "$ROOT/scripts/lib/chassis_stamp.py" --unstamp | tr '\n' '|')
check "unstamp reverses both the current and the previous stamp forms" \
    "bash /x/y.sh|bash /a/b.sh|bash /plain.sh|" "$UNSTAMPED"
UNSTAMP_SITES=$(grep -c -- '--unstamp' "$ROOT/scripts/check_cross_cli_hooks.sh")
# Codex has no inline section any more (native plugins), so the stamped
# installers left are Grok (inline filter) and Kimi (renderer delegation).
if [ "$UNSTAMP_SITES" = 1 ] \
   && grep -q "chassis_stamp.unstamp(" "$ROOT/scripts/lib/render_kimi_hooks.py"; then
    ok "the drift checker normalises both stamped CLI sections"
else
    bad "the drift checker normalises both stamped CLI sections" \
        "expected one inline Grok filter plus Kimi renderer delegation"
fi

# ── the direct fallback must still find the codex adapter ───────────────────
# Config-layer hooks get no plugin-root injection, so this path runs with both
# root variables empty.
P=$(new_pane direct-fallback)
run_chain "$P" "HARNESS_IDENTITY_SENTINEL_DIR=$HARNESS_IDENTITY_SENTINEL_DIR HARNESS_CHASSIS=codex" \
    env -u PLUGIN_ROOT -u CLAUDE_PLUGIN_ROOT bash "$WRAPPER" || bad "direct fallback timed out" ""
S=$(pane_state "$P")
check "an explicit codex chassis reaches the adapter with no plugin root set" "codex" "${S#*|}"

echo
echo "─────────────────────────────────────────"
printf '%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
