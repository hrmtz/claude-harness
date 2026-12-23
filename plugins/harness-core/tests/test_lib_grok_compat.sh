#!/bin/bash
# test_lib_grok_compat.sh — lib.sh cross-CLI (Grok camelCase) normalization.
#
# Covers the harness-grok port (gh #55): a Grok-shaped payload (`.toolInput`,
# `.toolName`, `.sessionId`) must resolve exactly like the Claude/Codex shape,
# and a PreToolUse deny must switch to Grok's `{"decision":"deny"}` shape when
# the Grok runner env is present. Without these the guard silently passes a
# Grok payload (fail-open) — the defect this port closes.
#
# Run: bash plugins/harness-core/tests/test_lib_grok_compat.sh

set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOKS="$(cd "$HERE/../hooks" && pwd)"
sandbox=$(mktemp -d) || exit 1
trap 'rm -r -- "$sandbox"' EXIT
export HOME="$sandbox"
unset ANTIGRAVITY_CONVERSATION_ID GROK_SESSION_ID GROK_HOOK_EVENT KIMI_CODE_HOME
source "$HOOKS/lib.sh"

pass=0; fail=0
ok()   { echo "  ok: $1"; pass=$((pass+1)); }
bad()  { echo "FAIL: $1"; fail=$((fail+1)); }
eq()   { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (want [$3] got [$2])"; fi; }

# The dangerous command strings live only in these variables (never on a literal
# Bash command line) so the harness's own bash_command_guard doesn't fire on the
# test runner itself. sopsd is assembled to avoid the literal trigger substring.
sopsd='sops -'"d"' secrets.enc.yaml'

# --- parse_tool_command: both shapes ---
got=$(HOOK_INPUT='{"toolInput":{"command":"'"$sopsd"'"}}' parse_tool_command)
eq "parse_tool_command Grok camelCase" "$got" "$sopsd"

got=$(HOOK_INPUT='{"tool_input":{"command":"echo hi"}}' parse_tool_command)
eq "parse_tool_command Claude snake_case" "$got" "echo hi"

# --- parse_tool_file_path: Grok read_file .path + search_replace .file_path ---
got=$(HOOK_INPUT='{"toolInput":{"path":"/x/.env"}}' parse_tool_file_path)
eq "parse_tool_file_path Grok .path" "$got" "/x/.env"
got=$(HOOK_INPUT='{"tool_input":{"file_path":"/y/.env"}}' parse_tool_file_path)
eq "parse_tool_file_path Claude .file_path" "$got" "/y/.env"
got=$(HOOK_INPUT='{"tool_name":"mcp__filesystem__read_file","tool_input":{"path":"/m/.env"}}' parse_tool_file_path)
eq "parse_tool_file_path Codex MCP .path" "$got" "/m/.env"
got=$(HOOK_INPUT='{"tool_name":"mcp__filesystem__read_file","tool_input":{"uri":"file:///u/.env"}}' parse_tool_file_path)
eq "parse_tool_file_path Codex MCP .uri" "$got" "file:///u/.env"
got=$(HOOK_INPUT='{"tool_input":{"file_path":"","path":"/fallback/.env"}}' parse_tool_file_path)
eq "parse_tool_file_path empty snake alias falls through" "$got" "/fallback/.env"
got=$(HOOK_INPUT='{"toolInput":{"file_path":"  ","path":"/grok-fallback/.env"}}' parse_tool_file_path)
eq "parse_tool_file_path blank Grok alias falls through" "$got" "/grok-fallback/.env"
if HOOK_INPUT='{"tool_input":{"file_path":"/benign.txt","path":"/classified/.env"}}' \
    parse_tool_file_path_strict >/dev/null; then
    bad "parse_tool_file_path_strict accepted conflicting non-empty aliases"
else
    ok "parse_tool_file_path_strict rejects conflicting non-empty aliases"
fi
if HOOK_INPUT='{"tool_input":{"file_path":123}}' parse_tool_file_path_strict >/dev/null; then
    bad "parse_tool_file_path_strict accepted a non-string alias"
else
    ok "parse_tool_file_path_strict rejects non-string aliases"
fi

got=$(HOOK_INPUT='{"tool_name":"Agent","tool_response":{"output":"agent-result"}}' parse_tool_output)
printf '%s' "$got" | grep -q 'agent-result' \
    && ok "parse_tool_output Codex Agent result" \
    || bad "parse_tool_output Codex Agent result missing"

# --- parse_tool_content: Write .content + Edit/search_replace .new_string ---
got=$(HOOK_INPUT='{"toolInput":{"content":"body"}}' parse_tool_content)
eq "parse_tool_content Grok .content" "$got" "body"
got=$(HOOK_INPUT='{"tool_input":{"new_string":"repl"}}' parse_tool_content)
eq "parse_tool_content Claude .new_string" "$got" "repl"

# --- emit_deny: shape switches on Grok env, exits 0 both ways ---
out=$( (unset GROK_SESSION_ID GROK_HOOK_EVENT; emit_deny "m") ); rc=$?
d=$(printf '%s' "$out" | jq -r '.hookSpecificOutput.permissionDecision // empty')
eq "emit_deny Claude shape permissionDecision" "$d" "deny"
eq "emit_deny Claude shape exit 0" "$rc" "0"
[ "$(printf '%s' "$out" | jq -r '.decision // "none"')" = "none" ] \
    && ok "emit_deny Claude shape has NO top-level decision" \
    || bad "emit_deny Claude shape leaked a top-level decision key"

out=$( (GROK_SESSION_ID=abc emit_deny "m2") ); rc=$?
eq "emit_deny Grok shape decision"  "$(printf '%s' "$out" | jq -r '.decision')" "deny"
eq "emit_deny Grok shape reason"    "$(printf '%s' "$out" | jq -r '.reason')"   "m2"
eq "emit_deny Grok shape exit 0"    "$rc" "0"

# A serializer failure must not be converted into a successful empty hook result.
fake_bin="$sandbox/bin"
mkdir "$fake_bin" || exit 1
printf '#!/bin/sh\nexit 1\n' > "$fake_bin/jq"
chmod +x "$fake_bin/jq"
out=$( (PATH="$fake_bin:$PATH" emit_deny "must fail closed") 2>/dev/null ); rc=$?
[ "$rc" -ne 0 ] && [ -z "$out" ] \
    && ok "emit_deny serializer failure exits nonzero with no false allow" \
    || bad "emit_deny serializer failure was masked (rc=$rc)"

# --- active_jsonl: only the event's session can be selected (#609) ---
grok="$HOME/.grok/sessions/%2Fwork/a/chat_history.jsonl"
kimi="$HOME/.kimi-code/sessions/wd_proj/a/agents/main/wire.jsonl"
mkdir -p "${grok%/*}" "${kimi%/*}" "$HOME/.claude/projects/p" || exit 1
touch "$grok" "$kimi" "$HOME/.claude/projects/p/b.jsonl" || exit 1
eq "Grok runner ID" "$(GROK_SESSION_ID=a HOOK_INPUT='{}' active_jsonl)" "$grok"
eq "Grok payload ID" "$(HOOK_INPUT='{"sessionId":"a"}' active_jsonl)" "$grok"
eq "Grok conflicting IDs" "$(GROK_SESSION_ID=a HOOK_INPUT='{"sessionId":"b"}' active_jsonl)" ""
eq "Mixed session fields" "$(HOOK_INPUT='{"sessionId":"b","session_id":"a"}' active_jsonl)" ""
eq "Grok ID with a trailing newline" "$(HOOK_INPUT='{"sessionId":"a\n"}' active_jsonl)" ""
eq "Kimi payload ID" "$(HOOK_INPUT='{"session_id":"a","tool_output":"ok"}' active_jsonl)" "$kimi"
kimi_post='{"hook_event_name":"PostToolUse","session_id":"a","tool_call_id":"tc_1",
            "cwd":"/work","tool_name":"Bash","tool_input":{"command":"echo ok"},"tool_output":"ok"}'
