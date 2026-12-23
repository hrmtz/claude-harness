#!/usr/bin/env python3
"""Offline unit tests with synthetic data. No host log or Docker dependency."""
import copy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bindings
import ere_lines
import faults
from evidence import CLIS, Invalid, check_explain, decision, encode, parse
from replay_worker import (check_run, compare, controls, expectation, request,
                           validate)
from session_logs import denominator, extract
from gen_inputs import verify_fixture

CWD = "/project/../checkout"
UID = "toolu_" + "a" * 24
SID = "8c0ca679-7ca5-414a-bf1a-e5ca362d5376"
CMD = "fixture text\n\u65e5\u672c\u8a9e\n"
OK = 0, b"", b""
FILES = dict.fromkeys(("Body", "Symlink", "Sops", "AgyCwd"), False)
CALL = ("claude", UID, SID, "/checkout", CMD, "")


def claude(uid=UID, command=CMD, cwd=CWD, typ="assistant"):
    return {"type": typ, "sessionId": SID, "cwd": cwd,
            "message": {"role": "assistant", "content": [
                {"type": "tool_use", "name": "Bash", "id": uid, "input": {"command": command}}]}}


class Logs(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name)

    def write(self, path, *rows):
        log = self.home / path
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"".join(encode(row) + b"\n" for row in rows))
        return log

    def test_copies_and_reasons(self):
        hook, _env, _cwd = request(CALL)
        path = self.write(".claude/projects/a/subagents/agent-1.jsonl",
                          claude(UID + "b", cwd=None), claude(UID, "short", typ="copy"),
                          claude(UID + "c", cwd=None), claude(UID + "d", command=None),
                          claude("bad id"), parse(hook))
        self.write(".claude/projects/b.jsonl", claude())
        self.write(".claude/projects/a/subagents/other.jsonl", {"type": "user", "message": {"content": CMD}})
        (path.parent / "link.jsonl").symlink_to(path)
        calls, stats = extract(self.home)
        self.assertIn(CALL, calls)
        self.assertEqual(len(calls), 2)
        info = stats["claude"]
        self.assertEqual(info["sidechain_calls"], 5)
        self.assertEqual(info["excluded"], {"no-command": 1, "no-cwd": 1, "unparseable": 1, "duplicate": 1})
        self.assertEqual(info["cwd_fallback"], 1)
        self.assertEqual((info["hook_pairs"], info["hook_command_equal"]), (1, 1))
        broken = copy.deepcopy(stats)
        broken["claude"]["found"] -= 1
        with self.assertRaises(Invalid):
            denominator(broken, [call[:2] for call in calls])

    def test_sample_compares_only_commands_for_each_tool_id(self):
        hook = parse(request(CALL)[0])
        hook.update(cwd="/elsewhere", permission_mode="plan")
        other = copy.deepcopy(hook)
        other["tool_use_id"] = UID + "b"
        changed = copy.deepcopy(other)
        changed["tool_input"]["command"] += " "
        self.write(".claude/projects/a.jsonl", claude(), claude(UID + "b"),
                   hook, hook, other, changed)
        _, stats = extract(self.home)
        self.assertEqual(stats["claude"]["hook_pairs"], 2)
        self.assertEqual(stats["claude"]["hook_command_equal"], 1)

    def test_codex_item_and_function(self):
        def item(typ, **kwargs):
            return {"type": "response_item", "payload": {"type": typ, **kwargs}}
        self.write(".codex/sessions/day/rollout-1.jsonl",
                   {"type": "session_meta", "payload": {"id": SID, "cwd": CWD}},
                   item("custom_tool_call", name="exec", call_id="call_ignore", input=CMD),
                   item("function_call", name="exec_command", call_id="call_1", arguments=encode({"cmd": CMD}).decode()),
                   item("function_call", name="shell_command", call_id="call_bad", arguments="{"),
                   item("function_call", name="shell", call_id="call_2", arguments={"command": ["bash", "-lc", CMD]}),
                   {"type": "event_msg", "payload": {"type": "item_completed", "item": {
                       "type": "CommandExecution", "id": "exec-" + SID, "command": ["/bin/zsh", "-c", CMD], "cwd": CWD}}})
        calls, stats = extract(self.home)
        self.assertEqual([c[4] for c in calls], [CMD] * 3)
        self.assertTrue(all(c[3] == "/checkout" for c in calls))
        self.assertEqual(stats["codex"]["opaque_exec"], 1)
        self.assertEqual(stats["codex"]["excluded"]["unparseable"], 1)

    def test_other_hosts(self):
        self.write(f".kimi-code/sessions/w/{SID}/agents/main/wire.jsonl",
                   {"type": "context.append_loop_event", "cwd": CWD, "event": {
                       "type": "tool.call", "name": "Bash", "toolCallId": "tc_1", "args": {"command": CMD}}})
        self.write(f".grok/sessions/%2Fcheckout/{SID}/chat_history.jsonl",
                   {"role": "assistant", "tool_calls": [{"id": "call_2", "function": {
                       "name": "run_terminal_command", "arguments": {"command": CMD}}}]})
        self.write(f".gemini/antigravity-cli/transcripts/{SID}.jsonl",
                   {"type": "PLANNER_RESPONSE", "source": "MODEL", "tool_calls": [
                       {"id": "call_3", "name": "run_command", "args": {"CommandLine": CMD, "Cwd": CWD}}]})
        calls, _ = extract(self.home)
        self.assertEqual({call[0] for call in calls}, {"kimi", "grok", "agy"})
        for call in calls:
            raw, env, cwd = request(call)
            p = parse(raw)
            self.assertTrue(cwd.startswith("/work/replay/cwd/"))
            if call[0] == "agy":
                self.assertEqual(p["toolCall"]["args"], {"CommandLine": CMD, "Cwd": cwd})
                self.assertEqual(env["ANTIGRAVITY_CONVERSATION_ID"], SID)
            if call[0] == "grok":
                self.assertEqual(p["toolInput"]["command"], CMD)
                self.assertEqual(env["GROK_SESSION_ID"], SID)
            if call[0] == "kimi":
                self.assertEqual(p["tool_input"]["command"], CMD)
                self.assertEqual(env["HARNESS_CHASSIS"], "kimi")

    def test_file_uri_and_relative_workdir_do_not_accumulate(self):
        rows = [{"type": "session_meta", "payload": {"id": SID, "cwd": "/base"}}]
        for i, cwd in enumerate(("file:///a%20b/c", "file://localhost/a%20b/c", "sub", "sub", "")):
            rows.append({"type": "event_msg", "payload": {"type": "item_completed", "item": {
                "type": "CommandExecution", "id": f"call_{i}", "command": ["sh", "-c", CMD], "cwd": cwd}}})
        self.write(".codex/sessions/day/rollout-uri.jsonl", *rows)
        calls, _ = extract(self.home)
        self.assertEqual([c[3] for c in calls], ["/a b/c", "/a b/c", "/base/sub", "/base/sub", "/base"])

    def test_empty_and_truncated_fail(self):
        with self.assertRaises(Invalid):
            extract(self.home)
        self.write(".claude/projects/a.jsonl", claude()).write_bytes(b"{")
        with self.assertRaises(Invalid):
            extract(self.home)


