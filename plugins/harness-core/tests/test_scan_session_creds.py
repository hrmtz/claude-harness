"""Exercise the periodic scanner with generated inputs and offline notification stubs."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCANNER = Path(__file__).resolve().parents[1] / "bin/scan_session_creds.py"


class BackstopTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "sessions"
        self.root.mkdir()
        self.file = self.root / "one.jsonl"
        self.state = self.home / "state/seen.txt"
        self.calls = self.home / "calls"
        self.env = {"HOME": str(self.home), "PATH": str(self.home)}
        for binary in ("gh", "discord-bot"):
            path = self.home / binary
            path.write_text("""#!/bin/sh
printf '%s\\n' "CALL ${0##*/}" "$@" >> "$HOME/calls"
if [ "${0##*/}" = gh ]; then exit "${GH_STATUS:-0}"; fi
""")
            path.chmod(0o700)
        self.values = ["AK" + "IA" + c * 16 for c in "JK"]
        self.shas = [hashlib.sha256(v.encode()).hexdigest()[:8] for v in self.values]
        self.write(self.file, 0)

    def write(self, path, *indices):
        path.write_text(json.dumps([self.values[i] for i in indices]) + "\n")

    def invoke(self, *args, status=1):
        self.calls.write_text("")
        result = subprocess.run(
            [sys.executable, SCANNER, "--root", self.root, "--state", self.state, *args],
            capture_output=True, text=True, timeout=10, env=self.env,
        )
        calls = self.calls.read_text()
        state = self.state.read_text() if self.state.exists() else ""
        for value in self.values:
            self.assertFalse(value in result.stdout + result.stderr + calls + state)
        self.assertEqual(result.returncode, status, result.stderr)
        return result.stdout, result.stderr, calls

    def test_quiet_never_hides_a_persistent_hit_or_missing_destination(self):
        for _ in range(2):
            out, err, calls = self.invoke("--quiet")
            self.assertIn(self.shas[0], out)
            self.assertIn("WARNING", err)
            self.assertEqual(calls, "")
        self.write(self.file)
        self.assertEqual(self.invoke("--quiet", status=0), ("", "", ""))

    def test_recheck_aged_files_until_clean_then_report_recurrence(self):
        args = ("--days", "1", "--gh-repo", "owner/private", "--discord-channel", "triage")
        _, _, calls = self.invoke(*args)
        self.assertIn("CALL gh\nissue\ncreate\n", calls)
        self.assertIn("CALL discord-bot\npost\ntriage\n", calls)
        old = self.root / "unrelated.jsonl"
        self.write(old, 1)
        for path in (old, self.file):
            os.utime(path, (1, 1))
        out, _, calls = self.invoke(*args)
        self.assertIn(self.shas[0], out)
        self.assertNotIn(self.shas[1], out)
        self.assertNotIn("CALL gh", calls)
        self.assertIn(self.shas[0], calls)
        self.write(self.file)
        os.utime(self.file, (1, 1))
        self.assertIn("clean", self.invoke(*args, status=0)[0])
        self.assertNotIn(self.shas[0], self.state.read_text())
        self.write(self.file, 0)
        self.assertIn("CALL gh", self.invoke(*args)[2])

    def test_legacy_cache_resurfaces_a_hit_outside_the_window(self):
        self.state.parent.mkdir()
        self.state.write_text(self.shas[0] + "\n")
        os.utime(self.file, (1, 1))
        for _ in range(2):
            out, _, calls = self.invoke("--days", "1", "--gh-repo", "owner/private")
            self.assertIn(self.shas[0], out)
            self.assertNotIn("CALL gh", calls)

    def test_only_successful_issue_delivery_deduplicates_new_hits(self):
        self.env.update(SESSION_CRED_SCAN_GH_REPO="owner/private",
                        SESSION_CRED_SCAN_DISCORD_CHANNEL="triage", GH_STATUS="1")
        self.assertIn("WARNING", self.invoke()[1])
        self.env["GH_STATUS"] = "0"
        _, _, calls = self.invoke()
        self.assertIn("CALL gh", calls)
        self.assertIn("CALL discord-bot", calls)
        self.write(self.file, 0, 1)
        _, _, calls = self.invoke("--no-discord")
        self.assertNotIn("CALL discord-bot", calls)
        self.assertNotIn(self.shas[0], calls)
        self.assertIn(self.shas[1], calls)
        self.assertEqual(self.invoke("--no-gh", "--no-discord")[2], "")

    def test_seed_suppresses_only_the_baseline_and_all_hits_is_read_only(self):
        args = ("--gh-repo", "owner/private")
        self.assertEqual(self.invoke(*args, "--seed", status=0)[2], "")
        saved = self.state.read_bytes()
        out, _, calls = self.invoke(*args)
        self.assertIn(self.shas[0], out)
        self.assertEqual(calls, "")
        self.write(self.file, 1)
        self.assertIn("CALL gh", self.invoke(*args, "--all-hits")[2])
        self.assertEqual(saved, self.state.read_bytes())

    def test_scan_failure_does_not_retire_findings(self):
        self.invoke("--gh-repo", "owner/private")
        saved = self.state.read_bytes()
        self.root.rename(self.home / "unmounted")
        out, err, _ = self.invoke(status=2)
        self.assertNotIn("clean", out)
        self.assertIn("WARNING", err)
        self.assertEqual(saved, self.state.read_bytes())

    def test_partial_scan_preserves_old_and_new_findings(self):
        args = ("--days", "1", "--gh-repo", "owner/private")
        self.invoke(*args)
        self.file.unlink()
        self.file.symlink_to(self.home / "missing")
        second = self.root / "two.jsonl"
        self.write(second, 1)
        out, err, calls = self.invoke(*args)
        self.assertIn("WARNING", err)
        self.assertIn(self.shas[1], out)
        self.assertIn("CALL gh", calls)
        self.assertIn(self.shas[0], self.state.read_text())
        os.utime(second, (1, 1))
        self.file.unlink()
        out, _, calls = self.invoke(*args)
        self.assertIn(self.shas[1], out)
        self.assertNotIn("CALL gh", calls)

    def test_seed_never_sends_and_failed_scans_never_look_clean(self):
        (self.root / "broken.jsonl").symlink_to(self.home / "missing")
        _, err, calls = self.invoke("--seed", "--gh-repo", "owner/private", status=2)
        self.assertIn("WARNING", err)
        self.assertEqual(calls, "")
        self.assertFalse(self.state.exists())

    def test_flags_override_environment_and_selftest_requires_an_explicit_issue(self):
        self.env.update(SESSION_CRED_SCAN_GH_REPO="org/default",
                        SESSION_CRED_SCAN_DISCORD_CHANNEL="default")
        args = ("--gh-repo", "team/incidents", "--discord-channel", "review")
        self.assertEqual(self.invoke(*args, "--selftest", status=2)[2], "")
        _, _, calls = self.invoke(*args, "--selftest", "--gh-issue", "42", status=0)
        self.assertIn("comment\n42\n--repo\nteam/incidents", calls)
        self.assertIn("post\nreview", calls)
        self.assertNotIn("default", calls)
        self.assertFalse(self.state.exists())

    def test_filename_and_state_never_expose_values(self):
        self.file.rename(self.root / (self.values[1] + ".jsonl"))
        self.invoke("--gh-repo", "team/incidents", "--discord-channel", "review")
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)

    def test_only_the_delivered_batch_is_marked_reported(self):
        self.values = ["AK" + "IA" + f"{i:016}" for i in range(101)]
        self.write(self.file, *range(len(self.values)))
        for count in (100, 1, 0):
            out, _, calls = self.invoke("--gh-repo", "team/incidents")
            self.assertEqual(out.count("sha256="), len(self.values))
            self.assertEqual(calls.count("sha256="), count)
            self.assertEqual(calls.count("CALL gh"), int(count > 0))


if __name__ == "__main__":
    unittest.main()
