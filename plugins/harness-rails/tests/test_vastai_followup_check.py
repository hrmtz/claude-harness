#!/usr/bin/env python3
"""vastai_create_followup_check.sh crontab read-modify-write (#379).
A stub `crontab` on PATH keeps the real crontab untouched.
Run: python3 plugins/harness-rails/tests/test_vastai_followup_check.py"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "vastai_create_followup_check.sh"

# -l prints the table (or the real "no crontab" error); `-` replaces it after a
# pause that widens the read-modify-write window. FAIL_LIST / FAIL_WRITE inject errors.
STUB = """#!/bin/sh
tab="$CRONTAB_FILE"
if [ "$1" = -l ]; then
  [ -n "$FAIL_LIST" ] && { echo "crontab: cannot open: Permission denied" >&2; exit 1; }
  [ -f "$tab" ] || { echo "crontab: no crontab for fixture" >&2; exit 1; }
  cat "$tab"
else
  [ -n "$FAIL_WRITE" ] && { echo "crontab: write error" >&2; exit 1; }
  data=$(cat); sleep 0.3; printf '%s\\n' "$data" > "$tab"
fi
"""


class VastaiFollowupTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        bindir = Path(self.home, "bin")
        bindir.mkdir()
        (bindir / "crontab").write_text(STUB)
        (bindir / "crontab").chmod(0o755)
        self.tab = Path(self.home, "tab")
        self.env = dict(os.environ, HOME=self.home, CRONTAB_FILE=str(self.tab),
                        PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}")

    def start(self, ids, **extra):
        out = "\n".join(f"{{'success': True, 'new_contract': {i}}}" for i in ids)
        payload = json.dumps({"tool_name": "Bash",
                              "tool_input": {"command": "vastai create instance 1 --image x"},
                              "tool_response": {"stdout": out}})
        p = subprocess.Popen(["bash", str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=dict(self.env, **extra))
        p.stdin.write(payload)
        p.stdin.close()
        return p

    def run_hook(self, ids, **extra):
        p = self.start(ids, **extra)
        p.wait(timeout=60)
        return p.returncode, p.stderr.read()

    def tags(self):
        return [l.rsplit("# ", 1)[1] for l in self.tab.read_text().splitlines() if l.strip()]

    def test_schedules_on_empty_crontab(self):
        rc, err = self.run_hook([101])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.tags(), ["vastai_check_101"])

    def test_concurrent_runs_keep_both_entries(self):
        procs = [self.start([201]), self.start([202])]
        for p in procs:
            self.assertEqual(p.wait(timeout=60), 0, p.stderr.read())
        self.assertEqual(sorted(self.tags()), ["vastai_check_201", "vastai_check_202"])

    def test_existing_entries_are_kept(self):
        self.tab.write_text("0 3 * * * /usr/bin/true # keep_me\n")
        rc, err = self.run_hook([301])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.tags(), ["keep_me", "vastai_check_301"])

    def test_tag_match_is_anchored(self):
        # id 1 is scheduled; id 12 must still be scheduled, and a rerun of id 1 is a no-op.
        self.run_hook([1])
        self.run_hook([12])
        self.run_hook([1])
        self.assertEqual(self.tags(), ["vastai_check_1", "vastai_check_12"])
        self.assertIn("grep -v '# vastai_check_1$'", self.tab.read_text())

    def test_list_error_does_not_overwrite_crontab(self):
        self.tab.write_text("0 3 * * * /usr/bin/true # keep_me\n")
        rc, err = self.run_hook([401], FAIL_LIST="1")
        self.assertEqual(rc, 2)
        self.assertIn("NO follow-up check scheduled", err)
        self.assertEqual(self.tags(), ["keep_me"])

    def test_write_error_is_reported(self):
        rc, err = self.run_hook([501], FAIL_WRITE="1")
        self.assertEqual(rc, 2)
        self.assertIn("crontab write failed", err)
        self.assertNotIn("scheduled +", err)


if __name__ == "__main__":
    unittest.main()
