#!/bin/bash
# Regenerate guard/catalog.json from today's guard and credential catalog, so
# the port embeds the very regexes and reasons bash expands, never a hand copy.
# usage: gen_catalog.sh [HOOKS_DIR]   (default: ../../plugins/harness-core/hooks)
# `go test` fails when the embedded file differs from a fresh run (drift check).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
hooks=${1:-$here/../../plugins/harness-core/hooks}
guard="$hooks/bash_command_guard.sh"

block=$(sed -n '/^declare -a PATTERNS_REASONS=(/,/^)/p' "$guard")
[ -n "$block" ] || { echo "PATTERNS_REASONS block not found" >&2; exit 1; }

bash -c '
    set -eu
    eval "$1"
    source "$2"
    for entry in "${PATTERNS_REASONS[@]}"; do printf "G\0%s\0" "$entry"; done
    for p in "${PATTERNS[@]%|*}"; do printf "C\0%s\0" "$p"; done
    printf "A\0%s\0" "$ALLOWLIST_REGEX|://user:pass(word)?@"
' _ "$block" "$hooks/credential_patterns.sh" | python3 -c '
import json, sys
parts = sys.stdin.buffer.read().decode().split("\0")[:-1]
out = {"guard_patterns": [], "credential_patterns": [], "allowlist": None}
for kind, value in zip(parts[0::2], parts[1::2]):
    if kind == "G":
        pattern, _, rest = value.partition(":::")
        reason, sep, flags = rest.partition(":::")
        out["guard_patterns"].append({"pattern": pattern, "reason": reason,
                                      "flags": flags.split(",") if sep else []})
    elif kind == "C":
        out["credential_patterns"].append(value)
    else:
        out["allowlist"] = value
json.dump(out, sys.stdout, ensure_ascii=False, indent=1)
print()
'
