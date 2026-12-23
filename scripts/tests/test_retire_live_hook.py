#!/usr/bin/env python3
"""retire_live_hook.py removes exactly one registration and puts back exactly one (#497).

The live configs are produced by the real sync and the real Kimi renderer from a
fixture checkout whose first commit still registers the two Stage 2 hooks, in a
scratch HOME. Nothing outside the temporary directory is read or written.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
import render_kimi_hooks  # noqa: E402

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


class RetireLiveHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        for name in ("HOME", "CODEX_HOME", "KIMI_CODE_HOME", "CLAUDE_CONFIG_DIR"):
            self.env[name] = tempfile.mkdtemp(dir=self.tmp, prefix=name.lower() + "-")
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
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args]
        return subprocess.run(cmd, cwd=self.repo, env=self.env, check=True, capture_output=True, text=True).stdout

    def run_tool(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(self.repo / "scripts/retire_live_hook.py"), *args],
                              cwd=self.tmp, env=self.env, capture_output=True, text=True)

    def remove(self, cli: str, hook: str, *extra: str) -> subprocess.CompletedProcess:
        return self.run_tool("remove", "--cli", cli, "--hook", hook, "--rev", self.rev, *extra)

    def backups(self) -> list[Path]:
        root = self.home / "sanada_backup_persistent"
        return sorted(root.iterdir()) if root.exists() else []

    def backup_of(self, proc: subprocess.CompletedProcess) -> str:
        return next(line for line in proc.stdout.splitlines() if line.startswith("backup ok: ")).split(": ", 1)[1]

    # ---- Claude --------------------------------------------------------------

    def sync_a(self, extra: dict | None = None) -> dict:
        self.settings.write_text(json.dumps({"model": "keep", "hooks": extra or {}}))
        result = subprocess.run([sys.executable, "-B", str(self.repo / "scripts/sync_hooks_to_live.py"),
                                 "--ts", "19700101_000000"], cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        shutil.rmtree(self.home / "sanada_backup_persistent")
        return json.loads(self.settings.read_text())

    @staticmethod
    def flat(doc: dict) -> list[str]:
        return [json.dumps([e, {k: v for k, v in b.items() if k != "hooks"}, h], sort_keys=True)
                for e, bs in doc["hooks"].items() for b in bs for h in b["hooks"]]

    def test_claude_removes_only_the_two_entries_and_reinserts_them(self) -> None:
        standard = self.sync_a()
        official = {n: next(h for b in standard["hooks"]["UserPromptSubmit"] for h in b["hooks"] if n in h["command"])
                    for n in ("code_review_suggest.sh", "formation_suggest.sh")}
        personal = [
            {"matcher": "", "hooks": [official["code_review_suggest.sh"]]},          # other block attributes
            {"hooks": [dict(official["formation_suggest.sh"], statusMessage="mine")]},  # other hook attribute
            {"hooks": [{"type": "command", "command": "bash ~/.claude/hooks/personal.sh"}]},
        ]
        start = self.sync_a({"UserPromptSubmit": personal})
        self.commit_b()
        before = self.flat(start)

        backups = []
        for hook in (CODE_REVIEW, FORMATION):
            proc = self.remove("claude", hook)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("equal to what sync wrote: 1", proc.stdout)
            self.assertIn("drift before -> after:", proc.stdout)
            backups.append(self.backup_of(proc))
        after = json.loads(self.settings.read_text())
        removed = [json.dumps(["UserPromptSubmit", {}, official[n]], sort_keys=True) for n in official]
        self.assertEqual(self.flat(after), [r for r in before if r not in removed])
        self.assertEqual(after["model"], "keep")
        for block in personal:
            self.assertIn(block, after["hooks"]["UserPromptSubmit"])
        for name in PROTECTIONS:
            self.assertTrue(any(name in r for r in self.flat(after)), name)
        bk = Path(backups[0])
        self.assertEqual(json.loads((bk / "original").read_text()), start)
        drift_before = (bk / "drift.before").read_text()
        drift_after = (bk / "drift.after").read_text()
        self.assertNotEqual(drift_before, drift_after)

        proc = self.run_tool("compare", str(bk / "original"), str(self.settings),
                             "--expect-removed", "code_review_suggest.sh", "--expect-removed", "formation_suggest.sh")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("exec", proc.stdout)  # names only, never command text
        proc = self.run_tool("compare", str(bk / "original"), str(self.settings),
                             "--expect-removed", "code_review_suggest.sh")
        self.assertEqual(proc.returncode, 1, proc.stdout)

        # A second run finds nothing to remove and changes nothing.
        snapshot = self.settings.read_bytes()
        proc = self.remove("claude", CODE_REVIEW)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.settings.read_bytes(), snapshot)

        # Rollback after an unrelated later edit: that edit stays, the two entries come back.
        later = json.loads(self.settings.read_text())
        later["model"] = "changed later"
        later["hooks"]["Notification"] = [{"hooks": [{"type": "command", "command": "true"}]}]
        self.settings.write_text(json.dumps(later))
        for bk in reversed(backups):
            proc = self.run_tool("reinsert", "--backup", bk)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        restored = json.loads(self.settings.read_text())
        expected = dict(start, model="changed later", hooks=dict(start["hooks"], Notification=later["hooks"]["Notification"]))
        self.assertEqual(restored, expected)
        proc = self.run_tool("reinsert", "--backup", backups[0])
        self.assertIn("already present", proc.stdout)

    def test_claude_refuses_two_equal_entries(self) -> None:
        doc = self.sync_a()
        hooks = next(b for b in doc["hooks"]["UserPromptSubmit"] if "matcher" not in b)["hooks"]
        hooks.append(next(h for h in hooks if "code_review_suggest" in h["command"]))
        self.settings.write_text(json.dumps(doc))
        snapshot = self.settings.read_bytes()
        proc = self.remove("claude", CODE_REVIEW)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("equal to what sync wrote: 2", proc.stdout)
        self.assertEqual(self.settings.read_bytes(), snapshot)
        self.assertEqual(self.backups(), [])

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
        before = self.flat(doc)
        proc = self.remove("claude", "harness-core/hooks/" + name)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        after = self.flat(json.loads(self.settings.read_text()))
        gone = json.dumps(["PreToolUse", {k: v for k, v in block.items() if k != "hooks"}, hook], sort_keys=True)
        self.assertEqual(after, [r for r in before if r != gone])
        self.assertTrue(any(json.loads(r)[2] == copy for r in after))

    def test_dry_run_writes_nothing(self) -> None:
        self.sync_a()
        self.commit_b()
        snapshot = self.settings.read_bytes()
        proc = self.remove("claude", CODE_REVIEW, "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("would remove 1", proc.stdout)
        self.assertEqual(self.settings.read_bytes(), snapshot)
        self.assertEqual(self.backups(), [])

    # ---- Kimi ----------------------------------------------------------------

    def kimi_a(self, before: str = "", after: str = "") -> str:
        expected = render_kimi_hooks.entries(self.repo / "plugins/cross_cli_hooks.json", self.repo)
        text, _ = render_kimi_hooks.merge_config(before, expected)
        self.kimi.write_text(text + after)
        return self.kimi.read_text()

    def test_kimi_removes_only_the_entry_and_reinserts_it(self) -> None:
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
        bk = self.backup_of(proc)
        before, after = tomllib.loads(start), tomllib.loads(self.kimi.read_text())
        gone = [h for h in before["hooks"] if "code_review_suggest" in h["command"]]
        self.assertEqual(len(gone), 1)
        self.assertEqual(after["hooks"], [h for h in before["hooks"] if h not in gone])
        self.assertEqual({k: v for k, v in after.items() if k != "hooks"},
                         {k: v for k, v in before.items() if k != "hooks"})
        self.assertTrue(self.kimi.read_text().endswith(other_clone))
        proc = self.run_tool("compare", str(Path(bk) / "original"), str(self.kimi),
                             "--expect-removed", "code_review_suggest.sh")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        expected_b = render_kimi_hooks.entries(self.repo / "plugins/cross_cli_hooks.json", self.repo)
        self.assertEqual(render_kimi_hooks.verify_config(self.kimi.read_text(), expected_b), problems)

        self.git("checkout", "-q", self.rev)  # rollback: the checkout is back at A
        proc = self.run_tool("reinsert", "--backup", bk)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        restored = tomllib.loads(self.kimi.read_text())
        self.assertEqual(sorted(map(json.dumps, restored["hooks"])), sorted(map(json.dumps, before["hooks"])))
        self.assertTrue(self.kimi.read_text().endswith(other_clone))
        self.assertEqual(render_kimi_hooks.verify_config(self.kimi.read_text(), expected_a), problems)

    def test_kimi_refuses_a_key_below_the_end_marker(self) -> None:
        # The marker is a comment: a key after it belongs to the last table, code_review_suggest.sh.
        self.kimi_a(after="matcher = 'mine'\n")
        self.commit_b()
        snapshot = self.kimi.read_bytes()
        proc = self.remove("kimi", CODE_REVIEW)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(self.kimi.read_bytes(), snapshot)
        self.assertEqual(self.backups(), [])

    def test_kimi_entry_outside_the_block_is_not_removed(self) -> None:
        text = self.kimi_a()
        begin = text.index(render_kimi_hooks.MARK_BEGIN)
        end = text.index(render_kimi_hooks.MARK_END)
        section = text[text.index("[[hooks]]", text.index("code_review_suggest") - 200):end]
        section = section[section.rindex("[[hooks]]"):]
        moved = text[:begin] + section + text[begin:].replace(section, "")
        self.kimi.write_text(moved)
        proc = self.remove("kimi", CODE_REVIEW)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(self.kimi.read_text(), moved)


    def test_codex_generations_differ_by_the_entries_only(self) -> None:
        old = {p: self.tmp / f"old-{p}.json" for p in ("harness-core", "harness-formation")}
        for plugin, path in old.items():
            path.write_text(self.git("show", f"HEAD:plugins/{plugin}/hooks/hooks.json"))
        self.commit_b()
        for plugin, name in (("harness-core", "code_review_suggest.sh"), ("harness-formation", "formation_suggest.sh")):
            new = self.repo / f"plugins/{plugin}/hooks/hooks.json"
            proc = self.run_tool("compare", str(old[plugin]), str(new), "--expect-removed", name)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("removed: 1", proc.stdout)


class ReplaceGuardTest(unittest.TestCase):
    def test_a_concurrent_write_aborts_the_rename(self) -> None:
        sys.path.insert(0, str(ROOT / "scripts"))
        import retire_live_hook as tool
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_bytes(b"{}")
            read = tool.sha256(b"{}")
            path.write_bytes(b'{"written": "by someone else"}')
            with self.assertRaises(tool.Refused):
                tool.replace(path, read, b'{"new": 1}')
            self.assertEqual(path.read_bytes(), b'{"written": "by someone else"}')
            self.assertEqual(os.listdir(tmp), ["settings.json"])


if __name__ == "__main__":
    unittest.main()
