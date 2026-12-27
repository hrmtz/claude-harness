#!/bin/bash
# Exercise the local host with a private tmux server and offline CLIs.
set -Eeuo pipefail
trap 'echo "FAIL: test_host_portable line $LINENO" >&2' ERR
umask 077
unset TMUX TMUX_PANE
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
# Exercise the Darwin proof on Linux CI too, with a fixed process tree.
python3 -IB - "$bin/../lib/darwin_process.py" <<'PY'
import importlib.util
import os
import sys
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("darwin_process", sys.argv[1])
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
os.environ.update(TMUX="/private/fixture,20,0", TMUX_PANE="%4")
host.process_parent = {40: (30, False), 30: (20, False), 20: (1, True)}.__getitem__
os.getsid = lambda pid: pid


def check(expected, *listings):
    with patch.object(host.subprocess, "check_output", side_effect=listings) as listing:
        try:
            actual = host.prove_pane(40)
        except ValueError:
            actual = None
        assert actual == expected, (expected, actual)
        assert listing.call_count == len(listings), listing.call_count


valid, other = "20 %4 30 0\n", "20 %5 31 0\n"
caller = ("%4", 1, 30)
check(caller, valid)
check(caller, "20 \n", valid)
check(caller, *([valid + "20 \n"] * 3))
check(None, *([other + "20 %4\n"] * 3))
check(None, *([valid + "20 %4\n"] * 3))
check(None, *([valid + "20 %5 30\n"] * 3))
check(None, valid + "20 \n", other)
check(None, other)
check(None, "21 %5 31 0\n" + valid)
check(None, "20 broken 31 0\n" + valid)
os.environ["TMUX_PANE"] = "%5"
check(None, valid + other)
print("PASS 11/11 Darwin pane proof, bounded retries, snapshot isolation and refusals")
PY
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
if [[ "$FORMATION_SELF" == reviewer ]]; then exec sleep 90; fi
formation report "ready-$FORMATION_SELF"
if [[ "$FORMATION_SELF" == child ]]; then
  touch "$HOME/reported"
  until [[ -e "$HOME/sent" ]]; do sleep 0.05; done
  formation inbox >"$HOME/pulled"
  grep -q 'from:branch to:child' "$HOME/pulled"
  grep -q 'local followup' "$HOME/pulled"
  # A local worker cannot use the remote parent's environment as its identity.
  rc=0
  FORMATION_SELF=branch FORMATION_PARENT=lead FORMATION_REMOTE_DIR="$HOME/remote" \
    formation msg child impersonated >"$HOME/impersonation" 2>&1 || rc=$?
  [[ "$rc" == 8 ]]
  # A locally spawned worker can inherit the host-2 orchestrator's route (#729).
  formation spawn --cli qwen --memory-mib 512 "$3" reviewer >"$HOME/reviewer.spawn"
  export FORMATION_REMOTE_DIR="$HOME/remote" FORMATION_PARENT=lead \
    FORMATION_PARENT_PANE=%999 FORMATION_SESSION_ID=inherited
  formation msg reviewer 'nested followup' >"$HOME/nested-delivery"
  grep -q 'signal=relay-owned' "$HOME/nested-delivery"
  formation msg normal 'local peer' >"$HOME/peer-delivery"
  rc=0
  formation msg missing rejected >/dev/null 2>&1 || rc=$?
  [[ "$rc" == 8 ]]
  formation reap reviewer
  touch "$HOME/read"
fi
if [[ "$FORMATION_SELF" == heavy ]]; then
  tmux display-message -p -t "$TMUX_PANE" '#{pane_pid}' >"$HOME/shell.pid"
  exec python3 -I "$HOME/allocate.py"
fi
touch "$HOME/ready"
sleep 90
SH
chmod +x "$home/tools/formation-qwen"
# Keep the login shell on the fixture CLIs even when /etc/profile resets PATH.
echo 'export PATH="$HOME/tools:$FIXTURE_BIN:$PATH"' >"$home/.bash_profile"
cat >"$home/tools/codex-cache-safe" <<'SH'
#!/bin/bash
set -eu
if [[ "${CODEX_CACHE_SAFE_CHECK_ONLY:-}" == 1 ]]; then
  [[ "${FIXTURE_CACHE_REFUSE:-}" != 1 ]] || exit 70
  touch "$HOME/cache-checked"
  exit 0
