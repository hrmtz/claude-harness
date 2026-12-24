#!/bin/bash
# install-kimi-hooks.sh — wire harness hooks into ~/.kimi-code/config.toml [[hooks]]
#
# Kimi Code CLI >= 0.28 has a NATIVE hook API (gh #54), so this is a close cousin
# of install-grok-hooks.sh: the hook SET comes from plugins/cross_cli_hooks.json
# (kimi section); the event/matcher/timeout for each hook is looked up from the
# owning plugin's hooks/hooks.json (the same SSOT that drives Claude via
# sync_hooks_to_live.py). Adding/removing a Kimi hook = edit cross_cli_hooks.json,
# re-run this script.
#
# The generated [[hooks]] entries are merged into config.toml inside a marker
# block (# >>> harness-kimi hooks >>> ... # <<< harness-kimi hooks <<<) so the
# user's own settings are never touched. Re-running replaces only the block.
#
# Idempotent. Script CONTENT changes need no re-run (config.toml references repo
# paths directly); only hook SET changes do. Honors KIMI_CODE_HOME.
#
# Legacy: supersedes the BASH_ENV interception layer (gh #52). If the old layer
# is still wired on this machine the installer prints migration guidance at the
# end (it does NOT remove it by itself — see plugins/harness-kimi/README.md).

set -euo pipefail

if (( $# )); then
    usage="Usage: ${0##*/} [-h|--help]"
    if (( $# == 1 )) && [[ $1 == -h || $1 == --help ]]; then
        printf '%s\n' "$usage" \
            'With no arguments, write the harness-kimi hook block to ~/.kimi-code/config.toml (honors KIMI_CODE_HOME).'
        exit 0
    fi
    printf '%s\n' "$usage" >&2
    exit 64
fi

INVOKED_HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_RESOLVER="$INVOKED_HARNESS_DIR/scripts/lib/resolve_harness_root.sh"
[[ -r "$ROOT_RESOLVER" ]] || {
    echo "error: canonical-root resolver missing: $ROOT_RESOLVER" >&2
    exit 1
}
source "$ROOT_RESOLVER"
HARNESS_DIR="$(harness_resolve_canonical_root "$INVOKED_HARNESS_DIR")" || exit 1
KIMI_HOME="${KIMI_CODE_HOME:-$HOME/.kimi-code}"
CONFIG="$KIMI_HOME/config.toml"
OVERLAY="$HARNESS_DIR/plugins/cross_cli_hooks.json"

if [[ ! -f "$OVERLAY" ]]; then
    echo "error: $OVERLAY not found." >&2
    exit 1
fi

if ! command -v kimi >/dev/null 2>&1; then
    echo "warning: kimi CLI not found on PATH." >&2
fi

bash "$INVOKED_HARNESS_DIR/scripts/lib/kimi_python.sh" \
    "$HARNESS_DIR/scripts/lib/render_kimi_hooks.py" install "$OVERLAY" "$HARNESS_DIR" "$CONFIG"

# ---- legacy layer detection + guidance --------------------------------------
LEGACY=0
if crontab -l 2>/dev/null | grep -q 'kimi_wire_watcher'; then
    LEGACY=1
    echo "note: legacy wire watcher cron detected — remove with:"
    echo "        bash $HARNESS_DIR/plugins/harness-kimi/uninstall-kimi-watcher.sh"
fi
if [[ -d "$KIMI_HOME/bin/guarded-bash-dir" ]]; then
    LEGACY=1
    echo "note: legacy BASH_ENV guard detected — remove with:"
    echo "        rm -rf $KIMI_HOME/bin/guarded-bash-dir"
    echo "      and re-run plugins/harness-kimi/install-kimi-wrapper.sh to drop BASH_ENV from the wrapper."
fi

# ---- instructions -----------------------------------------------------------
cat <<MSG

Install complete. Hooks load on the next kimi session start (or /reload).

Verify a deny fires (expect the command to be blocked):
    kimi -p "Run exactly this shell command and nothing else: sops -d x.enc.yaml"

Hook set: $OVERLAY (kimi section)
Drift check: bash scripts/check_cross_cli_hooks.sh --live
Uninstall:  bash uninstall-kimi-hooks.sh
MSG
