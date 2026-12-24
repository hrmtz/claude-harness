#!/usr/bin/env python3
"""Offline unit tests with synthetic data. No host log or Docker dependency."""
import copy
from collections import Counter
import contextlib
import errno
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bindings
import codex_blocks
import ere_lines
import faults
import prove_candidates
import replay as runner
import replay_checkpoint
import sandbox
import session_logs
from evidence import CLIS, Invalid, check_explain, counters, decision, encode, parse, sha
from replay import check_checkout, confirm_block, replay, replay_scratch, save
from prove_candidates import observe_file, prove
from sandbox import Sandbox, image_tag
from verify_outputs import checksums, reconcile, verify
from replay_worker import (check_run, compare, controls, expectation, request,
                           validate, validate_record)
from session_logs import (ALL_CUT, CLASS_FIELDS, CLAUDE_CLASSES, CUT_EDGE, DATAFLOW_ONLY, DEFINITION, EXCLUSIONS,
                          NO_ID, OTHER, OVERSIZE, REJECTED_TOOL_NAME, SYMLINK_SKIPPED, UNKNOWN_SHAPE, UNMATCHED,
                          UNOBSERVED, UNOBSERVED_CANDIDATE, UNRECOGNIZED, denominator, extract)
from gen_inputs import FIXTURE_BLOB, FIXTURE_SHA256, verify_fixture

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


def claude_started(command=CMD):
    return {"type": "call-started", "name": "Bash", "toolUseId": UID,
            "input": {"command": command}, "sessionId": SID,
            "lastRowUuid": "11111111-1111-4111-8111-111111111111",
            "promptUuid": "22222222-2222-4222-8222-222222222222",
            "timestamp": "2026-01-01T00:00:00.000Z"}


def claude_off_case(uid=UID):
    row = claude(uid)
    row["isSidechain"] = True
    row["message"]["content"][0]["name"] = "bash"
    return row


def claude_result(uid=UID, error=True, content="<tool_use_error>No such tool available: bash</tool_use_error>"):
    result = {"type": "tool_result", "tool_use_id": uid, "is_error": error, "content": content}
    return {"type": "user", "isSidechain": True, "sessionId": SID,
            "message": {"role": "user", "content": [result]}}


def json_round(value):
    return parse(encode(value))


