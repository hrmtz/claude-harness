#!/usr/bin/env python3
"""Deploy and restore every CLI's hook wiring in a scratch HOME (lightening plan, stage 1, check 5).

After a deploy the wiring read back from each CLI's real configuration equals
the expected wiring; after a restore it equals the saved one. Wiring is compared
as (event, matcher, command) counts. Claude, Kimi and Grok are deployed by their
own sync and installers. Codex and agy have no installer this test may run
(`codex plugin add` and `agy plugin install` need the real CLIs), so their
deploy is simulated by writing what those commands write: a new Codex plugin
cache generation and a changed agy plugin copy.
"""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
LIFECYCLE = {"SessionStart", "SessionEnd", "Stop", "StopFailure", "UserPromptSubmit",
             "PreCompact", "PostCompact", "SubagentStart", "SubagentStop"}


def run(*args: str, cwd: Path, env: dict[str, str], code: int = 0) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    if result.returncode != code:
        raise AssertionError(f"{args!r} exited {result.returncode}, wanted {code}:\n{result.stdout}{result.stderr}")
    return result


class HookWiringStateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.repo = repo = root / "repo"
        shutil.copytree(ROOT / "plugins", repo / "plugins", symlinks=True)
        shutil.copytree(ROOT / "scripts/lib", repo / "scripts/lib", symlinks=True)
        for name in ("sync_hooks_to_live.py", "check_hook_wiring_drift.py", "check_cross_cli_hooks.sh"):
            shutil.copy2(ROOT / "scripts" / name, repo / "scripts" / name)
        for name in ("install-kimi-hooks.sh", "install-grok-hooks.sh"):
            shutil.copy2(ROOT / name, repo / name)
        git_env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}
        run("git", "init", "-q", cwd=repo, env=git_env)
        run("git", "add", ".", cwd=repo, env=git_env)
        run("git", "-c", "user.name=Harness Test", "-c", "user.email=harness@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "fixture", cwd=repo, env=git_env)
        sys.path.insert(0, str(repo / "scripts/lib"))
        self.addCleanup(sys.path.remove, str(repo / "scripts/lib"))
        import hook_wiring_state
        self.state = hook_wiring_state

        self.home = home = root / "home"
        fake_bin = root / "bin"
        fake_bin.mkdir()
        for name in ("grok", "kimi", "codex", "agy"):
            (fake_bin / name).write_text("#!/bin/sh\nexit 0\n")
            (fake_bin / name).chmod(0o755)
        self.env = {**os.environ, "HOME": str(home), "PATH": f"{fake_bin}:{os.environ['PATH']}"}
        for name in ("KIMI_CODE_HOME", "CODEX_HOME"):
            self.env.pop(name, None)
        # In-process reads resolve paths from the environment too: never the real HOME.
        patcher = mock.patch.dict(os.environ, {"HOME": str(home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("KIMI_CODE_HOME", "CODEX_HOME"):
            os.environ.pop(name, None)

        (home / ".claude/hooks").mkdir(parents=True)
        self.external = {"matcher": "*", "hooks": [{"type": "command", "command": "/opt/tools/qwen4-auto --hook"}]}
        (home / ".claude/settings.json").write_text(json.dumps({"hooks": {"UserPromptSubmit": [self.external]}}))
        (home / ".kimi-code").mkdir()
        (home / ".kimi-code/config.toml").write_text(
            'default_model = "keep"\n[[hooks]]\nevent = "Notification"\ncommand = "printf kimi-user-owned-hook"\n')
        (home / ".codex").mkdir()
        (home / ".codex/config.toml").write_text(
            '[[hooks.UserPromptSubmit]]\n[[hooks.UserPromptSubmit.hooks]]\n'
            'type = "command"\ncommand = "printf codex-user-owned-hook"\n')
        self.codex_cache = home / ".codex/plugins/cache/claude-harness/harness-core"
        shutil.copytree(repo / "plugins/harness-core/hooks", self.codex_cache / "0.1/hooks")
        for plugin in ("harness-core", "harness-rails"):
            shutil.copytree(repo / f"plugins/{plugin}/hooks", home / f".gemini/config/plugins/{plugin}/hooks")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def wiring(self) -> dict[str, object]:
        """Read every item back from its real location: registrations, or file trees."""
        found = {}
        for name, path in self.state.items().items():
            if not path.exists():
                found[name] = None
            elif path.is_dir():
                found[name] = self.state._tree(path)
            else:
                found[name] = self.state.registrations(name, path)
        return found

    def expected_claude(self) -> Counter:
        expected = Counter({("UserPromptSubmit", "*", "/opt/tools/qwen4-auto --hook"): 1})
        for manifest in self.repo.glob("plugins/harness-*/hooks/hooks.json"):
            for (event, matcher, command), count in self.state._blocks(json.loads(manifest.read_text())["hooks"]).items():
                command = command.replace("${CLAUDE_PLUGIN_ROOT}/hooks/", f"{self.home}/.claude/hooks/")
                expected[event, matcher, command.replace("${CLAUDE_PLUGIN_ROOT}/", f"{manifest.parent.parent}/")] += count
        return expected

    def expected_kimi(self) -> Counter:
        import render_kimi_hooks
        expected = Counter({("Notification", "", "printf kimi-user-owned-hook"): 1})
        for hook in render_kimi_hooks.entries(self.repo / "plugins/cross_cli_hooks.json", self.repo):
            expected[hook["event"], hook["matcher"] or "", hook["command"]] += 1
        return expected

    def expected_grok(self) -> Counter:
        import chassis_stamp
        import cross_cli_externals
        overlay = self.repo / "plugins/cross_cli_hooks.json"
        plugins = self.repo / "plugins"
        expected = Counter()
        for hook in json.loads(overlay.read_text())["grok"]["hooks"]:
            plugin, name = hook.split("/")[0], hook.split()[0].rsplit("/", 1)[1]
            manifest = json.loads((plugins / plugin / "hooks/hooks.json").read_text())["hooks"]
            # The installer keeps the last registration of a hook.
            event, matcher = [(e, m) for (e, m, c) in self.state._blocks(manifest) if f"/hooks/{name}" in c][-1]
            runner = "python3" if name.endswith(".py") else "bash"
            command = chassis_stamp.stamp(f"{runner} {plugins}/{hook}", "grok")
            expected[event, "" if event in LIFECYCLE else matcher, command] += 1
        for ext in cross_cli_externals.resolve(str(overlay), "grok", str(self.repo)):
            matcher = "" if ext["event"] in LIFECYCLE else ext["matcher"] or ""
            expected[ext["event"], matcher, chassis_stamp.stamp(ext["command"], "grok")] += 1
        return expected

    def test_check5_deploy_matches_expected_and_restore_matches_saved(self) -> None:
        tool = ["python3", str(self.repo / "scripts/lib/hook_wiring_state.py")]
        saved = self.home / "saved"
        run(*tool, "save", str(saved), cwd=self.repo, env=self.env)
        before = self.wiring()
        self.assertIsNone(before["grok/harness.json"])
        self.assertIsNone(before["harness-hooks-deployed.json"])

        run("python3", str(self.repo / "scripts/sync_hooks_to_live.py"), cwd=self.repo, env=self.env)
        run("bash", str(self.repo / "install-kimi-hooks.sh"), cwd=self.repo, env=self.env)
        run("bash", str(self.repo / "install-grok-hooks.sh"), cwd=self.repo, env=self.env)
        shutil.copytree(self.codex_cache / "0.1", self.codex_cache / "0.2")
        agy_hook = self.home / ".gemini/config/plugins/harness-core/hooks/bash_command_guard.sh"
        agy_hook.write_text(agy_hook.read_text() + "\n# reinstalled\n")

        after = self.wiring()
        self.assertEqual(after["settings.json"], self.expected_claude())
        self.assertEqual(after["harness-hooks-deployed.json"], self.expected_claude() - Counter(
            {("UserPromptSubmit", "*", "/opt/tools/qwen4-auto --hook"): 1}))
        self.assertEqual(after["kimi/config.toml"], self.expected_kimi())
        self.assertEqual(after["grok/harness.json"], self.expected_grok())
        self.assertEqual(after["codex/config.toml"], before["codex/config.toml"])
        manifest = json.loads((self.repo / "plugins/harness-core/hooks/hooks.json").read_text())["hooks"]
        generation = self.state._blocks(json.loads(
            (self.codex_cache / "0.2/hooks/hooks.json").read_text())["hooks"])
        self.assertEqual(generation, self.state._blocks(manifest))
        self.assertNotEqual(after["agy/harness-core"], before["agy/harness-core"])
        run("python3", str(self.repo / "scripts/check_hook_wiring_drift.py"),
            "--plugins", str(self.repo / "plugins"), cwd=self.repo, env=self.env)
        run("bash", str(self.repo / "scripts/check_cross_cli_hooks.sh"), "--live", cwd=self.repo, env=self.env)
        differs = run(*tool, "verify", str(saved), cwd=self.repo, env=self.env, code=1).stdout
        for name in ("settings.json", "hooks", "harness-hooks-deployed.json", "kimi/config.toml",
                     "grok/harness.json", "codex/plugins", "agy/harness-core"):
            self.assertIn(f"DIFFERS {name}:", differs)
        self.assertNotIn("qwen4-auto", differs)

        run(*tool, "restore", str(saved), cwd=self.repo, env=self.env)
        self.assertEqual(self.wiring(), before)
        run(*tool, "verify", str(saved), cwd=self.repo, env=self.env)
        self.assertEqual(len(list((self.home / "sanada_backup_persistent").glob("hook_wiring_restore_*"))), 1)

    def test_restore_writes_settings_through_a_link(self) -> None:
        target = self.home / "dotfiles/settings.json"
        target.parent.mkdir()
        settings = self.home / ".claude/settings.json"
        shutil.move(settings, target)
        settings.symlink_to(target)
        saved = self.state.save(self.home / "saved", self.state.CLAUDE_ITEMS)
        before = target.read_bytes()
        target.write_text("{}")
        self.state.restore(saved, self.home / "safety")
        self.assertTrue(settings.is_symlink())
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual((self.home / "safety/settings.json").read_text(), "{}")


if __name__ == "__main__":
    unittest.main()