fi
if [[ "$1" == --formation-queue ]]; then
  [[ ! -f "$HOME/refuse-handoff" ]] || exit 70
  printf R >&"$3"
  IFS= read -r -d '' message <&"$3"
  set -- queue --thread "$2" --message "$message"
  [[ "$#" == 5 && "$2" == --thread && "$4" == --message &&
     -f "$CODEX_HOME/sessions/rollout-fixture-$3.jsonl" ]] || exit 1
  if [[ "$5" == "Formation hook check "* ]]; then
    python3 -I "$FIXTURE_BIN/../tests/test_codex_gate.py" --retry "$5" "$3"
    echo checked >>"$HOME/retries"
    exit 0
  fi
  [[ "$5" == "Formation bootstrap."*"Briefing: $(cd "$HOME" && pwd -P)/brief file.md"*'credential-shaped bodies.' ]] || exit 1
  if [[ "$5" == *"'probe-uncertain'"* ]]; then
    echo attempted >>"$HOME/uncertain"
    exit 70
  fi
  echo delivered >>"$HOME/deliveries"
  exit 0
fi
[[ -t 0 && -t 1 && "$FORMATION_PARENT" == owner && -n "$FORMATION_SESSION_ID" ]]
seed="${!#}"
case "${0##*/}" in
  codex-cache-safe)
    [[ -f "$HOME/cache-checked" && -t 0 && -t 1 && "$#" == 3 && "$1" == --no-daemon &&
       "$2" == --dangerously-bypass-approvals-and-sandbox &&
       "$3" == "Formation hook check "* && "$3" != *"brief file.md"* ]] || exit 1
    rm "$HOME/cache-checked"
    python3 -I "$FIXTURE_BIN/../tests/test_codex_gate.py" --record "$seed" ;;
  grok) [[ "$1" == --no-leader && "$#" == 5 ]] ;;
  agy) [[ "$1" == --no-server && "$5" == -i && "$#" == 6 ]] ;;
  claude)
    [[ "$1" == --name && "$2" == "formation-$FORMATION_SELF" ]]
    while [[ $# -gt 1 && "$1" != --settings ]]; do shift; done
    [[ "$1" == --settings && "$3" == --append-system-prompt && "$#" == 5 ]]
    jq -e '.promptSuggestionEnabled == false' <<<"$2" >/dev/null
    [[ "$seed" == "Formation bootstrap. Your Formation identity is '$FORMATION_SELF'"* &&
       "${seed#Formation bootstrap.}" != *'Formation bootstrap.'* ]]
    stty raw -echo
    printf '\033[?2004h'
    case "$FORMATION_SELF" in
      probe-claude-new-window)
        # Leave a stale empty editor up through both of the old Enter delays.
        printf 'You have mail · /letter\r\n──────────\r\n❯\302\240 \r\n──────────'
        sleep 2 ;;
      probe-claude-split) : ;;
      probe-trust|probe-approval|probe-reported)
        if [[ "$FORMATION_SELF" == probe-reported ]]; then
          # The turn already started and scrolled away before a tool approval.
          formation report "fixture started" 2>/dev/null
        fi
        if [[ "$FORMATION_SELF" == probe-trust ]]; then
          printf 'Quick safety check: do you trust this folder?\r\n ❯ No, exit\r\n   Yes, I trust this folder\r\n enter to confirm · esc to cancel'
        else
          # A dialog can overlay an earlier input box.
          printf '│ >\r\nThis command requires approval\r\n❯ Yes\r\n  No'
        fi
        if IFS= read -r -n 1 _; then touch "$HOME/unexpected-key"; fi
        exit 1 ;;
      probe-draft|probe-clipped|probe-overlay)
        if [[ "$FORMATION_SELF" == probe-draft ]]; then
          printf '──────────\r\n❯\302\240[Pasted text #1 +2 lines]\r\n──────────'
        else
          printf '❯ %s\r\n──────────' "${seed%%$'\n'*}"
          if [[ "$FORMATION_SELF" == probe-overlay ]]; then
            printf '\r\n❯\302\240 \r\n──────────\r\nThis command requires approval\r\n❯ Yes'
          fi
        fi
        if IFS= read -r -n 1 _; then touch "$HOME/unexpected-key"; fi
        exit 1 ;;
      *) exit 1 ;;
    esac
    # This TUI drops the first Enter. The initial argument needs no tty input.
    echo submitted >>"$HOME/$FORMATION_SELF.submits"
    if [[ "$FORMATION_SELF" == probe-claude-split ]]; then
      printf '❯\302\240Formation bootstrap. Your Formation\r\n  identity is %s\r\nWorking… esc to interrupt' "'$FORMATION_SELF'"
    else
      printf '\033[H\033[2J❯\302\240%s\r\n──────────\r\n❯\302\240 \r\n──────────' "${seed%%$'\n'*}"
    fi
    if IFS= read -r -t 1 -n 1 _; then touch "$HOME/unexpected-key"; fi
    stty sane ;;
  *) exit 1 ;;
