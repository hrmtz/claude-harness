#!/usr/bin/env bash
# Stage 0 measurement of the harness lightening plan on a host with live hooks.
#
# Usage: stage0_chichibu.sh <reviewed commit sha> [--remove-clone]
#
# Runs from a throwaway clone checked out at that commit. It extracts the
# commit's scripts/ and plugins/ into a temporary directory, measures the live
# settings' Bash hooks against that pinned tree in scratch HOMEs, and counts
# advisory injections in the last 30 days of transcripts. Every temporary file,
# the trials' included (TMPDIR points inside the work dir), is removed on exit,
# also on SIGINT/SIGTERM. With --remove-clone the clone this script runs from
# is removed on exit too, so no separate delete command is needed; the clone's
# directory name must start with lt_s0_src.
#
# Outputs of this run go to a new directory named on the last line. The exit
# status is non-zero if the measurement or the count failed (measure exit 3:
# invalid trials, a finding to send back).
# Nothing is written to the live checkout or settings; no .pyc is written.
set -euo pipefail

sha=${1:?usage: stage0_chichibu.sh <reviewed commit sha> [--remove-clone]}
remove_clone=${2:-}
src=$(cd "$(dirname "$0")/.." && pwd)
if [ -n "$remove_clone" ]; then
  case "$remove_clone:${src##*/}" in
    --remove-clone:lt_s0_src*) ;;
    *) echo "stage0_chichibu: --remove-clone needs a clone directory named lt_s0_src*" >&2
       exit 2 ;;
  esac
fi

work=
cleanup() {
  [ -z "$work" ] || rm -rf "$work"
  [ -z "$remove_clone" ] || rm -rf "$src"
}
trap cleanup EXIT
trap 'exit 143' TERM HUP
trap 'exit 130' INT

want=$(git -C "$src" rev-parse --verify "${sha}^{commit}")
if [ "$(git -C "$src" rev-parse HEAD)" != "$want" ] || [ -n "$(git -C "$src" status --porcelain)" ]; then
  echo "stage0_chichibu: $src is not a clean checkout of $sha" >&2
  exit 2
fi

work=$(mktemp -d "${TMPDIR:-/tmp}/lt_s0_stage0.XXXXXX")
out=$(mktemp -d "${TMPDIR:-/tmp}/lt_s0_stage0_out.XXXXXX")
mkdir "$work/tmp"
git -C "$src" archive "$want" scripts plugins | tar -x -C "$work"
export TMPDIR="$work/tmp" PYTHONDONTWRITEBYTECODE=1

echo "sha=$want host=$(hostname -s)"
claude --version || true
nproc 2>/dev/null || sysctl -n hw.ncpu
uptime
measure=0
python3 -B "$work/scripts/measure_hook_cost.py" \
  --a "$work=$HOME/.claude/settings.json" --b "$work=$HOME/.claude/settings.json" \
  --pairs 9 --json "$out/measure.json" || measure=$?
echo "measure_hook_cost exit=$measure"
uptime
idle=(nice -n 19)
if command -v ionice >/dev/null; then idle+=(ionice -c3); fi
count=0
"${idle[@]}" python3 -B "$work/scripts/count_advisory_injections.py" --days 30 || count=$?
echo "count_advisory_injections exit=$count"
echo "outputs of this run: $out ($(cd "$out" && ls | tr '\n' ' '))"
[ "$measure" -eq 0 ] && [ "$count" -eq 0 ] || exit 1