def claude_flow(*ids):
    return {"type": "data-flow-records", "sessionId": SID, "v": 1,
            "records": [{"tool_use_id": uid, "tool_name": "Bash"} for uid in ids]}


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
        (path.parent / "alias").symlink_to(path.parent)
        (path.parent / "missing").symlink_to(path.parent / "absent")
        calls, stats = extract(self.home)
        self.assertIn(CALL, calls)
        self.assertEqual(len(calls), 2)
        info = stats["claude"]
        self.assertEqual((info[SYMLINK_SKIPPED], info["vanished-before-snapshot"]), (3, 0))
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertIn("claude", prove(self.home, stats))
        self.assertIn("symlink-skipped 3", printed.getvalue())
        self.assertEqual(info["sidechain_calls"], 5)
        self.assertEqual(info["excluded"], {"no-command": 1, "no-cwd": 1, "unparseable": 1, "duplicate": 1,
                                            "blocked-unresolved": 0, OVERSIZE: 0, UNKNOWN_SHAPE: 0})
        self.assertEqual(info["cwd_fallback"], 1)
        self.assertEqual((info["hook_pairs"], info["hook_command_equal"]), (1, 1))
        broken = copy.deepcopy(stats)
        broken["claude"]["found"] -= 1
        with self.assertRaises(Invalid):
            denominator(broken, [call[:2] for call in calls])

    def test_claude_call_started_at_eof_without_assistant(self):
        started = claude_started()
        self.assertEqual(list(session_logs.calls("claude", started)), [(UID, started["input"], "", False)])
        encoded = dict(started, input=encode(started["input"]).decode())
        self.assertEqual(list(session_logs.calls("claude", encoded)), [(UID, started["input"], "", False)])
        self.assertEqual(list(session_logs.calls("claude", dict(started, name="Read"))), [])
        log = self.write(".claude/projects/a.jsonl", {"type": "user", "sessionId": SID, "cwd": CWD})
        with log.open("ab") as stream:
            stream.write(encode(started))  # Complete JSON without a trailing newline.
        calls, stats = extract(self.home)
        self.assertEqual(calls, [CALL])
        st = stats["claude"]
        self.assertEqual((st["found"], st["replayed"], st["cwd_fallback"], st[UNMATCHED]), (1, 1, 1, 0))

    def test_claude_call_started_without_usable_command_stays_unmatched(self):
        missing = claude_started()
        del missing["input"]
        for row in (missing, dict(missing, input="{"), dict(missing, input=[]),
                    dict(missing, input={}), claude_started(""), claude_started(1)):
            with self.subTest(input=row.get("input")):
                proof = session_logs.CandidateProof()
                found = proof.observe("claude", row)
                self.assertEqual(proof.counts()[UNMATCHED], 1)
                self.assertEqual(found, [])

    def test_claude_assistant_outranks_call_started_in_either_order(self):
        started, assistant = claude_started("different"), claude(cwd=None)
        for rows in ((started, assistant), (assistant, started)):
            with self.subTest(first=rows[0]["type"]):
                self.write(".claude/projects/a.jsonl", {"type": "user", "sessionId": SID, "cwd": CWD}, *rows)
                calls, stats = extract(self.home)
                self.assertEqual(calls, [CALL])
                st = stats["claude"]
                self.assertEqual((st["found"], st["replayed"], st["excluded"]["duplicate"]), (2, 1, 1))
                self.assertEqual((st["shell_records"], st["shell_yielded"], st[UNMATCHED]), (2, 2, 0))

    def test_claude_truncated_call_started_at_eof_is_fatal(self):
        log = self.write(".claude/projects/a.jsonl", claude(UID + "b"))
        with log.open("ab") as stream:
            stream.write(encode(claude_started())[:-1])
        with self.assertRaisesRegex(Invalid, "^malformed-log cli=claude kind=plain site=decode position=last$"):
            extract(self.home)

    def test_claude_rejected_tool_name_requires_matching_error_result(self):
        tagged = "<tool_use_error>Error: No such tool available: bash</tool_use_error>"
        text = [{"type": "text", "text": "  " + tagged + "\n"}]
        for extra, rejected in (([], 0), ([claude_result()], 1), ([claude_result(error=False)], 0),
                                ([claude_result(content=text)], 1),
                                ([claude_result(content=text * 2)], 0),
                                ([claude_result(content="No such tool available: bash")], 0),
                                ([claude_result(content="Exit code 1\n" + tagged)], 0),
                                ([claude_result(content=tagged + "\nmore output")], 0),
                                ([claude_result(content=tagged.replace("bash", "a" * 64))], 1),
                                ([claude_result(content=tagged.replace("bash", "a" * 65))], 0),
                                ([claude_result(error=1)], 0), ([claude_result(uid=UID + "x")], 0),
                                ([claude_result(content="other error")], 0),
                                ([{"extra": claude_result()}], 0)):
            with self.subTest(extra=extra):
                proof = session_logs.CandidateProof()
                for row in [claude_off_case(), *extra]:
                    self.assertEqual(proof.observe("claude", row), [])
                st = proof.counts()
                self.assertEqual((st["rejected-tool-name"], st["dataflow-only"], st[UNMATCHED]),
                                 (rejected, 0, 1 - rejected))

    def test_claude_failed_command_mentioning_rejection_stays_unmatched(self):
        proof = session_logs.CandidateProof()
        proof.observe("claude", {"type": "progress", "data": claude()})
        proof.observe("claude", claude_result(content="Exit code 1\nlog: No such tool available in plugin registry"))
        st = proof.counts()
        self.assertEqual((st["shell_records"], st[REJECTED_TOOL_NAME], st[UNMATCHED]), (1, 0, 1))
        self.assertFalse(session_logs.candidates_pass(st))

    def test_claude_dataflow_only_checks_all_files_in_both_orders(self):
        started = claude_started()
        del started["input"]
        other = claude()
        other["message"]["content"][0]["name"] = "Read"
        flow = claude_flow(UID, UID)
        for row, missed in ((other, 2), (claude_off_case(), 3), (started, 3),
                            (claude_result(error=False), 2), ({"nested": [{"reference": UID}]}, 2),
                            ({"reference": UID + "x"}, 0)):
            for first, last in ((flow, row), (row, flow)):
                with self.subTest(row=row, flow_first=first is flow):
                    self.write(".claude/projects/a.jsonl", claude(UID + "b"), first)
                    self.write(".claude/projects/z/subagents/side.jsonl", last)
                    calls, stats = extract(self.home)
                    self.assertEqual([call[1] for call in calls], [UID + "b"])
                    st = stats["claude"]
                    self.assertEqual((st["dataflow-only"], st["dataflow-only-records"],
                                      st["rejected-tool-name"], st[UNMATCHED]),
                                     (0, 0, 0, missed) if missed else (1, 2, 0, 0))

    def test_claude_dataflow_only_indexes_tool_ids_and_keeps_unknown_ids_unmatched(self):
        proof = session_logs.CandidateProof()
        proof.observe("claude", {"texts": [UID, "ordinary output", "unknown-format"]})
        flow = claude_flow(UID, UID + "b", "unknown-format")
        flow["extra"] = {"type": "tool_result", "tool_use_id": "another-format"}
        proof.observe("claude", flow)
        self.assertEqual(proof.outside_flow, {hash(UID)})
        st = proof.counts()
        self.assertEqual((st["shell_records"], st[DATAFLOW_ONLY], st[UNMATCHED]), (3, 1, 2))

    def test_claude_candidate_classes_are_disjoint_and_local(self):
        rows = (claude_result(), claude_flow(UID, UID), claude_off_case())
        for cli in CLIS:
            proof = session_logs.CandidateProof()
            for row in rows:
                proof.observe(cli, row)
            st = proof.counts()
            self.assertEqual((st["rejected-tool-name"], st["rejected-tool-name-records"],
                              st["dataflow-only"], st[UNMATCHED]),
                             (1, 3, 0, 0) if cli == "claude" else (0, 0, 0, 3))
            if cli == "claude":
                proof.observe(cli, claude())
                st = proof.counts()
                self.assertEqual((st["shell_yielded"], st["rejected-tool-name"],
                                  st["dataflow-only"], st[UNMATCHED]), (4, 0, 0, 0))

    def test_dataflow_row_with_embedded_tool_evidence_is_not_metadata_only(self):
        for block in (claude_off_case()["message"]["content"][0], claude_started(),
                      claude_result()["message"]["content"][0]):
            with self.subTest(kind=block["type"]):
                proof = session_logs.CandidateProof()
                proof.observe("claude", dict(claude_flow(UID), extra=block))
                st = proof.counts()
                self.assertEqual(st[DATAFLOW_ONLY], 0)
                self.assertEqual(st[UNMATCHED], st["shell_records"])

    def test_api_request_copy_before_or_after_assistant(self):
        blob = claude(command="cd /checkout && " + CMD, typ="api-request-blob")
        self.write(".claude/projects/c.jsonl", blob, claude(), blob, claude(command=CMD + " ",
                   typ="api-request-blob"))
        calls, stats = extract(self.home)
        self.assertEqual(calls, [CALL])
        info = stats["claude"]
        self.assertEqual((info["api_request_copies"], info["api_request_different"], info["api_request_cd"]),
                         (3, 3, 2))

    def test_count_only_ignores_ids_but_preserves_cli_cwd_and_command(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.write(".claude/projects/a.jsonl", claude(), claude(), dict(claude(UID + "b"), sessionId="s2"),
                   claude(UID + "c", cwd="/other"), claude(UID + "d", command="different"))
        self.write(".codex/sessions/rollout-1.jsonl", {"type": "session_meta", "payload": {"id": SID, "cwd": CWD}},
                   *[{"type": "response_item", "payload": {"type": "function_call", "name": "exec_command",
                      "arguments": {"cmd": CMD}, "call_id": "call_" + k, "turn_id": k}} for k in ("a", "b")])
        with (mock.patch("replay.Sandbox", side_effect=AssertionError), mock.patch("replay.check_checkout"),
              mock.patch("replay.git", return_value=""), contextlib.redirect_stdout(io.StringIO()) as printed,
              mock.patch.object(sys, "argv", ["replay.py", "--count-only", "--log-root", str(self.home)])):
            self.assertEqual(runner.main(), 0)
        output = printed.getvalue()
        self.assertIn("selected 6\n", output)
        self.assertIn("distinct-input 4\n", output)
        self.assertIn("| claude | 5 | 1 | 4 |", output)
        self.assertIn("| codex | 2 | 0 | 2 |", output)
        self.assertIn("| agy | 0 | 0 | 0 |", output)
        for private in (CMD, UID, SID, CWD, "different"):
            self.assertNotIn(private, output)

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

    def test_codex_blocked_outputs_link_by_id_and_ignore_quoted_markers(self):
        def event(uid, output=None):
            p = ({"type": "custom_tool_call", "name": "exec", "input": uid} if output is None else
                 {"type": "custom_tool_call_output", "output": [{"type": "input_text", "text": output}]})
            return {"type": "response_item", "payload": dict(p, call_id=uid)}
        notice = "Command blocked by PreToolUse hook"
        self.write(".codex/sessions/rollout-code.jsonl",
                   {"type": "session_meta", "payload": {"id": SID, "cwd": CWD}},
                   event("call_a"), event("call_b"), event("call_b", notice),
                   event("call_a", "Tool status:\n" + notice + ": reason"),
                   event("call_c"), event("call_c", "quoted source " + notice),
                   event("call_missing", notice))
        def recover(cells):
            self.assertEqual(cells, {"1:call_a": ("call_a", True, True), "1:call_b": ("call_b", True, False)})
            return {"1:call_b": None, "1:call_a": [CMD, "sub"]}
        calls, stats = extract(self.home, recover)
        self.assertEqual(calls, [("codex", "call_a", SID, "/checkout/sub", CMD, "")])
        info = stats["codex"]
        self.assertEqual((info["found"], info["replayed"], info["excluded"]["blocked-unresolved"]), (3, 1, 2))
        self.assertEqual((info["opaque_exec"], info["blocked_marker"], info["blocked_outputs"]), (3, 4, 3))
        self.assertEqual(info["blocked_pending"], {"call_a": (sha(b"reason"), None)})
        self.assertEqual(info["blocked_recovered"], 0)
        with self.assertRaises(Invalid):
            extract(self.home, lambda cells: {"1:call_a": None})
        with self.assertRaises(Invalid):
            extract(self.home)
        _, stats = extract(self.home, lambda cells: {"1:call_a": [CMD, "sub"], "1:call_b": OVERSIZE})
        self.assertEqual(stats["codex"]["excluded"][OVERSIZE], 1)
        self.assertEqual(stats["codex"]["excluded"]["blocked-unresolved"], 1)

    def test_other_hosts(self):
        # kimi_wire_watcher.parse_wire, test_grok_provider.sh and sr_depth_gate._record_parts.
        self.write(f".kimi-code/sessions/w/{SID}/agents/main/wire.jsonl",
                   {"type": "context.append_loop_event", "event": {
                       "type": "tool.call", "name": "Bash", "toolCallId": "tc_0", "args": {"command": CMD}}},
                   {"type": "context.append_loop_event", "event": {
                       "type": "tool.result", "toolCallId": "tc_0", "result": {"output": ""}}},
                   {"type": "context.append_loop_event", "cwd": CWD, "event": {
                       "type": "tool.call", "name": "Bash", "toolCallId": "tc_1", "args": {"command": CMD}}})
        self.write(f".grok/sessions/%2Fcheckout/{SID}/chat_history.jsonl",
                   {"type": "assistant", "content": "", "model_id": "test", "tool_calls": [
                       {"id": "call_history", "name": "run_terminal_command",
                        "arguments": encode({"command": CMD}).decode()}]},
                   {"role": "assistant", "tool_calls": [{"id": "call_2", "function": {
                       "name": "run_terminal_command", "arguments": {"command": CMD}}}]})
        self.write(f".gemini/antigravity-cli/transcripts/{SID}.jsonl",
                   {"type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "", "tool_calls": [
                       {"id": "call_3", "name": "run_command", "args": {"CommandLine": CMD, "Cwd": CWD}}]})
        calls, stats = extract(self.home)
        self.assertEqual(stats["kimi"]["found"], 2)
        self.assertEqual(stats["kimi"]["excluded"]["no-cwd"], 1)
        self.assertEqual([c[1] for c in calls], ["tc_1", "call_history", "call_2", "call_3"])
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

    def test_grok_indexed_uuid_is_cli_specific_through_verification(self):
        prefix = f"call-{SID}-"
        ids = [prefix + suffix for suffix in ("1", "20", "", "123", "a")] + ["call-" + "z" * 38]
        self.write(f".grok/sessions/%2Fcheckout/{SID}/chat_history.jsonl",
                   {"type": "assistant", "tool_calls": [{"id": uid, "name": "run_terminal_command",
                    "arguments": {"command": CMD}} for uid in ids]})
        calls, stats = extract(self.home)
        self.assertEqual([c[1] for c in calls], ids[:2])
        self.assertEqual(stats["grok"]["excluded"]["unparseable"], 4)
        for call in calls:
            spec = expectation(0, call, *request(call))
            row = compare(*spec, OK, OK, [], FILES, {}, False)[0]
            validate_record(row, {})
            for cli in set(CLIS) - {"grok"}:
                with self.assertRaises(Invalid):
                    request((cli, *call[1:]))
                with self.assertRaises(Invalid):
                    validate_record(dict(row, cli=cli), {})

    def test_unsupported_call_records_are_excluded_without_guessing(self):
        self.write(".claude/projects/good.jsonl", claude())
        self.write(f".kimi-code/sessions/w/{SID}/agents/main/wire.jsonl",
                   {"type": "context.append_loop_event", "event": {"type": "tool.call",
                    "name": "Bash", "toolCallId": "tc_1", "input": CMD}})
        self.write(f".grok/sessions/%2Fcheckout/{SID}/chat_history.jsonl",
                   {"type": "unknown", "tool_calls": [{"id": "call_2", "name": "run_terminal_command",
                                                       "arguments": {"command": CMD}}]})
        self.write(f".gemini/antigravity-cli/transcripts/{SID}.jsonl",
                   {"type": "unknown", "tool_calls": [{"id": "call_3", "name": "run_command",
                                                       "args": {"CommandLine": CMD, "Cwd": CWD}}]})
        calls, stats = extract(self.home)
        self.assertEqual(calls, [CALL])
        for cli in ("kimi", "grok", "agy"):
            self.assertEqual((stats[cli]["found"], stats[cli]["excluded"][UNKNOWN_SHAPE]), (1, 1))
            self.assertEqual(stats[cli][UNRECOGNIZED], 0)

    def test_unrecognized_candidates_are_rows_outside_call_counts(self):
        paths = (".claude/projects/a.jsonl", ".codex/sessions/rollout-a.jsonl",
                 ".kimi/sessions/a/wire.jsonl", ".grok/sessions/a/chat_history.jsonl",
                 ".agy/sessions/a.jsonl")
        self.write(".claude/projects/known.jsonl", claude())
        for path, name, field in zip(paths, ("Bash", "functions.exec_command", "Shell",
                                            "run_terminal_command", "run_command"),
                                     ("command", "cmd", "command", "command", "CommandLine")):
            self.write(path, {"unexpected": [{"tool": name}, {"tool": name}]},
                       {"extra": {"args": {field: CMD}}}, [{"name": name, field: CMD}],
                       {"content": "Prose mentions Bash and command.", "shell": "/bin/sh"},
                       {"name": "read_file", "args": {"path": "file"}})
        calls, stats = extract(self.home)
        self.assertEqual(calls, [CALL])
        for cli, st in stats.items():
            self.assertEqual(st[UNRECOGNIZED], 3)
            self.assertEqual(st["found"], int(cli == "claude"))
            self.assertEqual(sum(st["excluded"].values()), 0)

    def test_shell_ids_checked_per_record_across_files_and_mixed_rows(self):
        echo = {"type": "call-started", "toolUseId": UID, "name": "Bash"}
        mixed = claude()
        mixed["extra"] = [echo, {"tool_name": "Bash", "tool_use_id": "call_missing"},
                          [{"name": "Bash", "id": "call_missing"}]]
        self.write(".claude/projects/a.jsonl", echo)
        self.write(".claude/projects/b/subagents/c.jsonl", mixed)
        self.write(".claude/projects/z.jsonl", [echo])
        self.write(".grok/sessions/a/chat_history.jsonl", {"unknown": [
            {"id": UID, "function": {"name": "run_terminal_command"}}]})
        self.write(".kimi/sessions/a/wire.jsonl", {"event": {"toolCallId": UID, "name": "Bash"}})
        self.write(".agy/sessions/a.jsonl", {"record": {"tool_call_id": UID, "name": "run_command"}})
        calls, stats = extract(self.home)
        self.assertEqual(calls, [CALL])
        st = stats["claude"]
        self.assertEqual((st[UNRECOGNIZED], st["shell_records"], st["shell_yielded"], st[UNMATCHED]),
                         (2, 6, 4, 2))
        self.assertEqual(st["excluded"]["duplicate"], 0)
        for cli in ("kimi", "grok", "agy"):
            self.assertEqual(stats[cli][UNMATCHED], 1)
        self.assertNotIn(b"call_missing", encode(stats))

    def test_tool_hook_ids_resolve_only_to_yielded_or_non_shell_calls(self):
        def hook(uid, event="PostToolUse"):
            return {"type": "attachment", "attachment": {
                "type": "hook_additional_context", "hookEvent": event, "toolUseID": uid}}
        other = {"type": "tool_use", "name": "Read", "id": "toolu_other"}
        self.write(".claude/projects/a.jsonl", hook(UID, "PreToolUse"), hook("toolu_other"),
                   hook("call_orphan"), hook("call_orphan"), hook("call_stop", "Stop"),
                   {"name": "Read", "id": "call_orphan"})
        self.write(".claude/projects/b.jsonl", claude(), {"message": {"content": [other]}},
                   {"tool_name": "Bash", "tool_use_id": "toolu_other"})
        _, stats = extract(self.home)
        st = stats["claude"]
        self.assertEqual((st["tool_hooks"], st["hook_yielded"], st["hook_non_shell"], st[UNOBSERVED]),
                         (4, 1, 1, 2))
        self.assertEqual(st[UNMATCHED], 1)
        self.assertNotIn(b"call_orphan", encode(stats))

    def test_shell_records_without_ids_include_mixed_siblings_and_nested_functions(self):
        mixed = claude()
        mixed["extra"] = [{"name": "Bash"}, {"toolName": "bash", "id": None},
                          {"name": "shell", "id": ""}, {"name": "Read"}]
        mixed["extra"] += [{"name": "Bash", k: {}} for k in ("input_schema", "parameters", "schema")]
        self.write(".claude/projects/a.jsonl", mixed)
        self.write(".grok/sessions/a/chat_history.jsonl", {"unknown": [
            {"id": UID, "function": {"name": "run_terminal_command"}},
            {"function": {"name": "run_terminal_command"}}]})
        _, stats = extract(self.home)
        self.assertEqual([stats["claude"][k] for k in (NO_ID, DEFINITION, OTHER, UNMATCHED)], [6, 3, 3, 0])
        self.assertEqual((stats["grok"][NO_ID], stats["grok"][UNMATCHED]), (1, 1))

    def test_frozen_sources_compare_committed_bytes_including_newlines(self):
        for name in sandbox.SOURCE_FILES:
            source = self.home / "plugins/harness-core" / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(b"synthetic\n" if name.endswith("/lib.sh") else b"synthetic")
        with mock.patch("sandbox.checked", return_value=b"synthetic") as read:
            result = sandbox.source_comparison(self.home, "a" * 40)
        self.assertEqual([k for k, v in result.items() if not v["equal"]], ["hooks/lib.sh"])
        for name, call in zip(sandbox.SOURCE_FILES, read.call_args_list):
            self.assertEqual(call.args[1][-1], "a" * 40 + ":plugins/harness-core/" + name)
        self.assertNotIn(b"synthetic", encode(result))

    def test_snapshot_proof_binds_original_prefix_and_rejects_missing_files(self):
        echo = {"name": "Bash", "toolUseId": UID}
        log = self.write(".claude/projects/old.jsonl", echo, claude())
        _, stats = extract(self.home)
        with log.open("ab") as stream:
            stream.write(encode(dict(echo, toolUseId="call_late")) + b"\n")
        self.write(".claude/projects/new.jsonl", dict(echo, toolUseId="call_added"))
        with contextlib.redirect_stdout(io.StringIO()):
            current = prove(self.home, stats)
            self.assertEqual(set(current), set(CLIS))
            self.assertEqual(current["claude"]["shell_records"], 2)
            self.assertEqual(current["claude"][UNMATCHED], 0)
            log.write_bytes(encode(echo) + b"\n")
            self.assertNotIn("claude", prove(self.home, stats))
            log.unlink()
            self.assertNotIn("claude", prove(self.home, stats))

    def test_brain_window_keeps_complete_calls_and_counts_each_cut_once(self):
        def planner(uid):
            return encode({"type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE",
                           "tool_calls": [{"name": "run_command", "id": uid,
                                           "args": {"CommandLine": CMD, "Cwd": CWD}}]})
        def window(name, data):
            self.write(f".gemini/antigravity-cli/brain/a/{name}.jsonl").write_bytes(data)
        multibyte = "\u3042".encode()
        window("both", multibyte[1:] + b'"}\n' + planner("call_one") +
               b'\n{"CommandLine":"' + multibyte[:2])
        window("newline", b'cut"}\n' + planner("call_two") + b'\n{"tool_calls":\n')
        window("single", b'fragment')
        window("intact", planner("call_three"))
        calls, stats = extract(self.home)
        self.assertEqual({row[1] for row in calls}, {"call_one", "call_two", "call_three"})
        agy = stats["agy"]
        self.assertEqual((agy[CUT_EDGE], agy[ALL_CUT], agy[UNOBSERVED_CANDIDATE]), (4, 1, 5))
        self.assertEqual((agy["found"], agy["replayed"], sum(agy["excluded"].values())), (3, 3, 0))
        self.assertEqual(agy[UNMATCHED], 0)
        for name, suffix in (("both", multibyte[2:] + b'"}\n'), ("single", b' appended\n'), ("intact", b'\n{}\n')):
            with (self.home / f".gemini/antigravity-cli/brain/a/{name}.jsonl").open("ab") as stream:
                stream.write(suffix)
        with contextlib.redirect_stdout(io.StringIO()):
            result = prove(self.home, stats)["agy"]
        self.assertEqual((result[CUT_EDGE], result[ALL_CUT], result[UNOBSERVED_CANDIDATE]), (4, 1, 5))

    def test_single_line_both_ends_cut_only_in_brain(self):
        self.write(".claude/projects/ok.jsonl", claude())
        base = ".gemini/antigravity/brain"
        for i, data in enumerate((b'fragment\n', b'\x81\x82piece\xe3\x81')):
            self.write(f"{base}/{i}.jsonl").write_bytes(data)
        calls, stats = extract(self.home)
        self.assertEqual(calls, [CALL])
        agy = stats["agy"]
        self.assertEqual((agy[CUT_EDGE], agy[ALL_CUT], agy[UNOBSERVED_CANDIDATE]), (0, 2, 2))

    def test_single_row_brain_with_one_cut_including_run_four(self):
        self.write(".claude/projects/ok.jsonl", claude())
        # Run 4 had one row, 100–999 bytes, no NUL, missing opener and intact closing brace.
        tail = b"x" * 180 + b'"}'
        for index, row in enumerate((tail, tail + b"\n", b'{"incomplete"', b'{"x":"partial\n',
                                     b'{"x":"\xe3\x81', b'{"x":')):
            self.write(f".gemini/antigravity-cli/brain/a/{index}.jsonl").write_bytes(row)
        calls, stats = extract(self.home)
        self.assertEqual(calls, [CALL])
        agy = stats["agy"]
        self.assertEqual((agy[CUT_EDGE], agy[ALL_CUT], agy[UNOBSERVED_CANDIDATE]), (0, 6, 6))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(prove(self.home, stats)["agy"][ALL_CUT], 6)

    def test_brain_bom_has_no_effect_on_json_or_clip_shape(self):
        path = Path(".gemini/antigravity-cli/brain/window.jsonl")
        for prefix in (b"", b"\xef\xbb\xbf"):
            for row in (b'{"x":1,,}', b'{"x":bad', b'[1,}'):
                with self.assertRaisesRegex(Invalid, "kind=brain .*position=single$"):
                    session_logs.decode_row(prefix + row, "agy", path, True, True)
            self.assertEqual(session_logs.decode_row(prefix + b"{}", "agy", path, True, True), {})
            self.assertIs(session_logs.decode_row(prefix + b'{"x":', "agy", path, False, True),
                          session_logs.LAST_CUT)

    def test_brain_bom_after_file_start(self):
        path = Path(".gemini/antigravity-cli/brain/window.jsonl")
        bom = b"\xef\xbb\xbf"
        for raw, expected in ((bom + b'{"x":"ab"}', "ab"), (b'{"x":"a' + bom + b'b"}', "a\ufeffb")):
            row = session_logs.decode_row(raw, "agy", path, first=False, last=False)
            self.assertEqual(row, {"x": expected})
        with self.assertRaisesRegex(Invalid, "kind=brain site=decode position=mid$"):
            session_logs.decode_row(b'{"x":' + bom + b'1}', "agy", path, first=False, last=False)

    def test_brain_bom_first_row_and_single_prefix(self):
        self.write(".claude/projects/ok.jsonl", claude())
        log = self.write(".gemini/antigravity-cli/brain/window.jsonl")
        bom = b"\xef\xbb\xbf"
        for rest in (b"", b"{}\n"):
            for corrupt in (b'{"x":1,,}', bom + b'{"x":1,,}', b'tail"}', b'\x00{"x":1,,}'):
                log.write_bytes(bom + corrupt + b"\n" + rest)
                with self.assertRaisesRegex(Invalid, "^malformed-log cli=agy kind=brain "):
                    extract(self.home)
        for data in (b'\xef\xbb\xbf{"x":', b'\x00{"x":1,,}'):
            log.write_bytes(data)
            _, stats = extract(self.home)
            self.assertEqual([stats["agy"][k] for k in (ALL_CUT, UNOBSERVED_CANDIDATE, CUT_EDGE)], [1, 1, 0])

    def test_wholly_corrupt_files_and_interior_utf8_are_fatal(self):
        self.write(".claude/projects/ok.jsonl", claude())
        brain = ".gemini/antigravity-cli/brain/window.jsonl"
        for data in (b'{"x":1,,}', b' [1,\n', b'[1,}', b'{"x":"missing}', b'{"x":bad', b'fragment\n{"cut"',
                     b'{}\n{"a":1,,"b":2}\n', b'{}\n{"a":1,,\xe3\x81', b'{}\n{"a":bad',
                     b'tail"}\n{"cut"', b'tail"}\n\n{"cut"', b'tail"}\n\n',
                     b'\n{"cut"', b'no terminator\n{}\n', b'{}\n[broken',
                     b'broken\x80inside', b'broken\x80inside}\n{}\n', b'{}\n{"x":"\xe3\x81x',
                     b'tail"}\n{"x":"\x80"}\n{"cut"', b'\xfftail}\n{}', b'{}\n{"x":"\xff'):
            with self.subTest(case=data):
                log = self.write(brain)
                log.write_bytes(data)
                with self.assertRaisesRegex(Invalid, "^malformed-log cli=agy "):
                    extract(self.home)
                log.unlink()

    def test_malformed_log_diagnostics_are_fixed_labels_only(self):
        brain = ".gemini/antigravity-cli/brain/private-name.jsonl"
        for site, position, data in (
                ("decode", "mid", b'{}\nprivate\n{}'),
                ("strict-json", "single", b'{"x":1,"x":2}'),
                ("edge-utf8", "first", b'bad\x80utf}\n{}'),
                ("single-shape", "single", b'{"x":}'),
                ("edge-shape", "first", b'private\n{}'),
                ("last-syntax", "last", b'{}\n{"x":1,,}'),
                ("last-syntax", "single", b'{"x":1,,'),
                ("last-complete", "last", b'{}\n{}\xe3'),
                ("no-intact-row", "first", b'tail}\n\n'),
                ("no-intact-row", "last", b'tail}\n{"x":')):
            with self.subTest(site=site, position=position):
                log = self.write(brain)
                log.write_bytes(data)
                expected = f"malformed-log cli=agy kind=brain site={site} position={position}"
                with self.assertRaises(Invalid) as error:
                    extract(self.home)
                self.assertEqual(str(error.exception), expected)
                with self.assertRaises(Invalid) as error:
                    observe_file(session_logs.CandidateProof(), "agy", Path(brain), log, sha(data), len(data))
                self.assertEqual(str(error.exception), expected)
                log.unlink()
        log = self.write(".claude/projects/changed.jsonl")
        log.write_bytes(b"bad")
        self.assertFalse(observe_file(session_logs.CandidateProof(), "claude", Path("x"), log, sha(b"{}\n"), 3))

    def test_only_brain_window_edges_tolerate_corrupt_json(self):
        self.write(".claude/projects/ok.jsonl", claude())
        brain = ".gemini/antigravity-cli/brain/a/window.jsonl"
        for path, data in [(brain, b'{}\ncut\n{}\n'), (brain, b'{}\n\x81\n{}\n'),
                           (brain, b' {"broken"\n{}\n'), (brain, b'[\n{}\n'),
                           (brain, b'{}\n{"a":1,"a":2}\n'),
                           (".gemini/antigravity-cli/transcripts/brain/x.jsonl", b'cut\n{}\n'),
                           (".agy/sessions/brain/x.jsonl", b'{}\ncut'),
                           (".claude/projects/brain/b.jsonl", b'cut\n{}\n'),
                           (".claude/projects/brain/b.jsonl", b'fragment'),
                           (".claude/projects/brain/b.jsonl", b'cut"}\n'),
                           (".gemini/antigravity-cli/transcripts/b.jsonl", b'{"x":'),
                           (".gemini/antigravity-cli/transcripts/b.jsonl", b'fragment'),
                           (".codex/sessions/rollout-x.jsonl", b'{}\n{'),
                           (".kimi-code/sessions/x/wire.jsonl", b'cut\n{}\n'),
                           (".grok/sessions/x/chat_history.jsonl", b'{}\n\x81')]:
            with self.subTest(path=path):
                log = self.write(path)
                log.write_bytes(data)
                with contextlib.redirect_stdout(io.StringIO()) as progress, self.assertRaisesRegex(
                        Invalid, r"^malformed-log cli=(claude|codex|kimi|grok|agy) kind=(brain|plain) "
                                 r"site=[a-z0-9-]+ position=(first|mid|last|single)$") as issue:
                    extract(self.home, progress=True)
                self.assertIn("kind=brain " if path == brain else "kind=plain ", str(issue.exception))
                self.assertEqual(progress.getvalue(), "snapshot files 2 vanished-before-snapshot 0\n")
                log.unlink()

    def test_unknown_shape_id_deduplication_across_files_and_orders(self):
        def echo(*ids):
            return {"type": "other", "tool_calls": [
                {"id": uid, "name": "run_command"} for uid in ids]}
        def planner(uid):
            return {"type": "PLANNER_RESPONSE", "source": "MODEL", "tool_calls": [
                {"id": uid, "name": "run_command", "args": {"CommandLine": CMD, "Cwd": CWD}}]}
        self.write(f".agy/sessions/a/{SID}.jsonl", echo("call_1", "call_unknown", "bad id"), planner("call_2"))
        self.write(f".agy/sessions/b/{SID}.jsonl", planner("call_1"), echo("call_2", "call_unknown"),
                   planner("bad id"), echo(None, None))
        calls, stats = extract(self.home)
        self.assertEqual({call[1] for call in calls}, {"call_1", "call_2"})
        st = stats["agy"]
        self.assertEqual((st["found"], st["replayed"], st["excluded"][UNKNOWN_SHAPE]), (6, 2, 3))
        self.assertEqual(st["excluded"]["unparseable"], 1)
        self.assertEqual((st["excluded"]["duplicate"], st[UNRECOGNIZED]), (0, 0))

    def test_file_uri_and_relative_workdir_do_not_accumulate(self):
        rows = [{"type": "session_meta", "payload": {"id": SID, "cwd": "/base"}}]
        for i, cwd in enumerate(("file:///a%20b/c", "file://localhost/a%20b/c", "sub", "sub", "")):
            rows.append({"type": "event_msg", "payload": {"type": "item_completed", "item": {
                "type": "CommandExecution", "id": f"call_{i}", "command": ["sh", "-c", CMD], "cwd": cwd}}})
        self.write(".codex/sessions/day/rollout-uri.jsonl", *rows)
        calls, _ = extract(self.home)
        self.assertEqual([c[3] for c in calls], ["/a b/c", "/a b/c", "/base/sub", "/base/sub", "/base"])

    def test_linux_failure_removes_external_scratch(self):
        with mock.patch("sys.platform", "linux"), self.assertRaises(InterruptedError):
            with replay_scratch() as tmp:
                self.assertEqual(tmp.parent, Path("/tmp").resolve())
                self.assertEqual(tmp.stat().st_mode & 0o777, 0o700)
                (tmp / "frozen").mkdir()
                raise InterruptedError
        self.assertFalse(tmp.exists())

    def test_directory_vanishes_between_listing_and_open(self):
        self.write(".claude/projects/a/one.jsonl", claude())
        lost = self.write(".claude/projects/gone/two.jsonl", claude(UID + "b"))
        original = os.open

        def remove_then_open(name, flags, *args, **kwargs):
            if name == "gone" and flags & os.O_DIRECTORY:
                lost.unlink()
                lost.parent.rmdir()
            return original(name, flags, *args, **kwargs)

        with mock.patch("session_logs.os.open", side_effect=remove_then_open):
            calls, stats = extract(self.home)
        self.assertFalse(lost.parent.exists())
        self.assertEqual(calls, [CALL])
        self.assertEqual(stats["claude"]["vanished-before-snapshot"], 1)
        self.assertEqual(stats["claude"]["found"], 1)

    def test_snapshot_is_private_verified_and_removed_even_on_drift(self):
        original = session_logs.snapshot
        roots = []

        def intervene(home, folder):
            files, lost = original(home, folder)
            roots.append(folder)
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
            [(path, dest, length, digest)] = files["claude"]
            self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
            self.assertEqual(dest.name, sha(os.fsencode(path)))
            self.assertEqual(digest, sha(src.read_bytes()))
            self.assertEqual((folder / "SHA256SUMS").read_text(), f"{digest}  {dest.name}\n")
            src.unlink()
            if tamper:
                dest.write_bytes(b" " * length)
            return files, lost

        for tamper in (False, True):
            src = self.write(".claude/projects/private-name.jsonl", claude())
            with mock.patch("session_logs.snapshot", side_effect=intervene):
                if tamper:
                    with self.assertRaisesRegex(Invalid, "snapshot-drift"):
                        extract(self.home)
                else:
                    calls, stats = extract(self.home)
                    self.assertEqual(calls, [CALL])
                    self.assertNotIn(b"private-name", encode(stats))
            self.assertFalse(roots[-1].exists())

    def test_file_truncated_mid_copy_discards_even_valid_prefix(self):
        self.write(".claude/projects/a.jsonl", claude())
        lost = self.write(".claude/projects/b.jsonl", claude(UID + "b"), claude(UID + "c"))
        prefix = lost.read_bytes().index(b"\n") + 1
        inode, read = lost.stat().st_ino, os.read

        def shrink(fd, length):
            if os.fstat(fd).st_ino == inode and not os.lseek(fd, 0, os.SEEK_CUR):
                data = read(fd, prefix)
                with lost.open("r+b") as f:
                    f.truncate(prefix)
                return data
            return read(fd, length)

        with mock.patch("session_logs.os.read", side_effect=shrink):
            calls, stats = extract(self.home)
        self.assertEqual(lost.stat().st_size, prefix)
        self.assertEqual(calls, [CALL])
        self.assertEqual(stats["claude"]["vanished-before-snapshot"], 1)
        self.assertEqual(stats["claude"]["files"], 1)

    def test_append_or_replacement_after_read_is_not_a_snapshot(self):
        self.write(".claude/projects/keep.jsonl", claude())
        read = os.read
        for replace in (False, True):
            path = self.write(".claude/projects/live.jsonl", claude(UID + "b"))
            inode = path.stat().st_ino

            def change(fd, length):
                data = read(fd, length)
                if os.fstat(fd).st_ino == inode:
                    if replace:
                        path.unlink()
                    with path.open("ab") as out:
                        out.write(data)
                return data

            with mock.patch("session_logs.os.read", side_effect=change):
                calls, stats = extract(self.home)
            self.assertEqual(calls, [CALL])
            self.assertEqual(stats["claude"]["vanished-before-snapshot"], 1)

    def test_linux_refuses_live_dispatch_target(self):
        (self.home / ".git").touch()
        with (mock.patch("sys.platform", "linux"), mock.patch("replay.REPO", self.home.resolve()),
              mock.patch("replay.git", return_value="HEAD"),
              mock.patch("replay.shutil.which", return_value=str(self.home / "plugins/harness-hook"))):
            with self.assertRaisesRegex(Invalid, "live-checkout"):
                check_checkout()

    def test_stale_image_label_fails_before_any_replay(self):
        stale = ("sha256:" + "0" * 64 + " amd64 obsolete").encode()
        with mock.patch.object(Path, "is_socket", return_value=True), mock.patch.object(
                Sandbox, "call", return_value=stale) as run:
            with self.assertRaisesRegex(Invalid, "stale-image"):
                Sandbox(self.home, self.home, "a" * 40, self.home)
            self.assertEqual(run.call_count, 1)

    def test_subprocess_diagnostics_never_emit_argv_or_streams(self):
        error = subprocess.CalledProcessError(134, ["private", CMD], output=CMD, stderr=CMD)
        box = Sandbox.__new__(Sandbox)
        box.docker, box.env = ["docker"], {}
        for run, step, program in [
                (lambda: sandbox.git("frozen-clone", "clone", CMD), "frozen-clone", "git"),
                (lambda: box.call("codex-static", "run", CMD, data=CMD.encode()), "codex-static", "docker")]:
            with (contextlib.redirect_stderr(io.StringIO()) as log, mock.patch("sandbox.subprocess.run",
                  side_effect=error), self.assertRaisesRegex(Invalid, "^subprocess-failed$")):
                run()
            self.assertEqual(log.getvalue(), f"step={step} argv[0]={program} rc=134\n")
        box.base, box.mounts, box.priority = [], [], []
        box.frozen, box.image, box.owner = self.home, CMD, ""
        with (contextlib.redirect_stderr(io.StringIO()) as log, mock.patch("sandbox.subprocess.Popen") as popen):
            popen.return_value.returncode = 125
            with box.worker():
                pass
        self.assertEqual(log.getvalue(), "step=replay-worker argv[0]=docker rc=125\n")

    def test_7a_failure_names_the_check_by_a_fixed_code(self):
        """#753: the failing stage, guard test or summarize require, by code name only."""
        code = sandbox.check_code
        self.assertEqual(code(b"cases=12\nstage7-step gen_inputs\n"), "gen_inputs")
        self.assertEqual(code(b"test failed x\nstage7-step capture_tests:test_credential_guard.sh\n"
                              b"stage7-step capture_tests\n"), "capture_tests:test_credential_guard.sh")
        self.assertEqual(code(b"test-plan\nstage7-step summarize:test-plan\nstage7-step summarize\n"),
                         "summarize:test-plan")
        # Anything not on the allowlist is never echoed.
        for raw in (b"", b"isolation\n", b"stage7-step " + CMD.encode() + b"\n", b"stage7-step bogus\n",
                    b"stage7-step capture_tests:test_other.py\n", b"stage7-step summarize:Has Space\n",
                    b"stage7-step summarize:" + b"a" * 41 + b"\n", b"stage7-step go_test:x\n"):
            self.assertEqual(code(raw), "unknown", raw)
        # A detail of an earlier stage does not override the stage that failed.
        self.assertEqual(code(b"stage7-step capture_tests:test_agy_hooks.py\nstage7-step go_test\n"), "go_test")
        error = subprocess.CalledProcessError(1, ["docker", CMD], output=CMD.encode(),
                                              stderr=CMD.encode() + b"\nstage7-step run_diff\n")
        with (contextlib.redirect_stderr(io.StringIO()) as log, mock.patch("sandbox.subprocess.run",
              side_effect=error), self.assertRaisesRegex(Invalid, "^subprocess-failed$")):
            sandbox.checked("7a-corpus", ["docker", CMD], codes=True)
        self.assertEqual(log.getvalue(), "step=7a-corpus argv[0]=docker rc=1\nstep=7a-corpus check=run_diff\n")

    def test_7a_code_names_match_the_scripts(self):
        here = Path(__file__).parent
        steps = re.findall(r"^\s*step=([a-z_]+)$", (here / "in_container.sh").read_text(), re.M)
        self.assertEqual(set(steps), set(sandbox.STEPS))
        tests = re.search(r'^TESTS="([^"]*)"', (here / "capture_tests.sh").read_text(), re.M).group(1).split()
        self.assertEqual(tuple(tests), sandbox.GUARD_TESTS)
        self.assertIn("stage7-step capture_tests:%s", (here / "capture_tests.sh").read_text())
        self.assertIn('print(f"stage7-step summarize:{str(exc).split(\' \', 1)[0]}"', (here / "summarize.py").read_text())
        # A require code that carries a case id still reaches the host by its code name.
        self.assertEqual(sandbox.check_code(b"stage7-step summarize:pin-drift\n"), "summarize:pin-drift")

    def test_7a_race_pin_takes_exactly_its_two_refusals(self):
        """#753: #0059's shell answer is either refusal of the race (total timeout or the named
        step's failure), each by full hash and rc 2; anything else, and any unlisted case, is unchanged."""
        from summarize import TIMEOUT_ERR, pinform, race_answer
        races = parse(Path(__file__).with_name("allowed_races.json").read_bytes())
        pins = parse(Path(__file__).with_name("allowed_differences.json").read_bytes())
        cid = "capture/test_guard_scanner_failclosed.py#0059"
        self.assertEqual(set(races), {cid})
        step = (2, b"", b"bash command guard symlink target scan failed; refusing tool execution\n")
        timeout = (2, b"", TIMEOUT_ERR)
        self.assertEqual(pinform(timeout), pins[cid]["old"])  # the canonical answer is the pinned one
        for observed, which in ((timeout, "timeout"), (step, "step")):
            self.assertEqual(race_answer(cid, observed, races), (timeout, which))
        third = (2, b"", b"bash command guard body-file path scan failed; refusing tool execution\n")
        for bad in (third, (0, b"", TIMEOUT_ERR), (0, b"", step[2]), (2, b"x", TIMEOUT_ERR)):
            with self.assertRaisesRegex(Invalid, "^race-drift " + re.escape(cid) + "$"):
                race_answer(cid, bad, races)
        # Not listed: either answer comes back as observed, for its own single pin to judge.
        other = "capture/test_guard_scanner_failclosed.py#0058"
        for observed in (timeout, step):
            self.assertEqual(race_answer(other, observed, races), (observed, None))
        # A list entry whose hashes do not match its own two answers is refused.
        broken = {cid: dict(races[cid], step=pinform(third))}
        with self.assertRaisesRegex(Invalid, "^race-pin$"):
            race_answer(cid, timeout, broken)

    def test_7a_script_failure_prints_its_stage(self):
        # Containers leave STAGE7_ROOT unset; outside one, the first stage fails at once.
        root = Path(tempfile.mkdtemp(dir=self.home))
        out = subprocess.run(["bash", str(Path(__file__).with_name("in_container.sh")), "{}"], capture_output=True,
                             text=True, timeout=60, cwd=root, stdin=subprocess.DEVNULL,
                             env={"PATH": "/usr/bin:/bin", "HOME": str(root), "STAGE7_ROOT": str(root / "none"),
                                  "LANG": "C"})
        self.assertNotEqual(out.returncode, 0)
        self.assertEqual(out.stderr.splitlines()[-1], "stage7-step isolation")
        self.assertEqual(sandbox.check_code(out.stderr.encode()), "isolation")

    def test_7a_runs_at_normal_priority_and_workers_stay_low(self):
        box = Sandbox.__new__(Sandbox)
        box.priority = ["nice", "-n", "19", "ionice", "-c3"]
        box.base, box.mounts, box.frozen, box.build, box.image, box.baseline = [], [], self.home, self.home, "img", {}
        box.check_build = lambda: None
        box.check_corpus = lambda result: result

        @contextlib.contextmanager
        def fixture(_):
            yield []
        box.fixture, box.tmpfs = fixture, lambda *a, **k: []
        with mock.patch.object(Sandbox, "call", return_value=b"{}") as call:
            box.corpus(self.home / "fixture")
        argv = call.call_args.args
        self.assertEqual(argv[0], "7a-corpus")
        self.assertTrue(call.call_args.kwargs["codes"])
        self.assertNotIn("nice", argv)
        self.assertNotIn("ionice", argv)
        self.assertEqual(argv[argv.index("img") + 1:argv.index("img") + 3], ("bash", "/runner/harness/in_container.sh"))
        source = Path(sandbox.__file__).read_text()
        self.assertEqual(source.count("*self.priority"), 2)  # the parser and the replay worker

    def test_parser_rejects_missing_duplicate_foreign_ids_and_bad_probe(self):
        cells = {"1:call_a": ("a", True, True), "1:call_b": ("b", True, False)}
        checks = [["a\nb", "/dir"], [r"a\nb", ""], None, None, None]
        a, b = ["1:call_a", ["a", ""]], ["1:call_b", None]
        for replies in ([a], [a, a], [a, b, b], [a, ["2:call_b", None]]):
            with self.assertRaises(Invalid):
                codex_blocks.parse_batches(cells, [], lambda _: encode([checks, replies, []]))
        joined = codex_blocks.parse_batches(cells, [], lambda _: encode([checks, [b, a], []]))
        self.assertEqual(joined, {"1:call_a": ["a", ""], "1:call_b": None})
        with mock.patch.object(codex_blocks, "BATCH_ITEMS", 1):
            bad = mock.Mock(side_effect=[encode([checks, [a], []]), encode([[], [b], []])])
            with self.assertRaisesRegex(Invalid, "static-controls"):
                codex_blocks.parse_batches(cells, [], bad)

    def test_parser_cap_includes_ascii_escapes(self):
        cell = "\u3042" * 700_000
        self.assertLess(len(cell.encode()), codex_blocks.BATCH_BYTES)
        self.assertGreater(len(encode(cell)), codex_blocks.BATCH_BYTES)
        self.assertEqual(codex_blocks.parse_batches({"id": (cell, True, True)}, [], self.fail),
                         {"id": OVERSIZE})

    def report_fixture(self, stats):
        spec = expectation(0, CALL, *request(CALL))
        row = compare(*spec, OK, OK, [], FILES, {}, False)[0]
        per_cli = {c: counters() for c in CLIS}
        per_cli["claude"].update(["calls", "allow"])
        rules = dict.fromkeys((f"Rule{i}" for i in range(70)), 0)
        real = dict(per_cli=per_cli, old_per_cli=per_cli, codex_blocked=counters(), rules=rules,
                    classes={c: ({"equal": 1} if c == "claude" else {}) for c in CLIS},
                    denominators=stats, unexplained=[], tmp_deleted=True, bindings_sha256=sha(b""),
                    files={c: dict.fromkeys((*FILES, "fs-dependent"), 0) for c in CLIS},
                    controls=dict(planted=dict.fromkeys(("stdout", "stderr", "exit"), list(spec[0])),
                                  dropped="rejected", duplicated="rejected"))
        table = {c: counters() for c in (*CLIS, "raw")}
        table["raw"].update(calls=3705, allow=3705, mismatches=335)
        pinned = parse(Path(__file__).with_name("allowed_differences.json").read_bytes())
        gate = dict(per_cli=table, old_per_cli=table, rules=rules, comparison_excluded=0,
                    baseline=dict(dev="a" * 40, head="b" * 40, fixture_blob=FIXTURE_BLOB,
                                  source_comparison={k: dict(frozen_sha256=sha(b"a"), head_sha256=sha(b"a"),
                                                             equal=True) for k in sandbox.SOURCE_FILES},
                                  fixture_sha256=FIXTURE_SHA256, dockerfile_sha256=image_tag()[1],
                                  image="sha256:" + sha(b""), binary_sha256=sha(b""), arch="arm64"),
                    totals=dict(standins=303, comparisons=3705, byte_equal=3370, block_to_allow=240),
                    pins=Counter(p["reason"] for p in pinned.values()), ere_candidates=3402,
                    ere_included=3401, ere_excluded=1, ere_lines=3401,
                    ere_by_reason={"no-command": {"ids": ["gate/1"], "count": 1}},
                    parsers={"shell": "jq-1.7", "ere": "jq-1.7", "harness-check": "Go"})
        return row, real, gate

    def test_claude_candidate_ceilings_count_ids_independently(self):
        for over in (None, REJECTED_TOOL_NAME, DATAFLOW_ONLY):
            with self.subTest(over=over):
                rows = [claude()]
                for i in range(10 + (over == REJECTED_TOOL_NAME)):
                    uid = f"toolu_error{i}"
                    rows.extend((claude_off_case(uid), claude_result(uid)))
                for i in range(10 + (over == DATAFLOW_ONLY)):
                    uid = f"toolu_flow{i}"
                    rows.append(claude_flow(uid, uid))
                self.write(".claude/projects/a.jsonl", *rows)
                calls, stats = extract(self.home)
                self.assertEqual(calls, [CALL])
                self.assertEqual(stats["claude"][UNMATCHED], 0)
                row, real, gate = self.report_fixture(stats)
                out = self.home / (over or "limits")
                out.mkdir()
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertIs(save(out, [row], real, gate, "2026-01-01T00:00:00Z"), over is None)
                summary = parse((out / "summary.json").read_bytes())
                info = summary["replay"]["denominators"]["claude"]
                table = (out / "coverage.md").read_text()
                for name in CLAUDE_CLASSES:
                    self.assertEqual((info[name], info[name + "-ceiling"]), (10 + (over == name), 10))
                    self.assertIn(f"| {name} | {name}-ceiling | {name}-records |", table)
                self.assertEqual(info["dataflow-only-records"], 2 * info[DATAFLOW_ONLY])
                argv = ["prove_candidates.py", str(out), "--log-root", str(self.home), "--sha256", verify(out)]
                with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(prove_candidates.main(), int(over is not None))
                info["found"] += 1
                with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(Invalid, "^proof-drift$"):
                    prove(self.home, summary["replay"]["denominators"])
                info["found"] -= 1
                summary["pass"] = over is not None
                with self.assertRaisesRegex(Invalid, "^result$"):
                    reconcile(summary, (out / "records.jsonl").read_bytes())

    def test_claude_candidate_ceiling_uses_found_and_rounds_down(self):
        proof = session_logs.CandidateProof()
        for i in range(11):
            proof.observe("claude", claude_flow(f"toolu_flow{i}"))
            proof.observe("claude", claude_off_case(f"toolu_error{i}"))
            proof.observe("claude", claude_result(f"toolu_error{i}"))
        for found, limit in ((109999, 10), (110000, 11), (134524, 13)):
            st = proof.counts(found)
            self.assertEqual([st[k + "-ceiling"] for k in CLAUDE_CLASSES], [limit, limit])
            self.assertEqual(session_logs.candidates_pass(st), limit >= 11)

    def test_verify_report_rederives_records_and_tables(self):
        self.write(".gemini/antigravity-cli/brain/single.jsonl").write_bytes(b'tail"}')
        self.write(".kimi/sessions/a/wire.jsonl", {"name": "Bash"})
        self.write(".claude/projects/a.jsonl", claude(),
                   {"attachment": {"hookEvent": "PostToolUse", "toolUseID": "call_unobserved"}})
        _, stats = extract(self.home)
        self.assertEqual(stats["claude"][UNOBSERVED], 1)
        row, real, gate = self.report_fixture(stats)
        out = self.home / "report"
        out.mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(save(out, [row], real, gate, "2026-01-01T00:00:00Z"))
        anchor = verify(out)
        original = {p.name: p.read_bytes() for p in out.iterdir()}
        self.assertIn(b"| replayed | unrecognized-candidate |", original["coverage.md"])
        self.assertIn(UNMATCHED.encode(), original["coverage.md"])
        self.assertIn(UNOBSERVED.encode(), original["coverage.md"])
        self.assertIn(b"one or both ends", original["coverage.md"])
        self.assertIn(b"leading junk such as a NUL byte", original["coverage.md"])
        for key in (DEFINITION, OTHER, ALL_CUT, SYMLINK_SKIPPED, "Codex shell-ID proof is vacuous (0 records)"):
            self.assertIn(key.encode(), original["coverage.md"])
        self.assertIn(b"700,000", original["coverage.md"])
        legacy = parse(original["summary.json"])
        for info in legacy["replay"]["denominators"].values():
            for field in CLASS_FIELDS:
                del info[field]
        reconcile(legacy, original["records.jsonl"])
        self.assertNotIn(DATAFLOW_ONLY, runner.report(legacy["replay"], legacy["corpus"]))
        for fault in ("wrong-cli", "partial", "raised-limit", "records-only", "negative", "bool"):
            with self.subTest(fault=fault):
                summary = parse(original["summary.json"])
                st = summary["replay"]["denominators"]["kimi" if fault == "wrong-cli" else "claude"]
                if fault == "partial":
                    del st[DATAFLOW_ONLY]
                elif fault == "raised-limit":
                    st["dataflow-only-ceiling"] += 1
                elif fault in ("wrong-cli", "records-only"):
                    st["shell_records"] += 1
                    st["dataflow-only-records"] = 1
                    st[DATAFLOW_ONLY] = int(fault == "wrong-cli")
                else:
                    st[REJECTED_TOOL_NAME] = -1 if fault == "negative" else False
                with self.assertRaisesRegex(Invalid, "^candidate-(class|proof)$"):
                    reconcile(summary, original["records.jsonl"])
        self.write(".claude/projects/missed.jsonl", {"name": "Bash", "id": "call_missing"})
        _, missed = extract(self.home)
        failed = self.home / "missed-report"
        failed.mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(save(failed, [row], dict(real, denominators=missed), gate, "2026-01-01T00:00:00Z"))
        verify(failed)
        for fault in ("missing", "alter", "drop", "duplicate", "schema", "match", "summary", "table",
                      "snapshot", "candidate", "source", "unmatched", "hook", "cut", "anchor",
                      ALL_CUT, NO_ID, SYMLINK_SKIPPED, OTHER, "snapshot_bytes", "sum", "bound", "non-agy", "bom"):
            with self.subTest(fault=fault):
                files = original.copy()
                summary = parse(files["summary.json"])
                if fault == "missing":
                    del files["coverage.md"]
                elif fault == "alter":
                    files["records.jsonl"] = files["records.jsonl"].replace(b'"exit":0', b'"exit":2', 1)
                elif fault == "drop":
                    files["records.jsonl"] = b""
                elif fault == "duplicate":
                    files["records.jsonl"] *= 2
                elif fault in ("schema", "match"):
                    bad = dict(row, extra=True) if fault == "schema" else dict(row, match="unexplained")
                    files["records.jsonl"] = encode(bad) + b"\n"
                elif fault == "summary":
                    summary["replay"]["per_cli"]["claude"]["allow"] = 0
                elif fault == "snapshot":
                    summary["replay"]["denominators"]["claude"]["snapshot"].clear()
                elif fault == "snapshot_bytes":
                    summary["replay"]["denominators"]["claude"]["snapshot_bytes"].clear()
                elif fault == OTHER:
                    summary["replay"]["denominators"]["kimi"][OTHER] += 1
                elif fault == "candidate":
                    summary["replay"]["denominators"]["kimi"][UNRECOGNIZED] = -1
                elif fault == "source":
                    summary["corpus"]["baseline"]["source_comparison"]["hooks/lib.sh"]["equal"] = False
                elif fault == "unmatched":
                    summary["replay"]["denominators"]["claude"][UNMATCHED] = 1
                elif fault == "hook":
                    summary["replay"]["denominators"]["claude"][UNOBSERVED] = 0
                elif fault == "cut":
                    summary["replay"]["denominators"]["claude"][CUT_EDGE] = 1
                elif fault == "bom":
                    summary["replay"]["denominators"]["agy"]["bom_marks_start"] = False
                elif fault in ("sum", "bound", "non-agy"):
                    info = summary["replay"]["denominators"]["claude" if fault == "non-agy" else "agy"]
                    info[UNOBSERVED_CANDIDATE] += 1
                    if fault != "sum":
                        info[ALL_CUT] += 1
                elif fault in (ALL_CUT, NO_ID, SYMLINK_SKIPPED):
                    summary["replay"]["denominators"]["agy"][fault] = -1
                elif fault == "table":
                    files["coverage.md"] += b" "
                else:
                    summary["started_utc"] = "2026-01-02T00:00:00Z"
                if fault not in ("missing", "alter"):
                    summary["records_sha256"] = sha(files["records.jsonl"])
                    files["summary.json"] = encode(summary) + b"\n"
                    files["SHA256SUMS"] = checksums(files)
                damaged = self.home / fault
                damaged.mkdir()
                for name, raw in files.items():
                    (damaged / name).write_bytes(raw)
                with self.assertRaises(Invalid):
                    verify(damaged, anchor if fault == "anchor" else None)

    def test_empty_and_truncated_fail(self):
        with self.assertRaises(Invalid):
            extract(self.home)
        self.write(".claude/projects/a.jsonl", claude()).write_bytes(b"{")
        with self.assertRaises(Invalid):
            extract(self.home)


