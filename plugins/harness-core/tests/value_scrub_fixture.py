"""Run the real value scrubber in a temporary home without incident or rotation helpers."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HOOKS = Path(__file__).resolve().parents[1] / "hooks"


class ValueScrubFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "hooks"
        self.home.mkdir()
        (self.home.parent / "lib").symlink_to(HOOKS.parent / "lib")
        for name in ("credential_value_scrub.sh", "credential_value_scrub.py",
                     "credential_patterns.sh", "lib.sh"):
            shutil.copyfile(HOOKS / name, self.home / name)
        self.path = self.home / "session.jsonl"

    def run_hook(self, event, **env):
        result = subprocess.run(
            ["bash", self.home / "credential_value_scrub.sh"], input=json.dumps(event),
            env={"HOME": str(self.home), "PATH": os.environ["PATH"], **env},
            capture_output=True, text=True, timeout=10, check=True,
        )
        self.assertFalse(result.stderr)
        return result.stdout

    def scrub_line(self, text):
        path = self.home / ".claude/projects/p/sess.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n")
        self.run_hook({"tool_response": {"stdout": text}, "transcript_path": str(path),
                       "tool_input": {"command": "echo test"}})
        # BSD sed -i -E once left an unredacted sibling (#348).
        self.assertEqual(list(path.parent.iterdir()), [path])
        return path.read_text()
