#!/bin/bash
# Shared utilities for Claude Code, Codex, Kimi, Grok and Antigravity CLI.
#
# Codex compat: set HOOK_INPUT="$(cat)" at the top of each hook script before
# calling any lib function. lib functions prefer HOOK_INPUT over stdin so that
# stdin is not consumed twice across multiple calls (e.g. parse_tool_output +
# active_jsonl in the same script). Hooks that don't set HOOK_INPUT fall back
# to reading stdin directly (backward-compatible with older Claude Code style).
#
# Kimi compat (gh #54, harness-kimi native hooks): Kimi Code CLI >= 0.28 has a
# native hook API whose payload is already Claude-shaped snake_case
# (.tool_input.command, .tool_name, .session_id, .prompt) and which honors the
# same hookSpecificOutput permissionDecision/additionalContext JSON contract
# (verified empirically 2026-07-21, including the extra hookEventName field).
# Only two deltas need absorbing here: PostToolUse carries the result as a plain
# string under .tool_output (not .tool_response), and there is no transcript_path
# — the session log is ~/.kimi-code/sessions/<wd>/<session_id>/agents/main/wire.jsonl.
#
# Grok compat (gh #55, harness-grok): Grok delivers a different payload shape —
# tool input under `.toolInput` (camelCase) not `.tool_input`, tool name under
# `.toolName` (= run_terminal_command/read_file/search_replace) not `.tool_name`,
# and a PreToolUse deny is `{"decision":"deny","reason":...}` on stdout instead
# of `hookSpecificOutput.permissionDecision`. Grok also has no `transcript_path`;
# it injects GROK_SESSION_ID + GROK_WORKSPACE_ROOT and stores the transcript at
# ~/.grok/sessions/<pct-encoded-workspace>/<sessionId>/chat_history.jsonl. The
# parse_* / emit_deny / active_jsonl helpers below absorb all three differences so
# the hook scripts stay CLI-agnostic. Without this, a Grok payload slips past the
# named-field jq and the guard silently passes (fail-open) — the exact defect the
# harness-grok port closes.

_h_hooks_dir=$(dirname "${BASH_SOURCE[0]}")
if declare -F h_date_parse >/dev/null; then
    : # temporal_anchor.sh already loaded its portable helpers
elif [[ -f "$_h_hooks_dir/../lib/portable.sh" ]]; then
    source "$_h_hooks_dir/../lib/portable.sh"
elif [[ -f "$_h_hooks_dir/portable.sh" ]]; then
    source "$_h_hooks_dir/portable.sh"
fi
unset _h_hooks_dir

# Keep filesystem scans bounded even on macOS without Homebrew.
if ! command -v timeout >/dev/null 2>&1; then
    if command -v gtimeout >/dev/null 2>&1; then
        timeout() { gtimeout "$@"; }
    elif declare -F h_timeout >/dev/null; then
        timeout() { h_timeout "$@"; }
    fi
fi
# A hooks-only copy (README manual install) has no portable.sh.
if ! declare -F h_timeout >/dev/null && command -v timeout >/dev/null 2>&1; then
    h_timeout() { timeout "$@"; }
fi

CLAUDE_HOME="$HOME/.claude"
STATE_DIR="$CLAUDE_HOME/state"
LOG_DIR="$CLAUDE_HOME/state/hook_logs"
mkdir -p "$STATE_DIR" "$LOG_DIR"

# agy runs hooks from the installed plugin directory. Grok also uses
# hookEventName, so that key alone is not an agy discriminator.
is_agy_hook() {
    [ -n "${ANTIGRAVITY_CONVERSATION_ID:-}" ] && return 0
    case "${HOOK_INPUT:-}" in
        *'"toolCall"'*|*'"hookEventName"'*)
            printf '%s' "$HOOK_INPUT" | jq -e '
                has("toolCall") or (has("conversationId") and has("hookEventName"))
            ' >/dev/null 2>&1 ;;
        *) return 1 ;;
    esac
}

