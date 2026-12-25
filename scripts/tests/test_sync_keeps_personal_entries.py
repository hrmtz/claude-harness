#!/usr/bin/env python3
"""Sync replaces managed scripts and leaves foreign registrations intact (#496)."""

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

    def test_stale_matchers_and_retired_dispatchers(self) -> None:
        core = ("bash_command_guard.sh", "subaruedit_hex_codec_guard.py", "branch_policy_guard.sh",
                "pg_rotation_propagation_guard.sh", "sanada_autobackup.sh")
        rails = ("pipeline_preflight_gate.sh", "phase_review_gate.sh")
        retired = ("check_early_check_timer.sh", "long_task_advisor.sh", "admission_reminder.sh")

        # The dispatcher forms installed before #525 and #648, including the fallback.
        def old(name, plugin="harness-core"):
            dispatcher = '"${HOME}/.local/bin/harness-hook"'
            guard = '' if name == retired[2] else 'test -z "${ANTIGRAVITY_CONVERSATION_ID:-}" && '
            interpreter = "python3" if name.endswith(".py") else "bash"
            command = (f"{guard}test -x {dispatcher} && grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "
                       f'{dispatcher} 2>/dev/null || exec {interpreter} "{self.home}/.claude/hooks/{name}"; '
                       f'exec {dispatcher} {plugin} hooks/{name}')
            return {"type": "command", "command": command, "timeout": 12 if name == "sanada_autobackup.sh" else 5}

        foreign = [
            {"matcher": "Edit", "note": {"a": [True, 1]}, "hooks": [{"type": "command", "command": "/opt/edit"}]},
            {"hooks": [{"type": "command", "command": "/opt/check", "timeout": 7}], "matcher": "Read"},
            {"hooks": [{"type": "command", "command": "/opt/notify"}], "note": "keep"},
        ]
        hooks = {
            "PreToolUse": [
                {"matcher": "Bash", "hooks": [old(name) for name in core] + [old(retired[1])]},
                foreign[0],
                {"matcher": "Write|Edit|apply_patch", "hooks": [old(retired[0])]},
                {"matcher": "Bash", "hooks": [old(name, "harness-rails") for name in rails]},
                foreign[1],
            ],
            "UserPromptSubmit": [{"hooks": [old(retired[2])]}, foreign[2]],
        }
        before = json.dumps({"hooks": hooks}, indent=2).encode()
        self.settings.write_bytes(before)
        (self.home / ".claude/hooks/bash_command_guard.sh").write_bytes(b"# previous\n")
        self.run_sync()
        first = self.settings.read_bytes()
        after = json.loads(first)["hooks"]
        backup = self.home / "sanada_backup_persistent/hooks_sync_19700101_000000"
        self.assertEqual((backup / "settings.json").read_bytes(), before)
        self.assertEqual((backup / "hooks/bash_command_guard.sh").read_bytes(), b"# previous\n")
        self.run_sync()
        self.assertEqual(self.settings.read_bytes(), first)

        pre = self.entries(after, "PreToolUse")
        matches = [[m for m, h in pre if f"/{name}" in h["command"]] for name in core + rails]
        duplicates = sum(len(ms) > 1 for ms in matches)
        remaining = sum(name.encode() in first for name in retired)
        # Compare the actual bytes at the settings file's three-level block indentation.
        fragments = [json.dumps(b, indent=2).replace("\n", "\n      ").encode() for b in foreign]
        unchanged = sum(before.count(fragment) == first.count(fragment) == 1 for fragment in fragments)
        print(f"duplicate guards {duplicates}/{len(matches)}, retired left {remaining}/{len(retired)}, "
              f"foreign unchanged {unchanged}/{len(foreign)}, backup 2/2, byte-identical rerun 1/1")
        self.assertEqual((duplicates, remaining, unchanged), (0, 0, len(foreign)))
        self.assertEqual(matches, [["Bash|Monitor|monitor"]] * len(matches))
        standard = self.sync({})["hooks"]
        self.assertEqual(after, {**standard, "PreToolUse": standard["PreToolUse"] + foreign[:2],
                                 "UserPromptSubmit": standard["UserPromptSubmit"] + foreign[2:]})

    def test_replaces_only_the_old_fabricated_turn_dispatcher(self) -> None:
        name = "fabricated_user_turn_guard.py"
        events = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
        dispatcher = '"${HOME}/.local/bin/harness-hook"'
        old = (f"test -x {dispatcher} && grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' "
               f'{dispatcher} 2>/dev/null || {{ python3 "{self.home}/.claude/hooks/{name}" '
               f'2>/dev/null || exit 0; exit 0; }}; {dispatcher} harness-core hooks/{name} 2>/dev/null || exit 0')
        agy = 'test -z "${ANTIGRAVITY_CONVERSATION_ID:-}" && '
        personal = {"type": "command", "command": agy + old + " # personal"}
        hooks = {event: [{"matcher": "*", "hooks": [
            {"type": "command", "command": ("" if event == "PostToolUseFailure" else agy) + old},
            personal,
        ]}] for event in events}
        after = self.sync(hooks)["hooks"]
        for event in events:
            matching = [h for _, h in self.entries(after, event) if name in h["command"]]
            self.assertEqual(len(matching), 2)
            self.assertTrue(matching[0]["command"].endswith('|| [ "$?" -ne 2 ] || exit 2'))
            self.assertEqual(matching[1], personal)
        first = self.settings.read_bytes()
        self.run_sync()
        self.assertEqual(self.settings.read_bytes(), first)
        print(f"replaced and personal preserved {len(events)}/{len(events)}, byte-identical rerun 1/1")

    def test_foreign_blocks_keep_original_json_bytes(self) -> None:
        # Equal JSON values can have different spacing, escaping and line endings.
        compact = '{"matcher":"Read","note":"手元 }{","hooks":[{"type":"command","command":"/opt/tool"}]}'
        pretty = json.dumps(json.loads(compact), indent=4).replace("\n", "\r\n")
        stale = '{"hooks":[{"type":"command","command":"bash ~/.claude/hooks/long_task_advisor.sh"}]}'
        source = ('{"other":{"hooks":[]}, "hooks":{"PreToolUse":['
                  + ",".join([compact, stale, pretty]) + ']}}')
        self.settings.write_bytes(source.encode())
        self.run_sync()
        first = self.settings.read_bytes()
        self.assertEqual(first.count(compact.encode()), 1)
        self.assertEqual(first.count(pretty.encode()), 1)
        self.assertLess(first.index(compact.encode()), first.index(pretty.encode()))
        self.assertNotIn(b"long_task_advisor.sh", first)
        self.run_sync()
        self.assertEqual(self.settings.read_bytes(), first)

    def test_only_managed_targets_are_removed_from_live_only_events(self) -> None:
        def command(value):
            return {"type": "command", "command": value}

        dispatcher = '"${HOME}/.local/bin/harness-hook"'
        foreign = [
            command("bash /opt/other/long_task_advisor.sh"),
            command("bash ~/.claude/hooks/personal/long_task_advisor.sh"),
            command(f"bash {self.repo}/plugins/harness-rails/hooks/long_task_advisor.sh"),
            command(f"{dispatcher} harness-rails hooks/admission_reminder.sh"),
            command("bash /opt/wrapper ~/.claude/hooks/long_task_advisor.sh"),
            command("/opt/wrapper --file=$HOME/.claude/hooks/branch_policy_guard.sh"),
            {"type": "prompt", "prompt": "keep"},
        ]
        managed = [
            command("bash ~/.claude/hooks/long_task_advisor.sh"),
            command(f'bash "{self.repo}/plugins/harness-core/hooks/check_early_check_timer.sh"'),
            command(f"exec {dispatcher} harness-core hooks/admission_reminder.sh"),
            command("sh ${HOME}/.claude/hooks/branch_policy_guard.sh"),
            command('python3 "$HOME/.claude/hooks/subaruedit_hex_codec_guard.py"'),
            command("$HOME/.local/bin/harness-hook harness-rails hooks/phase_review_gate.sh"),
        ]
        mixed = {"matcher": "custom", "hooks": [*foreign[:2], *managed, *foreign[2:]], "flag": False}
        after = self.sync({"Notification": [mixed], "PostCompact": [{"hooks": managed}], "TaskCreated": []})
        self.assertEqual(after["hooks"]["Notification"], [dict(mixed, hooks=foreign)])
        self.assertNotIn("PostCompact", after["hooks"])
        self.assertEqual(after["hooks"]["TaskCreated"], [])
        first = self.settings.read_bytes()
        self.run_sync()
        self.assertEqual(self.settings.read_bytes(), first)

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
        foreign = dict(copy, command="bash /opt/personal/branch_policy_guard.sh")
        hooks = json.loads(json.dumps(standard))
        hooks["UserPromptSubmit"].append(personal)
        hooks["PreToolUse"].append({"matcher": "Bash", "hooks": [copy, foreign]})

        after = self.sync(hooks)
        self.assertEqual(after["model"], "keep")
        with self.subTest(repro="personal.sh"):
            self.assertIn(personal, after["hooks"]["UserPromptSubmit"])
        with self.subTest(repro="branch_policy_guard.sh copy"):
            self.assertNotIn(("Bash", copy), self.entries(after["hooks"], "PreToolUse"))
            self.assertIn({"matcher": "Bash", "hooks": [foreign]}, after["hooks"]["PreToolUse"])
        self.assertTrue(script.is_file())
        expected = {**standard,
                    "UserPromptSubmit": standard["UserPromptSubmit"] + [personal],
                    "PreToolUse": standard["PreToolUse"] + [{"matcher": "Bash", "hooks": [foreign]}]}
        self.assertEqual(after["hooks"], expected)
        for event, name in PROTECTIONS:
            with self.subTest(protection=name):
                self.assertTrue(any(h in self.entries(standard, event) for h in self.entries(after["hooks"], event)
                                    if name in h[1]["command"]))

        first = self.settings.read_bytes()
        self.run_sync()
        self.assertEqual(self.settings.read_bytes(), first)

    def test_mixed_blocks_keep_foreign_attributes(self) -> None:
        standard = self.sync({})["hooks"]
        block = next(b for b in standard["UserPromptSubmit"] if "matcher" not in b)
        hook = block["hooks"][0]
        foreign = {"type": "command", "command": "/opt/personal"}
        for label, attrs in (("empty matcher", {"matcher": ""}),
                             ("null matcher", {"matcher": None}),
                             ("extra block attribute", {"note": "mine"})):
            with self.subTest(block=label):
                other = dict(attrs, hooks=[hook, foreign])
                after = self.sync({**standard, "UserPromptSubmit": standard["UserPromptSubmit"] + [other]})
                self.assertEqual(after["hooks"]["UserPromptSubmit"],
                                 standard["UserPromptSubmit"] + [dict(attrs, hooks=[foreign])])
                first = self.settings.read_bytes()
                self.run_sync()
                self.assertEqual(self.settings.read_bytes(), first)

    def test_foreign_entries_keep_json_types(self) -> None:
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
                foreign = dict(mine, command="/opt/personal")
                personal = {"hooks": [mine, foreign]}
                after = self.sync({**standard, "UserPromptSubmit": standard["UserPromptSubmit"] + [personal]})
                self.assertEqual(json.dumps(after["hooks"]["UserPromptSubmit"]),
                                 json.dumps(standard["UserPromptSubmit"] + [{"hooks": [foreign]}]))
                first = self.settings.read_bytes()
                self.run_sync()
                self.assertEqual(self.settings.read_bytes(), first)


    def test_recorded_future_command_form_is_replaced_once(self) -> None:
        # A newer sync changed the compound command text. This tree does not
        # parse that form. It drops the texts the newer sync recorded and
        # writes one current entry. An unrecorded user hook stays (#848).
        standard = self.sync({})["hooks"]
        record = self.home / ".claude/state/harness-sync-deployed.json"
        by_text = {item["text"]: item["hook"] for item in json.loads(record.read_text())}
        hooks = json.loads(json.dumps(standard))
        recorded = []
        for blocks in hooks.values():
            for block in blocks:
                for hook in block.get("hooks", []):
                    command = hook.get("command")
                    if isinstance(command, str):
                        hook["command"] = "eval :; " + command
                        recorded.append({"text": hook["command"], "hook": by_text[command]})
        user_named = {"type": "command", "command": "bash /opt/personal/branch_policy_guard.sh"}
        user_prefix = {"type": "command", "command": "eval :; bash /opt/personal/my_other.sh"}
        hooks["PreToolUse"][0]["hooks"].append(user_named)
        hooks["UserPromptSubmit"].append({"hooks": [user_prefix]})
        record.write_text(json.dumps(recorded))
        self.settings.write_text(json.dumps({"model": "keep", "hooks": hooks}))
        self.run_sync()
        after = json.loads(self.settings.read_text())["hooks"]

        def commands(tree: dict) -> list[str]:
            return [h["command"] for event in tree for _, h in self.entries(tree, event) if "command" in h]

        current = commands(standard)
        live = commands(after)
        checked = 0
        for command in set(current):
            copies = live.count(command) + live.count("eval :; " + command)
            self.assertEqual(copies, current.count(command), command)
            self.assertNotIn("eval :; " + command, live)
            checked += 1
        payload = json.loads(self.settings.read_text())
        self.assertEqual(payload["model"], "keep")
        self.assertNotIn("harnessSyncDeployed", payload)
        self.assertIn(user_named, [h for _, h in self.entries(after, "PreToolUse")])
        self.assertIn(user_prefix, [h for _, h in self.entries(after, "UserPromptSubmit")])
        saved = json.loads(record.read_text())
        self.assertIsInstance(saved, list)
        self.assertTrue(all(isinstance(item, dict) and item.get("hook") and item.get("text") for item in saved))
        self.assertNotIn("eval :; ", json.dumps(saved))
        first = self.settings.read_bytes()
        record_bytes = record.read_bytes()
        self.run_sync()
        self.assertEqual(self.settings.read_bytes(), first)
        self.assertEqual(record.read_bytes(), record_bytes)
        print(f"future forms replaced {checked}/{checked}, user hooks kept 2/2, byte-identical rerun 1/1")

    def test_bad_deployed_record_does_not_drop_user_hook(self) -> None:
        foreign = {"hooks": [{"type": "command", "command": "bash /opt/personal/my_hook.sh"}]}
        record = self.home / ".claude/state/harness-sync-deployed.json"
        record.parent.mkdir(parents=True)
        record.write_text("{")
        self.settings.write_text(json.dumps({
            "hooks": {"Notification": [foreign]},
            "harnessSyncDeployed": ["bash /opt/personal/my_hook.sh"],
        }))
        self.run_sync()
        after = json.loads(self.settings.read_text())
        self.assertIn(foreign, after["hooks"]["Notification"])
        self.assertNotIn("harnessSyncDeployed", after)
        saved = json.loads(record.read_text())
        self.assertIsInstance(saved, list)
        self.assertNotIn("bash /opt/personal/my_hook.sh", [item.get("text") for item in saved])

    def test_edited_record_does_not_drop_user_hook(self) -> None:
        # A valid record edited to name a user command must not drop that command.
        user = {"type": "command", "command": "bash /opt/personal/my_hook.sh"}
        foreign = {"hooks": [user]}
        self.sync({"Notification": [foreign]})
        record = self.home / ".claude/state/harness-sync-deployed.json"
        saved = json.loads(record.read_text())
        saved.append({"text": user["command"], "hook": saved[0]["hook"]})
        record.write_text(json.dumps(saved))
        self.run_sync()
        after = json.loads(self.settings.read_text())
        self.assertIn(foreign, after["hooks"]["Notification"])
        rewritten = json.loads(record.read_text())
        self.assertNotIn(user["command"], [item["text"] for item in rewritten])

    def test_edited_record_hook_id_comment_does_not_drop_user_hook(self) -> None:
        # A hooks/ id pasted into a comment is not the plain bin entrypoint shape.
        self.sync({})
        record = self.home / ".claude/state/harness-sync-deployed.json"
        saved = json.loads(record.read_text())
        hook = next(item["hook"] for item in saved if "/hooks/" in item["hook"])
        user = {"type": "command", "command": f"bash /opt/personal/my_hook.sh # {hook}"}
        foreign = {"hooks": [user]}
        settings = json.loads(self.settings.read_text())
        settings["hooks"].setdefault("Notification", []).append(foreign)
        self.settings.write_text(json.dumps(settings))
        saved.append({"text": user["command"], "hook": hook})
        record.write_text(json.dumps(saved))
        self.run_sync()
        after = json.loads(self.settings.read_text())
        self.assertIn(foreign, after["hooks"]["Notification"])

    def test_removed_hook_record_is_not_trusted(self) -> None:
        # A hook deleted from the manifest stops being owned, even if its text was recorded.
        manifest = self.repo / "plugins/harness-core/hooks/hooks.json"
        script = manifest.parent / "custom_removed.sh"
        script.write_text("#!/bin/sh\nexit 0\n")
        payload = json.loads(manifest.read_text())
        raw = (
            'test -x "${HOME}/.local/bin/harness-hook" && '
            'exec bash "${CLAUDE_PLUGIN_ROOT}/hooks/custom_removed.sh"; '
            'exec "${HOME}/.local/bin/harness-hook" harness-core hooks/custom_removed.sh'
        )
        payload["hooks"].setdefault("Notification", []).append(
            {"hooks": [{"type": "command", "command": raw}]}
        )
        manifest.write_text(json.dumps(payload))
        first = self.sync({})["hooks"]
        deployed = [
            hook["command"]
            for block in first.get("Notification", [])
            for hook in block.get("hooks", [])
            if "custom_removed.sh" in hook.get("command", "")
        ]
        self.assertEqual(len(deployed), 1)
        payload["hooks"]["Notification"] = [
            block for block in payload["hooks"]["Notification"]
            if not any("custom_removed.sh" in hook.get("command", "") for hook in block.get("hooks", []))
        ]
        if not payload["hooks"]["Notification"]:
            del payload["hooks"]["Notification"]
        manifest.write_text(json.dumps(payload))
        self.settings.write_text(json.dumps({"model": "keep", "hooks": first}))
        self.run_sync()
        after = json.loads(self.settings.read_text())["hooks"]
        live = [
            hook["command"]
            for block in after.get("Notification", [])
            for hook in block.get("hooks", [])
        ]
        self.assertIn(deployed[0], live)

    def test_stale_record_does_not_duplicate_current_commands(self) -> None:
        # settings.json already has this run's commands; the record still names the previous form.
        first = self.sync({})
        record = self.home / ".claude/state/harness-sync-deployed.json"
        saved = json.loads(record.read_text())
        record.write_text(json.dumps([
            {"text": "eval :; " + item["text"], "hook": item["hook"]} for item in saved
        ]))
        self.run_sync()

        def commands(tree: dict) -> list[str]:
            return [hook["command"] for event in tree for _, hook in self.entries(tree, event) if "command" in hook]

        current = commands(first["hooks"])
        live = commands(json.loads(self.settings.read_text())["hooks"])
        for command in set(current):
            self.assertEqual(live.count(command), current.count(command), command)
            self.assertNotIn("eval :; " + command, live)
        record.unlink()
        self.run_sync()
        again = commands(json.loads(self.settings.read_text())["hooks"])
        self.assertEqual(again, live)


if __name__ == "__main__":
    unittest.main()
