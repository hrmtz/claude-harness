#!/usr/bin/env python3
"""#891. Synthetic orders through the real CLI on the private #538 server."""
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import statistics
import subprocess
import sys
import time
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_reparent as fixture
from test_codex_gate import write_rollout
from test_reparent import dump, load, wait_for


# Run hooks and time-controlled polls under the same proven pane as the CLI.
HOOK_DRIVER = r"""
cli="$FORMATION_BIN"
export CODEX_CACHE_SAFE_BIN="${cli%/harness-formation/*}/harness-core/bin/codex-cache-safe"
export CODEX_REAL_BIN="$HOME/test-codex"
FORMATION_BIN=invoke
invoke() {
  if [[ "$1" == hook || "$1" == poll ]]; then
    PATH="${cli%/*}:$PATH" XDG_RUNTIME_DIR="$HOME" CLAUDE_PLUGIN_ROOT="${cli%/bin/*}" \
      /bin/bash -c "$2" <<<"${3:-}"
  else
    "$cli" "$@"
  fi
}
"""


class OrderTest(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.Handoff()
        self.addCleanup(f.doCleanups)
        with patch.object(fixture, "DRIVER", HOOK_DRIVER + fixture.DRIVER):
            f.setUp()
        self.call = f.call
        self.log = f.home / "orders/events.jsonl"
        self.lock = self.log.with_suffix(".jsonl.lock")
        rows = load(f.registry)
        for lead in ("old", "new"):
            rows.append(dict(rows[0], id=lead, pane_id=f.panes[lead], session_id=None,
                             parent_id=None, parent_pane=None))
            (f.cursor / f"{lead}.txt").write_text("0\n")
        dump(f.registry, rows)
        dump(f.log, [])
        dump(f.events, [])
        f.counter.write_text("0\n")

    def order(self, text, *opts, sender="old", target="worker", why="fixture"):
        out = self.call(sender, "order", "--why", why, *opts, target, text)
        self.assertRegex(out, r"^ord-\d+ \S+ OPEN")
        return out.split()[0]

    def refuse(self, actor, *args, code=6, contains=""):
        slot = self.f.start(actor, *args)
        self.f.finish(slot, code)
        self.assertIn(contains, slot.with_suffix(".err").read_text())

    def status(self, key, expected):
        out = self.call("old", "orders", "--all")
        self.assertIn(f"{key} {expected}", out)

    def hook(self, actor, event, **fields):
        manifest = json.loads((fixture.ROOT / "hooks/hooks.json").read_text())
        command = next(h["command"] for group in manifest["hooks"][event]
                       for h in group["hooks"] if "mailbox_unread_" in h["command"])
        payload = dict(hook_event_name=event, session_id=actor, **fields)
        out = self.call(actor, "hook", command, json.dumps(payload))
        if event == "Stop" and out:
            result = json.loads(out)
            self.assertEqual(result["decision"], "block")
            return result["reason"]
        return out

    def shell(self, script, code=0):
        f = self.f
        p = subprocess.run(["/bin/bash", "-c", 'source "$FORMATION_BIN"\n' + script],
                           env=dict(f.env, FORMATION_TEST_OPERATOR="1", FORMATION_SELF="old",
                                    TMUX=f.server), text=True, capture_output=True, timeout=30)
        self.assertEqual(p.returncode, code, p.stderr[:300])
        return p.stdout

    def poll(self, actor, command="cmd_wait", steps="exit 42", code=42):
        # Bound a sleeping wait and advance the follower's clock without a production test knob.
        return self.call(actor, "poll", f"""
            source "$CLAUDE_PLUGIN_ROOT/bin/formation"
            FORMATION_INBOX_FOLLOW_FORCE_POLL=1
            step=0
            sleep() {{ SECONDS=$((SECONDS + 30)); step=$((step + 1)); {steps}; }}
            {command}
        """, code=code)

    def check_alert(self, actor, pair, steps=None):
        seen = self.log.parent / f"seen.{actor}"
        cursor = self.f.cursor / f"{actor}.txt"
        before = cursor.read_bytes()
        notice = self.poll(actor, steps=steps, code=0) if steps else self.call(actor, "wait")
        self.assertEqual(len(notice.splitlines()), 1)
        self.assertIn(pair, notice)
        self.assertNotIn("private", notice)
        self.assertIn(pair, self.call(actor, "inbox", "--history"))
        stream = self.poll(actor, "cmd_inbox --follow", "if (( step == 3 )); then exit 42; fi")
        self.assertEqual(stream.count(pair), 1)
        self.assertNotIn("private", stream)
        self.assertFalse(seen.exists())
        self.assertEqual(cursor.read_bytes(), before)
        self.assertIn(pair, self.call(actor, "inbox"))
        self.assertEqual(self.poll(actor), "")
        self.assertEqual(self.poll(actor, "cmd_inbox --follow"), "")

    def test_wait_overdue(self):
        key = self.order("private work")
        rows = load(self.log)
        rows[-1]["answer_by"] = 1
        dump(self.f.root / "late", rows)
        steps = 'if (( step == 1 )); then mv "$HOME/late" "$FORMATION_ORDER_LOG"; else exit 42; fi'
        self.check_alert("old", f"{key} overdue", steps)

    def test_wait_reap_by_another(self):
        key = self.order("private request", sender="new")
        self.order("own request")
        self.call("old", "reap", "worker")
        self.check_alert("new", f"{key} gone")
        self.assertEqual(self.poll("old"), "")

    def test_follow_reports_new_pairs_while_others_are_unread(self):
        first = self.order("private work", sender="new")
        second = self.order("private task", sender="new", target="sibling")
        rows = load(self.log)
        for row in rows:
            row["answer_by"] = 1
        dump(self.log, rows)
        self.call("old", "reap", "worker")
        self.log.rename(self.f.root / "reaped")
        dump(self.f.root / "both", rows)
        dump(self.log, rows[:1])
        stream = self.poll("new", "cmd_inbox --follow", """
            case $step in
              1) mv "$HOME/both" "$FORMATION_ORDER_LOG" ;;
              2) mv "$HOME/reaped" "$FORMATION_ORDER_LOG" ;;
              4) exit 42 ;;
            esac""")
        self.assertEqual(len(stream.splitlines()), 3)
        for pair in (f"{first} overdue", f"{second} overdue", f"{first} gone"):
            self.assertEqual(stream.count(pair), 1)
        self.assertNotIn("private", stream)
        view = self.call("new", "inbox")
        self.assertIn(f"{first} gone", view)
        self.assertIn(f"{second} overdue", view)
        self.assertEqual(self.poll("new"), "")

    def test_wait_batch_keeps_all_pairs_for_inbox(self):
        self.order("private")
        row = load(self.log)[0]
        dump(self.log, [dict(row, request_id=f"ord-{i}", answer_by=1) for i in range(1, 13)])
        notice = self.call("old", "wait")
        self.assertEqual(len(notice.splitlines()), 1)
        self.assertEqual(notice.count("overdue"), 8)
        self.assertIn("+4 more", notice)
        self.assertEqual(self.call("old", "inbox").count(" overdue from=worker"), 12)
        self.assertEqual(self.poll("old"), "")

    def test_wait_objection_and_cancel_use_mail(self):
        key = self.order("private request")
        self.call("worker", "inbox")
        self.call("worker", "object", key, "private objection")
        self.assertIn("wait: mail unread=1", self.call("old", "wait"))
        self.assertIn("private objection", self.call("old", "inbox"))
        self.assertEqual(self.poll("old"), "")
        cancel = self.call("old", "cancel", key, "private reason").split()[0]
        self.assertIn("wait: mail unread=1", self.call("worker", "wait"))
        self.assertIn(f"{cancel} order cancel OPEN", self.call("worker", "inbox"))
        self.assertEqual(self.poll("worker"), "")
        rows = load(self.log)
        rows[-1]["answer_by"] = 1
        dump(self.log, rows)
        self.check_alert("old", f"{cancel} overdue")

    def test_wait_quiet_replies(self):
        read = self.order("private work", sender="new")
        resolved = self.order("result", sender="new")
        expired = self.order("late", "--until", "2001-01-01T00:00:00Z", sender="new")
        replaced = self.order("temporary", sender="new")
        for key in (read, resolved, expired):
            self.call("worker", "ack", key, "private reading")
        self.call("worker", "resolve", resolved, "private result")
        self.order("new plan", "--replaces", replaced)
        self.assertEqual(self.poll("new"), "")
        self.assertEqual(self.poll("new", "cmd_inbox --follow"), "")
        view = self.call("new", "inbox")
        for expected in (f"{read} read", f"{resolved} resolved",
                         f"{expired} read from=worker OVER (expired)", f"{replaced} replaced"):
            self.assertIn(expected, view)

    def test_exclusive_order_nudge(self):
        f = self.f

        def nudges(name):
            screen = f.mux("capture-pane", "-pJt", f.panes[name])
            self.assertFalse("private" in screen)
            return screen.count("pull with formation inbox")

        f.option("worker", "exclusive_input", "1")
        self.order("private pane only")
        self.assertEqual(nudges("worker"), 0)
        dump(f.registry, [dict(r, exclusive_input=True) for r in load(f.registry)])
        f.option("worker", "exclusive_input", "0")
        self.order("private registry only")
        self.assertEqual(nudges("worker"), 0)
        f.option("worker", "exclusive_input", "1")
        f.option("old", "exclusive_input", "1")
        for _ in range(2):
            key = self.order("private work")
            self.assertEqual(nudges("worker"), 1)
        for _ in range(2):
            self.call("worker", "object", key, "private objection")
            self.assertEqual(nudges("old"), 1)
        cancel = self.call("old", "cancel", key, "private reason").split()[0]
        self.assertEqual(nudges("worker"), 2)
        self.call("worker", "ack", cancel, "private reading")
        self.assertEqual(nudges("old"), 1)
        # A newer badge can make the signal a no-op even on a reused pane.
        # The counter keeps it in this generation; above it a badge is stale (#905).
        f.counter.write_text("9998\n")  # the next row takes 9999
        f.option("worker", "mail_pending", "9999")
        f.option("worker", "identity_locked", "different")
        self.order("private stale route")
        self.assertEqual(nudges("worker"), 2)

    def codex_worker(self, exclusive=False):
        f = self.f
        sid, thread = str(uuid.uuid4()), str(uuid.uuid4())
        home = Path(f.env["CODEX_HOME"])
        (home / "plugins/cache").mkdir(parents=True)
        (home / "plugins/harness-local-inventory.json").write_text("[]")
        self.rollout = write_rollout(home, thread, sid)
        native = f.root / "test-codex"
        native.write_text("""#!/bin/bash
if [[ "$*" == 'plugin marketplace list --json' ]]; then
  if [[ -f "$HOME/hold" ]]; then
    echo waiting >"$HOME/checking"
    while [[ -f "$HOME/hold" ]]; do sleep .05; done
  fi
  echo '{"marketplaces":[]}'
  exit 0
fi
[[ $# == 5 && $1 == queue && $2 == --thread && $3 == %s && $4 == --message ]] || exit 2
printf '%%s\\n' "$5" >>"$HOME/queued"
[[ ! -f "$HOME/queue-failed" ]]
""" % thread)
        native.chmod(0o700)
        queue = f.root / "queued"
        queue.touch()
        rows = load(f.registry)
        rows[0].update(cli="codex", session_id=sid, briefing="fixture", exclusive_input=exclusive)
        dump(f.registry, rows)
        f.option("worker", "cli", "codex")
        f.option("worker", "spawn_id", sid)
        f.option("worker", "exclusive_input", str(int(exclusive)))
        f.option("worker", "task", "fixture")
        self.call("worker", "done", "finished")
        self.call("worker", "hook", "stty raw -echo min 0 time 1 </dev/tty")
        self.addCleanup(self.assert_no_keys)
        return queue

    def assert_no_keys(self):
        size = self.call("worker", "hook", "dd if=/dev/tty bs=2048 count=1 2>/dev/null | wc -c")
        self.assertEqual(int(size), 0)

    def codex_launcher(self):
        return fixture.ROOT.parent / "harness-core/bin/codex-cache-safe"

    def append_rollout(self, kind):
        with self.rollout.open("a") as stream:
            stream.write(json.dumps({"type": "event_msg", "payload": {"type": kind}}) + "\n")

    def wake_state(self):
        return json.loads((self.f.home / "orders/codex-wake.json").read_text())

    def run_turn_end(self, launcher=None):
        launcher = launcher or self.codex_launcher()
        proc = subprocess.run(
            ["python3", "-IB", str(fixture.ROOT / "lib/codex_gate.py"),
             "turn-end", "worker", str(self.f.home), str(launcher)],
            env=dict(self.f.env, CODEX_REAL_BIN=str(self.f.root / "test-codex"),
                     CODEX_CACHE_SAFE_BIN=str(self.codex_launcher())),
            capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr[-400:])

    def wait_queue(self, queue, count):
        deadline = time.monotonic() + 5
        while len(queue.read_text().splitlines()) < count:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.05)
        self.assertEqual(len(queue.read_text().splitlines()), count)

    def start_relay(self, extra_env=None):
        f = self.f
        pidfile = f.directory / "worker.relay_pid"
        if pidfile.exists():
            pidfile.unlink()
        env = dict(f.env, TMUX=f.server, FORMATION_RELAY_PID_FILE=str(pidfile),
                   CODEX_CACHE_SAFE_BIN=str(self.codex_launcher()),
                   CODEX_REAL_BIN=str(f.root / "test-codex"),
                   FORMATION_RELAY_FORCE_POLL="1", FORMATION_RELAY_POLL_INTERVAL=".05")
        if extra_env:
            env.update(extra_env)
        relay = subprocess.Popen(
            ["/bin/bash", str(fixture.ROOT / "lib/mailbox_relay.sh"), "worker", f.panes["worker"]],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop_relay, relay)
        wait_for(pidfile)
        return relay

    def stop_relay(self, relay):
        if relay.poll() is None:
            relay.terminate()
            try:
                relay.wait(timeout=5)
            except subprocess.TimeoutExpired:
                relay.kill()
                relay.wait(timeout=5)

    def editor(self, text="", above="", below=""):
        screen = f"\033[2J\033[H{above}\r\n──────\r\n› {text}\r\n──────\r\n{below}\033[3;3H"
        self.call("worker", "hook", "printf %s " + shlex.quote(screen) + " >/dev/tty")

    def test_idle_codex_order_wakes_once(self):
        f = self.f
        queue = self.codex_worker()
        (f.cursor / "worker.txt").write_text("999\n")  # Prior mailbox generation (#905).
        relay = self.start_relay()
        for i, text in enumerate(("", "\033[2mExplain this code\033[0m"), 1):
            self.editor(text)
            slot = f.start("old", "order", "--why", "fixture", "worker", "private " + str(i))
            f.finish(slot)
            self.assertIn("signal=relay-owned", slot.with_suffix(".err").read_text())
            seq = load(f.log)[-1]["seq"]
            deadline = time.monotonic() + 5
            while f.mux("show-options", "-pqvt", f.panes["worker"], "@formation_mail_pending") != str(seq):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.05)
            self.order("private " + str(i))
            lines = queue.read_text().splitlines()
            self.assertEqual(len(lines), i)
            self.assertEqual(lines[-1], f"[FORMATION-NUDGE from=old seq={seq}] read formation inbox")
            self.assertIn(f"ord-{i} order OPEN", self.call("worker", "inbox"))
        self.assertIsNone(relay.poll())

    def test_codex_order_unconfirmed_is_not_resent(self):
        f = self.f
        queue = self.codex_worker()
        self.editor()
        (f.root / "queue-failed").touch()
        self.refuse("old", "order", "--why", "fixture", "worker", "check", code=4, contains="do not resend")
        self.assertEqual(self.order("check"), "ord-1")
        self.assertEqual(len(queue.read_text().splitlines()), 1)
        self.assertEqual(f.option("worker", "mail_pending"), str(load(f.log)[-1]["seq"]))

    def test_codex_order_rechecks_after_preflight(self):
        f = self.f
        queue = self.codex_worker()
        hold, checking = f.root / "hold", f.root / "checking"
        for case in ("draft", "read", "replaced"):
            self.editor()
            hold.touch()
            slot = f.start("old", "order", "--why", "fixture", "worker", case)
            try:
                wait_for(checking)
                if case == "draft":
                    self.editor("draft during preflight")
                elif case == "read":
                    self.call("worker", "inbox")
                else:
                    with (f.directory / "registry.lock").open("a") as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        rows = load(f.registry)
                        rows[0]["session_id"] = str(uuid.uuid4())
                        dump(f.registry, rows)
            finally:
                hold.unlink()
            f.finish(slot)
            checking.unlink()
            self.assertEqual(queue.stat().st_size, 0, case)

    def test_codex_order_badge_only(self):
        f = self.f
        queue = self.codex_worker(exclusive=True)
        for case, fields in (("draft", dict(text="human draft")), ("dialog", dict(below="Enter to confirm")),
                             ("running", dict(above="Working (5s · esc to interrupt)")),
                             ("queued", dict(below="Press up to edit queued messages"))):
            self.editor(**fields)
            self.order(case)
            self.assertEqual(f.option("worker", "mail_pending"), str(load(f.log)[-1]["seq"]))
            self.assertEqual(queue.stat().st_size, 0, case)
        self.editor()
        f.option("worker", "spawn_id", str(uuid.uuid4()))
        self.order("reused pane")
        rows = load(f.registry)
        rows[0]["cli"] = "claude"
        dump(f.registry, rows)
        self.order("stale CLI")
        self.assertEqual(queue.stat().st_size, 0)

    def test_codex_order_has_no_stale_badge_retry(self):
        f = self.f
        queue = self.codex_worker(exclusive=True)
        self.editor()
        self.order("check once")
        self.assertEqual(len(queue.read_text().splitlines()), 1)
        watcher = fixture.ROOT / "bin/formation-mail-nudge"
        state = f.home / "state/mail-nudge" / f"pane-{f.panes['worker'][1:]}.json"
        for _ in range(3):
            subprocess.run([watcher, "--idle", "1", "--stale", "1"], check=True, capture_output=True,
                           env=dict(f.env, TMUX=f.server), timeout=15)
            state.write_text(json.dumps(dict(json.loads(state.read_text()), first_seen_at=0, snapshot_since=0)))
        self.assertFalse(json.loads(state.read_text())["attempted"])
        self.assertEqual(len(queue.read_text().splitlines()), 1)

    def test_codex_order_unbound_or_active(self):
        f = self.f
        queue = self.codex_worker()
        self.editor()
        self.order("peer request", sender="new")
        self.assertEqual(queue.stat().st_size, 0)
        with self.rollout.open("a") as stream:
            stream.write('{"type":"event_msg","payload":{"type":"task_started"}}\n')
        self.order("busy without footer")
        self.assertEqual(queue.stat().st_size, 0)
        Path(f.env["CODEX_HOME"], "state_5.sqlite").rename(f.root / "offline")
        self.order("unbound")
        self.assertEqual(queue.stat().st_size, 0)

    def test_codex_turn_end_wakes_unread_order_once(self):
        f = self.f
        queue = self.codex_worker()
        self.append_rollout("task_started")
        self.editor(above="Working...")
        key = self.order("during the turn")
        self.assertEqual(queue.stat().st_size, 0)
        relay = self.start_relay()
        self.editor()
        self.append_rollout("task_complete")
        self.wait_queue(queue, 1)
        seq = next(item["seq"] for item in reversed(load(f.log))
                   if item.get("body") == f"[ORDER {key}]")
        self.assertEqual(queue.read_text().splitlines()[0],
                         f"[FORMATION-NUDGE from=old seq={seq}] read formation inbox")
        self.append_rollout("task_complete")
        self.run_turn_end()
        time.sleep(.4)
        self.assertEqual(len(queue.read_text().splitlines()), 1)
        self.stop_relay(relay)
        relay = self.start_relay()
        time.sleep(.4)
        self.assertEqual(len(queue.read_text().splitlines()), 1)
        self.assertIsNone(relay.poll())

    def test_codex_idle_heartbeats_start_no_checker(self):
        # N idle polls with no new task_complete start no turn-end and no jq.
        # The shell size compare is not a checker. One later completion starts one.
        f = self.f
        queue = self.codex_worker()
        self.append_rollout("task_started")
        self.editor(above="Working...")
        key = self.order("during the turn")
        self.assertEqual(queue.stat().st_size, 0)
        bindir = f.root / "idle-bin"
        bindir.mkdir()
        turns = f.root / "turn-end-starts"
        jq_starts = f.root / "jq-starts"
        real_py = shutil.which("python3")
        real_jq = shutil.which("jq")
        self.assertTrue(real_py and real_jq)
        (bindir / "python3").write_text(
            "#!/bin/bash\n"
            "for arg in \"$@\"; do\n"
            "  [[ \"$arg\" == turn-end || \"$arg\" == rollout-path ]] || continue\n"
            "  printf '%s\\n' \"$arg\" >>" + shlex.quote(str(turns)) + "\n"
            "  break\n"
            "done\n"
            "exec " + shlex.quote(real_py) + " \"$@\"\n")
        (bindir / "jq").write_text(
            "#!/bin/bash\nprintf '%s\\n' jq >>" + shlex.quote(str(jq_starts)) + "\n"
            "exec " + shlex.quote(real_jq) + " \"$@\"\n")
        (bindir / "python3").chmod(0o755)
        (bindir / "jq").chmod(0o755)
        path = bindir.as_posix() + os.pathsep + f.env.get("PATH", "")
        relay = self.start_relay({"PATH": path})

        def lines(log):
            return log.read_text().splitlines() if log.exists() else []

        turn_base = len(lines(turns))
        jq_base = len(lines(jq_starts))
        time.sleep(0.8)
        self.assertEqual(lines(turns)[turn_base:], [])
        self.assertEqual(len(lines(jq_starts)), jq_base)
        self.editor()
        self.append_rollout("task_complete")
        deadline = time.monotonic() + 5
        while len(lines(turns)) < turn_base + 1:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        self.assertEqual(lines(turns)[turn_base:], ["turn-end"])
        self.wait_queue(queue, 1)
        seq = next(item["seq"] for item in reversed(load(f.log))
                   if item.get("body") == f"[ORDER {key}]")
        self.assertEqual(queue.read_text().splitlines()[0],
                         f"[FORMATION-NUDGE from=old seq={seq}] read formation inbox")
        time.sleep(0.4)
        self.assertEqual(lines(turns)[turn_base:], ["turn-end"])
        self.assertEqual(len(lines(jq_starts)), jq_base)
        self.assertIsNone(relay.poll())

    def test_codex_objection_wake_is_not_blocked_by_recipient(self):
        f = self.f
        queue = self.codex_worker()
        self.editor()
        key = self.order("check")
        self.assertEqual(self.wake_state()[f"{key}\tworker"]["result"], "queued")
        worker = next(row for row in load(f.registry) if row["id"] == "worker")
        parent = dict(worker, id="old")
        proc = subprocess.run(
            ["python3", "-IB", str(fixture.ROOT / "lib/codex_gate.py"), "wake",
             str(self.codex_launcher()), "read formation inbox",
             str(f.registry), str(f.log), "1", key],
            input=json.dumps(parent), env=f.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr[-400:])
        self.assertEqual(proc.stdout.strip(), "skipped")
        self.assertEqual(self.wake_state()[f"{key}\tworker"]["result"], "queued")
        self.assertNotIn(f"{key}\told", self.wake_state())
        self.assertEqual(len(queue.read_text().splitlines()), 1)

    def test_codex_rollout_path_read_error_exits_nonzero(self):
        f = self.f
        self.codex_worker()
        db = Path(f.env["CODEX_HOME"]) / "state_5.sqlite"
        raw = db.read_bytes()
        db.write_bytes(b"nope")
        self.addCleanup(lambda: db.write_bytes(raw))
        proc = subprocess.run(
            ["python3", "-IB", str(fixture.ROOT / "lib/codex_gate.py"),
             "rollout-path", "worker", str(f.home)],
            env=f.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")

    def test_codex_broken_rollout_lookup_once_per_minute(self):
        # N heartbeats inside one 60s window start rollout-path once, not once a second.
        f = self.f
        self.codex_worker()
        self.order("during the turn")
        db = Path(f.env["CODEX_HOME"]) / "state_5.sqlite"
        raw = db.read_bytes()
        db.write_bytes(b"nope")
        self.addCleanup(lambda: db.write_bytes(raw))
        bindir = f.root / "idle-bin"
        bindir.mkdir()
        starts = f.root / "rollout-path-starts"
        real_py = shutil.which("python3")
        self.assertTrue(real_py)
        (bindir / "python3").write_text(
            "#!/bin/bash\n"
            "for arg in \"$@\"; do\n"
            "  [[ \"$arg\" == rollout-path ]] || continue\n"
            "  printf '%s\\n' rollout-path >>" + shlex.quote(str(starts)) + "\n"
            "  break\n"
            "done\n"
            "exec " + shlex.quote(real_py) + " \"$@\"\n")
        (bindir / "python3").chmod(0o755)
        path = bindir.as_posix() + os.pathsep + f.env.get("PATH", "")
        relay = self.start_relay({"PATH": path})
        text = starts.read_text() if starts.exists() else ""
        self.assertEqual(text.splitlines(), ["rollout-path"])
        time.sleep(2.5)
        self.assertEqual(starts.read_text().splitlines(), ["rollout-path"])
        self.assertIsNone(relay.poll())

    def test_codex_turn_end_skips_read_order(self):
        f = self.f
        queue = self.codex_worker()
        self.append_rollout("task_started")
        self.editor()
        self.order("already read")
        self.assertEqual(queue.stat().st_size, 0)
        self.call("worker", "inbox")
        seen = f.root / "launcher-calls"
        launcher = f.root / "count-launcher"
        real = shlex.quote(str(self.codex_launcher()))
        launcher.write_text("#!/bin/bash\necho called >>\"$HOME/launcher-calls\"\nexec " + real + ' "$@"\n')
        launcher.chmod(0o700)
        self.editor()
        self.append_rollout("task_complete")
        self.run_turn_end(launcher)
        self.run_turn_end(launcher)
        self.assertEqual(queue.stat().st_size, 0)
        self.assertFalse(seen.exists())
        self.assertEqual(self.wake_state()["ord-1\tworker"]["result"], "read")

    def test_codex_refused_wake_retries_once(self):
        f = self.f
        queue = self.codex_worker()
        self.editor()
        (f.root / "queue-failed").touch()
        self.refuse("old", "order", "--why", "fixture", "worker", "check",
                    code=4, contains="do not resend")
        self.assertEqual(len(queue.read_text().splitlines()), 1)
        self.assertEqual(self.wake_state()["ord-1\tworker"]["result"], "refused")
        self.editor()
        self.run_turn_end()
        self.assertEqual(len(queue.read_text().splitlines()), 1)
        self.append_rollout("task_complete")
        self.editor()
        self.run_turn_end()
        self.assertEqual(len(queue.read_text().splitlines()), 2)
        self.assertEqual(self.wake_state()["ord-1\tworker"]["result"], "exhausted")
        self.append_rollout("task_complete")
        self.editor()
        self.run_turn_end()
        self.assertEqual(len(queue.read_text().splitlines()), 2)

    def test_turn_end_leaves_non_codex_workers(self):
        f = self.f
        self.order("plain claude")
        launcher = f.root / "launcher"
        launcher.write_text('#!/bin/bash\ntouch "$HOME/woken"\n')
        launcher.chmod(0o700)
        proc = subprocess.run(
            ["python3", "-IB", str(fixture.ROOT / "lib/codex_gate.py"),
             "turn-end", "worker", str(f.home), str(launcher)],
            env=f.env, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr[-400:])
        self.assertFalse((f.root / "woken").exists())

    def test_read_back_and_cancel_chain(self):
        a = self.order("review only", "--free", "choose tests")
        self.status(a, "order OPEN")
        self.assertEqual(a, self.order("review only", "--free", "choose tests"))
        self.assertEqual(len(load(self.f.log)), 1)
        self.refuse("worker", "ack", a, code=2)
        for text in ("ok", "review only", " review   only "):
            self.refuse("worker", "ack", a, text, contains="own words")
        self.refuse("new", "ack", a, "not my task", code=5)
        self.refuse("worker", "resolve", a, "too early", contains="read it back first")
        for _ in range(2):
            view = self.call("worker", "inbox")
            self.assertIn("choose tests", view)
            self.assertIn(f"formation object {a}", view)
        for _ in range(2):
            self.assertIn("IN_FORCE", self.call("worker", "ack", a, "review with no edits"))
        self.refuse("worker", "ack", a, "another reading", contains="already read back")
        self.refuse("worker", "object", a, "too late")
        self.status(a, "order IN_FORCE")
        self.assertEqual(len(load(self.log)), 2)
        self.assertEqual(len(load(self.f.log)), 1)
        reply = self.call("old", "inbox")
        self.assertIn(f"{a} read", reply)
        self.assertIn("| original: review only", reply)
        self.assertIn("| read back: review with no edits", reply)
        b = self.order("edit instead", "--replaces", a)
        c = self.call("old", "cancel", b, "drop it").split()[0]
        self.status(a, f"order OVER (replaced by {b})")
        self.status(b, f"order OVER (replaced by {c})")
        history = self.call("worker", "inbox", "--history")
        self.assertIn(f"{c} order cancel OPEN", history)
        self.assertIn(f"accepted orders ended: {a}", history)
        self.assertIn(f"replaces {b}", history)
        self.assertNotIn("review only", history)
        self.assertNotIn("edit instead", history)
        self.refuse("worker", "ack", b, "too late", contains=c)
        self.refuse("worker", "ack", a, "review with no edits", contains=b)
        self.refuse("old", "cancel", c, "drop again", contains="new order")
        self.refuse("worker", "object", c, "keep going")
        self.assertIn("OVER", self.call("worker", "ack", c, "nothing started"))
        self.assertIn(f"{c} read", self.call("old", "inbox"))
        self.assertEqual(self.call("worker", "inbox").count("== ORDERS =="), 0)
        for row in load(self.f.log):
            self.assertRegex(row["body"], r"^\[ORDER ord-[0-9]+\]$")
            self.assertEqual(row["kind"], "order")

    def test_objections_and_parent_authority(self):
        a = self.order("use staging", sender="new")
        self.status(a, "request OPEN")
        for _ in range(2):
            self.call("worker", "object", a, "staging is busy")
        self.status(a, "request OBJECTED")
        self.assertEqual([(m["to"], m["body"]) for m in load(self.f.log)],
                         [("worker", f"[ORDER {a}]"), ("new", f"[ORDER {a}]")])
        self.assertNotEqual(self.f.option("new", "mail_pending"), "")
        self.refuse("worker", "object", a, "another reason", contains="already objected")
        for _ in range(2):
            self.assertIn("staging is busy", self.call("new", "inbox"))
        self.call("worker", "ack", a, "staging after all")
        self.status(a, "request IN_FORCE")
        self.refuse("sibling", "order", "--why", "test", "--replaces", a, "worker", "foreign",
                    code=5, contains="not yours")
        b = self.order("local only", "--replaces", a)
        self.status(a, f"request OVER (replaced by {b})")
        view = self.call("new", "inbox")
        self.assertNotIn("staging is busy", view)
        self.assertIn(f"{a} replaced", view)
        self.assertNotIn(f"{a} read", view)
        self.assertIn("| read back: staging after all", view)
        self.assertNotIn(f"{a} replaced", self.call("new", "inbox"))

    def test_deadlines_and_answers(self):
        a = self.order("run locally", "--answer-in", "1s")
        # Advance only this fixture's answer deadline. Production has no clock override.
        rows = load(self.log)
        rows[-1]["answer_by"] = 1
        dump(self.log, rows)
        self.status(a, "order OPEN (overdue)")
        self.assertIn(f"{a} overdue", self.call("old", "inbox", "--history"))
        self.assertIn(f"{a} overdue", self.call("old", "inbox"))
        self.assertNotIn(f"{a} overdue", self.call("old", "inbox"))
        self.call("worker", "ack", a, "late but read")
        self.status(a, "order IN_FORCE")
        self.call("worker", "resolve", a, "tests passed")
        self.status(a, "order OVER")
        view = self.call("old", "inbox")
        self.assertIn(f"{a} resolved", view)
        self.assertNotIn(f"{a} read", view)
        self.assertIn("| read back: late but read", view)
        self.assertIn("tests passed", view)
        self.assertEqual(load(self.log)[-1]["reading"], "late but read")
        self.assertEqual(len(load(self.f.log)), 1)
        early = self.order("short hold", "--until", "1h")
        self.call("worker", "ack", early, "hold for one hour")
        rows = load(self.log)
        rows[-1]["until"] = 1
        dump(self.log, rows)
        self.status(early, "order OVER (expired)")
        view = self.call("old", "inbox")
        self.assertIn(f"{early} read from=worker OVER (expired)", view)
        self.assertIn("hold for one hour", view)
        self.refuse("old", "cancel", early, "too late", contains="already over")
        b = self.order("replace expired", "--replaces", early, "--until", "2001-01-01T00:00:00Z")
        self.status(b, "order OPEN")
        self.assertIn("OVER (expired)", self.call("worker", "ack", b, "received too late"))
        self.status(b, "order OVER (expired)")
        s = self.order("run locally", "--stop", sender="new")
        self.status(s, "stop OPEN")
        self.refuse("worker", "object", s, "nearly done")
        self.call("worker", "ack", s, "stopped at build")
        self.status(s, "stop IN_FORCE")
        self.assertIsNone(load(self.log)[-1]["until"])
        self.call("worker", "resolve", s, "safe to resume")

    def test_equal_command_and_one_successor(self):
        a = self.order("run tests")
        self.call("worker", "ack", a, "will run the suite")
        self.call("worker", "resolve", a, "green")
        self.refuse("old", "order", "--why", "fixture", "worker", "run tests", contains=f"--replaces {a}")
        b = self.order("run tests", "--replaces", a)
        self.status(a, "order OVER (resolve)")
        self.refuse("old", "order", "--why", "fixture", "--replaces", a, "worker", "different",
                    contains=f"already replaced by {b}")
        self.call("worker", "ack", b, "will rerun tests")
        c = self.call("old", "cancel", b, "pause").split()[0]
        self.refuse("old", "cancel", b, "cancel again", contains=f"already replaced by {c}")
        rows = load(self.log)
        rows[-1]["answer_by"] = 1
        dump(self.log, rows)
        self.assertIn(f"{c} overdue", self.call("old", "inbox"))
        self.call("worker", "ack", c, "halfway through")
        self.refuse("old", "order", "--why", "fixture", "worker", "run tests", contains=f"--replaces {c}")
        d = self.order("run tests", "--replaces", c)
        self.status(d, "order OPEN")
        dump(self.f.registry, [r for r in load(self.f.registry) if r["id"] != "worker"])
        self.assertIn("OPEN", self.call("old", "cancel", d, "missing row"))

    def test_broadcast_and_retry_after_interruption(self):
        f = self.f
        self.refuse("old", "order", "--why", "test", "worker,absent", "fail all", code=2)
        self.assertFalse(load(self.log))
        a = self.order("first")
        b = self.order("second", target="sibling")
        self.refuse("old", "order", "--why", "test", "--replaces", a, "sibling", "wrong", code=2)
        self.refuse("old", "order", "--why", "test", "--replaces", b, "--replaces", "ord-99",
                    "worker,sibling", "bad group", code=2)
        self.assertEqual(len(load(self.log)), 2)
        # Failure after the first ledger append. A retry must heal it and reach the other id.
        args = ("order", "--why", "broadcast", "--replaces", b, "--replaces", a, "worker,sibling", "together")
        f.counter.unlink()
        f.counter.mkdir()
        self.refuse("old", *args, code=1, contains="doorbell failed")
        f.counter.rmdir()
        self.assertEqual(len(load(f.log)), 2)
        self.assertEqual(len(load(self.log)), 3)
        c = load(self.log)[-1]["request_id"]
        out = self.call("old", *args)
        self.assertIn(c, out)
        d = out.splitlines()[1].split()[0]
        self.assertNotEqual(c, d)
        self.assertEqual([r["replaces"] for r in load(self.log)[-2:]], [[a], [b]])
        self.assertEqual(self.call("old", *args), out)
        self.assertEqual(len({m["msg_id"] for m in load(f.log)}), 4)
        self.assertEqual(len(load(f.log)), 4)
        self.call("worker", "ack", c, "both of us")
        dump(f.log, load(f.log)[:-1])
        self.refuse("old", *args, contains=f"--replaces {c}")
        self.assertEqual(load(f.log)[-1]["body"], f"[ORDER {d}]")
        self.assertEqual(len(load(self.log)), 5)
        result = self.call("old", "cancel", c, d, "halt")
        self.assertEqual(len(result.splitlines()), 2)
        self.assertEqual(self.call("old", "cancel", d, c, "halt").splitlines(), result.splitlines()[::-1])
        self.assertEqual(len(load(f.log)), 6)

    def test_retry_broadcast_after_first_answer(self):
        first = self.order("start")
        args = ("order", "--why", "fixture", "worker,sibling", "start")
        self.call("worker", "ack", first, "starting now")
        self.refuse("old", *args, contains=f"--replaces {first}")
        sibling = load(self.log)[-1]
        self.assertEqual(sibling["worker_id"], "sibling")
        self.assertEqual(len(load(self.f.log)), 2)
        other = self.order("another")
        result = self.call("old", "cancel", first, sibling["request_id"], other, "finished")
        self.assertEqual(len(result.splitlines()), 2)
        self.assertEqual([row["replaces"] for row in load(self.log)[-2:]],
                         [[first, other], [sibling["request_id"]]])

    def test_reused_pane_gets_no_direct_badge(self):
        f = self.f
        f.option("worker", "identity_locked", "different")
        self.refuse("old", "order", "--why", "test", "worker", "stale pane", code=4)
        self.assertEqual(f.mux("show-options", "-pqv", "-t", f.panes["worker"],
                               "@formation_mail_pending"), "")
        self.assertEqual(len(load(f.log)), 1)
        f.option("worker", "identity_locked", "worker")
        self.assertIn("stale pane", self.call("worker", "inbox"))

    def test_inbox_failure_preserves_unread_and_replies(self):
        a = self.order("work")
        self.call("worker", "ack", a, "doing the work")
        self.call("worker", "report", "ordinary row")
        seen = self.log.parent / "seen.old"
        self.call("old", "inbox", "--count")
        self.assertIn(f"{a} read", self.call("old", "inbox", "--history"))
        self.assertFalse(seen.exists())
        seen.mkdir()
        self.refuse("old", "inbox", code=1, contains="left unread")
        seen.rmdir()
        out = self.call("old", "inbox")
        self.assertIn(f"{a} read", out)
        self.assertIn("ordinary row", out)
        self.assertNotIn(f"{a} read", self.call("old", "inbox"))
        self.call("worker", "resolve", a, "finished")
        result = self.call("old", "inbox")
        self.assertIn(f"{a} resolved", result)
        self.assertNotIn("doing the work", result)

    def test_repair_cancel_and_object_doorbells(self):
        f = self.f
        f.counter.unlink()
        f.counter.mkdir()
        self.refuse("old", "order", "--why", "test", "worker", "lost", code=1)
        a = load(self.log)[0]["request_id"]
        f.counter.rmdir()
        b = self.call("old", "cancel", a, "drop").split()[0]
        self.status(a, f"order OVER (replaced by {b})")
        key = self.order("object later")
        f.counter.unlink()
        f.counter.mkdir()
        self.refuse("worker", "object", key, "need time", code=1)
        f.counter.rmdir()
        self.call("worker", "object", key, "need time")
        self.assertEqual([r["to"] for r in load(f.log)], ["worker", "worker", "old"])
        self.assertEqual(len(load(self.log)), 4)
        self.call("old", "msg", "worker", "[ORDER ord-4]")
        self.assertEqual(self.order("keep prod", "--stop"), "ord-4")
        rows = load(f.log)
        self.assertEqual(sum(m["body"] == "[ORDER ord-4]" for m in rows), 2)
        self.assertNotIn("keep prod", f.log.read_text())
        self.assertNotIn("need time", f.log.read_text())

    def test_serialize_ack_and_cancel(self):
        for i in range(6):
            a = self.order(f"race {i}")
            ack = self.f.start("worker", "ack", a, "accepted race")
            cancel = self.f.start("old", "cancel", a, "drop it")
            b = self.f.finish(cancel).split()[0]
            wait_for(ack.with_suffix(".rc"))
            result = int(ack.with_suffix(".rc").read_text())
            self.assertIn(result, (0, 6))
            if result == 6:
                self.assertIn(b, ack.with_suffix(".err").read_text())
            self.status(a, f"order OVER (replaced by {b})")
            self.assertEqual(load(self.log)[-1]["request_id"], b)

    def test_reap_sender_recipient_and_id_reuse(self):
        f = self.f
        first = self.order("earlier")
        self.call("worker", "ack", first, "will do")
        self.call("worker", "resolve", first, "done")
        a = self.order("temporary", sender="sibling")
        self.call("worker", "ack", a, "understood")
        c = self.call("sibling", "cancel", a, "give up").split()[0]
        s = self.order("disk full", "--stop", sender="sibling")
        self.call("worker", "ack", s, "stopped safely")
        self.call("old", "reap", "sibling")
        self.status(c, "request cancel OPEN")
        self.status(s, "stop IN_FORCE")
        rows = load(f.registry)
        registered = next(r for r in rows if r["id"] == "worker")
        others = [r for r in rows if r["id"] != "worker"]
        dump(f.registry, others + [dict(registered, session_id="later")])
        self.assertIn(c, self.call("worker", "inbox"))
        peer = self.order("from peer", sender="new")
        self.call("worker", "ack", peer, "accept peer request")
        self.call("new", "inbox")
        own = self.order("from parent")
        self.shell('_request_append_unlocked() { return 1; }\ncmd_reap worker', code=1)
        self.assertIn(registered["pane_id"], f.mux("list-panes", "-a", "-F", "#{pane_id}").split())
        self.assertIn("worker", [r["id"] for r in load(f.registry)])
        self.call("old", "reap", "worker")
        self.status(peer, "request OVER (recipient gone)")
        self.status(first, "request OVER (resolve)")
        self.assertNotIn(f"{own} gone", self.call("old", "inbox"))
        self.assertIn(f"{peer} gone", self.call("new", "inbox"))
        self.assertNotIn(f"{peer} gone", self.call("new", "inbox"))
        (f.root / "worker.fifo").unlink()
        f.add_pane("worker")
        dump(f.registry, others + [dict(registered, pane_id=f.panes["worker"], session_id="fresh")])
        self.assertEqual(self.call("worker", "orders").strip(), "(empty)")
        self.assertNotIn("from parent", self.call("worker", "inbox"))
        self.status(peer, "request OVER (recipient gone)")

    def test_handoff_moves_neither_doorbell(self):
        f = self.f
        a = self.order("hold here")
        self.call("worker", "object", a, "waiting on fixture")
        b = self.order("upward request", sender="worker", target="old")
        self.call("worker", "report", "ordinary row")
        before = self.log.read_bytes()
        self.call("old", "reparent", "old", "new", "worker")
        self.assertEqual(before, self.log.read_bytes())
        self.assertEqual([(m["to"], m.get("kind")) for m in load(f.log)],
                         [("worker", "order"), ("old", "order"), ("old", "order"), ("new", None)])
        self.status(a, "request OBJECTED")
        self.status(b, "request OPEN")
        self.order("new parent", "--replaces", a, sender="new")
        self.assertIn(f"{a} replaced", self.call("old", "inbox"))

    def test_done_checks_live_force_before_writing(self):
        f = self.f
        a = self.order("check the build", "--until", "2001-01-01T00:00:00Z")
        self.call("worker", "inbox")
        self.refuse("worker", "done", "too soon", contains=a)
        self.assertFalse(load(f.events))
        self.assertEqual(len(load(f.log)), 1)
        self.call("old", "reparent", "old", "new", "worker")
        self.call("worker", "done", "old parent now only requests")
        self.assertEqual(load(f.log)[-1]["to"], "new")
        stop = self.order("halt", "--stop", sender="old")
        self.refuse("worker", "done", "stop outstanding", contains=stop)
        self.call("worker", "ack", stop, "paused safely")
        b = self.order("new duty", sender="new")
        self.call("worker", "object", b, "need a decision")
        self.call("worker", "done", "no answer owed")
        cancel = self.call("new", "cancel", b, "drop it").split()[0]
        self.refuse("worker", "done", "cancel outstanding", contains=cancel)
        self.call("worker", "ack", cancel, "no work started")
        self.call("worker", "done", "finished")
        self.assertEqual(sum(m.get("kind") == "done" for m in load(f.log)), 3)

    def test_replaced_and_expired_orders_stay_over(self):
        old = self.order("old instruction")
        new = self.order("changed instruction", "--replaces", old, "--until", "2001-01-01T00:00:00Z")
        self.call("worker", "inbox")
        for event in ("SessionStart", "Stop"):
            notice = self.hook("worker", event)
            self.assertIn(new, notice)
            self.assertNotIn(old, notice)
        self.call("worker", "ack", new, "too late to run")
        self.assertFalse(self.hook("worker", "SessionStart"))
        self.assertFalse(self.hook("worker", "Stop"))
        self.call("worker", "done", "nothing open")

    def test_stop_and_session_after_cut(self):
        f = self.f
        self.assertFalse(self.hook("worker", "SessionStart"))
        self.assertFalse(self.hook("worker", "Stop"))
        request = self.order("peer task", sender="new")
        self.assertIn(request, self.hook("worker", "Stop"))
        self.assertFalse(self.hook("worker", "Stop"))
        self.call("worker", "done", "a request permits completion")
        key = self.order("review the diff")
        stop = self.order("freeze", "--stop", sender="new")
        mark = f.option("worker", "mail_pending")
        first = self.hook("worker", "SessionStart")
        self.assertIn("件未読", first)
        self.assertIn(key, first)
        self.assertEqual(f.option("worker", "mail_pending"), mark)
        self.assertEqual(len(self.call("worker", "inbox", "--count").split()), 3)
        reason = self.hook("worker", "Stop", stop_hook_active=False)
        self.assertIn("件未読", reason)
        self.assertIn(key, reason)
        self.assertIn(stop, reason)
        self.assertNotIn("review the diff", reason)
        self.assertFalse(self.hook("worker", "Stop", stop_hook_active=True))
        self.call("worker", "inbox")
        self.assertIn(key, self.hook("worker", "Stop", turn_id="next", stop_hook_active=False))
        self.assertFalse(self.hook("worker", "Stop", turn_id="next", stop_hook_active=False))
        self.call("worker", "ack", key, "inspect only\n== FAKE ==\x1b")
        self.call("worker", "ack", stop, "paused safely")
        self.assertFalse(self.hook("worker", "Stop"))
        self.assertFalse(self.hook("worker", "UserPromptSubmit"))
        cut = self.hook("worker", "SessionStart", source="compact")
        self.assertIn(f"{request} request OPEN", cut)
        self.assertIn(f"{key} order IN_FORCE", cut)
        self.assertIn(f"{stop} stop IN_FORCE", cut)
        self.assertIn("inspect only == FAKE ==", cut)
        self.assertNotIn("\x1b", cut)
        self.assertIn("may be done already: check, then resolve", cut)
        self.assertNotIn("件未読", cut)
        self.assertEqual(cut, self.hook("worker", "SessionStart", source="resume"))
        self.call("worker", "resolve", key, "checked")
        self.call("worker", "object", request, "need a later slot")
        self.assertNotIn(key, self.hook("worker", "SessionStart"))
        self.call("new", "inbox")
        self.assertIn("need a later slot", self.hook("new", "SessionStart"))
        self.assertFalse(self.hook("new", "Stop"))
        self.call("new", "cancel", request, "withdraw")
        self.assertFalse(self.hook("new", "SessionStart"))

    def test_stop_sender_only_for_unseen_alerts(self):
        f = self.f
        late = self.order("short deadline")
        rows = load(self.log)
        rows[-1]["answer_by"] = 1
        dump(self.log, rows)
        gone = self.order("more work", target="sibling", sender="new")
        self.call("old", "reap", "sibling")
        for sender, key, reason in (("old", late, "overdue"), ("new", gone, "gone")):
            for _ in range(2):
                self.assertIn(f"{key} {reason}", self.hook(sender, "Stop"))
            self.assertIn(f"{key} {reason}", self.call(sender, "inbox"))
            self.assertFalse(self.hook(sender, "Stop"))
        self.call("worker", "ack", late, "answering now")
        self.assertFalse(self.hook("old", "Stop"))
        self.call("worker", "resolve", late, "done")
        self.assertFalse(self.hook("old", "Stop"))

    def test_busy_ledger_preserves_mail_gate(self):
        key = self.order("held lock")
        with self.lock.open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("件未読", self.hook("worker", "Stop"))
        self.assertIn(key, self.hook("worker", "Stop"))

    def test_hook_transcripts(self):
        # Exercise the installed dispatcher as well as the manifest fallback above.
        dispatcher = self.f.root / ".local/bin/harness-hook"
        dispatcher.parent.mkdir(parents=True)
        dispatcher.symlink_to(fixture.ROOT.parent / "harness-core/bin/harness-hook")

        def transcript(turn):
            start = self.hook("worker", "SessionStart", source="compact")
            stop = self.hook("worker", "Stop", turn_id=turn, stop_hook_active=False)
            retry = self.hook("worker", "Stop", turn_id=turn, stop_hook_active=True) if stop else ""
            self.assertFalse(retry)
            return start, stop

        def cost(name, result, baseline=("", "")):
            for event, text, before in zip(("SessionStart", "Stop"), result, baseline):
                tokens = (len(text) - len(before) + 3) // 4
                responses = int(event == "Stop" and bool(text) and not before)
                print(f"cost: {name} {event} +{tokens} estimated tokens, +{responses} responses")
                self.assertLessEqual(tokens, 250)
                self.assertLessEqual(responses, 1)

        self.call("old", "msg", "worker", "Review the diff")
        mail = transcript("mail")
        self.call("worker", "inbox")
        key = self.order("Review the diff")
        fresh = transcript("fresh")
        self.assertTrue(all(key in text for text in fresh))
        cost("unread", fresh, mail)
        self.call("worker", "inbox")
        forgotten = transcript("forgotten")
        self.assertTrue(all(key in text for text in forgotten))
        cost("already read", forgotten)
        self.call("worker", "ack", key, "I will review without edits")
        accepted = transcript("accepted")
        self.assertIn("I will review without edits", accepted[0])
        self.assertFalse(accepted[1])
        cost("accepted", accepted)

        # A cut with more than ten long orders still shows the stop and the total.
        original = load(self.log)[0]
        rows = [dict(original, request_id=f"ord-{n}", question="x" * 1000) for n in range(1, 61)]
        rows[-1].update(kind="stop", stop=True)
        dump(self.log, rows)
        start, stop = transcript("many")
        self.assertIn("(60)", start)
        self.assertEqual(sum(line.startswith("ord-") for line in start.splitlines()), 10)
        self.assertIn("ord-60 stop OPEN", start)
        self.assertIn("OPEN stop ord-60", stop)
        self.assertIn("OPEN order ord-1", stop)
        cost("60 open", (start, stop))
        for row in rows:
            row.update(state="IN_FORCE", event="ack", reading="y" * 1000)
        dump(self.log, rows)
        start, stop = transcript("long-readings")
        self.assertEqual(start.count("| read back: "), 10)
        self.assertFalse(stop)
        cost("60 accepted", (start, stop))

    def test_compaction_and_ask_isolation(self):
        a = self.order("ledger test")
        self.shell(f"request_transition {a} ack old test", code=2)
        self.call("worker", "ack", a, "keep the test local")
        self.call("worker", "resolve", a, "finished")
        self.order("new scope", "--replaces", a)
        previous = self.call("worker", "orders", "--all")
        self.shell('request_create worker old "may I?"')
        ask = self.f.events.read_bytes()
        for row in load(self.log):
            self.assertFalse({"was", "binding", "overdue", "next", "by_other"} & row.keys())
        self.assertEqual(len(self.shell("request_unresolved worker old").splitlines()), 1)
        before = self.log.read_bytes()
        with self.lock.open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.shell("_order_store request_compact", code=1)
            self.assertEqual(self.log.read_bytes(), before)
        self.shell("_order_store request_compact")
        self.assertEqual(len(load(self.log)), 2)
        self.assertEqual(self.call("worker", "orders", "--all"), previous)
        self.assertEqual(self.f.events.read_bytes(), ask)
        with self.log.open("ab") as out:
            out.write(b'{"request_id":"ord-3"')
        self.assertEqual(self.order("after torn row"), "ord-3")
        self.status("ord-3", "order OPEN")

    def test_inheritance_and_local_registration(self):
        f = self.f
        self.refuse("old", "order", "--why", "test", "remote", "remote order",
                    code=2, contains="remote orders")
        self.refuse("old", "order", "--why", "test", "missing", "no registration", code=2)
        f.add_pane("unregistered")
        self.refuse("unregistered", "order", "--why", "test", "worker", "test", code=8)
        f.outside("--operator", "order", "--why", "test", "worker", "test", code=8)
        rows = load(f.registry)
        dump(f.registry, [dict(r, cli="qwen") if r["id"] == "worker" else r for r in rows])
        self.refuse("old", "order", "--why", "test", "worker", "test", code=2, contains="Qwen")
        dump(f.registry, rows)
        a = self.order("active duty")
        self.call("worker", "ack", a, "still active")
        f.mux("kill-pane", "-t", f.panes["worker"])
        dump(f.registry, [r for r in rows if r["id"] != "worker"])
        self.shell("registry_add_unique worker %900 fixture brief sid qwen", code=2)
        self.refuse("old", "remote-register", "worker", "--host", "fixture", "--pane", "%900",
                    "--cli", "claude", code=2, contains="open orders")
        self.assertNotIn("worker", [r["id"] for r in load(f.registry)])

    def test_remote_recipient(self):
        f = self.f
        sid = "12345678-1234-1234-1234-123456789abc"
        rows = load(f.remote)
        dump(f.remote, [dict(r, session_id=sid) for r in rows])
        self.refuse("old", "order", "--why", "test", "remote", "inspect", code=2, contains="remote orders")
        (f.home / f"formation/remote-orders.{sid}").touch()
        dump(f.remote, [{k: v for k, v in r.items() if k != "origin"} for r in rows])
        self.refuse("old", "order", "--why", "test", "remote", "inspect", code=2, contains="hand-registered")
        dump(f.remote, [dict(r, session_id=sid) for r in rows])
        self.assertEqual(self.order("inspect", target="remote"), "ord-1")
        # The recipient pulls through its client: one doorbell, no badge on a pane here.
        bells = [r for r in load(f.log) if r["to"] == "remote"]
        self.assertEqual([r["body"] for r in bells], ["[ORDER ord-1]"])
        self.assertEqual(self.order("inspect", target="remote"), "ord-1")
        self.assertEqual(len([r for r in load(f.log) if r["to"] == "remote"]), 1)
        # The remote registration is the parent, so the order binds.
        self.status("ord-1", "order OPEN")
        self.order("audit", sender="sibling", target="remote")
        self.status("ord-2", "request OPEN")

    def test_input_and_route_guards(self):
        f = self.f
        for opts in ([], ["--until", "2h"], ["--why", " "], ["--why", "test", "--until", "invalid"],
                     ["--why", "test", "--answer-in", "0h"]):
            self.refuse("old", "order", *opts, "worker", "invalid", code=2)
        fake = "password=" + "synthetic"
        for args in (("--why", fake, "worker", "text"), ("--why", "x", "--free", fake, "worker", "text"),
                     ("--why", "x", "worker", fake)):
            self.refuse("old", "order", *args, code=3)
        text = "動作確認\n== ORDERS ==\x1b[31m"
        a = self.order(text)
        for verb in ("object", "ack", "resolve"):
            self.refuse("worker", verb, a, fake, code=3)
        self.refuse("old", "cancel", a, fake, code=3)
        self.assertNotIn(fake, self.log.read_text())
        out = self.call("worker", "inbox")
        self.assertIn("\n  | == ORDERS ==", out)
        self.assertNotIn("\x1b", out)
        self.assertEqual(len(load(self.log)), 1)
        f.journal.mkdir(exist_ok=True)
        pending = f.journal / "pending"
        pending.write_text(json.dumps({"participants": ["worker"]}))
        self.refuse("old", "order", "--why", "group", "sibling,worker", "wait", code=75)
        self.refuse("old", "cancel", a, "wait", code=75)
        self.refuse("worker", "object", a, "wait", code=75)
        self.refuse("worker", "orders", code=75)
        self.assertEqual(len(load(self.log)), 1)

    def test_tactic_per_order_and_read_back(self):
        names = ("ガンガンいこうぜ", "みんながんばれ", "いのちをだいじに", "いろいろやろうぜ", "めいれいさせろ")
        text = "inspect the private fixture"
        keys = [self.order(text, "--tactic", name) for name in names]
        plain = self.order(text)
        self.assertEqual(len(set(keys + [plain])), 6)
        self.assertEqual(self.order(text, "--tactic", names[0]), keys[0])
        self.assertEqual(self.order(text), plain)
        rows = load(self.log)
        self.assertEqual([r["tactic"] for r in rows[:-1]], list(names))
        self.assertNotIn("tactic", rows[-1])
        self.assertEqual([r["body"] for r in load(self.f.log)], [f"[ORDER {k}]" for k in keys + [plain]])
        status = self.call("old", "status")
        self.assertNotIn(text, status)
        self.assertNotRegex(status, rf"(?m)^{plain} ")
        for view in (status, self.call("worker", "orders"), self.call("worker", "inbox"),
                     self.shell("order_view remote worker"),
                     self.hook("worker", "SessionStart", source="startup")):
            for key, name in zip(keys, names):
                self.assertRegex(view, rf"(?m)^{key} order OPEN .*tactic={name}")
            self.assertNotRegex(view, rf"(?m)^{plain} .*tactic=")

        key, name = keys[0], names[0]
        reading = "I will check the sample"
        for _ in range(2):
            self.assertEqual(self.call("worker", "ack", key, reading), f"{key} old IN_FORCE tactic={name}\n")
        self.assertEqual(load(self.log)[-1]["reading"], reading)
        self.assertEqual(load(self.log)[-1]["tactic"], name)
        self.assertIn(f"{key} order IN_FORCE from=old to=worker tactic={name}", self.call("old", "status"))
        reply = self.call("old", "inbox")
        self.assertIn(f"{key} read from=worker IN_FORCE tactic={name}", reply)
        self.assertIn(f"| read back: {reading}", reply)
        for source in ("compact", "resume"):
            view = self.hook("worker", "SessionStart", source=source)
            self.assertIn(f"{key} order IN_FORCE tactic={name}  | read back: {reading}", view)
            self.assertIn(f"{keys[1]} order OPEN tactic={names[1]}", view)
        self.call("worker", "resolve", key, "checked")
        self.assertNotIn(name, self.call("old", "status"))
        self.assertIn(name, self.call("old", "orders", "--all"))
        self.assertEqual(self.call("worker", "ack", plain, reading), f"{plain} old IN_FORCE\n")
        self.assertNotIn("tactic", load(self.log)[-1])

    def test_invalid_tactic_writes_nothing(self):
        home = self.f.root / "unused"
        for values in ([], [""], ["unknown"], ["みんながんばれ "], ["ガンガンいこうぜ\n"],
                       ["いろいろやろうぜ", "--tactic", "めいれいさせろ"]):
            args = ["order", "--why", "test", "--tactic", *values]
            if values:
                args.extend(["worker", "test"])
            result = subprocess.run([fixture.CLI, *args], env=dict(self.f.env, FORMATION_HOME=str(home)),
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("--tactic", result.stderr)
            self.assertFalse(home.exists())

    def test_tactic_does_not_change_decisions(self):
        key = self.order("review the sample")
        self.call("worker", "inbox")
        original = load(self.log)[0]
        self.shell('request_create worker old "may I proceed?"')
        ask = self.f.events.read_bytes()
        workers = load(self.f.registry)
        sid = str(uuid.uuid4())
        workers[0].update(cli="codex", session_id=sid)
        dump(self.f.registry, workers)
        (self.f.directory / f"codex-gate-{sid}").touch()
        for fields in ({}, {"tactic": "ガンガンいこうぜ"}, {"tactic": "めいれいさせろ"}, {"tactic": "unknown\nextra"}):
            dump(self.log, [dict(original, **fields)])
            status = self.call("old", "status")
            self.assertIn("[APPROVAL] Briefing held", status)
            self.assertIn("WAITING_PARENT worker=worker", status)
            self.assertNotIn("unknown\nextra", status)
            self.assertEqual(self.shell("order_view Stop worker"), f"block Run formation inbox. OPEN order {key}\n")
            self.refuse("worker", "done", "too soon", contains=key)
            self.refuse("new", "ack", key, "wrong actor", code=5, contains="not addressed to you")
            self.refuse("worker", "ack", key, "ok", contains="own words")
            self.refuse("worker", "resolve", key, "too soon", contains="read it back first")
            self.assertEqual(self.f.events.read_bytes(), ask)
            self.assertEqual(len(load(self.log)), 1)
            self.assertEqual(len(load(self.f.log)), 1)
            dump(self.log, [dict(original, parent_id="new", **fields)])
            self.assertEqual(self.shell("order_view Stop worker"), f"mail Run formation inbox. OPEN request {key}\n")
            self.assertEqual(self.shell("order_view done worker"), "")

    def test_distinct_fields_and_expired_unread_replacement(self):
        a = self.order("same")
        b = self.order("same", "--stop")
        c = self.order("same", "--free", "pick one")
        d = self.order("same", why="different")
        e = self.order("same", "--until", "1440m")
        self.assertEqual(len({a, b, c, d, e}), 5)
        self.assertEqual(e, self.order("same", "--until", "1440m", "--answer-in", "10m"))
        self.call("worker", "ack", a, "will do it")
        replacement = self.order("changed", "--replaces", a, "--until", "2001-01-01T00:00:00Z")
        self.assertIn(f"{replacement} order OPEN", self.call("worker", "inbox"))
        self.assertIn("OVER (expired)", self.call("worker", "ack", replacement, "saw it late"))

    def test_synthetic_transcripts(self):
        # Same delivery and next inbox on each side. Count an unbundled ack as one response.
        def transcript(sender, text, reading, options=None):
            calls = []

            def run(actor, *args):
                slot = self.f.start(actor, *args)
                result = self.f.finish(slot)
                diagnostics = slot.with_suffix(".err").read_text()
                calls.append(shlex.join(("formation", *args)) + "\n" + result + diagnostics)
                return result

            if options is None:
                run(sender, "msg", "worker", text)
            else:
                key = run(sender, "order", *options, "worker", text).split()[0]
            self.assertIn(text, run("worker", "inbox"))
            if options is not None:
                run("worker", "ack", key, reading)
                self.assertIn(reading, run(sender, "inbox"))
            else:
                run(sender, "inbox")
            return sum(map(len, calls)), len(calls)

        for name, sender, text, reading, options in (
            ("order", "old", "Review the diff", "I will review without edits",
             ("--why", "check scope", "--free", "choose the tests")),
            ("request", "new", "Check the build", "I will check the local build",
             ("--why", "confirm the fix")),
            ("stop", "old", "Pause the job", "Paused after the first batch",
             ("--stop", "--why", "disk full")),
        ):
            base, normal = transcript(sender, text, reading)
            size, calls = transcript(sender, text, reading, options)
            tokens = (size - base + 3) // 4
            print(f"cost: {name} {base}->{size} chars, +{tokens} estimated tokens, +{calls-normal} responses")
            self.assertLessEqual(tokens, 250)
            self.assertEqual(calls - normal, 1)

    def test_view_cost(self):
        self.log.parent.mkdir()
        self.lock.touch()
        dump(self.log, (dict(request_id=f"ord-{i}", event="order", state="OPEN", closed=False,
                             worker_id="worker", parent_id="old", question="x" * 900,
                             next_state="IN_FORCE", created_at=fixture.STAMP, updated_at=fixture.STAMP,
                             kind="order", stop=False, why="scope", free="", until_arg="",
                             replaces=[f"ord-{i-1}"] if i % 2 == 0 else [], until=None,
                             answer_by=9_999_999_999) for i in range(1, 4619)))
        elapsed = []
        for _ in range(3):
            start = time.monotonic()
            self.assertEqual(self.shell("order_view orders new").strip(), "(empty)")
            elapsed.append(time.monotonic() - start)
        print(f"view: 4618 orders, {self.log.stat().st_size} bytes, median {statistics.median(elapsed):.3f} s")


class RemoteLeadTest(unittest.TestCase):
    """#917. The remote parent's claim is on this host, outside the local registry."""

    spawn = "12345678-1234-1234-1234-123456789abc"
    issue = ("order", "--why", "check", "worker", "inspect inputs")

    def setUp(self):
        f = self.f = fixture.Handoff()
        self.addCleanup(f.doCleanups)
        with patch.object(fixture, "DRIVER", r"""
            if [[ "$1" == old ]]; then
              export FORMATION_REMOTE_DIR="$HOME/.formation-remote" FORMATION_WAIT_INTERVAL=1
              FORMATION_BIN=lead
              lead() { FORMATION_PARENT=upstream "$HOME/bin/formation" "$@"; }
            fi
        """ + fixture.DRIVER):
            f.setUp()
        # Keep the remote inbox quiet while the real wait polls local children.
        (f.root / "bin").mkdir()
        shutil.copy(fixture.CLI, f.root / "bin/formation")
        (f.root / "lib").symlink_to(fixture.ROOT / "lib")
        probe = f.root / "bin/formation-remote.sh"
        probe.write_text('#!/bin/bash\n[[ "$*" == "inbox --follow" ]] || exit 2\nexec sleep 60\n')
        probe.chmod(0o700)
        dump(f.log, [])
        dump(f.events, [])
        f.option("old", "spawn_id", self.spawn)
        remote = f.root / ".formation-remote"
        self.claim = remote / "w/old"
        self.record = remote / "s" / self.spawn / "pane"
        self.claim.parent.mkdir(parents=True)
        self.record.parent.mkdir(parents=True)
        self.claim.write_text(self.spawn + "\n")
        self.record.write_text(f.mux("display-message", "-pt", f.panes["old"], "#{pid} #{pane_id}") + "\n")
        self.assertIn("context=pane", self.lead("whoami"))

    def lead(self, *args, code=0):
        return self.f.call("old", *args, code=code)

    def refused(self):
        self.lead(*self.issue, code=8)
        self.assertFalse((self.f.home / "orders/events.jsonl").exists())
        self.assertFalse(load(self.f.log))

    def test_local_child_replies(self):
        self.assertIn("ord-1 worker OPEN", self.lead(*self.issue))
        self.assertIn("ord-1 order OPEN from=old", self.f.call("worker", "inbox"))
        for verb, text, reason in (("ack", "checking fixtures", "read"), ("resolve", "all valid", "resolved")):
            self.f.call("worker", verb, "ord-1", text)
            self.assertIn(f"ord-1 {reason}", self.lead("wait", "--silent-after", "2s"))
            self.assertIn(text, self.lead("inbox", "--history"))
            self.assertIn(text, self.lead("inbox"))
            self.assertNotIn(text, self.lead("inbox"))
        self.assertNotIn("old", [row["id"] for row in load(self.f.registry)])

    def test_lock_without_record(self):
        self.claim.unlink()
        self.record.unlink()
        self.refused()

    def test_other_pane(self):
        self.record.write_text(self.f.mux("display-message", "-pt", self.f.panes["new"], "#{pid} #{pane_id}"))
        self.refused()

    def test_after_remote_close(self):
        # Host 2 cleanup sees a stopped server. The old lock and spawn tag survive here.
        stale = self.record.read_bytes()
        subprocess.run([fixture.ROOT / "bin/formation-remote-pane.sh", "/usr/bin/false",
                        "close", "old", self.spawn], env=self.f.env, capture_output=True,
                       timeout=10, check=True)
        self.assertFalse(self.claim.exists() or self.record.exists())
        self.record.parent.mkdir()
        self.record.write_bytes(stale)
        self.refused()

    def test_replace_cancel_and_view(self):
        self.f.call("sibling", *self.issue)
        self.assertIn("ord-1 request OPEN", self.lead("orders", "--all"))
        self.assertIn("ord-2 worker OPEN", self.lead("order", "--why", "review", "--replaces",
                                                    "ord-1", "worker", "inspect outputs"))
        self.assertIn("ord-2 order OPEN", self.lead("orders"))
        self.f.call("worker", "object", "ord-2", "missing data")
        self.assertIn("wait: mail", self.lead("wait", "--silent-after", "2s"))
        self.assertIn("objection: missing data", self.lead("inbox"))
        self.assertIn("ord-3 worker OPEN", self.lead("cancel", "ord-2", "postpone"))
        self.assertIn("ord-3 order cancel OPEN", self.f.call("worker", "inbox"))
        self.assertIn("ord-2 order OVER (replaced by ord-3)", self.lead("orders", "--all"))
        self.f.call("worker", "ack", "ord-3", "nothing started")
        self.assertIn("ord-3 read", self.lead("wait", "--silent-after", "2s"))
        self.assertIn("nothing started", self.lead("inbox"))

    def test_stale_spawn(self):
        for marker in ("expired", "exited"):
            path = self.record.with_name(marker)
            path.touch()
            self.refused()
            path.unlink()
        self.record.write_text(f"1 {self.f.panes['old']}\n")
        self.refused()

    def test_pane_boundaries(self):
        for action in ("ack", "object", "resolve"):
            self.lead(action, "ord-1", "answer", code=8)
        self.lead("order", "--why", "check", "remote", "inspect", code=2)
        self.lead(*self.issue)
        self.f.call("worker", "ack", "ord-1", "checking fixtures")
        self.claim.rename(self.claim.with_name("another"))
        for args in (self.issue, ("cancel", "ord-1", "gone"), ("orders",), ("orders", "--all")):
            self.lead(*args, code=8)
        self.assertNotIn("checking fixtures", self.lead("inbox"))
        self.assertFalse((self.f.home / "orders/seen.old").exists())

    def test_cancel_requires_local_recipient(self):
        self.lead("order", "--stop", "--why", "pause", "worker", "stop here")
        dump(self.f.registry, [r for r in load(self.f.registry) if r["id"] != "worker"])
        self.lead("cancel", "ord-1", "gone", code=2)
        self.assertEqual(len(load(self.f.log)), 1)


class SubagentTest(unittest.TestCase):
    def test_claude_pretooluse(self):
        manifest = json.loads((fixture.ROOT / "hooks/hooks.json").read_text())
        command = next(hook["command"] for entry in manifest["hooks"]["PreToolUse"]
                       for hook in entry["hooks"] if "order_subagent.py" in hook["command"])
        env = dict(PATH=os.environ["PATH"], HOME="/nonexistent", CLAUDE_PLUGIN_ROOT=str(fixture.ROOT))

        def check(shell, agent="child"):
            payload = dict(tool_name="Bash", tool_input={"command": shell}, agent_id=agent)
            result = subprocess.run(["/bin/bash", "-c", command], env=env, input=json.dumps(payload),
                                    text=True, capture_output=True, timeout=5, check=True)
            if result.stdout:
                return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]

        for verb in ("order --why test lead task", "cancel ord-1 reason", "object ord-1 wait",
                     "ack ord-1 reading", "resolve ord-1 result", "orders --all", "reap worker", "inbox"):
            self.assertEqual(check(f"cd . && /local/bin/formation {verb}"), "deny")
            self.assertIsNone(check(f"formation {verb}", None))
        self.assertEqual(check("bash -c 'formation --operator ack ord-1 reading'"), "deny")
        self.assertEqual(check('echo "$(formation orders)"'), "deny")
        self.assertEqual(check('formation ack "$id" reading'), "deny")
        self.assertEqual(check('formation msg worker note;formation "order" --why why w task'), "deny")
        self.assertEqual(check("echo a#b; formation order --why w worker task"), "deny")
        self.assertEqual(check("echo a#b 'x;formation order --why w worker task"), "deny")
        self.assertEqual(check("echo 'x;formation&&formation order --why w worker task"), "deny")
        # A real comment that names the command is denied too: the hook does not parse comments.
        self.assertEqual(check("echo hi # formation order"), "deny")
        self.assertIsNone(check("formation ack req-other"))
        self.assertIsNone(check("formation msg worker information"))
        self.assertIsNone(check('formation msg worker "formation order --why test lead task"'))
        self.assertIsNone(check("git status"))
        for verb in ("ack ord-1 reading", "object ord-1 wait", "resolve ord-1 result"):
            self.assertEqual(check(f"/host2/bin/formation-remote.sh {verb}"), "deny")
            self.assertIsNone(check(f"formation-remote.sh {verb}", None))
        self.assertIsNone(check("/host2/bin/formation-remote.sh report status"))


if __name__ == "__main__":
    unittest.main()
