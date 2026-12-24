#!/usr/bin/env bash
# Remove only the legacy claude-harness inline Codex hooks after plugin migration:
# the marker-bounded block, and harness commands an older, pre-marker installer
# wrote without markers. Other hooks, [hooks.state] and all other config stay.
set -euo pipefail

if (( $# )); then
    usage="Usage: ${0##*/} [-h|--help]"
    if (( $# == 1 )) && [[ $1 == -h || $1 == --help ]]; then
        printf '%s\n' "$usage" \
            'With no arguments, remove legacy inline claude-harness hooks from ~/.codex/config.toml (honors CODEX_CONFIG).'
        exit 0
    fi
    printf '%s\n' "$usage" >&2
    exit 64
fi

HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CODEX_CONFIG="${CODEX_CONFIG:-$HOME/.codex/config.toml}"
[[ -f "$CODEX_CONFIG" ]] || { echo "no Codex config: $CODEX_CONFIG"; exit 0; }

BK="$HOME/sanada_backup_persistent/codex_hooks_uninstall_$(date +%Y%m%d_%H%M%S)"
mkdir -p "$BK"
cp "$CODEX_CONFIG" "$BK/config.toml"

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
python3 - "$CODEX_CONFIG" "$TMP" "$HARNESS_DIR/scripts/lib/merge_codex_hooks.py" <<'PY'
import importlib.util
import os
import pathlib
import sys

config, output, helper = map(pathlib.Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location("merge_codex_hooks", helper)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
content = config.read_text()
try:
    cleaned, removed, review = module.remove_legacy_hooks(content)
except ValueError as exc:
    print(f"error: {config}: {exc}; unchanged", file=sys.stderr)
    raise SystemExit(1)
for command in review:
    print(f"left for review (not a known installer registration): {command}", file=sys.stderr)
if not removed:
    print("no legacy claude-harness hooks; unchanged")
    raise SystemExit(0)
output.write_text(cleaned)
os.replace(output, config)
print(f"removed {removed} legacy claude-harness hook registration(s); unrelated config preserved")
PY

codex features list >/dev/null
echo "backup: $BK/config.toml"
