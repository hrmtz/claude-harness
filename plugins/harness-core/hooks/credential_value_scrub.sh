#!/bin/bash
# PostToolUse and PostToolUseFailure: scan tool output for credential value patterns,
# in-place sanitize active jsonl if leak detected.
# Defense in depth #1: catches silent leaks even if Claude doesn't notice.

# Shell functions see HOOK_INPUT directly. Exporting a large event breaks exec.
set +a
export -n HOOK_INPUT OUTPUT input serialized code_input common_input
scan_started=$SECONDS
HOOK_INPUT=$(cat)

HERE=$(dirname "$0")
SCRUBBER="$HERE/credential_value_scrub.py"
FAILED_MSG="⚠️  credential scan FAILED. The scan did not complete and a value may remain in the transcript. Check it before continuing."

# Startup failures can lack Python, jq or the shared helpers. SECONDS is coarse.
log_startup_failure() {
    local logs="$HOME/.claude/state/hook_logs" bytes=unknown LC_ALL=C
    [[ $1 == "no transcript" && -n $OUTPUT ]] && bytes=${#OUTPUT}
    (umask 077; mkdir -p "$logs"
     printf '[credential_value_scrub] scan FAILED: %s elapsed_ms=%d tool_output_bytes=%s transcript_bytes=unknown\n' \
         "$1" "$(((SECONDS - scan_started) * 1000))" "$bytes" >> "$logs/hooks.log")
}

scan_failed() {
    local event=PostToolUse
    log_startup_failure "$1"
    if [[ -n "${ANTIGRAVITY_CONVERSATION_ID:-}" || "$HOOK_INPUT" == *'"toolCall"'* ||
          ( "$HOOK_INPUT" == *'"conversationId"'* && "$HOOK_INPUT" == *'"hookEventName"'* ) ]]; then
        printf '{"overwriteResult":"%s"}\n' "$FAILED_MSG"
    else
        [[ "$HOOK_INPUT" =~ \"hook_event_name\"[[:space:]]*:[[:space:]]*\"PostToolUseFailure\" ||
           "$HOOK_INPUT" =~ \"hookEventName\"[[:space:]]*:[[:space:]]*\"post_tool_use_failure\" ]] &&
            event=PostToolUseFailure
        printf '{"hookSpecificOutput":{"hookEventName":"%s","additionalContext":"%s"}}\n' "$event" "$FAILED_MSG"
    fi
    exit 0
}

emit_scrub_context() {
    local event=PostToolUse
    if _hook_input | jq -e '.hook_event_name == "PostToolUseFailure" or
        .hookEventName == "post_tool_use_failure"' >/dev/null 2>&1; then
        event=PostToolUseFailure
    fi
    emit_context "$event" "$1"
}

if [[ ${1:-} != --scan ]]; then
    command -v jq >/dev/null && command -v python3 >/dev/null || scan_failed "missing jq or python3"
    [ -f "$HERE/lib.sh" ] && source "$HERE/lib.sh" || scan_failed "missing lib.sh"
    normalize_hook_surrogates
    JSONL=$(active_jsonl)

    # Keep earlier notices in the parent even if this scan times out.
    NOTICE=""
    if compgen -G "$HOME/.claude/state/credential_scrub/deferred/*" >/dev/null \
        && ! NOTICE=$(python3 -I "$SCRUBBER" --report "$JSONL"); then
        NOTICE="⚠️  an earlier credential match could not be confirmed as redacted: the deferred transcript rewrite FAILED and the value may still be in $JSONL. Check it before continuing. "
    fi
    if [ -z "$JSONL" ]; then
        OUTPUT=$(parse_tool_output) || scan_failed "cannot parse tool output"
        [ -z "$OUTPUT" ] || scan_failed "no transcript"
        if _hook_input | jq -e '.hookEventName == "post_tool_use_failure" or
            (.hookEventName == "post_tool_use" and has("toolResult"))' >/dev/null 2>&1; then
            scan_failed "no transcript"
        fi
        # The supervisor also checks Kimi's structured failure message.
        [[ "$HOOK_INPUT" == *PostToolUseFailure* ]] || exit 0
    fi

    # The scanner has its own session so it can finish after the CLI's reply deadline.
    MSG=$(printf '%s' "$HOOK_INPUT" | python3 -I "$SCRUBBER" --supervise "$BASH" "$0" "$JSONL") || {
        status=$?
        # The supervisor logs the reason before returning 124.
        [ "$status" -eq 124 ] || log_startup_failure "supervisor_exit exit=$status"
        MSG="$FAILED_MSG"
    }
    [ -z "$NOTICE$MSG" ] || emit_scrub_context "$NOTICE$MSG"
    exit 0
fi

JSONL=$2
source "$HERE/lib.sh" && source "$HERE/credential_patterns.sh" || exit 1
[[ ${3:-} != --rules ]] || normalize_hook_surrogates
command -v grep >/dev/null && command -v sed >/dev/null || exit 1
scan_output() {
    # Only the scanner sees the protected copy. Keep the original for call binding.
    local HOOK_INPUT="$HOOK_INPUT"
    if [[ "$HOOK_INPUT" == *reasoningKey* || "$HOOK_INPUT" == *file-history/* ]]; then
        HOOK_INPUT=$(printf '%s' "$HOOK_INPUT" | python3 -I "$SCRUBBER" --kimi-input) || exit 1
    fi
    OUTPUT=$(parse_tool_output) || exit 1
    [ -n "$OUTPUT" ] || exit 0

    # grep scans one line at a time. Structured results already include their
    # JSON encoding, but plain-string adapters need it for multiline YAML and PEM.
    if [[ "$OUTPUT" == *$'\n'* ]]; then
        serialized=$(printf '%s' "$HOOK_INPUT" | jq -c '
            (.tool_response, .tool_output, .toolResponse, .toolOutput,
             (select(.hook_event_name == "PostToolUseFailure" or
                     (has("toolCall") and .hookEventName == "PostToolUse")) | .error))
            | strings | select(contains("\n"))' 2>/dev/null)
        [ -z "$serialized" ] || OUTPUT+=$'\n'"$serialized"
    fi
}
scan_output

LEAK_DETECTED=0
LEAK_SUMMARY=""
LEAK_PG_ROLES=""   # roles parsed from leaked DSNs (usernames, NOT secrets) for autorotate

# Keep each ERE paired with a compact replacement for short matches (#349).
SCRUB_RULES=()
SCRUB_STATE=done  # done | pending | failed
queue_scrub() {
    SCRUB_RULES+=("$1" "${2:-$1}")
}

run_detached() {
    if declare -F h_detach >/dev/null; then
        h_detach "$@"
    else
        python3 -I -c '
import subprocess, sys
subprocess.Popen(sys.argv[1:], start_new_session=True,
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
' "$@"
    fi || { hook_log "credential_value_scrub" "could not launch ${2##*/}"; return 1; }
}

# Avoid copying a multi-megabyte result once per provider on the common no-hit path.
printf '%s\n' "$OUTPUT" | grep -qE -f <(printf '%s\n' "${PATTERNS[@]%|*}")
if [ "$?" -eq 1 ]; then PATTERNS=(); fi
for entry in "${PATTERNS[@]}"; do
    pattern="${entry%|*}"
    replacement="${entry##*|}"

    # Check if output contains this pattern
    if printf '%s\n' "$OUTPUT" | grep -qE -e "$pattern"; then
        # Allow-list check (gh #13 fix): skip ONLY if EVERY match is a placeholder.
        # The old `head -1` check let a single placeholder poison the whole pattern,
        # so a REAL secret co-occurring with a placeholder escaped scrubbing. Now we
        # skip only when there is no non-placeholder (real) match.
        if ! printf '%s\n' "$OUTPUT" | grep -oE -e "$pattern" | grep -qvE "$ALLOWLIST_REGEX"; then
            continue
        fi

        # A consumed word boundary can be the opening quote of a JSON string.
        compact='<REDACTED>'
        [[ "$pattern" == "$WORD_START"* ]] && compact='\1<REDACTED>'
        queue_scrub "s~${pattern}~${replacement}~g" "s~${pattern}~${compact}~g"
        LEAK_DETECTED=1
        # Log without exposing the value
        prefix=$(echo "$pattern" | head -c 30)
        LEAK_SUMMARY="${LEAK_SUMMARY}\n  - pattern matched: ${prefix}..."
        hook_log "credential_value_scrub" "detected pattern for $JSONL (pattern prefix: ${prefix}...)"

        # Parse role (username) from leaked PG DSNs for autonomous rotation (step 4).
        # Only the role name is extracted — never the password. Handles multi-role leaks.
        case "$pattern" in
            postgresql://*|postgres://*)
                _roles=$(echo "$OUTPUT" | grep -oE "$pattern" \
                    | sed -E 's#^postgres(ql)?://([^:]+):.*#\2#' | sort -u)
                LEAK_PG_ROLES="$LEAK_PG_ROLES $_roles" ;;
        esac
    fi
done

# ----------------------------------------
# Part 2: キーワードベース catch-all
# ----------------------------------------
# Keep exact source/config references intact even beside a real assignment.
# These exceptions apply only to the additional mixed-case label rule.
sep="(${ASSIGNMENT_QUOTE})?${OPTION_SPACE}*[:=]${OPTION_SPACE}*(${ASSIGNMENT_QUOTE})?"
digest='key:[[:blank:]]*[a-f0-9]{40}'
reference=$digest
reference+='|/etc/passwd:[[:blank:]]*[a-zA-Z0-9_-]+:x:[0-9]+:[0-9]+:[^:"\\]*:/[a-zA-Z0-9_./-]*:/[a-zA-Z0-9_./-]+'
reference+='|[a-zA-Z_][a-zA-Z0-9_]*[[:blank:]]*=[[:blank:]]*(process\.env\.[a-zA-Z0-9_]+|[a-zA-Z_][a-zA-Z0-9_.]*\([^()"]*\))'
reference+="|(((total|input|output|cached|completion|prompt)_)?tokens|token_count)${sep}[0-9]+"
reference+="|([a-zA-Z0-9_-]+_name|secretName|token_type)${sep}[a-z]+([-_][a-z]+)+"
reference+="|[a-zA-Z0-9_-]+[_-](file|path|url|endpoint)${sep}"'(/|\.{1,2}/|https?://)[a-zA-Z0-9_./-]+'
# A colon after an indented YAML key identifies a nested mapping. Only
# protect its parent, leaving any assignment on the child line visible.
reference+="|[a-zA-Z0-9_-]+(${ASSIGNMENT_QUOTE})?${OPTION_SPACE}*:${OPTION_SPACE}*"'(\\+[rn])+'
reference+="${ASSIGNMENT_SPACE}(${ASSIGNMENT_QUOTE})?[a-zA-Z0-9_.-]+(${ASSIGNMENT_QUOTE})?${OPTION_SPACE}*:"
# These shapes cannot hold a secret, so they apply to every assignment rule.
# Names of lock, shard and similar keys, holding an integer or a word identifier.
FILE_EXT='\.(json|ya?ml|toml|txt|pem|key|crt|cer|p12|pfx)'
key_suffix='(LOCK|SHARD|PARTITION|SORT|CACHE|lock|shard|partition|sort|cache)_(KEY|key)'
key_name="([a-zA-Z0-9]+_)*$key_suffix"
common="${key_name}(${ASSIGNMENT_QUOTE})?${OPTION_SPACE}*[:=]${OPTION_SPACE}*(-?[0-9][0-9_]{0,25}|0x[0-9a-fA-F]{1,16})"
common+="|${key_name}${sep}[a-z]{1,16}[0-9]{0,3}(_[a-z]{1,16}[0-9]{0,3})+"
# An unquoted attribute of a settings object, in one consistent naming style.
common+='|[a-zA-Z0-9_]+[[:blank:]]*=[[:blank:]]*((self|cls)\._?)?(settings|config|cfg|conf)'
common+='(\.([a-z]+(_[a-z0-9]+)*|[A-Z]+(_[A-Z0-9]+)*|[a-z]+([A-Z][a-z]+)+))+'
# A name field holding a date, alone or inside a lowercase slug.
date='(19|20)[0-9]{2}[-_]?[01][0-9][-_]?[0-3][0-9]([T_-][0-2][0-9][:_-]?[0-5][0-9]([:_-]?[0-5][0-9])?(Z|[+-][0-9]{2}:?[0-9]{2})?)?'
common+="|([a-zA-Z0-9_-]+_(name|NAME)|secretName)${sep}([a-z]+[-_])*${date}([-_][a-z]+)*"
# A file option holding a relative path, or a key/cert option holding any path,
# when the path ends in a known file extension.
common+="|--[a-z-]+-(file|path)=(${ASSIGNMENT_QUOTE})?[a-zA-Z0-9_-]+(/[a-zA-Z0-9_-]+)*${FILE_EXT}"
common+="|--([a-z]+-)*(key|cert)=(${ASSIGNMENT_QUOTE})?(\.{1,2})?(/[a-zA-Z0-9_.-]+)+${FILE_EXT}"
reference+="|$common"
# A date or time name holding exactly one ISO-8601 date and time (#690: AUTH in
# GIT_AUTHOR_DATE). `token = <timestamp>` still matches. Kept out of $common: it is
# protected by its own sed command, since each command must fit on one line of at
# most 2048 bytes for BSD sed.
iso='(19|20)[0-9]{2}-[01][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9](:[0-5][0-9](\.[0-9]{1,9})?)?(Z|[+-][0-9]{2}:?[0-9]{2})?'
time_name='([Dd][Aa][Tt][Ee]|[Tt][Ii][Mm][Ee]([Ss][Tt][Aa][Mm][Pp])?)'
# Only after `=`: every transcript row carries a "timestamp": value, and those rows
# must not reach the costly reference scan.
assign_iso="(${ASSIGNMENT_QUOTE})?${OPTION_SPACE}*=${OPTION_SPACE}*(${ASSIGNMENT_QUOTE})?"
timestamp="[a-zA-Z0-9_-]*${time_name}${assign_iso}${iso}"
# Unquoted calls, including chained schema builders and one level of nested calls.
ident='[a-zA-Z_][a-zA-Z0-9_]*'
field="(${ident}\.)*${ident}${OPTION_SPACE}*"
call="${ident}${OPTION_SPACE}*"'\(([^()]|\([^()]*\))*\)'
code="${field}[:=]${OPTION_SPACE}*(${ident}\.)*${call}(\.${call})*"
# Type annotations require a colon and at least two PascalCase words.
type_name='([A-Z]{1,4}[a-z]{2,}){2,}'
annotation="${field}:${OPTION_SPACE}*$type_name"
# A generic word followed by Options names an options object, e.g. authOptions.
code+="|(${ident}\.)*($SECRET_COMPONENT)Options${OPTION_SPACE}*:${OPTION_SPACE}*$type_name"
# Only numeric settings have a code expression starting with a sign or digit.
quantity='([_-](tokens|TOKENS|count|COUNT|limit|LIMIT)|Tokens|Count|Limit)'
setting="[a-zA-Z0-9_-]*${quantity}"
code+="|($setting|${ASSIGNMENT_QUOTE}$setting${ASSIGNMENT_QUOTE})${OPTION_SPACE}*[:=]${OPTION_SPACE}*"
code+='[+-]?[0-9]+(_[0-9]+)*(\.[0-9]+)?([eE][+-]?[0-9]+)?'
long_number='[+-]?[0-9]([_.eE]?[+-]?[0-9]){12}'
# Every reference needs one of these markers. A path or timestamp alone
# should not trigger the costly BSD regex scans on dense transcript rows.
reference_hint='=[[:blank:]]*[a-zA-Z0-9_]+[.(]|/etc/passwd|[_-](file|path|url|endpoint)|-(key|cert)='
reference_hint+="|\)|:${OPTION_SPACE}*[A-Z]|${quantity}"
reference_hint+='|tokens|token_(count|type)|_(name|NAME)|secretName|:[[:blank:]]*\\[^:=]*:'
# The unanchored hint needs only the suffix. Retrying the optional prefix at every byte is quadratic in GNU sed.
reference_hint+="|$digest|$key_suffix"
reference_hint+="|${time_name}${assign_iso}(19|20)[0-9]{2}-"
printf '%s\n' "$OUTPUT" | grep -qE "$reference_hint"
hint_status=$?
bounded() {
    local start='^|[^a-zA-Z0-9_-]|\\+[nrt]'
    printf '%s' "(${2:-$start})" '(('"$1"')([^a-zA-Z0-9_/+=.:!@%#?-]|$))'
}
# sed reads one record at a time. Mark a reference with a newline, then move
# the break just before its separator and remove it before writing the row.
gap=$'\\\n'
protect_rule() {
    local body="" pattern rule
    for pattern in "$@"; do
        rule="s~$pattern~\1${gap}\2~g;s~\n([^:=]+)([:=])~\1${gap}\2~g"
        # Adjacent references can share the consumed boundary.
        body+="$rule;$rule"$'\n'
        if [[ $pattern == "$annotation" ]]; then
            # Restore sensitive fields before protecting calls and settings.
            body+="s~(${SECRET_LABEL}${OPTION_SPACE}*)\n:~\1:~g"$'\n'
        elif [[ $pattern == "$code" ]]; then
            # Restore the separator at 13 digits across the integer, fraction and exponent.
            body+="s~\n([:=]${OPTION_SPACE}*$long_number)~\1~g"$'\n'
        fi
    done
    printf '\\~%s~{\n%s}' "$reference_hint" "$body"
}
# usage: protected_output INPUT PATTERN... (one grep per pattern keeps each under the
# BSD line limit)
protected_output() {
    local input=$1 pattern
    shift
    if [ "$hint_status" -ne 1 ]; then
        for pattern in "$@"; do
            if printf '%s\n' "$input" | grep -qE "$pattern"; then
                printf '%s\n' "$input" | sed -E "$(protect_rule "$@")" && return
            fi
        done
    fi
    printf '%s\n' "$input"
}
# Start at a code boundary or a tool field, never inside another assignment's value.
code_start='^|^"|[(,;{[]|\\+[nrt]|[a-zA-Z0-9_][[:blank:]]'
for key in stdout stderr output content text command result; do
    code_start+="|\"$key\":[[:blank:]]*\""
done
annotation=$(bounded "${OPTION_SPACE}*$annotation" "$code_start")
code=$(bounded "${OPTION_SPACE}*($code)" "$code_start")
code_input=$(protected_output "$OUTPUT" "$annotation" "$code")
# Protected separators now start a line. Skip the larger patterns if none remain.
if [[ $code_input != "$OUTPUT" ]]; then
    printf '%s\n' "$code_input" | grep -qE '.[:=]'
    hint_status=$?
fi
common=$(bounded "$common")
timestamp=$(bounded "$timestamp")
common_rule=$(protect_rule "$annotation" "$code" "$common" "$timestamp")
common_input=$(protected_output "$code_input" "$common" "$timestamp")
# Provider rules run first. Skip all assignment scans on rows without a
# credential word or mysql (the -p form), including the reference checks.
assignment_gate="\\~$SECRET_WORD|$SECRET_COMPONENT|mysql~!b"$'\n'
for prefix in "${ASSIGNMENT_PREFIXES[@]}"; do
    safe="$ALLOWLIST_REGEX" protect="$common_rule" input="$common_input"
    if [ "$prefix" = "$LABEL_PREFIX" ]; then
        safe='placeholder|changeme|example[0-9]+$|YOUR_|dummy|test-token'
        reference=$(bounded "$reference")
        protect=$(protect_rule "$annotation" "$code" "$reference" "$timestamp")
        input=$(protected_output "$code_input" "$reference" "$timestamp")
    fi
    if printf '%s\n' "$input" | grep -oE -e "${prefix}${VALUE_PATTERN}" | grep -qvE "$safe"; then
        queue_scrub "${assignment_gate}$protect;s~(${prefix})${VALUE_PATTERN}~\1<REDACTED>~g;s~\n~~g"
        assignment_gate=
        LEAK_DETECTED=1
        LEAK_SUMMARY="${LEAK_SUMMARY}\n  - pattern matched: credential assignment"
        hook_log "credential_value_scrub" "detected credential assignment for $JSONL"
    fi
done

if [[ ${3:-} == --rules ]]; then
    # A recheck needs the same filters, without repeating rotation or issue filing.
    [ "$LEAK_DETECTED" -eq 0 ] || printf '%s\0' "${SCRUB_RULES[@]}"
    exit 0
fi

if [ "$LEAK_DETECTED" -eq 1 ]; then
    SESSION_ID=$(printf '%s' "$HOOK_INPUT" | jq -r '.session_id // .sessionId // .conversationId // empty' 2>/dev/null)
    TOOL_ID=$(printf '%s' "$HOOK_INPUT" | jq -r '
        first((.tool_use_id, .toolUseId, .tool_call_id, .toolCallId) | strings | select(length > 0))' 2>/dev/null)
    FOLLOWUP="$(dirname "$0")/credential_leak_followup.sh"
    export LEAK_SOURCE="value_scrub" LEAK_TRANSCRIPT="$JSONL" LEAK_SESSION_ID="$SESSION_ID"
    LEAK_DETAIL="$(printf '%b' "$LEAK_SUMMARY" | tr '\n' ' ' | sed 's/  */ /g')"
    export LEAK_DETAIL

    if [ -n "$TOOL_ID" ] && [[ ${3:-} != --kimi ]]; then
        python3 -I "$SCRUBBER" --pending "$TOOL_ID" "$JSONL"
        [ "$?" -ne 3 ] || SCRUB_STATE=pending
    fi
    if [[ ${3:-} == --kimi ]]; then
        printf '%s' "$HOOK_INPUT" | python3 -I "$SCRUBBER" --kimi "$TOOL_ID" "$JSONL" "${SCRUB_RULES[@]}" \
            || SCRUB_STATE=failed
    elif [ "$SCRUB_STATE" = pending ]; then
        # The CLI writes this result only after its hooks return (#450). Start the
        # detached pass first: it survives a hook timeout, redacts the result, then
        # runs the follow-up with the outcome. Earlier echoes are redacted right now.
        # This call's output goes to the pass on a pipe, never in argv or a file (#698).
        printf '%s' "$OUTPUT" | python3 -I -c '
import subprocess, sys
data = sys.stdin.buffer.read()
child = subprocess.Popen(sys.argv[1:], start_new_session=True, stdin=subprocess.PIPE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
child.stdin.write(data)
child.stdin.close()
' python3 -I "$SCRUBBER" --deferred "$TOOL_ID" "$JSONL" "${SCRUB_RULES[@]}" \
            || { hook_log "credential_value_scrub" "could not launch the deferred pass"; SCRUB_STATE=failed; }
        python3 -I "$SCRUBBER" --now "$TOOL_ID" "$JSONL" "${SCRUB_RULES[@]}" 2>/dev/null
    else
        python3 -I "$SCRUBBER" ${TOOL_ID:+--result "$TOOL_ID"} "$JSONL" "${SCRUB_RULES[@]}" \
            || SCRUB_STATE=failed
    fi

    # Step 2 (issue) — detach so gh latency never blocks the hook.
    if [ "$SCRUB_STATE" != pending ] && [ -f "$FOLLOWUP" ]; then
        replacements=see-log
        if [ "$SCRUB_STATE" = failed ]; then
            replacements=unconfirmed
            LEAK_DETAIL="rewrite unconfirmed: $LEAK_DETAIL"
        fi
        LEAK_REPLACED="$replacements" run_detached bash "$FOLLOWUP"
    fi

    # Step 4 (rotate) — SOURCE-TRUST gated (gh #41 refine, supersedes the blanket
    # human-ack which killed autonomous response). The self-DoS root is not "auto"
    # but the TRIGGER SOURCE: a DSN-shaped string in attacker-controllable output
    # (curl/WebFetch/MCP response, peer mailbox body, transcript) must never auto-
    # rotate the configured backend. We classify the PRODUCING COMMAND's trust here and pass
    # it to autorotate, which hard-blocks untrusted sources, auto-rotates trusted
    # ones, and falls back to a human-ack only for ambiguous sources.
    # Source-trust classification (gh #41, shared lib fn). AUTO requires a
    # positively-identified trusted-op (allowlist); untrusted/ambiguous never auto
    # without a human ack — so a denylist-evading external fetch cannot reach auto.
    LEAK_TRUST=untrusted
    case "$(parse_tool_name)" in
        Bash|run_terminal_command|exec_command|shell_command)
            CMD_TEXT=$(parse_tool_command_strict)
            LEAK_TRUST=$(classify_leak_trust "$CMD_TEXT") ;;
    esac
    AUTOROTATE="$(dirname "$0")/autorotate_leaked_cred.sh"
    if [ -f "$AUTOROTATE" ]; then
        for r in $(printf '%s' "$LEAK_PG_ROLES" | tr ' ' '\n' | sort -u); do
            [ -z "$r" ] && continue
            LEAK_ROLE="$r" LEAK_CLASS="pg_dsn" LEAK_SESSION_ID="$SESSION_ID" \
            LEAK_TRUST="$LEAK_TRUST" \
                run_detached bash "$AUTOROTATE"
        done
    fi

    # Step 3 (resume) — terse context: the leak is ALREADY neutralized + logged,
    # so Claude should keep going rather than stop to do manual cleanup.
    LOCAL_ISSUE_REPO_FILE="$HOME/.claude/config/credential-leak-issue-repo"
    LOCAL_ISSUE_REPO=""
    if [ -f "$LOCAL_ISSUE_REPO_FILE" ] && [ ! -L "$LOCAL_ISSUE_REPO_FILE" ]; then
        # 行末の違いで判定が割れないよう、他 2 つの reader と同じ扱いにする。
        # read は改行なし EOF で値を入れたうえで非ゼロを返すため、戻り値で分岐すると
        # 読めた値を捨ててしまう。判定は slug の regex に任せる。
        IFS= read -r LOCAL_ISSUE_REPO < "$LOCAL_ISSUE_REPO_FILE" || :
        LOCAL_ISSUE_REPO="${LOCAL_ISSUE_REPO%$'\r'}"
        printf '%s' "$LOCAL_ISSUE_REPO" | grep -qE '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$' || LOCAL_ISSUE_REPO=""
    fi
    ISSUE_REPO=""
    if [ "${HARNESS_CREDENTIAL_LEAK_ISSUES:-0}" = "1" ] && [ -n "${CREDENTIAL_LEAK_ISSUE_REPO:-}" ]; then
        ISSUE_REPO="$CREDENTIAL_LEAK_ISSUE_REPO"
    elif [ -n "$LOCAL_ISSUE_REPO" ]; then
        ISSUE_REPO="$LOCAL_ISSUE_REPO"
    fi
    if [ -n "$ISSUE_REPO" ]; then
        LAST_ISSUE_REF=$(cat "$HOME/.claude/state/credential_scrub/last_issue" 2>/dev/null)
        ISSUE_REF=""
        case "$LAST_ISSUE_REF" in
            "${ISSUE_REPO}#"*) ISSUE_REF=" (tracked in ${LAST_ISSUE_REF})" ;;
        esac
        INCIDENT_STATUS="incident recorded locally; incident issue filing is enabled${ISSUE_REF}"
    else
        INCIDENT_STATUS="incident recorded in the local append-only log; incident issue filing is disabled"
    fi
    if [ -n "${HARNESS_AUTOROTATE_SCRIPT:-}" ] && [ -f "${HARNESS_AUTOROTATE_SCRIPT:-}" ]; then
        ROTATION_STATUS="rotation is SOURCE-TRUST gated — a trusted-source leak auto-rotates, an untrusted-source one (external fetch / mailbox / transcript) is REFUSED, an ambiguous one awaits a human ack"
    else
        ROTATION_STATUS="autorotation is disabled; set HARNESS_AUTOROTATE_SCRIPT to an audited runbook to enable SOURCE-TRUST-gated rotation"
    fi
    case "$SCRUB_STATE" in
    failed)
        hook_log "credential_value_scrub" "in-place rewrite FAILED for $JSONL"
        MSG="⚠️  credential leak detected but the in-place transcript rewrite FAILED: the value may still be in $JSONL. Stop and scrub it manually before continuing; ${INCIDENT_STATUS}. NOTE: ${ROTATION_STATUS}." ;;
    pending)
        MSG="⚠️  credential leak detected: this tool result is not in the transcript yet, so a background pass will redact it once it is written. The outcome goes to the local incident log and a failure is reported on a later tool call; ${INCIDENT_STATUS}. NOTE: ${ROTATION_STATUS}." ;;
    *)
        hook_log "credential_value_scrub" "in-place rewrite confirmed for $JSONL"
        MSG="⚠️  credential leak detected: transcript sanitized in-place; ${INCIDENT_STATUS}. Transcript is safe to continue. NOTE: ${ROTATION_STATUS}." ;;
    esac
    # The supervisor uses the first line for a late notice, never as context.
    printf '%s\n%s' "$SCRUB_STATE" "$MSG"
fi
