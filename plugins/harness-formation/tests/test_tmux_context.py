"""#657. Real same-numbered panes on two private servers, including the default."""
import fcntl
import json
import os
from pathlib import Path
from runpy import run_path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "bin"
CLI = BIN / "formation"
SEND = BIN / "mailbox-send"
RELAY = BIN.parent / "lib/mailbox_relay.sh"
NUDGE = BIN / "formation-mail-nudge"
WINDOW = BIN / "formation-window-status"
MUX = shutil.which("tmux")

# A real operator has neither a tmux environment nor a tmux ancestor (#400).
# Keep the output pipe open until the adopted child has returned its status.
DETACH = """
import os, subprocess, sys, time
if os.fork():
    os._exit(0)
os.setsid()
parent = os.getpid()
if os.fork():
    os._exit(0)
while os.getppid() == parent:
    time.sleep(.01)
result = subprocess.run(sys.argv[1:], capture_output=True, timeout=10)
print(result.returncode, 'tmux' in result.stderr.decode(errors='replace').lower())
"""

# Refuse a client outside this fixture even if the code under test is broken.
# Record only the command and socket, never message or pane contents.
TRACE = r"""#!/bin/bash
set -eu
[[ "$TMUX_TMPDIR" == "$HOME" && "$FORMATION_HOME" == "$HOME/state" ]] || exit 99
socket="${TMUX:-}"
socket="${socket%,*,*}"
mode=implicit
if [[ "$1" == -S ]]; then mode=explicit; socket="$2"; shift 2; fi
case "$socket" in ""|"$HOME/owner socket"|"$HOME/tmux-$UID/default") ;; *) exit 99 ;; esac
if [[ "$*" == 'display-message -p #{pid}' && -e "$HOME/next-probe" ]]; then
  rm "$HOME/next-probe"
fi
if [[ "$*" == 'display-message -p #{pid}' && -f "$HOME/fail-pid" ]]; then
  remaining="$(<"$HOME/fail-pid")"
  if (( remaining > 0 )); then
    echo "$((remaining - 1))" >"$HOME/fail-pid"
    case "$remaining" in
      2) exit 0 ;;                  # Empty reply.
      3) echo invalid; exit 0 ;;
      4) echo "$$" ;;               # A failed client can still print a PID.
    esac
    exit 1
  fi
  rm "$HOME/fail-pid"  # The relay retried after the last failed probe.
fi
case "$1:${2:-}" in
  list-*|show-*|capture-pane:*|display-message:-p) ;;
  *) printf '%s %s %s\n' "$mode" "${socket:-default}" "$1" >>"$HOME/writes" ;;
esac
# A pre-fix spawn can reach new-window. Only allow a passive sink there.
if [[ "$1" == new-window ]]; then
  "$REAL_MUX" -S "${socket:-$HOME/tmux-$UID/default}" new-window -d 'exec cat'
  exit 1
fi
exec "$REAL_MUX" -S "${socket:-$HOME/tmux-$UID/default}" "$@"
"""


def wait_for(check):
    deadline = time.monotonic() + 8
    while not check():
        if time.monotonic() >= deadline:
            raise AssertionError("private fixture timed out")
        time.sleep(.03)