class Comparator(unittest.TestCase):
    def test_jq_parse_error_is_ere_only(self):
        failure = subprocess.CompletedProcess([], 5, b"", b"jq: parse error: malformed fixture")
        with mock.patch("ere_lines.subprocess.run", return_value=failure):
            self.assertEqual(ere_lines.command(b"{"), (None, "jq-parse-error-5"))
            for rc in (5, 124, 127):
                failure.returncode, failure.stderr = rc, b""
                with self.assertRaises(Invalid):
                    ere_lines.command(b"{")

    def test_protocols(self):
        nested = encode({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                         "permissionDecision": "deny", "permissionDecisionReason": "rule"}})
        simple = encode({"decision": "deny", "reason": "rule"})
        for cli in CLIS:
            good, wrong = (simple, nested) if cli in ("agy", "grok") else (nested, simple)
            self.assertEqual(decision(cli, (0, good, b"")), "deny")
            self.assertEqual(decision(cli, (2, b"", b"")), "allow" if cli == "agy" else "refuse")
            for rc, bad in ((0, wrong), (0, good + good), (0, b"{}"), (124, b""), (-9, b""), (None, b"")):
                with self.assertRaises((Invalid, ValueError)):
                    decision(cli, (rc, bad, b""))
        self.assertEqual(decision("claude", (2, b"", b"guard run timed out or its watchdog could not start")), "timeout")
        with self.assertRaises(Invalid):
            parse(b'{"a":1,"a":2}')

    def test_binding_and_bytes(self):
        spec = expectation(0, CALL, *request(CALL))
        proof = compare(*spec, OK, (0, b"", b"\xff"), [], FILES, {}, False)
        row, _ = validate(spec, proof, [])
        self.assertEqual(row["match"], "unexplained")
        self.assertNotIn(CMD.encode(), encode(row))
        self.assertNotIn(SID.encode(), encode(row))
        self.assertNotIn(b"checkout", encode(row))
        stats = {k: {"found": int(k == "claude"), "replayed": int(k == "claude"),
                     "excluded": dict.fromkeys(("duplicate", "no-command", "no-cwd", "unparseable"), 0)}
                 for k in CLIS}
        self.assertEqual(check_run(stats, [spec[0]], [row]), [spec[0]])
        for bad in ([], [row, row], [dict(row, input_sha256="0" * 64)]):
            with self.assertRaises(Invalid):
                check_run(stats, [spec[0]], bad)
        for change in ("env", "cwd", "data", "order"):
            raw, env, cwd = request(CALL)
            if change == "env":
                env["HOME"] += "/other"
            if change == "cwd":
                cwd += "/other"
            if change == "data":
                raw += b"\n"
            with self.assertRaises(Invalid):
                validate(expectation(int(change == "order"), CALL, raw, env, cwd), proof, [])
        for bad in (dict(row, extra=CMD), dict(row, rule_ids=["unknown"]), dict(row, match="equal")):
            with self.assertRaises(Invalid):
                validate(spec, (bad, *proof[1:]), [])

    def test_controls_use_the_real_path(self):
        explain = encode({"exit": 0, "ids": [], "files": FILES, "kind": "allow", "stdout": "", "stderr": ""})
        with mock.patch("replay_worker.execute", side_effect=[OK, OK, (0, explain, b"")]):
            self.assertEqual(controls(CALL, [], {})["planted"][:2], list(CALL[:2]))
        with self.assertRaises(Invalid):
            check_explain(explain, (0, b"", b"\0"), "allow", [])

    def test_synthetic_artifacts(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "calls" / "id"
            d.mkdir(parents=True)
            stubs = Path(t) / "stubs"
            stubs.mkdir()
            stub = stubs / "grep"
            stub.write_text("exit 2")
            stub.chmod(0o700)
            with mock.patch("faults.os.access", side_effect=lambda path, mode: str(path).startswith("/usr/")):
                self.assertEqual(faults.classify(stubs), ("pattern match=fail", []))
            bindings.prepare(d, b"a", {"PATH": "/bin"}, "/test", "case", stubs)
            (d / "old.ids").write_text("[]")
            proc = subprocess.CompletedProcess([], 0, b"", b"")
            bindings.dump(d, "old", proc)
            for side in ("new", "new_fault"):
                bindings.dump(d, side, proc, subprocess.CompletedProcess([], 0, b"{}", b""))
            bindings.verify(d, True)
            for name in ("env", "stdin", "test", "cwd", "standin", "fault", "old.ids", "old.rc",
                         "new.err", "new_fault.rc", "new_fault.explain"):
                old = (d / name).read_bytes()
                (d / name).write_bytes(b"replacement")
                with self.assertRaises((Invalid, ValueError)):
                    bindings.verify(d, True)
                (d / name).write_bytes(old)
            (d / "standin").unlink()
            with self.assertRaises(Invalid):
                bindings.verify(d, False)
        with self.assertRaises(ValueError):
            verify_fixture(b"")


if __name__ == "__main__":
    unittest.main()