esac
if [[ "${0##*/}" != codex-cache-safe ]]; then
  [[ "$seed" == "Formation bootstrap."*"identity is '$FORMATION_SELF'"*"Briefing: $(cd "$HOME" && pwd -P)/brief file.md"*'credential-shaped bodies.' ]] || exit 1
fi
id="$("$FIXTURE_BIN/formation" whoami)"
printf '%s parent=%s\n' "$id" "$FORMATION_PARENT_PANE" >>"$HOME/$FORMATION_SELF.id"
sleep 90
SH
chmod +x "$home/tools/codex-cache-safe"
for cli in claude grok agy; do ln -s codex-cache-safe "$home/tools/$cli"; done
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
    for _ in range(1200):
        if not (home / "hold").exists():
            break
        time.sleep(0.025)
    else:
        sys.exit("allocation was never released")
    data = b"C" * (64 * 1024 * 1024)
    (home / "allocated").touch()
time.sleep(60)
PY

if [[ "$OSTYPE" == darwin* ]]; then
  # The command must keep its input, argv and exit code on normal completion.
  rc=0
  printf 'input\n' | /bin/bash "$bin/../lib/worker_memory.sh" 512 /bin/bash -c \
    'read -r marker && [[ "$marker" == input && "$1" == "\$HOME" ]] && exit 17' _ '$HOME' || rc=$?
  [[ "$rc" == 17 ]]
  # A failed and a late ps after the worker's new-session child is alive must
  # keep the tree (#722). The next reading above the limit still stops all of
  # it. test_rss_stall.py covers what libproc measures during the misses.
  python3 -I - "$bin/../lib/darwin_process.py" "$home" <<'PY'
import os, runpy, subprocess, sys, time
from pathlib import Path

script, directory = sys.argv[1:]
home = Path(directory)
os.environ["HOME"] = directory
real = subprocess.check_output
calls = []
(home / "hold").touch()


def wait_for(name):
    for _ in range(200):
        if (home / name).exists():
            return
        time.sleep(0.025)
    raise AssertionError(f"missing {name}")

def failed_ps(args, **kwargs):
    assert args == ["/bin/ps", "-axo", "pid=,ppid="]
    wait_for("child.pid")
    calls.append(args)
    if len(calls) == 1:
        raise subprocess.CalledProcessError(1, args)
    if len(calls) == 2:
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])
    for path in (home / "parent.pid", home / "child.pid"):
        os.kill(int(path.read_text()), 0)
    # The second 64 MiB allocation puts the real tree above the limit.
    (home / "hold").unlink()
    wait_for("allocated")
    return real(args, **kwargs)

subprocess.check_output = failed_ps
sys.argv = [script, "supervise", "128", sys.executable, "-I", str(home / "allocate.py")]
try:
    runpy.run_path(script, run_name="__main__")
