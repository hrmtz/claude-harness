#!/usr/bin/env python3
"""#538. Exercise the worktree CLI through stable, proven private tmux panes."""
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/formation"
STAMP = "2026-12-23T03:00:00Z"
PAYLOAD = "fixture-100\n" + "移" * 1100 + "➡️\n\n"
DRIVER = r"""
name="$1"
while IFS= read -r slot; do
  set --
  while IFS= read -r -d '' arg; do set -- "$@" "$arg"; done <"$HOME/$slot.args"
  # A stale inherited claim must lose to the real locked identity and route.
  FORMATION_SELF=old FORMATION_PARENT=old "$FORMATION_BIN" "$@" \
      >"$HOME/$slot.out" 2>"$HOME/$slot.err"
  echo "$?" >"$HOME/$slot.rc"
done <>"$HOME/$name.fifo"
"""


def dump(path, rows):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def load(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def message(seq, sender, body):
    return {"seq": seq, "ts": STAMP, "from": sender, "to": "old", "body": body,
            "session_id": "sid-" + sender}


def request(req, worker="worker", closed=False):
    return dict(request_id=req, worker_id=worker, parent_id="old",
                event="ack" if closed else "ask", closed=closed, question="synthetic " + req,
                state="RUNNING" if closed else "WAITING_PARENT", next_state="RUNNING",
                created_at=STAMP, updated_at=STAMP)


def wait_for(path):
    deadline = time.monotonic() + 25
    while not (path.exists() and path.stat().st_size):
        if time.monotonic() > deadline:
            raise AssertionError(f"timeout waiting for {path.name}")
        time.sleep(.01)


class Handoff(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/tmp", prefix="reparent-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "state"
        self.directory = self.home / "formation"
        self.journal = self.directory / "reparent"
        self.registry = self.directory / "registry.jsonl"
        self.remote = self.directory / "remote_registry.jsonl"
        self.cursor = self.home / "mailbox/cursor"
        self.log = self.home / "mailbox/log.jsonl"
        self.counter = self.home / "mailbox/log.jsonl.seq"
        self.events = self.home / "requests/events.jsonl"
        self.socket = self.root / f"tmux-{os.getuid()}/default"
        for path in (self.directory, self.cursor, self.events.parent, self.socket.parent):
            path.mkdir(parents=True, mode=0o700)
        self.env = dict(HOME=str(self.root), PATH=os.environ["PATH"], SHELL="/bin/bash",
                        TMUX_TMPDIR=str(self.root), TMPDIR=str(self.root),
                        FORMATION_HOME=str(self.home), FORMATION_TEST_FIXTURE="1",
                        FORMATION_BIN=str(CLI), CODEX_HOME=str(self.root / "codex"))
        self.assertEqual({k for k in self.env if k.startswith("TMUX")}, {"TMUX_TMPDIR"})
        self.assertEqual(self.socket.parent.parent, Path(self.env["TMUX_TMPDIR"]))
        self.driver = self.root / "driver"
        self.driver.write_text(DRIVER)
        self.slot = 0
        self.panes = {}
        self.fifos = {}
        self.mux("-f", "/dev/null", "new-session", "-ds", "test", "sleep 900")
        self.addCleanup(self.mux, "kill-server")
        self.server = self.mux("display-message", "-p", "#{socket_path},#{pid},0")
        for name in ("old", "new", "worker", "sibling"):
            self.add_pane(name)
        for name in ("worker", "sibling"):
            self.option(name, "parent_id", "old")
            self.option(name, "parent_pane", self.panes["old"])
        self.seed()

    def mux(self, *args):
        return subprocess.check_output(["tmux", "-S", self.socket, *args], env=self.env,
                                       timeout=6, text=True).strip()

    def add_pane(self, name):
        path = self.root / (name + ".fifo")
        os.mkfifo(path)
        fd = os.open(path, os.O_RDWR)
        self.addCleanup(os.close, fd)
        self.fifos[name] = fd
        self.panes[name] = self.mux("new-window", "-dP", "-F", "#{pane_id}", "-n", name,
                                    "/bin/bash", self.driver, name)
        self.option(name, "identity_locked", name)

    def option(self, name, key, *value):
        return self.mux("set-option" if value else "show-options", "-pt" if value else "-pvt",
                        self.panes[name], "@formation_" + key, *value)

    def seed(self):
        pid = int(self.mux("display-message", "-p", "#{pid}"))
        workers = [dict(id=w, pane_id=self.panes[w], parent_id="old", parent_pane=self.panes["old"],
                        tmux_socket=str(self.socket), tmux_server_pid=pid,
                        parent_route_state="ROUTABLE", parent_route_reason=None,
                        session_id="sid-" + w, session_name="test", cli="claude", spawned=STAMP,
                        relay_state="RUNNING", relay_pid=123, exclusive_input=False)
                   for w in ("worker", "sibling")]
        dump(self.registry, workers)
        dump(self.remote, [dict(id="remote", pane_id=self.panes["sibling"], host="fixture",
                                origin="spawn", state="active", parent_id="old",
                                parent_pane=self.panes["old"], session_id="sid-remote",
                                mail_floor=42, heartbeat_interval_s=12, registered=STAMP)])
        dump(self.events, [request("req-one"), request("req-two"), request("req-closed", closed=True),
                           request("req-sibling", "sibling"), request("req-remote", "remote")])
        dump(self.log, [message(99, "worker", "read-99"), message(100, "worker", PAYLOAD),
                        message(101, "sibling", "unrelated-101")])
        self.counter.write_text("101\n")
        (self.cursor / "old.txt").write_text("99\n")
        (self.cursor / "new.txt").write_text("120\n")

    def start(self, name, *args):
        self.slot += 1
        slot = self.root / str(self.slot)
        slot.with_suffix(".args").write_bytes(b"".join(a.encode() + b"\0" for a in args))
        os.write(self.fifos[name], (slot.name + "\n").encode())
        return slot

    def finish(self, slot, code=0):
        rc = slot.with_suffix(".rc")
        wait_for(rc)
        self.assertEqual(int(rc.read_text()), code, slot.with_suffix(".err").read_text()[:500])
        return slot.with_suffix(".out").read_text()

    def call(self, name, *args, code=0):
        return self.finish(self.start(name, *args), code)

    def outside(self, *args, code=0):
        result = subprocess.run([CLI, *args], capture_output=True, timeout=20,
                                env=dict(self.env, FORMATION_TEST_OPERATOR="1"), text=True)
        self.assertEqual(result.returncode, code, result.stderr[:400])
        return result.stdout

    def receipt(self, line):
        return re.search(r"handoff=([0-9a-f]{32}) ", line).group(1)

    def check_delivery(self):
        rows = load(self.log)
        self.assertEqual([(r["seq"], r["to"]) for r in rows],
                         [(99, "old"), (101, "old"), (121, "new")])
        self.assertTrue(rows[2]["body"].encode() == PAYLOAD.encode())
        self.assertEqual(rows[2]["reparented_from"]["seq"], 100)
        self.assertEqual(rows[2]["session_id"], "sid-worker")
        self.assertEqual(int(self.counter.read_text()), 121)
        self.assertEqual(int((self.cursor / "old.txt").read_text()), 99)
        self.assertEqual(int((self.cursor / "new.txt").read_text()), 120)
        self.assertEqual(self.option("worker", "parent_id"), "new")
        self.assertEqual(self.option("worker", "parent_pane"), self.panes["new"])
        self.assertEqual(self.option("sibling", "parent_id"), "old")
        requests = {r["request_id"]: r["parent_id"] for r in load(self.events)}
        self.assertEqual(requests["req-one"], "new")
        self.assertEqual(requests["req-two"], "new")
        self.assertEqual(requests["req-closed"], "old")
        self.assertEqual(requests["req-sibling"], "old")
        inbox = self.call("new", "inbox")
        self.assertEqual(inbox.count("fixture-100"), 1)
        self.assertNotIn("read-99", inbox)
        self.assertNotIn("unrelated-101", inbox)
        self.assertNotIn("fixture-100", self.call("new", "inbox"))
        old = self.call("old", "inbox")
        self.assertIn("unrelated-101", old)
        self.assertNotIn("fixture-100", old)

    def test_direct(self):
        earlier = load(self.registry)
        old_remote = load(self.remote)
        names = self.mux("list-windows", "-F", "#{window_id}|#{window_name}")
        command = ("reparent", "old", "new", "worker", "remote")
        reply = self.call("old", *command)
        hid = self.receipt(reply)
        self.assertEqual(reply, self.call("old", *command))
        self.assertEqual(reply, self.call("new", "reparent", "--apply", hid))
        self.assertEqual(load(self.registry), [dict(earlier[0], parent_id="new",
                                                    parent_pane=self.panes["new"]), earlier[1]])
        self.assertEqual(load(self.remote), old_remote + [
            dict(old_remote[0], parent_id="new", parent_pane=self.panes["new"])])
        self.assertEqual(names, self.mux("list-windows", "-F", "#{window_id}|#{window_name}"))
        self.assertEqual(self.option("worker", "identity_locked"), "worker")
        self.assertEqual(len(load(self.events)), 8)
        saved = self.journal / hid
        self.assertEqual(saved.stat().st_mode & 0o777, 0o700)
        self.assertEqual((saved / "before.json").stat().st_mode & 0o777, 0o600)
        self.assertTrue(json.loads((saved / "before.json").read_bytes())["mail"][0]["body"] == PAYLOAD)
        self.assertNotIn("fixture-100", (saved / "plan.json").read_text())
        self.check_delivery()
        self.call("worker", "report", "fresh local")
        self.assertEqual(load(self.log)[-1]["to"], "new")
        self.call("worker", "msg", "old", "stale route", code=8)
        self.call("old", "ack", "req-one", code=5)
        self.call("old", "resolve", "req-two", "rejected", code=5)
        self.call("new", "ack", "req-one")
        self.call("new", "resolve", "req-two", "accepted")
        self.assertTrue(all(r["closed"] for r in load(self.events)[-2:]))

    def test_missing_old(self):
        self.mux("kill-pane", "-t", self.panes["old"])
        args = ("reparent", "old", "new", "worker", "remote")
        self.outside(*args, code=8)
        self.call("new", *args, code=8)
        self.call("sibling", "--operator", *args, code=8)
        hid = self.receipt(self.outside("--operator", *args))
        self.assertEqual(load(self.remote)[-1]["parent_id"], "new")
        self.assertEqual(load(self.registry)[0]["parent_id"], "new")
        self.assertEqual(load(self.events)[-1]["parent_id"], "new")
        self.call("new", "reparent", "--apply", hid, code=8)
        self.outside("--operator", "reparent", "--apply", hid)
        self.assertEqual(self.call("new", "inbox").count("fixture-100"), 1)

    def test_registered_leads(self):
        self.add_pane("leaf")
        self.option("leaf", "parent_id", "worker")
        self.option("leaf", "parent_pane", self.panes["worker"])
        rows = load(self.registry)
        rows.append(dict(id="leaf", pane_id=self.panes["leaf"], parent_id="worker",
                         parent_pane=self.panes["worker"], session_id="sid-leaf"))
        for lead in ("old", "new"):
            rows.append(dict(id=lead, pane_id=self.panes[lead], session_id="sid-" + lead,
                             cli="claude", parent_id=None, parent_pane=None))
        dump(self.registry, rows)
        hid = self.receipt(self.call("old", "reparent", "--approve", "old", "new", "worker"))
        dump(self.registry, rows[:-1] + [dict(rows[-1], session_id="replacement")])
        self.call("new", "reparent", "--apply", hid, code=8)
        self.assertEqual(self.option("worker", "parent_id"), "old")
        dump(self.registry, rows)
        self.call("new", "reparent", "--apply", hid)
        self.assertEqual(load(self.registry)[1:], rows[1:])
        self.assertEqual(self.option("leaf", "parent_id"), "worker")
        self.check_delivery()

    def test_unrelated_writes_during_recovery(self):
        hid = self.receipt(self.call("old", "reparent", "--approve", "old", "new", "worker"))
        self.fault(hid, "log.jsonl")
        rows = load(self.log)
        dump(self.log, rows[:-1] + [dict(rows[-1], msg_id="changed-in-flight")])
        self.call("new", "reparent", "--apply", hid, code=5)
        self.assertTrue((self.journal / "pending").is_file())
        dump(self.log, rows)
        self.call("sibling", "report", "in flight")
        self.call("new", "reparent", "--apply", hid)
        self.assertEqual(int(self.counter.read_text()), 122)
        self.assertEqual(self.call("new", "inbox").count("fixture-100"), 1)
        self.assertEqual(self.call("old", "inbox").count("in flight"), 1)

    def test_screen_unread_mail(self):
        # A legacy or force-written row may predate the current mailbox policy.
        # Put the match early in a long body to exercise grep's early exit.
        canary = "fixture_" + "password=" + "synthetic-only"
        blocked = message(102, "worker", canary + "\n" + "x" * 65536)
        dump(self.log, load(self.log) + [blocked])
        self.counter.write_text("102\n")
        hid = self.receipt(self.call("old", "reparent", "--approve", "old", "new", "worker"))
        self.fault(hid, "pending")
        reply = self.call("new", "reparent", "--apply", hid)
        self.assertIn("skipped_credential_seqs=102", reply)
        self.assertTrue(canary not in reply)
        self.assertEqual(self.call("old", "reparent", "--apply", hid), reply)
        rows = load(self.log)
        self.assertTrue([r for r in rows if r["seq"] == 102] == [blocked])
        self.assertTrue([r["body"] for r in rows if r["to"] == "new"] == [PAYLOAD])
        self.assertEqual(sum(canary in r["body"] for r in rows), 1)
        saved = self.journal / hid
        receipt = json.loads((saved / "plan.json").read_bytes())
        self.assertEqual(receipt["skipped_credential_seqs"], [102])
        self.assertEqual(receipt["moved"], 1)
        self.assertTrue(all(canary.encode() not in p.read_bytes() for p in saved.iterdir()))
        print("PASS 2/2 sensitive row retained and ordinary row delivered", flush=True)

    def test_pipe_in_pane_option(self):
        self.option("worker", "parent_id", "old|other")
        args = ("reparent", "old", "new", "worker")
        self.call("old", *args, code=5)
        self.assertEqual(self.option("worker", "parent_id"), "old|other")
        self.option("worker", "parent_id", "old")
        self.option("sibling", "parent_id", "old|other")
        self.call("old", *args)
        self.assertEqual(self.option("worker", "parent_id"), "new")
        self.assertEqual(self.option("sibling", "parent_id"), "old|other")
        print("PASS 2/2 pipe in selected and unrelated parent options", flush=True)

    def test_request_writer_rechecks_parent(self):
        # Call the library directly with the actor from a stale pre-lock read.
        stale = load(self.events)[0]["parent_id"]
        self.call("old", "reparent", "old", "new", "worker")
        command = ["/bin/bash", "-c", 'source "$1" && request_transition req-one ack "$2" accepted',
                   "_", ROOT / "lib/requests.sh"]
        before = self.events.read_bytes()
        self.assertEqual(subprocess.run([*command, stale], env=self.env, capture_output=True).returncode, 5)
        self.assertTrue(self.events.read_bytes() == before)
        subprocess.run([*command, "new"], env=self.env, capture_output=True, check=True)
        closed = load(self.events)[-1]
        self.assertTrue(closed["closed"] and closed["actor"] == "new")
        print("PASS 2/2 stale and current actors checked inside the request writer", flush=True)

    def state(self):
        return ([p.read_bytes() for p in (self.registry, self.remote, self.events,
                                         self.log, self.counter)],
                [(self.option(w, "parent_id"), self.option(w, "parent_pane"))
                 for w in ("worker", "sibling")])

    def test_refusals(self):
        count = 0

        def refused(expected, *args, actor="old"):
            nonlocal count
            before = self.state()
            self.call(actor, "reparent", *args, code=expected)
            self.assertTrue(self.state() == before)
            count += 1

        valid = ("old", "new", "worker", "remote")
        refused(8, *valid, actor="sibling")
        refused(8, *valid, actor="new")
        refused(8, "--apply", "f" * 32, actor="new")
        refused(2, "--apply", "../bad")
        refused(2, *valid, "worker")
        refused(2, *valid, "unknown")
        refused(2, *valid, "absent")
        refused(2, "old", "old", "worker")
        refused(2, "old", "worker", "worker")
        refused(5, "old", "missing", "worker")
        rows = load(self.registry)
        dump(self.registry, rows + [dict(id="new", pane_id=self.panes["new"], parent_id="worker")])
        refused(5, *valid)
        dump(self.registry, rows + [rows[0]])
        refused(5, *valid)
        dump(self.registry, [dict(rows[0], parent_id=None, parent_pane=None), rows[1]])
        refused(5, *valid)
        dump(self.registry, rows)
        remote = load(self.remote)
        dump(self.remote, remote + [dict(remote[0], id="worker")])
        refused(5, *valid)
        dump(self.remote, remote + [dict(remote[0], state="closed")])
        refused(5, *valid)
        self.remote.write_bytes(b"{\n")
        refused(5, *valid)
        dump(self.remote, remote)
        self.option("worker", "parent_pane", self.panes["new"])
        refused(5, *valid)
        self.option("worker", "parent_pane", self.panes["old"])
        self.add_pane("other")
        self.option("other", "identity_locked", "new")
        refused(5, *valid)
        self.option("other", "identity_locked", "other")
        (self.cursor / "old.txt").write_bytes(b"bad")
        refused(5, *valid)
        self.assertFalse((self.journal / "pending").exists())
        print(f"PASS {count}/19 rejected handoffs without route or delivery changes", flush=True)
        self.assertEqual(count, 19)

    def test_delegation(self):
        args = ("reparent", "--approve", "old", "new", "worker")
        before = self.state()
        hid = self.receipt(self.call("old", *args))
        self.assertEqual(hid, self.receipt(self.call("old", *args)))
        self.call("old", *args, "remote", code=5)
        self.call("sibling", "reparent", "--apply", hid, code=8)
        self.call("new", "reparent", "--cancel", hid, code=8)
        rows = load(self.registry)
        dump(self.registry, [dict(rows[0], session_id="changed"), rows[1]])
        self.call("new", "reparent", "--apply", hid, code=5)
        dump(self.registry, rows)
        self.call("old", "reparent", "--cancel", hid)
        self.call("new", "reparent", "--apply", hid, code=8)
        self.assertTrue(self.state() == before)
        other = self.receipt(self.call("old", *args))
        self.assertNotEqual(hid, other)
        self.mux("kill-pane", "-t", self.panes["old"])
        self.call("new", "reparent", "--apply", other)
        self.assertEqual(load(self.registry)[0]["parent_id"], "new")

    def test_reverse_and_done(self):
        self.call("worker", "done", "local completion")
        done = load(self.events)[-1]["request_id"]
        self.assertTrue(done.startswith("done-"))
        hid = self.receipt(self.call("old", "reparent", "old", "new", "worker"))
        self.call("old", "ack-done", done, code=5)
        self.call("new", "reparent", "new", "old", "worker")
        after = self.state()
        self.call("new", "reparent", "--apply", hid)
        self.assertTrue(self.state() == after)
        self.assertEqual(load(self.registry)[0]["parent_id"], "old")
        self.assertEqual(self.call("old", "inbox").count("fixture-100"), 1)
        self.call("new", "ack-done", done, code=5)
        self.call("old", "ack-done", done)
        completions = [r for r in load(self.events) if r["request_id"].startswith("done-")]
        self.assertEqual({r["request_id"] for r in completions}, {done})
        self.assertEqual(completions[-1]["mailbox_seq"], load(self.log)[-1]["seq"])
        self.assertTrue(completions[-1]["closed"])

    def test_registry_lock_lifetime(self):
        # Stall the real tmux subprocess while the owner holds all four locks.
        # The locks must outlive neither a normal return nor a killed owner.
        hid = self.receipt(self.call("old", "reparent", "--approve", "old", "new", "worker"))
        shim = self.root / "bin/tmux"
        shim.parent.mkdir()
        shim.write_text("""#!/bin/bash
echo ready >"$HOME/held"
for ((i=0; i<500; i++)); do
  [[ ! -e "$HOME/release" ]] || break
  sleep .02
done
echo done >"$HOME/returned"
""")
        shim.chmod(0o700)
        command = [sys.executable, "-IB", ROOT / "lib/reparent.py", self.home, "old",
                   self.panes["old"], "--apply", hid]
        env = dict(self.env, TMUX=self.server, PATH=str(shim.parent) + ":" + self.env["PATH"])
        owner = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with (self.directory / "registry.lock").open() as lock:
            try:
                wait_for(self.root / "held")
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                owner.kill()
                owner.wait(timeout=5)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertFalse((self.root / "returned").exists())
            finally:
                (self.root / "release").touch()
            wait_for(self.root / "returned")
        self.call("old", "reparent", "--apply", hid)
        print("PASS 2/2 registry lock held by owner only and released before helper exit", flush=True)

    def test_in_flight_ask_and_ack(self):
        # The mailbox writer lock pauses ASK and ACK after the decision write.
        hid = self.receipt(self.call("old", "reparent", "--approve", "old", "new", "worker"))
        with (self.log.parent / "log.jsonl.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            ask = self.start("worker", "ask", "concurrent question")
            ack = self.start("old", "ack", "req-one")
            deadline = time.monotonic() + 12
            while len(self.events.read_bytes().splitlines()) < 7:
                if time.monotonic() > deadline:
                    self.fail("waiting for in-flight ASK and ACK")
                time.sleep(.02)
            directory = os.open(self.directory, os.O_RDONLY)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(directory)
            handoff = self.start("new", "reparent", "--apply", hid)
        req = self.finish(ask).strip()
        self.finish(ack)
        self.finish(handoff)
        current = {r["request_id"]: r for r in load(self.events)}
        self.assertEqual(current[req]["parent_id"], "new")
        self.assertTrue(current["req-one"]["closed"])
        self.assertEqual(current["req-one"]["parent_id"], "old")
        self.assertEqual([r["to"] for r in load(self.log) if req in r["body"]], ["new"])
        self.assertEqual([r["to"] for r in load(self.log) if "req-one" in r["body"]], ["worker"])

    def fault(self, hid, stage, code=88):
        env = dict(self.env, TMUX=self.server)
        result = subprocess.run([sys.executable, "-IB", __file__, "fault", self.home,
                                 self.panes["old"], hid, stage], env=env,
                                timeout=20, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr[:400])
        with (self.directory / "registry.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_write_failure(self):
        hid = self.receipt(self.call("old", "reparent", "--approve", "old", "new", "worker", "remote"))
        before = self.state()
        self.fault(hid, "rollback", 7)
        self.assertTrue(self.state() == before)
        self.assertFalse((self.journal / "pending").exists())
        self.call("old", "reparent", "--apply", hid)
        self.check_delivery()

    def test_recovery(self):
        stages = ["before.json", "pending", "option1", "option2", "registry.jsonl",
                  "remote_registry.jsonl", "log.jsonl", "log.jsonl.seq", "events.jsonl", "plan.json"]
        recovered = 0
        for stage in stages:
            with self.subTest(stage=stage):
                self.seed()
                self.option("worker", "parent_id", "old")
                self.option("worker", "parent_pane", self.panes["old"])
                hid = self.receipt(self.call("old", "reparent", "--approve",
                                             "old", "new", "worker", "remote"))
                self.fault(hid, stage)
                if stage != "before.json":
                    self.assertEqual(json.loads((self.journal / "pending").read_bytes())["id"], hid)
                if stage == "log.jsonl":
                    self.call("new", "inbox", code=75)
                    self.call("old", "ack", "req-one", code=75)
                    self.call("worker", "report", "blocked", code=75)
                    self.call("sibling", "inbox", "--count")
                args = ("reparent", "--apply", hid)
                self.call("new", *args)
                after = self.state()
                self.call("old", *args)
                self.assertTrue(self.state() == after)
                self.assertFalse((self.journal / "pending").exists())
                self.assertEqual(len(load(self.remote)), 2)
                self.assertEqual(len(load(self.events)), 8)
                self.check_delivery()
                recovered += 1
        outcome = "PASS" if recovered == len(stages) else "FAIL"
        print(f"{outcome} {recovered}/{len(stages)} interrupted handoffs recovered twice without re-delivery",
              flush=True)


def fault(home, pane, hid, stage):
    # Inject process death in this test process only, after the real write.
    import importlib.util
    spec = importlib.util.spec_from_file_location("reparent", ROOT / "lib/reparent.py")
    handoff = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handoff)
    original_replace, original_tmux = handoff.replace, handoff.tmux

    def replace(path, data):
        if path.name == "events.jsonl" and stage == "rollback":
            raise OSError("test write failure")
        original_replace(path, data)
        if path.name == stage:
            os._exit(88)

    def tmux(*args):
        if args[0] == "set-option" and stage in ("option1", "option2"):
            original_tmux(*(args[:args.index(";")] if stage == "option1" else args))
            os._exit(88)
        return original_tmux(*args)

    handoff.replace = replace
    handoff.tmux = tmux
    sys.argv = ["reparent", home, "old", pane, "--apply", hid]
    return handoff.main()


if __name__ == "__main__":
    if sys.argv[1:2] == ["fault"]:
        sys.exit(fault(*sys.argv[2:]))
    outcome = unittest.main(verbosity=2, exit=False).result
    if outcome.wasSuccessful():
        print(f"PASS {outcome.testsRun}/{outcome.testsRun} local handoff tests")
    sys.exit(not outcome.wasSuccessful())
