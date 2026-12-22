#!/usr/bin/env bash
# Stage 0 measurement of the harness lightening plan on a host with live hooks.
#
# Usage, with <SHA> the full 40-hex reviewed commit:
#   curl -fsSL https://raw.githubusercontent.com/hrmtz/claude-harness/<SHA>/scripts/stage0_chichibu.sh | bash -s <SHA>
#
# It makes one new directory with mktemp -d, clones the repository into it
# (STAGE0_REPO overrides the URL), checks out <SHA>, extracts that commit's
# scripts/ and plugins/, measures the live settings' Bash hooks against that
# pinned tree in scratch HOMEs, and counts advisory injections in the last 30
# days of transcripts. TMPDIR points inside that directory. On exit, SIGINT,
# SIGTERM and SIGHUP included, the measurement is stopped and waited for (it
# kills its hooks first), then that recorded directory is removed. Nothing
# else is ever deleted, and nothing is written to the live checkout or
# settings; no .pyc is written.
#
# Outputs of this run go to a second new directory, named on the last line
# (removed again if it stayed empty). The exit status is non-zero if the
# measurement or the count failed (measure exit 3: invalid trials, a finding
# to send back).
set -uo pipefail

work= out= child=

cleanup() {
  # each step runs whatever the previous one did
  if [ -n "$child" ]; then
    kill -TERM "$child" 2>/dev/null
    wait "$child" 2>/dev/null
  fi
  [ -z "$work" ] || rm -rf "$work"
  [ -z "$out" ] || rmdir "$out" 2>/dev/null
  return 0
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
  trap cleanup EXIT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  trap 'exit 130' INT
  work=$(mktemp -d "${TMPDIR:-/tmp}/lt_s0_stage0.XXXXXX") || return 2
  local src=$work/src
  git clone --quiet --no-checkout "${STAGE0_REPO:-https://github.com/hrmtz/claude-harness.git}" "$src" &&
    git -C "$src" -c advice.detachedHead=false checkout --quiet --detach "$sha" &&
    [ "$(git -C "$src" rev-parse HEAD)" = "$sha" ] || {
    echo "stage0_chichibu: cannot check out $sha" >&2
    return 2
  }
  mkdir "$work/tree" "$work/tmp"
  git -C "$src" archive "$sha" scripts plugins | tar -x -C "$work/tree" || return 2
  out=$(mktemp -d "${TMPDIR:-/tmp}/lt_s0_stage0_out.XXXXXX") || return 2
  export TMPDIR="$work/tmp" PYTHONDONTWRITEBYTECODE=1

  echo "sha=$sha host=$(hostname -s)"
  claude --version || true
  nproc 2>/dev/null || sysctl -n hw.ncpu
  uptime
  local measure=0 count=0 idle=(nice -n 19)
  run python3 -B "$work/tree/scripts/measure_hook_cost.py" \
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

# stdin is the script itself when piped into bash: children must not read it
main "$@" </dev/null
