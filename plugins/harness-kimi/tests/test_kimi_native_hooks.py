#!/usr/bin/env python3
"""Verify the harness-kimi native-hook port (gh #54).

Covers:
  - harness-core PreToolUse guards accept Kimi's native payload shape and emit
    the hookSpecificOutput deny JSON Kimi honors (verified against 0.28.1).
  - lib.sh absorbs the two Kimi deltas: PostToolUse `.tool_output` (plain
    string) and wire.jsonl resolution from `.session_id`.
  - install-kimi-hooks.sh merges a valid [[hooks]] block into config.toml
    idempotently, preserving the user's own settings; uninstaller removes it.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]  # plugins/harness-kimi/tests -> repo root
CORE_HOOKS = REPO / "plugins" / "harness-core" / "hooks"
INSTALLER = REPO / "install-kimi-hooks.sh"
UNINSTALLER = REPO / "uninstall-kimi-hooks.sh"

sys.path.insert(0, str(REPO / "scripts" / "lib"))
import render_kimi_hooks


def run_hook(script: Path, payload: dict, env_extra: dict | None = None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["bash", str(script)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


def kimi_payload(command: str, event: str = "PreToolUse") -> dict:
    p = {
        "hook_event_name": event,
        "session_id": "session_00000000-0000-0000-0000-000000000000",
        "cwd": "/tmp",
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }
    if event == "PostToolUse":
        p["tool_call_id"] = "tc_1"
    return p


class TestPreToolUseGuard(unittest.TestCase):
    GUARD = CORE_HOOKS / "bash_command_guard.sh"

    def test_forbidden_command_denied(self):
        r = run_hook(self.GUARD, kimi_payload("sops -d secrets.enc.yaml"))
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(r.stdout)
        self.assertEqual(
            doc["hookSpecificOutput"]["permissionDecision"], "deny",
            f"expected deny JSON, got: {r.stdout!r}")

    def test_benign_command_allowed(self):
        r = run_hook(self.GUARD, kimi_payload("git status"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('"permissionDecision": "deny"', r.stdout)
        self.assertNotIn('"permissionDecision":"deny"', r.stdout)


class TestLibKimiCompat(unittest.TestCase):
    def _source_and_run(self, body: str, payload: dict, env_extra: dict | None = None):
        script = (
            f'source "{CORE_HOOKS}/lib.sh"\n'
            "HOOK_INPUT=$(cat); export HOOK_INPUT\n" + body
        )
        env = dict(os.environ)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            ["bash", "-c", script],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )

    def test_parse_tool_output_reads_tool_output_string(self):
        # Kimi PostToolUse carries the result as a plain string under .tool_output.
        p = kimi_payload("echo x", event="PostToolUse")
        p["tool_output"] = "postgres://user:secretpw@db:5432/x\n"
        r = self._source_and_run("parse_tool_output", p)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("postgres://user:secretpw@", r.stdout)

    def test_active_jsonl_resolves_wire_jsonl_by_session_id(self):
        tmp = Path(tempfile.mkdtemp(prefix="kimi_home_test_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        sid = "session_11111111-2222-3333-4444-555555555555"
        wire = tmp / "sessions" / "wd_proj_deadbeef" / sid / "agents" / "main" / "wire.jsonl"
        wire.parent.mkdir(parents=True)
        wire.write_text('{"type":"metadata"}\n')
        r = self._source_and_run(
            "active_jsonl", {"session_id": sid},
            env_extra={"KIMI_CODE_HOME": str(tmp)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), str(wire))


class TestInstaller(unittest.TestCase):
    MARK_BEGIN = "# >>> harness-kimi hooks"
    MARK_END = "# <<< harness-kimi hooks <<<"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kimi_install_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.kimi_home = self.tmp / "kimi-home"
        self.kimi_home.mkdir()
        self.config = self.kimi_home / "config.toml"
        self.config.write_text(
            'default_model = "kimi-code/k3"\n\n[thinking]\nenabled = true\n')
        self.env = dict(os.environ, KIMI_CODE_HOME=str(self.kimi_home))

    def _run(self, script: Path):
        return subprocess.run(
            ["bash", str(script)], capture_output=True, text=True,
            env=self.env, timeout=60)

    def test_install_is_idempotent_and_preserves_settings(self):
        for _ in range(2):
            r = self._run(INSTALLER)
            self.assertEqual(r.returncode, 0, r.stderr)
        text = self.config.read_text()
        # user's own settings survive
        self.assertIn('default_model = "kimi-code/k3"', text)
        self.assertIn("[thinking]", text)
        # exactly one marker block after two installs
        self.assertEqual(text.count("# >>> harness-kimi hooks"), 1)
        self.assertEqual(text.count("# <<< harness-kimi hooks <<<"), 1)
        # valid TOML, [[hooks]] entries carry only the four allowed fields
        import tomllib
        doc = tomllib.loads(text)
        hooks = doc.get("hooks", [])
        self.assertGreater(len(hooks), 0)
        for h in hooks:
            self.assertLessEqual(set(h), {"event", "matcher", "command", "timeout"})
            self.assertIn("event", h)
            self.assertIn("command", h)
        # hooks.json uses a cache-safe dispatcher command for this hook. The
        # installer must still resolve its authoritative event/matcher/timeout.
        sanada = [
            h for h in hooks
            if h["command"].endswith("/harness-core/hooks/sanada_autobackup.sh")
        ]
        self.assertEqual(len(sanada), 1)
        self.assertEqual(
            {k: sanada[0][k] for k in ("event", "matcher", "timeout")},
            {"event": "PreToolUse", "matcher": "Bash|Monitor|monitor", "timeout": 12},
        )
        # lifecycle events carry no matcher
        for h in hooks:
            if h["event"] == "UserPromptSubmit":
                self.assertNotIn("matcher", h)

    def test_install_migrates_legacy_duplicates_and_preserves_user_hook(self):
        self.assertEqual(self._run(INSTALLER).returncode, 0)
        generated = self.config.read_text()
        begin = generated.index(self.MARK_BEGIN)
        marker_end = generated.index(self.MARK_END) + len(self.MARK_END)
        block = generated[begin:marker_end]
        inner = block.split("\n", 1)[1].rsplit(self.MARK_END, 1)[0]
        prefix = generated[:begin]
        user_hook = (
            "[[hooks]]\n"
            "event = 'Notification'\n"
            "command = 'printf user-owned-kimi-hook'\n"
            "timeout = 5\n"
        )
        self.config.write_text(prefix + inner + block + "\n" + user_hook)

        result = self._run(INSTALLER)
        self.assertEqual(result.returncode, 0, result.stderr)
        import tomllib

        text = self.config.read_text()
        hooks = tomllib.loads(text)["hooks"]
        owned = [
            item
            for item in hooks
            if "/plugins/harness-" in item.get("command", "")
        ]
        credential = [
            item
            for item in owned
            if "credential_file_read_guard.sh" in item["command"]
        ]
        expected = render_kimi_hooks.entries(REPO / "plugins/cross_cli_hooks.json", REPO)
        self.assertEqual(len(owned), len(expected))
        self.assertEqual(len(credential), 2)
        self.assertIn("user-owned-kimi-hook", text)
        first = self.config.read_bytes()
        self.assertEqual(self._run(INSTALLER).returncode, 0)
        self.assertEqual(self.config.read_bytes(), first)

    def test_ambiguous_markers_fail_without_changing_config(self):
        before = (
            'default_model = "kimi-code/k3"\n'
            "# >>> harness-kimi hooks "
            "(generated by install-kimi-hooks.sh — do not edit) >>>\n"
            "# >>> harness-kimi hooks "
            "(generated by install-kimi-hooks.sh — do not edit) >>>\n"
            "# <<< harness-kimi hooks <<<\n"
        ).encode()
        self.config.write_bytes(before)
        result = self._run(INSTALLER)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expected zero or one ordered", result.stderr)
        self.assertEqual(self.config.read_bytes(), before)

    def test_install_preserves_symlink_and_target_mode(self):
        target = self.tmp / "dotfiles-kimi-config.toml"
        target.write_text('default_model = "symlinked-setting"\n')
        target.chmod(0o640)
        self.config.unlink()
        self.config.symlink_to(target)

        result = self._run(INSTALLER)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.config.is_symlink())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
        self.assertIn("symlinked-setting", target.read_text())
        self.assertIn(self.MARK_BEGIN, target.read_text())

    def test_uninstall_removes_block_and_keeps_settings(self):
        self.assertEqual(self._run(INSTALLER).returncode, 0)
        r = self._run(UNINSTALLER)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.config.read_text()
        self.assertNotIn("harness-kimi hooks", text)
        self.assertIn('default_model = "kimi-code/k3"', text)
        import tomllib
        tomllib.loads(text)  # still valid TOML

    def test_dispatcher_trailing_args_do_not_enter_hook_name(self):
        repo = (self.tmp / "repo").resolve()
        repo.mkdir()
        shutil.copy2(INSTALLER, repo / "install-kimi-hooks.sh")
        # The generator imports the shared chassis stamp helper (#177), so a
        # synthetic repo has to carry it: the installer's dependencies are part
        # of the contract this fixture stands in for.
        lib = repo / "scripts" / "lib"
        lib.mkdir(parents=True)
        shutil.copy2(REPO / "scripts" / "lib" / "chassis_stamp.py", lib / "chassis_stamp.py")
        shutil.copy2(REPO / "scripts" / "lib" / "cross_cli_externals.py", lib / "cross_cli_externals.py")
        shutil.copy2(
            REPO / "scripts" / "lib" / "resolve_harness_root.sh",
            lib / "resolve_harness_root.sh",
        )
        shutil.copy2(
            REPO / "scripts" / "lib" / "render_kimi_hooks.py",
            lib / "render_kimi_hooks.py",
        )
        plugins = repo / "plugins"
        plugins.mkdir(parents=True)
        shutil.copy2(
            REPO / "plugins" / "cross_cli_hooks.json",
            plugins / "cross_cli_hooks.json",
        )
        overlay_path = plugins / "cross_cli_hooks.json"
        overlay = json.loads(overlay_path.read_text())
        overlay["kimi"]["hooks"] = [
            (
                hook + " --snapshot 2>/dev/null || exit 0"
                if hook == "harness-core/hooks/sanada_autobackup.sh"
                else hook
            )
            for hook in overlay["kimi"]["hooks"]
        ]
        overlay_path.write_text(json.dumps(overlay))
        for plugin in ("harness-core", "harness-rails"):
            hooks_dir = plugins / plugin / "hooks"
            hooks_dir.mkdir(parents=True)
            shutil.copy2(
                REPO / "plugins" / plugin / "hooks" / "hooks.json",
                hooks_dir / "hooks.json",
            )

        core_hooks_path = plugins / "harness-core" / "hooks" / "hooks.json"
        core_hooks = json.loads(core_hooks_path.read_text())
        for block in core_hooks["hooks"]["PreToolUse"]:
            for hook in block["hooks"]:
                if "hooks/sanada_autobackup.sh" in hook["command"]:
                    hook["command"] += (
                        " --config /tmp/hooks/config.json"
                        " --snapshot 2>/dev/null || exit 0"
                    )
        core_hooks_path.write_text(json.dumps(core_hooks))
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)

        kimi_home = self.tmp / "trailing-args-kimi-home"
        kimi_home.mkdir()
        env = dict(
            self.env,
            HOME=str(self.tmp / "home"),
            KIMI_CODE_HOME=str(kimi_home),
        )
        r = subprocess.run(
            ["bash", str(repo / "install-kimi-hooks.sh")],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

        import tomllib
        hooks = tomllib.loads((kimi_home / "config.toml").read_text())["hooks"]
        sanada = [
            hook for hook in hooks
            if (
                "/harness-core/hooks/sanada_autobackup.sh --snapshot "
                "2>/dev/null || exit 0"
            ) in hook["command"]
        ]
        self.assertEqual(len(sanada), 1)
        self.assertEqual(
            {key: sanada[0][key] for key in ("event", "matcher", "timeout")},
            {"event": "PreToolUse", "matcher": "Bash|Monitor|monitor", "timeout": 12},
        )


if __name__ == "__main__":
    unittest.main()
