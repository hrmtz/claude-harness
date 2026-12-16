#!/bin/bash
# Exercise the exact commands passed to tmux with harmless launchers.
set -euo pipefail
trap 'echo "FAIL: test_worker_memory line $LINENO" >&2' ERR
HERE="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
trap 'rm -r "$work"' EXIT
export HOME="$work" FORMATION_HOME="$work/form" FORMATION_TEST_FIXTURE=1
export FORMATION_SELF=fixture-lead TMUX_TMPDIR="$work" PATH="$work:$PATH"
unset TMUX TMUX_PANE
source "$HERE/../bin/formation"
printf 'input\n' | /bin/bash "$LIB_DIR/worker_memory.sh" 256 /bin/bash -c \
  'read -r marker && [[ "$marker" == input && "$1" == "\$HOME" ]]' _ '$HOME'
printf '# fixture\n' >"$work/brief.md"
printf '#!/bin/bash\nexit 1\n' >"$work/systemd-run"
cat >"$work/guard" <<'SH'
#!/bin/bash
while [[ "$1" != -- ]]; do shift; done
printf '%s\n' "$2" >"$HOME/cli"
exec python3 -I - <<'PY'
import mmap, os, resource, subprocess, sys
soft, hard = resource.getrlimit(resource.RLIMIT_AS)
expected = int(os.environ["EXPECTED_MIB"]) * 1024**2
assert (soft, hard) == (expected, expected), (soft, hard, expected)
# Reserve virtual space only. Never touch host-sized allocations.
try:
    mmap.mmap(-1, expected, prot=0)
except OSError:
    pass
else:
    raise AssertionError("over-limit mapping succeeded")
subprocess.run([sys.executable, "-I", "-c",
    f"import resource; assert resource.getrlimit(resource.RLIMIT_AS) == ({expected}, {expected})"],
    check=True)
PY
SH
chmod +x "$work/guard" "$work/systemd-run"
resolve_cross_cli_guard() { echo "$work/guard"; }
codex_cache_preflight() { touch "$work/preflight"; CODEX_LAUNCH_BIN=codex; }
start_mailbox_relay() { :; }
tmux_send_submit() { :; }
tmux_send_kimi_bootstrap() { :; }
sleep() { :; }
tmux() {
  case "$1" in
    new-window|split-window) echo '%99' ;;
    send-keys) printf '%s\n' "$4" >"$work/launch" ;;
    capture-pane) echo '│ >' ;;
  esac
}

before="$(ulimit -Sv) $(ulimit -Hv)"
for cli in codex kimi claude; do
  options=()
  expected=8192
  if [[ "$cli" != codex ]]; then options=(--sandbox --memory-mib 256 --split); expected=256; fi
  cmd_spawn --cli "$cli" "${options[@]}" "$work/brief.md" fixture
  EXPECTED_MIB="$expected" bash "$work/launch"
  [[ "$(<"$work/cli")" == "$cli" ]]
  registry_remove fixture
done
[[ "$(ulimit -Sv) $(ulimit -Hv)" == "$before" ]]
# An inherited lower soft limit must survive as a hard ceiling too.
(ulimit -Sv 131072; EXPECTED_MIB=128 bash "$work/launch")
rm "$work/preflight" "$work/launch"
rc=0
(cmd_spawn --cli codex --memory-mib) 2>"$work/err" || rc=$?
[[ "$rc" == 2 && ! -e "$work/preflight" && ! -e "$work/launch" ]]
for bad in '' 0 -1 1.5 01 10G '1+2' '5;true' 99999999999999999999999; do
  rc=0
  (cmd_spawn --cli codex --memory-mib "$bad" "$work/brief.md" invalid) 2>"$work/err" || rc=$?
  [[ "$rc" == 2 && ! -e "$work/preflight" && ! -e "$work/launch" ]]
  grep -q -- '--memory-mib' "$work/err"
done
# A manager accepting the request without applying it must leave a real limit.
cat >"$work/systemd-run" <<'SH'
#!/bin/bash
while [[ $# -gt 0 && "$1" != -- ]]; do shift; done
shift
exec "$@"
SH
rc=0
/bin/bash "$LIB_DIR/worker_memory.sh" 128 /bin/bash -c '
  if [[ "$(ulimit -Hv)" != 131072 ]]; then
    path="$(sed -n "s/^0:://p" /proc/self/cgroup)"
    max="$(cat "/sys/fs/cgroup$path/memory.max")"
    [[ "$max" =~ ^[0-9]+$ && "$max" -le 134217728 ]] || exit 1
  fi
  echo started >>"$HOME/runs"
  exit 17
' || rc=$?
[[ "$rc" == 17 && "$(wc -l <"$HOME/runs")" == 1 ]]
printf 'test_worker_memory: PASS\n'
