#!/usr/bin/env python3
"""Cross-CLI live wiring must never retain a disposable caller worktree."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from isolation import IsolatedTestCase, scratch_env  # noqa: E402


ROOT = Path(__file__).resolve().parents[2]
# Codex has no installer: it loads the native plugins' hooks.json directly.
INSTALLERS = (
    "install-grok-hooks.sh",
    "install-kimi-hooks.sh",
)


def run(*args: str, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        args,
        cwd=cwd,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=90,
    )
    if result.returncode:
        raise AssertionError(
            f"{args!r} failed ({result.returncode}):\n{result.stdout}{result.stderr}"
        )
    return result


FIXTURE_HOOK = "fixture_reminder.sh"
FIXTURE_COMMAND = (
    'test -x "${HOME}/.local/bin/harness-hook" && grep -Fqx '
    "'# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "
    '"${HOME}/.local/bin/harness-hook" 2>/dev/null || exec bash '
    f'"${{CLAUDE_PLUGIN_ROOT}}/hooks/{FIXTURE_HOOK}"; '
    f'exec "${{HOME}}/.local/bin/harness-hook" harness-core hooks/{FIXTURE_HOOK}'
)


def add_fixture_hook(plugins: Path) -> None:
    """Register a hook of the tests' own, so unregistering a real one cannot break them."""
    hooks = plugins / "harness-core/hooks"
    (hooks / FIXTURE_HOOK).write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    manifest = hooks / "hooks.json"
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["hooks"]["UserPromptSubmit"].append(
        {"hooks": [{"type": "command", "command": FIXTURE_COMMAND, "timeout": 5}]}
    )
    manifest.write_text(json.dumps(payload, indent=2), encoding="utf-8")


