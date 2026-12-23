#!/bin/bash
# Two temporary homes, stub tmux and SSH, real spawn frames and launcher (#500).
set -Eeuo pipefail
trap 'echo "FAIL: test_remote_dispatch line $LINENO" >&2' ERR
umask 077
# Give the stub pane a session leader even under a macOS CI service.
if [[ "$OSTYPE" == darwin* && "${1:-}" != session ]]; then
  exec /usr/bin/python3 -I -c '
import subprocess, sys
sys.exit(subprocess.call(["/bin/bash", sys.argv[1], "session"], start_new_session=True))
' "$0"
fi
bin="$(cd "$(dirname "$0")/../bin" && pwd -P)"
work="$(mktemp -d /tmp/formation-dispatch.XXXXXXXX)"
trap 'rm -r "$work"' EXIT
a="$work/a" b="$work/b" tools="$work/bin"
state="$a/state"
registry="$state/formation/remote_registry.jsonl"
mkdir -p "$tools" "$state/formation" "$a/.config/harness" "$b/.config/harness"
printf 'test briefing\n' >"$a/brief.md"
cat >"$tools/tmux" <<'SH'
#!/bin/bash
case "$1" in
  list-panes)
    if [[ -n "${PANE_ROOT:-}" ]]; then echo "$PANE $PANE_ROOT 0"; fi ;;
  set-option) ;;
  new-session) echo "123 $PANE" ;;
  display-message) echo 123 ;;
  show-options)
    case "${!#}" in
      @formation_identity_locked) echo "$OWNER" ;;
      @formation_spawn_id) cat "$HOME/.formation-remote/w/$OWNER" ;;
      *) exit 99 ;;
    esac ;;
  *) exit 99 ;;
esac
SH
cat >"$tools/claude" <<'SH'
#!/bin/bash
printf '%s\n' "${CLAUDE_CONFIG_DIR-unset}" >"$HOME/$PANE.dir"
SH
cat >"$tools/ssh" <<'SH'
#!/bin/bash
set -eu
[[ "${15}" == fixture ]]
shift 15
export HOME="${HOME%/a}/b"
if [[ "$5" == launch ]]; then
  # No waiting pane. Prepare its script and run it with a stale login environment.
  FORMATION_PANE_LOCKED=1 "$1" "$2" "$3" "$4" _locked "${@:5}"
  CLAUDE_CONFIG_DIR=stale SHELL=/usr/bin/true zsh -f "$HOME/.formation-remote/s/$7/run.sh"
  echo 'ok verb=launch started=1'
else
  exec "$@"
fi
SH
chmod +x "$tools/"*
jq -cn --arg bin "$bin" --arg mux "$tools/tmux" \
  '{fixture:{ssh:"fixture",back:"fixture",helper:($bin+"/formation-remote-pane.sh"),
    client:"/usr/bin/true",tmux:$mux,ingest:($bin+"/formation")}}' >"$state/formation/remote_hosts.json"
host=(env -i HOME="$a" PATH="$tools:$PATH" FORMATION_HOME="$state" FORMATION_TEST_FIXTURE=1)
spawn() {
  local pane="$1" id="$2"
  shift 2
  # shellcheck disable=SC2016 # The child loads the CLI and passes the original arguments.
  "${host[@]}" PANE="$pane" /bin/bash -c '
    source "$1"
    shift
    remote_require_parent() { parent_id=lead; parent_pane=%1; }
    cmd_spawn "$@"
  ' _ "$bin/formation" "$@" "$a/brief.md" "$id"
}
expect_rc() {
  local want="$1" rc=0
  shift
  "$@" >"$work/out" 2>"$work/err" || rc=$?
  [[ "$rc" == "$want" ]] || { echo "expected $want, got $rc" >&2; return 1; }
}

# Resolve the explicit label on host 2 only. No label retains the login environment.
echo invalid >"$a/.config/harness/claude_accounts.json"
alternate="$b/作業 Claude b: \$HOME"
mkdir "$alternate" "$b/.claude"
touch "$alternate/.credentials.json" "$b/.claude/.credentials.json"
jq -cn --arg alt "$alternate" --arg main "$b/.claude" \
  '{accounts:[{label:"other",config_dir:$alt},{label:"main",config_dir:$main}],roles:{worker:"main"}}' \
  >"$b/.config/harness/claude_accounts.json"
spawn %2 first --host fixture --cli claude --account other
spawn %3 second --cli claude --account main --host fixture
spawn %4 third --host fixture
[[ "$(<"$b/%2.dir")" == "$alternate" && "$(<"$b/%3.dir")" == unset && "$(<"$b/%4.dir")" == stale ]]
expect_rc 2 spawn %5 bad --host fixture --cli codex --account other
grep -Fq -- '--account requires --cli claude' "$work/err"
expect_rc 2 spawn %5 bad --host fixture --account=unknown
grep -Fxq 'refused=2 verb=open reason=account' "$work/err"
rm "$alternate/.credentials.json"
expect_rc 2 spawn %5 bad --account=other --host fixture
grep -Fxq 'refused=2 verb=open reason=account' "$work/err"
[[ ! -e "$b/.formation-remote/w/bad" && ! -e "$b/%5.dir" ]]
jq -se 'length == 3 and .[0].account == "other" and .[1].account == "main"
  and (.[2] | has("account") | not)' "$registry" >/dev/null