except SystemExit as error:
    assert error.code == 137 and len(calls) == 3, (error.code, len(calls))
else:
    raise AssertionError("monitor did not exit")
for path in (home / "parent.pid", home / "child.pid"):
    for _ in range(100):
        try:
            os.kill(int(path.read_text()), 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    else:
        raise AssertionError(f"survived the overrun: {path}")
    path.unlink()
print("PASS: 2/2 failed listings kept the tree, 2/2 processes stopped on overrun")
PY
fi

cat >"$home/transport" <<'SH'
#!/bin/bash
set -eu
[[ "${10}" == fixture.invalid && "${12}" == remote-ingest ]]
to="$(awk '/^$/ { body=1 } !body && /^to=/ { print substr($0,4) }')"
echo "$to" >>"$HOME/calls"
if [[ "$to" == peer ]]; then echo 'ok seq=1 dup=0 signal=unavailable'; exit 0; fi
echo 'refused=2 reason=recipient'
exit 2
SH
chmod +x "$home/transport"

cat >"$home/owner" <<'SH'
set -Eeuo pipefail
trap 'echo "FAIL: ${FORMATION_SELF:-owner} line $LINENO" >&2' ERR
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
# A host-2 worker has a spawn claim and pane lock, but no local worker row.
if [[ "${FORMATION_SELF:-}" == branch ]]; then
  mux="$FORMATION_REMOTE_TMUX"
  dir="$FORMATION_REMOTE_DIR"
  [[ "$(command -v formation)" == "$FORMATION_BIN" && "$dir" == "$HOME/remote" ]]
  sid=12345678-1234-1234-1234-123456789abc
  mkdir -p "$dir/w" "$dir/s/$sid"
  echo "$sid" >"$dir/w/branch"
  "$mux" set-option -pt "$TMUX_PANE" @formation_identity_locked branch
  "$mux" set-option -pt "$TMUX_PANE" @formation_spawn_id "$sid"
  "$mux" display-message -p -t "$TMUX_PANE" '#{pid} #{pane_id}' >"$dir/s/$sid/pane"
  printf '%064d\n' 7 >"$dir/s/$sid/token"
  formation spawn --cli qwen --memory-mib 512 "brief file.md" child >child.spawn
  wait_for reported
  [[ "$(formation inbox --count)" == "1 "* ]]
  formation inbox >local-inbox
  grep -q 'ready-child' local-inbox
  [[ "$(formation inbox)" == '(empty)' ]]
  formation msg child 'local followup' >local-delivery || {
    echo "FAIL: child msg exited $?" >&2
    exit 1
  }
  grep -q 'signal=relay-owned' local-delivery
  touch sent
  wait_for read
  [[ ! -e calls ]]
  refuses env FORMATION_SELF=other formation msg child spoofed
  refuses env FORMATION_REMOTE_DIR="$HOME/stale" formation msg child stale
  read -r _ child_pane _ <child.id
  "$mux" set-option -pt "${child_pane#pane=}" @formation_identity_locked recycled
  refuses formation msg child recycled
  "$mux" set-option -pt "${child_pane#pane=}" @formation_identity_locked child
  rc=0
  formation msg --inject child forbidden 2>/dev/null || rc=$?
  [[ "$rc" == 2 ]]
  rc=0
  formation msg child 'fixture_password=synthetic' 2>/dev/null || rc=$?
  [[ "$rc" == 3 && ! -e calls ]]
  # Even a matching child row must not shadow the host-1 parent.
  for target in normal lead child; do
    parent=lead
    if [[ "$target" == child ]]; then parent=child; fi
    rc=0
    FORMATION_PARENT="$parent" formation msg "$target" rejected >remote-reply || rc=$?
    [[ "$rc" == 2 && "$(<remote-reply)" == 'refused=2 reason=recipient' ]]
  done
  formation msg peer forwarded >peer-reply
  [[ "$(<calls)" == $'normal\nlead\nchild\npeer' ]]
  formation reap child
  exit 0
fi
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
"$FORMATION_REMOTE_TMUX" new-session -d -s formation-branch -e FORMATION_SELF=branch -e FORMATION_PARENT=lead \
  -e "FORMATION_REMOTE_DIR=$HOME/remote" -e FORMATION_REMOTE_TARGET=fixture.invalid \
  -e FORMATION_HOST_LABEL=fixture -e FORMATION_REMOTE_INGEST_CMD=/opt/formation \
  -e "FORMATION_REMOTE_SSH=$HOME/transport" /bin/bash -c \
  '/bin/bash "$HOME/owner" >"$HOME/branch-output" 2>&1; echo "$?" >"$HOME/branch-rc"; mv "$HOME/branch-rc" "$HOME/branch-result"'
wait_for branch-result
[[ "$(<branch-result)" == 0 ]] || exit 1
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

# No shell reads pending keystrokes. The entire bootstrap must still run once.
"$FIXTURE_TMUX" set-option -g default-command '/bin/sleep 90'
rc=0
FIXTURE_CACHE_REFUSE=1 formation spawn --cli codex "brief file.md" probe-stale >spawn 2>&1 || rc=$?
[[ "$rc" == 70 && ! -e probe-stale.id && ! -e deliveries ]] || exit 1
grep -Fq 'Codex cache preflight failed (exit 70). No worker started.' spawn
jq -se 'all(.[]; .id != "probe-stale")' "$HOME/state/formation/registry.jsonl" >/dev/null
echo 'PASS: 1/1 cache refusal stopped spawn before the hook check'
for cli in codex claude grok agy; do
  for placement in new-window split; do
    worker="probe-$cli-$placement"
    formation spawn --cli "$cli" "--$placement" "brief file.md" "$worker" >spawn
    grep -q 'relay=READY' spawn
    pane="$(sed -n 's/.*pane=\(%[0-9]*\) .*/\1/p' spawn)"
    count="$("$FIXTURE_TMUX" display-message -p -t "$pane" '#{window_panes}')"
    [[ "$placement:$count" == new-window:1 || "$placement:$count" == split:2 ]]
    wait_for "$worker.id"
    printf '%s pane=%s context=worker parent=%s\n' "$worker" "$pane" "$TMUX_PANE" | cmp - "$worker.id"
    if [[ "$cli" == claude ]]; then
      [[ "$(<"$worker.submits")" == submitted && ! -e unexpected-key ]]
    fi
    formation reap "$worker"
  done
  echo "PASS: 2/2 $cli placements with an unresponsive default command"
done
echo 'PASS: 8/8 local placements, including 2/2 Claude initial prompts with no keystrokes'
[[ "$(wc -l < deliveries)" -eq 2 ]] || exit 1

for worker in probe-trust probe-approval probe-draft probe-clipped probe-overlay; do
  rc=0
  FORMATION_SUBMIT_CONFIRM_S=3 formation spawn --cli claude --sandbox "brief file.md" "$worker" >spawn 2>&1 || rc=$?
  [[ "$rc" == 11 && ! -e unexpected-key && ! -e "$worker.submits" ]]
  grep -q 'relay=READY' spawn
  pane="$(jq -ser --arg id "$worker" 'map(select(.id == $id)) | select(length == 1) | .[0].pane_id' "$FORMATION_HOME/formation/registry.jsonl")"
  [[ "$("$FIXTURE_TMUX" display-message -p -t "$pane" '#{pane_dead}|#{@formation_identity_locked}')" == "0|$worker" ]]
  tail -n 1 spawn | grep -Fq "seed unconfirmed: check pane $pane. The seed was passed as an argument."
  if grep -Eiq 'a draft|press Enter|a human submits|then retry' spawn; then exit 1; fi
  case "$worker" in
    probe-trust) "$FIXTURE_TMUX" capture-pane -p -J -t "$pane" | grep -F 'trust this folder?' >/dev/null ;;
    probe-approval) "$FIXTURE_TMUX" capture-pane -p -J -t "$pane" | grep -F 'requires approval' >/dev/null ;;
  esac
  formation reap "$worker"
