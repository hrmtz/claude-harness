#!/bin/bash
# PostToolUse hook: scan tool output for credential value patterns,
# in-place sanitize active jsonl if leak detected.
# Defense in depth #1: catches silent leaks even if Claude doesn't notice.

source "$(dirname "$0")/lib.sh"
source "$(dirname "$0")/credential_patterns.sh"

# Shell functions see HOOK_INPUT directly. Exporting a large event breaks exec.
export -n HOOK_INPUT
HOOK_INPUT=$(cat)

OUTPUT=$(parse_tool_output)
[ -z "$OUTPUT" ] && exit 0

JSONL=$(active_jsonl)
[ -z "$JSONL" ] && exit 0

# grep scans one line at a time. Structured results already include their
# JSON encoding, but plain-string adapters need it for multiline YAML and PEM.
if [[ "$OUTPUT" == *$'\n'* ]]; then
    serialized=$(printf '%s' "$HOOK_INPUT" | jq -c '
        (.tool_response, .tool_output, .toolResponse, .toolOutput,
         (select(has("toolCall") and .hookEventName == "PostToolUse") | .error))
        | strings | select(contains("\n"))' 2>/dev/null)
    [ -z "$serialized" ] || OUTPUT+=$'\n'"$serialized"
fi

LEAK_DETECTED=0
LEAK_SUMMARY=""
LEAK_PG_ROLES=""   # roles parsed from leaked DSNs (usernames, NOT secrets) for autorotate

# Keep each ERE paired with a compact replacement for short matches (#349).
SCRUB_RULES=()
SCRUB_FAILED=0
queue_scrub() {
    SCRUB_RULES+=("$1" "${2:-$1}")
}

run_detached() {
    if declare -F h_detach >/dev/null; then
        h_detach bash "$1"
    else
        python3 -I -c '
import subprocess, sys
subprocess.Popen(["bash", sys.argv[1]], start_new_session=True,
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
' "$1"
    fi || hook_log "credential_value_scrub" "could not launch ${1##*/}"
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
reference='key:[[:blank:]]*[a-f0-9]{40}'
reference+='|/etc/passwd:[[:blank:]]*[a-zA-Z0-9_-]+:x:[0-9]+:[0-9]+:[^:"\\]*:/[a-zA-Z0-9_./-]*:/[a-zA-Z0-9_./-]+'
reference+='|[a-zA-Z_][a-zA-Z0-9_]*[[:blank:]]*=[[:blank:]]*(process\.env\.[a-zA-Z0-9_]+|[a-zA-Z_][a-zA-Z0-9_.]*\([^()"]*\))'
reference+="|(((total|input|output|cached|completion|prompt)_)?tokens|token_count)${sep}[0-9]+"
reference+="|([a-zA-Z0-9_-]+_name|secretName|token_type)${sep}[a-z]+([-_][a-z]+)+"
reference+="|[a-zA-Z0-9_-]+[_-](file|path|url|endpoint)${sep}"'(/|\.{1,2}/|https?://)[a-zA-Z0-9_./-]+'
# A colon after an indented YAML key identifies a nested mapping. Only
# protect its parent, leaving any assignment on the child line visible.
reference+="|[a-zA-Z0-9_-]+(${ASSIGNMENT_QUOTE})?${OPTION_SPACE}*:${OPTION_SPACE}*"'(\\+[rn])+'
reference+="${ASSIGNMENT_SPACE}(${ASSIGNMENT_QUOTE})?[a-zA-Z0-9_.-]+(${ASSIGNMENT_QUOTE})?${OPTION_SPACE}*:"
reference='(^|[^a-zA-Z0-9_-]|\\+[nrt])(('"$reference"')([^a-zA-Z0-9_/+=.:!@%#?-]|$))'
# sed reads one record at a time. Mark a reference with a newline, then move
# the break just before its separator and remove it before writing the row.
gap=$'\\\n'
protect="s~${reference}~\1${gap}\2~g;s~\n([^:=]+)([:=])~\1${gap}\2~g"
protect+=";$protect"  # Adjacent references can share the consumed boundary.
for prefix in "${ASSIGNMENT_PREFIXES[@]}"; do
    safe="$ALLOWLIST_REGEX" before="" after="" input="$OUTPUT"
    if [ "$prefix" = "$LABEL_PREFIX" ]; then
        safe='placeholder|changeme|example[0-9]+$|YOUR_|dummy|test-token'
        before="$protect;"
        after=';s~\n~~g'
        if printf '%s\n' "$OUTPUT" | grep -qE "$reference"; then
            input=$(printf '%s\n' "$OUTPUT" | sed -E "$protect") || input="$OUTPUT"
        fi
    fi
    if printf '%s\n' "$input" | grep -oE -e "${prefix}${VALUE_PATTERN}" | grep -qvE "$safe"; then
        queue_scrub "${before}s~(${prefix})${VALUE_PATTERN}~\1<REDACTED>~g${after}"
        LEAK_DETECTED=1
        LEAK_SUMMARY="${LEAK_SUMMARY}\n  - pattern matched: credential assignment"
        hook_log "credential_value_scrub" "detected credential assignment for $JSONL"
    fi
done

if [ "$LEAK_DETECTED" -eq 1 ]; then
    replacements=see-log
    if ! python3 -I "$(dirname "$0")/credential_value_scrub.py" "$JSONL" "${SCRUB_RULES[@]}"; then
        SCRUB_FAILED=1
        replacements=unconfirmed
        LEAK_SUMMARY="rewrite unconfirmed: $LEAK_SUMMARY"
    fi

    # Step 2 (issue) — detach so gh latency never blocks the hook.
    SESSION_ID=$(printf '%s' "$HOOK_INPUT" | jq -r '.session_id // .sessionId // .conversationId // empty' 2>/dev/null)
    FOLLOWUP="$(dirname "$0")/credential_leak_followup.sh"
    if [ -f "$FOLLOWUP" ]; then
        LEAK_SOURCE="value_scrub" \
        LEAK_DETAIL="$(printf '%b' "$LEAK_SUMMARY" | tr '\n' ' ' | sed 's/  */ /g')" \
        LEAK_REPLACED="$replacements" \
        LEAK_TRANSCRIPT="$JSONL" \
        LEAK_SESSION_ID="$SESSION_ID" \
            run_detached "$FOLLOWUP"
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
                run_detached "$AUTOROTATE"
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
    if [ "$SCRUB_FAILED" -eq 1 ]; then
        hook_log "credential_value_scrub" "in-place rewrite FAILED for $JSONL"
        MSG="⚠️  credential leak detected but the in-place transcript rewrite FAILED: the value may still be in $JSONL. Stop and scrub it manually before continuing; ${INCIDENT_STATUS}. NOTE: ${ROTATION_STATUS}."
    else
        MSG="⚠️  credential leak detected: transcript sanitized in-place; ${INCIDENT_STATUS}. Transcript is safe to continue. NOTE: ${ROTATION_STATUS}."
    fi
    emit_context "PostToolUse" "$MSG"
fi
