#!/usr/bin/env python3
"""Dry-run must name the tree it read, and --source must not deploy (gh #836).

A worktree at a newer commit used to print the primary checkout's plan with
no hint of which tree was read. These cases copy the script into a temp
repo and a temp HOME. They must not touch the live ~/.claude tree.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "sync_hooks_to_live.py"


def git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, cwd=cwd, check=False, capture_output=True, text=True)
    if result.returncode:
        raise AssertionError(f"{args!r} failed ({result.returncode}): {result.stdout}{result.stderr}")
    return result


def commit_all(cwd: Path, message: str) -> str:
    git("git", "add", ".", cwd=cwd)
    git(
        "git", "-c", "user.name=Harness Test", "-c", "user.email=harness@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", message, cwd=cwd,
    )
    return git("git", "rev-parse", "HEAD", cwd=cwd).stdout.strip()


class PredictSourceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="sync836-")
        self.root = Path(self.tmp.name)
        self.primary = self.root / "primary"
        self.linked = self.root / "linked"
        self.home = self.root / "home"
        self._repo()
        self._home()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _repo(self) -> None:
        hooks = self.primary / "plugins/harness-core/hooks"
        hooks.mkdir(parents=True)
        (hooks / "portable.sh").write_text("# portable\n", encoding="utf-8")
        (self.primary / "plugins/harness-core/lib").mkdir(parents=True)
        shutil.copy2(self.primary / "plugins/harness-core/hooks/portable.sh",
                     self.primary / "plugins/harness-core/lib/portable.sh")
        entry = self.primary / "plugins/harness-core/bin/install-cache-safe-entrypoints"
        entry.parent.mkdir(parents=True)
        entry.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        entry.chmod(0o755)
        self._hooks(self.primary, "echo primary-marker")
        script = self.primary / "scripts" / SCRIPT.name
        script.parent.mkdir(parents=True)
        shutil.copy2(SCRIPT, script)
        git("git", "init", "-q", cwd=self.primary)
        git("git", "switch", "-q", "-c", "fixture", cwd=self.primary)
        self.primary_sha = commit_all(self.primary, "primary")
        git("git", "worktree", "add", "-q", "-b", "linked", str(self.linked), cwd=self.primary)
        self._hooks(
            self.linked,
            '"${CLAUDE_PLUGIN_ROOT}/bin/install-cache-safe-entrypoints"',
        )
        self.linked_sha = commit_all(self.linked, "linked")
        self.entrypoint = entry.resolve()

    def _hooks(self, repo: Path, command: str) -> None:
        path = repo / "plugins/harness-core/hooks/hooks.json"
        path.write_text(json.dumps({
            "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command}]}]}
        }), encoding="utf-8")

    def _home(self) -> None:
        live = self.home / ".claude"
        (live / "hooks").mkdir(parents=True)
        self.settings = live / "settings.json"
        self.before = b'{"hooks": {}, "sentinel": "untouched"}'
        self.settings.write_bytes(self.before)

    def _run(self, script: Path, *args: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "HOME": str(self.home), "PYTHONPYCACHEPREFIX": str(self.home / "pycache")}
        return subprocess.run(
            [sys.executable, str(script), *args],
            env=env, check=False, capture_output=True, text=True,
        )

    def _unchanged(self) -> None:
        self.assertEqual(self.settings.read_bytes(), self.before)
        self.assertFalse((self.home / "sanada_backup_persistent").exists())

    def test_worktree_dry_run_names_the_primary_tree(self) -> None:
        result = self._run(self.linked / "scripts" / SCRIPT.name, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self._unchanged()
        self.assertIn(f"source-tree: {self.primary.resolve()}", result.stdout)
        self.assertIn(f"source-commit: {self.primary_sha}", result.stdout)
        self.assertNotIn(f"source-commit: {self.linked_sha}", result.stdout)
        planned = [line for line in result.stdout.splitlines() if line.startswith("planned ")]
        self.assertTrue(any("primary-marker" in line for line in planned), result.stdout)
        self.assertFalse(any(str(self.linked.resolve()) in line for line in planned), planned)

    def test_source_dry_run_reads_that_commit_and_stamps_primary_paths(self) -> None:
        result = self._run(
            self.primary / "scripts" / SCRIPT.name,
            "--dry-run", "--source", str(self.linked),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self._unchanged()
        self.assertIn(f"source-tree: {self.linked.resolve()}", result.stdout)
        self.assertIn(f"source-commit: {self.linked_sha}", result.stdout)
        self.assertIn("source-dirty: 0", result.stdout)
        planned = [line for line in result.stdout.splitlines() if line.startswith("planned ")]
        self.assertTrue(any(str(self.entrypoint) in line for line in planned), result.stdout)
        self.assertFalse(any("primary-marker" in line for line in planned), planned)
        self.assertFalse(any(str(self.linked.resolve()) in line for line in planned), planned)

    def test_source_without_dry_run_is_refused(self) -> None:
        result = self._run(self.primary / "scripts" / SCRIPT.name, "--source", str(self.linked))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("requires --dry-run", result.stderr)
        self._unchanged()

    def test_source_flag_does_not_swallow_the_next_flag(self) -> None:
        result = self._run(self.primary / "scripts" / SCRIPT.name, "--source", "--dry-run")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("requires a directory", result.stderr)
        self._unchanged()

    def test_dirty_source_is_named(self) -> None:
        marker = self.linked / "plugins/harness-core/hooks/hooks.json"
        marker.write_text(marker.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        result = self._run(
            self.primary / "scripts" / SCRIPT.name,
            "--source", str(self.linked), "--dry-run",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("source-dirty: 1", result.stdout)
        self._unchanged()


if __name__ == "__main__":
    unittest.main()
