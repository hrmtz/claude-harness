#!/bin/bash
# Shared credential-shape catalog.
#
# Consumers:
#   - credential_value_scrub.sh redacts matched values from transcripts.
#   - sanada_autobackup.sh refuses to create a second plaintext copy.
#   - verify_credential_eradication.sh reports matching file paths, never values.
#
# Split at the last "|" so POSIX ERE alternation works. Reserve "~" for sed.
# A word can start after a JSON-escaped newline even in nested transcripts.
WORD_START='(^|[^a-zA-Z0-9_]|\\+[nrt])'
DB_SCHEME='([Pp][Oo][Ss][Tt][Gg][Rr][Ee][Ss]([Qq][Ll])?|[Mm][Yy][Ss][Qq][Ll]|[Mm][Oo][Nn][Gg][Oo][Dd][Bb](\+[Ss][Rr][Vv])?|[Rr][Ee][Dd][Ii][Ss]|[Aa][Mm][Qq][Pp]|[Ll][Ii][Bb][Ss][Qq][Ll])'
PEM_LABEL='(RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----'
PEM_SPACE='([[:space:]]|\\+[rnt])*'
# Traditional encrypted PEMs have Proc-Type and DEK-Info lines before the body.
PEM_HEADER='[a-zA-Z][a-zA-Z0-9-]*:[a-zA-Z0-9_.+/=,[:blank:]-]+(\\+[rn])+'

PATTERNS=(
    'sk-ant-[a-zA-Z0-9_-]{20,}|sk-ant-<REDACTED>'
    'sk-or-[a-zA-Z0-9_-]{20,}|sk-or-<REDACTED>'
    'sk_live_[a-zA-Z0-9]{20,}|sk_live_<REDACTED>'
    'tskey-[a-zA-Z0-9_-]{20,}|tskey-<REDACTED>'
    'AKIA[0-9A-Z]{16}|AKIA<REDACTED>'
    'cfut_[A-Za-z0-9_-]{20,}|cfut_<REDACTED>'
    'cfat_[A-Za-z0-9]{20,}|cfat_<REDACTED>'
    'ghp_[a-zA-Z0-9]{30,}|ghp_<REDACTED>'
    'ghs_[a-zA-Z0-9]{30,}|ghs_<REDACTED>'
    'postgresql://[^:/@[:space:]]+:[^@[:space:]]+@|postgresql://<REDACTED>:<REDACTED>@'
    'postgres://[^:/@[:space:]]+:[^@[:space:]]+@|postgres://<REDACTED>:<REDACTED>@'
    'mysql://[^:/@[:space:]]+:[^@[:space:]]+@|mysql://<REDACTED>:<REDACTED>@'
    'mongodb://[^:/@[:space:]]+:[^@[:space:]]+@|mongodb://<REDACTED>:<REDACTED>@'
    'mongodb\+srv://[^:/@[:space:]]+:[^@[:space:]]+@|mongodb+srv://<REDACTED>:<REDACTED>@'
    'redis://[^:/@[:space:]]+:[^@[:space:]]+@|redis://<REDACTED>:<REDACTED>@'
    'amqp://[^:/@[:space:]]+:[^@[:space:]]+@|amqp://<REDACTED>:<REDACTED>@'
    'libsql://[^:/@[:space:]]+:[^@[:space:]]+@|libsql://<REDACTED>:<REDACTED>@'
    'eyJ[A-Za-z0-9_=-]{10,}\.eyJ[A-Za-z0-9_=-]{10,}\.[A-Za-z0-9_=-]{10,}|<REDACTED_JWT>'
    'sb-[a-z0-9]{8,}-auth-token|sb-<REDACTED>-auth-token'
    # The mixed-case discriminator avoids lowercase_with_underscores identifiers
    # in vendored Parade touchscreen drivers (issue #99).
    'cmcp_[a-zA-Z0-9_-]*[A-Z][a-zA-Z0-9_-]{10,}|cmcp_<REDACTED>'
    'cmcp_[a-zA-Z0-9_-]{10,}[A-Z][a-zA-Z0-9_-]*|cmcp_<REDACTED>'
    # A filesystem basename cannot contain `/`, so tools commonly turn `://`
    # into separators such as `::`, `--`, or `:--`.  Require the surviving
    # `user:password@` shape to avoid matching ordinary scheme-prefixed names.
    'postgresql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|postgresql::<REDACTED>:<REDACTED>@'
    'postgres[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|postgres::<REDACTED>:<REDACTED>@'
    'mysql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|mysql::<REDACTED>:<REDACTED>@'
    'mongodb[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|mongodb::<REDACTED>:<REDACTED>@'
    'mongodb\+srv[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|mongodb+srv::<REDACTED>:<REDACTED>@'
    'redis[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|redis::<REDACTED>:<REDACTED>@'
    'amqp[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|amqp::<REDACTED>:<REDACTED>@'
    'libsql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|libsql::<REDACTED>:<REDACTED>@'
    # Keep provider prefixes in diagnostic labels and transcript markers.
    "${WORD_START}"'sk-proj-[A-Za-z0-9_-]{20,}|\1sk-proj-<REDACTED>'
    "${WORD_START}"'sk-[A-Za-z0-9]{32,}|\1sk-<REDACTED>'
    'AIza[A-Za-z0-9_-]{35}|AIza<REDACTED>'
    'github_pat_[A-Za-z0-9_]{50,}|github_pat_<REDACTED>'
    '(gh[ou]_)[A-Za-z0-9]{30,}|\1<REDACTED>'
    'ghr_[A-Za-z0-9]{36,}|ghr_<REDACTED>'
    'ASIA[0-9A-Z]{16}|ASIA<REDACTED>'
    'rk_live_[A-Za-z0-9]{20,}|rk_live_<REDACTED>'
    "${WORD_START}"'hf_[A-Za-z0-9]{30,}|\1hf_<REDACTED>'
    'AGE-SECRET-KEY-1[0-9A-Z]{50,}|AGE-SECRET-KEY-1<REDACTED>'
    '(xoxe[.-](xox[bp]-|xapp-)?|xox[abposr]-|xapp-|xwfp-)[A-Za-z0-9._-]{10,}|\1<REDACTED>'
    'eyJ[A-Za-z0-9_=-]{10,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_=-]{10,}|<REDACTED_JWT>'
    '(https?://(ptb\.|canary\.)?discord(app)?\.com/api/webhooks/[0-9]+/)[A-Za-z0-9_-]{40,}|\1<REDACTED>'
    "${WORD_START}"'[MNO][A-Za-z0-9_-]{22,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}|\1<REDACTED>'
    "${WORD_START}"'[0-9]{6,12}:AA[A-Za-z0-9_-]{33,}|\1<REDACTED>'
    '([Bb][Ee][Aa][Rr][Ee][Rr]([[:blank:]]|\\+t)+)[A-Za-z0-9_.+/=-]{20,}|\1<REDACTED>'
    '(([Hh][Tt][Tt][Pp][Ss]?|[Ff][Tt][Pp])://[^:/@[:space:]<>"]+:)[^@[:space:]"]+@|\1<REDACTED>@'
    "$DB_SCHEME"'://[^:/@[:space:]<>"]+:[^@[:space:]"]+@|\1://<REDACTED>:<REDACTED>@'
    "$DB_SCHEME"'[-:_]{2,3}[^:/@[:space:]<>"]+:[^@/[:space:]<>"]+@|\1::<REDACTED>:<REDACTED>@'
    # #727: key material is a body line of 40+ base64 characters; the END line is optional
    # so a truncated paste still matches, and further 40+ lines are taken with it.
    "-----BEGIN $PEM_LABEL$PEM_SPACE($PEM_HEADER)*$PEM_SPACE"'[A-Za-z0-9+/=]{40,}(([[:space:]]|\\+[rnt])+[A-Za-z0-9+/=]{40,})*([[:space:]\\A-Za-z0-9+/=]*'"-----END $PEM_LABEL)?|<REDACTED>"
)

