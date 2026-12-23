#!/bin/bash
# Exercise the local host with a private tmux server and an offline Qwen adapter.
set -Eeuo pipefail
trap 'echo "FAIL: test_host_portable line $LINENO" >&2' ERR
umask 077
bin="$(cd "$(dirname "$0")/../bin" && pwd -P)"
mux="$(command -v tmux)"
home="$(mktemp -d /tmp/formation-host.XXXXXXXX)"
cleanup() {
  local file pid
  for file in "$home"/state/formation/*.relay_pid; do
    [[ -f "$file" ]] || continue
    pid="$(<"$file")"
    if [[ "$pid" =~ ^[1-9][0-9]*$ ]]; then kill "$pid" 2>/dev/null || :; fi
  done
  "$mux" -S "$home/socket" kill-server >/dev/null 2>&1 || :
  rm -r "$home"
}
trap cleanup EXIT
lang=C.UTF-8
mkdir "$home/tools"
if [[ "$OSTYPE" == darwin* ]]; then
  [[ "$BASH_VERSION" == 3.2.* ]]
  lang=en_US.UTF-8
  # Don't let a Homebrew utility on the runner mask a dependency.
  for tool in 'flock' 'timeout' 'realpath'; do
    printf '#!/bin/bash\necho unexpected %s >>"$HOME/gnu"\nexit 99\n' "$tool" >"$home/tools/$tool"
    chmod +x "$home/tools/$tool"
  done
fi
echo "Host 1: $OSTYPE / $BASH_VERSION / $("$mux" -V)"
cat >"$home/tools/formation-qwen" <<'SH'
#!/bin/bash
set -eu
[[ "$1" == --endpoint ]]
case "$3" in
  --print-endpoint) echo "$2"; exit ;;
  --check) [[ -r "$4" ]]; exit ;;
esac
[[ -f "$3" && -t 0 && -t 1 ]]
formation whoami >"$HOME/$FORMATION_SELF.id"
formation report "ready-$FORMATION_SELF"
if [[ "$FORMATION_SELF" == heavy ]]; then
  tmux display-message -p -t "$TMUX_PANE" '#{pane_pid}' >"$HOME/shell.pid"
  exec python3 -I "$HOME/allocate.py"
fi
touch "$HOME/ready"
sleep 90
SH
chmod +x "$home/tools/formation-qwen"
cat >"$home/tools/codex-cache-safe" <<'SH'
#!/bin/bash
set -eu
[[ "${CODEX_CACHE_SAFE_CHECK_ONLY:-}" != 1 ]] || exit 0
[[ -t 0 && -t 1 && "$#" == 3 && "$1" == --no-daemon &&
   "$2" == --dangerously-bypass-approvals-and-sandbox &&
   "$3" == "Formation bootstrap."*"Briefing: $(cd "$HOME" && pwd -P)/brief file.md"*'credential-shaped bodies.' ]]
[[ "$FORMATION_PARENT" == owner && -n "$FORMATION_SESSION_ID" ]]
id="$("$FIXTURE_BIN/formation" whoami)"
printf '%s parent=%s\n' "$id" "$FORMATION_PARENT_PANE" >>"$HOME/$FORMATION_SELF.id"
sleep 90
SH
chmod +x "$home/tools/codex-cache-safe"
cat >"$home/allocate.py" <<'PY'
import os, subprocess, sys, time
from pathlib import Path

home = Path.home()
if len(sys.argv) == 1:
    data = b"P" * (64 * 1024 * 1024)
    (home / "parent.pid").write_text(str(os.getpid()))
    subprocess.Popen([sys.executable, "-I", __file__, "child"], start_new_session=True)
else:
    assert os.getsid(0) == os.getpid()
    (home / "child.pid").write_text(str(os.getpid()))
    data = b"C" * (64 * 1024 * 1024)
time.sleep(60)
PY

if [[ "$OSTYPE" == darwin* ]]; then
  # The command must keep its input, argv and exit code on normal completion.
  rc=0
  printf 'input\n' | /bin/bash "$bin/../lib/worker_memory.sh" 512 /bin/bash -c \
    'read -r marker && [[ "$marker" == input && "$1" == "\$HOME" ]] && exit 17' _ '$HOME' || rc=$?
  [[ "$rc" == 17 ]]
  # Simulate ps failing after the worker's new-session child is alive.
  python3 -I - "$bin/../lib/darwin_process.py" "$home" <<'PY'
import os, runpy, subprocess, sys, time
from pathlib import Path

script, directory = sys.argv[1:]
home = Path(directory)
os.environ["HOME"] = directory
def failed_ps(args, **kwargs):
    assert args[0] == "/bin/ps"
    for _ in range(200):
        if (home / "child.pid").exists():
            raise subprocess.CalledProcessError(1, args)
        time.sleep(0.025)
    raise AssertionError("child did not start")

subprocess.check_output = failed_ps
sys.argv = [script, "supervise", "512", sys.executable, "-I", str(home / "allocate.py")]
try:
    runpy.run_path(script, run_name="__main__")
except SystemExit as error:
    assert error.code == 70, error.code
else:
    raise AssertionError("monitor ignored ps failure")
for path in (home / "parent.pid", home / "child.pid"):
    for _ in range(100):
        try:
            os.kill(int(path.read_text()), 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    else:
        raise AssertionError(f"survived ps failure: {path}")
    path.unlink()
PY
fi

cat >"$home/owner" <<'SH'
set -Eeuo pipefail
trap 'echo "FAIL: owner line $LINENO" >&2' ERR
cd "$HOME"
wait_for() {
  local end=$((SECONDS + 20))
  until [[ -e "$1" ]]; do (( SECONDS < end )) || return 1; sleep 0.05; done
}
refuses() {
  local rc=0
  "$@" >refused 2>&1 || rc=$?
  [[ "$rc" == 8 ]]
  grep -q 'REFUSED' refused
}
formation register --cli claude owner
[[ "$(formation whoami)" == "owner pane=$TMUX_PANE context=worker" ]]
if [[ "$OSTYPE" == darwin* ]]; then
  refuses env TMUX_PANE="$SIBLING" formation whoami
  refuses env -u TMUX formation whoami
  refuses env -u TMUX -u TMUX_PANE formation whoami
  refuses env TMUX="${TMUX%,*,*},999999999,0" formation whoami
  mkdir forged
  cat >forged/tmux <<'FAKE'
#!/bin/bash
[[ "$1" == list-panes ]] || exit 1
server="${TMUX%,*}"
printf '%s %s 999999999 0\n' "${server##*,}" "$TMUX_PANE"
FAKE
  chmod +x forged/tmux
  refuses env PATH="$HOME/forged:$PATH" formation whoami
  refuses env -u FORMATION_TEST_FIXTURE formation whoami
fi
python3 -I - <<'PY'
import os, subprocess, sys

cmd = ["formation", "whoami"]
assert "owner pane=" in subprocess.check_output(cmd, start_new_session=True, text=True)
double = 'import subprocess, sys; sys.exit(subprocess.call(["formation", "whoami"], start_new_session=True))'
assert subprocess.call([sys.executable, "-I", "-c", double], start_new_session=True) == 8
PY
echo '# test' >"brief file.md"
if [[ "$OSTYPE" == darwin* ]]; then
  for setting in FORMATION_WORKER_MEMORY_MIB=0 FORMATION_RSS_INTERVAL_S=nan; do
    rc=0
    env "$setting" formation spawn --cli qwen "brief file.md" invalid || rc=$?
    [[ "$rc" == 2 ]]
  done
fi
FORMATION_WORKER_MEMORY_MIB=1 formation spawn --cli qwen --memory-mib 512 "brief file.md" normal >spawn
grep -q 'relay=READY' spawn
wait_for ready
grep -Eq '^normal pane=%[0-9]+ context=worker$' normal.id
formation inbox >inbox
grep -q 'ready-normal' inbox
formation msg normal followup >delivery
grep -q 'signal=relay-owned' delivery
if [[ "$OSTYPE" == darwin* ]]; then
  # Each allocation fits individually. Only the sum crosses 128 MiB.
  FORMATION_WORKER_MEMORY_MIB=128 FORMATION_RSS_INTERVAL_S=0.1 \
    formation spawn --cli qwen "brief file.md" heavy
  wait_for child.pid
  for file in shell.pid parent.pid child.pid; do
    pid="$(<"$file")"
    for i in {1..120}; do kill -0 "$pid" 2>/dev/null || break; sleep 0.05; done
    if kill -0 "$pid" 2>/dev/null; then echo "survived: $file" >&2; exit 1; fi
  done
  formation reap heavy
  [[ "$(formation whoami --pane)" == "$TMUX_PANE" && ! -e gnu ]]
fi
formation status >status
grep -q 'normal .*relay=READY' status
formation reap normal

# No shell reads pending keystrokes. The entire Codex bootstrap must still run once.
"$FIXTURE_TMUX" set-option -g default-command '/bin/sleep 90'
for placement in new-window split; do
  worker="probe-$placement"
  formation spawn --cli codex "--$placement" "brief file.md" "$worker" >spawn
  grep -q 'relay=READY' spawn
  pane="$(sed -n 's/.*pane=\(%[0-9]*\) .*/\1/p' spawn)"
  wait_for "$worker.id"
  printf '%s pane=%s context=worker parent=%s\n' "$worker" "$pane" "$TMUX_PANE" | cmp - "$worker.id"
  formation reap "$worker"
done
echo 'PASS: 2/2 Codex placements with an unresponsive default command'
SH

host=(env -i HOME="$home" SHELL=/bin/bash LANG="$lang" PATH="$home/tools:$bin:/usr/bin:/bin:/usr/sbin:/sbin"
      TMPDIR="$home" TMUX_TMPDIR="$home" FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$home/state"
      FIXTURE_BIN="$bin" FIXTURE_TMUX="$mux"
      FORMATION_RELAY_LOG_DIR="$home" FORMATION_RSS_INTERVAL_S=90 "$mux" -S "$home/socket")
sibling="$("${host[@]}" -f /dev/null new-session -d -P -F '#{pane_id}' -s fixture 'sleep 120')"
"${host[@]}" set-option -g default-command '/bin/bash --noprofile --norc -i'
"${host[@]}" new-window -d -e "SIBLING=$sibling" /bin/bash -c \
  '/bin/bash "$HOME/owner" >"$HOME/output" 2>&1; echo "$?" >"$HOME/result"'
for i in {1..600}; do [[ ! -s "$home/result" ]] || break; sleep 0.1; done
cat "$home/output"
if [[ ! -s "$home/result" || "$(<"$home/result")" != 0 ]]; then
  for pane in $("${host[@]}" list-panes -a -F '#{pane_id}'); do
    "${host[@]}" capture-pane -p -t "$pane"
  done
  exit 1
fi
[[ "$("${host[@]}" list-panes -a -F '#{pane_id}')" == "$sibling" ]]
echo "PASS: local pane proof, worker launch, relay, mailbox and reap"
