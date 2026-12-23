#!/bin/bash
# Synthetic Antigravity CLI 1.6 events. Commands are only input to the guards.
set -euo pipefail
plugins="$(cd "$(dirname "$0")/../.." && pwd)"
core="$plugins/harness-core/hooks"
rails="$plugins/harness-rails/hooks"
sandbox=$(mktemp -d)
trap 'rm -r -- "$sandbox"' EXIT
export HOME="$sandbox"
unset ANTIGRAVITY_CONVERSATION_ID GROK_SESSION_ID GROK_HOOK_EVENT
source "$core/lib.sh"

event() {
    jq -cn --arg cwd "$sandbox" --arg name "$1" --argjson args "$2" '{
        hookEventName:"PreToolUse", conversationId:"conversation", cwd:$cwd,
        workspacePaths:[$cwd], transcriptPath:($cwd + "/transcript.jsonl"),
        modelName:"auto", lastUserInput:"test", stepIdx:1,
        toolCall:{name:$name, args:$args, id:"call"}
    }'
}

command_event() {
    event run_command "$(jq -cn --arg line "$1" '{CommandLine:$line, WaitMsBeforeAsync:5000, toolSummary:"test"}')"
}

deny() {
    local actual
    actual=$(bash "$1" <<<"$2")
    [[ "$actual" == '{"decision":"deny","reason":'* ]] &&
        jq -es 'length == 1 and (.[0] | keys == ["decision","reason"] and .decision == "deny" and (.reason | strings | length > 0))' <<<"$actual" >/dev/null ||
        { echo "expected a single agy deny from ${1##*/}" >&2; exit 1; }
}

allow() {
    local actual
    actual=$(bash "$1" <<<"$2")
    [[ -z "$actual" ]] || { echo "unexpected output from ${1##*/}" >&2; exit 1; }
}

blocked=$(command_event 'sops -d /nonexistent/test.enc.yaml')
safe=$(command_event 'echo ok')
deny "$core/bash_command_guard.sh" "$blocked"
allow "$core/bash_command_guard.sh" "$safe"
deny "$core/bash_command_guard.sh" "$(jq '.tool_input.command="echo ok"' <<<"$blocked")"
deny "$core/bash_command_guard.sh" "$(jq '.toolCall.args.CommandLine=42' <<<"$safe")"
deny "$core/credential_file_read_guard.sh" "$(event read_file '{"Path":"/example/.netrc"}')"
deny "$core/credential_file_read_guard.sh" "$(event view_file '{"AbsolutePath":"/example/.netrc"}')"
deny "$core/credential_file_read_guard.sh" "$(event grep_search '{"SearchPath":".","Includes":["*.txt",".netrc"]}')"
deny "$core/credential_file_read_guard.sh" "$(event read_file '{"Path":"README.md","AbsolutePath":"/example/.netrc"}')"
allow "$core/credential_file_read_guard.sh" "$(event read_file '{"Path":"README.md"}')"
ln -s .netrc "$sandbox/notes"
deny "$core/credential_file_read_guard.sh" "$(event read_file '{"Path":"notes"}')"
deny "$core/check_zsh_reserved_vars.sh" "$(event edit_file '{"Path":"script.zsh","Target":"old","Replacement":"status=1"}')"
allow "$core/check_zsh_reserved_vars.sh" "$(event write_file '{"Path":"script.zsh","Content":"exit_code=1"}')"
deny "$core/check_psycopg_placeholders.sh" "$(event write_file '{"Path":"job.py","Content":"cur.execute(\"SET x = %s\", (n,))"}')"
deny "$rails/pipeline_preflight_gate.sh" "$(command_event 'for i in 0 1 2 3; do echo ok & done')"
deny "$rails/phase_review_gate.sh" "$(command_event 'bash scripts/phase5_check.sh')"
allow "$rails/phase_review_gate.sh" "$safe"

git init -q "$sandbox"
git -C "$sandbox" symbolic-ref HEAD refs/heads/main
deny "$core/branch_policy_guard.sh" "$(command_event 'git commit -m example')"
mkdir "$sandbox/sub"
git init -q "$sandbox/sub"
git -C "$sandbox/sub" symbolic-ref HEAD refs/heads/test
allow "$core/branch_policy_guard.sh" "$(command_event 'git commit -m example' | jq '.toolCall.args.Cwd="sub"')"
start=$(jq 'del(.toolCall) | .hookEventName="SessionStart"' <<<"$safe")
bash "$core/temporal_anchor.sh" <<<"$start" |
    jq -e 'keys == ["injectSteps"] and (.injectSteps[0].systemMessage.systemMessage | contains("temporal anchor"))' >/dev/null
[[ -z "$(HOOK_INPUT="$safe" parse_tool_output)" ]]
post=$(jq '.hookEventName="PostToolUse" | .error="exit status 1"' <<<"$safe")
[[ "$(HOOK_INPUT="$post" parse_tool_output)" == "exit status 1" ]]
[[ "$(HOOK_INPUT="$post" emit_context PostToolUse redacted)" == '{"overwriteResult":"redacted"}' ]]
mkdir -p "$sandbox/.claude/projects/test"
touch "$sandbox/.claude/projects/test/other.jsonl"
[[ -z "$(HOOK_INPUT="$post" active_jsonl)" ]]
touch "$sandbox/transcript.jsonl"
[[ "$(HOOK_INPUT="$post" active_jsonl)" == "$sandbox/transcript.jsonl" ]]

# The runtime environment must suffice even when there is no usable input.
export ANTIGRAVITY_CONVERSATION_ID=conversation
deny "$core/bash_command_guard.sh" 'invalid'
deny "$core/bash_command_guard.sh" '{}'
deny "$core/credential_file_read_guard.sh" 'invalid'
[[ "$(emit_deny 'example')" == '{"decision":"deny","reason":"example"}' ]]
echo "agy shell hook checks passed"
