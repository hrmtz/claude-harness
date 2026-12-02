"""Exercise the shipped PostToolUse hook against only private synthetic transcripts."""
import json
import os
import re
import sys
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from unittest.mock import patch
import unittest

HOOKS = Path(__file__).resolve().parents[1] / "hooks"


class ShapeHookTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name)
        self.hooks = self.home / "hooks"
        self.hooks.mkdir()
        # Fixture deliberately excludes external incident/rotation scripts.
        for name in ("credential_value_scrub.sh", "credential_value_scrub.py",
                     "credential_scrub.py", "credential_shapes.py", "lib.sh"):
            shutil.copyfile(HOOKS / name, self.hooks / name)
        self.path = self.home / "session.jsonl"

    def run_hook(self, event):
        event["transcript_path"] = str(self.path)
        proc = subprocess.run(
            ["bash", self.hooks / "credential_value_scrub.sh"],
            input=json.dumps(event), text=True, capture_output=True, timeout=12,
            env={**os.environ, "HOME": str(self.home)},
        )
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(proc.stderr)
        return proc.stdout

    def test_shapes_manifest_free_decoded_output_and_open_appender(self):
        atom = "aB2" * 10
        cases = {
            "env": ("export Remote_TOKEN = ", atom + "example-S"),
            "hex": ("key: ", "a19b" * 12),
            "slack": ("", "xoxb-" + atom + "-more"),
            "tailscale": ("", "tskey-auth-" + atom),
            "huggingface": ("", "hf_" + atom),
            "github-finegrained": ("", "github_pat_" + atom * 2),
            "github-refresh": ("", "ghr_" + atom * 2),
            "age": ("", "AGE-SECRET-KEY-1" + "92A" * 18),
            "stripe": ("", "sk_live_" + atom),
            "discord": ("", "M" + "A" * 23 + "." + "B" * 6 + "." + "c" * 32),
            "telegram": ("", "12345678:" + "b2" * 17 + "a"),
            "line-secret": ("LINE_CHANNEL_SECRET=", "b17c" * 8),
            "line-access": ("CHANNEL_ACCESS_TOKEN=", atom + "/+="),
        }
        controls = 'DEMO_TOKEN=your_api_key_here ALT_TOKEN=xxxx ANY_TOKEN=[REDACTED:env-secret-assign]'
        text = "\n".join(prefix + value for prefix, value in cases.values()) + "\n" + controls
        self.path.write_text(json.dumps({"text": text}) + "\n")
        # A producer can keep this descriptor open across a hook invocation.
        inode = self.path.stat().st_ino
        with self.path.open("a") as producer:
            message = self.run_hook({"tool_name": "Read", "tool_response": {"content": [{"text": text}]}})
            producer.write(json.dumps({"tail": "after scan"}) + "\n")
        self.assertTrue("sanitized" in message)
        self.assertEqual(self.path.stat().st_ino, inode)
        first, tail = (json.loads(line) for line in self.path.read_text().splitlines())
        self.assertEqual(tail.get("tail"), "after scan")
        self.assertTrue(controls in first["text"])
        historical = {"stripe": "sk_live_", "tailscale": "tskey-"}
        for record, (kind, (prefix, value)) in zip(first["text"].splitlines(), cases.items()):
            self.assertTrue(record == prefix + historical.get(kind, "") + "<REDACTED>", kind)
            self.assertFalse(value in first["text"] or value in message, kind)

    def test_structured_value_with_escaped_quotes(self):
        key = "CLIENT_SECRET"
        value = "Abc" * 9 + '"quote'
        self.path.write_text(json.dumps({key: value}) + "\n")
        self.run_hook({"toolOutput": {key: value}})
        record = json.loads(self.path.read_text())
        self.assertTrue(key in record and '"quote' not in record[key] and "Abc" not in record[key])

    def test_open_partial_record_never_reports_full_cleanup(self):
        value = "Abc" * 9
        assignment = "SERVICE_TOKEN=" + value
        partial = '{"text":"' + assignment
        self.path.write_text(json.dumps({"text": assignment}) + "\n" + partial)
        result = self.run_hook({"tool_response": {"stdout": assignment}})
        self.assertTrue("incomplete" in result and "safe to continue" not in result)
        self.assertFalse(value in result)
        rows = self.path.read_text().splitlines()
        self.assertFalse(value in rows[0])
        self.assertTrue(rows[1] == partial)

    def test_overlapping_literals_and_append_during_write(self):
        sys.path.insert(0, str(HOOKS))
        self.addCleanup(sys.path.remove, str(HOOKS))
        from credential_scrub import redact_jsonl
        text = "0123456789" * 4 + "last"
        self.path.write_text(json.dumps({"value": text}) + "\n")
        write = os.pwrite
        tail = json.dumps({"next": "kept"}) + "\n"

        def append_then_patch(fd, data, offset):
            with self.path.open("a") as producer:
                producer.write(tail)
            return write(fd, data, offset)

        with patch.object(os, "pwrite", side_effect=append_then_patch):
            self.assertEqual(redact_jsonl(self.path, [text[:30].encode(), text[20:].encode()]), 1)
        first, second = map(json.loads, self.path.read_text().splitlines())
        self.assertTrue(first["value"] == "<REDACTED>")
        self.assertEqual(second, {"next": "kept"})

    def test_non_shell_source_cannot_treat_command_metadata_as_trusted(self):
        capture = self.home / "trust"
        (self.hooks / "autorotate_leaked_cred.sh").write_text(
            'printf "%s" "$LEAK_TRUST" > "$HOME/trust"\n'
        )
        for tool, expected in (("Read", "untrusted"), ("Bash", "trusted")):
            capture.unlink(missing_ok=True)
            url = "postgres" + "://fixture_user:" + "aB2" * 10 + "@localhost"
            self.path.write_text(json.dumps({"text": url}) + "\n")
            self.run_hook({"tool_name": tool, "tool_input": {"command": "pg_dump db"},
                           "tool_response": {"stdout": url}})
            for _ in range(100):
                if capture.exists() and capture.stat().st_size:
                    break
                time.sleep(0.02)
            self.assertEqual(capture.read_text(), expected)

    def test_positive_control_for_hook_registration(self):
        post = json.loads((HOOKS / "hooks.json").read_text())["hooks"]["PostToolUse"]
        matchers = [group["matcher"] for group in post for hook in group["hooks"]
                    if "hooks/credential_value_scrub.sh" in hook["command"]]
        self.assertEqual(len(matchers), 1)
        for name in ("Bash", "Read", "Edit", "Write", "mcp__local__read"):
            self.assertIsNotNone(re.fullmatch(matchers[0], name), name)


if __name__ == "__main__":
    unittest.main()
