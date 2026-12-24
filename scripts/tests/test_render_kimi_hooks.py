#!/usr/bin/env python3
"""Regression tests for Kimi owned-hook migration and full-file drift."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "scripts/lib/render_kimi_hooks.py"
sys.path.insert(0, str(HELPER.parent))
SPEC = importlib.util.spec_from_file_location("render_kimi_hooks", HELPER)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


def hook(
    command: str,
    *,
    event: str = "PreToolUse",
    matcher: str | None = "Bash",
    timeout: int = 5,
) -> dict[str, object]:
    return {
        "event": event,
        "matcher": matcher,
        "command": command,
        "timeout": timeout,
    }


class RenderKimiHooksTest(unittest.TestCase):
    def setUp(self) -> None:
        # The checkout itself can live under a directory named plugins.
        self.command = (
            "export HARNESS_CHASSIS=kimi; bash "
            "/canonical/plugins/checkout/plugins/harness-core/bin/harness-hook "
            "harness-core hooks/bash_command_guard.sh"
        )
        self.expected = [hook(self.command)]

    def table(
        self,
        command: str,
        *,
        event: str = "PreToolUse",
        matcher: str | None = "Bash",
        timeout: int = 5,
    ) -> str:
        matcher_line = f"matcher = '{matcher}'\n" if matcher else ""
        return (
            "[[hooks]]\n"
            f"event = '{event}'\n"
            f"{matcher_line}"
            f"command = '{command}'\n"
            f"timeout = {timeout}\n\n"
        )

    def test_migrates_exact_legacy_root_and_preserves_user_entries(self) -> None:
        legacy = self.table(
            "bash /disposable/plugins/old/plugins/harness-core/hooks/"
            "bash_command_guard.sh"
        )
        user_before = self.table(
            "printf user-before", event="Notification", matcher=None
        )
        user_after = self.table(
            "printf user-after", event="Stop", matcher=None
        )
        managed = MODULE.render_block(self.expected)
        user_comment = "# keep this comment with the following user hook\n"
        old = user_before + legacy + user_comment + managed + user_after

        new, removed = MODULE.merge_config(old, self.expected)
        self.assertEqual(removed, 1)
        self.assertIn(user_before.strip(), new)
        self.assertIn(user_after.strip(), new)
        self.assertIn(user_comment.strip(), new)
        self.assertEqual(new.count(MODULE.MARK_BEGIN), 1)
        self.assertEqual(new.count(MODULE.MARK_END), 1)
        self.assertEqual(MODULE.verify_config(new, self.expected), [])

        second, removed_again = MODULE.merge_config(new, self.expected)
        self.assertEqual(removed_again, 0)
        self.assertEqual(second, new)

    def test_migrates_pre_grep_matcher(self) -> None:
        # #362 widened Read -> Read|Grep; an install with the old matcher is
        # migrated, not left beside the new entry.
        command = (
            "export HARNESS_CHASSIS=kimi; bash "
            "/canonical/plugins/harness-core/hooks/credential_file_read_guard.sh"
        )
        expected = [hook(self.command.replace("bash_command", "credential_file_read"),
                         matcher="Read|Grep")]
        old = self.table(command, matcher="Read")
        new, removed = MODULE.merge_config(old, expected)
        self.assertEqual(removed, 1)
        self.assertEqual(MODULE.verify_config(new, expected), [])

    def test_scrubbers_keep_success_and_failure_registrations(self) -> None:
        overlay = ROOT / "plugins/cross_cli_hooks.json"
        for cli in ("kimi", "grok"):
            entries = (MODULE.entries(overlay, ROOT) if cli == "kimi"
                       else MODULE.plugin_hooks(overlay, cli, ROOT))
            scrubbers = [entry for entry in entries if entry["command"].endswith("_scrub.sh")]
            names = ["credential_value_scrub.sh"]
            if cli == "kimi":
                names.append("credential_scrub.sh")
            self.assertCountEqual(
                [(entry["event"], Path(entry["command"]).name) for entry in scrubbers],
                [(event, name) for event in ("PostToolUse", "PostToolUseFailure") for name in names],
            )

    def test_rendered_size_gate_decisions_without_exec_bit(self) -> None:
        checkout = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copytree(ROOT / "plugins", checkout / "plugins", symlinks=True)
        overlay = checkout / "plugins/cross_cli_hooks.json"
        dispatcher = checkout / "plugins/harness-core/bin/harness-hook"
        self.assertFalse(dispatcher.is_symlink())
        dispatcher.chmod(0o644)
        for cli, count in (("kimi", 8), ("grok", 5)):
            hooks = MODULE.plugin_hooks(overlay, cli, checkout)
            gated = [h for h in hooks if str(dispatcher) in h["command"]]
            self.assertEqual(len(gated), count)
            for h in gated:
                self.assertEqual(h["event"], "PreToolUse")
                tool = h["matcher"].split("|")[0]
                if tool.startswith("mcp__"):
                    tool = "mcp__fixture__read_file"
                field = {"Write": "content", "Read": "file_path", "Bash": "command"}.get(tool, "path")
                args = {field: "x" * (128 * 1024 if tool == "Write" else 64 * 1024)}
                payload = ({"tool_name": tool, "tool_input": args} if cli == "kimi" else
                           {"toolName": "run_terminal_command", "toolInput": args})
                command = MODULE.chassis_stamp.stamp(h["command"], cli)
                with self.subTest(cli=cli, hook=h["command"], tool=tool), tempfile.TemporaryDirectory() as home:
                    proc = subprocess.run(
                        ["sh", "-c", command], input=json.dumps(payload).encode(),
                        capture_output=True, timeout=h["timeout"], cwd=home,
                        env={"PATH": os.environ["PATH"], "HOME": home, "TMPDIR": home},
                    )
                    self.assertEqual((proc.returncode, proc.stderr), (0, b""))
                    result = json.loads(proc.stdout)
                    decision = (result["hookSpecificOutput"]["permissionDecision"]
                                if cli == "kimi" else result["decision"])
                    self.assertEqual(decision, "deny")
                    self.assertIn(b"(#651)", proc.stdout)

    def test_grok_preserves_other_decisions_and_status(self) -> None:
        hooks = MODULE.plugin_hooks(ROOT / "plugins/cross_cli_hooks.json", "grok", ROOT)
        command = next(h["command"] for h in hooks if h["command"].endswith("/bash_command_guard.sh"))
        dispatcher = shlex.quote(str(ROOT / "plugins/harness-core/bin/harness-hook"))
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "test dispatcher"
            stub.write_text("#!/bin/sh\ncat\nprintf 'blocked' >&2\nexit 2\n")
            stub.chmod(0o700)
            reply = b'{"decision":"ask","reason":"review this (#651)"}\n\n'
            proc = subprocess.run(["sh", "-c", command.replace(dispatcher, shlex.quote(str(stub)))],
                                  input=reply, capture_output=True, timeout=5)
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (2, reply, b"blocked"))

    def test_ambiguous_script_requires_an_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / "overlay.json"
            path = "harness-core/hooks/credential_value_scrub.sh"
            overlay.write_text(json.dumps({"kimi": {"hooks": [path]}}))
            with self.assertRaisesRegex(ValueError, "event"):
                MODULE.entries(overlay, ROOT)

    def test_migrates_both_previous_value_scrub_matchers(self) -> None:
        expected = [entry for entry in MODULE.entries(ROOT / "plugins/cross_cli_hooks.json", ROOT)
                    if entry["event"] == "PostToolUse"
                    and str(entry["command"]).endswith("/credential_value_scrub.sh")]
        self.assertEqual(len(expected), 1)
        command = str(expected[0]["command"])
        old = "".join(self.table(command, event="PostToolUse", matcher=matcher, timeout=10)
                      for matcher in ("Bash", "Bash|Grep"))
        new, removed = MODULE.merge_config(old, expected)
        self.assertEqual(removed, 2)
        self.assertEqual(MODULE.verify_config(new, expected), [])
        self.assertEqual(MODULE.merge_config(new, expected), (new, 0))

    def test_migrates_pre_monitor_matchers(self) -> None:
        # #525 widened the shell matchers with Monitor|monitor. A copy of the
        # previous generated entries outside the markers is migrated.
        expected = MODULE.entries(ROOT / "plugins/cross_cli_hooks.json", ROOT)
        widened = [entry for entry in expected if entry["event"] != "PostToolUseFailure"
                   and "Monitor" in str(entry.get("matcher") or "").split("|")]
        self.assertGreaterEqual(len(widened), 8)

        def previous_command(entry):
            command = str(entry["command"])
            if "/bin/harness-hook " in command:
                _, plugin, script = command.rsplit(" ", 2)
                return f"bash /old/plugins/{plugin}/{script}"
            return command

        old = "".join(
            self.table(
                previous_command(entry), event=str(entry["event"]),
                matcher="|".join(m for m in str(entry["matcher"]).split("|")
                                 if m not in ("Monitor", "monitor")),
                timeout=int(entry["timeout"]),
            )
            for entry in widened
        )
        # Tuples no installer ever wrote are the user's own and must survive.
        value_scrub = next(entry for entry in widened
                           if str(entry["command"]).endswith("/credential_value_scrub.sh"))
        personal = "".join(
            self.table(str(value_scrub["command"]), event="PostToolUse",
                       matcher=matcher, timeout=10)
            for matcher in ("Bash|Task|Agent|WebFetch|mcp__.*",
                            "Bash|Monitor|monitor|Task|Agent|WebFetch|mcp__.*")
        )
        # The installer never issued a pre-Monitor failure registration (#556).
        personal += self.table(str(value_scrub["command"]), event="PostToolUseFailure",
                               matcher="Bash|Grep|Task|Agent|WebFetch|mcp__.*", timeout=10)
        personal += self.table(self.command, matcher="Bash")
        user = self.table("printf user", event="Stop", matcher=None)
        managed = MODULE.render_block(expected)
        for label, old_config in (("before markers", user + personal + old + managed),
                                  ("after markers", managed + user + old + personal)):
            with self.subTest(label):
                new, removed = MODULE.merge_config(old_config, expected)
                self.assertEqual(removed, len(widened))
                self.assertIn(user.strip(), new)
                for table in personal.strip().split("\n\n"):
                    self.assertIn(table.strip(), new)
                self.assertEqual(MODULE.merge_config(new, expected), (new, 0))

    def test_full_file_duplicate_is_drift(self) -> None:
        duplicate = self.table(
            "bash /old-worktree/plugins/harness-core/hooks/"
            "bash_command_guard.sh"
        )
        text = duplicate + MODULE.render_block(self.expected)
        problems = MODULE.verify_config(text, self.expected)
        self.assertTrue(
            any("duplicate_or_unexpected=1" in problem for problem in problems),
            problems,
        )

    def test_managed_block_with_foreign_root_is_drift(self) -> None:
        foreign = [hook(self.command.replace("/canonical/", "/stale-worktree/"))]
        problems = MODULE.verify_config(
            MODULE.render_block(foreign), self.expected
        )
        self.assertIn(
            "managed marker hook tuples differ from overlay", problems
        )

    def test_dispatcher_ownership_is_per_target(self) -> None:
        self.assertEqual(MODULE.owned_path(self.command), "harness-core/hooks/bash_command_guard.sh")
        other = self.command.replace("bash_command_guard", "personal")
        managed = MODULE.render_block(self.expected)
        self.assertEqual(MODULE.verify_config(self.table(other) + managed, self.expected), [])
        for command in (self.command, self.command + " --extra"):
            problems = MODULE.verify_config(self.table(command) + managed, self.expected)
            self.assertTrue(any("duplicate_or_unexpected=1" in p for p in problems), problems)

    def test_plain_uninstalled_config_is_not_drift(self) -> None:
        plain = 'default_model = "kimi-code/k3"\n'
        self.assertEqual(MODULE.verify_config(plain, self.expected), [])

    def test_different_user_tuple_is_not_migrated_but_is_reported(self) -> None:
        different_timeout = self.table(
            "bash /old-worktree/plugins/harness-core/hooks/"
            "bash_command_guard.sh",
            timeout=99,
        )
        new, removed = MODULE.merge_config(different_timeout, self.expected)
        self.assertEqual(removed, 0)
        self.assertIn("timeout = 99", new)
        self.assertTrue(MODULE.verify_config(new, self.expected))

    def test_same_owned_path_with_altered_args_is_unexpected(self) -> None:
        altered = self.table(
            "bash /old-worktree/plugins/harness-core/hooks/"
            "bash_command_guard.sh --unsafe-extra"
        )
        text = altered + MODULE.render_block(self.expected)
        problems = MODULE.verify_config(text, self.expected)
        self.assertTrue(
            any("duplicate_or_unexpected=1" in problem for problem in problems),
            problems,
        )

    def test_malformed_or_ambiguous_markers_fail_without_output(self) -> None:
        cases = (
            MODULE.MARK_BEGIN + "\n",
            MODULE.MARK_END + "\n",
            MODULE.MARK_BEGIN
            + "\n"
            + MODULE.MARK_BEGIN
            + "\n"
            + MODULE.MARK_END,
            MODULE.MARK_END + "\n" + MODULE.MARK_BEGIN,
        )
        for text in cases:
            with self.subTest(text=text), self.assertRaises(ValueError):
                MODULE.merge_config(text, self.expected)


if __name__ == "__main__":
    unittest.main()
