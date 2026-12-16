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

    def test_unbalanced_marker_is_drift(self):
        result = self.run_check(f'model = "gpt-5"\n{BEGIN}\n')
        self.assertEqual(result.returncode, 1)
        self.assertIn("uninstall-codex-hooks.sh", result.stderr)

    def test_missing_config_is_skipped(self):
        result = self.run_check(None)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(".codex/config.toml not present", result.stdout)


if __name__ == "__main__":
    unittest.main()
