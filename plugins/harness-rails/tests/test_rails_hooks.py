"""Exercise the SSH warning and phase review instructions with a private HOME."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
LIB = HOOKS.parents[1] / "harness-core/hooks/lib.sh"


class RailsHooks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def run_hook(self, hook, tool, **inputs):
        return subprocess.run(
            ["bash", hook], cwd=self.home, env={"HOME": str(self.home), "PATH": os.environ["PATH"]},
            input=json.dumps({"tool_name": tool, "tool_input": inputs}),
            text=True, capture_output=True, timeout=10,
        )

    def test_ssh_warning(self):
        cache = self.home / ".claude/plugins/cache/claude-harness"
        for layout, directory in (
            ("checkout", HOOKS),
            ("standalone", self.home / "standalone/hooks"),
            ("cache", cache / "harness-rails/2.0/hooks"),
            ("flat", self.home / ".claude/hooks"),
        ):
            hook = directory / "ssh_fanout_canonical_check.sh"
            if directory != HOOKS:
                directory.mkdir(parents=True)
                shutil.copy(HOOKS / hook.name, directory)
            if layout == "cache":
                core = cache / "harness-core/1.0/hooks"
                core.mkdir(parents=True)
                shutil.copy(LIB, core)
            elif layout == "flat":
                shutil.copy(LIB, directory)
            for tool, inputs, warn in (
                ("Write", {"file_path": "job.sh", "content": "touch .setup_done"}, True),
                ("Write", {"file_path": "job.sh", "content": "echo ready"}, False),
                ("Edit", {"file_path": "job.sh", "new_string": "touch .setup_done"}, True),
                ("apply_patch", {"input": "*** Update File: job.sh\n+touch .setup_done\n"}, True),
            ):
                with self.subTest(layout=layout, tool=tool, warn=warn):
                    result = self.run_hook(hook, tool, **inputs)
                    self.assertEqual((result.returncode, result.stderr), (0, ""))
                    if not warn:
                        self.assertEqual(result.stdout, "")
                    else:
                        output = json.loads(result.stdout)["hookSpecificOutput"]
                        self.assertEqual(output["hookEventName"], "PreToolUse")
                        self.assertIn("touch .setup_done", output["additionalContext"])
                        self.assertNotIn("permissionDecision", output)

    def test_phase_review(self):
        hook = HOOKS / "phase_review_gate.sh"
        command = "bash scripts/phase6_5_load.sh"
        ack = self.home / ".local/state/phase-review/phase6_5.ack"
        blocked = self.run_hook(hook, "Bash", command=command)
        self.assertEqual(blocked.returncode, 2)
        self.assertNotIn("phase_review_init.sh", blocked.stderr)
        self.assertIn(str(ack), blocked.stderr)
        for layer in ("01_magi_initial", "02_script_bug_hunt", "03_dryrun_findings", "04_magi_revised"):
            self.assertIn(f"docs/reviews/phase6_5/{layer}.md", blocked.stderr)
        ack.parent.mkdir(parents=True)
        ack.touch()
        allowed = self.run_hook(hook, "Bash", command=command)
        self.assertEqual((allowed.returncode, allowed.stdout, allowed.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
