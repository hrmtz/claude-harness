#!/usr/bin/env python3
"""Codex live drift check: native plugins only, no legacy inline block.

Codex loads every harness hook from the native plugins' hooks/hooks.json. The
retired install-codex-hooks.sh wrote a marker-bounded block into
~/.codex/config.toml; a block left behind runs each hook a second time, so the
checker reports it and points at uninstall-codex-hooks.sh.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "scripts/check_cross_cli_hooks.sh"
BEGIN = "# BEGIN claude-harness managed hooks"
END = "# END claude-harness managed hooks"


class CodexLegacyBlockCheckTest(unittest.TestCase):
    def run_check(self, config_text: str | None) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            if config_text is not None:
                config = home / ".codex/config.toml"
                config.parent.mkdir(parents=True)
                config.write_text(config_text)
            env = dict(os.environ, HOME=str(home), KIMI_CODE_HOME=str(home / ".kimi-code"))
            return subprocess.run(
                ["bash", str(CHECK), "--live"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
            )

    def test_native_only_config_is_in_sync(self):
        result = self.run_check(
            'model = "gpt-5"\n'
            '[plugins."harness-core@claude-harness"]\n'
            "enabled = true\n"
            "[[hooks.UserPromptSubmit]]\n"
            "[[hooks.UserPromptSubmit.hooks]]\n"
            'type = "command"\n'
            'command = "printf user-owned-hook"\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("DRIFT:", result.stderr)

    def test_leftover_legacy_block_is_drift(self):
        result = self.run_check(
            'model = "gpt-5"\n'
            f"{BEGIN}\n"
            "[[hooks.Stop]]\n"
            "[[hooks.Stop.hooks]]\n"
            'type = "command"\n'
            'command = "bash /old/plugins/harness-core/hooks/stall_autocontinue.sh"\n'
            f"{END}\n"
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("uninstall-codex-hooks.sh", result.stderr)

    def test_pre_marker_harness_hook_is_drift(self):
        result = self.run_check(
            "[[hooks.Stop]]\n"
            "[[hooks.Stop.hooks]]\n"
            'command = "bash /old/plugins/harness-core/hooks/stall_autocontinue.sh"\n'
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("uninstall-codex-hooks.sh", result.stderr)

    def test_unknown_harness_hook_warns_without_drift(self):
        # A user's own hook that calls a harness script is not the installer's.
        result = self.run_check(
            "[[hooks.Stop]]\n"
            "[[hooks.Stop.hooks]]\n"
            'command = "bash /old/plugins/harness-core/hooks/stall_autocontinue.sh; say done"\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not a known installer registration", result.stdout)

    def test_unbalanced_marker_is_drift(self):
        result = self.run_check(f'model = "gpt-5"\n{BEGIN}\n')
        self.assertEqual(result.returncode, 1)
        self.assertIn("uninstall-codex-hooks.sh", result.stderr)

    def test_missing_config_is_skipped(self):
        result = self.run_check(None)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(".codex/config.toml not present", result.stdout)


class UninstallCodexHooksTest(unittest.TestCase):
    """uninstall-codex-hooks.sh removes both legacy shapes, backs up first."""

    def test_removes_marked_and_pre_marker_hooks_keeping_others(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            config = home / ".codex/config.toml"
            config.parent.mkdir(parents=True)
            original = (
                'model = "gpt-5"\n'
                "[[hooks.Stop]]\n[[hooks.Stop.hooks]]\n"
                'command = "bash /old/plugins/harness-core/hooks/stall_autocontinue.sh"\n'
                "[[hooks.Stop]]\n[[hooks.Stop.hooks]]\n"
                'command = "printf user-owned-hook"\n'
                "[hooks.state]\n"
                'trusted = "keep"\n'
                f"{BEGIN}\n[[hooks.PostToolUse]]\n[[hooks.PostToolUse.hooks]]\n"
                'command = "bash /old/plugins/harness-core/hooks/credential_scrub.sh"\n'
                f"{END}\n"
            )
            config.write_text(original)
            fake_bin = home / "bin"
            fake_bin.mkdir()
            (fake_bin / "codex").write_text("#!/bin/sh\nexit 0\n")
            (fake_bin / "codex").chmod(0o755)
            env = dict(os.environ, HOME=str(home), PATH=f"{fake_bin}:{os.environ['PATH']}")
            result = subprocess.run(
                ["bash", str(ROOT / "uninstall-codex-hooks.sh")],
                env=env, text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            cleaned = config.read_text()
            self.assertNotIn("/plugins/harness-core/hooks/", cleaned)
            self.assertNotIn(BEGIN, cleaned)
            self.assertIn("printf user-owned-hook", cleaned)
            self.assertIn('trusted = "keep"', cleaned)
            backups = list((home / "sanada_backup_persistent").glob("codex_hooks_uninstall_*/config.toml"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(), original)


if __name__ == "__main__":
    unittest.main()
