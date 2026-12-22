#!/usr/bin/env python3
"""Deploy and restore every CLI's hook wiring in a scratch HOME (lightening plan, stage 1, check 5).

After a deploy the wiring read back from each CLI's real configuration equals
the expected wiring; after a restore it equals the saved one. Wiring is compared
as (event, matcher, command) counts. Claude, Kimi and Grok are deployed by their
own sync and installers. Codex and agy have no installer this test may run
(`codex plugin add` and `agy plugin install` need the real CLIs), so their
deploy is simulated by writing what those commands write: a new Codex plugin
cache generation for a new source version, and a converted agy plugin copy.
The Codex wiring is read the way Codex selects it: nothing unless the hooks
feature is on, then each plugin that is enabled in the config and reported
installed and enabled by `codex plugin list` (a fake CLI here), from the cache
generation of the version Codex reports. The agy wiring is compared with a
table written by hand from docs/agy_hooks.md, not with the converter the
fixture uses; update AGY_EXPECTED when a manifest changes.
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
from isolation import VARS, IsolatedTestCase, assert_inside, scratch_env  # noqa: E402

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
# What the converted commands look like, written by hand from the manifests: {name} is the hook
# file and {plugin} its plugin; the converter turns ${CLAUDE_PLUGIN_ROOT} into ".".
GATE = ('test -z "${ANTIGRAVITY_CONVERSATION_ID:-}" && test -x "${HOME}/.local/bin/harness-hook" && '
        'grep -Fqx \'# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1\' "${HOME}/.local/bin/harness-hook" 2>/dev/null || ')
AGY_COMMANDS = {
    "T1": '"./bin/{name}"',
    "T2": GATE + 'exec bash "./hooks/{name}"; exec "${HOME}/.local/bin/harness-hook" {plugin} hooks/{name}',
    "T3": GATE + 'exec python3 "./hooks/{name}"; exec "${HOME}/.local/bin/harness-hook" {plugin} hooks/{name}',
    "T4": GATE + '{ python3 "./hooks/{name}" 2>/dev/null || exit 0; exit 0; }; '
                 '"${HOME}/.local/bin/harness-hook" {plugin} hooks/{name} 2>/dev/null || exit 0',
    "T5": GATE + '{ python3 "./hooks/{name}" --hook 2>/dev/null || exit 0; exit 0; }; '
                 '"${HOME}/.local/bin/harness-hook" {plugin} hooks/{name} --hook 2>/dev/null || exit 0',
    "T6": GATE + '{ python3 "./hooks/{name}" || exit 0; exit 0; }; '
                 '"${HOME}/.local/bin/harness-hook" {plugin} hooks/{name} || exit 0',
}
# plugin, event, matcher, hook, command shape: what agy should run, written by hand from the manifests
# and the converter's documented coverage (SessionStart, PreToolUse, PostToolUse, Stop; no mcp__ pattern).
AGY_EXPECTED = """
harness-core SessionStart - codex_hippocampus_session_start.sh T2
harness-core SessionStart - context_lifecycle.py T3
harness-core SessionStart - ghost_inject.sh T2
harness-core SessionStart - install-cache-safe-entrypoints T1
harness-core SessionStart - recent_topics_inject.sh T2
harness-core SessionStart - temporal_anchor.sh T2
harness-core SessionStart - tmux_hyperlink_guard.sh T2
harness-core SessionStart - tmux_self_name.sh T2
harness-core PreToolUse * fabricated_user_turn_guard.py T4
harness-core PreToolUse Bash bash_command_guard.sh T2
harness-core PreToolUse Bash branch_policy_guard.sh T2
harness-core PreToolUse Bash fat_output_advisor.sh T2
harness-core PreToolUse Bash long_task_advisor.sh T2
harness-core PreToolUse Bash pg_rotation_propagation_guard.sh T2
harness-core PreToolUse Bash sanada_autobackup.sh T2
harness-core PreToolUse Bash subaruedit_hex_codec_guard.py T3
harness-core PreToolUse Read|Grep credential_file_read_guard.sh T2
harness-core PreToolUse Write|Edit|apply_patch check_early_check_timer.sh T2
harness-core PreToolUse Write|Edit|apply_patch check_psycopg_placeholders.sh T2
harness-core PreToolUse Write|Edit|apply_patch check_zsh_reserved_vars.sh T2
harness-core PreToolUse Write|Edit|apply_patch negative_claim_advisor.sh T2
harness-core PostToolUse - context_lifecycle.py T3
harness-core PostToolUse * fabricated_user_turn_guard.py T4
harness-core PostToolUse Bash|Grep|Task|Agent|WebFetch|mcp__.* credential_value_scrub.sh T2
harness-core PostToolUse Bash|Read|Grep|Edit|Write|Task|Agent|WebFetch|mcp__.* credential_scrub.sh T2
harness-core Stop - context_lifecycle.py T3
harness-core Stop - fabricated_user_turn_advisor.py T4
harness-core Stop - japanese_reply_gate.py T4
harness-core Stop - sr_depth_gate.py T5
harness-core Stop - stall_autocontinue.sh T2
harness-rails PreToolUse Bash phase_review_gate.sh T2
harness-rails PreToolUse Bash pipeline_preflight_gate.sh T2
harness-rails PreToolUse Write|Edit|apply_patch ssh_fanout_canonical_check.sh T2
harness-rails PostToolUse Bash self_check_reminder.sh T2
harness-rails PostToolUse Bash vastai_create_followup_check.sh T2
harness-rails PostToolUse Bash versioning_autorun.py T6
"""
# event, matcher, runner, script: what install-kimi-hooks.sh should write, by hand from the overlay.
KIMI_EXPECTED = """
PreToolUse Bash bash harness-core/hooks/sanada_autobackup.sh 12
PreToolUse Bash bash harness-core/hooks/bash_command_guard.sh 5
PreToolUse Bash bash harness-core/hooks/branch_policy_guard.sh 5
PreToolUse Bash bash harness-core/hooks/pg_rotation_propagation_guard.sh 5
PreToolUse Bash bash harness-rails/hooks/pipeline_preflight_gate.sh 5
PreToolUse Bash bash harness-rails/hooks/phase_review_gate.sh 5
PreToolUse Bash bash harness-core/hooks/long_task_advisor.sh 5
PreToolUse Read|Grep bash harness-core/hooks/credential_file_read_guard.sh 5
PreToolUse mcp__.*__(read_file|read_text_file|get_file)$ bash harness-core/hooks/credential_file_read_guard.sh 5
PreToolUse Write|Edit|apply_patch bash harness-core/hooks/check_zsh_reserved_vars.sh 5
PreToolUse Write|Edit|apply_patch bash harness-core/hooks/check_early_check_timer.sh 5
PostToolUse Bash|Grep|Task|Agent|WebFetch|mcp__.* bash harness-core/hooks/credential_value_scrub.sh 10
PostToolUse Bash|Read|Grep|Edit|Write|Task|Agent|WebFetch|mcp__.* bash harness-core/hooks/credential_scrub.sh 30
UserPromptSubmit - bash harness-core/hooks/admission_reminder.sh 5
UserPromptSubmit - python3 harness-core/hooks/secret_delivery_prompt.py 5
UserPromptSubmit - bash harness-core/hooks/code_review_suggest.sh 5
"""
CODEX_LIST = "plugins/fake-codex-plugin-list.json"  # what the fake `codex plugin list` prints


def run(*args: str, cwd: Path, env: dict[str, str], code: int = 0) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    if result.returncode != code:
        raise AssertionError(f"{args!r} exited {result.returncode}, wanted {code}:\n{result.stdout}{result.stderr}")
    return result


class HookWiringStateTest(IsolatedTestCase):
    def setUp(self) -> None:
        super().setUp()  # first: all four locations under a fresh temporary directory
        self.root = root = self.iso_root
        self.env = scratch_env(root)
        self.home = home = Path(self.env["HOME"])
        fake_bin = root / "bin"
        fake_bin.mkdir()
        for name in ("grok", "kimi", "agy"):
            (fake_bin / name).write_text("#!/bin/sh\nexit 0\n")
            (fake_bin / name).chmod(0o755)
        (fake_bin / "codex").write_text(
            "#!/bin/sh\n"
            'if [ "$*" = "plugin list --json --marketplace claude-harness" ]; then\n'
            f'  exec cat "$CODEX_HOME/{CODEX_LIST}"\n'
            "fi\nexit 0\n")
        (fake_bin / "codex").chmod(0o755)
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
        config = ['[features]', 'hooks = true',
                  '[[hooks.UserPromptSubmit]]', '[[hooks.UserPromptSubmit.hooks]]',
                  'type = "command"', 'command = "printf codex-user-owned-hook"']
        for plugin in self.codex_plugins:
            config += [f'[plugins."{plugin}@{MARKET}"]', "enabled = true"]
            self.publish_generation(plugin, old=True)
        (self.codex_home / "config.toml").write_text("\n".join(config) + "\n")
        self.codex_report()
        for plugin in AGY_PLUGINS:
            self.agy_install(plugin, old=True)

    def codex_report(self) -> None:
        """What `codex plugin list` reports after it refreshed: each plugin at its source version."""
        installed = [{"pluginId": f"{p}@{MARKET}", "name": p, "marketplaceName": MARKET,
                      "version": self.source_version(p), "installed": True, "enabled": True}
                     for p in self.codex_plugins]
        (self.codex_home / CODEX_LIST).write_text(json.dumps({"installed": installed}))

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
        assert_inside(copy / "hooks/hooks.json", self.root)
        (copy / "hooks/hooks.json").unlink()
        blocks: dict[str, list] = {}
        for (event, matcher, command), count in self.agy_convert(self.manifest(plugin, old)).items():
            blocks.setdefault(event, []).extend(
                [{"matcher": matcher, "hooks": [{"type": "command", "command": command}]}] * count)
        (copy / AGY_MANIFEST).write_text(json.dumps({"hooks": blocks}))

    def codex_wiring(self) -> Counter:
        """Codex's effective registrations: what runs, given the feature, the config and Codex's report."""
        import tomllib
        config = tomllib.loads((self.codex_home / "config.toml").read_text())
        if config.get("features", {}).get("hooks") is not True:
            return Counter()  # with the hooks feature off, Codex runs no hook at all
        found = self.state._blocks(config.get("hooks"))
        listed = subprocess.run(["codex", "plugin", "list", "--json", "--marketplace", MARKET], env=self.env,
                                capture_output=True, text=True, timeout=30, check=True).stdout
        for row in json.loads(listed)["installed"]:
            if not (row["installed"] and row["enabled"]
                    and config.get("plugins", {}).get(row["pluginId"], {}).get("enabled")):
                continue
            generation = self.codex_home / "plugins/cache" / row["marketplaceName"] / row["name"] / row["version"]
            found[("version", row["name"], row["version"])] += 1  # which generation was selected
            found += self.state._blocks(json.loads((generation / "hooks/hooks.json").read_text())["hooks"])
        return found

    def agy_wiring(self) -> Counter:
        found = Counter()
        for plugin in AGY_PLUGINS:
            path = self.home / f".gemini/config/plugins/{plugin}/{AGY_MANIFEST}"
            for (event, matcher, command), n in self.state._blocks(json.loads(path.read_text())["hooks"]).items():
                found[plugin, event, matcher, command] += n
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
        expected = Counter({("Notification", "", "printf kimi-user-owned-hook"): 1})
        for line in KIMI_EXPECTED.strip().splitlines():
            event, matcher, runner, script, _timeout = line.split(" ")
            command = f"export HARNESS_CHASSIS=kimi; {runner} {self.repo}/plugins/{script}"
            expected[event, "" if matcher == "-" else matcher, command] += 1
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
        """Codex reads hooks.json as it is, from the generation of each source's current version."""
        expected = Counter({("UserPromptSubmit", "", "printf codex-user-owned-hook"): 1})
        for plugin in self.codex_plugins:
            expected[("version", plugin, self.source_version(plugin))] += 1
            expected += self.state._blocks(self.manifest(plugin))
        return expected

    @staticmethod
    def expected_agy() -> Counter:
        rows = [line.split(" ") for line in AGY_EXPECTED.strip().splitlines()]
        return Counter((plugin, event, "" if matcher == "-" else matcher,
                        AGY_COMMANDS[shape].replace("{name}", hook).replace("{plugin}", plugin))
                       for plugin, event, matcher, hook, shape in rows)

    def test_check5_deploy_matches_expected_and_restore_matches_saved(self) -> None:
        tool = ["python3", str(self.repo / "scripts/lib/hook_wiring_state.py")]
        saved = self.home / "saved"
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
        self.codex_report()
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

        # Restore puts back settings.json and the record only; every other CLI stays as deployed.
        run(*tool, "restore", str(saved), cwd=self.repo, env=self.env)
        restored = self.wiring()
        for name in self.state.RESTORED:
            self.assertEqual(restored[name], before[name], name)
        for name in set(after) - set(self.state.RESTORED):
            self.assertEqual(restored[name], after[name], name)
        differs = run(*tool, "verify", str(saved), cwd=self.repo, env=self.env, code=1).stdout
        for name in self.state.RESTORED:
            self.assertNotIn(f"DIFFERS {name}:", differs)
        self.assertIn("DIFFERS hooks:", differs)
        self.assertEqual(len(list((self.home / "sanada_backup_persistent").glob("hook_wiring_restore_*"))), 1)

    def test_restore_writes_settings_through_a_link(self) -> None:
        target = self.home / "dotfiles/settings.json"
        target.parent.mkdir()
        settings = self.home / ".claude/settings.json"
        assert_inside(settings, self.root)
        shutil.move(settings, target)
        settings.symlink_to(target)
        saved = self.state.save(self.home / "saved", self.state.CLAUDE_ITEMS)
        before = target.read_bytes()
        target.write_text("{}")
        self.state.restore(saved, self.home / "safety")
        self.assertTrue(settings.is_symlink())
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual((self.home / "safety/settings.json").read_text(), "{}")

    def test_finding8_a_failed_restore_puts_the_replaced_state_back(self) -> None:
        run("python3", str(self.repo / "scripts/sync_hooks_to_live.py"), cwd=self.repo, env=self.env)
        saved = self.state.save(self.home / "saved", self.state.CLAUDE_ITEMS)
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
            self.state.restore(saved, self.home / "safety")
        self.assertEqual((settings.read_bytes(), record.read_bytes()), current)

    def test_rule3_restore_leaves_a_linked_hooks_directory_alone(self) -> None:
        hooks = self.home / ".claude/hooks"
        target = self.home / "dotfiles/hooks"
        target.parent.mkdir()
        assert_inside(hooks, self.root)
        shutil.move(hooks, target)
        hooks.symlink_to(target, target_is_directory=True)
        run("python3", str(self.repo / "scripts/sync_hooks_to_live.py"), cwd=self.repo, env=self.env)
        saved = self.state.save(self.home / "saved", self.state.CLAUDE_ITEMS)
        guard = target / "bash_command_guard.sh"
        content = guard.read_bytes()
        guard.write_text("changed\n")
        self.assertIn("hooks", self.state.differences(saved))
        self.state.restore(saved, self.home / "safety")
        self.assertTrue(hooks.is_symlink())
        self.assertEqual(guard.read_text(), "changed\n")  # the hooks tree is never restored
        self.assertNotEqual(guard.read_bytes(), content)
        self.assertEqual(set(self.state.differences(saved)), {"hooks"})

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

    def test_round3_7_expected_wiring_catches_changed_commands_and_matchers(self) -> None:
        for plugin in AGY_PLUGINS:
            self.agy_install(plugin)
        run("bash", str(self.repo / "install-kimi-hooks.sh"), cwd=self.repo, env=self.env)
        self.assertEqual(self.agy_wiring(), self.expected_agy())
        kimi = self.state.items()["kimi/config.toml"]
        self.assertEqual(self.state.registrations("kimi/config.toml", kimi), self.expected_kimi())
        manifest = self.home / f".gemini/config/plugins/harness-core/{AGY_MANIFEST}"
        good = manifest.read_text()
        for bad in (good.replace("bash_command_guard.sh", "bash_command_guard.sh --extra", 1),
                    good.replace("./hooks/bash_command_guard.sh", "./other/bash_command_guard.sh", 1)):
            manifest.write_text(bad)
            self.assertNotEqual(self.agy_wiring(), self.expected_agy())
        text = kimi.read_text()
        moved = text.replace("matcher = 'Bash'", "matcher = 'Write'", 1)
        self.assertNotEqual(moved, text)
        kimi.write_text(moved)
        self.assertNotEqual(self.state.registrations("kimi/config.toml", kimi), self.expected_kimi())

    def test_round3_12_verify_sees_a_lost_exec_bit(self) -> None:
        tool = ["python3", str(self.repo / "scripts/lib/hook_wiring_state.py")]
        saved = self.home / "saved_modes"
        run(*tool, "save", str(saved), cwd=self.repo, env=self.env)
        run(*tool, "verify", str(saved), cwd=self.repo, env=self.env)
        script = next(p for p in (self.codex_home / "plugins/cache").rglob("*.sh") if os.access(p, os.X_OK))
        script.chmod(0o644)
        self.assertIn("DIFFERS codex/plugins:", run(*tool, "verify", str(saved), cwd=self.repo, env=self.env,
                                                    code=1).stdout)


if __name__ == "__main__":
    unittest.main()
