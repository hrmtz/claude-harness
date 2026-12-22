#!/usr/bin/env python3
"""Deploy and restore every CLI's hook wiring in a scratch HOME (lightening plan, stage 1, check 5).

After a deploy the wiring read back from each CLI's real configuration equals
the expected wiring; after a restore it equals the saved one. Wiring is compared
as (event, matcher, command) counts. Claude, Kimi and Grok are deployed by their
own sync and installers. Codex and agy have no installer this test may run
(`codex plugin add` and `agy plugin install` need the real CLIs), so their
deploy is simulated by writing what those commands write: a new Codex plugin
cache generation for a new source version, and a converted agy plugin copy.
The Codex wiring is read the way Codex selects it: enabled plugins only, from
the generation named by the registered source's version.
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
sys.path.insert(0, str(Path(__file__).resolve().parent))
from isolation import VARS, assert_inside, scratch_env  # noqa: E402

LIFECYCLE = {"SessionStart", "SessionEnd", "Stop", "StopFailure", "UserPromptSubmit",
             "PreCompact", "PostCompact", "SubagentStart", "SubagentStop"}
MARKET = "claude-harness"
# docs/agy_hooks.md, Coverage: the converter imports these events and skips MCP tool patterns.
AGY_EVENTS = ("SessionStart", "PreToolUse", "PostToolUse", "Stop")
AGY_PLUGINS = ("harness-core", "harness-rails")
# shortcut: agy does not document its converted manifest, so this fixture stores the
# converted registrations under its own name in the Claude shape; read agy's real file
# here if agy ever documents it.
AGY_MANIFEST = "agy-hooks.json"


def run(*args: str, cwd: Path, env: dict[str, str], code: int = 0) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    if result.returncode != code:
        raise AssertionError(f"{args!r} exited {result.returncode}, wanted {code}:\n{result.stdout}{result.stderr}")
    return result


class HookWiringStateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = root = Path(self.tmp.name).resolve()
        # Before anything runs: all four locations under root, in children and in this process.
        self.env = scratch_env(root)
        patcher = mock.patch.dict(os.environ, {k: self.env[k] for k in (*VARS, "HARNESS_TEST_ROOT")})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in VARS:
            assert_inside(os.environ[name], root)
        self.home = home = Path(self.env["HOME"])
        fake_bin = root / "bin"
        fake_bin.mkdir()
        for name in ("grok", "kimi", "codex", "agy"):
            (fake_bin / name).write_text("#!/bin/sh\nexit 0\n")
            (fake_bin / name).chmod(0o755)
        self.env["PATH"] = f"{fake_bin}:{os.environ['PATH']}"

        self.repo = repo = root / "repo"
        shutil.copytree(ROOT / "plugins", repo / "plugins", symlinks=True)
        shutil.copytree(ROOT / "scripts/lib", repo / "scripts/lib", symlinks=True)
        for name in ("sync_hooks_to_live.py", "check_hook_wiring_drift.py", "check_cross_cli_hooks.sh"):
            shutil.copy2(ROOT / "scripts" / name, repo / "scripts" / name)
        for name in ("install-kimi-hooks.sh", "install-grok-hooks.sh"):
            shutil.copy2(ROOT / name, repo / name)
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=Harness Test", "-c", "user.email=harness@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
        sys.path.insert(0, str(repo / "scripts/lib"))
        self.addCleanup(sys.path.remove, str(repo / "scripts/lib"))
        import hook_wiring_state
        self.state = hook_wiring_state

        (home / ".claude/hooks").mkdir(parents=True)
        self.external = {"matcher": "*", "hooks": [{"type": "command", "command": "/opt/tools/qwen4-auto --hook"}]}
        (home / ".claude/settings.json").write_text(json.dumps({"hooks": {"UserPromptSubmit": [self.external]}}))
        (home / ".kimi-code").mkdir()
        (home / ".kimi-code/config.toml").write_text(
            'default_model = "keep"\n[[hooks]]\nevent = "Notification"\ncommand = "printf kimi-user-owned-hook"\n')

        # Codex: every harness plugin with a Codex manifest is installed and enabled, and
        # its cache holds an older generation under the source's current version.
        self.codex_home = Path(self.env["CODEX_HOME"])
        self.codex_plugins = sorted(p.name for p in (repo / "plugins").glob("harness-*")
                                    if (p / ".codex-plugin/plugin.json").exists() and (p / "hooks/hooks.json").exists())
        self.assertIn("harness-core", self.codex_plugins)
        config = ['[[hooks.UserPromptSubmit]]', '[[hooks.UserPromptSubmit.hooks]]',
                  'type = "command"', 'command = "printf codex-user-owned-hook"']
        inventory = []
        for plugin in self.codex_plugins:
            config += [f'[plugins."{plugin}@{MARKET}"]', "enabled = true"]
            inventory.append({"plugin_id": f"{plugin}@{MARKET}", "marketplace": MARKET,
                              "plugin_name": plugin, "source_path": str(repo / "plugins" / plugin)})
            self.publish_generation(plugin, old=True)
        (self.codex_home / "config.toml").write_text("\n".join(config) + "\n")
        (self.codex_home / "plugins/harness-local-inventory.json").write_text(json.dumps(inventory))
        for plugin in AGY_PLUGINS:
            self.agy_install(plugin, old=True)

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return run("git", *args, cwd=self.repo, env={**self.env, "GIT_CONFIG_GLOBAL": os.devnull})

    def manifest(self, plugin: str, old: bool = False) -> dict:
        hooks = json.loads((self.repo / f"plugins/{plugin}/hooks/hooks.json").read_text())["hooks"]
        if old:  # an earlier manifest: the last block of the first event is not there yet
            event = next(iter(hooks))
            hooks = {**hooks, event: hooks[event][:-1]}
        return hooks

    def source_version(self, plugin: str) -> str:
        return json.loads((self.repo / f"plugins/{plugin}/.codex-plugin/plugin.json").read_text())["version"]

    def publish_generation(self, plugin: str, old: bool = False) -> None:
        """What codex-cache-safe publishes: a copy of the source under its version."""
        generation = self.codex_home / f"plugins/cache/{MARKET}/{plugin}/{self.source_version(plugin)}"
        shutil.copytree(self.repo / "plugins" / plugin, generation, symlinks=True)
        (generation / "hooks/hooks.json").write_text(json.dumps({"hooks": self.manifest(plugin, old)}))

    def agy_convert(self, hooks: dict) -> Counter:
        return Counter({(e, m, c.replace("${CLAUDE_PLUGIN_ROOT}", ".")): n
                        for (e, m, c), n in self.state._blocks(hooks).items()
                        if e in AGY_EVENTS and not m.startswith("mcp__")})

    def agy_install(self, plugin: str, old: bool = False) -> None:
        """What `agy plugin install` leaves: the hook files and a converted manifest."""
        copy = self.home / f".gemini/config/plugins/{plugin}"
        if copy.exists():
            assert_inside(copy, self.root)
            shutil.rmtree(copy)
        shutil.copytree(self.repo / f"plugins/{plugin}/hooks", copy / "hooks")
        (copy / "hooks/hooks.json").unlink()
        blocks: dict[str, list] = {}
        for (event, matcher, command), count in self.agy_convert(self.manifest(plugin, old)).items():
            blocks.setdefault(event, []).extend(
                [{"matcher": matcher, "hooks": [{"type": "command", "command": command}]}] * count)
        (copy / AGY_MANIFEST).write_text(json.dumps({"hooks": blocks}))

    def codex_wiring(self) -> Counter:
        """Codex's effective registrations: its config, plus each enabled plugin's selected generation."""
        import tomllib
        config = tomllib.loads((self.codex_home / "config.toml").read_text())
        found = self.state._blocks(config.get("hooks"))
        rows = json.loads((self.codex_home / "plugins/harness-local-inventory.json").read_text())
        for row in rows:
            if not config.get("plugins", {}).get(row["plugin_id"], {}).get("enabled"):
                continue
            version = json.loads((Path(row["source_path"]) / ".codex-plugin/plugin.json").read_text())["version"]
            generation = self.codex_home / "plugins/cache" / row["marketplace"] / row["plugin_name"] / version
            found += self.state._blocks(json.loads((generation / "hooks/hooks.json").read_text())["hooks"])
        return found

    def agy_wiring(self) -> Counter:
        found = Counter()
        for plugin in AGY_PLUGINS:
            path = self.home / f".gemini/config/plugins/{plugin}/{AGY_MANIFEST}"
            found += self.state._blocks(json.loads(path.read_text())["hooks"])
        return found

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
        found["codex effective"] = self.codex_wiring()
        found["agy effective"] = self.agy_wiring()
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

    def expected_codex(self) -> Counter:
        expected = Counter({("UserPromptSubmit", "", "printf codex-user-owned-hook"): 1})
        for plugin in self.codex_plugins:
            expected += self.state._blocks(self.manifest(plugin))
        return expected

    def expected_agy(self) -> Counter:
        return sum((self.agy_convert(self.manifest(p)) for p in AGY_PLUGINS), Counter())

    def test_check5_deploy_matches_expected_and_restore_matches_saved(self) -> None:
        tool = ["python3", str(self.repo / "scripts/lib/hook_wiring_state.py")]
        saved = self.root / "saved"
        run(*tool, "save", str(saved), cwd=self.repo, env=self.env)
        before = self.wiring()
        self.assertIsNone(before["grok/harness.json"])
        self.assertIsNone(before["harness-hooks-deployed.json"])
        self.assertNotEqual(before["codex effective"], self.expected_codex())
        self.assertNotEqual(before["agy effective"], self.expected_agy())

        run("python3", str(self.repo / "scripts/sync_hooks_to_live.py"), cwd=self.repo, env=self.env)
        run("bash", str(self.repo / "install-kimi-hooks.sh"), cwd=self.repo, env=self.env)
        run("bash", str(self.repo / "install-grok-hooks.sh"), cwd=self.repo, env=self.env)
        for plugin in self.codex_plugins:  # git pull of a new source version, then the launcher publishes it
            manifest = self.repo / f"plugins/{plugin}/.codex-plugin/plugin.json"
            manifest.write_text(manifest.read_text().replace(self.source_version(plugin),
                                                             self.source_version(plugin) + ".next"))
            self.publish_generation(plugin)
        for plugin in AGY_PLUGINS:
            self.agy_install(plugin)

        after = self.wiring()
        self.assertEqual(after["settings.json"], self.expected_claude())
        self.assertEqual(after["harness-hooks-deployed.json"], self.expected_claude() - Counter(
            {("UserPromptSubmit", "*", "/opt/tools/qwen4-auto --hook"): 1}))
        self.assertEqual(after["kimi/config.toml"], self.expected_kimi())
        self.assertEqual(after["grok/harness.json"], self.expected_grok())
        self.assertEqual(after["codex/config.toml"], before["codex/config.toml"])
        self.assertEqual(after["codex effective"], self.expected_codex())
        self.assertEqual(after["agy effective"], self.expected_agy())
        run("python3", str(self.repo / "scripts/check_hook_wiring_drift.py"),
            "--plugins", str(self.repo / "plugins"), cwd=self.repo, env=self.env)
        run("bash", str(self.repo / "scripts/check_cross_cli_hooks.sh"), "--live", cwd=self.repo, env=self.env)
        differs = run(*tool, "verify", str(saved), cwd=self.repo, env=self.env, code=1).stdout
        for name in ("settings.json", "hooks", "harness-hooks-deployed.json", "kimi/config.toml",
                     "grok/harness.json", "codex/plugins", "agy/harness-core", "agy/harness-rails"):
            self.assertIn(f"DIFFERS {name}:", differs)
        self.assertNotIn("qwen4-auto", differs)

        run(*tool, "restore", str(saved), cwd=self.repo, env=self.env)
        self.git("checkout", "--", "plugins")  # the source goes back with the cache
        self.assertEqual(self.wiring(), before)
        run(*tool, "verify", str(saved), cwd=self.repo, env=self.env)
        self.assertEqual(len(list((self.home / "sanada_backup_persistent").glob("hook_wiring_restore_*"))), 1)

    def test_restore_writes_settings_through_a_link(self) -> None:
        target = self.home / "dotfiles/settings.json"
        target.parent.mkdir()
        settings = self.home / ".claude/settings.json"
        shutil.move(settings, target)
        settings.symlink_to(target)
        saved = self.state.save(self.root / "saved", self.state.CLAUDE_ITEMS)
        before = target.read_bytes()
        target.write_text("{}")
        self.state.restore(saved, self.root / "safety")
        self.assertTrue(settings.is_symlink())
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual((self.root / "safety/settings.json").read_text(), "{}")

    def test_finding8_a_failed_restore_puts_the_replaced_state_back(self) -> None:
        run("python3", str(self.repo / "scripts/sync_hooks_to_live.py"), cwd=self.repo, env=self.env)
        saved = self.state.save(self.root / "saved", self.state.CLAUDE_ITEMS)
        settings = self.home / ".claude/settings.json"
        record = self.home / ".claude" / self.state.RECORD_NAME
        settings.write_text('{"hooks": {}}')
        record.write_text('{"version": 1, "registrations": []}')
        current = (settings.read_bytes(), record.read_bytes())
        real_replace, failed = os.replace, []

        def replace_failing_once(src, dst):
            if Path(dst).name == self.state.RECORD_NAME and not failed:
                failed.append(dst)
                raise OSError("simulated full disk")
            return real_replace(src, dst)

        with mock.patch.object(self.state.os, "replace", replace_failing_once), self.assertRaises(OSError):
            self.state.restore(saved, self.root / "safety")
        self.assertEqual((settings.read_bytes(), record.read_bytes()), current)

    def test_finding11_linked_hooks_directory(self) -> None:
        hooks = self.home / ".claude/hooks"
        target = self.home / "dotfiles/hooks"
        target.parent.mkdir()
        shutil.move(hooks, target)
        hooks.symlink_to(target, target_is_directory=True)
        run("python3", str(self.repo / "scripts/sync_hooks_to_live.py"), cwd=self.repo, env=self.env)
        saved = self.state.save(self.root / "saved", self.state.CLAUDE_ITEMS)
        guard = target / "bash_command_guard.sh"
        content = guard.read_bytes()
        guard.write_text("changed\n")
        self.assertIn("hooks", self.state.differences(saved))
        self.state.restore(saved, self.root / "safety")
        self.assertTrue(hooks.is_symlink())
        self.assertEqual(guard.read_bytes(), content)
        self.assertEqual(self.state.differences(saved), {})

    def test_finding10_scripts_start_without_tomllib(self) -> None:
        for script in ("sync_hooks_to_live.py", "check_hook_wiring_drift.py"):
            with self.subTest(script=script):
                code = ("import runpy, sys; sys.modules['tomllib'] = None; "
                        f"sys.argv = [{script!r}, '--help']; "
                        f"runpy.run_path({str(self.repo / 'scripts' / script)!r}, run_name='__main__')")
                result = subprocess.run([sys.executable, "-c", code], env=self.env, cwd=self.repo,
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage", result.stdout)


if __name__ == "__main__":
    unittest.main()