# ----------------------------------------
# Active session jsonl path resolver
# ----------------------------------------
# Prefers transcript_path from hook JSON context (works for both Claude Code and
# Codex). For Grok, which has no transcript_path, resolves the session's
# chat_history.jsonl by its unique sessionId. For Kimi, resolves the session's
# wire.jsonl by its session_id (== the session directory name). Falls back to
# scanning ~/.claude/projects/ for Claude Code sessions that don't set HOOK_INPUT.
active_jsonl() {
    if [ -n "${HOOK_INPUT:-}" ]; then
        local tp
        tp=$(printf '%s' "$HOOK_INPUT" | jq -r '.transcript_path // .transcriptPath // empty' 2>/dev/null)
        if [ -n "$tp" ] && [ -f "$tp" ]; then
            # Claude sends the parent transcript for a subagent's tool call, but
            # the call is recorded in the subagent's own file.
            local agent
            agent=$(printf '%s' "$HOOK_INPUT" | jq -r '.agent_id // empty' 2>/dev/null)
            if [[ "$agent" =~ ^[A-Za-z0-9_-]+$ ]] \
                && [ -f "${tp%.jsonl}/subagents/agent-$agent.jsonl" ]; then
                tp="${tp%.jsonl}/subagents/agent-$agent.jsonl"
            fi
            echo "$tp"
            return 0
        fi
    fi
    # A missing agy transcript must never redirect a scrub to a Claude session.
    is_agy_hook && return 0
    # Kimi: transcript lives at $KIMI_CODE_HOME/sessions/<wd>/<session_id>/
    # agents/main/wire.jsonl. The payload's .session_id is the session directory
    # name (verified 2026-07-21), so we glob it across workspace dirs rather than
    # re-deriving Kimi's wd_<name>_<hash> encoding.
    if [ -n "${HOOK_INPUT:-}" ]; then
        local ksid kj
        ksid=$(printf '%s' "$HOOK_INPUT" | jq -r '.session_id // empty' 2>/dev/null)
        if [ -n "$ksid" ]; then
            kj=$(ls -t "${KIMI_CODE_HOME:-$HOME/.kimi-code}"/sessions/*/"$ksid"/agents/main/wire.jsonl 2>/dev/null | head -1)
            [ -n "$kj" ] && { echo "$kj"; return 0; }
        fi
    fi
    # Grok: transcript lives at ~/.grok/sessions/<pct-encoded-workspace>/<sid>/
    # chat_history.jsonl. The sessionId is a UUID (globally unique), so we glob it
    # across the percent-encoded workspace dirs rather than re-deriving Grok's path
    # encoding — robust to whatever quote()-variant Grok uses. sid comes from the
    # runner-injected GROK_SESSION_ID env, or the payload's .sessionId as fallback.
    local sid="${GROK_SESSION_ID:-}"
    if [ -z "$sid" ] && [ -n "${HOOK_INPUT:-}" ]; then
        sid=$(printf '%s' "$HOOK_INPUT" | jq -r '.sessionId // empty' 2>/dev/null)
    fi
    if [ -n "$sid" ]; then
        local gj
        gj=$(ls -t "$HOME"/.grok/sessions/*/"$sid"/chat_history.jsonl 2>/dev/null | head -1)
        [ -n "$gj" ] && { echo "$gj"; return 0; }
    fi
    ls -t "$CLAUDE_HOME"/projects/*/[a-z0-9-]*.jsonl 2>/dev/null | head -1
}

# ----------------------------------------
# Tool-input field parsers (snake_case, Grok camelCase, agy toolCall.args)
# ----------------------------------------
# Read HOOK_INPUT (preferred) or stdin, once. Never export a whole file write
# as an environment variable: it can exceed the system's per-argument limit.
# jq 1.7 rejects a whole payload over one lone surrogate escape, which made the
# scrubbers skip the scan (#417). Python accepts it: replace each with U+FFFD and
# leave pairs and escaped backslashes alone.
normalize_hook_surrogates() {
    [[ "$HOOK_INPUT" == *\\u[dD][89a-fA-F]* ]] || return 0
    local fixed
    fixed=$(printf '%s' "$HOOK_INPUT" | python3 -I -c '
import re, sys
pair = rb"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}"
lone = rb"\\u[dD][89a-fA-F][0-9a-fA-F]{2}"
sys.stdout.buffer.write(re.sub(rb"(\\\\|" + pair + rb")|" + lone,
                               lambda m: m[1] or rb"\ufffd", sys.stdin.buffer.read()))
') && [ -n "$fixed" ] && HOOK_INPUT="$fixed"
    return 0
}

_hook_input() {
    if [ -n "${HOOK_INPUT:-}" ]; then printf '%s' "$HOOK_INPUT"; else cat; fi
}

read_guard_input() {
    local label="$1" limit=4194304 bytes
    if ! HOOK_INPUT=$(head -c $((limit + 1))); then
        refuse_tool "$label input acquisition failed; refusing tool execution"
    fi
    bytes=$(LC_ALL=C printf '%s' "$HOOK_INPUT" | wc -c)
    if [ "$bytes" -gt "$limit" ]; then
        refuse_tool "$label input exceeds size limit; refusing tool execution"
    fi
    if [ -z "$HOOK_INPUT" ] || ! printf '%s' "$HOOK_INPUT" \
        | jq -e -s 'length == 1 and (.[0] | type == "object")' >/dev/null 2>&1; then
        refuse_tool "$label input validation failed; refusing tool execution"
    fi
}

# A run_command can specify Cwd separately from the conversation's cwd.
# A sentinel preserves trailing newlines in a directory name.
parse_tool_cwd() {
    local value
    value=$(_hook_input | jq -j '
        (.cwd // "") as $base | (.toolCall.args.Cwd // "") as $dir |
        (if $dir == "" then $base
         elif ($dir | startswith("/")) or $base == "" then $dir
         else $base + "/" + $dir end) + "x"
    ' 2>/dev/null) || return 1
    CWD="${value%x}"
}

parse_tool_command() {
    _hook_input | jq -r '.tool_input.command // .toolInput.command // .toolCall.args.CommandLine // empty' 2>/dev/null
}

parse_tool_command_strict() {
    _hook_input | jq -r '
        [.tool_input.command, .toolInput.command, .toolCall.args.CommandLine] as $values
        | if any($values[]; . != null and type != "string")
          then error("command alias has a non-string value")
          else
            ($values
             | map(select(type == "string" and test("[^[:space:]]")))
             | unique) as $commands
            | if ($commands | length) > 1
              then error("conflicting non-empty command aliases")
              elif has("toolCall") and (.toolCall.args.CommandLine == null or ($commands | length) == 0)
              then error("missing agy command")
              else $commands[0] // empty
              end
          end' 2>/dev/null
}

parse_tool_name() {
    _hook_input | jq -r '
        .tool_use_name // .tool_name // .toolName // .payload.name //
        (.toolCall.name | strings | {
            run_command:"Bash", view_file:"Read", read_file:"Read", grep_search:"Grep",
            write_to_file:"Write", write_file:"Write", replace_file_content:"Edit", edit_file:"Edit"
        }[.] // .) // empty' 2>/dev/null
}

# Read/Write/Edit target path. Grok's read_file uses `.path`; search_replace and
# Claude Read/Write use `file_path`. agy 1.6 uses Path and also converts legacy matchers.
parse_tool_file_path() {
    _parse_tool_file_path false
}

parse_tool_file_path_strict() {
    _parse_tool_file_path true
}

_parse_tool_file_path() {
    _hook_input | jq -r --argjson strict "$1" '
        [
            .tool_input.file_path, .tool_input.path, .tool_input.file, .tool_input.uri,
            .toolInput.file_path, .toolInput.path, .toolInput.file, .toolInput.uri,
            .path, .file_path, .file, .uri,
            .toolCall.args.Path, .toolCall.args.AbsolutePath, .toolCall.args.TargetFile, .toolCall.args.SearchPath
        ] as $values
        | if $strict and any($values[]; . != null and type != "string")
          then error("path alias has a non-string value")
          else
            ($values | map(select(type == "string" and test("[^[:space:]]")))) as $paths
            | if $strict and ($paths | unique | length) > 1
              then error("conflicting non-empty path aliases")
              elif $strict and has("toolCall") and .toolCall.name != "grep_search" and ($paths | length) == 0
              then error("missing agy path")
              else $paths[0] // empty
              end
          end' 2>/dev/null
}

# Write/Edit content or replacement text: `.content` (Write) or `.new_string`
# (Edit/search_replace), in either snake_case or camelCase.
parse_tool_content() {
    _hook_input | jq -r '
        if .toolCall.name == "edit_file" or .toolCall.name == "replace_file_content" then
            (.toolCall.args.Replacement // .toolCall.args.ReplacementContent) |
                if type == "string" then . else error("invalid agy replacement") end
        elif .toolCall.name == "write_file" or .toolCall.name == "write_to_file" then
            (.toolCall.args.Content // .toolCall.args.CodeContent) |
                if type == "string" then . else error("invalid agy content") end
        else
            .tool_input.content // .toolInput.content // .tool_input.new_string // .toolInput.new_string //
            .tool_input.patch // .toolInput.patch // .tool_input.input // .toolInput.input // .payload.input // .input //
            (if .tool_name == "apply_patch" then .tool_input.command // empty else empty end)
        end' 2>/dev/null
}

# The agy envelope carries lastUserInput as well as the complete file.
read_write_guard_input() {
    if [ -n "${ANTIGRAVITY_CONVERSATION_ID:-}" ]; then
        read_guard_input "file write guard"
    else
        HOOK_INPUT=$(head -c "$1" || true)
    fi
    if is_agy_hook; then
        if ! tool=$(parse_tool_name) || ! file_path=$(parse_tool_file_path_strict) ||
           ! content=$(parse_tool_content) || [[ "$tool" != Write && "$tool" != Edit ]]; then
            emit_deny "Invalid file write guard input."
        fi
    fi
}

# ----------------------------------------
# PreToolUse deny — CLI-aware output shape
# ----------------------------------------
# Claude Code + Codex read `hookSpecificOutput.permissionDecision == "deny"`.
# Grok and agy read a top-level `{"decision":"deny","reason":...}` and ignore
# hookSpecificOutput. We DETECT Grok via its runner-injected env (GROK_SESSION_ID /
# GROK_HOOK_EVENT are set on EVERY Grok hook process, including Claude-compat ones)
# and emit exactly the one shape that CLI honors — so Claude/Codex output stays
# byte-identical to before (zero regression) and Grok gets a shape it can act on.
# Emitting BOTH as two JSON objects was rejected: Claude parses stdout as a single
# JSON document and a second object would break its parse → fail-open on deny.
# Terminal: prints the decision and exits 0 (Grok honors a stdout deny regardless
# of exit code; Claude/Codex expect exit 0 with the JSON). A deny is always the
# end of a hook's logic, so callers need no separate exit.
emit_deny() {
    local msg="$1" payload
    if is_agy_hook; then
        # User hooks in agy fail open on exit 2, including serializer failures.
        if ! payload=$(jq -cn --arg r "$msg" '{decision:"deny",reason:$r}') || [ -z "$payload" ]; then
            payload='{"decision":"deny","reason":"Harness could not serialize the guard decision."}'
        fi
    elif [ -n "${GROK_SESSION_ID:-}${GROK_HOOK_EVENT:-}" ]; then
        payload=$(jq -n --arg r "$msg" '{"decision":"deny","reason":$r}') || {
            printf '%s\n' "harness hook deny serialization failed; refusing tool execution" >&2
            exit 2
        }
    else
        payload=$(jq -n --arg msg "$msg" '{
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": $msg
            }
        }') || {
            printf '%s\n' "harness hook deny serialization failed; refusing tool execution" >&2
            exit 2
        }
    fi
    [ -n "$payload" ] || {
        printf '%s\n' "harness hook deny serialization produced no decision; refusing tool execution" >&2
        exit 2
    }
    printf '%s\n' "$payload"
    exit 0
}

# Preserve the existing stderr + status 2 contract on other hosts.
refuse_tool() {
    if is_agy_hook; then emit_deny "$1"; fi
    printf '%s\n' "$1" >&2
    exit 2
}

# ----------------------------------------
# Parse user prompt from hook stdin (UserPromptSubmit, SessionStart, etc.)
# ----------------------------------------
parse_prompt() {
    local input
    if [ -n "${HOOK_INPUT:-}" ]; then
        input="$HOOK_INPUT"
    else
        input=$(cat)
    fi
    printf '%s' "$input" | jq -r '.prompt // .userPrompt // .user_prompt // .input // .content // .message // .lastUserInput // empty' 2>/dev/null \
        | sed 's/^[[:space:]]*//;s/[[:space:]]*$//'
}

