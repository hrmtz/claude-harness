"""#891. Synthetic prompts and a private tmux server only."""
import fcntl
import json
import os
from pathlib import Path
import re
import string
import subprocess
import sys
import tempfile
import time
import unittest

PLUGIN = Path(__file__).resolve().parents[1]
RECORDER = PLUGIN / "lib/typing_record.py"
ADVISOR = PLUGIN / "hooks/mailbox_unread_advisor.sh"
sys.path.insert(0, str(RECORDER.parent))
import typing_record as record
from typing_label import GRACE_NS, label


def human(text="synthetic", prompt="two"):
    return dict(type="user", origin={"kind": "human"}, sessionId="session", promptId=prompt,
                promptSource="typed", message={"role": "user", "content": text})


def witness(row, when):
    return dict(time=when, server="42:123", pane="%7", kind="witness", hooks=True, sync=False,
                pipe=False, argv=False, session=row["sessionId"], prompt_id=row["promptId"],
                digest=record.digest(row["message"]["content"]))


NUDGE = "[FORMATION-NUDGE from=parent-a seq=0] read formation inbox"
SECOND = 1_000_000_000


class Labels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "typing.jsonl"
        self.previous = human("earlier", "one")
        self.current = human("短い入力")
        self.before = witness(self.previous, SECOND)
        self.now = witness(self.current, 9 * SECOND)
        self.after = witness(human("later", "three"), 13 * SECOND)
        self.program = dict(time=3 * SECOND, server="42:123", pane="%7", kind="send-keys", flags="t")

    def write(self, *rows):
        with self.path.open("wb") as stream:
            self.path.chmod(0o600)
            for row in rows:
                stream.write(json.dumps(dict(row, offset=stream.tell())).encode() + b"\n")

    def check(self, expected, row=None, previous=None, cli="claude"):
        self.assertEqual(label(cli, row or self.current, previous or self.previous, self.path), expected)

    def test_whole_formation_inputs_only(self):
        seeds = re.findall(r'^  seed="(Formation bootstrap\..*?)"(?=\n)', (PLUGIN / "bin/formation").read_text(),
                           re.MULTILINE | re.DOTALL)
        self.assertEqual(len(seeds), 2)
        messages = [NUDGE,
                    "[FORMATION-NUDGE from=fm-1 seq=22] [mailbox seq=22 from=fm-1] pull with formation inbox (receipt unconfirmed)",
                    "[FORMATION-NUDGE from=lead seq=23] ASK reply ready for request=req-abc; pull with formation inbox (receipt unconfirmed)"]
        for seed in seeds:
            messages.append(string.Template(seed.replace(r'\"', '"')).substitute(
                name="worker", id="worker", parent_id="lead", briefing="/tmp/brief file.md",
                host="host2", copy="/tmp/copy.md", remote_client="/opt/tool@2+dev/formation-remote.sh"))
        for text in messages:
            with self.subTest(marker=text[:18]):
                self.check("agent", human(text))
                self.check("agent", dict(type="attachment", attachment=dict(type="queued_command", prompt=text)))
                for mixed in ("draft " + text, text + " more", text + "\n" + text):
                    row = human(mixed)
                    self.write(self.before, witness(row, self.now["time"]), self.after)
                    self.check("unknown", row)

    def test_paste_send_and_late_writer(self):
        for fact in (self.program, dict(self.program, kind="paste-buffer", flags="dp"),
                     dict(self.program, time=self.now["time"] + GRACE_NS)):
            with self.subTest(fact=fact):
                self.write(*sorted([self.before, fact, self.now, self.after], key=lambda x: x["time"]))
                self.check("unknown")
        self.write(self.before, self.now, dict(self.program, time=self.now["time"] + GRACE_NS + 1))
        self.check("typed")

    def test_mouse_copy_mode_and_other_panes_or_servers(self):
        for fact in (dict(self.program, flags="M"), dict(self.program, flags="Xt"),
                     dict(self.program, pane="%6"), dict(self.program, server="43:123"),
                     dict(self.program, server="42:999")):
            self.write(self.before, fact, self.now, self.after)
            self.check("typed")

    def test_first_argument_slash_suggestion_paste(self):
        for text in ("/goal finish", " /help", '<pasted_content id="11">synthetic</pasted_content>',
                     "owner\n<pasted_content>\nsynthetic\n</pasted_content>"):
            row = human(text)
            self.write(self.before, witness(row, self.now["time"]), self.after)
            self.check("unknown", row)
        self.write(self.before, self.now, self.after)
        self.check("unknown", dict(self.current, promptSource="suggestion_accepted"))
        self.check("typed")  # untagged short paste is indistinguishable
        self.assertEqual(label("claude", self.current, None, self.path), "unknown")

    def test_busy_phone_unverified_clients_and_old_sessions(self):
        self.write(self.before, self.now, self.after)
        queued = dict(type="attachment", attachment=dict(type="queued_command", prompt="短い入力"))
        self.check("unknown", queued)
        self.check("unknown", dict(self.current, promptSource="queued"))
        self.check("unknown", previous=queued)
        for cli in ("kimi", "grok", "agy", "codex", "qwen"):
            self.check("unknown", cli=cli)
        for key in ("promptId", "sessionId", "origin", "promptSource"):
            self.check("unknown", {k: v for k, v in self.current.items() if k != key})
        self.write(self.before, self.after)
        self.check("unknown")

    def test_clean_witnesses_and_consecutive_matching_inputs(self):
        for change in (dict(argv=True), dict(pipe=True), dict(sync=True), dict(hooks=False),
                       dict(argv=None), dict(session="other"), dict(pane="%8"), dict(server="43:123"),
                       dict(prompt_id="other"), dict(digest=record.digest("different"))):
            self.write(dict(self.before, **change), self.now, self.after)
            self.check("unknown")
            self.write(self.before, dict(self.now, **change), self.after)
            self.check("unknown")
        self.write(self.before, self.now, self.after)
        self.check("unknown", human("same promptId, different input"))
        self.check("unknown", dict(self.current, origin={"kind": "peer"}))
        self.check("unknown", dict(self.current, isMeta=True))
        self.check("unknown", previous=dict(self.previous, origin={"kind": "task-notification"}))
        for extra in (dict(self.now, time=4 * SECOND), dict(self.before, time=4 * SECOND),
                      witness(human("gap", "gap"), 4 * SECOND)):
            self.write(self.before, extra, self.now, self.after)
            self.check("unknown")

    def test_missing_trimmed_and_half_shipped(self):
        self.check("unknown")
        self.write(self.now, self.after)
        self.check("unknown")
        self.write(self.before, self.now)
        self.check("unknown")
        self.write(self.before, self.now, dict(self.after, time=self.now["time"] + GRACE_NS))
        self.check("unknown")
        self.write(self.before, self.program, self.now, self.after)
        lines = self.path.read_bytes().splitlines(keepends=True)
        self.path.write_bytes(lines[0] + b"".join(lines[2:]))
        self.check("unknown")
        self.write(dict(self.program, time=1), self.before, self.now, self.after)
        self.check("typed")
        original = self.path.read_bytes()
        for partial in (original.split(b"\n", 1)[1], original[:-1], original + b"{", original + b"{}\n"):
            self.path.write_bytes(partial)
            self.check("unknown")
        self.write(self.before, self.now, {k: v for k, v in self.after.items() if k != "hooks"})
        self.check("unknown")


