#!/usr/bin/env python3
import json
import pathlib
import re
import unittest


ROOT = pathlib.Path(__file__).parents[2]
MARKET = ROOT / ".agents/plugins/marketplace.json"
GUIDE = ROOT / "docs/codex_plugins.md"
EXPECTED = ["harness-core", "harness-rails", "harness-formation", "harness-magi-codex"]


class CodexPluginManifestTest(unittest.TestCase):
    def test_marketplace_contract(self):
        data = json.loads(MARKET.read_text())
        self.assertEqual(data["name"], "claude-harness")
        self.assertEqual([p["name"] for p in data["plugins"]], EXPECTED)
        for entry in data["plugins"]:
            self.assertEqual(entry["source"], {
                "source": "local", "path": f"./plugins/{entry['name']}"})
            self.assertIn(entry["policy"]["installation"], {"AVAILABLE", "INSTALLED_BY_DEFAULT"})
            self.assertIn(entry["policy"]["authentication"], {"ON_INSTALL", "ON_USE"})
            self.assertTrue(entry["category"])

    def test_local_marketplace_update_commands(self):
        guide = GUIDE.read_text()
        self.assertNotIn("codex plugin marketplace upgrade claude-harness", guide)
        for name in EXPECTED:
            if name == "harness-core":
                continue
            self.assertIn(f"codex plugin add {name}@claude-harness", guide)

    def test_manifests_match_directories_and_components_exist(self):
        for name in EXPECTED:
            root = ROOT / "plugins" / name
            manifest = json.loads((root / ".codex-plugin/plugin.json").read_text())
            self.assertEqual(manifest["name"], name)
            self.assertRegex(
                manifest["version"],
                r"^\d+\.\d+\.\d+(?:\+codex\.[a-z0-9-]+)?$",
            )
            self.assertNotIn("[TODO:", json.dumps(manifest))
            if "skills" in manifest:
                self.assertTrue((root / manifest["skills"]).is_dir())
            if name in {"harness-core", "harness-rails", "harness-formation"}:
                self.assertTrue((root / "hooks/hooks.json").is_file())

    def test_codex_magi_routes_to_bundled_root(self):
        for skill in ("magi", "dual-magi-review", "ultramagi"):
            text = (ROOT / "plugins/harness-magi-codex/skills" / skill / "SKILL.md").read_text()
            self.assertIn("`harness-magi-codex` plugin root", text)

    def test_native_core_dispatches_codex_identity(self):
        text = (ROOT / "plugins/harness-core/hooks/tmux_self_name.sh").read_text()
        self.assertIn('${PLUGIN_ROOT:-}', text)
        self.assertIn("codex_tmux_self_name.sh", text)

    def test_native_core_preserves_optional_codex_companion(self):
        hooks = json.loads((ROOT / "plugins/harness-core/hooks/hooks.json").read_text())
        companion_hooks = [
            hook
            for group in hooks["hooks"]["SessionStart"]
            for hook in group["hooks"]
            if "codex_hippocampus_session_start.sh" in hook["command"]
        ]
        self.assertEqual(len(companion_hooks), 1)
        self.assertEqual(companion_hooks[0]["timeout"], 20)
        adapter = (ROOT / "plugins/harness-core/hooks/"
                   "codex_hippocampus_session_start.sh").read_text()
        self.assertIn('[ -n "${PLUGIN_ROOT:-}" ] || exit 0', adapter)
        self.assertIn("scripts/hooks/codex_session_start.sh", adapter)
        self.assertIn('[ -f "$SCRIPT" ] || exit 0', adapter)

    def test_hooks_use_cache_independent_dispatcher(self):
        for plugin in ("harness-core", "harness-rails",
                       "harness-formation", "harness-magi-codex"):
            hooks_path = ROOT / "plugins" / plugin / "hooks/hooks.json"
            hooks = json.loads(hooks_path.read_text())
            commands = [
                hook["command"]
                for groups in hooks["hooks"].values()
                for group in groups
                for hook in group["hooks"]
            ]
            self.assertTrue(commands, plugin)
            for command in commands:
                if "install-cache-safe-entrypoints" in command:
                    self.assertEqual(plugin, "harness-core")
                    continue
                self.assertIn(
                    f'"${{HOME}}/.local/bin/harness-hook" {plugin} hooks/',
                    command,
                    command,
                )
                self.assertIn("${CLAUDE_PLUGIN_ROOT}/hooks/", command, command)
                self.assertIn('test -x "${HOME}/.local/bin/harness-hook"', command)
                self.assertIn(
                    "# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1",
                    command,
                    command,
                )

        dispatcher = ROOT / "plugins/harness-core/bin/harness-hook"
        launcher = ROOT / "plugins/harness-core/bin/codex-cache-safe"
        bootstrap = (
            ROOT / "plugins/harness-core/bin/install-cache-safe-entrypoints"
        )
        self.assertTrue(dispatcher.is_file())
        self.assertTrue(launcher.is_file())
        self.assertTrue(bootstrap.is_file())

    def test_legacy_installers_are_retired(self):
        # Native plugins load hooks/hooks.json directly; the inline installers
        # remain only as uninstallers for machines migrating off them.
        self.assertFalse((ROOT / "install-codex-hooks.sh").exists())
        self.assertFalse(
            (ROOT / "plugins/harness-magi-codex/install-codex-skills.sh").exists()
        )
        self.assertTrue((ROOT / "uninstall-codex-hooks.sh").is_file())
        self.assertTrue(
            (ROOT / "plugins/harness-magi-codex/uninstall-codex-skills.sh").is_file()
        )
        overlay = json.loads((ROOT / "plugins/cross_cli_hooks.json").read_text())
        self.assertNotIn("codex", overlay)

    def test_native_rails_carries_former_inline_autorun(self):
        # versioning_autorun.py was the one hook only the inline installer
        # wired. It must stay reachable from the native harness-rails plugin.
        hooks = json.loads(
            (ROOT / "plugins/harness-rails/hooks/hooks.json").read_text()
        )["hooks"]
        commands = [
            hook["command"]
            for block in hooks.get("PostToolUse", [])
            if block.get("matcher") == "Bash"
            for hook in block.get("hooks", [])
        ]
        autorun = [c for c in commands if "hooks/versioning_autorun.py" in c]
        self.assertEqual(len(autorun), 1, commands)
        self.assertIn("harness-hook\" harness-rails hooks/versioning_autorun.py", autorun[0])

if __name__ == "__main__":
    unittest.main()
