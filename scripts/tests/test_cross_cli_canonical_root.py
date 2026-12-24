#!/usr/bin/env python3
"""Cross-CLI live wiring must never retain a disposable caller worktree."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock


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


class CrossCliCanonicalRootTest(unittest.TestCase):
    def setUp(self) -> None:
        # Every subprocess (git included) inherits isolated CLI homes, never the real ones.
        isolated = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, isolated)
        homes = {name: tempfile.mkdtemp(dir=isolated, prefix=name.lower() + "-")
                 for name in ("HOME", "CODEX_HOME", "KIMI_CODE_HOME", "CLAUDE_CONFIG_DIR")}
        patcher = unittest.mock.patch.dict(os.environ, homes)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_fixture(self, root: Path) -> tuple[Path, Path]:
        primary = root / "primary"
        linked = root / "linked"
        primary.mkdir()
        for name in INSTALLERS:
            shutil.copy2(ROOT / name, primary / name)
        shutil.copytree(ROOT / "plugins", primary / "plugins", symlinks=True)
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

    def make_sync_fixture(self, root: Path) -> tuple[Path, Path, Path]:
        """Give the sync tests their own dispatcher in the canonical checkout."""
        primary, linked = self.make_fixture(root)
        sync = shutil.copy2(ROOT / "scripts/sync_hooks_to_live.py", linked / "scripts")
        hooks = primary / "plugins/harness-core/hooks"
        (hooks / "sync_fixture.sh").write_text("#!/bin/sh\nexit 0\n")
        manifest = hooks / "hooks.json"
        payload = json.loads(manifest.read_text())
        command = (
            'test -x "${HOME}/.local/bin/harness-hook" && '
            "grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "
            '"${HOME}/.local/bin/harness-hook" 2>/dev/null || '
            'exec bash "${CLAUDE_PLUGIN_ROOT}/hooks/sync_fixture.sh"; '
            'exec "${HOME}/.local/bin/harness-hook" harness-core hooks/sync_fixture.sh'
        )
        payload["hooks"].setdefault("UserPromptSubmit", []).append({
            "hooks": [{"type": "command", "command": command, "timeout": 5}],
        })
        manifest.write_text(json.dumps(payload))
        return primary, linked, sync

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
            **os.environ,
            "HOME": str(home),
            "KIMI_CODE_HOME": str(home / ".kimi-code"),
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

            # Same commands and counts, but the failure hook is wired to success twice.
            grok = json.loads(configs[0].read_text())
            events = grok["hooks"]
            events["PostToolUse"].extend(events.pop("PostToolUseFailure"))
            configs[0].write_text(json.dumps(grok))
            drift = subprocess.run(
                ["bash", str(linked / "scripts/check_cross_cli_hooks.sh"), "--live"],
                cwd=linked, env=env, text=True, capture_output=True,
            )
            self.assertEqual(drift.returncode, 1)
            self.assertIn("grok harness.json hook set differs", drift.stderr)

    def test_claude_sync_preserves_external_hooks_in_shared_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            primary, linked, sync = self.make_sync_fixture(root)
            home = root / "home"
            env = {**os.environ, "HOME": str(home)}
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
                "command": f'MODE=check LABEL="two words" sh "{live}/hooks/sync_fixture.sh" --old',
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

            run("python3", sync, cwd=linked, env=env)
            first = settings.read_bytes()
            hooks = json.loads(first)["hooks"]
            self.assertEqual(hooks["UserPromptSubmit"][-2:], external)
            self.assertNotIn({"hooks": [stale]}, hooks["UserPromptSubmit"])
            self.assertIn({"matcher": "Bash", "hooks": [watcher, old_bin, prompt]}, hooks["PreToolUse"])
            self.assertNotIn(b"${CLAUDE_PLUGIN_ROOT}", first)
            self.assertIn(f"{live}/hooks/sync_fixture.sh".encode(), first)
            run("python3", sync, cwd=linked, env=env)
            self.assertEqual(settings.read_bytes(), first)

            checked = subprocess.run(
                ["python3", str(ROOT / "scripts/check_hook_wiring_drift.py"),
                 "--plugins", str(primary / "plugins")], cwd=primary, env=env, capture_output=True, text=True,
            )
            self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
            self.assertIn("UNCHECKED", checked.stdout)
            self.assertIn("[UserPromptSubmit] 2", checked.stdout)
            self.assertIn("[PreToolUse] 1", checked.stdout)
            self.assertNotIn("DUPLICATE", checked.stdout)
            self.assertIn("[PreToolUse] old", checked.stdout)
            self.assertNotIn("--hook", checked.stdout)
            self.assertNotIn("--format", checked.stdout)

    def test_claude_sync_resolves_aliases_and_reports_uncertain_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            primary, linked, sync = self.make_sync_fixture(root)
            home = root / "home"
            env = {**os.environ, "HOME": str(home)}
            live = home / ".claude"
            (live / "hooks").mkdir(parents=True)
            settings = live / "settings.json"
            alias = root / "linked hooks"
            alias.symlink_to(live / "hooks", target_is_directory=True)
            manifest = primary / "plugins/harness-core/hooks/hooks.json"
            blocks = json.loads(manifest.read_text())["hooks"]["UserPromptSubmit"]
            dispatcher = next(h["command"] for b in blocks for h in b["hooks"]
                              if "sync_fixture.sh" in h["command"])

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

            linked_script = alias / "sync_fixture.sh"
            linked_script.symlink_to(root / "missing/sync_fixture.sh")
            canonical = sync_prompts(stale(linked_script))
            self.assertFalse(linked_script.is_symlink())
            self.assertEqual(linked_script.read_bytes(), (manifest.parent / linked_script.name).read_bytes())
            fixture_commands = [
                h["command"] for b in canonical["UserPromptSubmit"] for h in b["hooks"]
                if "sync_fixture.sh" in h["command"]
            ]
            self.assertEqual(fixture_commands, [dispatcher.replace("${CLAUDE_PLUGIN_ROOT}", str(live))])

            removed = {"hooks": [{
                "type": "command", "command": dispatcher.replace("sync_fixture.sh", "removed_hook.sh"),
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
                ("relative", Path(".claude/hooks/sync_fixture.sh")),
            ):
                with self.subTest(alias=kind):
                    prompts = [stale(path)] + canonical["UserPromptSubmit"]
                    duplicate = root / f"duplicate-{kind}.json"
                    duplicate.write_text(json.dumps({"hooks": {**canonical, "UserPromptSubmit": prompts}}))
                    checked = drift(duplicate)
                    self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
                    self.assertIn("DUPLICATE", checked.stdout)
                    self.assertIn("[UserPromptSubmit] sync_fixture.sh (live=2, plugin=1)", checked.stdout)
                    self.assertNotIn("ORPHAN", checked.stdout)
                    self.assertNotIn("credential_file_read_guard.sh", checked.stdout)
                    self.assertNotIn("IN SYNC", checked.stdout)
                    self.assertEqual(sync_prompts(*prompts), canonical)

            home_paths = [
                "bash ~/.claude/hooks/sync_fixture.sh --stale",
                "bash $HOME/.claude/hooks/sync_fixture.sh --stale",
                'bash "$HOME/.claude/hooks/sync_fixture.sh" --stale',
                'bash "${HOME}"/.claude/hooks/sync_fixture.sh --stale',
                'MODE="two words" sh ${HOME}/.claude/hooks/sync_fixture.sh --stale',
            ]
            self.assertEqual(sync_prompts({"hooks": [{"type": "command", "command": c} for c in home_paths]}),
                             canonical)

            for command in (
                "bash ../../.claude/hooks/sync_fixture.sh --stale",
                "bash ../.claude/hooks/sync_fixture.sh --stale",
                "bash ./../../.claude/hooks/sync_fixture.sh --stale",
                "bash plugins/harness-core/hooks/sync_fixture.sh --stale",
                "./tools/qwen4-auto --stale",
                "bash sync_fixture.sh --stale",
                'MODE=check bash "../.claude/hooks/sync_fixture.sh" --stale',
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
                retired = {"type": "command", "command": f'bash "{broken}" --retired'}
                for kept in ({"hooks": [retired]}, stale(alias / broken.name)):
                    self.assertEqual(sync_prompts(kept),
                                     {**canonical, "UserPromptSubmit": canonical["UserPromptSubmit"] + [kept]})
                backups = home / "sanada_backup_persistent"
                saved = list(backups.glob("hooks_sync_*/hooks/removed_hook.sh"))
                self.assertEqual([link.readlink() for link in saved], [broken.readlink()] * 2)

    def test_claude_sync_preserves_unparsed_commands_and_retired_dispatchers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            primary, linked, sync = self.make_sync_fixture(root)
            home = root / "home"
            env = {**os.environ, "HOME": str(home)}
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
            block = next(b for b in blocks if any("sync_fixture.sh" in h["command"] for h in b["hooks"]))
            hook = next(h for h in block["hooks"] if "sync_fixture.sh" in h["command"])
            declared = hook["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(live))
            session_end = (
                "nohup bash $HOME/projects/hippocampus-mcp/scripts/session_end_ingest.sh "
                "</dev/null >/dev/null 2>&1 & disown; exit 0"
            )
            session = {"hooks": [{"type": "command", "command": session_end}]}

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

            settings.write_text(json.dumps({"hooks": {}}))
            managed_end = deploy()["SessionEnd"]
            settings.write_text(json.dumps({"hooks": {"SessionEnd": [session]}}))
            canonical = deploy()
            self.assertEqual(canonical["SessionEnd"], [*managed_end, session])
            check(0)
            changed = {"hooks": [{"type": "command", "command": session_end + " "}]}
            settings.write_text(json.dumps({"hooks": {**canonical, "SessionEnd": [*managed_end, changed]}}))
            check(1, "SessionEnd")
            wrapper = root / "libexec/wrap"
            fixture_script = live / "hooks/sync_fixture.sh"
            commands = [
                "bash /home/$USER/.claude/hooks/sync_fixture.sh --stale",
                'bash "/home/$USER/.claude/hooks/sync_fixture.sh" --stale',
                'bash "/home/${USER}/.claude/hooks/sync_fixture.sh" --stale',
                "bash /home/$LOGNAME/.claude/hooks/sync_fixture.sh --stale",
                "bash '$HOME/.claude/hooks/sync_fixture.sh' --stale",
                r"bash \$HOME/.claude/hooks/sync_fixture.sh --stale",
                "bash '${HOME}/.claude/hooks/sync_fixture.sh' --stale",
                r'bash "\$HOME/.claude/hooks/sync_fixture.sh" --stale',
                'bash "$HOME/.claude/hooks/$USER.sh" --stale',
                'bash "~/.claude/hooks/sync_fixture.sh" --stale',
                'bash "${CLAUDE_PLUGIN_ROOT}/hooks/removed_hook.sh" --stale',
                f"{wrapper} {fixture_script} --stale",
                f"bash {wrapper} {fixture_script} --stale",
                f"/usr/bin/nice {fixture_script} --stale",
                f"bash /usr/bin/timeout 5 {fixture_script} --stale",
                f'{wrapper} --shell bash "{live}/hooks/data"',
                f'{wrapper} --file="{primary}/plugins/harness-core/lib/portable.sh"',
                f"{wrapper} /unrelated/path/sync_fixture.sh --stale",
                f"{wrapper} credential_file_read_guard.sh --stale",
                f"{wrapper} --file=/other/custom-check.sh --stale",
                f"bash {fixture_script} .claude/hooks/removed.sh --stale",
                f'{wrapper} --hook "${{CLAUDE_PLUGIN_ROOT}}"',
                "bash -c '../../.claude/hooks/sync_fixture.sh --stale'",
                "bash -c '../tools/qwen4-auto --hook'",
                "bash -c 'bash .claude/hooks/sync_fixture.sh --stale'",
                "sh -c './tools/qwen4-auto --hook'",
                "bash -c 'bash ../../.claude/hooks/sync_fixture.sh --stale'",
                "bash -c 'echo ../../.claude/hooks/sync_fixture.sh'",
                "bash --rcfile /dev/null ../../.claude/hooks/sync_fixture.sh --stale",
                "bash --rcfile /dev/null .claude/hooks/sync_fixture.sh --stale",
                "bash --rcfile /dev/null work/sub/tool.sh",
                "timeout 5 ../../.claude/hooks/sync_fixture.sh --stale",
                "env -i bash ../../.claude/hooks/sync_fixture.sh --stale",
                "command bash ../../.claude/hooks/sync_fixture.sh --stale",
                "exec bash .claude/hooks/sync_fixture.sh --stale",
                'bash -lc "echo ready"',
                "python3 -m other_tool",
                "python3 other.py --stale",
                "/usr/bin/env MODE=check python3.12 ../tools/other.py --stale",
                "env node ./tools/other.js --stale",
                "bash -e .claude/hooks/sync_fixture.sh",
                "bash .claude/hooks/sync_fixture.sh|cat",
                "bash .claude/hooks/sync_fixture.sh;echo ok",
                "bash .claude/hooks/sync_fixture.sh&&echo ok",
                "bash .claude/hooks/sync_fixture.sh >/dev/null",
                "bash .claude/hooks/sync_fixture.sh\necho ok",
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

            # An exact dispatcher ceases to be trusted as soon as its declaration disappears.
            block["hooks"].remove(hook)
            manifest.write_text(json.dumps(payload))
            settings.write_text(json.dumps({"hooks": canonical}))
            check(1)
            after = deploy()
            self.assertIn(declared, [h["command"] for b in after["UserPromptSubmit"] for h in b["hooks"]])
            check(1)

    def test_claude_sync_keeps_another_clone_and_reports_opaque_hook_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            primary, linked, sync = self.make_sync_fixture(root)
            home = root / "home"
            env = {**os.environ, "HOME": str(home)}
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
                ("UserPromptSubmit", f'bash "{existing}/plugins/harness-core/hooks/sync_fixture.sh"'),
            ):
                with self.subTest(clone=command):
                    both = {**canonical, event: [entry(command)] + canonical[event]}
                    checked = drift(both)
                    self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
                    self.assertIn("DUPLICATE", checked.stdout)
                    self.assertNotIn("IN SYNC", checked.stdout)
                    kept = {**canonical, event: canonical[event] + [entry(command)]}
                    self.assertEqual(deploy(both), kept)
                    self.assertEqual(drift(kept).returncode, 1)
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
                f"HOOK={live}/hooks/sync_fixture.sh /opt/tool/wrap",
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

            # Assignments do not change which managed script runs.
            own = entry("LIB=$HOME/.claude/hooks/lib.sh bash $HOME/.claude/hooks/sync_fixture.sh")
            self.assertEqual(deploy({"UserPromptSubmit": [own]}), canonical)

    def test_hook_scripts_handle_arguments_before_setup(self) -> None:
        home = Path(os.environ["HOME"])
        # Help and usage errors must work without Git, a CLI or a renderer.
        env = {"HOME": str(home), "PATH": str(home / "no-tools")}
        targets = {
            "install-grok-hooks.sh": ".grok/hooks/harness.json",
            "install-kimi-hooks.sh": ".kimi-code/config.toml",
            "uninstall-kimi-hooks.sh": ".kimi-code/config.toml",
            "uninstall-codex-hooks.sh": ".codex/config.toml",
        }
        for target in set(targets.values()):
            config = home / target
            config.parent.mkdir(parents=True)
            config.write_text("{}\n" if config.suffix == ".json" else 'model = "keep"\n')

        def snapshot():
            return {p: p.read_bytes() if p.is_file() else None for p in home.rglob("*")}

        before = snapshot()
        help_args = (("-h",), ("--help",))
        for name, target in targets.items():
            for args in (*help_args, ("--bogus",), ("extra",), ("",), ("--help", "extra")):
                with self.subTest(script=name, args=args):
                    result = subprocess.run(
                        ["/bin/bash", str(ROOT / name), *args], env=env,
                        capture_output=True, text=True, timeout=10,
                    )
                    self.assertEqual(snapshot(), before)
                    self.assertIn(f"Usage: {name}", result.stdout + result.stderr)
                    if args in help_args:
                        self.assertEqual(result.returncode, 0)
                        self.assertEqual(result.stderr, "")
                        self.assertIn(target, result.stdout)
                    else:
                        self.assertEqual(result.returncode, 64)
                        self.assertEqual(result.stdout, "")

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
