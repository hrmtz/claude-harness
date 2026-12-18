#!/usr/bin/env python3
"""A known secret inside a hook payload larger than one env string (128 KiB on
Linux) must still be redacted. Before the fix the hook exported the whole payload
as an env var, exec failed with E2BIG and the scan silently failed open.
Run: python3 plugins/harness-core/tests/test_credential_scrub_large_payload.py"""
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOOK = HERE.parent / "hooks" / "credential_scrub.sh"
SCRUB = HERE.parent / "hooks" / "credential_scrub.py"
SECRET = "synthetic-" + "q7Z" * 12  # never a real credential


def scrub_module():
    spec = importlib.util.spec_from_file_location("credential_scrub_large", SCRUB)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LargePayloadScrubTest(unittest.TestCase):
    def run_hook(self, filler_bytes, extra_env=None, tail=""):
        mod = scrub_module()
        home = Path(tempfile.mkdtemp())
        state = home / ".claude" / "state" / "credential_scrub"
        (state / "manifest").mkdir(parents=True)
        salt = os.urandom(32)
        (state / "salt.bin").write_bytes(salt)
        digest = mod.compute_hmac(SECRET.encode(), salt, "sha256-hmac")
        (state / "manifest" / "test.scrub.json").write_text(json.dumps({
            "format_version": mod.SUPPORTED_FORMAT_VERSION, "algorithm": "sha256-hmac",
            "entries": [{"key": "TEST_KEY", "byte_length": len(SECRET), "hmac": digest}],
        }))
        output = "x" * filler_bytes + "\n" + SECRET + "\n" + "y" * 64 + tail
        tdir = home / ".claude" / "projects" / "p"
        tdir.mkdir(parents=True)
        transcript = tdir / "sess.jsonl"
        transcript.write_text(json.dumps({"tool_result": output}) + "\n")
        payload = json.dumps({"session_id": "t", "transcript_path": str(transcript),
                              "tool_name": "Bash", "tool_input": {"command": "cat big"},
                              "tool_response": {"stdout": output}})
        env = dict(os.environ, HOME=str(home), **(extra_env or {}))
        proc = subprocess.run(["bash", str(HOOK)], input=payload, capture_output=True,
                              text=True, env=env, timeout=120)
        return proc, transcript.read_text()

    def test_small_payload_redacted(self):
        proc, text = self.run_hook(1024)
        self.assertNotIn(SECRET, text, proc.stderr)

    def test_payload_over_env_limit_redacted(self):
        proc, text = self.run_hook(300 * 1024)
        self.assertNotIn("Argument list too long", proc.stderr)
        self.assertNotIn(SECRET, text, proc.stderr[-500:])

    def test_inherited_export_does_not_reintroduce_e2big(self):
        # The parent env already exports the payload-sized names.
        proc, text = self.run_hook(300 * 1024, {"HOOK_INPUT": "", "TOOL_OUTPUT": "", "input": ""})
        self.assertNotIn("Argument list too long", proc.stderr)
        self.assertNotIn(SECRET, text, proc.stderr[-500:])

    def test_lone_surrogate_does_not_skip_scan(self):
        proc, text = self.run_hook(1024, tail="\udc00")
        self.assertNotIn(SECRET, text, proc.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