done
echo 'PASS: 5/5 Claude dialogs and ambiguous editors kept the worker and warned without input'

formation spawn --cli claude --sandbox "brief file.md" probe-reported >spawn
grep -q 'relay=READY' spawn
[[ ! -e unexpected-key ]]
formation reap probe-reported
echo 'PASS: a report from this Claude session survived a later dialog'

rc=0
formation spawn --cli codex "brief file.md" probe-retry >spawn 2>&1 || rc=$?
[[ "$rc" == 1 && "$(wc -l < deliveries)" -eq 2 ]] || exit 1
grep -Fq 'DENY=fail ALLOW=pass' spawn
registry="$HOME/state/formation/registry.jsonl"
pending="$(jq -er 'select(.id == "probe-retry" and .briefing == "" and .goal == null) | .session_id' "$registry")"
[[ -s "$HOME/state/formation/codex-gate-$pending" ]] || exit 1
formation status >held
grep -Fq 'Briefing held for hook check' held
jq -se --arg sid "$pending" 'map(select(.session_id == $sid)) |
  length == 1 and (.[0] | .from == "formation-relay" and .to == "owner" and
    (.body | contains("[APPROVAL] worker=probe-retry pane=%") and contains("/hooks") and
     contains("formation gate probe-retry") and (contains("brief file.md") | not)))' \
    "$HOME/state/mailbox/log.jsonl" >/dev/null
