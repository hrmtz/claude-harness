#!/bin/bash
# #398 S5. Exercise host 2 without the Linux registry, user config or a network.
set -Eeuo pipefail
trap 'echo "FAIL: test_remote_portable line $LINENO" >&2' ERR
umask 077
mux="$(command -v tmux)"
bin="$(cd "$(dirname "$0")/../bin" && pwd -P)"
client="$bin/formation-remote.sh"
helper="$bin/formation-remote-pane.sh"
export LC_ALL=C PATH=/usr/bin:/bin:/usr/sbin:/sbin
lang=C.UTF-8
if [[ "$OSTYPE" == darwin* ]]; then
  [[ "$BASH_VERSION" == 3.2.* ]]
  lang=en_US.UTF-8
fi
echo "Host 2: $OSTYPE / $BASH_VERSION / $("$mux" -V)"
home="$(mktemp -d /tmp/formation-host2.XXXXXXXX)"
cleanup() {
  "$mux" -S "$home/tmux-$UID/default" kill-server >/dev/null 2>&1 || :
  rm -r "$home"
}
trap cleanup EXIT
host=(env -i HOME="$home" SHELL=/bin/bash PATH="$PATH" LANG="$lang" TMUX_TMPDIR="$home"
      TMPDIR="$home" FORMATION_REMOTE_SSH="$home/transport")
pane_helper() { "${host[@]}" /bin/bash "$helper" "$mux" 5 "$@"; }

# Check byte framing and the fixed receiver command. Drop one report receipt.
cat >"$home/transport" <<'PY'
#!/usr/bin/python3 -I
import base64, os, sys
from pathlib import Path

home = Path(os.environ["HOME"])
assert sys.argv[-3:] == ["fixture.invalid", "/opt/formation", "remote-ingest"]
assert "FORMATION_REMOTE_TOKEN" not in os.environ
header, body = sys.stdin.buffer.read().split(b"\n\n", 1)
version, *lines = header.decode("ascii").splitlines()
fields = dict(line.split("=", 1) for line in lines)
assert version == "FORMATION-REMOTE 1" and len(lines) == len(fields) == 7
assert fields["len"] == str(len(body)) and fields["token"] == "7".zfill(64)
assert fields["host"] == "mac" and fields["worker"] == "worker"
assert fields["pane"] == os.environ["TMUX_PANE"]
verb = fields["verb"]
with (home / "calls").open("a") as calls:
    print(verb, file=calls)
if verb == "report":
    assert body == "進捗\n\n".encode()
    mid = home / "first"
    if not mid.exists():
        mid.write_text(fields["msg_id"])
        sys.exit(255)
    assert mid.read_text() == fields["msg_id"]
    print("ok seq=1 dup=1 signal=unavailable")
elif verb == "heartbeat":
    spawn = (home / ".formation-remote/w/worker").read_text().strip()
    assert body == b"alive" and fields["msg_id"] == spawn + ".1"
    print("ok verb=heartbeat")
elif verb == "ask":
    assert body == b"ready?"
    print("ok verb=ask request_id=req-test seq=2 dup=0 signal=sent")
elif verb == "inbox":
    if body in (b"after=0", b"after=2"):
        print("ok verb=inbox through=3 more=0 bytes=4 data=QUNLCg==")
    elif body == b"meta_after=3":
        line = b"seq=4 from=lead kind=ACK bytes=4\n"
        print(f"ok verb=inbox through=4 more=1 bytes={len(line)} data={base64.b64encode(line).decode()}")
    elif body == b"meta_after=4":
        print("refused=2 reason=after")
        sys.exit(2)
    else:
        assert body == b"after=3"
        print("ok verb=inbox through=3 more=0 bytes=0 data=")
else:
    assert verb == "done" and body == b"finished"
    print("ok seq=4 dup=0 signal=failed")
    sys.exit(4)
PY
chmod +x "$home/transport"

# S1 manual mode uses a private frame file. Exit 4 is durable, never retried.
rc=0
"${host[@]}" FORMATION_REMOTE_TARGET=fixture.invalid FORMATION_REMOTE_INGEST_CMD=/opt/formation \
  FORMATION_SELF=worker FORMATION_HOST_LABEL=mac TMUX_PANE=%42 FORMATION_REMOTE_TOKEN="$(printf '%064d' 7)" \
  "$client" done finished >"$home/manual" || rc=$?
[[ "$rc" == 4 && "$(<"$home/manual")" == 'ok seq=4 dup=0 signal=failed' ]]

# S2/S3a/S4 use the real waiting launcher and prove ancestry inside its pane.
"${host[@]}" "$mux" -f /dev/null new-session -d -s owner 'sleep 90'
uuid=12345678-1234-1234-1234-123456789abc
dir="$home/.formation-remote"
brief=$'確認\n\n'
printf 'FORMATION-PANE 1\nid=worker\nparent=lead\nhost=mac\ncli=claude\nback=fixture.invalid\ningest=/opt/formation\nclient=%s\ntmux=%s\ncwd=%s\nspawn=%s\ntoken=%064d\nblen=%s\n\n%s' \
  "$client" "$mux" "$home" "$uuid" 7 "${#brief}" "$brief" | pane_helper open >"$home/open"
