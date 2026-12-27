#!/usr/bin/env python3
"""#891 slice 7. Synthetic transcripts in a temp HOME only; orders on the private #538 server."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PLUGIN = Path(__file__).resolve().parents[1]
OWN = PLUGIN / "lib/own.py"
sys.path.insert(0, str(PLUGIN / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import own
import typing_record as record
import test_orders

SESSION = "synthetic-session"
NUDGE = "[FORMATION-NUDGE from=parent-a seq=0] read formation inbox"
SECOND = 1_000_000_000


def human(text, prompt, uuid, cwd="/Users/test/project"):
    return dict(type="user", origin={"kind": "human"}, sessionId=SESSION, promptId=prompt, uuid=uuid,
                promptSource="typed", cwd=cwd, timestamp="2026-12-26T00:00:00Z",
                message={"role": "user", "content": text})


def write_transcript(home, rows):
    path = Path(home) / ".claude/projects/-Users-test-project" / f"{SESSION}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def write_excluded(state, *prefixes):
    path = Path(state) / "own/excluded_paths"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text("".join(p + "\n" for p in prefixes))


class Register(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "state"
        self.env = dict(HOME=str(self.root), PATH=os.environ["PATH"], FORMATION_HOME=str(self.state))
        self.rows = [human("earlier words", "p1", "u1"),
                     dict(type="assistant", uuid="a1", message={"role": "assistant", "content": "reply"}),
                     human("the owner's own words", "p2", "u2"),
                     human(NUDGE, "p3", "u3")]
        self.transcript = write_transcript(self.root, self.rows)
        write_excluded(self.state)

    def own(self, *args, code=0):
        p = subprocess.run([sys.executable, "-IB", str(OWN), *args], env=self.env, text=True,
                           capture_output=True, timeout=20)
        self.assertEqual(p.returncode, code, p.stderr)
        return p.stdout if code == 0 else p.stderr

    def test_add_stores_a_pointer_only_and_show_prints_text_and_label(self):
        key = self.own("add", "lead", SESSION, "u2").strip()
        self.assertEqual(key, "own-1")
        self.assertEqual(self.own("add", "lead", SESSION, "u2").strip(), "own-1")
        register = (self.state / "own/register.jsonl").read_text()
        self.assertNotIn("own words", register)
        entry = json.loads(register)
        self.assertEqual(entry["line"], 2)
        self.assertEqual(entry["digest"], record.digest("the owner's own words"))
        self.assertEqual(entry["cited_by"], "lead")
        out = self.own("show", key)
        self.assertIn("label=unknown", out)  # no typing record
        self.assertIn("| text: the owner's own words", out)
        self.assertIn("label=agent", self.own("show", self.own("add", "lead", SESSION, "u3").strip()))

    def test_typed_label_from_the_typing_record(self):
        path = self.state / "typing.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as stream:
            path.chmod(0o600)
            for when, text, prompt in ((1, "earlier words", "p1"), (9, "the owner's own words", "p2"),
                                       (13, "later", "p9")):
                row = dict(time=when * SECOND, server="42:123", pane="%7", kind="witness", hooks=True,
                           sync=False, pipe=False, argv=False, session=SESSION, prompt_id=prompt,
                           digest=record.digest(text))
                stream.write(json.dumps(dict(row, offset=stream.tell())).encode() + b"\n")
        self.assertIn("label=typed", self.own("show", self.own("add", "lead", SESSION, "u2").strip()))
        # #936: show skips a task notification when it picks the previous input.
        note = dict(human("<task-notification>synthetic</task-notification>", "pn", "un"),
                    origin={"kind": "task-notification"})
        write_transcript(self.root, [self.rows[0], note, *self.rows[2:]])  # same line index
        self.assertIn("label=typed", self.own("show", "own-1"))

    def test_changed_rows_are_refused(self):
        key = self.own("add", "lead", SESSION, "u2").strip()
        changed = list(self.rows)
        changed[2] = dict(changed[2], message={"role": "user", "content": "edited words"})
        write_transcript(self.root, changed)
        self.assertIn("digest mismatch", self.own("show", key, code=5))
        write_transcript(self.root, [self.rows[0], self.rows[2], self.rows[1], self.rows[3]])
        self.assertIn("another row stands", self.own("show", key, code=5))
        write_transcript(self.root, self.rows[:2])
        self.assertIn("row missing", self.own("show", key, code=5))
        data = "".join(json.dumps(r) + "\n" for r in self.rows).encode()
        self.transcript.write_bytes(data[:data.index(b"own words") + 3])  # cut inside the cited row
        self.assertIn("row missing", self.own("show", key, code=5))
        self.transcript.unlink()
        self.assertIn("transcript not found", self.own("show", key, code=5))
        self.assertIn("no such entry", self.own("show", "own-9", code=2))
        write_transcript(self.root, self.rows)
        self.assertIn("no input row", self.own("add", "lead", SESSION, "a1", code=5))

    def test_excluded_folders_and_pasted_text(self):
        key = self.own("add", "lead", SESSION, "u2").strip()
        (self.state / "own/excluded_paths").unlink()
        self.assertIn("excluded_paths", self.own("show", key, code=5))
        self.assertIn("excluded_paths", self.own("add", "lead", SESSION, "u1", code=5))
        # One row under /home covers the same folder under /Users, case-insensitively.
        write_excluded(self.state, "/home/TEST/project")
        self.assertIn("excluded from hippocampus", self.own("show", key, code=5))
        self.assertIn("excluded from hippocampus", self.own("add", "lead", SESSION, "u1", code=5))
        write_excluded(self.state, "/Users/test/project2")
        self.assertIn("label=", self.own("show", key))
        write_transcript(self.root, [human("x", "p1", "u1", cwd="relative/dir"),
                                     human("<pasted_content>agent text</pasted_content>", "p2", "u2")])
        self.assertIn("not recorded", self.own("add", "lead", SESSION, "u1", code=5))
        self.assertIn("pasted text", self.own("add", "lead", SESSION, "u2", code=5))

    def test_credential_shaped_text_is_never_shown(self):
        key = self.own("add", "lead", SESSION, "u2").strip()
        secret = "db_password=" + "x" * 12
        rows = list(self.rows)
        rows.append(human(secret, "p4", "u4"))
        rows.append(human("nul\u0000inside", "p5", "u5"))
        write_transcript(self.root, rows)
        self.assertIn("credential", self.own("add", "lead", SESSION, "u4", code=3))
        self.assertIn("could not screen", self.own("add", "lead", SESSION, "u5", code=7))  # fails closed
        # A row that turns credential-shaped after citation fails the digest first; a forged
        # register entry with the matching digest is still not shown.
        path = self.state / "own/register.jsonl"
        entry = dict(json.loads(path.read_text()), own="own-2", uuid="u4", line=4,
                     digest=record.digest(secret))
        with path.open("a") as out:
            out.write(json.dumps(entry) + "\n")
        err = self.own("show", "own-2", code=5)
        self.assertIn("looks like a credential", err)
        self.assertNotIn("x" * 12, err)


class OwnOrders(unittest.TestCase):
    setUp = test_orders.OrderTest.setUp
    order = test_orders.OrderTest.order
    shell = test_orders.OrderTest.shell

    def cite(self):
        write_transcript(self.f.root, [human("synthetic owner words for the order", "p1", "u1")])
        write_excluded(self.f.home)
        key = self.call("old", "own", "add", SESSION, "u1").strip()
        self.assertEqual(key, "own-1")
        return key

    def test_local_recipient_sees_text_and_label(self):
        key = self.order("do the thing", "--own", self.cite())
        view = self.call("worker", "orders")
        self.assertIn(f"{key} order OPEN", view)
        self.assertIn("| owner's words: own-1 [unknown] synthetic owner words for the order", view)
        events = (self.f.home / "orders/events.jsonl").read_text()
        self.assertNotIn("synthetic owner words", events)

    def test_remote_view_never_reads_the_text(self):
        key = self.order("do the thing", "--own", self.cite())
        # The remote view is rendered here and sent to the recipient's host.
        view = self.shell("order_view remote worker")
        self.assertIn(f"{key} order OPEN", view)
        self.assertIn(f"| owner's words: own-1 host={own.this_host()}: not readable here", view)
        self.assertNotIn("synthetic owner", view)
        self.assertNotIn("[unknown]", view)

    def test_other_host_is_not_readable_here(self):
        self.cite()
        path = self.f.home / "own/register.jsonl"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), host="elsewhere")) + "\n")
        self.order("do the thing", "--own", "own-1")
        self.assertIn("| owner's words: own-1: not readable here", self.call("worker", "orders"))

    def test_unknown_citation_refused(self):
        slot = self.f.start("old", "order", "--why", "w", "--own", "own-7", "worker", "x")
        self.f.finish(slot, 2)
        self.assertIn("no such entry", slot.with_suffix(".err").read_text())


if __name__ == "__main__":
    unittest.main()