"$FIXTURE_TMUX" new-window -d /bin/bash -c '
  formation register --cli claude peer >/dev/null || exit 1
  formation gate probe-retry >"$HOME/foreign.log" 2>&1
  echo "$?" >"$HOME/foreign.rc"'
wait_for foreign.rc
[[ "$(<foreign.rc)" == 2 && ! -e retries ]] || exit 1
cp "brief file.md" original
echo changed >>"brief file.md"
rc=0
formation gate probe-retry >changed 2>&1 || rc=$?
[[ "$rc" == 1 && "$(wc -l < deliveries)" -eq 2 && "$(wc -l < retries)" -eq 1 ]] || exit 1
grep -Fq 'briefing changed' changed
mv original "brief file.md"
formation gate probe-retry >retry
grep -q 'relay=READY' retry
rc=0
formation gate probe-retry >/dev/null 2>&1 || rc=$?
[[ "$rc" == 2 && "$(wc -l < deliveries)" -eq 3 && "$(wc -l < retries)" -eq 2 &&
   ! -e "$HOME/state/formation/codex-gate-$pending" ]] || exit 1
formation reap probe-retry
echo 'PASS: 6/6 held, one alert, foreign parent and changed file refused, fresh retry and duplicate refusal'
rc=0
formation spawn --cli codex "brief file.md" probe-uncertain >spawn 2>&1 || rc=$?
[[ "$rc" == 1 && "$(wc -l < uncertain)" -eq 1 ]] || exit 1
grep -Fq 'delivery unconfirmed' spawn
pending="$(jq -er 'select(.id == "probe-uncertain") | .session_id' "$registry")"
[[ -s "$HOME/state/formation/codex-gate-$pending.sending" ]] || exit 1
formation status >uncertain-status
grep -Fq 'Briefing delivery unconfirmed' uncertain-status
rc=0
formation gate probe-uncertain >/dev/null 2>&1 || rc=$?
[[ "$rc" == 2 && "$(wc -l < uncertain)" -eq 1 && "$(wc -l < deliveries)" -eq 3 ]] || exit 1
formation reap probe-uncertain
[[ ! -e "$HOME/state/formation/codex-gate-$pending.sending" ]] || exit 1
echo 'PASS: 3/3 uncertain enqueue, no replay and reap cleanup'
touch refuse-handoff
rc=0
formation spawn --cli codex "brief file.md" probe-preflight >spawn 2>&1 || rc=$?
[[ "$rc" == 1 && "$(wc -l < deliveries)" -eq 3 ]] || exit 1
pending="$(jq -er 'select(.id == "probe-preflight" and .briefing == "") | .session_id' "$registry")"
gate_file="$HOME/state/formation/codex-gate-$pending"
[[ -s "$gate_file" && ! -e "$gate_file.sending" ]] || exit 1
formation status >held
grep -Fq 'Briefing held for hook check or cache preflight' held
jq -se --arg sid "$pending" 'map(select(.session_id == $sid)) |
  length == 1 and (.[0] | .from == "formation-relay" and .to == "owner" and
    (.body | contains("[APPROVAL] worker=probe-preflight pane=%") and contains("DENY=pass ALLOW=pass")
     and contains("preflight refused") and contains("formation gate probe-preflight")
     and (contains("unconfirmed") | not)))' "$HOME/state/mailbox/log.jsonl" >/dev/null
