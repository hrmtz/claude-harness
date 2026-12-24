#!/usr/bin/env python3
"""The agy drift check and its place in the nightly runner (gh #407)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "scripts/check_agy_plugin_drift.py"
RUNNER = ROOT / "scripts/run_hook_wiring_drift_cron.sh"


class AgyPluginDriftTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.home.mkdir()

    def install(self, plugin: str, convert: bool = False) -> Path:
        """Copy real hooks the way agy 1.6.2 does. A native plugin (root
        hooks.json) keeps both files and reads only the root one; a converted
        plugin drops hooks/hooks.json and gets a converted root file."""
        hooks = self.home / ".gemini/config/plugins" / plugin / "hooks"
        shutil.copytree(ROOT / "plugins" / plugin / "hooks", hooks,
                        ignore=shutil.ignore_patterns("__pycache__"))
        native = ROOT / "plugins" / plugin / "hooks.json"
        if native.is_file() and not convert:
            shutil.copy(native, hooks.parent)
        else:
            (hooks / "hooks.json").unlink()
            (hooks.parent / "hooks.json").write_text("{}")
        if plugin == "harness-core":
            (hooks.parent / "bin").mkdir()
            shutil.copy(native.parent / "bin/harness_hook_size_gate.py", hooks.parent / "bin")
        (hooks / "__pycache__").mkdir()
        (hooks / "__pycache__/lib.pyc").write_bytes(b"cache")
        return hooks

    def check(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CHECKER), *args], env={**os.environ, "HOME": str(self.home)},
            capture_output=True, text=True, check=False,
        )

    def test_not_installed_is_silent(self) -> None:
        result = self.check()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_fresh_install_is_in_sync(self) -> None:
        self.install("harness-core")
        self.install("harness-rails")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("IN SYNC"), 2)

    def test_changed_missing_and_retired_hooks_are_drift(self) -> None:
        core = self.install("harness-core")
        self.install("harness-rails")
        (core / "lib.sh").write_text("# old\n")
        (core / "bash_command_guard.sh").unlink()
        (core / "retired.sh").write_text("exit 0\n")
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("lib.sh (differs)", result.stdout)
        self.assertIn("bash_command_guard.sh (missing)", result.stdout)
        self.assertIn("retired.sh (removed from checkout)", result.stdout)
        self.assertIn("agy harness-rails: IN SYNC", result.stdout)

    def test_copy_converted_before_the_native_manifest_is_drift(self) -> None:
        self.install("harness-core", convert=True)
        self.install("harness-rails", convert=True)
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("/hooks.json (differs)"), 2)

    def test_missing_size_limits_are_drift(self) -> None:
        hooks = self.install("harness-core")
        (hooks.parent / "bin/harness_hook_size_gate.py").unlink()
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("/bin/harness_hook_size_gate.py (missing)", result.stdout)

    def test_installed_plugin_without_hooks_is_drift(self) -> None:
        shutil.rmtree(self.install("harness-core"))
        self.assertEqual(self.check().returncode, 1)

    def test_broken_checkout_is_an_error(self) -> None:
        self.install("harness-core")
        result = self.check("--plugins", str(self.root / "absent"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("AGY PLUGIN CHECK ERROR", result.stderr)

    def test_runner_reports_both_checks(self) -> None:
        scripts = self.root / "repo/scripts"
        scripts.mkdir(parents=True)
        posts = self.root / "posts"
        bot = self.home / ".local/bin/discord-bot"
        bot.parent.mkdir(parents=True)
        bot.write_text(f'#!/bin/sh\nprintf "%s\\n" "$3" >> "{posts}"\n')
        bot.chmod(0o755)
        for wiring, agy, expected, messages in (
            (0, 0, 0, []),
            (0, 1, 1, ["agy plugin hooks DRIFT"]),
            (1, 0, 1, ["hook wiring DRIFT"]),
            (1, 2, 2, ["hook wiring DRIFT", "agy plugin hooks checker ERROR"]),
            (2, 1, 2, ["hook wiring checker ERROR", "agy plugin hooks DRIFT"]),
        ):
            with self.subTest(wiring=wiring, agy=agy):
                posts.write_text("")
                (scripts / "check_hook_wiring_drift.py").write_text(f"raise SystemExit({wiring})")
                (scripts / CHECKER.name).write_text(f"raise SystemExit({agy})")
                env = {k: v for k, v in os.environ.items() if not k.startswith("HARNESS_")}
                result = subprocess.run(
                    ["bash", str(RUNNER)], capture_output=True, text=True, check=False,
                    env={**env, "HOME": str(self.home), "HARNESS_REPO": str(scripts.parent)},
                )
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                sent = posts.read_text().splitlines()
                self.assertEqual(len(sent), len(messages), sent)
                for line, message in zip(sent, messages):
                    self.assertIn(message, line)


if __name__ == "__main__":
    unittest.main()
