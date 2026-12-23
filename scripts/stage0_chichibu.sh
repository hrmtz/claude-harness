#!/usr/bin/env bash
# Stage 0 measurement of the harness lightening plan on a host with live hooks.
#
# Usage: bash <tree>/scripts/stage0_chichibu.sh <full 40-hex commit sha>
#
# <tree> is a fresh checkout of that commit made as in section 5 of
# docs/designs/harness_lightening_stage0_results.md (Git config isolated,
# HEAD checked against the SHA). This script checks again that <tree> is a
# clean checkout of <sha>, extracts the commit's scripts/ and plugins/ into
# a directory it makes with mktemp -d, measures the live settings' Bash hooks
# against that pinned tree in scratch HOMEs, and counts advisory injections
# in the last 30 days of transcripts. Git runs with the user's and the
# system's config ignored and no hooks. TMPDIR points inside the mktemp
# directory. On exit, SIGINT, SIGTERM and SIGHUP included, the measurement is
# stopped and waited for (further signals are ignored until cleanup ends).
# The extracted tree and the scratch TMPDIR are then removed; the
# measurement's own temporary parent is removed only if it is empty, and
# whatever is left in it (not made by this run) is reported and kept.
# Nothing else is ever deleted, and nothing is written to <tree> or the live
# settings; no .pyc is written.
#
# Outputs of this run go to a second new directory, named on the last line
# (removed again if it stayed empty). The exit status is non-zero if the
# measurement or the count failed (measure exit 3: invalid trials, a finding
# to send back; 4: its temporary root could not be cleanly removed). It is
# also non-zero if its own work directory could not be removed.
set -uo pipefail

work= out= child=

cleanup() {
  local rc=$?
  # a further signal must not re-enter or cut short this cleanup
  trap '' TERM HUP INT
  # each step runs whatever the previous one did
  if [ -n "$child" ]; then
    kill -TERM "$child" 2>/dev/null
    wait "$child" 2>/dev/null
  fi
  if [ -n "$work" ]; then
    rm -rf "$work/tree" "$work/tmp" 2>/dev/null
    rmdir "$work/measure" "$work" 2>/dev/null
    if [ -e "$work" ]; then
      echo "stage0_chichibu: $work not removed: something not made by this run is in it" \
        "(or still being written to); left in place" >&2
      [ "$rc" -ne 0 ] || rc=1
    fi
  fi
  [ -z "$out" ] || rmdir "$out" 2>/dev/null
  exit "$rc"
}

# Run a command in the background so a signal reaches this shell at once.
run() {
  "$@" &
  child=$!
  local rc=0
  wait "$child" || rc=$?
  child=
  return "$rc"
}

main() {
  local sha=${1:-}
  if ! [[ $sha =~ ^[0-9a-f]{40}$ ]]; then
    echo "usage: stage0_chichibu.sh <full 40-hex commit sha>" >&2
    return 2
  fi
  local src git
  src=$(cd "$(dirname "$0")/.." && pwd) || return 2
  # Git sees no inherited environment (GIT_DIR, GIT_CONFIG_*, GIT_INDEX_FILE, ...),
  # no user or system config, no hooks, and takes no optional locks.
  git=(env -i PATH="$PATH" HOME=/dev/null GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
    git --no-optional-locks -C "$src" -c core.hooksPath=/dev/null -c core.fsmonitor=false)
  local head status
  head=$("${git[@]}" rev-parse HEAD 2>/dev/null) &&
    status=$("${git[@]}" status --porcelain --untracked-files=all 2>/dev/null) || status=failed
  if [ "$head" != "$sha" ] || [ -n "$status" ]; then
    echo "stage0_chichibu: $src is not a clean checkout of $sha" >&2
    return 2
  fi
  trap cleanup EXIT
  trap "trap '' TERM HUP INT; exit 143" TERM
  trap "trap '' TERM HUP INT; exit 129" HUP
  trap "trap '' TERM HUP INT; exit 130" INT
  work=$(mktemp -d "${TMPDIR:-/tmp}/lt_s0_stage0.XXXXXX") || return 2
  mkdir "$work/tree" "$work/tmp" "$work/measure"
  "${git[@]}" archive "$sha" scripts plugins | tar -x -C "$work/tree" || return 2
  out=$(mktemp -d "${TMPDIR:-/tmp}/lt_s0_stage0_out.XXXXXX") || return 2
  export TMPDIR="$work/tmp" PYTHONDONTWRITEBYTECODE=1

  echo "sha=$sha host=$(hostname -s)"
  claude --version || true
  nproc 2>/dev/null || sysctl -n hw.ncpu
  uptime
  local measure=0 count=0 idle=(nice -n 19)
  run env TMPDIR="$work/measure" python3 -B "$work/tree/scripts/measure_hook_cost.py" \
    --a "$work/tree=$HOME/.claude/settings.json" --b "$work/tree=$HOME/.claude/settings.json" \
    --pairs 9 --json "$out/measure.json" || measure=$?
  echo "measure_hook_cost exit=$measure"
  uptime
  if command -v ionice >/dev/null; then idle+=(ionice -c3); fi
  run "${idle[@]}" python3 -B "$work/tree/scripts/count_advisory_injections.py" --days 30 || count=$?
  echo "count_advisory_injections exit=$count"
  echo "outputs of this run: $out ($(cd "$out" && ls | tr '\n' ' '))"
  [ "$measure" -eq 0 ] && [ "$count" -eq 0 ]
}

main "$@" </dev/null