# Parse tool output from PostToolUse or PostToolUseFailure hook stdin.
#
# Shape-agnostic (issue #7): the named-field extraction below handles the
# success-shaped tool_response (clean per-field text, real newlines — best for
# the keyword/YAML scanners). But exit-non-zero Bash calls deliver the output in
# an *error-wrapped* tool_response whose payload lives under a different field
# (or carries it as a bare string), so named-field extraction returns empty and
# the whole scan silently skips. The trailing `tostring` fallback serializes the
# ENTIRE tool_response regardless of shape, so any leaked credential text is
# still surfaced to the scanner. Redundant with the named fields on success
# (harmless — grep just matches twice); load-bearing on failure.
parse_tool_output() {
    local input
    if [ -n "${HOOK_INPUT:-}" ]; then
        input="$HOOK_INPUT"
    else
        input=$(cat)
    fi
    # The `?` after each index suppresses jq's "cannot index string with X" error
    # when tool_response is a bare string (an error-wrapped shape) — without it the
    # whole filter aborts before the tostring fallback runs.
    # Grok compat (gh #55): Grok's PostToolUse carries the result under camelCase
    # `.toolResponse` (or `.toolOutput`). We add those alternates + a tostring
    # fallback so a Grok-shaped result is scanned too; the trailing tostring on each
    # container serializes whatever shape survives so no leak silently escapes.
    # Kimi compat (gh #54): Kimi's PostToolUse carries the result as a plain string
    # under `.tool_output`; tostring keeps it forward-compatible if it ever becomes
    # a structured object.
    printf '%s' "$input" | jq -r '
        (.tool_response.stdout? // empty),
        (.tool_response.stderr? // empty),
        (.tool_response.output? // empty),
        (.tool_response.content? // empty),
        (.tool_response | select(. != null) | tostring),
        ((.tool_output? // empty) | if type == "string" then . else tostring end),
        (.toolResponse.stdout? // empty),
        (.toolResponse.stderr? // empty),
        (.toolResponse.output? // empty),
        (.toolResponse.content? // empty),
        (.toolResponse | select(. != null) | tostring),
        (.toolOutput? // empty),
        (select(.hook_event_name == "PostToolUseFailure" or
                (has("toolCall") and .hookEventName == "PostToolUse")) | .error? | strings)
    ' 2>/dev/null
}

# ----------------------------------------
# Emit hookSpecificOutput JSON (for context injection or blocking)
# ----------------------------------------
emit_context() {
    local event="$1" content="$2"
    if is_agy_hook; then
        case "$event" in
            SessionStart|PreInvocation|PostInvocation)
                jq -cn --arg ctx "$content" '{injectSteps:[{systemMessage:{systemMessage:$ctx}}]}' ;;
            PreToolUse)
                # Advisory only. Never grant permission or overwrite tool arguments.
                jq -cn --arg ctx "$content" '{reason:$ctx}' ;;
            PostToolUse)
                # Only the scrubber calls this on a detected leak.
                jq -cn --arg ctx "$content" '{overwriteResult:$ctx}' ;;
        esac
        return
    fi
    jq -n --arg ctx "$content" --arg ev "$event" '{
        "hookSpecificOutput": {
            "hookEventName": $ev,
            "additionalContext": $ctx
        }
    }'
}

# ----------------------------------------
# Log hook events for debug + audit
# ----------------------------------------
hook_log() {
    local hook_name="$1"
    shift
    local msg="$*"
    echo "[$(date +%F_%T)] [$hook_name] $msg" >> "$LOG_DIR/hooks.log"
}

# ----------------------------------------
# Source-trust classification for credential-leak autorotation (gh #41).
# Echoes: trusted | untrusted | ambiguous  for a given producing command.
# AUTO-rotation is ALLOWLIST-based: "trusted" requires a SINGLE (no chain/subshell/
# backtick) command whose LEADING verb is a positively-identified local credential
# op (leading-token parse, NOT substring — so `echo pg_dump` or an appended
# `; sops ...` cannot forge trust). "untrusted" is an advisory denylist of external
# fetchers (incomplete by nature — NOT load-bearing; it only yields a clearer
# escalate). Everything else is "ambiguous" -> human-ack gated. The load-bearing
# guarantee is: an evasive external fetch (python/node/openssl/base64) is NOT a
# trusted-op, so it lands in ambiguous and NEVER auto-rotates. (codex #41 REJECT.)
classify_leak_trust() {
    local cmd="$1" work v0 var
    # inert PG connection env vars that are safe to precede a trusted verb. Anything
    # else (PATH=, LD_PRELOAD=, DYLD_*, BASH_ENV, ENV, IFS, PYTHONPATH, ...) can
    # re-route or hijack the bare verb -> NOT trusted (codex #41 round-3 CRITICAL).
    # inert = does NOT redirect the connection or alter TLS trust (codex #41 round-4:
    # PGHOST/PGPORT/PGUSER/PGDATABASE/PGSSL* can point the trusted binary at an
    # attacker endpoint, so they are NOT inert and are excluded).
    local INERT='^(PGPASSWORD|PGAPPNAME|PGCLIENTENCODING|PGCONNECT_TIMEOUT)$'
    # (1) UNTRUSTED denylist — ADVISORY only (incomplete by nature, NOT load-bearing).
    if printf '%s' "$cmd" | grep -qiE '(^|[^a-z])(curl|wget|ncat|nc|ssh|scp|sftp|rsync|telnet|ftp|aria2c|httpie|http|fetch)([^a-z]|$)|openssl[[:space:]]+s_client|https?://|ftp://|gh[[:space:]]+api[[:space:]]|/mailbox/|[^a-z]\.jsonl([^a-z]|$)|/\.claude/projects/'; then
        echo untrusted; return
    fi
    # (2) Any chaining / command-substitution / PROCESS SUBSTITUTION / backtick makes
    #     the command non-single -> cannot attribute the DSN -> ambiguous. (codex #41
    #     CRIT: `<( )`/`>( )` run arbitrary children and were previously missed.)
    if printf '%s' "$cmd" | grep -qE '(\|\||&&|[;|&`]|\$\(|<\(|>\()'; then
        echo ambiguous; return
    fi
    work=$(printf '%s' "$cmd" | sed -E 's/^[[:space:]]+//')
    # strip a leading bare `env` (reject `env` with any option: -i/-S/-u/...)
    if printf '%s' "$work" | grep -qE '^env([[:space:]]|$)'; then
        work=$(printf '%s' "$work" | sed -E 's/^env[[:space:]]+//')
        printf '%s' "$work" | grep -qE '^-' && { echo ambiguous; return; }
    fi
    # consume leading VAR=val assignments; EACH must be an inert PG var, else ambiguous
    while printf '%s' "$work" | grep -qE '^[A-Za-z_][A-Za-z0-9_]*='; do
        var=$(printf '%s' "$work" | sed -E 's/^([A-Za-z_][A-Za-z0-9_]*)=.*/\1/')
        printf '%s' "$var" | grep -qE "$INERT" || { echo ambiguous; return; }
        work=$(printf '%s' "$work" | sed -E 's/^[A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*[[:space:]]*//')
    done
    v0=$(printf '%s' "$work" | awk '{print $1}')   # RAW (no basename) — reject path masquerade (./pg_dump, /tmp/pg_dump)
    # pg_dump/pg_dumpall trusted ONLY when NO arg can route the connection to an
    # attacker DB (codex #41 r4/r5: -h/-p/-U/-d in spaced OR attached form (-hx),
    # libpq conninfo key=value (host=/service=/dbname=...), and URIs all redirect).
    # Principled (not form-by-form): reject ANY '=' token, ANY '://', any long
    # connection opt, and any SHORT-opt token that CONTAINS a connection letter
    # anywhere in a cluster (codex #41 r6: `-vh127` parses as -v -h127). Only a
    # bareword positional dbname + safe spaced flags survive -> ambient local conn.
    # long opts: pg_dump accepts UNIQUE PREFIXES (codex #41 r7: --hos==--host), so
    # match any prefix of host/port/username/dbname. The nested optionals keep
    # --data-only (--da...) distinct from --dbname (--db...). short opts: any cluster
    # containing a connection letter. Plus any '=' (conninfo/=forms) and any '://'.
    local CONN_OVERRIDE='=|://|(^|[[:space:]])--(h(o(s(t)?)?)?|p(o(r(t)?)?)?|u(s(e(r(n(a(m(e)?)?)?)?)?)?)?|d(b(n(a(m(e)?)?)?)?)?)([[:space:]]|=|$)|(^|[[:space:]])-[A-Za-z]*[hpUd]'
    case "$v0" in
        pg_dump|pg_dumpall)
            # PLAIN-TOKEN requirement (codex #41 r9): the classifier sees the RAW
            # string, but bash expands brace `--{h..h}ost`, quotes `--ho"st"`, $VAR,
            # globs, etc. INTO routing args before exec. So a trusted dump must contain
            # ONLY plain token chars — any shell-expansion/metacharacter -> ambiguous.
            printf '%s' "$work" | grep -qE '[^A-Za-z0-9 _./,-]' && { echo ambiguous; return; }
            # ...and even in plain form, no connection-routing flag may appear.
            printf '%s' "$work" | grep -qE "$CONN_OVERRIDE" && { echo ambiguous; return; }
            echo trusted; return ;;
        # NB: `sops exec-env <file> ...` is deliberately NOT trusted (codex #41 r8):
        # the (possibly attacker-selected) secrets file can inject PGHOST/PGSERVICE/
        # PGSSL* routing env that re-points an otherwise-clean pg_dump at attacker
        # data, and the classifier cannot see inside the encrypted file. sops-wrapped
        # dumps therefore fall through to ambiguous -> human-ack.
    esac
    echo ambiguous
}

# ----------------------------------------
# Recent assistant turns from active jsonl
# ----------------------------------------
# Print a file's lines last-first. GNU has tac; BSD/macOS has `tail -r` instead.
reverse_lines() {
    if command -v tac >/dev/null 2>&1; then tac "$1"; else tail -r "$1"; fi
}

recent_assistant_turns() {
    local n="${1:-3}"
    local jsonl
    jsonl=$(active_jsonl)
    [ -z "$jsonl" ] && return 1
    [ ! -f "$jsonl" ] && return 1
    # Claude/Codex: assistant text under .message.content[].text (array of parts).
    # Grok chat_history.jsonl: {"type":"assistant","content":"<string>"} — plain
    # string content. Try the Claude array walk first, then the Grok string.
    # Kimi wire.jsonl: assistant text lives in context.append_loop_event entries as
    # .event{type:"content.part", part:{type:"text", text}} — walk those too.
    reverse_lines "$jsonl" 2>/dev/null \
        | jq -r '(select(.type == "assistant")
                  | (.message.content[]?.text // (.content | select(type == "string")) // empty)),
                 (select(.type == "context.append_loop_event" and .event.type == "content.part" and .event.part.type == "text")
                  | .event.part.text)' 2>/dev/null \
        | head -n "$n"
}