read -r _ pane <"$dir/s/$uuid/pane"
[[ "$(<"$home/open")" == "ok verb=open spawn=$uuid pane=$pane briefing=$dir/b/$uuid.md" ]]
printf '%s' "$brief" | cmp - "$dir/b/$uuid.md"
cat >"$home/worker" <<'SH'
set -Eeuo pipefail
trap 'echo "$LINENO" >"$HOME/failure"' ERR
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
client="$FORMATION_REMOTE_CLIENT"
rc=0
FORMATION_SELF=wrong "$client" report invalid 2>/dev/null || rc=$?
[[ "$rc" == 8 ]]
# A single new session is allowed. A second one must fail before transport.
python3 -I - "$client" <<'PY'
import os, subprocess, sys
os.setsid()
cmd = [sys.argv[1], "report", "進捗\n\n"]
assert subprocess.check_output(cmd) == b"ok seq=1 dup=1 signal=unavailable\n"
assert subprocess.run(cmd, start_new_session=True, stderr=subprocess.DEVNULL).returncode == 8
PY
[[ "$("$client" ask 'ready?')" == req-test ]]
"$client" inbox >"$HOME/page"
[[ "$("$client" inbox)" == '(empty)' ]]
[[ "$("$client" inbox --from 3)" == ACK ]]
rc=0
"$client" inbox --follow >"$HOME/notices" 2>"$HOME/follow.err" || rc=$?
[[ "$rc" == 2 && "$(<"$HOME/notices")" == 'seq=4 from=lead kind=ACK bytes=4' &&
   "$(<"$HOME/follow.err")" == *'update the host 1 ingest'* ]]
# Start after inbox so the transport order is deterministic.
exec "$client" heartbeat-loop "$(<"$FORMATION_REMOTE_DIR/w/worker")" 90 >"$HOME/heartbeat"
SH
command='/bin/bash "$HOME/worker"'
printf 'FORMATION-LAUNCH 1\nlen=%s\n\n%s' "${#command}" "$command" | pane_helper launch worker "$uuid" >"$home/launch" ||
  { echo "launcher failed, worker line $(cat "$home/failure" 2>/dev/null)" >&2; exit 1; }
[[ "$(<"$home/launch")" == 'ok verb=launch started=1' ]]
for _ in {1..200}; do [[ ! -s "$home/heartbeat" && ! -e "$home/failure" ]] || break; sleep 0.05; done
[[ -s "$home/heartbeat" && "$(<"$home/heartbeat")" == 'ok verb=heartbeat' &&
    "$(<"$dir/s/$uuid/cursor")" == 3 ]]
printf 'ACK\n' | cmp - "$home/page"
[[ "$(<"$home/calls")" == $'done\nreport\nreport\nask\ninbox\ninbox\ninbox\ninbox\ninbox\nheartbeat' ]]
[[ "$(pane_helper close worker "$uuid")" == 'ok verb=close' ]]
[[ ! -e "$dir/s/$uuid" && ! -e "$dir/w/worker" && ! -e "$dir/b/$uuid.md" ]]
# #511. Folder trust compares physical paths (/tmp is a link on macOS), then Kimi takes a paste.
uuid=12345678-1234-1234-1234-123456789abd
cli_open() {
  printf 'FORMATION-PANE 1\nid=tui\nparent=lead\nhost=mac\ncli=%s\nback=fixture.invalid\ningest=/opt/formation\nclient=%s\ntmux=%s\ncwd=%s\nspawn=%s\ntoken=%064d\nblen=1\n\nx' \
    "$1" "$client" "$mux" "$home/work" "$uuid" 7 | pane_helper open
}
mkdir -p "$home/work" "$home/.grok" "$home/.gemini/antigravity-cli"
work="$(cd "$home/work" && pwd -P)"
for family in grok agy; do
  rc=0; cli_open "$family" >"$home/open" || rc=$?
  [[ "$rc" == 2 && "$(<"$home/open")" == 'refused=2 verb=open reason=untrusted' && ! -e "$dir/w/tui" ]]
done
printf '[folders."%s"]\ntrusted = true\n' "$work" >"$home/.grok/trusted_folders.toml"
printf '{"trustedWorkspaces":["%s"]}' "$work" >"$home/.gemini/antigravity-cli/settings.json"
for family in grok agy; do
  cli_open "$family" >/dev/null
  pane_helper close tui "$uuid" >/dev/null
done
cli_open kimi >/dev/null
cat >"$home/tui" <<'SH'
stty raw -echo
printf '\033[?2004h│ >'
perl -e '
  my $in = "";
  until ($in =~ /\e\[200~.*\e\[201~\r/s) { sysread(STDIN, $in, 4096, length $in) or exit 1 }
  my ($paste) = $in =~ /\e\[200~(.*)\e\[201~/s;
  $paste =~ tr/\r/\n/;
  print $paste;
' >"$HOME/pasted"
echo 'Session: session_fixture'
sleep 90
SH
command='/bin/bash "$HOME/tui"'
printf 'FORMATION-LAUNCH 1\nlen=%s\n\n%s' "${#command}" "$command" | pane_helper launch tui "$uuid" >"$home/launch"
printf 'FORMATION-SEED 1\nlen=%s\n\n%s' "${#brief}" "$brief" | pane_helper seed tui "$uuid" >"$home/seed" ||
  { cat "$home/seed" >&2; exit 1; }
[[ "$(<"$home/seed")" == 'ok verb=seed' ]]
printf '%s' "$brief" | cmp - "$home/pasted"
[[ "$(pane_helper close tui "$uuid")" == 'ok verb=close' ]]
echo 'PASS: Grok and agy folder trust, Kimi paste'
echo 'PASS: manual done, open, launch, pane proof, report retry, ask, inbox cursor, replay, follow, heartbeat and close'
