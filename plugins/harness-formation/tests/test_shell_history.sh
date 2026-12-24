#!/usr/bin/env bash
# #681: exercise the real pane tests with a disposable caller and history enabled.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d /tmp/history.XXXXXXXX)"
trap 'rm -r "$work"' EXIT
caller="$work/caller"
mkdir "$caller"
seq 1 4096 >"$work/reference"
history_file="$caller/.bash_history"
run=(env -i PATH="$PATH" LANG=C.UTF-8 SHELL=/bin/bash HOME="$caller" HISTFILE="$history_file"
     TMUX_TMPDIR="$work" TMUX="$work/caller.sock,1,0" TMUX_PANE=%999 HARNESS_TEST_REQUIRE_TMUX=1
     FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$work/state" CODEX_HOME="$work/codex" bash)

cp "$work/reference" "$history_file"
"${run[@]}" --noprofile --norc -i <<< 'exit' >/dev/null 2>&1
rc=0
cmp -s "$work/reference" "$history_file" || rc=$?
[[ "$rc" == 1 ]] || { echo "History rewrite detected: 0/1" >&2; exit 1; }
echo "History rewrite detected: 1/1"

tests=(
  ../../harness-core/tests/test_hook_dispatch_chassis.sh
  test_register_real_tmux.sh
  test_codex_identity_leak.sh
  test_done_ack.sh
  test_unregistered_mailbox.sh
  test_codex_model_switch_dialog.sh
  test_worker_approval.sh
  test_i168_real_tmux_smoke.sh
  test_parent_route_repair_real_tmux.sh
)
passed=0 unchanged=0
for test in "${tests[@]}"; do
  cp "$work/reference" "$history_file"
  if "${run[@]}" "$here/$test"; then
    passed=$((passed + 1))
  else
    echo "FAIL: $test" >&2
  fi
  if cmp -s "$work/reference" "$history_file"; then
    unchanged=$((unchanged + 1))
  else
    echo "FAIL: $test changed caller history" >&2
  fi
done
echo "Pane tests passed: $passed/${#tests[@]}"
echo "Byte-identical caller history: $unchanged/${#tests[@]}"
[[ "$passed" == "${#tests[@]}" && "$unchanged" == "${#tests[@]}" ]]
