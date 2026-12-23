#!/usr/bin/env python3
"""A known secret inside a hook payload larger than one env string (128 KiB on
Linux) must still be redacted. Before the fix the hook exported the whole payload
as an env var, exec failed with E2BIG and the scan silently failed open.
Run: python3 plugins/harness-core/tests/test_credential_scrub_large_payload.py"""
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
    def setUp(self):
        mod = scrub_module()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        # Keep detached incident handlers out of this fixture.
        self.hook = self.home / "hooks" / HOOK.name
        shutil.copytree(HOOK.parent, self.hook.parent,
                        ignore=shutil.ignore_patterns("__pycache__", "credential_leak_followup.sh"))
        state = self.home / ".claude" / "state" / "credential_scrub"
        (state / "manifest").mkdir(parents=True)
        salt = os.urandom(32)
        (state / "salt.bin").write_bytes(salt)
        digest = mod.compute_hmac(SECRET.encode(), salt, "sha256-hmac")
        self.manifest = state / "manifest" / "test.scrub.json"
        self.manifest.write_text(json.dumps({
            "format_version": mod.SUPPORTED_FORMAT_VERSION, "algorithm": "sha256-hmac",
            "entries": [{"key": "TEST_KEY", "byte_length": len(SECRET), "hmac": digest}],
        }))
        self.log = self.home / ".claude/state/hook_logs/hooks.log"
        tdir = self.home / ".claude" / "projects" / "p"
        tdir.mkdir(parents=True)
        self.transcript = tdir / "sess.jsonl"

    def run_hook(self, filler_bytes, extra_env=None, tail=""):
        output = "x" * filler_bytes + "\n" + SECRET + "\n" + "y" * 64 + tail
        self.transcript.write_text(json.dumps({"tool_result": output}) + "\n")
        self.assertIn(SECRET, self.transcript.read_text())
        payload = json.dumps({"session_id": "t", "transcript_path": str(self.transcript),
                              "tool_name": "Bash", "tool_input": {"command": "cat big"},
                              "tool_response": {"stdout": output}})
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), **(extra_env or {})}
        proc = subprocess.run(["bash", str(self.hook)], input=payload, capture_output=True,
                              text=True, env=env, timeout=120, check=True)
        return proc, self.transcript.read_text()

    def without_yaml(self):
        (self.home / "yaml.py").write_text("raise ModuleNotFoundError('yaml unavailable')\n")
        return self.run_hook(1024, {"PYTHONPATH": str(self.home)})

    def test_json_needs_no_pyyaml(self):
        proc, text = self.without_yaml()
        self.assertIn("sanitized", proc.stdout)
        self.assertIn("<REDACTED>", text)
        self.assertNotIn(SECRET, text)

    def assert_failed(self, reply, reason, warning="FAILED"):
        message = json.loads(reply)["hookSpecificOutput"]["additionalContext"]
        self.assertIn(warning, message)
        if warning == "FAILED":
            self.assertIn("may remain", message)
        self.assertNotIn("sanitized", message)
        self.assertIn(reason, self.log.read_text())
        self.assertNotIn(SECRET, reply + self.log.read_text())
        self.assertIn(SECRET, self.transcript.read_text())

    def test_yaml_without_pyyaml_warns(self):
        self.manifest.rename(self.manifest.with_suffix(".yaml"))
        proc, _ = self.without_yaml()
        self.assert_failed(proc.stdout, "ModuleNotFoundError")

    def test_unreadable_manifest_warns(self):
        self.manifest.write_text("{")
        proc, _ = self.run_hook(1024)
        self.assert_failed(proc.stdout, "JSONDecodeError")

    def test_scan_exception_warns_without_echoing_input(self):
        self.transcript.write_text(json.dumps({"tool_result": SECRET}) + "\n")
        env = {"HOME": str(self.home), "CREDENTIAL_SCRUB_TRANSCRIPT": str(self.transcript),
               "CREDENTIAL_SCRUB_TOOL_OUTPUT": SECRET}
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out:
            mod = scrub_module()
            with mock.patch.object(mod, "scan_output", side_effect=RuntimeError(SECRET)):
                self.assertEqual(mod.main(), 0)
        self.assert_failed(out.getvalue(), "RuntimeError")

    def test_unavailable_algorithm_warns(self):
        doc = json.loads(self.manifest.read_text())
        self.manifest.write_text(json.dumps(dict(doc, algorithm="blake3-keyed")))
        (self.home / "blake3.py").write_text("raise ImportError\n")
        proc, _ = self.run_hook(1024, {"PYTHONPATH": str(self.home)})
        self.assert_failed(proc.stdout, "algorithm_unavailable", "Scan SKIPPED")

    def test_runtime_dependency_missing_warns(self):
        tools = self.home / "bin"
        tools.mkdir()
        for tool in ("bash", "cat", "dirname", "mkdir"):
            (tools / tool).symlink_to(shutil.which(tool))
        proc, _ = self.run_hook(1024, {"PATH": str(tools)})
        self.assert_failed(proc.stdout, "missing python3 or jq")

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
