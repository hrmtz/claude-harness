#!/bin/bash
# sops_edit_wrapper.sh — wrapper that runs `sops edit` THEN regenerates manifest
#
# Symlink as `~/.local/bin/sops-rotate` (or use a shell alias) so the user's rotation
# muscle memory is preserved while staleness is structurally enforced.
#
# Usage:
#   sops-rotate <file.enc.yaml>
#
# Behavior:
#   1. `sops edit <file>`  (= user's normal flow)
#   2. If the file mtime changed (= edit was saved), regenerate manifest under
#      `sops exec-env`. Uses the same baseline-env protection as build_all.
#   3. On manifest build failure, the rotated sops file is untouched (= safe).
#   4. Surface result via stdout; non-zero exit on manifest build failure to
#      force the user to notice.

set -u
set -o pipefail

if [ $# -lt 1 ]; then
    echo "usage: sops-rotate <file.enc.yaml>" >&2
    exit 2
fi

SOPS_FILE="$1"
BUILD_PY="${BUILD_PY:-$HOME/.claude/hooks/credential_scrub_build.py}"
ALGORITHM="${ALGORITHM:-sha256-hmac}"   # default = stdlib HMAC-SHA256

if [ ! -f "$SOPS_FILE" ]; then
    echo "file not found: $SOPS_FILE" >&2
    exit 2
fi

# Resolve the sops-rotate symlink before loading the plugin's helpers.
here=$(python3 -I -c 'import os, sys; print(os.path.dirname(os.path.realpath(sys.argv[1])))' "$0") || exit 1
if [[ -f "$here/../lib/portable.sh" ]]; then
    source "$here/../lib/portable.sh"
elif [[ -f "$here/portable.sh" ]]; then
    source "$here/portable.sh"
fi
if ! declare -F h_mtime >/dev/null; then
    h_mtime() { stat -c %Y "$1" 2>/dev/null || stat -f %m "$1"; }
fi

# Snapshot mtime BEFORE edit
mtime_before=$(h_mtime "$SOPS_FILE" 2>/dev/null || echo "0")

# Run sops edit (= user's interactive flow)
sops edit "$SOPS_FILE"
rc=$?
if [ "$rc" != "0" ]; then
    echo "sops edit exited rc=$rc; manifest not regenerated" >&2
    exit "$rc"
fi

# Check mtime — if unchanged, the user discarded changes, skip rebuild
mtime_after=$(h_mtime "$SOPS_FILE" 2>/dev/null || echo "0")
if [ "$mtime_before" = "$mtime_after" ]; then
    echo "no edit detected (mtime unchanged); manifest not regenerated"
    exit 0
fi

# Baseline env snapshot for ambient-collision detection
umask 077
work=$(mktemp -d "${TMPDIR:-/tmp}/credential_scrub_build.XXXXXX") || exit 1
trap 'rm -rf "$work"' EXIT
BASELINE_ENV="$work/baseline"
snapshot="$work/${SOPS_FILE##*/}"
report="$work/report"
compgen -e > "$BASELINE_ENV" || exit 1

if ! shape=$(python3 "$BUILD_PY" --classify "$SOPS_FILE" --baseline-env-file "$BASELINE_ENV" \
    --snapshot "$snapshot") \
    || [ "$shape" != flat ]; then
    echo "cannot safely export the edited file; manifest not regenerated" >&2
    exit 1
fi

cmd=(python3 "$BUILD_PY"
     --source-file "$SOPS_FILE"
     --snapshot "$snapshot"
     --report-file "$report"
     --algorithm "$ALGORITHM"
     --baseline-env-file "$BASELINE_ENV")

inner=$(printf '%q ' "${cmd[@]}")
inner="${inner% }"

# A failed export can put decrypted values on either stream (#156).
rc=0
status=
sops exec-env "$snapshot" "$inner" >/dev/null 2>&1 || rc=$?
if [ -s "$report" ] && { IFS= read -r status && IFS= read -r gaps; } < "$report" \
    && [ "$rc" = 0 ] && [[ "$status" == [0-9]*" hashed, "* ]]; then
    echo "manifest regenerated for $(basename "$SOPS_FILE") — $status"
    [ -z "$gaps" ] || echo "NO HMAC COVERAGE for skipped keys — $gaps" >&2
    exit 0
else
    [ "$rc" != 0 ] || rc=1
    echo "manifest regeneration FAILED for $(basename "$SOPS_FILE") (rc=$rc)" >&2
    [ -z "$status" ] || echo "$status" >&2
    echo "→ sops file is rotated but Layer-2 scrubber is now STALE for new value(s)" >&2
    echo "→ Investigate logs at ~/.claude/state/hook_logs/hooks.log + rerun manually" >&2
    exit "$rc"
fi