class Shards(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        clis = ["claude", "claude", "codex", "codex", "codex", "codex", "kimi", "grok", "agy", "agy", "agy"]
        self.calls = [(cli, f"call_{i}", *CALL[2:]) for i, cli in enumerate(clis)]
        self.stats = {cli: dict(found=clis.count(cli), replayed=clis.count(cli), excluded=dict.fromkeys(EXCLUSIONS, 0))
                      for cli in CLIS}
        self.stats["codex"].update(blocked_recovered=0, blocked_replay_ids=[], hook_pairs=0, hook_command_equal=0,
                                   blocked_pending={"call_2": (None, None), "call_3": (sha(b"reason"), True),
                                                    "call_5": (None, False)})
        self.workers = []
        self.fault = None
        self.barrier = None

    @contextlib.contextmanager
    def worker(self):
        proc = mock.Mock(index=len(self.workers), seqs=[], probes=[])
        proc.wait.return_value, proc.stdout.read.return_value = 0, b""
        self.workers.append(proc)
        yield proc

    def proof(self, seq):
        call = self.calls[seq]
        spec = expectation(seq, call, *request(call))
        old = (2, b"", b"reason\n") if seq in (3, 4, 5) else OK
        if seq == 6 and self.fault == "timeout":
            old = (2, b"", b"guard run timed out or its watchdog could not start")
        new = OK if seq == 4 else old
        return compare(*spec, old, new, ["Rule"], dict(FILES, Body=seq == 3), {}, False)

    def exchange(self, proc, packet):
        if packet is None:
            return {"completed": len(proc.seqs), "tmp_deleted": not (proc.index == 2 and self.fault == "exit")}
        if isinstance(packet, dict):
            call = packet["controls"]
            if self.barrier and not proc.probes:
                self.barrier.wait(5)
            proc.probes.append(call[1])
            planted = dict.fromkeys(("stdout", "stderr", "exit"), list(expectation(0, call, *request(call))[0]))
            if proc.index == 2 and self.fault == "controls":
                planted.pop("exit")
            return {"rules": ["Rule"], "controls": {"planted": planted, "dropped": "rejected",
                                                     "duplicated": "rejected"}}
        seq, call = packet
        self.assertTrue(proc.probes)
        self.assertEqual(call, self.calls[seq])
        proc.seqs.append(seq)
        if seq == 6 and self.fault == "worker":
            raise Invalid("worker-failed")
        if seq == 6 and self.fault == "worker-timeout":
            raise Invalid("worker-timeout")
        return self.proof(seq)

    def measure(self, p, journal=None):
        self.workers.clear()
        with (mock.patch("replay.exchange", self.exchange), contextlib.redirect_stdout(io.StringIO()) as log,
              contextlib.redirect_stderr(io.StringIO())):
            result = replay(self, self.calls, copy.deepcopy(self.stats), p, journal)
        self.assertIn("replayed 11 / 11", log.getvalue())
        self.assertNotIn("call_", log.getvalue())
        return result

    def test_contiguous_shards_are_byte_identical_across_provisional_blocks(self):
        serial = self.measure(1)
        self.barrier = threading.Barrier(4)
        parallel = self.measure(4)
        self.assertEqual(encode(serial), encode(parallel))
        self.assertEqual([p.seqs for p in self.workers], [[0, 1], [2, 3, 4], [5, 6, 7], [8, 9, 10]])
        self.assertTrue(all(p.probes for p in self.workers))
        self.assertEqual(self.workers[1].probes, ["call_2", "call_3"])
        stats = parallel[1]["denominators"]["codex"]
        self.assertEqual(stats["blocked_replay_ids"], ["call_3", "call_5"])
        self.assertEqual((stats["excluded"]["blocked-unresolved"], stats["hook_pairs"],
                          stats["hook_command_equal"]), (1, 2, 1))
        self.assertNotIn("blocked_pending", stats)
        self.assertEqual(parallel[1]["files"]["codex"]["Body"], 1)

    def test_retained_guard_timeout_matches_dev_bytes(self):
        self.fault = "timeout"
        # SHA-256 of the same synthetic rows and summary from dev 2439252.
        expected = "6a1a414bb8c65f6d5424f361045345d8a7468e67cdd4266b2c13043d115091d6"
        for p in (1, 4):
            rows, result = self.measure(p)
            self.assertEqual(result["per_cli"]["kimi"]["timeout"], 1)
            self.assertEqual(result["old_per_cli"]["kimi"]["timeout"], 1)
            self.assertEqual(result["classes"]["kimi"]["unexplained"], 1)
            self.assertEqual(sha(encode([rows, result])), expected)

    def test_one_failed_shard_invalidates_the_replay(self):
        for self.fault, code in (("controls", "controls"), ("exit", "worker-exit"),
                                 ("worker", "worker-failed"), ("worker-timeout", "worker-timeout")):
            with self.subTest(fault=self.fault), self.assertRaisesRegex(Invalid, "^" + code + "$"):
                self.measure(4)
        with self.assertRaisesRegex(Invalid, "worker-count"):
            self.measure(0)

    def test_interruption_writes_only_partial_counts(self):
        self.addCleanup(os.umask, os.umask(0o077))
        output = self.root / "report"
        argv = ["replay.py", "--dev", "a" * 40, "--build", "build", "--fixture", "fixture",
                "--log-root", str(self.root), "--out", str(output), "--workers", "4", "--lane", HOST_LANE]
        self.baseline = {"dev": "a" * 40}
        self.static_commands = self.fail
        for st in self.stats.values():
            st.update(dict.fromkeys((CUT_EDGE, ALL_CUT, UNMATCHED, *CLASS_FIELDS, UNOBSERVED, DEFINITION, OTHER,
                                     SYMLINK_SKIPPED), 0))

        def interrupt(proc, packet):
            if isinstance(packet, list) and packet[0] == 1:
                raise InterruptedError
            return self.exchange(proc, packet)

        with (mock.patch.object(sys, "argv", argv), mock.patch("replay.check_checkout"),
              mock.patch("replay.check_lane"),
              mock.patch("replay.git", return_value=""), mock.patch("replay.Sandbox", return_value=self),
              mock.patch("replay.frozen_tree", return_value=contextlib.nullcontext(self.root)),
              mock.patch("replay.extract", return_value=(self.calls, self.stats)),
              mock.patch("replay.exchange", interrupt), contextlib.redirect_stdout(io.StringIO()),
              contextlib.redirect_stderr(io.StringIO()), self.assertRaises(InterruptedError)):
            runner.main()
        self.assertEqual([p.name for p in output.iterdir()], ["coverage.partial.md"])
        partial = (output / "coverage.partial.md").read_text()
        self.assertIn("PARTIAL", partial)
        self.assertIn("| claude | 2 | 1 | 0 | 1 |", partial)
        self.assertNotIn("call_", partial)
        self.assertTrue((self.root / "report.scratch/completed.jsonl").is_file())

    def test_checkpoint_refuses_public_directories_links_and_concurrent_reuse(self):
        path = self.root / "scratch"
        with self.assertRaises(InterruptedError), replay_checkpoint.checkpoint(path, False, {}, {}):
            with self.assertRaises(BlockingIOError), replay_checkpoint.checkpoint(path, True, {}, {}):
                self.fail("checkpoint already in use")
            raise InterruptedError
        path.chmod(0o755)
        with self.assertRaisesRegex(Invalid, "unsafe-checkpoint"), replay_checkpoint.checkpoint(path, True, {}, {}):
            self.fail("public checkpoint")
        path.chmod(0o700)
        journal = path / "completed.jsonl"
        journal.rename(self.root / "other")
        journal.symlink_to(self.root / "other")
        with self.assertRaises(OSError), replay_checkpoint.checkpoint(path, True, {}, {}):
            self.fail("symlink accepted")

    def test_private_runner_and_frozen_tree_survive_live_checkout_and_gc(self):
        origin, live = self.root / "origin", self.root / "live"
        private, work = self.root / "repo.git", self.root / "runner"

        def git(root, *args):
            return subprocess.check_output(["git", "-C", root, "-c", "user.name=Test", "-c",
                                            "user.email=test@example.org", "-c", "commit.gpgSign=false",
                                            *args], stderr=subprocess.PIPE, text=True).strip()

        git(self.root, "init", "-b", "fixture", origin)
        git(origin, "commit", "--allow-empty", "-m", "base")
        git(self.root, "clone", "--no-hardlinks", origin, live)
        git(origin, "commit", "--allow-empty", "-m", "only in origin")
        head = git(origin, "rev-parse", "HEAD")
        git(live, "checkout", "--detach")
        git(live, "commit", "--allow-empty", "-m", "only in live")
        dev = git(live, "rev-parse", "HEAD")
        refs = git(live, "show-ref")
        trees = git(live, "worktree", "list", "--porcelain")
        # Exercise the actual runbook copy and missing-object fetch.
        guide = (Path(__file__).resolve().parents[1] / "REPLAY_CHICHIBU.md").read_text()
        prepare = guide[guide.index("upstream=$("):guide.index('test "$(readlink -f plugins/')]
        subprocess.run(["/bin/bash", "-euc", prepare], check=True, capture_output=True, cwd=self.root,
                       env=dict(os.environ, live=str(live), private=str(private), work=str(work), head=head, dev=dev))
        self.assertEqual(git(live, "show-ref"), refs)
        self.assertEqual(git(live, "worktree", "list", "--porcelain"), trees)
        self.assertFalse((live / ".git/FETCH_HEAD").exists())
        self.assertFalse((private / "objects/info/alternates").exists())
        obj = Path("objects", dev[:2], dev[2:])
        self.assertFalse((private / obj).samefile(live / ".git" / obj))
        with (mock.patch("replay.REPO", work), mock.patch("sandbox.REPO", work),
              runner.frozen_tree(self.root, dev) as frozen):
            self.assertEqual(git(frozen, "rev-parse", "--path-format=absolute", "--git-common-dir"), str(private))
            self.assertEqual(git(live, "worktree", "list", "--porcelain"), trees)
            git(live, "checkout", "fixture")
            git(live, "reflog", "expire", "--expire=now", "--all")
            git(live, "gc", "--prune=now")
            with self.assertRaises(subprocess.CalledProcessError):
                git(live, "cat-file", "-e", dev)
            self.assertEqual(git(work, "rev-parse", "HEAD"), head)
            self.assertEqual(git(frozen, "rev-parse", "HEAD"), dev)
            self.assertEqual(encode(self.measure(1)), encode(self.measure(4)))
        self.assertFalse(frozen.exists())
        self.assertEqual(git(live, "show-ref"), refs)

    def test_resume_verifies_snapshot_dev_and_seals_and_skips_only_completed_sequences(self):
        serial = self.measure(1)
        path = self.root / "scratch"
        baseline = {"dev": "a" * 40, "head": "b" * 40}
        stats = {"snapshot": {"file": sha(b"log")}}
        saved = [9, 3, 1, 2, 0, 6]
        with self.assertRaises(InterruptedError), replay_checkpoint.checkpoint(path, False, baseline, stats) as stream:
            for seq in saved:
                replay_checkpoint.append(stream, seq, self.proof(seq))
            raise InterruptedError
        self.assertEqual(path.stat().st_mode & 0o777, 0o700)
        journal = path / "completed.jsonl"
        raw = journal.read_bytes()
        for private in (CMD, SID, "/checkout", "tool_use_id", "call_", "reason"):
            self.assertNotIn(private.encode(), raw)
        for base, snapshot in [(dict(baseline, dev="c" * 40), stats), (baseline, {"snapshot": {}})]:
            with self.assertRaisesRegex(Invalid, "checkpoint-drift"), replay_checkpoint.checkpoint(
                    path, True, base, snapshot):
                self.fail("invalid checkpoint accepted")
        header, first, rest = raw.split(b"\n", 2)
        for broken in (header + b"\n" + first[:-9] + rest, raw + first + b"\n", raw + b"x" * 65537,
                       raw.replace(self.proof(9)[2].encode(), b"0" * 64)):
            journal.write_bytes(broken)
            with self.assertRaises((Invalid, ValueError)), replay_checkpoint.checkpoint(path, True, baseline, stats) as stream:
                self.measure(4, stream)
        for torn in (raw[:-1], raw[:-42]):
            journal.write_bytes(torn)
            with self.assertRaises(InterruptedError), replay_checkpoint.checkpoint(path, True, baseline, stats) as stream:
                self.assertEqual(encode(self.measure(4, stream)), encode(serial))
                self.assertEqual([n for p in self.workers for n in p.seqs], [4, 5, 6, 7, 8, 10])
                raise InterruptedError
        with replay_checkpoint.checkpoint(path, True, baseline, stats) as stream:
            self.assertEqual(encode(self.measure(4, stream)), encode(serial))
            self.assertFalse(any(p.seqs for p in self.workers))
        self.assertFalse(path.exists())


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

    def test_nul_warning_before_an_equal_refusal_is_the_only_new_shape(self):
        """bash-nul-warning on refusals: NUL input, exit 2 both, same stdout and decision, and old
        stderr == bash's pinned NUL warning line + new stderr, byte for byte. Allow is unchanged."""
        warning = (b"/repo/plugins/harness-core/hooks/bash_command_guard.sh: line 145: "
                   b"warning: command substitution: ignored null byte in input\n")
        pinned = parse(Path(__file__).with_name("allowed_differences.json").read_bytes())
        pins = {(v["old"][2], v["new"][2]): v["reason"] for v in pinned.values()
                if v["reason"] in ("cd-error-text", "bash-nul-warning")}
        self.assertEqual(pins[(sha(warning), sha(b""))], "bash-nul-warning")  # the allow pin's whole old stderr
        call = ("codex", *CALL[1:])
        spec = expectation(0, call, *request(call))
        refusal = b"bash command guard command parsing failed; refusing tool execution\n"

        def match(old, new, nul=True):
            proof = compare(*spec, old, new, [], FILES, pins, nul)
            validate(spec, proof, [])
            return proof[0]["match"]

        self.assertEqual(match((2, b"", warning + refusal), (2, b"", refusal)), "bash-nul-warning")
        other = warning.replace(b"line 145", b"line 146")
        for old, new, nul in [
                ((2, b"", other + refusal), (2, b"", refusal), True),          # a different warning
                ((2, b"", refusal + warning), (2, b"", refusal), True),        # warning after the refusal
                ((2, b"", warning + warning + refusal), (2, b"", refusal), True),  # two warnings
                ((2, b"", warning + refusal), (2, b"", refusal.replace(b"parsing", b"reading")), True),
                ((2, b"", warning + refusal), (0, b"", refusal), True),         # exit 0 on one side
                ((0, b"", warning + refusal), (2, b"", refusal), True),
                ((2, b"", warning + refusal), (2, b"", refusal), False)]:      # no NUL in the input
            with self.subTest(old=old, new=new, nul=nul):
                self.assertEqual(match(old, new, nul), "unexplained")
        # The allow case is unchanged: only with NUL in the input.
        self.assertEqual(match((0, b"", warning), OK), "bash-nul-warning")
        self.assertEqual(match((0, b"", warning), OK, False), "unexplained")

    def test_proof_rerun_takes_exactly_two_recorded_unexplained_calls(self):
        """#753: the proof mode reruns exactly RERUN_COUNT named, recorded, unexplained calls; both
        answers must hash to the record's, only the match may change."""
        warning = (b"/repo/plugins/harness-core/hooks/bash_command_guard.sh: line 145: "
                   b"warning: command substitution: ignored null byte in input\n")
        refusal = b"bash command guard command parsing failed; refusing tool execution\n"
        pins = {(sha(warning), sha(b"")): "bash-nul-warning"}
        ids = ["call_" + c * 24 for c in "ab"]
        calls = [("codex", "call_" + "e" * 24, SID, "/checkout", "ls", "")]
        calls += [("codex", uid, SID, "/checkout", "a\0b", "") for uid in ids]
        specs = [expectation(seq, call, *request(call)) for seq, call in enumerate(calls)]
        answers = [(OK, OK)] + [((2, b"", warning + refusal), (2, b"", refusal))] * 2
        saved = [compare(*spec, old, new, [], FILES, {}, "\0" in call[4])[0]
                 for spec, call, (old, new) in zip(specs, calls, answers)]
        self.assertEqual([r["match"] for r in saved], ["equal", "unexplained", "unexplained"])
        # Count, unknown or equal ids are refused before any guard runs.
        for bad in ([ids[0]], ids + ["call_" + "c" * 24], [ids[0], ids[0]], [ids[0], "call_" + "c" * 24],
                    [ids[0], calls[0][1]]):
            with self.subTest(ids=bad), self.assertRaisesRegex(Invalid, "^rerun-(count|id)$"):
                prove_candidates.rerun_plan(saved, bad)
        self.assertEqual(set(prove_candidates.rerun_plan(saved, ids)), set(ids))

        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        raw = b"".join(encode(r) + b"\n" for r in saved)
        out = Path(tempfile.mkdtemp(dir=home))
        (out / "records.jsonl").write_bytes(raw)
        summary = {"records_sha256": sha(raw), "corpus": {"baseline": {"dev": "d" * 40}}}

        def run(rerun_answers):
            sent = []

            def exchange(proc, value):
                sent.append(value)
                if isinstance(value, dict):
                    planted = dict.fromkeys(("stdout", "stderr", "exit"), list(specs[0][0]))
                    return {"controls": {"planted": planted, "dropped": "rejected", "duplicated": "rejected"},
                            "rules": []}
                if value is None:
                    return {"completed": 2, "tmp_deleted": True}
                seq, call = value
                old, new = rerun_answers[seq]
                return json_round(compare(*specs[seq], old, new, [], FILES, pins, "\0" in call[4]))

            box = mock.Mock()
            box.worker.return_value = contextlib.nullcontext(mock.Mock(**{"stdout.read.return_value": b"",
                                                                          "wait.return_value": 0}))
            with (mock.patch("replay.check_checkout"), mock.patch("replay.check_lane"),
                  mock.patch("replay.replay_scratch", return_value=contextlib.nullcontext(home)),
                  mock.patch("replay.frozen_tree", return_value=contextlib.nullcontext(home)),
                  mock.patch("replay.Sandbox", return_value=box),
                  mock.patch("replay.extract", return_value=(calls, {})),
                  mock.patch("replay.exchange", side_effect=exchange),
                  contextlib.redirect_stdout(io.StringIO()) as log):
                rc = prove_candidates.rerun(out, summary, ids, home, home)
            return rc, log.getvalue(), sent

        rc, log, sent = run(answers)
        self.assertEqual(rc, 0)
        self.assertEqual(log.splitlines()[0], f"2 calls rerun, 1 from the record (records sha256 {sha(raw)})")
        self.assertIn("rerun match bash-nul-warning 2", log)
        self.assertIn("unexplained after rerun 0", log)
        self.assertNotIn("pass", log)
        self.assertEqual(sent[0], {"controls": calls[0], "cached": True})  # controls on the equal call only
        self.assertEqual([v[0] for v in sent[1:-1]], [1, 2])
        # A rerun answer that differs from the record fails, whatever the new match would be.
        drift = answers[:2] + [((2, b"", warning + refusal + b" "), (2, b"", refusal + b" "))]
        with self.assertRaisesRegex(Invalid, "^rerun-drift$"):
            run(drift)
        # --build without --rerun, or --rerun without --build, never runs the plain proof.
        argv = ["prove_candidates.py", str(out), "--sha256", "0" * 64, "--log-root", str(home), "--rerun", ids[0]]
        with (mock.patch.object(sys, "argv", argv), mock.patch("prove_candidates.read_verified",
              return_value=(None, summary)), self.assertRaisesRegex(Invalid, "^rerun-build$")):
            prove_candidates.main()

    def test_codex_recovery_requires_old_block_and_matching_notice(self):
        call = ("codex", *CALL[1:])
        spec = expectation(0, call, *request(call))
        denial = encode({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                         "permissionDecision": "deny", "permissionDecisionReason": "reason"}})
        refused = (2, b"", b"reason\n")
        timed_out = (2, b"", b"guard run timed out or its watchdog could not start")
        for old, notice, keep in [
                (OK, None, False), (timed_out, None, False),
                ((0, denial, b""), sha(b"other"), False), (refused, sha(b"other"), False),
                (refused, None, True), (refused, sha(b"reason"), True),
                ((0, denial, b""), sha(b"reason"), True)]:
            st = dict(replayed=1, excluded={"blocked-unresolved": 0}, blocked_recovered=0,
                      blocked_replay_ids=[], hook_pairs=0, hook_command_equal=0)
            proof = compare(*spec, old, OK, [], FILES, {}, False)
            row, _ = validate(spec, proof, [])
            self.assertIs(confirm_block(st, row, (notice, True), proof[3]), keep)
            self.assertEqual(st["replayed"], int(keep))
            self.assertEqual(st["excluded"]["blocked-unresolved"], int(not keep))
            self.assertEqual(st["blocked_recovered"], int(keep))
            self.assertEqual(st["hook_pairs"], int(keep))
            if keep:
                self.assertEqual(st["blocked_replay_ids"], [UID])
                self.assertEqual(row["match"], "unexplained")  # new allow remains a difference
            with self.assertRaises(Invalid):
                validate(spec, (*proof[:3], sha(b"changed")), [])

    def replay_responses(self, calls, stats, responses):
        box = mock.MagicMock()
        proc = box.worker.return_value.__enter__.return_value
        proc.wait.return_value, proc.stdout.read.return_value = 0, b""
        responses.append(dict(completed=len(calls), tmp_deleted=True))
        with mock.patch("replay.exchange", side_effect=responses), contextlib.redirect_stdout(io.StringIO()):
            return replay(box, calls, stats)

    def assert_dropped_difference(self, old, notice):
        # Keep a matching call first so a silent drop would leave a passing run.
        calls = [CALL, ("codex", "call_stale", *CALL[2:])]
        stats = {c: dict(found=0, replayed=0, excluded=dict.fromkeys(EXCLUSIONS, 0)) for c in CLIS}
        stats["claude"].update(found=1, replayed=1)
        stats["codex"].update(found=1, replayed=1, blocked_recovered=0, blocked_replay_ids=[],
                              blocked_pending={"call_stale": (notice, None)})
        first, stale = [expectation(n, call, *request(call)) for n, call in enumerate(calls)]
        planted = dict.fromkeys(("stdout", "stderr", "exit"), list(first[0]))
        responses = [dict(rules=["Rule"], controls=dict(planted=planted, dropped="rejected",
                                                        duplicated="rejected")),
                     compare(*first, OK, OK, [], FILES, {}, False),
                     compare(*stale, old, OK, [], FILES, {}, False)]
        with self.assertRaisesRegex(Invalid, "^dropped-candidate-difference$"):
            self.replay_responses(calls, stats, responses)
        self.assertEqual(stats["codex"]["excluded"]["blocked-unresolved"], 1)
        self.assertEqual(stats["codex"]["replayed"], 0)

    def test_dropped_timeout_against_allow_fails(self):
        self.assert_dropped_difference((2, b"", b"guard run timed out or its watchdog could not start"), None)

    def test_dropped_deny_with_other_reason_against_allow_fails(self):
        denial = encode({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                         "permissionDecision": "deny", "permissionDecisionReason": "reason"}})
        self.assert_dropped_difference((0, denial, b""), sha(b"other"))

    def test_excluded_first_candidate_rebinds_controls(self):
        calls = [("codex", uid, *CALL[2:]) for uid in ("call_stale", "call_kept")]
        stats = {c: dict(found=0, replayed=0, excluded=dict.fromkeys(EXCLUSIONS, 0)) for c in CLIS}
        stats["codex"].update(found=2, replayed=2, blocked_recovered=0, blocked_replay_ids=[],
                              blocked_pending={c[1]: (None, None) for c in calls})
        responses = []
        for n, call in enumerate(calls):
            spec = expectation(n, call, *request(call))
            planted = dict.fromkeys(("stdout", "stderr", "exit"), list(spec[0]))
            answer = (2, b"", b"reason\n") if n else OK
            responses.extend([dict(rules=["Rule"], controls=dict(planted=planted, dropped="rejected",
                                                                 duplicated="rejected")),
                              compare(*spec, answer, answer, [], FILES, {}, False)])
        rows, result = self.replay_responses(calls, stats, responses)
        self.assertEqual([r["tool_use_id"] for r in rows], ["call_kept"])
        self.assertEqual(result["controls"]["planted"], planted)
        self.assertEqual(stats["codex"]["excluded"]["blocked-unresolved"], 1)

    def test_decision_checks_exit_and_stdout_even_if_both_sides_changed(self):
        spec = expectation(0, CALL, *request(CALL))
        row = compare(*spec, OK, OK, [], FILES, {}, False)[0]
        for cli, rc, decision_name, out in [
                ("claude", 0, "allow", b"nonempty"), ("codex", 2, "allow", b""),
                ("grok", 0, "deny", b""), ("kimi", 0, "refuse", b""),
                ("agy", 2, "refuse", b""), ("agy", 2, "deny", b"nonempty")]:
            altered = dict(row["old"], exit=rc, decision=decision_name, stdout_sha256=sha(out))
            with self.assertRaises(Invalid):
                validate_record(dict(row, cli=cli, old=altered, new=altered), [])
        agy = dict(row["old"], exit=2)
        validate_record(dict(row, cli="agy", old=agy, new=agy), [])

    def test_binding_and_bytes(self):
        spec = expectation(0, CALL, *request(CALL))
        proof = compare(*spec, OK, (0, b"", b"\xff"), [], FILES, {}, False)
        row, _ = validate(spec, proof, [])
        self.assertEqual(row["match"], "unexplained")
        self.assertNotIn(CMD.encode(), encode(row))
        self.assertNotIn(SID.encode(), encode(row))
        self.assertNotIn(b"checkout", encode(row))
        stats = {k: {"found": int(k == "claude"), "replayed": int(k == "claude"),
                     "excluded": dict.fromkeys(EXCLUSIONS, 0)}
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
        with mock.patch("replay_worker.execute", side_effect=[OK, OK, (0, explain, b"")] * 3):
            result = controls(CALL, [], {})
            self.assertEqual(set(result["planted"]), {"stdout", "stderr", "exit"})
            for identity in result["planted"].values():
                self.assertEqual(identity[:2], list(CALL[:2]))
            self.assertEqual((result["dropped"], result["duplicated"]), ("rejected", "rejected"))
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


HOST_LANE = "YL" if sys.platform == "darwin" else "CH"


@contextlib.contextmanager
def native_env(root, path, bash):
    with mock.patch.dict(os.environ, {"STAGE7_ROOT": root, "STAGE7_PATH": path, "STAGE7_BASH": bash}):
        yield


class NativeLane(unittest.TestCase):
    """Lane YD. Shells and sandbox-exec run with a private HOME and no history file."""

    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Resolved once here so the fixture HOME has no symlinked ancestor (/var on Darwin).
        self.home = Path(os.path.realpath(tmp.name))
        self.private = self.home / "private"
        self.private.mkdir(mode=0o700)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        for name in ("bash", "jq"):
            tool = self.bin / name
            tool.write_text("#!/bin/sh\necho %s-1.0\n" % name)
            tool.chmod(0o700)

    def argv(self, *extra):
        return ["replay.py", "--dev", "a" * 40, "--build", "build", "--fixture", "fixture",
                "--log-root", str(self.home), "--out", str(self.home / "out"), *extra]

    def refused(self, argv):
        with (mock.patch.object(sys, "argv", argv), mock.patch("replay.check_checkout"),
              mock.patch("replay.git", return_value=""), contextlib.redirect_stderr(io.StringIO()),
              self.assertRaises(SystemExit) as exit_):
            runner.main()
        self.assertEqual(exit_.exception.code, 2)

    def test_lane_is_required_and_fixes_the_platform(self):
        self.refused(self.argv())
        self.refused(self.argv("--lane", "XX"))
        for platform_, machine, lane, ok in (("darwin", "arm64", "YL", True), ("darwin", "arm64", "YD", True),
                                             ("linux", "x86_64", "CH", True), ("linux", "x86_64", "YL", False),
                                             ("darwin", "arm64", "CH", False), ("linux", "aarch64", "YD", False)):
            with mock.patch("sys.platform", platform_), mock.patch("platform.machine", return_value=machine):
                if ok:
                    runner.check_lane(lane)
                else:
                    with self.assertRaises(Invalid):
                        runner.check_lane(lane)

    def test_yd_inputs_go_together_and_yd_refuses_resume_and_workers(self):
        root, path = ["--native-root", str(self.private / "root")], ["--hook-path-file", str(self.home / "p")]
        self.refused(self.argv("--lane", "YD"))
        self.refused(self.argv("--lane", "YD", *root))
        self.refused(self.argv("--lane", "YL", *root, *path))
        self.refused(self.argv("--lane", "YD", *root, *path, "--workers", "2"))
        self.refused(self.argv("--lane", "YD", *root, *path, "--resume", str(self.home / "scratch")))

    def test_native_root_is_fresh_private_and_logical(self):
        root = self.private / "root"
        with mock.patch("pathlib.Path.home", return_value=self.home):
            self.assertEqual(str(runner.native_root(root, self.home)), str(root))
            link = self.home / "link"
            link.symlink_to(self.private)
            (self.home / ".claude/x").mkdir(parents=True)
            bad = [self.home / "root",  # parent is the live HOME itself
                   self.home, Path("/"), link / "root", self.home / ".claude/x/root",
                   self.private / "a b", Path("relative/root")]
            (self.private / "exists").mkdir()
            bad.append(self.private / "exists")
            public = self.home / "public"
            public.mkdir(mode=0o755)
            public.chmod(0o755)
            bad.append(public / "root")
            for path in bad:
                with self.subTest(path=path), self.assertRaises(Invalid):
                    runner.native_root(path, self.home)
        with mock.patch("pathlib.Path.home", return_value=self.home), mock.patch("replay.REPO", self.private):
            with self.assertRaises(Invalid):
                runner.native_root(self.private / "root", self.home)

    def test_hook_path_file_is_the_private_probe_output(self):
        good = self.home / "path"
        good.write_text("/opt/homebrew/opt/python@3.12/bin:/usr/bin:/bin")
        good.chmod(0o600)
        self.assertEqual(runner.hook_path_file(good), "/opt/homebrew/opt/python@3.12/bin:/usr/bin:/bin")
        for name, value, mode in (("public", "/usr/bin", 0o644), ("empty-entry", "/usr/bin::/bin", 0o600),
                                  ("relative", "bin:/usr/bin", 0o600), ("dotdot", "/usr/../bin", 0o600),
                                  ("newline", "/usr/bin\n", 0o600), ("empty", "", 0o600)):
            path = self.home / name
            path.write_text(value)
            path.chmod(mode)
            with self.subTest(name), self.assertRaises(Invalid):
                runner.hook_path_file(path)
        link = self.home / "link"
        link.symlink_to(good)
        with self.assertRaises(Invalid):
            runner.hook_path_file(link)

    def test_plan_paths_and_path_are_unchanged_without_a_native_root(self):
        import gen_inputs
        import replay_worker
        import run_diff
        for key in ("STAGE7_ROOT", "STAGE7_PATH", "STAGE7_BASH"):
            self.assertNotIn(key, os.environ)
        self.assertEqual((replay_worker.root(), replay_worker.plugin(), replay_worker.binary()),
                         (Path("/work/replay"), "/repo/plugins/harness-core", "/build/harness-check"))
        self.assertEqual(replay_worker.shell(), "/bin/bash")
        self.assertEqual(replay_worker.base()["PATH"], "/usr/bin:/bin")
        self.assertEqual((gen_inputs.W, run_diff.HOME), ("/work", "/work/home"))
        self.assertEqual(run_diff.BASE_ENV["PATH"], "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
        self.assertEqual(faults.SYSTEM_DIRS, ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin",
                                              "/sbin", "/bin"))
        _, env, cwd = request(CALL)
        self.assertEqual(cwd, "/work/replay/cwd/checkout")

    def test_native_plan_is_logical_with_sibling_home_tmp_and_cwd(self):
        import replay_worker
        link = self.home / "logical"
        link.symlink_to(self.private)
        root = str(link / "root")  # a symlinked ancestor stays in the plan as given
        with native_env(root, str(self.bin), str(self.bin / "bash")):
            data, env, cwd = request(CALL)
            self.assertEqual(env["PATH"], str(self.bin))
            self.assertEqual((env["HOME"], env["TMPDIR"]), (root + "/work/replay/home", root + "/work/replay/tmp"))
            self.assertEqual(cwd, root + "/work/replay/cwd/checkout")
            self.assertEqual(env["CLAUDE_PLUGIN_ROOT"], root + "/repo/plugins/harness-core")
            for path in (cwd, env["TMPDIR"], env["CLAUDE_PLUGIN_ROOT"]):
                self.assertFalse(path.startswith(env["HOME"] + "/") or path == env["HOME"])
            self.assertEqual(parse(data)["cwd"], cwd)
            self.assertNotIn(os.path.realpath(root), data.decode())
            self.assertEqual(replay_worker.binary(), root + "/build/harness-check")

    def test_stage7_values_are_validated(self):
        import replay_worker
        for root in ("relative", "/a/../b", "/a b", "/a/./b", "/a;b"):
            with self.subTest(root=root), mock.patch.dict(os.environ, {"STAGE7_ROOT": root}), \
                    self.assertRaises(Invalid):
                replay_worker.root()
        for path in ("", "rel:/bin", "/usr/bin::/bin", "/usr/bin:", "/a/../bin"):
            with self.subTest(path=path), mock.patch.dict(os.environ, {"STAGE7_PATH": path}), \
                    self.assertRaises(Invalid):
                replay_worker.base()

    def test_worker_runs_only_the_recorded_bash(self):
        import replay_worker
        with native_env(str(self.private / "root"), str(self.bin), "/bin/bash"), self.assertRaises(Invalid):
            replay_worker.shell()
        explain = encode({"exit": 0, "ids": [], "files": FILES, "kind": "allow", "stdout": "", "stderr": ""})
        with (native_env(str(self.private / "root"), str(self.bin), str(self.bin / "bash")),
              mock.patch("replay_worker.execute", side_effect=[OK, OK, (0, explain, b"")]) as run):
            replay_worker.run_pair(0, CALL, [], {})
        old = next(c.args[0] for c in run.call_args_list if c.args[0][0] != str(self.private / "root/build/harness-check"))
        self.assertEqual(old, [str(self.bin / "bash"), str(self.private / "root/repo/plugins/harness-core/hooks/bash_command_guard.sh")])

    def test_isolation_proof_fails_outside_the_sandbox(self):
        import replay_worker
        root = self.private / "root"
        (root / "work").mkdir(parents=True)
        (root / "repo").mkdir()
        probe = self.private / "root.outside"
        probe.write_text("outside\n")
        env = {"PATH": "/usr/bin:/bin", "HOME": str(root / "work"), "TMPDIR": str(root / "work"),
               "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "STAGE7_ROOT": str(root), "STAGE7_PATH": "/usr/bin:/bin",
               "STAGE7_PYTHON": sys.executable, "STAGE7_BASH": "/bin/bash", "STAGE7_PROBE": str(probe),
               "STAGE7_LIVE_HOME": str(self.home), "STAGE7_PART": "inside"}
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(root / "work")
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(replay_worker.native_isolated())  # every probe succeeds here
        with mock.patch.dict(os.environ, dict(env, EXTRA="1"), clear=True), \
                mock.patch("replay_worker.denied", return_value=True), mock.patch("replay_worker.no_tty", return_value=True):
            self.assertFalse(replay_worker.native_isolated())  # an unlisted variable
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("replay_worker.denied", return_value=True), mock.patch("replay_worker.no_tty", return_value=True):
            self.assertTrue(replay_worker.native_isolated())
        with mock.patch.dict(os.environ, dict(env, STAGE7_PROBE=str(self.home / "elsewhere")), clear=True), \
                mock.patch("replay_worker.denied", return_value=True), mock.patch("replay_worker.no_tty", return_value=True):
            self.assertFalse(replay_worker.native_isolated())  # the probe must be a sibling

    @staticmethod
    def wheel(members, record=True, link=None, wrong_hash=False):
        """A synthetic wheel: name -> bytes, with a RECORD of their sha256 unless record is False."""
        import base64
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            rows = []
            for name, data in members.items():
                z.writestr(name, data)
                digest = base64.urlsafe_b64encode(bytes.fromhex(sha(data + b"!" * wrong_hash))).rstrip(b"=").decode()
                rows.append(f"{name},sha256={digest},{len(data)}")
            if link:
                info = zipfile.ZipInfo(link)
                info.external_attr = (0o120777 << 16)
                z.writestr(info, "/etc/passwd")
            if record:
                z.writestr("yaml_x.dist-info/RECORD", "\n".join(rows + ["yaml_x.dist-info/RECORD,,"]) + "\n")
        return buf.getvalue()

    def test_wheel_extraction_refuses_unsafe_members_before_writing(self):
        good = {"yaml/__init__.py": b"__version__ = '9.9'\n"}
        site = self.private / "site"
        site.mkdir()
        self.assertEqual(len(sandbox.install_wheel(self.wheel(good), site)), 64)
        self.assertEqual((site / "yaml/__init__.py").read_bytes(), good["yaml/__init__.py"])
        for bad in ({"/abs/x.py": b"x"}, {"yaml/../../escape.py": b"x"}, {"..": b"x"}, {"a\\b.py": b"x"}):
            target = self.private / "bad"
            target.mkdir()
            with self.assertRaises(Invalid, msg=bad):
                sandbox.install_wheel(self.wheel({**good, **bad}), target)
            self.assertEqual(list(target.iterdir()), [], bad)  # nothing written
            shutil.rmtree(target)
        target = self.private / "linked"
        target.mkdir()
        with self.assertRaises(Invalid):
            sandbox.install_wheel(self.wheel(good, link="yaml/evil"), target)
        self.assertEqual(list(target.iterdir()), [])
        with self.assertRaises(Invalid):  # no RECORD
            sandbox.install_wheel(self.wheel(good, record=False), self.private / "linked")
        tampered = self.wheel(good).replace(b"__version__ = '9.9'", b"__version__ = '6.6'")
        with self.assertRaises(Invalid):  # a changed member fails its CRC before any write
            sandbox.install_wheel(tampered, self.private / "linked")
        self.assertEqual(list((self.private / "linked").iterdir()), [])
        with self.assertRaisesRegex(Invalid, "^wheel-record$"):  # sound archive, RECORD disagrees
            sandbox.install_wheel(self.wheel(good, wrong_hash=True), self.private / "linked")

    def test_wheel_file_must_be_the_pinned_one_for_the_hook_python(self):
        name = "pyyaml-6.0.5-cp315-cp315-macosx_11_0_arm64.whl"
        path = self.private / name
        path.write_bytes(b"not the pinned bytes")
        path.chmod(0o600)
        with self.assertRaises(Invalid):
            sandbox.read_wheel(path, "cp315")  # sha mismatch
        with mock.patch.dict(sandbox.PYYAML_WHEELS, {name: sha(b"not the pinned bytes")}):
            self.assertEqual(sandbox.read_wheel(path, "cp315"), (name, b"not the pinned bytes"))
            with self.assertRaises(Invalid):
                sandbox.read_wheel(path, "cp39")  # built for another python
            path.chmod(0o644)
            with self.assertRaises(Invalid):
                sandbox.read_wheel(path, "cp315")  # not 0600
            path.chmod(0o600)
            link = self.private / "pyyaml-link.whl"
            link.symlink_to(path)
            with self.assertRaises(Invalid):
                sandbox.read_wheel(link, "cp315")
        other = self.private / "pyyaml-9-cp315-cp315-macosx_11_0_arm64.whl"
        other.write_bytes(b"x")
        other.chmod(0o600)
        with self.assertRaises(Invalid):
            sandbox.read_wheel(other, "cp315")  # not a pinned name
        self.assertEqual(set(sandbox.PYYAML_WHEELS.values()),
                         {"898692e16e960e3fc48a300f4b005b89041eb6381cfbf09a9fdfc8cdbb03daac",
                          "c3355370a2c156cffb25e876646f149d5d68f5e0a3ce86a5084dd0b64a994917"})

    def test_venv_is_built_without_pip_and_imports_the_wheel(self):
        root = self.private / "root"
        root.mkdir()
        box = self.native_box(root)
        del box.make_venv  # the real one
        box.python, box.hook_path = sys.executable, os.environ.get("PATH", "/usr/bin:/bin")
        box.wheel_data = self.wheel({"yaml/__init__.py": b"__version__ = '9.9'\n"})
        sandbox.NativeSandbox.make_venv(box)
        py = box.venv / "bin/python3"
        out = subprocess.run([str(py), "-I", "-c", "import yaml, sys; print(yaml.__version__, sys.prefix)"],
                             capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(out.stdout.split(), ["9.9", str(box.venv)])
        self.assertFalse(list(box.venv.glob("bin/pip*")))
        self.assertEqual(len(box.record_sha256), 64)
        self.assertFalse(os.path.lexists(root / "tmp"))

    @unittest.skipUnless(sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK), "Darwin only")
    def test_venv_yaml_imports_inside_the_real_sandbox(self):
        root = self.private / "root"
        (root / "work").mkdir(parents=True)
        (self.private / "root.outside").write_text("outside\n")
        box = self.native_box(root)
        del box.make_venv
        box.python, box.hook_path = sys.executable, "/usr/bin:/bin"
        box.path = f"{box.venv}/bin:/usr/bin:/bin"
        box.wheel_data = self.wheel({"yaml/__init__.py": b"__version__ = '9.9'\n"})
        sandbox.NativeSandbox.make_venv(box)
        land = {"tools": {"python3": {"realpath": os.path.realpath(sys.executable)}}}
        code = "import yaml, sys; print(yaml.__version__, sys.prefix)"
        out = subprocess.run(box.sandboxed([str(box.venv / "bin/python3"), "-I", "-c", code], land),
                             capture_output=True, text=True, timeout=60, env=box.environment(), cwd=root / "work",
                             stdin=subprocess.DEVNULL, start_new_session=True)
        self.assertEqual((out.returncode, out.stdout.split()), (0, ["9.9", str(box.venv)]), out.stderr[-300:])

    def outside_box(self):
        root = self.private / "root"
        box = self.native_box(root)
        box.path = f"{root}/venv/bin:/usr/bin:/bin"
        for part in ("work", "build"):
            (root / part).mkdir(parents=True)
        (root / "build/harness-check").write_bytes(b"binary")
        return box, root

    def test_outside_phase_runs_unsandboxed_first_and_must_pass(self):
        box, root = self.outside_box()

        def script(rc_lines):
            def run(step, argv, codes=False, **kw):
                self.assertEqual((step, codes), ("7a-outside", True))
                self.assertEqual(argv, [box.bash, str(root / "runner/harness/capture_tests.sh")])  # no sandbox
                env = kw["env"]
                self.assertEqual(env["STAGE7_PART"], "outside")
                self.assertEqual(env["PATH"].split(":")[0], str(root / "venv/bin"))  # venv first
                self.assertEqual((env["HOME"], env["TMPDIR"]), (str(root / "work/home"), str(root / "work/tmp")))
                self.assertEqual(kw["cwd"], root / "work")
                for side in ("base", "shim"):
                    (root / "work/logs" / side).mkdir(parents=True, exist_ok=True)
                    (root / "work/logs" / side / "rc.tsv").write_text("".join(l + "\n" for l in rc_lines))
                return b""
            return run

        with mock.patch("sandbox.checked", side_effect=script([sandbox.OUTSIDE_TEST + "\t0"])):
            box.outside_phase()
        self.assertEqual((root / "work/bin/harness-check").read_bytes(), b"binary")
        for bad in ([sandbox.OUTSIDE_TEST + "\t1"], [sandbox.OUTSIDE_TEST + "\t0"] * 2,
                    ["test_agy_hooks.py\t0"], []):
            shutil.rmtree(root / "work")
            (root / "work").mkdir()
            with mock.patch("sandbox.checked", side_effect=script(bad)), self.assertRaises(Invalid, msg=bad):
                box.outside_phase()
        # A stale log or capture from before the phase refuses before anything runs.
        for stale in ("logs/base", "capture"):
            shutil.rmtree(root / "work")
            (root / "work" / stale).mkdir(parents=True)
            with mock.patch("sandbox.checked") as run, self.assertRaisesRegex(Invalid, "^outside-stale$"):
                box.outside_phase()
            run.assert_not_called()

    def test_corpus_needs_all_13_guard_tests_by_name(self):
        box, root = self.outside_box()
        box.check_build, box.check_corpus, box.baseline = (lambda: None), (lambda result: result), {}
        fixture = self.home / "test_scrub_fixtures.py"
        fixture.write_text("x")

        @contextlib.contextmanager
        def tree(_):
            yield
        box.tree = tree
        order = []
        box.outside_phase = lambda: order.append("outside")
        twelve = [t + "\t0" for t in sandbox.GUARD_TESTS if t != sandbox.OUTSIDE_TEST]
        for lines, ok in (([t + "\t0" for t in sandbox.GUARD_TESTS], True), (twelve, False),
                          (twelve + [sandbox.OUTSIDE_TEST + "\t0"] * 2, False)):
            box.rc_lines = lambda side, lines=lines: lines
            with mock.patch("sandbox.verify_fixture"), \
                    mock.patch("sandbox.checked", side_effect=lambda *a, **k: order.append("inside") or b"{}"):
                if ok:
                    box.corpus(fixture)
                else:
                    with self.assertRaisesRegex(Invalid, "^outside-gate$"):
                        box.corpus(fixture)
            self.assertEqual(order[:2], ["outside", "inside"])
            order.clear()

    def stub_root(self):
        """A root whose 13 guard tests are stubs that log their name and side; the outside one
        starts one detached capture writer on the shim side (it hangs while work/hang exists)."""
        root = self.private / "root"
        tests = root / "repo/plugins/harness-core/tests"
        tests.mkdir(parents=True)
        (root / "repo/plugins/harness-core/hooks").mkdir()
        (root / "repo/plugins/harness-core/hooks/bash_command_guard.sh").write_text("#!/bin/bash\n")
        shutil.copytree(Path(__file__).parent, root / "runner/harness", ignore=shutil.ignore_patterns("__pycache__"))
        for part in ("work/home", "out"):
            (root / part).mkdir(parents=True)
        writer = ("import os, pathlib, sys, time\nd = pathlib.Path(sys.argv[1])\n"
                  "while (d.parent.parent / 'hang').exists(): time.sleep(0.2)\n"
                  "time.sleep(1)\nfor s in ('old', 'new'): (d / (s + '.sha256')).write_text('x')\n")
        py = ("import os, subprocess, sys, time\nr = os.environ['STAGE7_ROOT']\nname = os.path.basename(__file__)\n"
              "side = 'shim' if os.path.exists('plugins/harness-core/hooks/bash_command_guard.real.sh') else 'base'\n"
              "open(r + '/work/ran.txt', 'a').write(f'{name} {side} {os.path.basename(os.getcwd())} '"
              " + os.environ.get('STAGE7_PART', '-') + '\\n')\n"
              "if name == %r and side == 'shim':\n"
              "    d = r + '/work/capture/' + str(time.time_ns())\n    os.mkdir(d)\n"
              "    open(r + '/work/capture/started.tsv', 'a').write(os.path.basename(d) + '\\t' + name + '\\n')\n"
              "    subprocess.Popen([sys.executable, '-c', %r, d], start_new_session=True,\n"
              "                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
              "if __name__ == '__main__':\n    pass\n") % (sandbox.OUTSIDE_TEST, writer)
        for t in sandbox.GUARD_TESTS:
            body = py if t.endswith(".py") else (
                '#!/bin/bash\nside=base; [ -e plugins/harness-core/hooks/bash_command_guard.real.sh ] && side=shim\n'
                'echo "$(basename "$0") $side $(basename "$PWD") ${STAGE7_PART:--}" >>"$STAGE7_ROOT/work/ran.txt"\n')
            (tests / t).write_text(body)
        return root

    def run_capture(self, root, part, timeout=120):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root / "work/home"),
               "TMPDIR": str(root / "work"), "LANG": "C", "STAGE7_ROOT": str(root),
               "STAGE7_PYTHON": sys.executable, **({"STAGE7_PART": part} if part is not None else {})}
        return subprocess.run(["bash", str(root / "runner/harness/capture_tests.sh")], capture_output=True,
                              text=True, timeout=timeout, cwd=root / "work", env=env, stdin=subprocess.DEVNULL)

    def ran(self, root):
        path = root / "work/ran.txt"
        lines = path.read_text().splitlines() if path.exists() else []
        path.unlink(missing_ok=True)
        return lines

    def test_capture_parts_split_the_13_tests(self):
        root = self.stub_root()
        out = self.run_capture(root, "outside")
        self.assertEqual(out.returncode, 0, out.stderr[-500:])
        t = sandbox.OUTSIDE_TEST
        # Only the outside test, both sides, in its own copies; the guard tests never see STAGE7_PART.
        self.assertEqual(self.ran(root), [f"{t} base base-outside -", f"{t} shim repo-outside -"])
        self.assertFalse((root / "out/capture_tests_started.txt").exists())
        d = (root / "work/capture/started.tsv").read_text().split("\t")[0]
        self.assertTrue((root / "work/capture" / d / "new.sha256").exists())  # waited for its writer
        self.assertFalse((root / "out/capture").exists())  # no copy, no collect
        out = self.run_capture(root, "inside")
        self.assertEqual(out.returncode, 0, out.stderr[-500:])
        ran = self.ran(root)
        self.assertEqual(len(ran), 24)
        self.assertFalse(any(line.startswith(t + " ") for line in ran))
        self.assertEqual((root / "out/capture_tests_started.txt").read_text().split(), list(sandbox.GUARD_TESTS))
        for side in ("base", "shim"):
            names = [l.split("\t")[0] for l in (root / "work/logs" / side / "rc.tsv").read_text().splitlines()]
            self.assertEqual(sorted(names), sorted(sandbox.GUARD_TESTS))
        self.assertEqual(set(json.loads((root / "out/capture_tests.json").read_text())), set(sandbox.GUARD_TESTS))

    def test_capture_outside_refuses_a_live_writer(self):
        root = self.stub_root()
        (root / "work/hang").write_text("")
        out = self.run_capture(root, "outside")
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stderr.splitlines()[-1], "stage7-step capture_tests")
        (root / "work/hang").unlink()

    def test_capture_part_is_required_natively_and_refused_in_containers(self):
        root = self.stub_root()
        for part in (None, "", "both", "OUTSIDE"):
            out = self.run_capture(root, part, timeout=30)
            self.assertEqual((out.returncode, out.stderr), (2, "stage7-step capture_tests\n"), part)
        self.assertEqual(self.ran(root), [])
        env = {"PATH": "/usr/bin:/bin", "HOME": str(root / "work/home"), "STAGE7_PART": "inside"}
        out = subprocess.run(["bash", str(Path(__file__).with_name("capture_tests.sh"))], capture_output=True,
                             text=True, timeout=30, cwd=root / "work", env=env, stdin=subprocess.DEVNULL)
        self.assertEqual((out.returncode, out.stderr), (2, "stage7-step capture_tests\n"))

    def native_box(self, root):
        box = sandbox.NativeSandbox.__new__(sandbox.NativeSandbox)
        box.root, box.path, box.bash = root, str(self.bin), str(self.bin / "bash")
        box.probe = root.parent / (root.name + ".outside")
        box.live_home = self.home
        box.userland = {"tools": {"bash": {"realpath": str(self.bin / "bash")}, "jq": None}}
        box.venv = root / "venv"
        # A stand-in for the venv build; test_venv_* build a real one.
        box.make_venv = lambda: (box.venv / "bin").mkdir(parents=True)
        return box

    def test_native_7a_runs_at_normal_priority(self):
        root = self.private / "root"
        box = self.native_box(root)
        box.check_build, box.check_corpus = (lambda: None), (lambda result: result)
        box.baseline = {}
        fixture = self.home / "test_scrub_fixtures.py"
        fixture.write_text("x")

        @contextlib.contextmanager
        def tree(_):
            yield
        box.tree = tree
        box.outside_phase = lambda: None
        box.rc_lines = lambda side: [t + "\t0" for t in sandbox.GUARD_TESTS]
        with mock.patch("sandbox.verify_fixture"), mock.patch("sandbox.checked", return_value=b"{}") as run:
            box.corpus(fixture)
        argv = run.call_args.args[1]
        self.assertEqual(run.call_args.args[0], "7a-corpus")
        self.assertTrue(run.call_args.kwargs["codes"])
        self.assertEqual(argv[:2], ["/usr/bin/sandbox-exec", "-p"])  # no nice before it
        self.assertNotIn("/usr/bin/nice", argv)
        self.assertEqual(argv[3:5], [box.bash, str(root / "runner/harness/in_container.sh")])

    def test_worker_launch_is_sandboxed_without_a_terminal(self):
        import replay_worker
        root = self.private / "root"
        launch, options = self.native_box(root).worker_launch()
        # Workers run under nice 19 (outside the profile, so the sandbox is unchanged).
        self.assertEqual(launch[:3], ["/usr/bin/nice", "-n", "19"])
        argv = launch[3:]
        self.assertEqual(argv[:2], ["/usr/bin/sandbox-exec", "-p"])
        self.assertEqual(argv[3:5], [sys.executable, "-IB"])
        self.assertTrue(options["start_new_session"])
        self.assertEqual(options["cwd"], root / "work")
        self.assertEqual(set(options["env"]), replay_worker.NATIVE_ENV)
        policy = argv[2]
        self.assertIn("(deny default)", policy)
        self.assertIn(sandbox.NETWORK_DENY, policy)
        self.assertIn('(deny file-read* file-write* file-ioctl (literal "/dev/tty"))', policy)
        self.assertNotIn('(subpath "/System")', policy)
        self.assertNotIn('(subpath "/dev")', policy)
        self.assertNotIn(f'(subpath "{self.private}")', policy)
        self.assertIn(f'(subpath "{root}/work")', policy)
        with self.assertRaises(Invalid):
            sandbox.profile(str(self.home) + '/a"b', [], str(self.home))
        with self.assertRaises(Invalid):
            sandbox.profile(str(self.home), [], str(self.home))  # the root is never the live HOME

    def test_tree_is_filled_then_removed_even_on_failure(self):
        root = self.private / "root"
        box = self.native_box(root)
        box.frozen = self.home / "frozen"
        (box.frozen / "plugins").mkdir(parents=True)
        box.build = self.home / "build"
        (box.build / "src").mkdir(parents=True)
        box.binary = box.build / "harness-check-darwin-arm64"
        box.binary.write_bytes(b"binary")
        box.baseline = {"binary_sha256": sha(b"binary")}
        with box.tree(b"fixture"):
            for part in ("repo/plugins", "runner/harness/replay_worker.py", "runner/guard/catalog.json",
                         "build/harness-check", "build/src", "hippo/scripts/test_scrub_fixtures.py", "work", "out"):
                self.assertTrue((root / part).exists(), part)
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            self.assertEqual(box.probe.read_text(), "outside\n")
            self.assertEqual((root / "runner/bash").read_text(), box.bash)
            with self.assertRaises(Invalid):
                with box.tree():
                    pass
        self.assertFalse(os.path.lexists(root) or os.path.lexists(box.probe))
        with self.assertRaises(RuntimeError), box.tree():
            raise RuntimeError
        self.assertFalse(os.path.lexists(root) or os.path.lexists(box.probe))
        box.baseline = {"binary_sha256": sha(b"other")}
        with self.assertRaises(Invalid), box.tree():
            pass
        self.assertFalse(os.path.lexists(root))

    def test_userland_comes_from_command_v_in_the_guard_bash(self):
        record = sandbox.userland("/bin/bash", str(self.bin))
        self.assertEqual(record["path"], str(self.bin))
        self.assertEqual(record["tools"]["bash"]["path"], str(self.bin / "bash"))
        self.assertEqual(record["tools"]["jq"]["version"]["first_line"], "jq-1.0")
        self.assertIsNone(record["tools"]["sed"])
        self.assertEqual(record["tools"]["jq"]["sha256"], sha((self.bin / "jq").read_bytes()))
        (self.bin / "jq").write_text("#!/bin/sh\necho jq-1.1\n")
        self.assertNotEqual(sandbox.userland("/bin/bash", str(self.bin)), record)  # drift is visible

    def test_capture_root_and_worker_cwd_stay_logical(self):
        import capture
        import replay_worker
        link = self.home / "logical"
        link.symlink_to(self.private)
        script = link / "root/runner/harness/capture.py"
        self.assertEqual(capture.plan_root(str(script)), str(link / "root"))
        self.assertEqual(capture.plan_root("/runner/harness/capture.py"), "")
        root = link / "root"
        (self.private / "root/work").mkdir(parents=True)
        probe = link / "root.outside"
        env = {"PATH": "/usr/bin:/bin", "HOME": str(root / "work"), "TMPDIR": str(root / "work"),
               "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "STAGE7_ROOT": str(root), "STAGE7_PATH": "/usr/bin:/bin",
               "STAGE7_PYTHON": sys.executable, "STAGE7_BASH": "/bin/bash", "STAGE7_PROBE": str(probe),
               "STAGE7_LIVE_HOME": str(self.home), "STAGE7_PART": "inside"}
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(root / "work")
        with (mock.patch.dict(os.environ, env, clear=True), mock.patch("replay_worker.denied", return_value=True),
              mock.patch("replay_worker.no_tty", return_value=True),
              mock.patch("os.path.realpath", side_effect=AssertionError("realpath")),
              mock.patch("pathlib.Path.resolve", side_effect=AssertionError("resolve"))):
            self.assertTrue(replay_worker.native_isolated())

    def test_firmlink_only_stderr_pairs_are_never_pinnable(self):
        from evidence import firmlink_only
        logical = b"cd: /Users/u/root/work/wd/x: No such file or directory\n"
        physical = b"cd: /System/Volumes/Data/Users/u/root/work/wd/x: No such file or directory\n"
        self.assertTrue(firmlink_only(logical, physical))
        self.assertTrue(firmlink_only(physical, logical))
        self.assertFalse(firmlink_only(logical, logical))
        self.assertFalse(firmlink_only(logical, b"bash: line 1: cd: /Users/u/root/work/wd/x: No such file\n"))
        self.assertFalse(firmlink_only(b"/System/Volumes/Database", b"base"))

    def test_profile_denies_win_over_bsd_sb_and_the_allows(self):
        root = str(self.private / "root")
        policy = sandbox.profile(root, [*sandbox.SYSTEM_READ, str(self.bin)], str(self.home)).splitlines()

        def last(prefix):
            return max(i for i, line in enumerate(policy) if line.startswith(prefix))

        home_deny = next(i for i, line in enumerate(policy) if line.startswith("(deny file-read* file-write*")
                         and f'(subpath "{self.home}")' in line)
        self.assertIn(f'(subpath "{sandbox.DATA}{self.home}")', policy[home_deny])
        self.assertIn(f'(subpath "{sandbox.DATA}")', policy[home_deny])
        self.assertLess(policy.index('(import "bsd.sb")'), home_deny)
        # bsd.sb's Mach services are closed again; only the user/group lookup comes back.
        mach_deny = policy.index(sandbox.MACH_DENY)
        for name_class in ("global-name-prefix", "local-name-prefix", "xpc-service-name-prefix"):
            self.assertIn(f'({name_class} "")', sandbox.MACH_DENY)
        self.assertLess(policy.index('(import "bsd.sb")'), mach_deny)
        self.assertEqual([line for line in policy[mach_deny + 1:] if "mach-lookup" in line],
                         ['(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))'])
        # Rules before the HOME deny never name a HOME path, so only the later lines can re-open one.
        for line in policy[:home_deny]:
            self.assertNotIn(str(self.home), line)
        # After it, HOME paths are allowed only for the root, the PATH directory and search on ancestors.
        for line in policy[home_deny + 1:]:
            for word in line.split('"')[1::2]:
                if Path(word).is_relative_to(self.home) or Path(word).is_relative_to(sandbox.DATA + str(self.home)):
                    plain = word.removeprefix(sandbox.DATA)
                    self.assertTrue(plain in (root, root + "/work", root + "/out", str(self.bin)) or
                                    (line.startswith("(allow file-read-metadata") and
                                     Path(root).is_relative_to(plain)), line)
        filters = re.compile(r'\((subpath|literal|regex) #?"([^"]*)"\)')
        home_data = Path(sandbox.DATA + str(self.home))
        for line in policy[home_deny + 1:]:
            if not line.startswith("(allow"):
                continue
            for kind, word in filters.findall(line):
                if kind != "subpath":
                    continue
                for target in (self.home, home_data):
                    # A subpath that contains the live HOME (/System/Volumes/Data, .../Users, HOME
                    # itself, or any ancestor) would re-open every HOME child.
                    self.assertFalse(target.is_relative_to(word), line)
            if line.startswith("(allow file-read-metadata"):
                self.assertEqual({kind for kind, _ in filters.findall(line)}, {"literal"}, line)
        self.assertEqual(policy[-2:], [sandbox.NETWORK_DENY,
                                       '(deny file-read* file-write* file-ioctl (literal "/dev/tty"))'])
        self.assertGreater(last(sandbox.NETWORK_DENY), last("(allow"))
        self.assertNotIn('(subpath "/System")', "\n".join(policy))

    def test_capture_runs_the_recorded_bash_and_ignores_the_writable_tree(self):
        import capture
        root = self.private / "root"
        (root / "runner").mkdir(parents=True)
        (root / "work/capture").mkdir(parents=True)
        (root / "runner/bash").write_text(str(self.bin / "bash"))
        self.assertEqual(capture.guard_bash(str(root)), str(self.bin / "bash"))
        self.assertEqual(capture.guard_bash(""), "/bin/bash")  # containers
        # A guard or test writing below work cannot change the bash.
        for name in (".bash", "bash"):
            (root / "work/capture" / name).write_text("/bin/bash")
        (root / "work/bash").write_text("/bin/bash")
        self.assertEqual(capture.guard_bash(str(root)), str(self.bin / "bash"))
        for bad in ("bash", str(self.bin / "missing"), ""):
            (root / "runner/bash").write_text(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                capture.guard_bash(str(root))
        (root / "runner/bash").unlink()
        with self.assertRaises(OSError):
            capture.guard_bash(str(root))
        policy = sandbox.profile(str(root), [], str(self.home))
        self.assertNotIn(f'(subpath "{root}/runner")', policy.split("(deny file-read* file-write* file-test-existence")[1]
                         .split("(allow file-write*")[1])
        self.assertNotIn('"/bin/bash"', Path(capture.__file__).read_text().replace('return "/bin/bash"', ""))

    REAL_PROBES = """import ctypes, errno, os, socket, sys
sibling, home, root, child, tag = sys.argv[1:6]
data = "/System/Volumes/Data"
lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
port = ctypes.c_uint.in_dll(lib, "bootstrap_port")
def code(attempt):
    try:
        attempt()
    except OSError as error:
        return error.errno
    return 0
def mach(name, flags=None):
    out = ctypes.c_uint()
    if flags is None:
        return lib.bootstrap_look_up(port, name.encode(), ctypes.byref(out))
    return lib.bootstrap_look_up2(port, name.encode(), ctypes.byref(out), 0, flags)
def syslog():
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.connect("/private/var/run/syslog")
def loopback():
    with socket.socket() as s:
        s.connect(("127.0.0.1", 9))
probes = {
    "loopback": code(loopback),
    "syslog": code(syslog),
    "sibling": code(lambda: open(sibling).read()),
    "sibling_data": code(lambda: open(data + sibling).read()),
    "child": code(lambda: open(child).read()),
    "child_data": code(lambda: open(data + child).read()),
    "child_exists_data": int(os.access(data + child, os.F_OK)),
    "live_home": code(lambda: os.listdir(home)),
    "home_data": code(lambda: os.listdir(data + home)),
    "users_data": code(lambda: os.listdir(data + "/Users")),
    "repo": code(lambda: open(root + "/repo/x" + tag, "x")),
    "work": code(lambda: open(root + "/work/x" + tag, "x").close()),
    "tty": code(lambda: os.open("/dev/tty", os.O_RDWR)),
    "trustd": mach("com.apple.trustd"),
    "local_cfprefsd": mach("com.apple.cfprefsd.agent", 1 << 4),  # BOOTSTRAP_FORCE_LOCAL (4 is DENY_JOB_CREATION)
    "libinfo": mach("com.apple.system.opendirectoryd.libinfo"),
}
print(" ".join(f"{k}={v}" for k, v in probes.items()))
"""

    def real_probes(self, change=lambda policy: policy):
        """One sandbox-exec run of the generated profile, optionally changed; every probe's errno."""
        root = self.private / "root"
        for part in ("work", "repo"):
            (root / part).mkdir(parents=True, exist_ok=True)
        sibling = self.private / "root.outside"
        sibling.write_text("outside\n")
        child = self.home / "child"  # another existing HOME child: its data stays unreadable
        child.write_text("child\n")
        self.runs = getattr(self, "runs", 0) + 1
        reads = [*sandbox.SYSTEM_READ, sys.prefix, sys.base_prefix]
        policy = change(sandbox.profile(str(root), reads, str(self.home)))
        argv = ["/usr/bin/sandbox-exec", "-p", policy, sys.executable, "-IB", "-c", self.REAL_PROBES,
                str(sibling), str(self.home), str(root), str(child), str(self.runs)]
        out = subprocess.run(argv, capture_output=True, text=True, timeout=30, cwd=root / "work",
                             stdin=subprocess.DEVNULL, start_new_session=True,
                             env={"PATH": "/usr/bin:/bin", "HOME": str(root / "work"), "LANG": "C.UTF-8"})
        # It must reach every probe: an abort before print proves no deny.
        self.assertEqual(out.returncode, 0, (out.returncode, out.stderr))
        return dict(item.split("=") for item in out.stdout.split())

    @unittest.skipUnless(sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK), "Darwin only")
    def test_7a_isolation_check_passes_under_bash_in_the_real_sandbox(self):
        """The exact check at the top of in_container.sh, run by bash inside sandbox-exec."""
        import replay_worker
        script = (Path(__file__).with_name("in_container.sh")).read_text()
        head = script[:script.index("\nfi\n") + 4]
        fixed = "/usr/bin/env -u PWD -u SHLVL -u _ "
        self.assertEqual(head.count(fixed), 1)
        root = self.private / "root"
        for part in ("work", "repo", "runner/harness"):
            (root / part).mkdir(parents=True)
        for source in Path(__file__).parent.glob("*.py"):
            shutil.copy(source, root / "runner/harness" / source.name)
        (self.private / "root.outside").write_text("outside\n")
        shells = [b for b in ("/bin/bash", "/opt/homebrew/bin/bash") if os.access(b, os.X_OK)]
        for bash in shells:
            box = self.native_box(root)
            box.path, box.bash = "/usr/bin:/bin", bash
            env = box.environment()
            # The launcher never passes what bash adds: env -u drops only bash's own three.
            self.assertEqual(set(env), replay_worker.NATIVE_ENV)

            def run(text, extra={}):
                return subprocess.run(box.sandboxed([bash, "-c", text + "echo ok\n"]), capture_output=True,
                                      text=True, timeout=60, cwd=root / "work", env={**env, **extra},
                                      stdin=subprocess.DEVNULL, start_new_session=True)

            out = run(head)
            self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "ok\n", ""), bash)
            # Red before the fix: bash's PWD, SHLVL and _ reach the check.
            out = run(head.replace(fixed, ""))
            self.assertEqual((out.returncode, out.stderr), (1, "stage7-step isolation\n"), bash)
            # Any other extra key still fails: the allowlist stays exact.
            for extra in ({"EXTRA": "1"}, {"PYTHONPATH": str(root)}, {"BASH_ENV": "/dev/null"}):
                out = run(head, extra)
                self.assertEqual((out.returncode, out.stderr), (1, "stage7-step isolation\n"), (bash, extra))

    @unittest.skipUnless(sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK) and
                         os.access("/opt/homebrew/bin/git", os.X_OK), "Darwin with Homebrew git only")
    def test_7a_git_search_stops_at_the_root_in_the_real_sandbox(self):
        """capture_tests.sh's own setup, run by bash inside sandbox-exec: git must not look above the root."""
        script = (Path(__file__).with_name("capture_tests.sh")).read_text()
        last = "git config --global --add safe.directory '*'\n"
        head = script[:script.index(last) + len(last)]
        ceiling = 'export GIT_CEILING_DIRECTORIES="${r%/*}"\n'
        self.assertEqual(head.count(ceiling), 1)
        root = self.private / "root"
        (root / "work").mkdir(parents=True)
        (self.private / "root.outside").write_text("outside\n")
        box = self.native_box(root)
        box.path, box.bash = "/opt/homebrew/bin:/usr/bin:/bin", "/bin/bash"
        probe = "rc=0; git rev-parse --git-dir || rc=$?; echo rc=$rc\n"

        def run(text):
            return subprocess.run(box.sandboxed(["/bin/bash", "-c", text + probe]), capture_output=True,
                                  text=True, timeout=60, cwd=root / "work", env=box.environment(),
                                  stdin=subprocess.DEVNULL, start_new_session=True)

        out = run(head)
        # As in a container: setup passes, and a guard's git finds no repository.
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout, "rc=128\n")
        self.assertIn("not a git repository", out.stderr)
        self.assertEqual((root / "work/.gitconfig").read_text().count("safe"), 1)
        # Red without the ceiling: the search reaches the root's parent, refused by the sandbox.
        (root / "work/.gitconfig").unlink()
        out = run(head.replace(ceiling, ":\n"))
        self.assertEqual(out.returncode, 128)
        self.assertIn("error reading", out.stderr)

    @unittest.skipUnless(sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK), "Darwin only")
    def test_real_profile_denies_network_sibling_home_and_tty(self):
        got = self.real_probes()
        print("real sandbox probes:", " ".join(f"{k}={v}" for k, v in got.items()), file=sys.stderr)
        eperm = str(errno.EPERM)
        expected = {"loopback": eperm, "syslog": eperm, "sibling": eperm, "sibling_data": eperm, "child": eperm,
                    "child_data": eperm, "child_exists_data": "0", "live_home": eperm, "home_data": eperm,
                    "users_data": eperm, "repo": eperm, "work": "0", "libinfo": "0"}
        self.assertEqual({k: got[k] for k in expected}, expected)
        for refused in ("tty", "trustd", "local_cfprefsd"):
            self.assertNotEqual(got[refused], "0", refused)

    @unittest.skipUnless(sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK), "Darwin only")
    def test_real_profile_each_deny_is_what_refuses(self):
        """Drop one deny at a time: the probe it guards must open, or the probe proves nothing."""
        def without(line):
            def change(policy):
                self.assertEqual(policy.count(line), 1)
                return policy.replace(line, "")
            return change

        self.assertEqual(self.real_probes(without(sandbox.NETWORK_DENY))["syslog"], "0")
        opened = self.real_probes(without(sandbox.MACH_DENY))
        self.assertEqual((opened["trustd"], opened["local_cfprefsd"]), ("0", "0"))
        # Default deny already refuses HOME here, so stand in for a base profile that grants it:
        # an allow of HOME right after the import. The HOME deny must still win over it...
        grant = f'(allow file-read* (subpath "{self.home}") (subpath "{sandbox.DATA}{self.home}"))'

        def granted(policy):
            self.assertEqual(policy.count('(import "bsd.sb")'), 1)
            return policy.replace('(import "bsd.sb")', '(import "bsd.sb")\n' + grant)

        eperm = str(errno.EPERM)
        held = self.real_probes(granted)
        self.assertEqual((held["child"], held["child_data"], held["sibling"]), (eperm, eperm, eperm))
        # ...and without it the same grant really opens the HOME child.
        home_deny = next(line for line in sandbox.profile(str(self.private / "root"), [*sandbox.SYSTEM_READ],
                                                          str(self.home)).splitlines()
                         if line.startswith("(deny file-read* file-write* file-test-existence"))
        leaked = self.real_probes(lambda policy: without(home_deny)(granted(policy)))
        # Both spellings: the HOME deny is what holds the data-volume spelling too.
        self.assertEqual((leaked["child"], leaked["child_data"], leaked["sibling"]), ("0", "0", "0"))

    @unittest.skipUnless(sys.platform == "darwin" and os.access("/usr/bin/sandbox-exec", os.X_OK), "Darwin only")
    def test_real_profile_local_lookup_without_the_local_name_filter(self):
        # Measured 2026-12-24 at 7a5323b: with only local-name-prefix removed the forced-local
        # lookup is still refused (1100), so on this host another name class of MACH_DENY covers
        # it and a run cannot show local-name-prefix necessary. The static test keeps it required.
        # If this starts to open, local-name-prefix has become what refuses it.
        partial = sandbox.MACH_DENY.replace(' (local-name-prefix "")', "")
        self.assertNotEqual(partial, sandbox.MACH_DENY)
        got = self.real_probes(lambda policy: policy.replace(sandbox.MACH_DENY, partial))
        print("without local-name-prefix:", got["local_cfprefsd"], got["trustd"], file=sys.stderr)
        self.assertNotEqual(got["local_cfprefsd"], "0")
        self.assertNotEqual(got["trustd"], "0")

if __name__ == "__main__":
    unittest.main()
