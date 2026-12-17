#!/bin/bash
# Print the catalog's PATTERNS entries, then "ALLOWLIST" and ALLOWLIST_REGEX,
# all NUL-separated. Values are regex source text, never credentials.
# Usage: export_catalog.sh [path/to/credential_patterns.sh]
set -eu
catalog="${1:-$(cd "$(dirname "$0")/../.." && pwd)/plugins/harness-core/hooks/credential_patterns.sh}"
# shellcheck source=/dev/null
. "$catalog"
printf '%s\0' "${PATTERNS[@]}"
printf 'ALLOWLIST\0%s\0' "$ALLOWLIST_REGEX"