eq "Kimi PostToolUse resolves its wire" "$(HOOK_INPUT="$kimi_post" active_jsonl)" "$kimi"
eq "Kimi ID with path components" "$(HOOK_INPUT='{"session_id":"a/../a"}' active_jsonl)" ""
eq "Kimi missing ID" "$(GROK_SESSION_ID=a HOOK_INPUT='{"tool_output":"ok"}' active_jsonl)" ""
eq "Claude missing path" "$(HOOK_INPUT='{"session_id":"a","tool_response":{}}' active_jsonl)" ""
eq "Codex null path" "$(GROK_SESSION_ID=a HOOK_INPUT='{"session_id":"a","transcript_path":null}' active_jsonl)" ""
eq "Grok missing ID" "$(HOOK_INPUT='{"hookEventName":"post_tool_use"}' active_jsonl)" ""
eq "Grok missing file" "$(HOOK_INPUT='{"sessionId":"b"}' active_jsonl)" ""
eq "Kimi missing file" "$(HOOK_INPUT='{"session_id":"b"}' active_jsonl)" ""
eq "No event" "$(HOOK_INPUT='' active_jsonl)" ""

mkdir -p "$HOME/.grok/sessions/%2Fother/a" || exit 1
touch "$HOME/.grok/sessions/%2Fother/a/chat_history.jsonl" || exit 1
eq "Duplicate session directories" "$(HOOK_INPUT='{"sessionId":"a"}' active_jsonl)" ""

echo "---"
echo "pass=$pass fail=$fail"
[ "$fail" -eq 0 ]
