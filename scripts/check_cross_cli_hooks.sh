#!/bin/bash
# check_cross_cli_hooks.sh — validate the cross-CLI hook overlay (gh #55).
#
# Repo-level checks (always):
#   1. every overlay entry points at an existing hook file under plugins/
#   2. every overlay entry is registered in the owning plugin's hooks/hooks.json
#      (the SSOT that drives Claude via sync_hooks_to_live.py)
#
# Live checks (--live):
#   3. no legacy claude-harness hooks remain in ~/.codex/config.toml (marked
#      block or pre-marker tables): Codex loads the hooks from the native
#      plugins, so a leftover registration double-fires
#   4. the harness-kimi marker block in ~/.kimi-code/config.toml contains exactly
#      the overlay's kimi hook commands
#   5. ~/.grok/hooks/harness.json contains the expected Grok commands on each event
#
# Exit: 0 in sync, 1 drift found.
set -uo pipefail

INVOKED_HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIVE=0
[[ "${1:-}" == "--live" ]] && LIVE=1
if [[ $LIVE -eq 1 ]]; then
    ROOT_RESOLVER="$INVOKED_HARNESS_DIR/scripts/lib/resolve_harness_root.sh"
    [[ -r "$ROOT_RESOLVER" ]] || {
        echo "error: canonical-root resolver missing: $ROOT_RESOLVER" >&2
        exit 1
    }
    source "$ROOT_RESOLVER"
    HARNESS_DIR="$(harness_resolve_canonical_root "$INVOKED_HARNESS_DIR")" || exit 1
else
    HARNESS_DIR="$INVOKED_HARNESS_DIR"
fi
PLUGINS_DIR="$HARNESS_DIR/plugins"
OVERLAY="$PLUGINS_DIR/cross_cli_hooks.json"

fail=0
err() { echo "DRIFT: $*" >&2; fail=1; }

[[ -f "$OVERLAY" ]] || { echo "error: $OVERLAY missing" >&2; exit 1; }

# All hook paths referenced anywhere in the overlay.
# (A read loop, not mapfile: macOS ships bash 3.2.)
ALL_HOOKS=()
while IFS= read -r hook; do
    ALL_HOOKS+=("$hook")
done < <(jq -r '[.grok.hooks[], .kimi.hooks[]] | map(if type == "object" then .path else . end) | unique | .[]' "$OVERLAY")

for hook in "${ALL_HOOKS[@]}"; do
    plugin="${hook%%/*}"
    name="${hook##*/}"

    # 1. file exists. Overlay entries may include arguments when the owning
    # hooks.json command is not a simple `bash <file>` shape.
    hook_file="${hook%% *}"
    [[ -f "$PLUGINS_DIR/$hook_file" ]] || err "$hook: file missing under plugins/"

    # 2. registered in owning plugin's hooks.json
    hooks_json="$PLUGINS_DIR/$plugin/hooks/hooks.json"
    if [[ ! -f "$hooks_json" ]]; then
        err "$hook: $plugin has no hooks/hooks.json"
    elif ! jq -e --arg n "/$name" '[.hooks[][].hooks[]?.command] | any(endswith($n))' "$hooks_json" >/dev/null; then
        err "$hook: not registered in $plugin/hooks/hooks.json (SSOT)"
    fi
done

if [[ $LIVE -eq 1 ]]; then
    # 3. Codex reads hooks from the native plugins (docs/codex_plugins.md). The
    # retired install-codex-hooks.sh wrote a marker-bounded inline block (older
    # versions wrote unmarked tables); either one runs every hook a second time.
    CODEX_CONFIG="$HOME/.codex/config.toml"
    if [[ -f "$CODEX_CONFIG" ]]; then
        # The detector is checker logic, not a live registration path: load it
        # from the checkout running this script so the two always agree.
        python3 - "$CODEX_CONFIG" "$INVOKED_HARNESS_DIR/scripts/lib/merge_codex_hooks.py" <<'PYEOF'
import importlib.util, pathlib, sys
config_path, helper_path = map(pathlib.Path, sys.argv[1:])
try:
    spec = importlib.util.spec_from_file_location("merge_codex_hooks", helper_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    content = config_path.read_text()
    marked = module.BEGIN in content or module.END in content
    owned, review = ([], []) if marked else module.classify_unmarked(content)
except Exception as exc:  # report, do not disguise as drift
    print(f"error: cannot inspect {config_path}: {exc}", file=sys.stderr)
    sys.exit(2)
for command in review:
    print(f"warn: {config_path}: hook runs a harness script but is not a known "
          f"installer registration; check it by hand: {command}")
sys.exit(1 if marked or owned else 0)
PYEOF
        case $? in
            0) ;;
            1) err "legacy claude-harness hooks in $CODEX_CONFIG: migrate per docs/codex_plugins.md#migrate-from-the-legacy-installers (install and trust the native plugins first, then run uninstall-codex-hooks.sh)" ;;
            *) err "unable to inspect $CODEX_CONFIG for legacy claude-harness hooks" ;;
        esac
    else
        echo "skip: $CODEX_CONFIG not present"
    fi

    # 5. Compare Grok command and event pairs, including duplicate registrations.
    GROK_HOOKS="$HOME/.grok/hooks/harness.json"
    if [[ -f "$GROK_HOOKS" ]]; then
        want=$(mktemp); got=$(mktemp)
        python3 "$HARNESS_DIR/scripts/lib/cross_cli_externals.py" "$OVERLAY" grok "$HARNESS_DIR" \
            | sort > "$want" || err "unable to resolve Grok hook registrations"
        jq -r '.hooks | to_entries[] | .key as $event | .value[].hooks[] | .command + "\t" + $event' "$GROK_HOOKS" 2>/dev/null \
            | grep -E 'hooks/' \
            | python3 "$HARNESS_DIR/scripts/lib/chassis_stamp.py" --unstamp | sort > "$got"
        if ! diff -u "$want" "$got" >&2; then
            err "grok harness.json hook set differs from overlay (run install-grok-hooks.sh)"
        fi
        rm -f "$want" "$got"
    else
        echo "skip: $GROK_HOOKS not present"
    fi

    # 4. Kimi config must carry exactly one full-file owned registration per
    # overlay tuple. Marker-only comparison misses legacy duplicates (#199).
    KIMI_CONFIG="${KIMI_CODE_HOME:-$HOME/.kimi-code}/config.toml"
    if [[ -f "$KIMI_CONFIG" ]]; then
        bash "$INVOKED_HARNESS_DIR/scripts/lib/kimi_python.sh" \
            "$HARNESS_DIR/scripts/lib/render_kimi_hooks.py" \
            check "$OVERLAY" "$HARNESS_DIR" "$KIMI_CONFIG"
        case $? in
            0) ;;
            1) err "kimi config.toml owned hook registry differs from overlay (run install-kimi-hooks.sh)" ;;
            *) err "unable to inspect $KIMI_CONFIG for Kimi hooks" ;;
        esac
    else
        echo "skip: $KIMI_CONFIG not present"
    fi
fi

if [[ $fail -eq 0 ]]; then
    echo "cross-CLI hook overlay: in sync ($(( ${#ALL_HOOKS[@]} )) hooks checked, live=$LIVE)"
fi
exit $fail
