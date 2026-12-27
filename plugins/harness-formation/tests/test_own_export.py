"""#930. Run the worktree CLI with synthetic Claude and typing files only."""
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_own import NUDGE, PLUGIN, SECOND, SESSION, human, write_excluded, write_transcript
import own
import test_typing_record as typing
from typing_label import label

TEXT = "  distinctive synthetic phrase\n二行目  \n"


class Export(unittest.TestCase):
    write_record = typing.Labels.write

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / "state"
        self.path = self.state / "typing.jsonl"
        self.out = self.state / "own/typed.jsonl"
        self.offsets = self.state / "own/typed-offsets.json"
        self.env = dict(HOME=str(self.root), FORMATION_HOME=str(self.state), PATH=os.environ["PATH"])
        write_excluded(self.state)
        self.a = human("before", "p1", "u1")
        self.b = human(TEXT, "p2", "u2")
        self.c = human("after", "p3", "u3")
        self.d = human("later", "p4", "u4")
        self.facts = [typing.witness(row, i * 5 * SECOND) for i, row in enumerate(
            (self.a, self.b, self.c, self.d), 1)]
        self.write_record(*self.facts)
        self.transcript = write_transcript(self.root, [self.a, self.b])

    def export(self, code=0):
        result = subprocess.run([PLUGIN / "bin/formation", "own", "export"], env=self.env,
                                capture_output=True, text=True, timeout=15, umask=0)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("distinctive synthetic phrase", result.stdout + result.stderr)
        if code:
            return result.stderr
        header, *rows = map(json.loads, self.out.read_bytes().splitlines())
        self.assertEqual(header["version"], 1)
        self.assertIn("SHA-256", header["digest"])
        self.assertIn("UTF-8", header["digest"])
        return rows

    def test_exact_text_only_typed_private_and_no_turn_text(self):
        self.b["message"]["content"] = [dict(type="text", text=TEXT)]
        self.b["timestamp"] = "2026-12-26T09:00:00+09:00"
        write_transcript(self.root, [self.a, dict(type="assistant"), self.b,
                                     human(NUDGE, "p5", "u5"), self.c])
        self.assertEqual(self.export(), [dict(session=SESSION, uuid="u2", ts="2026-12-26T00:00:00Z",
                                              digest=hashlib.sha256(TEXT.encode()).hexdigest(),
                                              lines=2, cwd=self.b["cwd"])])
        for path in (self.out, self.offsets):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("distinctive synthetic phrase", path.read_text())

    def test_missing_list_exclusions_and_required_fields(self):
        (self.out.parent / "excluded_paths").unlink()
        self.assertIn("excluded_paths", self.export(5))
        self.assertFalse(self.out.exists())
        self.assertFalse(self.offsets.exists())
        write_excluded(self.state, "/home/TEST/private")
        for bad in (dict(cwd="/Users/test/private/sub"), dict(cwd="relative"),
                    dict(timestamp=None), dict(timestamp="2026-12-27T00:00:00"), dict(uuid=None)):
            with self.subTest(bad=bad):
                write_transcript(self.root, [self.a, dict(self.b, **bad), self.c])
                self.assertEqual([r["uuid"] for r in self.export()], ["u3"])

    def test_resume_across_partial_row_and_queued_input(self):
        self.assertEqual([r["uuid"] for r in self.export()], ["u2"])
        first = self.out.read_bytes()
        end = self.transcript.stat().st_size
        with self.transcript.open("ab") as stream:
            stream.write(json.dumps(self.c).encode())
        self.export()
        self.assertEqual(self.out.read_bytes(), first)
        cursor, = json.loads(self.offsets.read_bytes()).values()
        self.assertEqual(cursor["offset"], end)
        self.assertGreater(cursor["prior"], 0)
        with self.transcript.open("ab") as stream:
            stream.write(b"\n")
        self.assertEqual([r["uuid"] for r in self.export()], ["u2", "u3"])
        self.assertTrue(self.out.read_bytes().startswith(first))
        write_transcript(self.root, [self.a, dict(type="attachment", attachment=dict(
            type="queued_command", prompt="busy")), dict(self.b, uuid="queued")])
        self.assertEqual([r["uuid"] for r in self.export()], ["u2", "u3"])

    def test_task_notification_is_spanned_not_taken_as_previous(self):
        # #936: the window runs from the last pane input across the notification.
        note = dict(human("<task-notification>synthetic</task-notification>", "pn", "un"),
                    origin={"kind": "task-notification"})
        write_transcript(self.root, [self.a, note, self.b, note, self.c])
        self.assertEqual([r["uuid"] for r in self.export()], ["u2", "u3"])
        program = dict(time=7 * SECOND, server="42:123", pane="%7", kind="send-keys", flags="t")
        merged = human("draft " + NUDGE, "p2", "u5")
        cases = (
            ([self.a, note, dict(self.b, uuid="u6")],
             [self.facts[0], program, *self.facts[1:]]),  # a program typed inside the window
            ([self.a, note, merged],
             [self.facts[0], typing.witness(merged, 10 * SECOND), *self.facts[2:]]),  # nudge merged into a draft
            ([self.a, dict(note, promptId="pn"), dict(self.b, uuid="u7")],
             [self.facts[0], typing.witness(note, 7 * SECOND), *self.facts[1:]]),  # a notification with a witness
            ([self.a, dict(type="attachment", attachment=dict(type="queued_command", prompt="busy")),
              note, dict(self.b, uuid="u8")], self.facts),  # a queued input still counts
            ([note, dict(self.b, uuid="u9")], self.facts),  # no pane input before
        )
        for rows, facts in cases:
            with self.subTest(rows=[r.get("uuid") for r in rows]):
                self.write_record(*facts)
                write_transcript(self.root, rows)
                self.assertEqual([r["uuid"] for r in self.export()], ["u2", "u3"])
        self.assertEqual(label("claude", note, self.a, self.path), "unknown")

    def test_idle_reads_no_rows_append_reads_only_prior_and_new_input(self):
        self.export()
        with patch.dict(os.environ, self.env, clear=True), patch.object(own, "input_row", wraps=own.input_row) as parse:
            own.export()
            parse.assert_not_called()
            with self.transcript.open("ab") as stream:
                stream.write(json.dumps(self.c).encode() + b"\n")
            own.export()
            self.assertEqual([json.loads(call.args[0])["uuid"] for call in parse.call_args_list], ["u2", "u3"])

    def test_truncate_rewrite_replace_and_lost_offsets_never_duplicate(self):
        write_transcript(self.root, [self.a, self.b, dict(type="assistant", padding="x" * 1000)])
        self.export()
        write_transcript(self.root, [self.b, self.c])
        self.assertEqual([r["uuid"] for r in self.export()], ["u2", "u3"])
        write_transcript(self.root, [self.a, dict(self.b, uuid="u5"), self.c])
        self.assertEqual([r["uuid"] for r in self.export()], ["u2", "u3", "u5"])
        self.transcript.rename(self.root / "old")
        write_transcript(self.root, [self.a, dict(self.b, uuid="u6"), self.c])
        expected = ["u2", "u3", "u5", "u6"]
        self.assertEqual([r["uuid"] for r in self.export()], expected)
        self.offsets.unlink()
        self.assertEqual([r["uuid"] for r in self.export()], expected)

    def test_missing_trimmed_or_incomplete_evidence_never_typed(self):
        # Trimming the first event leaves both witnesses and the full grace window.
        earlier = dict(time=1, server="42:123", pane="%7", kind="send-keys", flags="t")
        self.write_record(earlier, *self.facts)
        record = self.path.read_bytes()
        self.assertEqual(label("claude", self.b, self.a, self.path), "typed")
        self.path.unlink()
        for data in (None, record.split(b"\n", 1)[1], record[:-1], b"".join(record.splitlines(True)[:3])):
            if data is not None:
                self.path.write_bytes(data)
                self.path.chmod(0o600)
            self.assertEqual(label("claude", self.b, self.a, self.path), "unknown")
            self.assertEqual(self.export(), [])
        self.path.write_bytes(record)
        self.assertEqual([r["uuid"] for r in self.export()], ["u2"])

    def test_last_input_rechecked_when_only_record_grows(self):
        write_transcript(self.root, [self.a, self.b, self.c])
        self.write_record(*self.facts[:-1])
        self.assertEqual([r["uuid"] for r in self.export()], ["u2"])
        cursor, = json.loads(self.offsets.read_bytes()).values()
        self.assertEqual(cursor["offset"], len(b"".join(self.transcript.read_bytes().splitlines(True)[:2])))
        self.write_record(*self.facts)
        self.assertEqual([r["uuid"] for r in self.export()], ["u2", "u3"])

    def test_concurrent_runs_one_row_per_session_and_uuid(self):
        a, b = (dict(row, sessionId="second") for row in (self.a, self.b))
        other = self.transcript.with_name("second.jsonl")
        other.write_text(json.dumps(a) + "\n" + json.dumps(b) + "\n")
        self.write_record(*self.facts, typing.witness(a, 25 * SECOND),
                          typing.witness(b, 30 * SECOND), typing.witness(self.d, 35 * SECOND))
        with ThreadPoolExecutor(2) as pool:
            runs = [pool.submit(self.export) for _ in range(2)]
            for run in runs:
                self.assertCountEqual([(r["session"], r["uuid"]) for r in run.result()],
                                      [(SESSION, "u2"), ("second", "u2")])

    def test_credential_shaped_text_and_unsafe_output_are_refused(self):
        secret = human("db_password=" + "x" * 12, "p2", "u2")
        write_transcript(self.root, [self.a, secret])
        self.write_record(self.facts[0], typing.witness(secret, 10 * SECOND), self.facts[2])
        self.assertEqual(self.export(), [])
        self.out.chmod(0o644)
        self.assertIn("private", self.export(1))


if __name__ == "__main__":
    unittest.main()
