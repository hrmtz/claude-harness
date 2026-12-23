#!/usr/bin/env python3
"""The UserPromptSubmit advisory hook must still work on a prompt larger than one
env string (128 KiB on Linux) and larger than the whole exec arg+env area
(1 MiB on macOS). Before #418 they exported HOOK_INPUT, so every external
command they started failed with E2BIG and the hook went silent.
Run: python3 plugins/harness-core/tests/test_advisory_hooks_large_payload.py"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGINS = HERE.parent.parent
ADMISSION = PLUGINS / "harness-core" / "hooks" / "admission_reminder.sh"
BIG = 1100 * 1024  # over both the Linux per-string and the macOS total limit


class AdvisoryHookLargePayloadTest(unittest.TestCase):
    def run_hook(self, hook, prompt, extra_env=None):
        home = tempfile.mkdtemp()
        env = dict(os.environ, HOME=home, **(extra_env or {}))
        payload = json.dumps({"prompt": prompt, "session_id": "t"})
        return subprocess.run(["bash", str(hook)], input=payload, capture_output=True,
                              text=True, env=env, cwd=home, timeout=120)

    def context(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        self.assertNotIn("Argument list too long", proc.stderr)
        return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_small_prompt_matches(self):
        self.assertIn("gh issue create", self.context(self.run_hook(ADMISSION, "todo later")))

    def test_large_prompt_still_matches(self):
        filler = " " + "x" * BIG
        self.assertIn("gh issue create", self.context(self.run_hook(ADMISSION, "todo" + filler)))

    def test_inherited_export_does_not_reintroduce_e2big(self):
        # The parent env already exports HOOK_INPUT; the hook must drop the attribute.
        filler = " " + "x" * BIG
        proc = self.run_hook(ADMISSION, "todo" + filler, {"HOOK_INPUT": ""})
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        self.assertNotIn("Argument list too long", proc.stderr)


if __name__ == "__main__":
    unittest.main()