KEYWORD_PATTERN='[A-Z_]*(TOKEN|SECRET|KEY|PASSWORD|CREDENTIAL|PWD|AUTH|CERT|PRIVATE)[A-Z_]*'
VALUE_PATTERN='[a-zA-Z0-9_/+=.:!@%#?-]{16,}'
# JSON strings may escape the quotes again at each level of embedding (#351).
ASSIGNMENT_QUOTE="\\\\*[\"']"
# Include JSON-escaped whitespace and keep the exported ERE compatible with Python re.
ASSIGNMENT_SPACE=$'([ \t]|\\\\+[tnr])*'
QUOTED_VALUE_PREFIX="${KEYWORD_PATTERN}(${ASSIGNMENT_QUOTE})?${ASSIGNMENT_SPACE}[:=]${ASSIGNMENT_SPACE}${ASSIGNMENT_QUOTE}"

# Strong keywords may occur anywhere. After a generic word require a
# component boundary so that "authority" and "keyboard" remain ordinary labels.
SECRET_WORD='[Tt][Oo][Kk][Ee][Nn]|[Ss][Ee][Cc][Rr][Ee][Tt]|[Cc][Rr][Ee][Dd][Ee][Nn][Tt][Ii][Aa][Ll]|[Pp][Aa][Ss][Ss][Ww]([Oo][Rr])?[Dd]|([Aa][Pp][Ii]|[Pp][Rr][Ii][Vv][Aa][Tt][Ee]|[Aa][Cc][Cc][Ee][Ss][Ss])[_-]?[Kk][Ee][Yy]'
SECRET_COMPONENT='[Kk][Ee][Yy]|[Pp][Ww][Dd]|[Aa][Uu][Tt][Hh]|[Cc][Ee][Rr][Tt]|[Pp][Rr][Ii][Vv][Aa][Tt][Ee]'
SECRET_LABEL="(($SECRET_WORD)[a-zA-Z0-9_-]*|($SECRET_COMPONENT)(([A-Z][a-z]|[0-9_-])[a-zA-Z0-9_-]*|[Vv][Aa][Ll][Uu][Ee][0-9]*)?)"
OPTION_SPACE='([[:blank:]]|\\+t)'
LABEL_PREFIX="${SECRET_LABEL}(${ASSIGNMENT_QUOTE})?${ASSIGNMENT_SPACE}[:=]${ASSIGNMENT_SPACE}(${ASSIGNMENT_QUOTE})?"
ASSIGNMENT_PREFIXES=(
    "${KEYWORD_PATTERN}="
    "$QUOTED_VALUE_PREFIX"
    "$LABEL_PREFIX"
    "--(password|token|api-key|auth-token|access-token)(=|${OPTION_SPACE}+)(${ASSIGNMENT_QUOTE})?"
    "${WORD_START}mysql(dump)?(${OPTION_SPACE}+"'[^[:space:]\\;&|]+)*'"${OPTION_SPACE}+-p${OPTION_SPACE}*(${ASSIGNMENT_QUOTE})?"
)

