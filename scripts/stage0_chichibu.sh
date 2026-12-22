#!/usr/bin/env bash
# Stage 0 measurement of the harness lightening plan on a host with live hooks.
#
# Usage: stage0_chichibu.sh <reviewed commit sha>
#
# Runs from a throwaway clone checked out at that commit. It extracts the
# commit's scripts/ and plugins/ into a temporary directory (removed on exit),
# measures the live settings' Bash hooks against that pinned tree in scratch
# HOMEs, and counts advisory injections in the last 30 days of transcripts.
# Nothing is written to the live checkout or settings; no .pyc is written.
set -euo pipefail

sha=${1:?usage: stage0_chichibu.sh <reviewed commit sha>}
src=$(cd "$(dirname "$0")/.." && pwd)
want=$(git -C "$src" rev-parse --verify "${sha}^{commit}")
if [ "$(git -C "$src" rev-parse HEAD)" != "$want" ] || [ -n "$(git -C "$src" status --porcelain)" ]; then
  echo "stage0_chichibu: $src is not a clean checkout of $sha" >&2
  exit 2
fi

work=$(mktemp -d "${TMPDIR:-/tmp}/lt_s0_stage0.XXXXXX")
trap 'rm -rf "$work"' EXIT
git -C "$src" archive "$want" scripts plugins | tar -x -C "$work"
out="${TMPDIR:-/tmp}/lt_s0_stage0_${want:0:12}.json"

echo "sha=$want host=$(hostname -s)"
claude --version || true
nproc
uptime
rc=0
PYTHONDONTWRITEBYTECODE=1 python3 -B "$work/scripts/measure_hook_cost.py" \
  --a "$work=$HOME/.claude/settings.json" --b "$work=$HOME/.claude/settings.json" \
  --pairs 9 --json "$out" || rc=$?
echo "measure_hook_cost exit=$rc json=$out"
uptime
nice -n 19 ionice -c3 python3 -B "$work/scripts/count_advisory_injections.py" --days 30
