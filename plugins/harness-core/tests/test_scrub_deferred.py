#!/usr/bin/env python3
"""The CLI writes a tool result row after its PostToolUse hooks return, so the
scrubbers must redact it from a later pass (#450), including payloads and rows
holding lone surrogate escapes (#417).
Run: python3 plugins/harness-core/tests/test_scrub_deferred.py"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
sys.path.insert(0, str(HOOKS))
import credential_scrub as cs  # noqa: E402
import credential_value_scrub as vs  # noqa: E402

VALUE = "aB2" * 12  # never a real credential
TEXT = "SERVICE_" + "TOKEN=" + VALUE
CALL = "toolu_fixture"
BOTH = ("credential_value_scrub.sh", "credential_scrub.sh")


def rows(call=CALL, text=TEXT):
    use = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": call, "input": {"command": "run"}}]}}
    result = {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": call, "content": text}]},
        "toolUseResult": {"stdout": text}}
    return json.dumps(use) + "\n", json.dumps(result) + "\n"


class DeferredScrubTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / "sess.jsonl"
        self.state = self.home / ".claude/state/credential_scrub"
        (self.state / "manifest").mkdir(parents=True)
        salt = bytes(range(32))
        (self.state / "salt.bin").write_bytes(salt)
        (self.state / "manifest/test.scrub.json").write_text(json.dumps({
            "format_version": cs.SUPPORTED_FORMAT_VERSION, "algorithm": "sha256-hmac",
            "entries": [{"key": "TEST_KEY", "byte_length": len(VALUE),
                         "hmac": cs.compute_hmac(VALUE.encode(), salt, "sha256-hmac")}]}))

    def hook(self, name, text=TEXT, raw_suffix="", **fields):
        event = {"session_id": "s", "transcript_path": str(self.path), "tool_name": "Bash",
                 "tool_input": {"command": "run"}, "tool_response": {"stdout": text + "@@"},
                 "tool_use_id": CALL, **fields}
        payload = json.dumps(event).replace("@@", raw_suffix)
        result = subprocess.run(["bash", HOOKS / name], input=payload, capture_output=True,
                                text=True, timeout=30, check=True,
                                env={"HOME": str(self.home), "PATH": os.environ["PATH"]})
        self.assertNotIn(VALUE, result.stdout + result.stderr)
        return result.stdout

    def incidents(self):
        log = self.state / "incidents.log"
        for _ in range(200):
            if log.exists() and log.read_text().endswith("\n"):
                return log.read_text()
            time.sleep(0.05)
        self.fail("no incident recorded")

    def test_result_written_after_the_hook_is_redacted(self):
        for name in BOTH:
            with self.subTest(name=name):
                (self.state / "incidents.log").unlink(missing_ok=True)
                use, result = rows()
                # An earlier echo alone must not count as a finished redaction.
                self.path.write_text(json.dumps({"echo": TEXT}) + "\n" + use)
                with self.path.open("a") as writer:  # Codex keeps its handle open.
                    message = self.hook(name)
                    self.assertIn("background pass", message)
                    self.assertNotIn("safe to continue", message)
                    self.assertNotIn(VALUE, self.path.read_text())
                    writer.write(result)
                    writer.flush()
                    self.assertIn("transcript_sanitized=yes", self.incidents())
                    writer.write('{"next":true}\n')
                text = self.path.read_text()
                self.assertNotIn(VALUE, text)
                self.assertEqual(text.count("<REDACTED>"), 3)
                self.assertEqual(json.loads(text.splitlines()[-1]), {"next": True})

    def test_both_scrubbers_confirm_the_same_result(self):
        use, result = rows()
        self.path.write_text(use)
        for name in BOTH:
            self.assertIn("background pass", self.hook(name))
        with self.path.open("a") as writer:
            writer.write(result)
        for _ in range(200):
            if self.incidents().count("\n") == 2:
                break
            time.sleep(0.05)
        self.assertEqual(self.incidents().count("transcript_sanitized=yes"), 2)
        self.assertFalse((self.state / "deferred_failed").exists())
        self.assertNotIn(VALUE, self.path.read_text())

    def test_result_already_written_is_redacted_at_once(self):
        for name in BOTH:
            with self.subTest(name=name):
                self.path.write_text("".join(rows()))
                self.assertIn("sanitized", self.hook(name))
                self.assertNotIn(VALUE, self.path.read_text())

    def test_failed_deferred_pass_is_reported_once(self):
        use, result = rows(text="the value was stored elsewhere")
        self.path.write_text(use)
        self.hook("credential_value_scrub.sh")
        with self.path.open("a") as writer:
            writer.write(result)
        self.assertIn("transcript_sanitized=unconfirmed", self.incidents())
        self.assertIn("FAILED", self.hook("credential_value_scrub.sh", "clean"))
        self.assertEqual(self.hook("credential_value_scrub.sh", "clean"), "")

    def test_hash_rewrite_failure_is_not_silent(self):
        real = self.home / "real.jsonl"
        real.write_text("".join(rows()))
        self.path.symlink_to(real)
        self.assertIn("FAILED", self.hook("credential_scrub.sh"))

    def test_subagent_transcript(self):
        self.path.write_text("{}\n")
        child = self.home / "sess/subagents/agent-a1.jsonl"
        child.parent.mkdir(parents=True)
        for name in BOTH:
            with self.subTest(name=name):
                child.write_text("".join(rows()))
                self.assertIn("sanitized", self.hook(name, agent_id="a1"))
                self.assertNotIn(VALUE, child.read_text())

    def test_lone_surrogates_do_not_skip_the_scan_or_break_utf8(self):
        for name in BOTH:
            for suffix in ("\\ud800", "\\udc80", "\\ud83d\\ude00", "\\\\ud800"):
                with self.subTest(name=name, suffix=suffix):
                    self.path.write_text("".join(rows()).replace(VALUE, VALUE + " " + suffix))
                    self.assertIn("sanitized", self.hook(name, raw_suffix=" " + suffix))
                    data = self.path.read_bytes().decode("utf-8")
                    self.assertNotIn(VALUE, data)
                    self.assertIn("<REDACTED> " + suffix, data)
                    for row in data.splitlines():
                        json.loads(row)

    def test_result_row_shapes(self):
        for row, expected in (
                ({"payload": {"type": "function_call_output", "call_id": "c"}}, True),
                ({"payload": {"type": "function_call", "call_id": "c"}}, False),
                ({"event": {"type": "tool.result", "toolCallId": "c"}}, True),
                ({"event": {"type": "tool.call", "toolCallId": "c"}}, False),
                ({"type": "tool_result", "tool_call_id": "c"}, True),
                ({"type": "tool_result", "tool_call_id": "other", "content": "c"}, False)):
            with self.subTest(row=row):
                self.path.write_text(json.dumps(row) + "\n")
                self.assertEqual(bool(vs.find_result(self.path, "c")[0]), expected)

    def test_hash_rewrite_never_breaks_a_row(self):
        digits = b"123456789012345678"
        original = b'{"n":' + digits + b"}\n"
        self.path.write_bytes(original)
        with self.assertRaises(ValueError):
            cs.redact_jsonl(self.path, [digits])
        self.assertEqual(self.path.read_bytes(), original)
        self.path.write_bytes(b'{"n":"' + digits + b'","amp":"ab\\u0026cdefghijklmnop"}\n')
        self.assertEqual(cs.redact_jsonl(self.path, [digits, b"ab&cdefghijklmnop"]), 1)
        self.assertEqual(json.loads(self.path.read_bytes()),
                         {"n": "<REDACTED>", "amp": "<REDACTED>"})


if __name__ == "__main__":
    unittest.main()