class ServerContext(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/tmp", prefix="fm657-")
        self.addCleanup(folder.cleanup)
        root = self.root = Path(folder.name).resolve()
        self.default = root / f"tmux-{os.getuid()}/default"
        self.default.parent.mkdir(mode=0o700)
        self.owner = root / "owner socket"
        self.home = root / "state"
        self.registry = self.home / "formation/registry.jsonl"
        self.events = self.home / "requests/events.jsonl"
        self.mail = self.home / "mailbox/log.jsonl"
        self.writes = root / "writes"
        for path in (self.registry.parent, self.events.parent, self.mail.parent, root / "bin"):
            path.mkdir(parents=True)
        self.env = dict(HOME=str(root), PATH=f"{root}/bin:{os.environ['PATH']}", SHELL="/bin/bash",
                        REAL_MUX=MUX, TMUX_TMPDIR=str(root), TMPDIR=str(root), HISTFILE="/dev/null",
                        CODEX_HOME=str(root / "codex"), FORMATION_HOME=str(self.home),
                        FORMATION_TEST_FIXTURE="1", FORMATION_RELAY_FORCE_POLL="1",
                        FORMATION_RELAY_POLL_INTERVAL=".05", FORMATION_RELAY_LOG_DIR=str(root),
                        FORMATION_SUBMIT_SETTLE_S="0", FORMATION_SUBMIT_RETRY_S="0")
        self.assertEqual({k for k in self.env if k.startswith("TMUX")}, {"TMUX_TMPDIR"})
        self.assertEqual(Path(self.env["TMUX_TMPDIR"]), self.default.parent.parent)
        self.assertTrue(self.default.is_relative_to(root) and self.owner.is_relative_to(root))
        shim = root / "bin/tmux"
        shim.write_text(TRACE)
        shim.chmod(0o700)
        self.writes.touch()
        for sock in (self.default, self.owner):
            self.mux(sock, "-f", "/dev/null", "new-session", "-ds", "fixture", "exec cat")
            self.addCleanup(lambda sock=sock: sock.exists() and self.mux(sock, "kill-server"))
            self.assertEqual(self.mux(sock, "display-message", "-p", "#{socket_path}"), str(sock))
            for pane in ("%1", "%2"):
                self.assertEqual(self.mux(sock, "new-window", "-dP", "-F", "#{pane_id}", "exec cat"), pane)
        self.assertEqual(subprocess.check_output([MUX, "display-message", "-p", "#{socket_path}"],
                                                 env=self.env, text=True).strip(), str(self.default))

    def mux(self, sock, *args):
        self.assertIn(sock, (self.default, self.owner))
        return subprocess.check_output([MUX, "-S", sock, *args], env=self.env, text=True,
                                       timeout=6).strip()

    def outside(self, *args):
        result = subprocess.check_output([sys.executable, "-I", "-c", DETACH, *args],
                                         env=dict(self.env, FORMATION_SELF="old"), text=True, timeout=15)
        return result.strip()

    def inside(self, sock, pane, *args, code=0):
        result = self.root / "result"
        result.unlink(missing_ok=True)
        self.mux(sock, "respawn-pane", "-k", "-t", pane, "/bin/bash", "-c",
                 '"$@" >"$HOME/out" 2>"$HOME/err"; echo "$?" >"$HOME/result"; exec cat',
                 "call", *args)
        wait_for(lambda: result.exists() and result.stat().st_size)
        self.assertEqual(int(result.read_text()), code, (self.root / "err").read_text()[:180])

    def relay(self, replace_server=False):
        self.writes.write_text("")
        ready = self.root / "ready"
        with subprocess.Popen([RELAY, "worker", "%1"], env=dict(self.env, FORMATION_RELAY_READY_FILE=str(ready)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as relay:
            try:
                wait_for(lambda: relay.poll() is not None or ready.exists())
                if ready.exists():
                    if replace_server:
                        # Redirect the same pathname without racing a dying server.
                        self.mux(self.default, "set-option", "-pt", "%1", "@formation_identity_locked", "worker")
                        original = self.owner.rename(self.root / "original")
                        self.addCleanup(original.replace, self.owner)
                        self.owner.symlink_to(self.default)
                        self.assertEqual(self.mux(self.owner, "display-message", "-p", "#{pid}"),
                                         self.mux(self.default, "display-message", "-p", "#{pid}"))
                    with self.mail.open("a") as stream:
                        print(json.dumps(dict(seq=35, to="worker", **{"from": "old"})), file=stream)
                    wait_for(lambda: relay.poll() is not None or "display-message" in self.writes.read_text())
            finally:
                rc = relay.poll()
                if rc is None:
                    relay.terminate()
                err = relay.communicate(timeout=4)[1]
            return f"{rc} {b'tmux' in err.lower()}", self.writes.read_text().splitlines()

    def register_relay(self):
        self.mux(self.owner, "set-option", "-pt", "%1", "@formation_identity_locked", "worker")
        row = dict(id="worker", pane_id="%1", tmux_socket=str(self.owner),
                   tmux_server_pid=int(self.mux(self.owner, "display-message", "-p", "#{pid}")))
        self.registry.write_text(json.dumps(row) + "\n")

    def test_relay_socket_reuse(self):
        self.register_relay()
        self.assertEqual(self.relay(replace_server=True), ("8 True", []))
        print("relay refused reused socket and matching pane lock 1/1")

    def follow_mail(self, initial):
        self.register_relay()
        self.mail.write_bytes(initial)
        ready = self.root / "ready"
        self.log = self.root / "relay.log"
        with self.log.open("wb") as out:
            relay = subprocess.Popen(["/bin/bash", RELAY, "worker", "%1"], stdout=out, stderr=out,
                                     env=dict(self.env, FORMATION_RELAY_READY_FILE=str(ready)))

        def stop():
            relay.terminate()
            relay.wait(timeout=4)

        self.addCleanup(stop)
        wait_for(lambda: relay.poll() is not None or ready.exists())
        self.assertIsNone(relay.poll())
        return relay

    def next_probe(self):
        marker = self.root / "next-probe"
        marker.touch()
        wait_for(lambda: not marker.exists())

    def badge(self):
        return self.mux(self.owner, "show-options", "-pqvt", "%1", "@formation_mail_pending")

    def test_relay_idle(self):
        calls = self.root / "calls"
        calls.touch()
        for tool in ("jq", "python3", "stat", "sleep"):
            shim = self.root / "bin" / tool
            shim.write_text(f'#!/bin/bash\n[[ ! -e "$HOME/ready" ]] || echo {tool} >>"$HOME/calls"\n'
                            f'exec "{shutil.which(tool)}" "$@"\n')
            shim.chmod(0o700)
        self.follow_mail(b'{"seq":10,"to":"worker"}\n')
        self.next_probe()
        self.assertEqual(calls.read_text(), "")
        self.assertEqual(self.badge(), "")

    def test_relay_monitor(self):
        self.env.pop("FORMATION_RELAY_FORCE_POLL")
        events = self.root / "events"
        os.mkfifo(events)
        monitor = self.root / "monitor"
        shim = self.root / "bin/inotifywait"
        shim.write_text("""#!/bin/bash
exec 8<>"$HOME/events"
trap 'echo stopped >> "$HOME/monitor"; exit 0' TERM
echo started >> "$HOME/monitor"
while read -r event <&8; do echo MODIFY; done
""")
        shim.chmod(0o700)
        relay = self.follow_mail(b"")
        wait_for(monitor.exists)
        with os.fdopen(os.open(events, os.O_WRONLY | os.O_NONBLOCK), "wb", buffering=0) as wake:
            for seq in (1, 2):
                with self.mail.open("ab") as stream:
                    stream.write(f'{{"seq":{seq},"to":"worker"}}\n'.encode())
                wake.write(b"event\n")
                wait_for(lambda: self.badge() == str(seq))
        relay.terminate()
        relay.wait(timeout=4)
        wait_for(lambda: "stopped" in monitor.read_text())
        self.assertEqual(monitor.read_text().splitlines(), ["started", "stopped"])

    def test_relay_append_during_signal(self):
        self.follow_mail('{"seq":10,"to":"worker","body":"日本語"}\n'.encode())
        with self.mail.open("r+b") as stream:
            # Same-width canary. A second scan of the prefix would signal 90.
            stream.write(b'{"seq":90')
            stream.seek(0, os.SEEK_END)
            stream.write(b'{"seq":11,"to":"worker"}\n')
        wait_for(self.badge)
        self.assertEqual(self.badge(), "11")
        # The first badge is visible while the relay is still debouncing it.
        with self.mail.open("ab") as stream:
            stream.write(b'bad\n{"seq":12,"to":"elsewhere"}\n{"seq":13,"to":"worker"}\n')
        wait_for(lambda: self.badge() == "13")
        self.assertEqual(self.log.read_text().count("new msg seq="), 2)

    def test_relay_append_during_scan(self):
        reader = run_path(str(RELAY.with_name("mailbox_watch.py")))["Mailbox"](str(self.mail), "worker")
        self.mail.write_bytes(b'{"seq":10,"to":"worker"}\n')
        self.assertEqual(reader.scan(), [])
        loads = json.loads
        with self.mail.open("ab", buffering=0) as stream:
            stream.write(b'{"seq":11,"to":"worker"}\n')

            def append_while_decoding(line):
                row = loads(line)
                if row["seq"] == 11:
                    stream.write(b'{"seq":12,"to":"worker"}\n')
                return row

            with patch("json.loads", append_while_decoding):
                self.assertEqual(reader.scan(), [(11, "")])
        self.assertEqual(reader.scan(), [(12, "")])
        self.assertEqual(reader.scan(), [])

    def test_status_reads_each_log_once(self):
        # Count only paths passed to jq, never its inputs or the rendered status.
        shim = self.root / "bin/jq"
        shim.write_text(f'''#!/bin/bash
for arg; do
  case "$arg" in "$FORMATION_HOME"/*.jsonl) echo "${{arg##*/}}" >>"$HOME/reads" ;; esac
done
exec "{shutil.which("jq")}" "$@"
''')
        shim.chmod(0o700)
        self.registry.write_text('{"id":"a","pane_id":"%1","session_id":"live"}\n'
                                 '{"id":"b","pane_id":"%2"}\n')
        remote = self.registry.with_name("remote_registry.jsonl")
        remote.write_text('{"id":"other","host":"test","state":"active"}\n')
        self.registry.with_name("registry.lock").touch()
        self.mail.write_text('{"from":"a","session_id":"live","body":"first\\nlast\\u001b"}\n'
                             'bad\n{"from":"a","session_id":"old","body":"stale"}\n'
                             '{"from":"b","session_id":"any","body":"[DONE] ok\\nprivate"}\n')
        # A restored events file may have no lock yet. Its ASK must still show.
        ask = dict(event="ask", state="WAITING_PARENT", closed=False, worker_id="a",
                   parent_id="lead", next_state="RUNNING", question="pick")
        self.events.write_text("".join(json.dumps(event) + "\n" for event in (
            dict(ask, request_id="r2", created_at="2026-01-02T00:00:00Z"),
            dict(ask, request_id="r1", created_at="2026-01-01T00:00:00Z"),
            dict(ask, request_id="r0", event="done", state="DONE_UNACKED", worker_id="gone"),
        )))
        out = subprocess.check_output([CLI, "status"], env=self.env, text=True, timeout=10)
        self.assertCountEqual((self.root / "reads").read_text().splitlines(),
                              [p.name for p in (self.registry, remote, self.mail, self.events)])
        self.assertIn("DONE_UNACKED id=r0 worker=gone", out)
        self.assertIn("WAITING_PARENT worker=a request=r1", out)
        self.assertIn("unresolved=2 ask=pick", out)
        self.assertIn(" last\n", out)
        self.assertIn(" [DONE] ok\n", out)
        self.assertIn("host=test", out)
        self.assertNotRegex(out, "stale|first|private|\\x1b")
        self.assertTrue(self.events.with_suffix(".jsonl.lock").is_file())

    def test_status_skips_torn_registry_row(self):
        first = dict(id="alpha", pane_id="%1", task="確認" * 1000)
        self.registry.write_text(json.dumps(first, ensure_ascii=False) +
                                 '\n{"id":"beta","pane_id":"%2"}\n{"id":"unfinished')
        out = subprocess.check_output([CLI, "status"], env=self.env, text=True, timeout=10)
        self.assertEqual([line.split()[0] for line in out.splitlines()], ["alpha", "beta"])
        self.assertIn(first["task"], out)

    def test_relay_replace_and_shrink(self):
        first = b'{"seq":10,"to":"worker"}\n'
        self.follow_mail(first + b'{"seq":11,"to":"worker"}\n')
        # Retention preserves the counter even when it removes the newest row.
        self.mail.with_suffix(".jsonl.lock").touch()
        self.mail.with_suffix(".jsonl.seq").write_text("11\n")
        replacement = self.root / "replacement"
        replacement.write_bytes(first + b'{"seq":12,"to":"worker"}\n')
        replacement.replace(self.mail)
        wait_for(lambda: self.badge() == "12")
        self.mail.with_suffix(".jsonl.seq").write_text("12\n")
        self.mail.write_bytes(first)
        self.next_probe()
        with self.mail.open("ab") as stream:
            stream.write(b'{"seq":13,"to":"worker"}\n')
        wait_for(lambda: self.badge() == "13")
        # A pending badge can mask a replay. Also count attempts before the lock.
        self.assertEqual(self.log.read_text().count("new msg seq="), 2)

    def test_relay_partial_line(self):
        self.follow_mail(b'{"seq":10,"to":"worker"}\n{"seq":11,"to":"worker"}')
        self.assertIn("last_seq=10", self.log.read_text())
        with self.mail.open("ab") as stream:
            stream.write(b'\n{"seq":12,"to":"worker"}')
        wait_for(self.badge)
        self.assertEqual(self.badge(), "11")
        self.next_probe()
        self.assertEqual(self.badge(), "11")
        with self.mail.open("ab") as stream:
            stream.write(b'\n{"seq":13,"to":"worker","body":"\xe3')
        wait_for(lambda: self.badge() == "12")
        with self.mail.open("ab") as stream:
            stream.write(b'\x81\x82"}\n')
        wait_for(lambda: self.badge() == "13")
        self.assertEqual(self.log.read_text().count("new msg seq="), 3)

    def test_relay_stale_counter(self):
        # A writer may die after appending, before publishing the new counter.
        self.follow_mail(b'{"seq":10,"to":"worker"}\n')
        self.mail.with_suffix(".jsonl.lock").touch()
        self.mail.with_suffix(".jsonl.seq").write_text("9\n")
        self.mail.touch()
        self.next_probe()
        with self.mail.open("ab") as stream:
            stream.write(b'{"seq":11,"to":"worker"}\n')
        wait_for(lambda: self.badge() == "11")
        self.assertEqual(self.log.read_text().count("new msg seq="), 1)

    def test_relay_restore_before_counter(self):
        self.follow_mail(b'{"seq":100,"to":"worker"}\n')
        # A PID probe can predate the restore (#944). The FIFO writer waits
        # for the reader to snapshot the log, then sends EOF (no saved seq).
        lock_path = self.mail.with_suffix(".jsonl.lock")
        lock_path.touch()
        counter = self.mail.with_suffix(".jsonl.seq")
        os.mkfifo(counter)
        restored = self.root / "restored"
        restored.write_bytes(b'{"seq":1,"to":"worker"}\n')
        restored.replace(self.mail)
        subprocess.run(["tee", counter], stdin=subprocess.DEVNULL, check=True, timeout=8, env=self.env)
        counter.unlink()
        # The first writer after restore recreates the missing counter. Only
        # its new row should be announced, not the restored one.
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.mail.open("ab") as stream:
                stream.write(b'{"seq":2,"to":"worker"}\n')
            counter.write_text("2\n")
        wait_for(lambda: self.badge() == "2")
        self.assertEqual(self.log.read_text().count("new msg seq="), 1)

    def test_relay_server_loss(self):
        self.register_relay()
        ready = self.root / "ready"
        public = self.root / "relay.pid"
        env = dict(self.env, FORMATION_RELAY_CLI="codex", FORMATION_RELAY_READY_FILE=str(ready),
                   FORMATION_RELAY_PID_FILE=str(public))
        with subprocess.Popen([RELAY, "worker", "%1"], env=env, start_new_session=True,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as relay:
            try:
                wait_for(lambda: relay.poll() is not None or public.exists())
                self.assertIsNone(relay.poll())
                self.assertTrue(ready.exists())
                # A quiet mailbox must not keep a detached relay alive after its server exits.
                self.mux(self.owner, "kill-server")
                self.addCleanup(self.owner.unlink, missing_ok=True)  # tmux can leave a stale socket.
                self.assertEqual(relay.wait(timeout=5), 8)
                self.assertIn(b"tmux server", relay.stderr.read())
            finally:
                if relay.poll() is None:
                    relay.terminate()
        self.assertFalse(ready.exists() or public.exists() or self.writes.stat().st_size)
        print("idle relay exited 8 within 5s of server loss 1/1, stale markers or writes 0/1")

    def test_relay_pid_probe_failure(self):
        self.register_relay()
        ready = self.root / "ready"
        fault = self.root / "fail-pid"
        errors = self.root / "errors"
        env = dict(self.env, FORMATION_RELAY_READY_FILE=str(ready))
        with errors.open("w") as log, subprocess.Popen([RELAY, "worker", "%1"], env=env,
                                                       stdout=subprocess.DEVNULL, stderr=log) as relay:
            def until(check):
                wait_for(lambda: relay.poll() is not None or check())
                self.assertIsNone(relay.poll())

            try:
                until(ready.exists)
                # A successful probe resets the streak. Only the third miss should warn.
                for seq, misses, warnings in ((35, 1, 0), (36, 2, 0), (37, 3, 1), (38, 5, 2)):
                    self.writes.write_text("")
                    pending = fault.with_suffix(".tmp")
                    pending.write_text(str(misses))
                    pending.replace(fault)
                    with self.mail.open("a") as stream:
                        print(json.dumps({"seq": seq, "to": "worker", "from": "fixture"}), file=stream)
                    until(lambda: "display-message" in self.writes.read_text())
                    self.assertFalse(fault.exists(), "signaled before the PID probe recovered")
                    self.assertEqual(self.mux(self.owner, "show-options", "-pqvt", "%1",
                                              "@formation_mail_pending"), str(seq))
                    self.assertEqual(errors.read_text().count("tmux server PID probe failed"), warnings)
            finally:
                relay.terminate()
                relay.wait(timeout=4)
        print("recovered badges 4/4, short outage warnings 0/2, persistent outages warned once 2/2")

    def nudge_target(self, sock, pane, worker):
        for key, value in (("identity_locked", worker), ("exclusive_input", "1"),
                           ("task", "fixture"), ("mail_pending", "41")):
            self.mux(sock, "set-option", "-pt", pane, "@formation_" + key, value)
        return dict(id=worker, pane_id=pane, exclusive_input=True, tmux_socket=str(sock),
                    tmux_server_pid=int(self.mux(sock, "display-message", "-p", "#{pid}")))

    def register_nudge_rows(self, *rows):
        temp = self.registry.with_suffix(".tmp")
        temp.write_text("".join(json.dumps(row) + "\n" for row in rows))
        temp.replace(self.registry)

    def test_nudge_mixed_registry(self):
        live = self.nudge_target(self.owner, "%1", "live")
        # Even the worker lock and exclusive flag match on the replacement server.
        stale = self.nudge_target(self.owner, "%2", "stale")
        stale["tmux_server_pid"] += 1
        self.register_nudge_rows(stale, live)
        nudge = (NUDGE, "--idle", "1", "--stale", "1")
        self.assertEqual(self.outside(*nudge), "0 True")
        self.assertFalse((self.home / "state/mail-nudge/pane-2.json").exists())
        time.sleep(1.1)
        self.assertEqual(self.outside(*nudge), "0 True")
        self.assertEqual(self.writes.read_text().splitlines(), [
            f"explicit {self.owner} {cmd}" for cmd in ("load-buffer", "paste-buffer", "send-keys", "send-keys")
        ])
        for pane in ("%1", "%2"):
            self.assertEqual("FORMATION-NUDGE" in self.mux(self.owner, "capture-pane", "-pt", pane), pane == "%1")
        print("mixed registry live nudges 1/1, stale writes 0/1")

    def test_nudge_stale_parent(self):
        child = self.nudge_target(self.owner, "%1", "child")
        parent = self.nudge_target(self.owner, "%2", "parent")
        parent["tmux_server_pid"] += 1
        child.update(parent_id="parent", parent_pane="%2", exclusive_input=False)
        for key in ("parent_id", "parent_pane"):
            self.mux(self.owner, "set-option", "-pt", "%1", "@formation_" + key, child[key])
        self.mux(self.owner, "set-option", "-put", "%2", "@formation_mail_pending")
        self.register_nudge_rows(child, parent)
        self.assertEqual(self.outside(NUDGE, "--no-attempt-alert", "1"), "0 True")
        time.sleep(1.1)
        self.assertEqual(self.outside(NUDGE, "--no-attempt-alert", "1"), "0 True")
        state = json.loads((self.home / "state/mail-nudge/pane-1.json").read_text())
        self.assertEqual(state["effect"], "parent-route-unavailable")
        self.assertFalse(self.mail.exists() and self.mail.stat().st_size)
        self.assertEqual(self.mux(self.owner, "show-options", "-pqvt", "%2", "@formation_mail_pending"), "")
        print("local alert 1/1, stale parent signals 0/1")

    def test_nudge_two_live_servers(self):
        live = self.nudge_target(self.owner, "%1", "live")
        other = self.nudge_target(self.default, "%2", "other")
        self.nudge_target(self.owner, "%2", "other")
        self.register_nudge_rows(live, other)
        nudge = (NUDGE, "--idle", "1", "--stale", "1")
        self.assertEqual(self.outside(*nudge), "8 True")
        self.assertFalse(self.writes.stat().st_size)
        self.inside(self.owner, "%0", *nudge)
        self.assertFalse((self.home / "state/mail-nudge/pane-2.json").exists())
        time.sleep(1.1)
        self.inside(self.owner, "%0", *nudge)
        self.assertTrue("FORMATION-NUDGE" in self.mux(self.owner, "capture-pane", "-pt", "%1"))
        for sock in (self.owner, self.default):
            self.assertFalse("FORMATION-NUDGE" in self.mux(sock, "capture-pane", "-pt", "%2"))
        print("two live servers detached refusal 1/1, explicit caller delivery 1/1, foreign writes 0/2")

    def test_nudge_watch_recovers(self):
        live = self.nudge_target(self.owner, "%1", "live")
        other = self.nudge_target(self.default, "%2", "other")
        self.nudge_target(self.owner, "%2", "legacy")
        legacy = dict(id="legacy", pane_id="%2", exclusive_input=True)
        state = self.home / "state/mail-nudge"

        self.register_nudge_rows(legacy)
        with subprocess.Popen([NUDGE, "--watch", "--interval", "1", "--idle", "1", "--stale", "1"],
                              env=dict(self.env, FORMATION_WINDOW_STATUS_AUTO="0"),
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as watcher:
            try:
                wait_for(lambda: watcher.poll() is not None or (state / "watch.pid.json").exists())
                time.sleep(1.1)
                self.assertIsNone(watcher.poll())
                self.assertFalse(self.writes.stat().st_size)
                self.register_nudge_rows(legacy, live)
                wait_for(lambda: (state / "pane-1.json").exists())
                # Do not treat the last sweep's chosen socket as a caller.
                self.register_nudge_rows(legacy, live, other)
                time.sleep(1.2)
                self.assertIsNone(watcher.poll())
                self.assertFalse(self.writes.stat().st_size)
                self.register_nudge_rows(legacy, live)
                wait_for(lambda: self.writes.read_text().count("send-keys") == 2)
                self.assertFalse((state / "pane-2.json").exists())
            finally:
                watcher.terminate()
                errors = watcher.communicate(timeout=5)[1]
        self.assertEqual(watcher.returncode, 0)
        self.assertIn(b"skipping worker=legacy", errors)
        print("watch idle and ambiguous sweeps survived 2/2, recovery 1/1, legacy writes 0/1")

    def test_reopen_registered_pane(self):
        self.inside(self.owner, "%1", CLI, "register", "--cli", "codex", "lead")
        self.inside(self.owner, "%0", CLI, "msg", "lead", "unread fixture")
        mail = self.mail.read_bytes()
        self.writes.write_text("")
        for sock in (self.owner, self.default):
            self.mux(sock, "set-option", "-pt", "%2", "@formation_identity_locked", "lead")

        # No advice to reap a live pane, even if its number is absent on another server.
        err = self.root / "err"
        self.inside(self.owner, "%2", CLI, "whoami", code=8)
        refusal = err.read_text()
        self.assertIn("registered to another pane", refusal)
        self.assertEqual(len(refusal.splitlines()), 1)
        self.mux(self.default, "kill-pane", "-t", "%1")
        self.inside(self.default, "%2", CLI, "whoami", code=8)
        self.assertEqual(err.read_text(), refusal)

        self.mux(self.owner, "kill-pane", "-t", "%1")
        record = self.registry.read_text()
        row = json.loads(record)
        for invalid in (record * 2, json.dumps(dict(row, tmux_server_pid=row["tmux_server_pid"] + 1)),
                        json.dumps(dict(row, relay_reason=None, briefing="fixture.md"))):
            self.registry.write_text(invalid)
            self.inside(self.owner, "%2", CLI, "whoami", code=8)
            self.assertEqual(err.read_text(), refusal)
        self.registry.write_text(record)
        for args in (("whoami",), ("msg", "lead", "blocked"), ("inbox",)):
            self.inside(self.owner, "%2", CLI, *args, code=8)
            self.assertEqual((self.root / "out").read_text(), "")
            self.assertEqual(err.read_text().splitlines(), [
                refusal.strip(),
                "formation: pane %1 is closed. Run 'formation reap lead' from another pane "
                "on this server, then 'formation register --cli codex lead' here.",
            ])
        self.assertEqual(self.mail.read_bytes(), mail)
        self.assertFalse((self.mail.parent / "cursor/lead.txt").exists())
        self.assertFalse(self.writes.stat().st_size)

        self.inside(self.owner, "%0", CLI, "reap", "lead")
        self.inside(self.owner, "%2", CLI, "register", "--cli", "codex", "lead")
        self.inside(self.owner, "%2", CLI, "whoami")
        self.assertEqual((self.root / "out").read_text(), "lead pane=%2 context=worker\n")

    def test_bound(self):
        def owner_only(*expected):
            calls = self.writes.read_text().splitlines()
            self.assertTrue(calls and all(c.startswith(f"explicit {self.owner} ") for c in calls), calls)
            for cmd in expected:
                self.assertTrue(any(c.endswith(" " + cmd) for c in calls), calls)
            self.writes.write_text("")

        self.inside(self.owner, "%0", CLI, "register", "--cli", "claude", "old")
        self.inside(self.owner, "%1", "env", "FORMATION_PARENT=old", "FORMATION_PARENT_PANE=%0",
                    CLI, "register", "--cli", "claude", "--task", "fixture", "worker")
        owner_only("set-option")
        parent, worker = map(json.loads, self.registry.read_text().splitlines())
        pid = int(self.mux(self.owner, "display-message", "-p", "#{pid}"))
        for row in (parent, worker):
            self.assertEqual((row["tmux_socket"], row["tmux_server_pid"]), (str(self.owner), pid))
        self.inside(self.owner, "%1", CLI, "ask", "fixture")
        rid = json.loads(self.events.read_text().splitlines()[-1])["request_id"]
        owner_only("set-option", "display-message")

        def register(**fields):
            self.registry.write_text(json.dumps(parent) + "\n" + json.dumps(dict(worker, **fields)) + "\n")

        for invalid in (dict(tmux_server_pid=pid + 1), dict(tmux_socket=str(self.root / "gone")),
                        dict(tmux_socket=None)):
            register(**invalid)
            size = self.mail.stat().st_size
            for cmd in ((CLI, "msg"), (SEND,)):
                self.inside(self.owner, "%0", *cmd, "worker", "fixture", code=8)
            self.assertEqual(self.mail.stat().st_size, size)
            self.inside(self.owner, "%0", CLI, "resolve", rid, "answer", code=8)
            self.assertFalse(self.writes.stat().st_size)
            self.assertFalse(json.loads(self.events.read_text().splitlines()[-1])["closed"])
        print("stale or invalid server refused before mail append 6/6")
        register()
        self.assertEqual(self.outside(CLI, "--operator", "resolve", rid, "answer"), "8 True")
        self.assertFalse(self.writes.stat().st_size)
        self.inside(self.owner, "%0", CLI, "resolve", rid, "answer")
        owner_only("set-option", "paste-buffer", "send-keys")
        self.assertEqual(self.mux(self.owner, "show-options", "-pvt", "%1", "@formation_status"), "RUNNING")

        # A live caller on a different server must not signal its local lookalike.
        self.mux(self.default, "set-option", "-pt", "%1", "@formation_identity_locked", "worker")
        self.inside(self.default, "%1", CLI, "whoami", code=8)
        for cmd in ((CLI, "msg"), (SEND,)):
            self.inside(self.default, "%2", *cmd, "worker", "fixture")
            owner_only("set-option", "display-message")

        self.assertTrue(self.relay()[0].startswith("None "))
        owner_only("set-option", "display-message")
        self.assertEqual(self.mux(self.owner, "show-options", "-pvt", "%1", "@formation_mail_pending"), "35")
        self.mux(self.owner, "set-option", "-pt", "%1", "@formation_exclusive_input", "1")
        register(exclusive_input=True)
        nudge = (NUDGE, "--idle", "1", "--stale", "1")
        self.assertEqual(self.outside(*nudge).split()[0], "0")
        time.sleep(1.1)
        self.assertEqual(self.outside(*nudge).split()[0], "0")
        owner_only("load-buffer", "paste-buffer", "send-keys")
        self.assertEqual(self.mux(self.default, "show-options", "-pqvt", "%1", "@formation_mail_pending"), "")
        print("bound register/ask/resolve/msg/send/relay/nudge 7/7, stale or wrong context refused 5/5")

    def test_unbound(self):
        worker = dict(id="worker", pane_id="%1", parent_id="old", parent_pane="%0",
                      cli="claude", exclusive_input=True, session_id="sid")
        self.registry.write_text(json.dumps(worker) + "\n")
        request = dict(worker_id="worker", parent_id="old", event="ask", closed=False,
                       state="WAITING_PARENT", next_state="RUNNING", question="fixture")
        events = "".join(json.dumps(dict(request, request_id=rid)) + "\n" for rid in ("req-a", "req-b"))
        self.events.write_text(events)
        reviews = self.home / "reviews/events.jsonl"
        reviews.parent.mkdir()
        reviews.write_text(json.dumps(dict(request_id="review-1", reviewer_id="old", requester_id="worker",
                                           manager_id="worker", event="request", state="WAITING_REVIEW",
                                           closed=False, subject="fixture", created_at="", updated_at="")) + "\n")
        for pane, name in (("%0", "old"), ("%2", "new")):
            self.mux(self.default, "set-option", "-pt", pane, "@formation_identity_locked", name)
        attempts = {}

        def probe(name, *cmd):
            self.writes.write_text("")
            result = self.outside(*cmd)
            attempts[name] = (result, self.writes.read_text().splitlines())

        # The collision in #657 was an ordinary pane, with no Formation lock.
        probe("resolve", CLI, "--operator", "resolve", "req-a", "answer")
        if attempts["resolve"][1]:
            self.assertEqual(self.mux(self.default, "show-options", "-pvt", "%1", "@formation_status"), "RUNNING")
            self.assertEqual(self.mux(self.default, "show-options", "-pvt", "%1", "@formation_mail_pending"), "1")
            self.assertIn("FORMATION-NUDGE", self.mux(self.default, "capture-pane", "-pt", "%1"))
        probe("ack", CLI, "--operator", "ack", "req-b")
        for key, value in (("identity_locked", "worker"), ("exclusive_input", "1"), ("task", "test"),
                           ("parent_id", "old"), ("parent_pane", "%0")):
            self.mux(self.default, "set-option", "-pt", "%1", "@formation_" + key, value)
        probe("msg", CLI, "msg", "--inject", "worker", "fixture")
        probe("mailbox-send", SEND, "%1", "fixture", "--inject")
        probe("review-request", CLI, "review-request", "worker", "fixture")
        probe("verdict", CLI, "verdict", "review-1", "PASS", "fixture")
        probe("window-status", WINDOW, "apply", "--pane", "%1", "--task", "fixture")
        self.mux(self.default, "set-option", "-pt", "%1", "@formation_mail_pending", "31")
        nudge = (NUDGE, "--idle", "1", "--stale", "1")
        probe("mail-nudge", *nudge)
        if attempts["mail-nudge"][0].startswith("0 "):
            time.sleep(1.2)
            probe("mail-nudge", *nudge)
        attempts["relay"] = self.relay()
        probe("reparent", CLI, "--operator", "reparent", "old", "new", "worker")
        brief = self.root / "fixture.md"
        brief.write_text("Offline fixture\n")
        (self.root / "bin/grok").symlink_to("/usr/bin/true")
        probe("spawn", CLI, "spawn", "--cli", "grok", brief, "offline")
        probe("reap", CLI, "reap", "--force", "worker")
        written = [k for k, (_, calls) in attempts.items() if calls]
        print(f"unbound writes {len(written)}/{len(attempts)} {written}", flush=True)
        for name, (result, calls) in attempts.items():
            with self.subTest(name=name):
                self.assertEqual(calls, [])
                self.assertEqual(result, "8 True")
        self.assertEqual(self.events.read_text(), events)
        self.assertEqual(self.registry.read_text(), json.dumps(worker) + "\n")
        self.assertFalse(self.mail.exists() and self.mail.stat().st_size)
        self.assertEqual(self.outside(SEND, "%1", "offline", "--no-nudge").split()[0], "0")
        self.assertFalse(self.writes.read_text())
        # Even a held worker with a pull-only parent must stop before gate delivery.
        held = dict(worker, cli="codex", session_id="a" * 36, parent_pane=None, briefing="")
        self.registry.write_text(json.dumps(held) + "\n")
        self.assertEqual(self.outside(CLI, "--operator", "gate", "worker"), "8 True")
        self.assertFalse(self.writes.stat().st_size)
        print("unbound refusals 12/12, gate refused 1/1, offline append 1/1")


if __name__ == "__main__":
    unittest.main()