rc=0
formation gate probe-preflight >retry 2>&1 || rc=$?
[[ "$rc" == 1 && -s "$gate_file" && ! -e "$gate_file.sending" && "$(wc -l < retries)" -eq 2 ]] || exit 1
grep -Fq 'DENY/ALLOW unverified. Codex queue preflight refused' retry
rm refuse-handoff
formation gate probe-preflight >retry
grep -q 'relay=READY' retry
rc=0
formation gate probe-preflight >/dev/null 2>&1 || rc=$?
[[ "$rc" == 2 && ! -e "$gate_file" && ! -e "$gate_file.sending" &&
   "$(wc -l < deliveries)" -eq 4 && "$(wc -l < retries)" -eq 3 ]] || exit 1
formation reap probe-preflight
echo 'PASS: 5/5 queue preflight holds, one alert, refused probe, recovery and no replay'
SH

host=(env -i HOME="$home" HISTFILE=/dev/null SHELL=/bin/bash LANG="$lang" PATH="$home/tools:$bin:/usr/bin:/bin:/usr/sbin:/sbin"
      TMPDIR="$home" TMUX_TMPDIR="$home" FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$home/state"
      FIXTURE_BIN="$bin" FIXTURE_TMUX="$mux" CODEX_HOME="$home/.codex"
      FORMATION_RELAY_LOG_DIR="$home" FORMATION_RSS_INTERVAL_S=90 FORMATION_REMOTE_TMUX="$mux"
      FORMATION_BIN="$bin/formation" "$mux" -S "$home/socket")
sibling="$("${host[@]}" -f /dev/null new-session -d -P -F '#{pane_id}' -s fixture 'sleep 120')"
"${host[@]}" set-option -g default-command '/bin/bash --noprofile --norc -i'
"${host[@]}" new-window -d -e "SIBLING=$sibling" /bin/bash -c \
  '/bin/bash "$HOME/owner" >"$HOME/output" 2>&1; echo "$?" >"$HOME/result"'
for i in {1..1000}; do [[ ! -s "$home/result" ]] || break; sleep 0.1; done
cat "$home/output"
if [[ ! -s "$home/branch-result" || "$(<"$home/branch-result")" != 0 || ! -e "$home/read" ]]; then
  grep '^FAIL:' "$home/branch-output" || :
  echo "FAIL: remote worker did not complete child delivery" >&2
  exit 1
fi
jq -se 'map(select(.from == "branch" or .to == "child")) | length == 1 and
  (.[0] | .from == "branch" and .to == "child" and .body == "local followup")' \
  "$home/state/mailbox/log.jsonl" >/dev/null
echo 'PASS: host-2 child round trip, remote routing and refusal controls (12/12)'
jq -se 'map(select(.from == "child")) |
  map([.to, .body]) == [["branch", "ready-child"], ["reviewer", "nested followup"], ["normal", "local peer"]]
  and (map(.session_id) | unique | length == 1)' \
  "$home/state/mailbox/log.jsonl" >/dev/null
echo 'PASS: nested worker reached its reviewer and a local peer, refused an unknown recipient (3/3)'
if [[ ! -s "$home/result" || "$(<"$home/result")" != 0 ]]; then
  for pane in $("${host[@]}" list-panes -a -F '#{pane_id}'); do
    "${host[@]}" capture-pane -p -t "$pane"
  done
  exit 1
fi
[[ "$("${host[@]}" list-panes -a -F '#{pane_id}')" == "$sibling" ]]
echo "PASS: local pane proof, worker launch, relay, mailbox and reap"
