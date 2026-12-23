#!/usr/bin/env python3
"""retire_live_hook.py removes exactly one registration or nothing (#497).

The live configs are produced by the real sync and the real Kimi renderer from a
fixture checkout whose first commit still registers the two Stage 2 hooks, in a
scratch HOME with Git's environment and config isolated before the first Git
call. Nothing outside the temporary directory is read or written.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.dont_write_bytecode = True
import render_kimi_hooks  # noqa: E402
import retire_live_hook as tool  # noqa: E402

PREFIX = ("test -x \"${HOME}/.local/bin/harness-hook\" && grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "
          "\"${HOME}/.local/bin/harness-hook\" 2>/dev/null || ")
CODE_REVIEW = "harness-core/hooks/code_review_suggest.sh"
FORMATION = "harness-formation/hooks/formation_suggest.sh"
PROTECTIONS = ("bash_command_guard.sh", "branch_policy_guard.sh", "sanada_autobackup.sh",
               "credential_scrub.sh", "credential_value_scrub.sh")


def dispatcher(plugin: str, name: str, timeout: int) -> dict:
    return {"type": "command", "timeout": timeout,
            "command": PREFIX + f'exec bash "${{CLAUDE_PLUGIN_ROOT}}/hooks/{name}"; '
                                f'exec "${{HOME}}/.local/bin/harness-hook" {plugin} hooks/{name}'}


def isolated_env(tmp: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(PYTHONDONTWRITEBYTECODE="1", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TEMPLATE_DIR="", GIT_TERMINAL_PROMPT="0")
    for name in ("HOME", "CODEX_HOME", "KIMI_CODE_HOME", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME"):
        env[name] = tempfile.mkdtemp(dir=tmp, prefix=name.lower() + "-")
    return env


class RetireLiveHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = isolated_env(self.tmp)  # before any Git call
        self.home = Path(self.env["HOME"])
        self.repo = self.tmp / "repo"
        shutil.copytree(ROOT / "plugins", self.repo / "plugins", symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "scripts", self.repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        self.git("init", "-q")
        # Commit A: the manifests before Stage 2, with both hooks registered.
        core = self.repo / "plugins/harness-core/hooks/hooks.json"
        formation = self.repo / "plugins/harness-formation/hooks/hooks.json"
        overlay = self.repo / "plugins/cross_cli_hooks.json"
        self.after = {p: p.read_text() for p in (core, formation, overlay)}
        data = json.loads(core.read_text())
        next(b for b in data["hooks"]["UserPromptSubmit"] if "matcher" not in b)["hooks"].append(
            dispatcher("harness-core", "code_review_suggest.sh", 5))
        core.write_text(json.dumps(data, indent=2))
        data = json.loads(formation.read_text())
        data["hooks"]["UserPromptSubmit"][0]["hooks"].insert(0, dispatcher("harness-formation", "formation_suggest.sh", 3))
        formation.write_text(json.dumps(data, indent=2))
        data = json.loads(overlay.read_text())
        data["kimi"]["hooks"].append(CODE_REVIEW)
        overlay.write_text(json.dumps(data, indent=2))
        for rel in (CODE_REVIEW, FORMATION):
            (self.repo / "plugins" / rel).write_text("#!/bin/bash\nexit 0\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "A")
        self.rev = self.git("rev-parse", "HEAD").strip()
        (self.home / ".claude/hooks").mkdir(parents=True)
        self.settings = self.home / ".claude/settings.json"
        self.kimi = Path(self.env["KIMI_CODE_HOME"]) / "config.toml"

    def commit_b(self) -> None:
        """Commit B: Stage 2 applied (entries and files gone)."""
        for path, text in self.after.items():
            path.write_text(text)
        for rel in (CODE_REVIEW, FORMATION):
            (self.repo / "plugins" / rel).unlink()
        self.git("add", "-A")
        self.git("commit", "-qm", "B")

    def git(self, *args: str) -> str:
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
               "-c", "core.hooksPath=/dev/null", *args]
        return subprocess.run(cmd, cwd=self.repo, env=self.env, check=True, capture_output=True, text=True).stdout

    def remove(self, cli: str, hook: str, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(self.repo / "scripts/retire_live_hook.py"), "--cli", cli,
                               "--hook", hook, "--rev", self.rev, *extra],
                              cwd=self.tmp, env=self.env, capture_output=True, text=True)

    def backups(self) -> list[Path]:
        root = self.home / "sanada_backup_persistent"
        return sorted(root.iterdir()) if root.exists() else []

    def record(self, proc: subprocess.CompletedProcess) -> Path:
        line = next(line for line in proc.stdout.splitlines() if line.startswith("record: "))
        return Path(line.split(": ", 1)[1])

    def assert_refused(self, proc: subprocess.CompletedProcess, path: Path, snapshot: bytes, records: int = 0) -> None:
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(path.read_bytes(), snapshot)
        self.assertEqual(len([p for b in self.backups() for p in b.iterdir() if p.name == "removed.json"]), records)

    # ---- Claude --------------------------------------------------------------

    def sync_a(self, extra: dict | None = None) -> dict:
        self.settings.write_text(json.dumps({"model": "keep", "hooks": extra or {}}))
        result = subprocess.run([sys.executable, "-B", str(self.repo / "scripts/sync_hooks_to_live.py"),
                                 "--ts", "19700101_000000"], cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        shutil.rmtree(self.home / "sanada_backup_persistent")
        return json.loads(self.settings.read_text())

    def test_claude_removes_only_the_two_entries(self) -> None:
        standard = self.sync_a()
        official = {n: next(h for b in standard["hooks"]["UserPromptSubmit"] for h in b["hooks"] if n in h["command"])
                    for n in ("code_review_suggest.sh", "formation_suggest.sh")}
        personal = [
            {"matcher": "", "hooks": [official["code_review_suggest.sh"]]},          # other block attributes
            {"hooks": [dict(official["formation_suggest.sh"], statusMessage="mine")]},  # other hook attribute
            {"hooks": [{"type": "command", "command": "bash ~/.claude/hooks/personal.sh"}]},
        ]
        start = self.sync_a({"UserPromptSubmit": personal})
        start["hooks"]["UserPromptSubmit"].append({"matcher": "notes", "hooks": []})  # sync drops empty blocks
        self.settings.write_text(json.dumps(start, indent=2))
        self.commit_b()

        records = []
        for hook in (CODE_REVIEW, FORMATION):
            dry = self.remove("claude", hook, "--dry-run")
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertIn("[UserPromptSubmit]", dry.stdout)
            proc = self.remove("claude", hook)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("entries equal to what sync wrote: 1", proc.stdout)
            records.append(self.record(proc))
        expected = json.loads(json.dumps(start))
        for block in expected["hooks"]["UserPromptSubmit"]:
            if "matcher" not in block:
                block["hooks"] = [h for h in block["hooks"] if h not in official.values()]
        self.assertEqual(json.loads(self.settings.read_text()), expected)  # whole document, blocks included
        for name in PROTECTIONS:
            self.assertIn(name, self.settings.read_text())
        self.assertEqual(json.loads((records[0].parent / "original").read_text()), start)

        # The record alone is enough to put the entries back by hand (runbook § Rollback).
        doc = json.loads(self.settings.read_text())
        for path in reversed(records):
            rec = json.loads(path.read_text())
            self.assertFalse(rec["block_removed"])
            doc["hooks"][rec["event"]][rec["block_index"]]["hooks"].insert(rec["hook_index"], rec["hook"])
        self.assertEqual(doc, start)

        snapshot = self.settings.read_bytes()
        self.assert_refused(self.remove("claude", CODE_REVIEW), self.settings, snapshot, records=2)

    def test_claude_refuses_ambiguous_or_unreadable_input(self) -> None:
        standard = self.sync_a()
        self.commit_b()
        text = json.dumps(standard, indent=2)
        doubled = json.loads(text)
        block = next(b for b in doubled["hooks"]["UserPromptSubmit"] if "matcher" not in b)
        block["hooks"].append(next(h for h in block["hooks"] if "code_review_suggest" in h["command"]))
        bad_matcher = json.loads(text)
        bad_matcher["hooks"]["Notification"] = [{"matcher": 7, "hooks": [{"type": "command", "command": "true"}]}]
        cases = {
            # The last of two equal keys wins in json.loads: the personal one would be lost.
            "duplicate key": text.replace('"UserPromptSubmit": [',
                                          '"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "mine"}]}],\n'
                                          '    "UserPromptSubmit": [', 1),
            "non-finite number": text.replace('"model": "keep"', '"model": "keep", "n": 1e400'),
            "two equal entries": json.dumps(doubled),
            "drift check cannot read it": json.dumps(bad_matcher),
        }
        for label, content in cases.items():
            with self.subTest(label):
                self.settings.write_text(content)
                snapshot = self.settings.read_bytes()
                self.assert_refused(self.remove("claude", CODE_REVIEW), self.settings, snapshot)

    def test_claude_drops_only_the_block_it_emptied(self) -> None:
        doc = self.sync_a()
        self.commit_b()
        blocks = doc["hooks"]["UserPromptSubmit"]
        shared = next(b for b in blocks if "matcher" not in b)
        hook = next(h for h in shared["hooks"] if "code_review_suggest" in h["command"])
        shared["hooks"].remove(hook)
        blocks += [{"hooks": [hook]}, {"matcher": "notes", "hooks": []}]
        self.settings.write_text(json.dumps(doc, indent=2))
        proc = self.remove("claude", CODE_REVIEW)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        rec = json.loads(self.record(proc).read_text())
        self.assertTrue(rec["block_removed"])
        blocks.pop(-2)
        self.assertEqual(json.loads(self.settings.read_text()), doc)

    def test_claude_refuses_a_symlink(self) -> None:
        self.sync_a()
        self.commit_b()
        real = self.home / "real-settings.json"
        self.settings.rename(real)
        self.settings.symlink_to(real)
        snapshot = real.read_bytes()
        proc = self.remove("claude", CODE_REVIEW)
        self.assert_refused(proc, real, snapshot)
        self.assertTrue(self.settings.is_symlink())

    def test_claude_matches_every_attribute(self) -> None:
        # credential_file_read_guard.sh carries onFailure: a copy without it is personal.
        standard = self.sync_a()
        name = "credential_file_read_guard.sh"
        official = [(b, h) for b in standard["hooks"]["PreToolUse"] for h in b["hooks"] if name in h["command"]]
        self.assertEqual(len(official), 2)
        self.assertTrue(all("onFailure" in h for _, h in official))
        block, hook = official[0]
        copy = {k: v for k, v in hook.items() if k != "onFailure"}
        doc = json.loads(self.settings.read_text())
        for b in doc["hooks"]["PreToolUse"]:
            if b.get("matcher") == official[1][0].get("matcher"):
                b["hooks"] = [h for h in b["hooks"] if name not in h["command"]]  # one official left
            if b.get("matcher") == block.get("matcher"):
                b["hooks"].append(copy)
        self.settings.write_text(json.dumps(doc))
        proc = self.remove("claude", "harness-core/hooks/" + name)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        for b in doc["hooks"]["PreToolUse"]:
            if b.get("matcher") == block.get("matcher"):
                b["hooks"].remove(hook)
        self.assertEqual(json.loads(self.settings.read_text()), doc)

    def test_a_concurrent_write_aborts_the_rename(self) -> None:
        self.sync_a()
        self.commit_b()
        other = json.loads(self.settings.read_text())
        other["hooks"]["Notification"] = [{"hooks": [{"type": "command", "command": "true"}]}]
        other_bytes = json.dumps(other).encode()
        real_fsync = os.fsync

        def fsync_then_other_writer(fd):
            real_fsync(fd)
            self.settings.write_bytes(other_bytes)

        args = ["--cli", "claude", "--hook", CODE_REVIEW, "--rev", self.rev, "--repo", str(self.repo),
                "--file", str(self.settings)]
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(tool.sync, "LIVE_HOOKS", str(self.home / ".claude/hooks")), \
                mock.patch.object(tool.os, "fsync", fsync_then_other_writer), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = tool.main(args)
        self.assertEqual(code, 1, out.getvalue() + err.getvalue())
        self.assertIn("changed while this ran", err.getvalue())
        self.assertEqual(self.settings.read_bytes(), other_bytes)
        self.assertEqual(sorted(p.name for b in self.backups() for p in b.iterdir()), ["original"])
        self.assertEqual(sorted(os.listdir(self.settings.parent)), ["hooks", "settings.json"])

    # ---- Kimi ----------------------------------------------------------------

    def kimi_a(self, before: str = "", after: str = "") -> str:
        expected = render_kimi_hooks.entries(self.repo / "plugins/cross_cli_hooks.json", self.repo)
        text, _ = render_kimi_hooks.merge_config(before, expected)
        self.kimi.write_text(text + after)
        return self.kimi.read_text()

    def test_kimi_removes_only_the_entry(self) -> None:
        other_clone = ("\n[[hooks]]\nevent = 'PreToolUse'\nmatcher = 'Bash'\n"
                       "command = 'bash /elsewhere/claude-harness/plugins/harness-core/hooks/branch_policy_guard.sh'\n"
                       "timeout = 5\n")
        start = self.kimi_a("default_model = 'k2'\n\n[[hooks]]\nevent = 'Stop'\ncommand = 'true'\n\n", other_clone)
        expected_a = render_kimi_hooks.entries(self.repo / "plugins/cross_cli_hooks.json", self.repo)
        # The installer's own check counts the other clone's entry as a duplicate; it must say the same after.
        problems = render_kimi_hooks.verify_config(start, expected_a)
        self.assertEqual(len(problems), 1)
        self.commit_b()
        proc = self.remove("kimi", CODE_REVIEW)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("registrations equal to what the installer wrote: 1", proc.stdout)
        rec = json.loads(self.record(proc).read_text())
        self.assertEqual((self.record(proc).parent / "section.toml").read_text(), rec["section"])
        before, after = tomllib.loads(start), tomllib.loads(self.kimi.read_text())
        gone = [h for h in before["hooks"] if "code_review_suggest" in h["command"]]
        self.assertEqual(len(gone), 1)
        self.assertEqual(after, dict(before, hooks=[h for h in before["hooks"] if h not in gone]))
        self.assertEqual(self.kimi.read_text(), start.replace(rec["section"], "", 1))
        self.assertTrue(self.kimi.read_text().endswith(other_clone))
        expected_b = render_kimi_hooks.entries(self.repo / "plugins/cross_cli_hooks.json", self.repo)
        self.assertEqual(render_kimi_hooks.verify_config(self.kimi.read_text(), expected_b), problems)

        # Rollback by hand: the recorded section goes back before the end marker.
        text = self.kimi.read_text()
        end = text.index(render_kimi_hooks.MARK_END)
        restored = text[:end] + rec["section"] + text[end:]
        self.assertEqual(sorted(map(json.dumps, tomllib.loads(restored)["hooks"])), sorted(map(json.dumps, before["hooks"])))
        self.assertEqual(render_kimi_hooks.verify_config(restored, expected_a), problems)

    def test_kimi_refuses_a_key_below_the_end_marker(self) -> None:
        # The marker is a comment: a key after it belongs to the last table, code_review_suggest.sh.
        self.kimi_a(after="matcher = 'mine'\n")
        self.commit_b()
        snapshot = self.kimi.read_bytes()
        self.assert_refused(self.remove("kimi", CODE_REVIEW), self.kimi, snapshot)
        self.assertEqual(self.backups(), [])

    def test_kimi_entry_outside_the_block_is_not_removed(self) -> None:
        text = self.kimi_a()
        begin = text.index(render_kimi_hooks.MARK_BEGIN)
        end = text.index(render_kimi_hooks.MARK_END)
        section = text[text.rindex("[[hooks]]", 0, end):end]
        self.assertIn("code_review_suggest", section)
        moved = text[:begin] + section + text[begin:].replace(section, "")
        self.kimi.write_text(moved)
        self.assert_refused(self.remove("kimi", CODE_REVIEW), self.kimi, moved.encode())


class GitEnvironmentIsolationTest(unittest.TestCase):
    def test_inherited_git_variables_do_not_reach_another_repository(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            decoy = Path(tmp) / "decoy"
            decoy.mkdir()
            env = isolated_env(Path(tmp))
            subprocess.run(["git", "init", "-q", str(decoy)], env=env, check=True)
            subprocess.run(["git", "-C", str(decoy), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                            "commit", "-q", "--allow-empty", "-m", "decoy"], env=env, check=True)
            (decoy / "sentinel.txt").write_text("untracked\n")
            ref = subprocess.run(["git", "-C", str(decoy), "rev-parse", "HEAD"], env=env, capture_output=True,
                                 text=True, check=True).stdout
            index = (decoy / ".git/index").read_bytes() if (decoy / ".git/index").exists() else None
            leak = {"GIT_DIR": str(decoy / ".git"), "GIT_WORK_TREE": str(decoy),
                    "GIT_INDEX_FILE": str(decoy / ".git/index")}
            with mock.patch.dict(os.environ, leak):
                case = RetireLiveHookTest("test_kimi_refuses_a_key_below_the_end_marker")
                result = unittest.TestResult()
                case.run(result)
            self.assertEqual(result.errors + result.failures, [])
            self.assertEqual(subprocess.run(["git", "-C", str(decoy), "rev-parse", "HEAD"], env=env,
                                            capture_output=True, text=True).stdout, ref)
            self.assertEqual((decoy / ".git/index").read_bytes() if (decoy / ".git/index").exists() else None, index)
            self.assertEqual(sorted(p.name for p in decoy.iterdir()), [".git", "sentinel.txt"])


if __name__ == "__main__":
    unittest.main()
