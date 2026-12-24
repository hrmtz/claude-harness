#!/usr/bin/env python3
"""Tests for the public-safe temporal_anchor SessionStart hook."""

from datetime import date, datetime, timezone
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
HOOK = HERE.parent / "hooks" / "temporal_anchor.sh"


class TestTemporalAnchor(unittest.TestCase):
    def setUp(self):
        # resolve(): macOS TMPDIR is under /var, a symlink to /private/var, and
        # git may report the repo root by its physical path.
        self.tmp = Path(tempfile.mkdtemp(prefix="temporal_anchor_")).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=self.repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=self.repo, check=True)
        (self.repo / "README.md").write_text("test\n")
        subprocess.run(["git", "add", "README.md"], cwd=self.repo, check=True)
        subprocess.run(
            ["git", "commit", "--no-verify", "-m", "initial"],
            cwd=self.repo,
            check=True,
            capture_output=True,
            env=dict(os.environ, GIT_AUTHOR_DATE="2026-01-01T00:00:00+0000",
                     GIT_COMMITTER_DATE="2026-01-01T00:00:00+0000"),
        )

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_hook(self, cwd: Path, extra_env=None):
        env = dict(os.environ, HOME=str(self.tmp), HISTFILE="/dev/null")
        env.pop("HARNESS_TEMPORAL_MEMORY_DIR", None)
        env.pop("ANTIGRAVITY_CONVERSATION_ID", None)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", str(HOOK)],
            input=json.dumps({"cwd": str(cwd), "hook_event_name": "SessionStart"}).encode(),
            cwd=cwd,
            env=env,
            capture_output=True,
            check=True,
        )

    def test_outputs_valid_generic_context(self):
        result = self.run_hook(self.repo)
        payload = json.loads(result.stdout)
        ctx = payload["hookSpecificOutput"]["additionalContext"]
        self.assertIn("project age", ctx)
        self.assertIn(str(self.repo), ctx)
        self.assertNotIn("mafutsu", ctx)
        self.assertNotIn("PRS-LLM", ctx)

    def test_startup_bytes_follow_history_not_author_date_order(self):
        subprocess.run(
            ["git", "commit", "--allow-empty", "--no-verify", "-m", "second"],
            cwd=self.repo, check=True, capture_output=True,
            env=dict(os.environ, GIT_AUTHOR_DATE="2001-02-03T23:00:00-0800",
                     GIT_COMMITTER_DATE="2002-01-01T00:00:00+0000"),
        )
        result = self.run_hook(self.repo, {"TZ": "UTC0"})
        today = datetime.now(timezone.utc).date()
        age = (today - date(2026, 1, 1)).days
        zero = subprocess.check_output(["wc", "-l"], input=b"").decode().rstrip()
        ctx = f"""## 📅 temporal anchor — hallucination 防止 structural rail

- **TODAY**: {today}
- **project root**: {self.repo}
- **project age**: {age} days (= first commit 2026-01-01)
- **last commit**: 2001-02-03
- **last 7d activity**: {zero} commits
- **recent memory files**:
  - (none configured; set HARNESS_TEMPORAL_MEMORY_DIR to include memory mtimes)

**時系列 claim (= 「N 日前」 「半年来」 「1 年前」 「最近」 等) は必ず ground-truth (= git log / memory mtime / file ctime / 上記 anchor) で verify、 感覚 fabrication 禁止 (= memory feedback_temporal_claims_require_grounding)**

禁止語彙 default (= verification 通過しない限り使うな):
- 「半年来」「半年がかり」「1 年来」「久しぶり」「ここ最近」 等の漠然 expression
- 「N 日前」 等の具体数字も memory / git log での裏付け必須"""
        expected = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ctx}}
        self.assertEqual(result.stdout, (json.dumps(expected, ensure_ascii=False, indent=2) + "\n").encode())
        self.assertEqual(result.stderr, b"")

    def test_optional_memory_dir(self):
        mem = self.tmp / "memory"
        mem.mkdir()
        entry = mem / "feedback_example.md"
        entry.write_text("x\n")
        os.utime(entry, (86401, 86401))  # Jan 2 UTC, Jan 1 in EST.
        result = self.run_hook(self.repo, {"HARNESS_TEMPORAL_MEMORY_DIR": str(mem), "TZ": "EST5"})
        ctx = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("feedback_example (1970-01-01)", ctx)

    def test_non_git_dir_silent_skip(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        result = self.run_hook(outside)
        self.assertEqual(result.stdout, b"")


if __name__ == "__main__":
    unittest.main()