"${host[@]}" "$bin/formation" status >"$work/status"
grep -Eq '^first .*\[claude@other\]' "$work/status"
grep -Eq '^third .*\[claude\]' "$work/status"
echo 'PASS: remote Claude account, both flag orders, unpinned login and invalid selections'

cat >"$tools/back" <<'SH'
#!/bin/bash
set -eu
[[ "${10}" == fixture && "${11}" == "$FORMATION_REMOTE_INGEST_CMD" && "${12}" == remote-ingest ]]
echo sent >>"$HOME/calls"
if [[ "$OSTYPE" == darwin* ]]; then
  # The real receiver runs on Linux. Check the portable client's wire format.
  awk 'BEGIN {header=1} /^$/ {header=0} header && /^verb=msg$/ {msg++}
       header && /^to=second$/ {to++} END {exit !(msg == 1 && to == 1)}'
  echo 'ok seq=1 dup=0 signal=unavailable'
  exit 0
fi
a="${HOME%/b}/a"
ingest=(env -i HOME="$a" PATH="$PATH" FORMATION_TEST_FIXTURE=1 FORMATION_TEST_OPERATOR=1
  FORMATION_HOME="$a/state" "$FORMATION_REMOTE_INGEST_CMD" remote-ingest)
if [[ -e "$HOME/drop" ]]; then
  rm "$HOME/drop"
  "${ingest[@]}" >/dev/null
  exit 255
fi
exec "${ingest[@]}"
SH
chmod +x "$tools/back"
peer() {
  local id="$1" pane="$2"
  shift 2
  env -i HOME="$b" PATH="$tools:/usr/bin:/bin:/usr/sbin:/sbin" FORMATION_SELF="$id" FORMATION_PARENT=lead \
    FORMATION_REMOTE_DIR="$b/.formation-remote" FORMATION_REMOTE_TMUX="$tools/tmux" \
    FORMATION_REMOTE_TARGET=fixture FORMATION_HOST_LABEL=fixture FORMATION_REMOTE_SSH="$tools/back" \
    FORMATION_REMOTE_INGEST_CMD="$bin/formation" FORMATION_REMOTE_CLIENT="$bin/formation-remote.sh" \
    PANE_ROOT="${root_pid-$$}" PANE="$pane" OWNER="$id" "$@"
}
send() { peer first %2 "$bin/formation" msg "$@"; }
root_pid=1 expect_rc 8 send second detached
expect_rc 8 peer first %2 env FORMATION_SELF=second "$bin/formation" msg second wrong
expect_rc 2 send --inject second forbidden
expect_rc 2 send %3 forbidden
expect_rc 2 peer first %2 env -u FORMATION_REMOTE_DIR "$bin/formation-remote.sh" msg second forbidden
[[ ! -e "$b/calls" ]]
if [[ "$OSTYPE" == darwin* ]]; then
  send second hello
  echo 'SKIP: host 1 remote-ingest requires Linux and Bash 5'
  exit 0
fi

# Run outside any invoking tmux pane, without the fixture operator exemption (#464).
# shellcheck source=/dev/null
source "$bin/../lib/portable.sh"
# shellcheck disable=SC2016 # The detached child reports its own exit status.
h_detach "${host[@]}" FORMATION_SELF=first /bin/bash -c '
  sleep 0.1
  "$@" 2>"$HOME/refusal"
  echo "$?" >"$HOME/rc"
' _ "$bin/formation" msg second detached
for _ in {1..200}; do [[ -s "$a/rc" ]] && break; sleep 0.025; done
[[ "$(<"$a/rc")" == 8 ]]
grep -Fq 'registered id' "$a/refusal"
mail="$state/mailbox/log.jsonl"
[[ ! -s "$mail" ]]
text=$'line 1\n確認\n'
send second "$text" >"$work/receipt"
grep -Fxq 'ok seq=1 dup=0 signal=unavailable' "$work/receipt"
jq -se --arg text "$text" --arg sid "$(<"$b/.formation-remote/w/first")" \
  'length == 1 and (.[0] | .from == "first" and .to == "second"
    and .body == $text and .session_id == $sid)' "$mail" >/dev/null
peer second %3 "$bin/formation-remote.sh" inbox >"$work/page"
grep -Fq 'from:first to:second' "$work/page"
grep -Fq '確認' "$work/page"
touch "$b/drop"
peer second %3 "$bin/formation-remote.sh" msg first reply >"$work/receipt"
grep -Fxq 'ok seq=2 dup=1 signal=unavailable' "$work/receipt"
[[ ! -e "$b/.formation" ]]
echo 'PASS: proven peer, exact mailbox body, pull receipt, detached and wrong identities refused'

expect_rc 2 send unknown forbidden
expect_rc 2 send lead forbidden
expect_rc 3 send second "fixture_password=synthetic"
for edit in '.host="other"' 'del(.origin)' 'del(.mail_floor)' '.state="closed"'; do
  jq -cs ".[1] | $edit" "$registry" >"$work/row"
  cat "$work/row" >>"$registry"
  expect_rc 2 send second forbidden
done
jq -cs '.[0] | .state="closed"' "$registry" >"$work/row"
cat "$work/row" >>"$registry"
expect_rc 8 send third forbidden
[[ "$(wc -l <"$mail")" -eq 2 ]]
echo 'PASS: only the latest eligible registration on the same host receives peer mail'
