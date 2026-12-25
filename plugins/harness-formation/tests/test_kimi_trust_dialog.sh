#!/bin/bash
# #764. Kimi's "Trust this project?" dialog must be named, and the pane kept,
# until the parent opts in with --trust-cwd. Private tmux server, fake TUI.
set -euo pipefail
trap 'echo "FAIL: test_kimi_trust_dialog line $LINENO" >&2' ERR

here="$(cd "$(dirname "$0")" && pwd)"
bin="$(cd "$here/../bin" && pwd -P)"
mux="$(command -v tmux)"
command -v tmux >/dev/null
home="$(mktemp -d /tmp/formation-kimi-trust.XXXXXXXX)"
cleanup() {
  [[ "${home:-}" == /tmp/formation-kimi-trust.* ]] || return 0
  local file pid
  for file in "$home"/state/formation/*.relay_pid "$home"/state/formation/*.relay_starting_pid; do
    [[ -f "$file" ]] || continue
    pid="$(<"$file")"
    if [[ "$pid" =~ ^[1-9][0-9]*$ ]]; then kill "$pid" 2>/dev/null || true; fi
  done
  "$mux" -S "$home/socket" kill-server >/dev/null 2>&1 || true
  rm -rf "${home:?}"
}
trap 'cleanup' EXIT

lang=C.UTF-8
[[ "$OSTYPE" != darwin* ]] || lang=en_US.UTF-8
mkdir -p "$home/tools" "$home/logs"
cat >"$home/tools/kimi" <<'SH'
#!/bin/bash
# Fake Kimi TUI. FORMATION_SELF selects the screen. Logs stay under KIMI_FIXTURE_LOG.
set -u
log="${KIMI_FIXTURE_LOG:?}/$FORMATION_SELF"
: >"$log.trace"
echo "args=$*" >>"$log.trace"
[[ -t 0 ]] || { echo notty >>"$log.trace"; exit 1; }
stty raw -echo
case "$FORMATION_SELF" in
  trust|answer)
    printf 'Trust this project?\r\n  ❯ Trust and continue\r\n    Exit\r\n' ;;
  other)
    printf 'This command requires approval\r\n❯ Yes\r\n  No\r\n' ;;
  ready)
    ;; # prompt is drawn once, below, after an optional trust answer
  *) echo "bad mode $FORMATION_SELF" >>"$log.trace"; exit 1 ;;
esac
if [[ "$FORMATION_SELF" == trust || "$FORMATION_SELF" == other ]]; then
  OUT="$log.bytes" perl -e '
    use strict; use warnings;
    use IO::Select;
    my $sel = IO::Select->new(\*STDIN);
    my $buf = "";
    my $deadline = time + 3;
    while (time < $deadline) {
      my $left = $deadline - time;
      last if $left <= 0;
      if ($sel->can_read($left)) {
        my $got = sysread STDIN, $buf, 64, length $buf;
        last if !defined $got || $got == 0;
      } else {
        last;
      }
    }
    open my $fh, ">", $ENV{OUT} or exit 2;
    print $fh length $buf;
  '
  echo "bytes=$(<"$log.bytes")" >>"$log.trace"
  sleep 30
  exit 0
fi
if [[ "$FORMATION_SELF" == answer ]]; then
  perl -e '
    use strict; use warnings;
    use IO::Select;
    my $sel = IO::Select->new(\*STDIN);
    my $buf = "";
    my $deadline = time + 20;
    until ($buf =~ /\r/) {
      die "no enter\n" if time >= $deadline || !$sel->can_read($deadline - time);
      sysread(STDIN, $buf, 1, length $buf) or die "eof\n";
    }
    die "extra enter\n" if $buf =~ /\r.*\r/s;
  ' || { echo 'answer-failed' >>"$log.trace"; exit 1; }
  echo 1 >"$log.answered"
fi
printf '\033[?2004h\033[2J\033[H│ >\r\n'
# Copy $1 before the match scope ends. An until/while condition restores it.
OUT="$log.seed" perl -e '
  use strict; use warnings;
  use IO::Select;
  my $sel = IO::Select->new(\*STDIN);
  my $in = "";
  my $body;
  my $deadline = time + 20;
  for (;;) {
    if ($in =~ /\e\[200~(.*?)\e\[201~/s) {
      $body = $1;
      $body =~ tr/\r/\n/;
      last;
    }
    die "no paste\n" if time >= $deadline || !$sel->can_read($deadline - time);
    sysread(STDIN, $in, 4096, length $in) or die "eof\n";
  }
  open my $fh, ">", $ENV{OUT} or die "open\n";
  $fh->autoflush(1);
  print $fh $body;
' || { echo "paste-rc=$?" >>"$log.trace"; exit 1; }
printf 'Session: session_fixture\r\n'
# A second bracketed paste means the seed was sent twice.
EXTRA="$log.extra" perl -e '
  use strict; use warnings;
  use IO::Select;
  my $sel = IO::Select->new(\*STDIN);
  my $more = "";
  my $deadline = time + 3;
  while (time < $deadline) {
    my $left = $deadline - time;
    last if $left <= 0;
    if ($sel->can_read($left)) {
      my $got = sysread STDIN, $more, 256, length $more;
      last if !defined $got || $got == 0;
      if ($more =~ /\e\[200~/) {
        open my $fh, ">", $ENV{EXTRA} or exit 2;
        print $fh "1";
        exit 0;
      }
    } else {
      last;
    }
  }
' || true
echo seeded >>"$log.trace"
sleep 60
SH
chmod +x "$home/tools/kimi"
printf '## Mission\nCheck the Kimi trust dialog.\n' >"$home/brief.md"

cat >"$home/owner" <<'SH'
set -euo pipefail
trap 'echo "FAIL: owner line $LINENO" >&2' ERR
cd "$HOME"
dir="$(pwd -P)"
formation register --cli claude owner >/dev/null
panes() { tmux list-panes -a -F '#{pane_id}' | sort; }
fail() {
  echo "FAIL: $*" >&2
  local file
  for file in "$HOME"/spawn.*; do
    [[ -f "$file" ]] || continue
    echo "---- $file ----" >&2
    cat "$file" >&2
  done
  echo "---- panes ----" >&2
  tmux list-panes -a -F '#{pane_id} #{pane_dead} #{pane_current_command}' >&2 || true
  echo "---- logs ----" >&2
  ls -l "$HOME/logs" >&2 || true
  local logf
  for logf in "$HOME"/logs/*; do
    [[ -f "$logf" ]] || continue
    echo "---- $logf ----" >&2
    cat "$logf" >&2
  done
  local id
  for id in $(tmux list-panes -a -F '#{pane_id}'); do
    echo "==== capture $id ====" >&2
    tmux capture-pane -p -t "$id" -S -40 >&2 || true
  done
  exit 1
}

before="$(panes)"
rc=0
formation spawn --cli kimi "$HOME/brief.md" trust >"$HOME/spawn.trust" 2>&1 || rc=$?
after="$(panes)"
kept="$(comm -13 <(printf '%s\n' "$before") <(printf '%s\n' "$after"))"
[[ "$rc" == 10 ]] || fail "trust rc=$rc"
grep -F "kimi trust dialog for $dir" "$HOME/spawn.trust" || fail "trust message"
[[ "$(printf '%s\n' "$kept" | grep -c .)" == 1 ]] || fail "trust pane not kept: [$kept]"
grep -q 'did not confirm seed submission' "$HOME/spawn.trust" && fail "generic rc=10 text"
if [[ -s "$FORMATION_HOME/formation/registry.jsonl" ]]; then
  jq -se --arg id trust 'all(.[]; .id != $id)' "$FORMATION_HOME/formation/registry.jsonl" >/dev/null ||
    fail "trust worker was registered"
fi
[[ ! -e "$FORMATION_HOME/formation/trust.relay_pid" ]] || fail "trust relay started"
end=$((SECONDS + 10))
until [[ -f "$HOME/logs/trust.bytes" ]]; do
  (( SECONDS < end )) || fail "trust byte log missing"
  sleep 0.1
done
[[ "$(<"$HOME/logs/trust.bytes")" == 0 ]] || fail "trust typed $(<"$HOME/logs/trust.bytes") bytes"
echo 'PASS: trust dialog named, pane kept, nothing typed'

before="$(panes)"
rc=0
formation spawn --cli kimi "$HOME/brief.md" other >"$HOME/spawn.other" 2>&1 || rc=$?
after="$(panes)"
kept="$(comm -13 <(printf '%s\n' "$before") <(printf '%s\n' "$after"))"
[[ "$rc" == 10 && -z "$kept" ]] || fail "other dialog rc=$rc kept=[$kept]"
grep -q 'did not confirm seed submission' "$HOME/spawn.other" || fail "other dialog message"
grep -q 'kimi trust dialog' "$HOME/spawn.other" && fail "other dialog named as trust"
echo 'PASS: a different dialog still closes the pane'

rc=0
formation spawn --cli kimi "$HOME/brief.md" ready >"$HOME/spawn.ready" 2>&1 || rc=$?
[[ "$rc" == 0 ]] || fail "ready rc=$rc"
grep -q 'relay=READY' "$HOME/spawn.ready" || fail "ready relay"
grep -q 'Formation bootstrap.' "$HOME/logs/ready.seed" || fail "ready seed"
[[ ! -e "$HOME/logs/ready.answered" ]] || fail "ready answered a dialog"
[[ ! -e "$HOME/logs/ready.extra" ]] || fail "ready seeded twice"
formation reap ready >/dev/null
echo 'PASS: normal Kimi start seeded once'

rc=0
formation spawn --cli kimi --trust-cwd "$HOME/brief.md" answer >"$HOME/spawn.answer" 2>&1 || rc=$?
[[ "$rc" == 0 ]] || fail "answer rc=$rc $(cat "$HOME/spawn.answer")"
[[ "$(<"$HOME/logs/answer.answered")" == 1 ]] || fail "dialog not answered once"
grep -q 'Formation bootstrap.' "$HOME/logs/answer.seed" || fail "answered seed missing"
# One paste body, not two copies glued by a second bracketed paste.
[[ "$(grep -c 'Formation bootstrap.' "$HOME/logs/answer.seed")" == 1 ]] || fail "seed pasted more than once"
[[ ! -e "$HOME/logs/answer.extra" ]] || fail "second paste"
formation reap answer >/dev/null
echo 'PASS: --trust-cwd answered once and seeded once'

rc=0
formation spawn --cli claude --trust-cwd "$HOME/brief.md" no-claude >"$HOME/spawn.claude" 2>&1 || rc=$?
[[ "$rc" == 2 ]] || fail "claude flag rc=$rc"
# BSD grep treats a leading -- in the pattern as an option.
grep -F -e '--trust-cwd is only for a local --cli kimi' "$HOME/spawn.claude" || fail "claude flag message"
echo 'PASS: --trust-cwd refused for Claude'

rc=0
formation spawn --host nowhere --cli kimi --trust-cwd "$HOME/brief.md" no-host >"$HOME/spawn.host" 2>&1 || rc=$?
[[ "$rc" == 2 ]] || fail "host flag rc=$rc"
grep -F -e '--trust-cwd is only for a local --cli kimi' "$HOME/spawn.host" || fail "host flag message"
echo 'PASS: --trust-cwd refused for --host'
SH

host=(env -i HOME="$home" HISTFILE=/dev/null SHELL=/bin/bash LANG="$lang" \
  PATH="$home/tools:$bin:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin" \
  TMPDIR="$home" TMUX_TMPDIR="$home" FORMATION_TEST_FIXTURE=1 FORMATION_HOME="$home/state" \
  KIMI_FIXTURE_LOG="$home/logs" \
  FORMATION_RELAY_LOG_DIR="$home" FORMATION_RSS_INTERVAL_S=90 \
  FORMATION_KIMI_READY_SETTLE_S=0 FORMATION_KIMI_SEED_CONFIRM_SLEEP_S=0.1 \
  FORMATION_KIMI_SEED_CONFIRM_CHECKS=20 FORMATION_SUBMIT_SETTLE_S=0.05 \
  FORMATION_SUBMIT_RETRY_S=0.05 FORMATION_SUBMIT_CONFIRM_S=3 \
  "$mux" -S "$home/socket")
"${host[@]}" -f /dev/null new-session -d -s fixture -x 120 -y 40 'sleep 120'
"${host[@]}" set-option -g default-command '/bin/bash --noprofile --norc -i'
"${host[@]}" new-window -d /bin/bash --noprofile --norc -c \
  '/bin/bash "$HOME/owner" >"$HOME/output" 2>&1; echo "$?" >"$HOME/result"'
for _ in $(seq 1 90); do
  if [[ -s "$home/result" ]]; then
    break
  fi
  sleep 1
done
if [[ -f "$home/output" ]]; then
  cat "$home/output"
fi
if [[ ! -s "$home/result" || "$(<"$home/result")" != 0 ]]; then
  echo "FAIL: kimi trust dialog run did not finish" >&2
  "$mux" -S "$home/socket" list-panes -a -F '#{pane_id} #{pane_current_command}' >&2 || true
  exit 1
fi
echo 'test_kimi_trust_dialog: PASS'