class TmuxRecord(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="fm891-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.socket = self.root / "private"
        self.env = dict(HOME=str(self.root), PATH=f"{self.root}:{os.environ['PATH']}", SHELL="/bin/bash",
                        FORMATION_HOME=str(self.root / "state dir"), XDG_RUNTIME_DIR=str(self.root))
        self.pane = self.mux("-f", "/dev/null", "new-session", "-dP", "-s", "fixture", "-F", "#{pane_id}", "exec cat")
        self.addCleanup(self.mux, "kill-server")
        self.assertEqual(self.mux("display-message", "-p", "#{socket_path}"), str(self.socket))

        self.pid = self.mux("display-message", "-p", "#{pid}")
        self.env["TMUX"] = f"{self.socket},{self.pid},0"
        self.path = Path(self.env["FORMATION_HOME"]) / "typing.jsonl"
        (self.root / "formation").write_text("#!/bin/sh\nprintf '0 0 -\\n'\n")
        (self.root / "formation").chmod(0o700)

    def mux(self, *args):
        return subprocess.check_output(["tmux", "-S", self.socket, *args],
                                       text=True, env=self.env, timeout=4).strip()

    def configure(self, action="install"):
        subprocess.run([sys.executable, "-IB", RECORDER, action], check=True,
                       env=self.env, timeout=4)

    def facts(self, count):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            lines = self.path.read_bytes().splitlines()
            if len(lines) >= count:
                return [json.loads(line) for line in lines]
            time.sleep(.02)
        self.fail(f"expected {count} records, found {len(lines)}")

    def test_private_hooks(self):
        other = self.mux("split-window", "-dP", "-F", "#{pane_id}", "exec cat")
        self.mux("set-hook", "-g", "after-send-keys[3]", "display-message retained")
        self.configure()
        self.configure()
        self.mux("send-keys", "-t", other, "-l", "synthetic")
        self.mux("copy-mode", "-t", other)
        self.mux("send-keys", "-t", other, "-X", "cancel")
        self.mux("set-buffer", "-b", "fixture", "synthetic")
        self.mux("paste-buffer", "-t", other, "-b", "fixture", "-p", "-d")
        rows = self.facts(3)
        self.assertEqual({row["pane"] for row in rows}, {other})
        self.assertCountEqual([row["kind"] for row in rows], ["send-keys", "send-keys", "paste-buffer"])
        self.assertTrue(any("X" in row["flags"] for row in rows))
        self.assertNotIn("synthetic", self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.configure("remove")
        self.assertEqual(self.mux("show-options", "-gHv", "after-send-keys[3]"), "display-message retained")

    def start_cli(self, *args, wrong_pane=False):
        # Keep real ancestry and argv. Give only this fixture's parent the CLI's name.
        (self.root / "ps").write_text("""#!/bin/bash
/bin/ps "$@" | awk -v cli="$FIXTURE_CLAUDE_PID" '$1 == cli {$3="claude"} {print}'
""")
        (self.root / "ps").chmod(0o700)
        claim = f"export TMUX_PANE={self.pane}; " if wrong_pane else ""
        return self.mux("new-window", "-P", "-F", "#{pane_id}", "/bin/bash", "-c", claim +
                        'export FIXTURE_CLAUDE_PID=$$; while IFS= read -r id; do '
                        '/bin/bash "$1" <"$HOME/$id.json" >"$HOME/$id.out" 2>&1; '
                        'echo $? >"$HOME/$id.done"; done', "claude", str(ADVISOR), *args)

    def attach(self):
        master, slave = os.openpty()
        env = dict(self.env, TERM="xterm")
        env.pop("TMUX")
        self.addCleanup(os.close, master)
        try:
            client = subprocess.Popen(["tmux", "-S", self.socket, "attach-session", "-t", "fixture"],
                                      env=env, stdin=slave, stdout=slave, stderr=slave)
        finally:
            os.close(slave)
        self.addCleanup(client.wait, timeout=4)
        self.addCleanup(self.mux, "detach-client", "-s", "fixture")
        self.wait(lambda: self.mux("list-clients", "-F", "#{client_pid}") == str(client.pid))
        return master

    def wait(self, predicate):
        deadline = time.monotonic() + 4
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail("private tmux fixture timed out")
            time.sleep(.02)

    def submit(self, master, row, event="UserPromptSubmit"):
        key = row["promptId"]
        payload = dict(hook_event_name=event, session_id=row["sessionId"], prompt_id=key,
                       prompt=row["message"]["content"])
        (self.root / f"{key}.json").write_text(json.dumps(payload))
        os.write(master, key.encode() + b"\r")
        done = self.root / f"{key}.done"
        self.wait(lambda: done.exists() and done.stat().st_size)
        self.assertEqual(done.read_text(), "0\n")
        self.assertEqual((self.root / f"{key}.out").stat().st_size, 0)

    def test_attached_client_to_real_witness_and_label(self):
        self.configure()
        pane = self.start_cli()
        master = self.attach()
        one, two = human("first input", "one"), human("second input", "two")
        self.submit(master, one)
        self.submit(master, two)
        first, second = self.facts(2)
        self.assertEqual(first["pane"], pane)
        self.assertEqual(first["server"], self.pid + ":" + self.mux("display-message", "-p", "#{start_time}"))
        self.assertEqual(second["digest"], record.digest("second input"))
        self.assertNotIn("second input", self.path.read_text())
        self.assertEqual(label("claude", two, one, self.path), "unknown")
        time.sleep(GRACE_NS / SECOND + .05)
        self.submit(master, human("third", "three"))
        self.assertEqual(len(self.facts(3)), 3)  # terminal keystrokes never fired a program hook
        self.assertEqual(label("claude", two, one, self.path), "typed")

    def test_prompt_flags_and_rollback(self):
        pane = self.start_cli("initial prompt")
        master = self.attach()
        self.submit(master, human("disabled", "off"))
        self.assertFalse(self.path.exists())
        self.configure()
        self.submit(master, human("startup", "start"), "SessionStart")
        self.submit(master, human("initial prompt", "initial"))
        self.mux("pipe-pane", "-t", pane, "cat >/dev/null")
        self.mux("set-option", "-w", "-t", pane, "synchronize-panes", "on")
        self.submit(master, human("pipe and sync", "unsafe"))
        self.mux("pipe-pane", "-t", pane)
        self.mux("set-hook", "-t", pane, "after-send-keys", "display-message local")
        self.submit(master, human("shadowed", "local"))
        self.configure("remove")
        self.submit(master, human("removed", "removed"))
        first, second, third = self.facts(3)
        self.assertTrue(first["hooks"] and first["argv"])
        self.assertFalse(first["pipe"] or first["sync"])
        self.assertTrue(second["sync"] and second["pipe"])
        self.assertFalse(second["argv"])
        self.assertFalse(third["hooks"] or third["pipe"])
        self.assertNotIn("initial prompt", self.path.read_text())

    def test_broken_record_does_not_delay_or_fail_send_or_paste(self):
        self.configure()
        for kind in record.HOOKS:
            self.assertTrue(self.mux("show-options", "-gHv", f"after-{kind}[891]").startswith("run-shell -b "))
        received = self.root / "received"
        target = self.mux("new-window", "-dP", "-F", "#{pane_id}", 'exec cat >"$HOME/received"')

        def deliver():
            self.mux("send-keys", "-t", target, "sent", "Enter")
            self.mux("set-buffer", "pasted\n")
            self.mux("paste-buffer", "-t", target)

        with self.path.open("rb") as locked:
            fcntl.flock(locked, fcntl.LOCK_EX)
            deliver()
            self.wait(lambda: received.exists() and received.read_bytes() == b"sent\npasted\n")
        self.path.rename(self.root / "saved")
        os.mkfifo(self.path, 0o600)
        deliver()
        self.wait(lambda: received.read_bytes() == b"sent\npasted\n" * 2)
        self.assertEqual(self.mux("display-message", "-pt", target, "#{pane_in_mode}"), "0")

    def test_locked_witness_fails_open_silently(self):
        self.configure()
        self.start_cli()
        master = self.attach()
        with self.path.open("rb") as locked:
            fcntl.flock(locked, fcntl.LOCK_EX)
            self.submit(master, human())
            self.assertEqual(self.path.stat().st_size, 0)

    def test_environment_from_another_pane_is_not_a_witness(self):
        self.configure()
        self.start_cli(wrong_pane=True)
        self.submit(self.attach(), human())
        self.assertEqual(self.path.stat().st_size, 0)

    def test_refuse_foreign_slot_without_replacing_hooks(self):
        hook_slot = "after-paste-buffer[891]"
        self.mux("set-hook", "-g", hook_slot, "display-message existing")
        for action in ("install", "remove"):
            result = subprocess.run([sys.executable, "-IB", RECORDER, action],
                                    env=self.env, capture_output=True, timeout=4)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.mux("show-options", "-gHv", hook_slot), "display-message existing")
            self.assertEqual(self.mux("show-options", "-gqHv", "after-send-keys[891]"), "")


if __name__ == "__main__":
    unittest.main()