class CrossCliCanonicalRootTest(IsolatedTestCase):
    def make_fixture(self, root: Path) -> tuple[Path, Path]:
        primary = root / "primary"
        linked = root / "linked"
        primary.mkdir()
        for name in INSTALLERS:
            shutil.copy2(ROOT / name, primary / name)
        shutil.copytree(ROOT / "plugins", primary / "plugins", symlinks=True)
        add_fixture_hook(primary / "plugins")
        (primary / "scripts").mkdir()
        shutil.copytree(ROOT / "scripts/lib", primary / "scripts/lib", symlinks=True)
        shutil.copy2(
            ROOT / "scripts/check_cross_cli_hooks.sh",
            primary / "scripts/check_cross_cli_hooks.sh",
        )
        run("git", "init", "-q", cwd=primary)
        run("git", "switch", "-q", "-c", "fixture", cwd=primary)
        run("git", "add", ".", cwd=primary)
        run(
            "git",
            "-c",
            "user.name=Harness Test",
            "-c",
            "user.email=harness@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
            cwd=primary,
        )
        run(
            "git",
            "worktree",
            "add",
            "-q",
            "-b",
            "linked",
            str(linked),
            cwd=primary,
        )
        return primary.resolve(), linked.resolve()

    def fake_cli_env(self, root: Path, home: Path) -> dict[str, str]:
        fake_bin = root / "fake-bin"
        fake_bin.mkdir()
        codex = fake_bin / "codex"
        codex.write_text(
            "#!/bin/bash\n"
            "case \"$*\" in\n"
            "  'plugin marketplace list --json') printf '%s\\n' '{\"marketplaces\":[{\"name\":\"claude-harness\"}]}' ;;\n"
            "  'plugin list --json --marketplace claude-harness') printf '%s\\n' '{\"installed\":[]}' ;;\n"
            "  'features list') printf '%s\\n' 'hooks experimental true' ;;\n"
            "  'features enable hooks') exit 0 ;;\n"
            "  *) exit 0 ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        codex.chmod(0o755)
        for name in ("grok", "kimi"):
            command = fake_bin / name
            command.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            command.chmod(0o755)
        env = {
            **scratch_env(home.parent),
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
        }
        return env

    def test_linked_installers_and_live_checker_use_primary_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            primary, linked = self.make_fixture(root)
            home = root / "home"
            (home / ".codex").mkdir(parents=True)
            (home / ".grok/hooks").mkdir(parents=True)
            (home / ".kimi-code").mkdir(parents=True)
            (home / ".codex/config.toml").write_text(
                'model = "keep-codex-user-setting"\n'
                "[[hooks.UserPromptSubmit]]\n"
                "[[hooks.UserPromptSubmit.hooks]]\n"
                'type = "command"\n'
                'command = "printf codex-user-owned-hook"\n'
                "timeout = 5\n",
                encoding="utf-8",
            )
            (home / ".kimi-code/config.toml").write_text(
                'default_model = "keep-kimi-user-setting"\n'
                "[[hooks]]\n"
                "event = 'Notification'\n"
                "command = 'printf kimi-user-owned-hook'\n"
                "timeout = 5\n",
                encoding="utf-8",
            )
            env = self.fake_cli_env(root, home)
            codex_config = home / ".codex/config.toml"
            codex_before = codex_config.read_bytes()

            configs = (
                home / ".grok/hooks/harness.json",
                home / ".kimi-code/config.toml",
            )
            first: tuple[bytes, ...] | None = None
            for iteration in range(2):
                for name in INSTALLERS:
                    run("bash", str(linked / name), cwd=linked, env=env)
                current = tuple(path.read_bytes() for path in configs)
                if iteration == 0:
                    first = current
                else:
                    self.assertEqual(current, first)

            combined = b"\n".join(path.read_bytes() for path in configs).decode()
            self.assertIn(str(primary), combined)
            self.assertNotIn(str(linked), combined)
            self.assertEqual(codex_config.read_bytes(), codex_before)
            self.assertIn("keep-kimi-user-setting", configs[1].read_text())
            self.assertIn("kimi-user-owned-hook", configs[1].read_text())

            checked = run(
                "bash",
                str(linked / "scripts/check_cross_cli_hooks.sh"),
                "--live",
                cwd=linked,
                env=env,
            )
            self.assertIn("in sync", checked.stdout)

            linked_overlay = linked / "plugins/cross_cli_hooks.json"
            payload = json.loads(linked_overlay.read_text(encoding="utf-8"))
            payload["grok"]["hooks"].append(
                "harness-core/hooks/linked-only-missing.sh"
            )
            linked_overlay.write_text(json.dumps(payload), encoding="utf-8")
            non_live = subprocess.run(
                ["bash", str(linked / "scripts/check_cross_cli_hooks.sh")],
                cwd=linked,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(non_live.returncode, 0)
            self.assertIn("linked-only-missing.sh", non_live.stderr)
            canonical_live = run(
                "bash",
                str(linked / "scripts/check_cross_cli_hooks.sh"),
                "--live",
                cwd=linked,
                env=env,
            )
            self.assertIn("in sync", canonical_live.stdout)

    def test_claude_sync_preserves_external_hooks_in_shared_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            primary, linked = self.make_fixture(root)
            sync = shutil.copy2(ROOT / "scripts/sync_hooks_to_live.py", linked / "scripts")
            home = root / "home"
            env = scratch_env(home.parent)
            live = home / ".claude"
            (live / "hooks").mkdir(parents=True)
            settings = live / "settings.json"
            binary = home / "projects/dgx-spark/chichibu/qwen4-auto"
            external = [
                {"hooks": [{"type": "command", "command": f"{binary} --hook", "timeout": 3}]},
                {"hooks": [{"type": "command", "command": f"{binary} --format", "timeout": 9}]},
            ]
            stale = {
                "type": "command",
                "command": f'MODE=check LABEL="two words" sh "{live}/hooks/fixture_reminder.sh" --old',
            }
            old_bin = {"type": "command", "command": f'"{primary}/plugins/harness-core/bin/old"'}
            prompt = {"type": "prompt", "prompt": "Check this action"}
            watcher = {"type": "command", "command": '/opt/tools/watcher --shell bash "/opt/tools/data"'}
            original = {
                "UserPromptSubmit": [{"hooks": [stale]}, *external],
                "PreToolUse": [{"matcher": "Bash", "hooks": [watcher, old_bin, prompt]}],
                "SessionStart": [{"hooks": [{
                    "type": "command",
                    "command": f'"{primary}/plugins/harness-core/bin/install-cache-safe-entrypoints"',
                }]}],
            }
            settings.write_text(json.dumps({"hooks": original}), encoding="utf-8")

            # No record and no --previous: harness-looking commands no manifest declares stop the deploy.
            refused = subprocess.run(["python3", sync], cwd=linked, env=env, capture_output=True, text=True)
            self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
            self.assertIn("--previous", refused.stderr)
            for word in ("--old", "two words", "--hook"):
                self.assertNotIn(word, refused.stderr)
            self.assertEqual(json.loads(settings.read_text())["hooks"], original)
            self.assertFalse((live / "harness-hooks-deployed.json").exists())

            # Named, the revision proves none of them, so all are kept.
            run("python3", sync, "--previous", "HEAD", cwd=linked, env=env)
            first = settings.read_bytes()
            hooks = json.loads(first)["hooks"]
            self.assertEqual(hooks["UserPromptSubmit"][-2:], external)
            self.assertIn({"matcher": "Bash", "hooks": [watcher, old_bin, prompt]}, hooks["PreToolUse"])
            self.assertNotIn(b"${CLAUDE_PLUGIN_ROOT}", first)
            self.assertIn(b"--old", first)
            self.assertIn(f"{live}/hooks/fixture_reminder.sh".encode(), first)
            run("python3", sync, cwd=linked, env=env)
            self.assertEqual(settings.read_bytes(), first)

            checked = subprocess.run(
                ["python3", str(ROOT / "scripts/check_hook_wiring_drift.py"),
                 "--plugins", str(primary / "plugins")], cwd=primary, env=env, capture_output=True, text=True,
            )
            self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
            self.assertIn("[PreToolUse] old", checked.stdout)
            self.assertIn("UNCHECKED", checked.stdout)
            self.assertIn("[UserPromptSubmit] 2", checked.stdout)
            self.assertIn("[PreToolUse] 1", checked.stdout)
            # The kept stale copy runs the hook a second time, and drift says so.
            self.assertIn("UNDECLARED", checked.stdout)
            self.assertIn("[UserPromptSubmit] fixture_reminder.sh (live=2, plugin=1)", checked.stdout)
            for word in ("--hook", "--format", "--old", "two words"):
                self.assertNotIn(word, checked.stdout)

    def test_claude_sync_resolves_aliases_and_reports_uncertain_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            primary, linked = self.make_fixture(root)
            sync = shutil.copy2(ROOT / "scripts/sync_hooks_to_live.py", linked / "scripts")
            home = root / "home"
            env = scratch_env(home.parent)
            live = home / ".claude"
            (live / "hooks").mkdir(parents=True)
            settings = live / "settings.json"
            alias = root / "linked hooks"
            alias.symlink_to(live / "hooks", target_is_directory=True)
            manifest = primary / "plugins/harness-core/hooks/hooks.json"
            blocks = json.loads(manifest.read_text())["hooks"]["UserPromptSubmit"]
            dispatcher = next(h["command"] for b in blocks for h in b["hooks"]
                              if "fixture_reminder.sh" in h["command"])

            def sync_prompts(*entries):
                settings.write_text(json.dumps({"hooks": {"UserPromptSubmit": entries}}))
                run("python3", sync, "--ts", "19700101_000000", cwd=linked, env=env)
                return json.loads(settings.read_text())["hooks"]

            def stale(path):
                return {"hooks": [{"type": "command", "command": f'bash "{path}" --stale'}]}

            def drift(path):
                return subprocess.run(
                    ["python3", str(ROOT / "scripts/check_hook_wiring_drift.py"),
                     "--live", str(path), "--plugins", str(primary / "plugins")],
                    env=env, text=True, capture_output=True,
                )

            linked_script = alias / "fixture_reminder.sh"
            linked_script.symlink_to(root / "missing/fixture_reminder.sh")
            canonical = sync_prompts()
            self.assertFalse(linked_script.is_symlink())
            self.assertEqual(linked_script.read_bytes(), (manifest.parent / linked_script.name).read_bytes())
            reminders = [h["command"] for b in canonical["UserPromptSubmit"] for h in b["hooks"]
                         if "fixture_reminder.sh" in h["command"]]
            self.assertEqual(reminders, [dispatcher.replace("${CLAUDE_PLUGIN_ROOT}", str(live))])

            def kept(*entries):
                return {**canonical, "UserPromptSubmit": canonical["UserPromptSubmit"] + list(entries)}

            self.assertEqual(sync_prompts(stale(linked_script)), kept(stale(linked_script)))

            removed = {"hooks": [{
                "type": "command", "command": dispatcher.replace("fixture_reminder.sh", "removed_hook.sh"),
            }]}
            qwen = {"matcher": "*", "hooks": [
                {"type": "command", "command": "/opt/tools/qwen4-auto --hook", "timeout": 3}
            ]}
            self.assertEqual(sync_prompts(removed, qwen)["UserPromptSubmit"],
                             canonical["UserPromptSubmit"] + [removed, qwen])
            checked = drift(settings)
            self.assertEqual(checked.returncode, 1)
            self.assertIn("UNRESOLVED (unparsed command)", checked.stdout)

            file_alias = root / "renamed"
            file_alias.symlink_to(linked_script)
            for kind, path in (
                ("directory", linked_script),
                ("file", file_alias),
                ("relative", Path(".claude/hooks/fixture_reminder.sh")),
            ):
                with self.subTest(alias=kind):
                    prompts = [stale(path)] + canonical["UserPromptSubmit"]
                    duplicate = root / f"duplicate-{kind}.json"
                    duplicate.write_text(json.dumps({"hooks": {**canonical, "UserPromptSubmit": prompts}}))
                    checked = drift(duplicate)
                    self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
                    self.assertIn("DUPLICATE", checked.stdout)
                    self.assertIn("[UserPromptSubmit] fixture_reminder.sh (live=2, plugin=1)", checked.stdout)
                    self.assertNotIn("ORPHAN", checked.stdout)
                    self.assertNotIn("credential_file_read_guard.sh", checked.stdout)
                    self.assertNotIn("IN SYNC", checked.stdout)

            with self.subTest(path="relative"):
                relative = {"hooks": [{"type": "command", "command": "bash .claude/hooks/fixture_reminder.sh --stale"}]}
                self.assertEqual(sync_prompts(relative), kept(relative))

            home_paths = [
                "bash ~/.claude/hooks/fixture_reminder.sh --stale",
                "bash $HOME/.claude/hooks/fixture_reminder.sh --stale",
                'bash "$HOME/.claude/hooks/fixture_reminder.sh" --stale',
                'bash "${HOME}"/.claude/hooks/fixture_reminder.sh --stale',
                'MODE="two words" sh ${HOME}/.claude/hooks/fixture_reminder.sh --stale',
            ]
            entry = {"hooks": [{"type": "command", "command": c} for c in home_paths]}
            self.assertEqual(sync_prompts(entry), kept(entry))

            for command in (
                "bash ../../.claude/hooks/fixture_reminder.sh --stale",
                "bash ../.claude/hooks/fixture_reminder.sh --stale",
                "bash ./../../.claude/hooks/fixture_reminder.sh --stale",
                "bash plugins/harness-core/hooks/fixture_reminder.sh --stale",
                "./tools/qwen4-auto --stale",
                "bash fixture_reminder.sh --stale",
                'MODE=check bash "../.claude/hooks/fixture_reminder.sh" --stale',
            ):
                with self.subTest(command=command):
                    entry = {"hooks": [{"type": "command", "command": command}]}
                    self.assertEqual(sync_prompts(entry)["UserPromptSubmit"],
                                     canonical["UserPromptSubmit"] + [entry])
                    checked = drift(settings)
                    self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
                    self.assertIn("UNRESOLVED (relative path)", checked.stdout)
                    self.assertIn("[UserPromptSubmit] 1", checked.stdout)
                    self.assertNotIn("--stale", checked.stdout)
                    self.assertNotIn("IN SYNC", checked.stdout)

            with self.subTest(path="dangling"):
                broken = live / "hooks/removed_hook.sh"
                broken.symlink_to(root / "missing/removed_hook.sh")
                retired = {"hooks": [{"type": "command", "command": f'bash "{broken}" --retired'}]}
                self.assertEqual(sync_prompts(retired), kept(retired))
                self.assertEqual(sync_prompts(stale(alias / broken.name)), kept(stale(alias / broken.name)))
                backups = home / "sanada_backup_persistent"
                saved = list(backups.glob("hooks_sync_*/hooks/removed_hook.sh"))
                self.assertEqual([link.readlink() for link in saved], [broken.readlink()] * 2)

    def test_claude_sync_preserves_unparsed_commands_and_retired_dispatchers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            primary, linked = self.make_fixture(root)
            sync = shutil.copy2(ROOT / "scripts/sync_hooks_to_live.py", linked / "scripts")
            home = root / "home"
            env = scratch_env(home.parent)
            live = home / ".claude"
            (live / "hooks").mkdir(parents=True)
            settings = live / "settings.json"
            manifest = primary / "plugins/harness-core/hooks/hooks.json"
            payload = json.loads(manifest.read_text())
            payload["hooks"]["Stop"].append({"hooks": [{
                "type": "command", "command": 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/custom-check.sh"',
            }]})
            manifest.write_text(json.dumps(payload))
            (manifest.parent / "custom-check.sh").write_text("#!/bin/sh\nexit 0\n")
            blocks = payload["hooks"]["UserPromptSubmit"]
            block = next(b for b in blocks if any("fixture_reminder.sh" in h["command"] for h in b["hooks"]))
            hook = next(h for h in block["hooks"] if "fixture_reminder.sh" in h["command"])
            declared = hook["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(live))
            session_end = (
                "nohup bash $HOME/projects/hippocampus-mcp/scripts/session_end_ingest.sh "
                "</dev/null >/dev/null 2>&1 & disown; exit 0"
            )
            session = {"hooks": [{"type": "command", "command": session_end}]}
            settings.write_text(json.dumps({"hooks": {"SessionEnd": [session]}}))

            def deploy():
                run("python3", sync, cwd=linked, env=env)
                return json.loads(settings.read_text())["hooks"]

            def check(count, event="UserPromptSubmit"):
                result = subprocess.run(
                    ["python3", str(ROOT / "scripts/check_hook_wiring_drift.py"),
                     "--plugins", str(primary / "plugins")],
                    env=env, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, int(count > 0), result.stdout + result.stderr)
                if count:
                    self.assertIn(f"UNRESOLVED (unparsed command):\n  [{event}] {count}", result.stdout)
                    self.assertNotIn("IN SYNC", result.stdout)
                    self.assertNotIn("--stale", result.stdout)

            canonical = deploy()
            self.assertEqual(canonical["SessionEnd"], [session])
            check(0)
            changed = {"hooks": [{"type": "command", "command": session_end + " "}]}
            settings.write_text(json.dumps({"hooks": {**canonical, "SessionEnd": [changed]}}))
            check(1, "SessionEnd")
            wrapper = root / "libexec/wrap"
            reminder = live / "hooks/fixture_reminder.sh"
            commands = [
                "bash /home/$USER/.claude/hooks/fixture_reminder.sh --stale",
                'bash "/home/$USER/.claude/hooks/fixture_reminder.sh" --stale',
                'bash "/home/${USER}/.claude/hooks/fixture_reminder.sh" --stale',
                "bash /home/$LOGNAME/.claude/hooks/fixture_reminder.sh --stale",
                "bash '$HOME/.claude/hooks/fixture_reminder.sh' --stale",
                r"bash \$HOME/.claude/hooks/fixture_reminder.sh --stale",
                "bash '${HOME}/.claude/hooks/fixture_reminder.sh' --stale",
                r'bash "\$HOME/.claude/hooks/fixture_reminder.sh" --stale',
                'bash "$HOME/.claude/hooks/$USER.sh" --stale',
                'bash "~/.claude/hooks/fixture_reminder.sh" --stale',
                'bash "${CLAUDE_PLUGIN_ROOT}/hooks/removed_hook.sh" --stale',
                f"{wrapper} {reminder} --stale",
                f"bash {wrapper} {reminder} --stale",
                f"/usr/bin/nice {reminder} --stale",
                f"bash /usr/bin/timeout 5 {reminder} --stale",
                f'{wrapper} --shell bash "{live}/hooks/data"',
                f'{wrapper} --file="{primary}/plugins/harness-core/lib/portable.sh"',
                f"{wrapper} /unrelated/path/fixture_reminder.sh --stale",
                f"{wrapper} credential_file_read_guard.sh --stale",
                f"{wrapper} --file=/other/custom-check.sh --stale",
                f"bash {reminder} .claude/hooks/removed.sh --stale",
                f'{wrapper} --hook "${{CLAUDE_PLUGIN_ROOT}}"',
                "bash -c '../../.claude/hooks/fixture_reminder.sh --stale'",
                "bash -c '../tools/qwen4-auto --hook'",
                "bash -c 'bash .claude/hooks/fixture_reminder.sh --stale'",
                "sh -c './tools/qwen4-auto --hook'",
                "bash -c 'bash ../../.claude/hooks/fixture_reminder.sh --stale'",
                "bash -c 'echo ../../.claude/hooks/fixture_reminder.sh'",
                "bash --rcfile /dev/null ../../.claude/hooks/fixture_reminder.sh --stale",
                "bash --rcfile /dev/null .claude/hooks/fixture_reminder.sh --stale",
                "bash --rcfile /dev/null work/sub/tool.sh",
                "timeout 5 ../../.claude/hooks/fixture_reminder.sh --stale",
                "env -i bash ../../.claude/hooks/fixture_reminder.sh --stale",
                "command bash ../../.claude/hooks/fixture_reminder.sh --stale",
                "exec bash .claude/hooks/fixture_reminder.sh --stale",
                'bash -lc "echo ready"',
                "python3 -m other_tool",
                "python3 other.py --stale",
                "/usr/bin/env MODE=check python3.12 ../tools/other.py --stale",
                "env node ./tools/other.js --stale",
                "bash -e .claude/hooks/fixture_reminder.sh",
                "bash .claude/hooks/fixture_reminder.sh|cat",
                "bash .claude/hooks/fixture_reminder.sh;echo ok",
                "bash .claude/hooks/fixture_reminder.sh&&echo ok",
                "bash .claude/hooks/fixture_reminder.sh >/dev/null",
                "bash .claude/hooks/fixture_reminder.sh\necho ok",
                'bash "unterminated',
                session_end,
                declared.replace("test ", "test  ", 1),
                declared + " --stale",
            ]
            extra = {"matcher": "*", "hooks": [
                {"type": "command", "command": command, "timeout": 9} for command in commands
            ]}
            expected = {**canonical, "UserPromptSubmit": canonical["UserPromptSubmit"] + [extra]}
            settings.write_text(json.dumps({"hooks": expected}))
            check(len(commands))
            self.assertEqual(deploy(), expected)
            self.assertEqual(deploy(), expected)
            check(len(commands))

            # A dispatcher the last sync recorded is removed with its declaration.
            blocks.remove(block)
            manifest.write_text(json.dumps(payload))
            settings.write_text(json.dumps({"hooks": canonical}))
            check(1)
            after = deploy()
            self.assertNotIn(declared, [h["command"] for b in after["UserPromptSubmit"] for h in b["hooks"]])
            check(0)

    def test_claude_sync_keeps_another_clone_and_reports_opaque_hook_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            primary, linked = self.make_fixture(root)
            sync = shutil.copy2(ROOT / "scripts/sync_hooks_to_live.py", linked / "scripts")
            home = root / "home"
            env = scratch_env(home.parent)
            live = home / ".claude"
            (live / "hooks").mkdir(parents=True)
            settings = live / "settings.json"

            def deploy(hooks):
                settings.write_text(json.dumps({"hooks": hooks}))
                run("python3", sync, cwd=linked, env=env)
                return json.loads(settings.read_text())["hooks"]

            def drift(hooks):
                settings.write_text(json.dumps({"hooks": hooks}))
                return subprocess.run(
                    ["python3", str(ROOT / "scripts/check_hook_wiring_drift.py"),
                     "--plugins", str(primary / "plugins")],
                    env=env, capture_output=True, text=True,
                )

            def entry(command):
                return {"hooks": [{"type": "command", "command": command}]}

            canonical = deploy({})
            name = "install-cache-safe-entrypoints"
            existing = root / "other clone"
            shutil.copytree(primary / "plugins", existing / "plugins", symlinks=True)
            for event, command in (
                ("SessionStart", f'"{root}/deleted/plugins/harness-core/bin/{name}"'),
                ("SessionStart", f'"{existing}/plugins/harness-core/bin/{name}"'),
                ("SessionStart", f"~/old/plugins/harness-core/bin/{name}"),
                ("UserPromptSubmit", f'bash "{existing}/plugins/harness-core/hooks/fixture_reminder.sh"'),
            ):
                with self.subTest(clone=command):
                    both = {**canonical, event: [entry(command)] + canonical[event]}
                    checked = drift(both)
                    self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
                    self.assertIn("DUPLICATE", checked.stdout)
                    self.assertNotIn("IN SYNC", checked.stdout)
                    self.assertEqual(deploy(both), {**canonical, event: canonical[event] + [entry(command)]})
                    self.assertEqual(drift(canonical).returncode, 0)

            # Same names outside a harness checkout, or undeclared here, stay in place.
            for event, command, code in (
                ("SessionStart", f"/opt/tool/bin/{name}", 0),
                ("SessionStart", "/opt/tool/plugins/harness-core/bin/other-tool", 1),
                ("Stop", f"/opt/clone/plugins/harness-core/bin/{name}", 1),
                ("UserPromptSubmit", "/opt/tool/wrap /srv/$USER/data ~other/notes", 0),
                ("UserPromptSubmit", "CONFIG=/srv/$USER/tool.json /opt/tool/wrap --hook", 0),
                ("UserPromptSubmit", "/opt/tool/wrap /srv/project/.claude/hooks/lib.sh", 0),
            ):
                with self.subTest(external=command):
                    expected = {**canonical, event: canonical[event] + [entry(command)]}
                    self.assertEqual(deploy(expected), expected)
                    checked = drift(expected)
                    self.assertEqual(checked.returncode, code, checked.stdout + checked.stderr)

            opaque = [
                "/opt/tool/wrap /home/$USER/.claude/hooks/lib.sh",
                "/opt/tool/wrap --file=/home/${USER}/.claude/hooks/lib.sh",
                "/opt/tool/wrap ~someone/.claude/hooks/lib.sh",
                "/opt/tool/wrap /home/$USER/clone/plugins/harness-core/hooks/lib.sh",
                f"HOOK={live}/hooks/fixture_reminder.sh /opt/tool/wrap",
                "HOOK=$HOME/.claude/hooks/lib.sh /opt/tool/wrap --hook",
                'MODE=x HOOK="/home/$USER/.claude/hooks/lib.sh" bash /opt/tool/wrap',
                "HOOK=~someone/.claude/hooks/lib.sh /opt/tool/wrap",
            ]
            for command in opaque:
                with self.subTest(opaque=command):
                    expected = {**canonical, "UserPromptSubmit": canonical["UserPromptSubmit"] + [entry(command)]}
                    self.assertEqual(deploy(expected), expected)
                    checked = drift(expected)
                    self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
                    self.assertIn("UNRESOLVED (unparsed command):\n  [UserPromptSubmit] 1", checked.stdout)

            # A command no manifest or record declares is kept, even in the owner's usual form.
            own = entry("LIB=$HOME/.claude/hooks/lib.sh bash $HOME/.claude/hooks/fixture_reminder.sh")
            self.assertEqual(deploy({"UserPromptSubmit": [own]}),
                             {**canonical, "UserPromptSubmit": canonical["UserPromptSubmit"] + [own]})

    def test_non_git_installers_fail_before_live_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "not-a-repo"
            scripts_lib = repo / "scripts/lib"
            scripts_lib.mkdir(parents=True)
            for name in INSTALLERS:
                shutil.copy2(ROOT / name, repo / name)
            shutil.copy2(
                ROOT / "scripts/lib/resolve_harness_root.sh",
                scripts_lib / "resolve_harness_root.sh",
            )
            targets = {
                "install-grok-hooks.sh": Path(".grok/hooks/harness.json"),
                "install-kimi-hooks.sh": Path(".kimi-code/config.toml"),
            }
            before = b'{"user_owned":"untouched"}\n'
            for name, relative in targets.items():
                with self.subTest(installer=name):
                    home = root / f"home-{name}"
                    config = home / relative
                    config.parent.mkdir(parents=True)
                    config.write_bytes(before)
                    env = {
                        **os.environ,
                        "HOME": str(home),
                        "GIT_CEILING_DIRECTORIES": str(root),
                    }
                    env["KIMI_CODE_HOME"] = str(home / ".kimi-code")
                    result = subprocess.run(
                        ["bash", str(repo / name)],
                        cwd=repo,
                        env=env,
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(
                        "cannot resolve canonical checkout", result.stderr
                    )
                    self.assertEqual(config.read_bytes(), before)
                    self.assertFalse(
                        (home / "sanada_backup_persistent").exists()
                    )


if __name__ == "__main__":
    unittest.main()
