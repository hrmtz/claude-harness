"""Synthetic Antigravity CLI 1.6 hook / transcript contracts. No model calls."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


CORE = Path(__file__).resolve().parents[1]
HOOKS = CORE / "hooks"
# agy 1.6.2's plugin converter, as observed in its output (#495).
AGY_MATCHERS = {
    "*": "*",
    "Bash": "run_command",
    "Bash|Monitor|monitor": "run_command",
    "Read": "view_file|read_file",
    "Read|Grep": "view_file|read_file|grep_search",
    "Write|Edit|apply_patch": "write_to_file|write_file|replace_file_content|edit_file",
    "Bash|Monitor|monitor|Grep|Task|Agent|WebFetch|mcp__.*": "run_command|grep_search|invoke_subagent|read_url_content",
    "Bash|Monitor|monitor|Read|Grep|Edit|Write|Task|Agent|WebFetch|mcp__.*":
        "run_command|view_file|read_file|grep_search|replace_file_content|edit_file|write_to_file|write_file"
        "|invoke_subagent|read_url_content",
}
AGY_UNMATCHED = (
    "PowerShell", "mcp__.*__(read_file|read_text_file|get_file)$",
    "^(compact|resume)$",  # Claude start sources. Native agy SessionStart has no source matcher.
)
AGY_GUARDS = {
    "harness-core": {
        "fabricated_user_turn_guard.py", "subaruedit_hex_codec_guard.py",
        "branch_policy_guard.sh", "pg_rotation_propagation_guard.sh", "credential_file_read_guard.sh",
        "check_zsh_reserved_vars.sh", "check_psycopg_placeholders.sh",
    },
    "harness-rails": {"pipeline_preflight_gate.sh", "phase_review_gate.sh"},
}


class AntigravityHooks(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.transcript = self.root / "transcript.jsonl"
        self.env = dict(os.environ, HOME=scratch.name, PLUGIN_ROOT=str(CORE),
                        FABRICATED_USER_TURN_GUARD_STATE_DIR=str(self.root / "quarantine"))
        for key in ("ANTIGRAVITY_CONVERSATION_ID", "GROK_SESSION_ID", "GROK_HOOK_EVENT",
                    "TMUX", "TMUX_PANE", "HARNESS_CHASSIS"):
            self.env.pop(key, None)
        self.base = dict(conversationId="agy-session", workspacePaths=[scratch.name], cwd=scratch.name,
                         transcriptPath=str(self.transcript), lastUserInput="hook test", modelName="auto")

    def event(self, command):
        return dict(self.base, hookEventName="PreToolUse", stepIdx=3, toolCall={
            "id": "call", "name": "run_command",
            "args": {"CommandLine": command, "toolSummary": "test", "WaitMsBeforeAsync": 5000},
        })

    def run_hook(self, name, payload, *args):
        cmd = ["bash" if name.endswith(".sh") else sys.executable, str(HOOKS / name), *args]
        result = subprocess.run(cmd, input=json.dumps(payload), text=True, capture_output=True,
                                cwd=CORE, env=self.env, timeout=10, check=True)
        return json.loads(result.stdout) if result.stdout else None

    def test_python_command_decision(self):
        hook = "subaruedit_hex_codec_guard.py"
        self.assertIsNone(self.run_hook(hook, self.event("echo ok")))
        blocked = self.event("python3 epifan_roundtrip.py encrypt")
        out = self.run_hook(hook, blocked)
        self.assertEqual(set(out), {"decision", "reason"})
        self.assertEqual(out["decision"], "deny")
        self.assertIn("subaruedit_cal.py pack", out["reason"])
        self.assertEqual(self.run_hook(hook, self.event(123))["decision"], "deny")
        self.assertEqual(self.run_hook(hook, dict(blocked, tool_input={"command": "echo ok"}))["decision"], "deny")
        self.env["ANTIGRAVITY_CONVERSATION_ID"] = "runtime"
        self.assertEqual(self.run_hook(hook, [])["decision"], "deny")
        self.assertEqual(self.run_hook(hook, {})["decision"], "deny")

    def test_converted_commands_use_the_installed_copy_even_with_a_dispatcher(self):
        self.env["ANTIGRAVITY_CONVERSATION_ID"] = "runtime"
        # Keep SessionStart from discovering an enclosing worktree through TMPDIR.
        self.env["GIT_CEILING_DIRECTORIES"] = str(self.root.parent)
        dispatcher = self.root / ".local/bin/harness-hook"
        dispatcher.parent.mkdir(parents=True)
        dispatcher.write_text("#!/bin/sh\n# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1\necho stale\nexit 42\n")
        dispatcher.chmod(0o700)
        for plugin in (CORE, CORE.parent / "harness-rails"):
            manifest = json.loads((plugin / "hooks/hooks.json").read_text())
            for event in ("SessionStart", "PreToolUse", "PostToolUse", "Stop"):
                for block in manifest["hooks"].get(event, []):
                    matcher = block.get("matcher", "")
                    if matcher.startswith("mcp__"):
                        continue  # not imported by the converter
                    for hook in block["hooks"]:
                        if "harness-hook" not in hook["command"]:
                            continue
                        with self.subTest(event=event, hook=hook["command"].split("/")[-1]):
                            # Exercise the converter's relative path substitution without requiring agy.
                            command = hook["command"].replace("${CLAUDE_PLUGIN_ROOT}", ".")
                            payload = dict(self.event("echo ok"), hookEventName=event)
                            if event in ("Stop", "SessionStart"):
                                del payload["toolCall"]
                            elif matcher.startswith("Read"):
                                payload["toolCall"].update(name="read_file", args={"Path": "notes.txt"})
                            elif matcher.startswith("Write"):
                                payload["toolCall"].update(name="write_file", args={"Path": "notes.txt", "Content": "ok"})
                            result = subprocess.run(["sh", "-c", command], cwd=plugin, env=self.env,
                                                    input=json.dumps(payload), text=True,
                                                    capture_output=True, timeout=10)
                            # Direct invocation also reaches the unconditional PowerShell refusal.
                            expected = 2 if command.endswith("hooks/powershell_guard.sh") else 0
                            self.assertEqual(result.returncode, expected, result.stderr)
                            self.assertEqual(result.stdout, "")

    def test_native_manifest_keeps_every_converted_hook(self):
        for name in AGY_GUARDS:
            with self.subTest(plugin=name):
                self.check_manifest(CORE.parent / name)

    def check_manifest(self, root):
        # .antigravity-plugin/plugin.json makes `agy plugin install` load the root
        # hooks.json as is, instead of converting hooks/hooks.json (#495). The root
        # file must register what the converter would, except that the guards
        # go through the agy-only entry. This models agy 1.6.2's converter, as
        # observed: it keeps the events agy has and every block in order, maps each
        # matcher to agy tool names (blocks whose matcher names no agy tool are
        # skipped), flattens matcher-less SessionStart and Stop blocks, and keeps
        # type, command and timeout. A matcher missing from AGY_MATCHERS fails here:
        # regenerate the root file with `agy plugin install` into a scratch HOME.
        shared = root / "hooks/hooks.json"
        events = json.loads(shared.read_text())["hooks"]
        expected = {}
        for event in ("PostToolUse", "PreToolUse", "SessionStart", "Stop"):
            if event not in events:
                continue
            expected[event] = []
            for block in events[event]:
                hooks = [{"type": h["type"], "command": h["command"].replace("${CLAUDE_PLUGIN_ROOT}", "."),
                          "timeout": h["timeout"]} for h in block["hooks"]]
                matcher = block.get("matcher")
                if matcher is None and event in ("SessionStart", "Stop"):
                    expected[event] += hooks
                elif matcher is None:
                    expected[event].append({"matcher": "", "hooks": hooks})
                elif matcher in AGY_UNMATCHED:
                    # No excluded matcher may select a tool in the converter's mapping.
                    for tools in AGY_MATCHERS.values():
                        for name in tools.split("|"):
                            self.assertNotRegex(name, matcher)
                else:
                    self.assertIn(matcher, AGY_MATCHERS, "new matcher: regenerate the root hooks.json")
                    expected[event].append({"matcher": AGY_MATCHERS[matcher], "hooks": hooks})
        if root == CORE:
            bash, = (h for b in expected["PreToolUse"] for h in b["hooks"]
                     if ' bash "./hooks/bash_command_guard.sh"' in h["command"])
            bash["command"] = (
                'entry=./hooks/agy_bash_guard_entry.sh; [ -f "$entry" ] && [ ! -L "$entry" ] && '
                'tail -n 1 "$entry" 2>/dev/null | '
                "{ IFS= read -r last && [ \"$last\" = '# agy-bash-guard-entry-end' ]; } && "
                'bash "$entry" 2>/dev/null || '
                "printf '%s\\n' '{\"decision\":\"deny\",\"reason\":\"Reinstall the agy harness-core plugin.\"}'")
        base = "." if root == CORE else "../harness-core"
        for guard in AGY_GUARDS[root.name]:
            old = [h for b in expected["PreToolUse"] for h in b["hooks"] if f"hooks/{guard}" in h["command"]]
            self.assertEqual(len(old), 1, guard)
            old[0]["command"] = (f"entry={base}/hooks/agy_guard_entry.sh; "
                                 '[ -f "$entry" ] && tail -n 1 "$entry" 2>/dev/null | '
                                 "{ IFS= read -r last && [ \"$last\" = '# agy-guard-entry-end' ]; } && "
                                 f'bash "$entry" {guard}'
                                 " 2>/dev/null || printf '%s\\n' '{\"decision\":\"deny\",\"reason\":\"Reinstall the agy harness-core plugin.\"}'")
        manifest = json.loads((root / "hooks.json").read_text())
        self.assertEqual(manifest, {root.name: expected})
        plugin = json.loads((root / ".antigravity-plugin/plugin.json").read_text())
        self.assertEqual(plugin["name"], root.name)
        # Only agy reaches the entry: no other CLI's registration names it.
        for other in (shared, CORE.parent / "cross_cli_hooks.json"):
            self.assertNotIn("agy_bash_guard_entry", other.read_text())
            self.assertNotIn("agy_guard_entry", other.read_text())

    def test_agy_guard_endings(self):
        # The agy entry allows only when the guard and lib.sh end with these
        # lines (#495). If one changes, update ENDINGS in agy_bash_guard_entry.py;
        # otherwise agy denies every shell command.
        sys.path.insert(0, str(HOOKS))
        try:
            import agy_bash_guard_entry as entry
        finally:
            sys.path.pop(0)
        self.assertEqual(set(entry.ENDINGS), {"bash_command_guard.sh", "lib.sh"})
        for name, ending in entry.ENDINGS.items():
            with self.subTest(name):
                text = (HOOKS / name).read_bytes()
                self.assertTrue(text.endswith(ending), f"{name} no longer ends with its ENDINGS entry")
                # Once only, so a copy cut short anywhere cannot end with it.
                self.assertEqual(text.count(ending), 1, name)
                self.assertGreaterEqual(ending.count(b"\n"), 3, name)
                self.assertTrue(entry.whole(name))

    def test_agy_size_guard_endings(self):
        # The agy entry checks the last lines of the guard and its helpers (#495).
        # Update ENDINGS in agy_guard_entry.py when those lines change.
        sys.path.insert(0, str(HOOKS))
        try:
            import agy_guard_entry as entry
        finally:
            sys.path.pop(0)
        self.assertEqual(set(entry.ENDINGS) - entry.HELPERS, set.union(*AGY_GUARDS.values()))
        for name, ending in entry.ENDINGS.items():
            with self.subTest(name):
                text = Path(entry.script(name)).read_bytes()
                self.assertTrue(text.endswith(ending), f"{name} no longer ends with its ENDINGS entry")
                # Once only, so a copy cut short anywhere cannot end with it.
                self.assertEqual(text.count(ending), 1, name)
                self.assertGreaterEqual(ending.count(b"\n"), 3, name)
                self.assertTrue(entry.whole(name))

    def native(self, root, name, raw):
        blocks = json.loads((root / "hooks.json").read_text())[root.name]["PreToolUse"]
        command, = (h["command"] for b in blocks for h in b["hooks"] if name in h["command"])
        proc = subprocess.run(["sh", "-c", command], input=raw, cwd=root, env=self.env,
                              capture_output=True, check=True, timeout=5)
        self.assertEqual(proc.stderr, b"")
        return proc.stdout

    def test_all_native_guards_refuse_oversize(self):
        for plugin, guards in AGY_GUARDS.items():
            for guard in guards:
                tool = "run_command"
                if guard == "credential_file_read_guard.sh":
                    tool = "grep_search"
                elif guard.startswith("check_"):
                    tool = "write_file"
                with self.subTest(guard=guard):
                    data = self.event("echo ok")
                    data["toolCall"]["name"] = tool
                    data["toolCall"]["args"]["other"] = "x" * (128 * 1024)
                    answer = json.loads(self.native(CORE.parent / plugin, guard, json.dumps(data).encode()))
                    self.assertEqual(answer["decision"], "deny")
                    self.assertIn("(#651)", answer["reason"])

    def guard_fixture(self):
        root = self.root / CORE.name
        name = "branch_policy_guard.sh"
        shutil.copytree(CORE, root, ignore=shutil.ignore_patterns(name, "__pycache__", "tests"))
        return root, name

    def test_native_limit_counts_all_argument_bytes_and_replays_stdin(self):
        root, name = self.guard_fixture()
        (root / "hooks" / name).write_text('if true; then\n    cat > "$HOME/seen"\nfi\n\nexit 0\n')
        seen = self.root / "seen"
        for tool in ("run_command", "write_file", "write_to_file", "edit_file", "replace_file_content"):
            with self.subTest(tool=tool):
                data = self.event("echo ok")
                data["toolCall"]["name"] = tool
                args = data["toolCall"]["args"]
                args["other"] = "水"
                limit = (64 if tool == "run_command" else 128) * 1024
                size = len(json.dumps(args, ensure_ascii=False, separators=(",", ":")).encode())
                args["other"] += "x" * (limit - size)
                raw = json.dumps(data, indent=2).encode() + b"\n"
                self.assertEqual(self.native(root, name, raw), b"")
                self.assertEqual(seen.read_bytes(), raw)
                seen.unlink()
                args["other"] += "x"
                result = self.native(root, name, json.dumps(data).encode())
                self.assertEqual(json.loads(result)["decision"], "deny")
                self.assertFalse(seen.exists())

    def test_native_guard_failure_is_an_explicit_deny(self):
        root, name = self.guard_fixture()
        guard = root / "hooks" / name
        raw = json.dumps(self.event("echo ok")).encode()
        for body in ("", "exit 2", "printf invalid", "sleep 30"):
            with self.subTest(body=body):
                if body:
                    guard.write_text(f"if true; then\n    {body}\nfi\n\nexit 0\n")
                result = self.native(root, name, raw)
                self.assertEqual(json.loads(result)["decision"], "deny")

    def test_native_rejects_malformed_input_and_unknown_guards(self):
        for raw in (b"{", b'{"toolCall":{"name":"run_command","args":[]}}'):
            result = self.native(CORE, "branch_policy_guard.sh", raw)
            self.assertEqual(json.loads(result)["decision"], "deny")
        for name in ("lib.sh", "other.sh", "bash_command_guard.sh"):
            proc = subprocess.run(["bash", str(HOOKS / "agy_guard_entry.sh"), name],
                                  input=json.dumps(self.event("echo ok")).encode(), cwd=CORE,
                                  env=self.env, capture_output=True, check=True, timeout=5)
            self.assertEqual(json.loads(proc.stdout)["decision"], "deny")

    def test_native_deny_keeps_compact_output(self):
        name = "check_zsh_reserved_vars.sh"
        data = self.event("echo ok")
        data["toolCall"] = {"name": "write_file", "args": {"Path": "sample.sh", "Content": "status=1\n"}}
        raw = json.dumps(data).encode()
        direct = subprocess.run(["bash", str(HOOKS / name)], input=raw, cwd=CORE, env=self.env,
                                capture_output=True, check=True, timeout=5)
        self.assertEqual(json.loads(direct.stdout)["decision"], "deny")
        self.assertEqual(self.native(CORE, name, raw), direct.stdout)

    def test_native_rails_requires_core_entry(self):
        root = self.root / "harness-rails"
        root.mkdir()
        shutil.copy2(CORE.parent / root.name / "hooks.json", root)
        for guard in AGY_GUARDS[root.name]:
            result = self.native(root, guard, json.dumps(self.event("echo ok")).encode())
            self.assertEqual(json.loads(result)["decision"], "deny")

    def test_incomplete_native_wrapper_never_allows(self):
        wrapper = self.root / "harness-core/hooks/agy_guard_entry.sh"
        wrapper.parent.mkdir(parents=True)
        for plugin in AGY_GUARDS:
            (self.root / plugin).mkdir(exist_ok=True)
            shutil.copy2(CORE.parent / plugin / "hooks.json", self.root / plugin)
        source = (HOOKS / wrapper.name).read_bytes()
        raw = json.dumps(self.event("echo ok")).encode()
        # Include an empty file, every line boundary and a missing final newline.
        cuts = {0, len(source) - 1}
        cuts.update(i + 1 for i, byte in enumerate(source[:-1]) if byte == 10)
        for end in sorted(cuts):
            wrapper.write_bytes(source[:end])
            for plugin, guards in AGY_GUARDS.items():
                for guard in guards:
                    with self.subTest(end=end, guard=guard):
                        result = self.native(self.root / plugin, guard, raw)
                        self.assertEqual(json.loads(result)["decision"], "deny")
                        self.assertIn(b"Reinstall", result)
        self.assertTrue(source.endswith(b"# agy-guard-entry-end\n"))
        self.assertEqual(source.count(b"# agy-guard-entry-end"), 1)

    def test_invalid_bash_entry_never_allows(self):
        root = self.root / CORE.name
        wrapper = root / "hooks/agy_bash_guard_entry.sh"
        wrapper.parent.mkdir(parents=True)
        shutil.copy2(CORE / "hooks.json", root)
        raw = json.dumps(self.event("echo ok")).encode()
        source = (HOOKS / wrapper.name).read_bytes()
        self.assertTrue(source.endswith(b"# agy-bash-guard-entry-end\n"))
        self.assertEqual(source.count(b"# agy-bash-guard-entry-end"), 1)

        def check():
            result = self.native(root, wrapper.name, raw)
            self.assertEqual(json.loads(result), {
                "decision": "deny", "reason": "Reinstall the agy harness-core plugin."})

        cuts = {0, len(source) - 1}
        cuts.update(i + 1 for i, byte in enumerate(source[:-1]) if byte == 10)
        for end in sorted(cuts):
            with self.subTest(end=end):
                wrapper.write_bytes(source[:end])
                check()
        wrapper.unlink()
        check()
        wrapper.symlink_to(HOOKS / wrapper.name)
        check()
        wrapper.unlink()
        wrapper.mkdir()
        check()

    def test_large_file_write_and_malformed_input(self):
        self.env["ANTIGRAVITY_CONVERSATION_ID"] = "runtime"
        payload = self.event("echo ok")
        payload["lastUserInput"] = "test\n" * 30000
        for hook, path, line in [
            ("check_zsh_reserved_vars.sh", "test.zsh", "status=1"),
            ("check_psycopg_placeholders.sh", "test.py", 'cur.execute("SET x = %s", (n,))'),
        ]:
            with self.subTest(hook=hook):
                args = {"Path": path, "Content": line + "\n" + "# comment\n" * 15000}
                payload["toolCall"].update(name="write_file", args=args)
                self.assertEqual(self.run_hook(hook, payload)["decision"], "deny")
                args["Content"] = "# ok"
                self.assertIsNone(self.run_hook(hook, payload))
                del args["Content"]
                self.assertEqual(self.run_hook(hook, payload)["decision"], "deny")

    def test_large_post_tool_error_reaches_scrubber(self):
        self.transcript.touch()
        payload = dict(self.event("echo ok"), hookEventName="PostToolUse",
                       lastUserInput="x" * 150000, error="exit status 1\n" * 12000)
        self.assertIn("no salt", self.run_hook("credential_scrub.sh", payload)["overwriteResult"])
        self.assertIsNone(self.run_hook("credential_scrub.sh", payload))

    def test_broken_serializer_still_refuses(self):
        self.env["ANTIGRAVITY_CONVERSATION_ID"] = "runtime"
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        jq = self.root / "jq"
        jq.write_text("#!/bin/sh\nexit 1\n")
        jq.chmod(0o700)
        for hook in ("bash_command_guard.sh", "credential_file_read_guard.sh"):
            self.assertEqual(self.run_hook(hook, self.event("echo ok"))["decision"], "deny")

    def response(self, text, **fields):
        return dict(type="PLANNER_RESPONSE", source="MODEL", status="DONE", content=text, **fields)

    def stop(self, name, rows, *args):
        self.transcript.write_text("".join(json.dumps(row) + "\n" for row in rows))
        event = dict(self.base, hookEventName="Stop", terminationReason="NO_TOOL_CALL")
        out = self.run_hook(name, event, *args)
        self.assertEqual(set(out), {"decision", "reason"})
        self.assertEqual(out["decision"], "continue")
        self.assertIsNone(self.run_hook(name, dict(event, continuationActive=True), *args))
        self.assertIsNone(self.run_hook(name, dict(event, terminationReason="USER_CANCELED"), *args))
        return out["reason"]

    def test_stop_language_and_stall(self):
        self.env["HARNESS_JAPANESE_REPLY_GATE"] = "1"  # opt-in (#768)
        english = "Please check the result of this change."
        self.stop("japanese_reply_gate.py", [self.response(english)])
        self.stop("stall_autocontinue.sh", [self.response('<invoke name="example">')])
        rows = [self.response(english), self.response("結果を確認した。全件合格。", thinking=english),
                {"type": "GENERIC", "source": "MODEL", "content": english}]
        self.transcript.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.assertIsNone(self.run_hook("japanese_reply_gate.py", dict(self.base, hookEventName="Stop")))

    def test_stop_review_depth(self):
        prompt = dict(type="USER_INPUT", source="USER_EXPLICIT",
                      content="Review this change for security.\nChanged files:\n- demo.py\n\n")
        verdict = self.response("no_findings")
        self.stop("sr_depth_gate.py", [prompt, verdict], "--hook")
        read = self.response("", tool_calls=[{"name": "read_file", "args": {"Path": "/src/demo.py"}}])
        self.transcript.write_text("".join(json.dumps(row) + "\n" for row in [prompt, read, verdict]))
        self.assertIsNone(self.run_hook("sr_depth_gate.py", dict(self.base, hookEventName="Stop"), "--hook"))

    def test_quarantine_uses_same_conversation_across_events(self):
        hook = "fabricated_user_turn_guard.py"
        call = self.event("echo ok")
        self.assertIsNone(self.run_hook(hook, call))
        self.stop("fabricated_user_turn_advisor.py", [self.response("user 頼んだ")])
        ask = self.run_hook(hook, call)
        self.assertEqual(set(ask), {"decision", "reason"})
        self.assertEqual(ask["decision"], "deny")  # agy runs the tool on ask (#693)
        self.assertIn("Antigravity cannot ask for approval", ask["reason"])
        self.assertIsNone(self.run_hook(hook, dict(call, hookEventName="PostToolUse")))
        self.assertIsNone(self.run_hook(hook, dict(call, conversationId="other")))


if __name__ == "__main__":
    unittest.main()
