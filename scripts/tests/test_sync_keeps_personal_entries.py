#!/usr/bin/env python3
"""Sync owns only entries identical to one it writes; personal entries survive (#496)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PROTECTIONS = (
    ("PreToolUse", "bash_command_guard.sh"),
    ("PreToolUse", "branch_policy_guard.sh"),
    ("PreToolUse", "sanada_autobackup.sh"),
    ("PostToolUse", "credential_scrub.sh"),
    ("PostToolUse", "credential_value_scrub.sh"),
)


class SyncKeepsPersonalEntriesTest(unittest.TestCase):
    def setUp(self) -> None:
        # Isolate every CLI home before anything runs.
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = dict(os.environ)
        for name in ("HOME", "CODEX_HOME", "KIMI_CODE_HOME", "CLAUDE_CONFIG_DIR"):
            self.env[name] = tempfile.mkdtemp(dir=self.tmp, prefix=name.lower() + "-")
        self.home = Path(self.env["HOME"])
        self.repo = self.tmp / "repo"
        shutil.copytree(ROOT / "plugins", self.repo / "plugins", symlinks=True)
        (self.repo / "scripts").mkdir()
        shutil.copy2(ROOT / "scripts/sync_hooks_to_live.py", self.repo / "scripts")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "fixture"]):
            subprocess.run(git + args, cwd=self.repo, env=self.env, check=True, capture_output=True)
        (self.home / ".claude/hooks").mkdir(parents=True)
        self.settings = self.home / ".claude/settings.json"

    def sync(self, hooks: dict) -> dict:
        self.settings.write_text(json.dumps({"model": "keep", "hooks": hooks}))
        self.run_sync()
        return json.loads(self.settings.read_text())

    def run_sync(self) -> None:
        result = subprocess.run(
            ["python3", str(self.repo / "scripts/sync_hooks_to_live.py"), "--ts", "19700101_000000"],
            cwd=self.repo, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def entries(self, hooks: dict, event: str):
        return [(b.get("matcher"), h) for b in hooks.get(event, []) for h in b["hooks"]]

    def test_personal_entries_survive_and_standard_wiring_is_written(self) -> None:
        standard = self.sync({})["hooks"]
        for event, name in PROTECTIONS:
            with self.subTest(protection=name):
                self.assertEqual(sum(name in h["command"] for _, h in self.entries(standard, event)), 1)

        script = self.home / ".claude/hooks/personal.sh"
        script.write_text("#!/bin/sh\nexit 0\n")
        personal = {"hooks": [{"type": "command", "command": "bash ~/.claude/hooks/personal.sh"}]}
        branch = next(h for _, h in self.entries(standard, "PreToolUse") if "branch_policy_guard.sh" in h["command"])
        copy = dict(branch, timeout=99, statusMessage="mine")
        hooks = json.loads(json.dumps(standard))
        hooks["UserPromptSubmit"].append(personal)
        hooks["PreToolUse"].append({"matcher": "Bash", "hooks": [copy]})

        after = self.sync(hooks)
        self.assertEqual(after["model"], "keep")
        with self.subTest(repro="personal.sh"):
            self.assertIn(personal, after["hooks"]["UserPromptSubmit"])
        with self.subTest(repro="branch_policy_guard.sh copy"):
            self.assertIn({"matcher": "Bash", "hooks": [copy]}, after["hooks"]["PreToolUse"])
        self.assertTrue(script.is_file())
        expected = {**standard,
                    "UserPromptSubmit": standard["UserPromptSubmit"] + [personal],
                    "PreToolUse": standard["PreToolUse"] + [{"matcher": "Bash", "hooks": [copy]}]}
        self.assertEqual(after["hooks"], expected)
        for event, name in PROTECTIONS:
            with self.subTest(protection=name):
                self.assertTrue(any(h in self.entries(standard, event) for h in self.entries(after["hooks"], event)
                                    if name in h[1]["command"]))

        first = self.settings.read_bytes()
        self.run_sync()
        self.assertEqual(self.settings.read_bytes(), first)

    def test_claude_registration_names_its_chassis(self) -> None:
        # #495: every written command exports HARNESS_CHASSIS=claude, and an
        # entry an older sync wrote without it is replaced, not kept twice.
        standard = self.sync({})["hooks"]
        commands = [h["command"] for blocks in standard.values() for b in blocks for h in b["hooks"]]
        self.assertTrue(commands)
        for command in commands:
            self.assertTrue(command.startswith("export HARNESS_CHASSIS=claude; "), command)
        prefix = len("export HARNESS_CHASSIS=claude; ")
        legacy = {event: [dict(b, hooks=[dict(h, command=h["command"][prefix:]) for h in b["hooks"]])
                          for b in blocks] for event, blocks in standard.items()}
        self.assertEqual(self.sync(legacy)["hooks"], standard)

    def test_block_attributes_are_part_of_identity(self) -> None:
        standard = self.sync({})["hooks"]
        block = next(b for b in standard["UserPromptSubmit"] if "matcher" not in b)
        hook = block["hooks"][0]
        # Same hook, but its block differs from the one sync writes (no matcher key).
        for label, other in (("empty matcher", {"matcher": "", "hooks": [hook]}),
                             ("null matcher", {"matcher": None, "hooks": [hook]}),
                             ("extra block attribute", {"note": "mine", "hooks": [hook]})):
            with self.subTest(block=label):
                after = self.sync({**standard, "UserPromptSubmit": standard["UserPromptSubmit"] + [other]})
                self.assertEqual(after["hooks"]["UserPromptSubmit"], standard["UserPromptSubmit"] + [other])
                first = self.settings.read_bytes()
                self.run_sync()
                self.assertEqual(self.settings.read_bytes(), first)

    def test_json_types_are_part_of_identity(self) -> None:
        # Python == holds for True/1 and False/0; the JSON entries still differ.
        manifest = self.repo / "plugins/harness-core/hooks/hooks.json"
        payload = json.loads(manifest.read_text())
        block = next(b for b in payload["hooks"]["UserPromptSubmit"] if "matcher" not in b)
        hook = block["hooks"][0]
        for label, written, live in (
            ("true vs 1", {"flag": True}, {"flag": 1}),
            ("false vs 0", {"flag": False}, {"flag": 0}),
            ("nested true vs 1", {"opts": {"a": [True]}}, {"opts": {"a": [1]}}),
        ):
            with self.subTest(types=label):
                for key in ("flag", "opts"):
                    hook.pop(key, None)
                hook.update(written)
                manifest.write_text(json.dumps(payload))
                standard = self.sync({})["hooks"]
                mine = next(dict(h, **live) for _, h in self.entries(standard, "UserPromptSubmit")
                            if all(json.dumps(h.get(k)) == json.dumps(v) for k, v in written.items()))
                personal = {"hooks": [mine]}
                after = self.sync({**standard, "UserPromptSubmit": standard["UserPromptSubmit"] + [personal]})
                self.assertEqual(json.dumps(after["hooks"]["UserPromptSubmit"]),
                                 json.dumps(standard["UserPromptSubmit"] + [personal]))
                first = self.settings.read_bytes()
                self.run_sync()
                self.assertEqual(self.settings.read_bytes(), first)


if __name__ == "__main__":
    unittest.main()