# Matches in documentation and placeholder fixtures are not live credentials.
# The char-class fragments suppress this catalog's own DSN regex source text.
ALLOWLIST_REGEX='<REDACTED|placeholder|example|changeme|<your-key>|test-token|dummy|YOUR_|\[\^|\[:space:\]'

credential_shape_patterns() {
    local entry
    printf '%s\n' "${PATTERNS[@]%|*}"
    for entry in "${ASSIGNMENT_PREFIXES[@]}"; do
        printf '%s\n' "${entry}${VALUE_PATTERN}"
    done
}

credential_redact_text() {
    # Redact catalog-shaped substrings in a non-secret label such as a file
    # path before printing it. This does not apply the placeholder allowlist:
    # over-redacting a diagnostic label is safer than reproducing a value.
    local value="$1" entry
    local -a rules=()
    for entry in "${PATTERNS[@]}"; do
        rules+=(-e "s~${entry%|*}~${entry##*|}~g")
    done
    for entry in "${ASSIGNMENT_PREFIXES[@]}"; do
        rules+=(-e "s~(${entry})${VALUE_PATTERN}~\1<REDACTED>~g")
    done
    printf '%s' "$value" | sed -E "${rules[@]}"
}

credential_label_has_shape() {
    # Compare entirely in memory.  Callers can test a path label without ever
    # printing the possibly sensitive original.
    local value="$1"
    [ "$(credential_redact_text "$value")" != "$value" ]
}

credential_path_name_has_shape() {
    # Check the target and every descendant pathname.  A scan error/timeout is
    # sensitive, matching credential_path_has_shape's backup-safe fail-closed
    # contract.  Candidate pathnames stay inside the pipeline.
    local path="$1" redacted="${2-}" scan_rc filter_rc
    local -a pipeline_status

    if [ "$#" -ge 2 ]; then
        if [ "$redacted" != "$path" ]; then
            return 0
        fi
    elif credential_label_has_shape "$path"; then
        return 0
    fi
    if [ ! -d "$path" ]; then
        return 1
    fi

    timeout 4 find "$path" -print0 2>/dev/null \
        | grep -zqE -f <(credential_shape_patterns) >/dev/null
    pipeline_status=("${PIPESTATUS[@]}")
    scan_rc=${pipeline_status[0]}
    filter_rc=${pipeline_status[1]}

    if [ "$filter_rc" -eq 0 ]; then
        return 0
    fi
    if [ "$scan_rc" -eq 0 ] && [ "$filter_rc" -eq 1 ]; then
        return 1
    fi
    return 0
}

credential_path_has_shape() {
    # Return 0 for a non-placeholder match. A scan error/timeout is treated as
    # sensitive: backup insurance must fail closed against making a plaintext
    # copy. Matched text stays inside the pipe and is never printed.
    local path="$1" scan_rc filter_rc
    local -a pipeline_status
    [ -f "$path" ] || [ -d "$path" ] || return 1

    timeout 4 grep -IorhE -f <(credential_shape_patterns) -- "$path" 2>/dev/null \
        | grep -qvE "$ALLOWLIST_REGEX" >/dev/null
    pipeline_status=("${PIPESTATUS[@]}")
    scan_rc=${pipeline_status[0]}
    filter_rc=${pipeline_status[1]}

    [ "$filter_rc" -eq 0 ] && return 0
    case "$scan_rc" in
        0|1) return 1 ;;
        *) return 0 ;;
    esac
}
