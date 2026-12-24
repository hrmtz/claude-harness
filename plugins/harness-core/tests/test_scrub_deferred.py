#!/usr/bin/env python3
"""The CLI writes a tool result row after its PostToolUse hooks return, so the
scrubbers must redact it from a later pass (#450), including payloads and rows
holding lone surrogate escapes (#417).
Run: python3 plugins/harness-core/tests/test_scrub_deferred.py"""
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
sys.path.insert(0, str(HOOKS))
import credential_scrub as cs  # noqa: E402
import credential_value_scrub as vs  # noqa: E402

VALUE = "aB2" * 12  # never a real credential
TEXT = "SERVICE_" + "TOKEN=" + VALUE
CALL = "toolu_fixture"
BOTH = ("credential_value_scrub.sh", "credential_scrub.sh")


def rows(call=CALL, text=TEXT, *, failure=False):
    use = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": call, "input": {"command": "run"}}]}}
    part = {"type": "tool_result", "tool_use_id": call, "content": text}
    if failure:
        part["is_error"] = True
    result = {"type": "user", "message": {"content": [part]},
              "toolUseResult": text if failure else {"stdout": text}}
    return json.dumps(use) + "\n", json.dumps(result) + "\n"


def running_from(home):
    """Whether a process runs a hook copied into home. Only the unique last component
    of home is matched: the parent can hold regex characters or reach Python through
    another spelling (/tmp is /private/tmp on macOS, and the hash scrubber resolves its
    path). LC_ALL=C: pgrep fails on another process's argv that is not valid UTF-8."""
    assert re.fullmatch(r"\w+", home.name), home  # literal as an ERE
    found = subprocess.run(["pgrep", "-f", f"/{home.name}/hooks/"], stdout=subprocess.DEVNULL,
                           env={**os.environ, "LC_ALL": "C"})
    if found.returncode not in (0, 1):  # a signal gives a negative code
        raise RuntimeError(f"pgrep failed with {found.returncode}")
    return found.returncode == 0


class DeferredScrubTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(self.settle)  # cleanups run last-in first-out
        self.home = Path(tmp.name)
        # Hooks run from a copy inside this home, so every pass or follow-up they leave
        # running names this home in its argv and settle() can tell them apart.
        self.hooks = self.home / "hooks"
        shutil.copytree(HOOKS, self.hooks, ignore=shutil.ignore_patterns("__pycache__"))
        (self.home / "lib").symlink_to(HOOKS.parent / "lib")
        self.path = self.home / "sess.jsonl"
        self.state = self.home / ".claude/state/credential_scrub"
        (self.state / "manifest").mkdir(parents=True)
        salt = bytes(range(32))
        (self.state / "salt.bin").write_bytes(salt)
        (self.state / "manifest/test.scrub.json").write_text(json.dumps({
            "format_version": cs.SUPPORTED_FORMAT_VERSION, "algorithm": "sha256-hmac",
            "entries": [{"key": "TEST_KEY", "byte_length": len(VALUE),
                         "hmac": cs.compute_hmac(VALUE.encode(), salt, "sha256-hmac")}]}))

    def hook(self, name, text=TEXT, raw_suffix="", **fields):
        event = {"session_id": "s", "transcript_path": str(self.path), "tool_name": "Bash",
                 "tool_input": {"command": "run"}, "tool_use_id": CALL, **fields}
        if "error" not in fields:
            event.setdefault("tool_response", {"stdout": text + "@@"})
        return self.run_hook(name, event, raw_suffix)

    def run_hook(self, name, event, raw_suffix=""):
        payload = json.dumps(event).replace("@@", raw_suffix)
        result = subprocess.run(["bash", self.hooks / name], input=payload, capture_output=True,
                                text=True, timeout=30, check=True,
                                env={"HOME": str(self.home), "PATH": os.environ["PATH"]})
        self.assertNotIn(VALUE, result.stdout + result.stderr)
        return result.stdout

    def settle(self, timeout=30):
        """Wait for the processes the hooks detached: they write under HOME after the
        hook returns, so removing HOME or the incident log under them races (#477).
        The hook's own process has exited by the time hook() returns."""
        for _ in range(timeout * 20):
            if not running_from(self.home):
                return
            time.sleep(0.05)
        self.fail("a detached scrub pass is still running")

    def forget_incidents(self):
        self.settle()
        (self.state / "incidents.log").unlink(missing_ok=True)

    def incidents(self, expected=1):
        # A late follow-up can finish a line before the current rewrite (#512).
        self.settle()
        log = self.state / "incidents.log"
        self.assertTrue(log.is_file(), "no incident recorded")
        text = log.read_text()
        self.assertTrue(text.endswith("\n"), "incomplete incident record")
        self.assertEqual(text.count("\n"), expected)
        return text

    def test_result_written_after_the_hook_is_redacted(self):
        for name in BOTH:
            with self.subTest(name=name):
                self.forget_incidents()
                use, result = rows()
                # An earlier echo alone must not count as a finished redaction.
                self.path.write_text(json.dumps({"echo": TEXT}) + "\n" + use)
                with self.path.open("a") as writer:  # Codex keeps its handle open.
                    message = self.hook(name)
                    self.assertIn("background pass", message)
                    self.assertNotIn("safe to continue", message)
                    self.assertNotIn(VALUE, self.path.read_text())
                    writer.write(result)
                    writer.flush()
                    self.assertIn("transcript_sanitized=yes", self.incidents())
                    writer.write('{"next":true}\n')
                text = self.path.read_text()
                self.assertNotIn(VALUE, text)
                self.assertEqual(text.count("<REDACTED>"), 3)
                self.assertEqual(json.loads(text.splitlines()[-1]), {"next": True})

    def test_failure_registrations_match_success(self):
        hooks = json.loads((HOOKS / "hooks.json").read_text())["hooks"]
        for name in BOTH:
            with self.subTest(name=name):
                def entries(event):
                    return [(group["matcher"], hook) for group in hooks[event]
                            for hook in group["hooks"] if "hooks/" + name in hook["command"]]
                self.assertEqual(len(entries("PostToolUse")), 1)
                self.assertEqual(entries("PostToolUseFailure"), entries("PostToolUse"))

    def test_failed_tool_error_is_redacted_after_the_hook(self):
        # Claude Code 2.1.352 writes the error twice, after PostToolUseFailure (#556).
        for name in BOTH:
            with self.subTest(name=name):
                self.forget_incidents()
                error = "Exit code 7\napiKey:\n  " + VALUE
                use, result = rows(text=error, failure=True)
                self.path.write_text(use)
                message = self.hook(name, hook_event_name="PostToolUseFailure",
                                    error=error, is_interrupt=False, duration_ms=1)
                self.assertIn("background pass", message)
                self.assertEqual(json.loads(message)["hookSpecificOutput"]["hookEventName"],
                                 "PostToolUseFailure")
                with self.path.open("a") as writer:
                    writer.write(result)
                self.assertIn("transcript_sanitized=yes", self.incidents())
                self.assertEqual(json.loads(self.path.read_text().splitlines()[1]),
                                 json.loads(result.replace(VALUE, "<REDACTED>")))

    def test_clean_failure_leaves_transcript_untouched(self):
        error = "Exit code 7\nordinary failure"
        before = "".join(rows(text=error, failure=True))
        self.path.write_text(before)
        for name in BOTH:
            with self.subTest(name=name):
                self.assertEqual(self.hook(name, hook_event_name="PostToolUseFailure",
                                           error=error, tool_input={"command": TEXT}), "")
                self.assertEqual(self.path.read_text(), before)

    def grok_case(self, failure=False, text=None):
        # Grok 1.0.116 emits a completed update and history row only after the hook returns.
        text = text if text is not None else "apiKey:\n  " + VALUE + "\n"
        root = self.home / ".grok/sessions/work/s"
        (root / "terminal").mkdir(parents=True, exist_ok=True)
        self.path = root / "updates.jsonl"
        history = root / "chat_history.jsonl"
        history.touch()
        event = dict(session_id="s", sessionId="s", transcript_path=str(self.path),
                     transcriptPath=str(self.path), tool_use_id=CALL, toolUseId=CALL)

        def update(**fields):
            return {"method": "session/update", "params": {"sessionId": "s",
                    "update": {"toolCallId": CALL, **fields}}}

        if failure:
            event.update(hook_event_name="PostToolUseFailure", hookEventName="post_tool_use_failure",
                         tool_name="use_tool", error=text)
            extra = root / "events.jsonl"
            extra.write_text(json.dumps(dict(type="mcp_tool_call_completed", success=False,
                                             server_name="local", tool_name="check",
                                             call_id="local__check", error=text)) + "\n")
            raw = {"error": "failed", "message": text}
            displayed = "Tool `local__check` failed. " + text
            prompt = displayed
        else:
            extra = root / "terminal" / (CALL + ".log")
            extra.write_bytes(text.encode())
            prompt = "exit 7\n" + text
            displayed = text
            raw = dict(output=list(text.encode()), output_for_prompt=prompt, exit_code=7,
                       output_file=str(extra), truncated=False)
            event.update(hook_event_name="PostToolUse", hookEventName="post_tool_use",
                         tool_name="run_terminal_command", toolResult=raw, tool_response=raw)
        start = update(sessionUpdate="tool_call", rawInput={"tool_name": "local__check"})
        self.path.write_text(json.dumps(start) + "\n")
        result = update(sessionUpdate="tool_call_update", status="failed" if failure else "completed",
                        content=[{"type": "content", "content": {"type": "text", "text": displayed}}],
                        rawOutput=raw)
        row = {"type": "tool_result", "tool_call_id": CALL, "content": prompt}
        return event, history, extra, result, row

    def test_grok_deferred_shell_copies_keep_writer_and_unrelated_rows(self):
        event, history, log, result, row = self.grok_case()
        del event["tool_response"]  # The toolResult alias is independently usable.
        other = json.dumps({**row, "tool_call_id": "unrelated"}) + "\n"
        history.write_text(other)
        prefix = '{"time":1.00e2,"label":"\\u03b1",'
        original = [p.stat() for p in (self.path, history, log)]
        with self.path.open("a") as writer:
            self.assertIn("background pass", self.run_hook(BOTH[0], event))
            writer.write(prefix + json.dumps(result)[1:] + "\n")
            writer.flush()
            with history.open("a") as out:
                out.write(json.dumps(row) + "\n")
            self.assertIn("transcript_sanitized=yes", self.incidents())
            writer.write('{"next":true}\n')
        lines = self.path.read_text().splitlines()
        self.assertTrue(json.loads(lines[-1])["next"])
        self.assertTrue(lines[1].startswith(prefix))
        self.assertNotIn(VALUE, lines[1])
        saved = json.loads(lines[1])["params"]["update"]["rawOutput"]
        self.assertNotIn(VALUE.encode(), bytes(saved["output"]))
        self.assertEqual(log.read_bytes().rstrip(), bytes(saved["output"]).rstrip())
        self.assertTrue(history.read_text().startswith(other))
        self.assertNotIn(VALUE, history.read_text()[len(other):])
        for before, path in zip(original, (self.path, history, log)):
            self.assertTrue(os.path.samestat(before, path.stat()))
        print("Grok shell copies 5/5, unrelated row 1/1")

    def test_grok_dispatch_error_uses_the_correlated_event(self):
        event, history, events, result, row = self.grok_case(failure=True)
        other = json.loads(events.read_text())
        other.update(server_name="other", call_id="other__check")
        unrelated = json.dumps(other) + "\n"
        events.write_text(unrelated + events.read_text())
        reply = self.run_hook(BOTH[0], event)
        self.assertIn("PostToolUseFailure", reply)
        with self.path.open("a") as writer:
            writer.write(json.dumps(result) + "\n")
        history.write_text(json.dumps(row) + "\n")
        self.assertIn("transcript_sanitized=yes", self.incidents())
        self.assertTrue(events.read_text().startswith(unrelated))
        for text in (self.path.read_text(), history.read_text(), events.read_text()[len(unrelated):]):
            self.assertNotIn(VALUE, text)
            self.assertIn("REDACTED", text)
        print("Grok dispatch paths 3/3")

    def test_grok_ordinary_output_remains_unchanged(self):
        for failure in (False, True):
            event, history, extra, result, row = self.grok_case(failure, "ordinary output")
            with self.path.open("a") as writer:
                writer.write(json.dumps(result) + "\n")
            history.write_text(json.dumps(row) + "\n")
            before = [p.read_bytes() for p in (self.path, history, extra)]
            self.assertEqual(self.run_hook(BOTH[0], event), "")
            self.assertEqual(before, [p.read_bytes() for p in (self.path, history, extra)])
        print("Grok ordinary results 2/2")

    def grok_pair(self):
        event, history, events, result, row = self.grok_case(failure=True)
        original = events.read_bytes()
        events.write_bytes(b"")
        start = json.loads(self.path.read_text())
        with self.path.open("a") as out:
            out.write(json.dumps(result) + "\n")
        history.write_text(json.dumps(row) + "\n")

        def second(complete=True):
            for record in (start, result):
                record["params"]["update"]["toolCallId"] = "second"
            with self.path.open("a") as out:
                out.write(json.dumps(start) + "\n")
                if complete:
                    out.write(json.dumps(result) + "\n")
            if complete:
                with history.open("a") as out:
                    out.write(json.dumps({**row, "tool_call_id": "second"}) + "\n")
            return {**event, "tool_use_id": "second", "toolUseId": "second"}

        def scrub(call):
            info = self.path.stat()
            with mock.patch.dict(os.environ, HOME=str(self.home)):
                return vs.scrub_grok(self.path, call, "s", [info.st_dev, info.st_ino], None)

        return history, events, original, second, scrub

    def test_grok_previous_late_event_cannot_confirm_the_next_call(self):
        history, events, original, second, scrub = self.grok_pair()
        self.assertFalse(scrub(CALL))  # A's completion has not been appended.
        events.write_bytes(original)
        second()
        confirmed = scrub("second")  # Only A's completion is present.
        with events.open("ab") as out:
            out.write(original)
        self.assertFalse(confirmed)
        self.assertEqual(events.read_text().count(VALUE), 1)
        self.assertNotIn(VALUE, self.path.read_text() + history.read_text())
        print("Grok late events 0/2 false confirmations, earlier copy removed 1/1")

    def test_grok_matching_failures_scrub_every_completion(self):
        history, events, original, second, scrub = self.grok_pair()
        second()
        events.write_bytes(original * 2)
        self.assertTrue(scrub("second"))
        self.assertEqual(events.read_text().count("REDACTED"), 2)
        self.assertTrue(scrub(CALL))
        for path in (self.path, history, events):
            self.assertNotIn(VALUE, path.read_text())
        print("Grok two matching completions 2/2, confirmed calls 2/2")

    def test_grok_pending_tool_call_keeps_matching_failure_unconfirmed(self):
        _, events, original, second, scrub = self.grok_pair()
        second(complete=False)
        events.write_bytes(original)
        self.assertFalse(scrub(CALL))
        self.assertNotIn(VALUE, events.read_text())
        print("Grok same-tool call still in flight 1/1 unconfirmed")

    def test_grok_deferred_worker_rechecks_a_missing_completion(self):
        history, events, original, second, scrub = self.grok_pair()
        self.assertFalse(scrub(CALL))
        events.write_bytes(original)
        self.assertIn("background pass", self.run_hook(BOTH[0], second()))
        deadline = time.monotonic() + 5
        while VALUE in events.read_text() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertNotIn(VALUE, events.read_text())
        with events.open("ab") as out:
            out.write(original)
        self.assertIn("transcript_sanitized=yes", self.incidents())
        self.assertEqual(events.read_text().count("REDACTED"), 2)
        self.assertNotIn(VALUE, self.path.read_text() + history.read_text() + events.read_text())
        print("Grok late second event 2/2 scrubbed before confirmation")

    def test_grok_missing_completion_expires_as_unconfirmed(self):
        _, events, original, second, scrub = self.grok_pair()
        self.assertFalse(scrub(CALL))
        events.write_bytes(original)
        program = self.hooks / "credential_value_scrub.py"
        program.write_text(program.read_text().replace("RECHECK_DELAY = 5", "RECHECK_DELAY = 0"))
        self.assertIn("background pass", self.run_hook(BOTH[0], second()))
        self.assertIn("transcript_sanitized=unconfirmed", self.incidents())
        request = self.ready_recheck()
        self.assertIn("FAILED", self.hook(BOTH[0], "clean"))
        self.assertIn("transcript_sanitized=unconfirmed", self.incidents(2).splitlines()[-1])
        self.assertFalse(request.exists())
        self.assertNotIn(VALUE, events.read_text())
        print("Grok unresolved MCP failure notice 1/1")

    def test_grok_recheck_finishes_an_events_only_remainder(self):
        history, events, original, second, scrub = self.grok_pair()
        self.assertFalse(scrub(CALL))
        events.write_bytes(original)
        program = self.hooks / "credential_value_scrub.py"
        program.write_text(program.read_text().replace("RECHECK_DELAY = 5", "RECHECK_DELAY = 0"))
        self.run_hook(BOTH[0], second())
        self.assertIn("transcript_sanitized=unconfirmed", self.incidents())
        request = self.ready_recheck()
        self.assertNotIn(VALUE, request.read_text())
        before = self.path.read_bytes(), history.read_bytes()
        other = (json.dumps({**json.loads(original), "error": "ordinary failure"}) + "\n").encode()
        with events.open("ab") as writer:
            writer.write(original + other)
            writer.flush()
            self.next_session(BOTH[0])
            self.assertTrue(os.path.samestat(os.fstat(writer.fileno()), events.stat()))
        self.assertFalse(request.exists())
        self.assertIn("transcript_sanitized=yes", self.incidents(2).splitlines()[-1])
        self.assertEqual(before, (self.path.read_bytes(), history.read_bytes()))
        self.assertTrue(events.read_bytes().endswith(other))
        self.assertNotIn(VALUE, events.read_text())
        self.assertEqual(events.read_text().count("REDACTED"), 2)
        self.assertNotIn("FAILED", self.hook(BOTH[0], "clean"))
        print("Grok late recheck 2/2 events clean, stale notices 0/1")

    def test_grok_events_only_recheck_requires_every_matching_completion(self):
        _, events, original, second, scrub = self.grok_pair()
        second()
        self.assertFalse(scrub("second"))
        self.assertFalse(scrub(CALL))
        events.write_bytes(original)
        self.assertFalse(scrub(CALL))
        self.assertNotIn(VALUE, events.read_text())
        with events.open("ab") as writer:
            writer.write(original)
        self.assertTrue(scrub("second"))
        self.assertNotIn(VALUE, events.read_text())
        self.assertTrue(scrub(CALL))
        self.assertEqual(events.read_text().count("REDACTED"), 2)
        print("Grok events-only recheck 2/2 late rows, missing confirmations 0/1")

    def test_grok_event_append_during_redaction_requires_another_pass(self):
        _, events, original, _, scrub = self.grok_pair()
        events.write_bytes(original)
        write = os.pwrite

        def append(fd, data, offset):
            if os.path.samestat(os.fstat(fd), events.stat()):
                with events.open("ab") as out:
                    out.write(original)
            return write(fd, data, offset)

        with mock.patch.object(os, "pwrite", side_effect=append):
            self.assertFalse(scrub(CALL))
        self.assertEqual(events.read_text().count("REDACTED"), 1)
        self.assertEqual(events.read_text().count(VALUE), 1)
        print("Grok event log growth 0/1 false confirmations")

    def test_grok_ambiguous_mcp_event_never_claims_success(self):
        event, history, events, result, row = self.grok_case(failure=True)
        original = events.read_bytes() * 2
        events.write_bytes(original)
        with self.path.open("a") as writer:
            writer.write(json.dumps(result) + "\n")
        history.write_text(json.dumps(row) + "\n")
        self.assertIn("background pass", self.run_hook(BOTH[0], event))
        self.assertIn("transcript_sanitized=unconfirmed", self.incidents())
        self.assertNotIn(VALUE, events.read_text())
        self.assertEqual(events.read_text().count("REDACTED"), 2)
        self.assertNotIn(VALUE, self.path.read_text() + history.read_text())
        self.assertIn("FAILED", self.hook(BOTH[0], "clean"))
        print("Grok unmatched count unconfirmed 1/1, duplicate copies removed 2/2")

    def test_grok_does_not_write_a_linked_terminal_log(self):
        event, history, log, result, row = self.grok_case()
        outside = self.home / "outside"
        log.rename(outside)
        log.symlink_to(outside)
        original = outside.read_bytes()
        with self.path.open("a") as writer:
            writer.write(json.dumps(result) + "\n")
        history.write_text(json.dumps(row) + "\n")
        self.assertIn("background pass", self.run_hook(BOTH[0], event))
        self.assertIn("transcript_sanitized=unconfirmed", self.incidents())
        self.assertEqual(outside.read_bytes(), original)
        self.assertNotIn(VALUE, self.path.read_text() + history.read_text())
        print("Grok linked output refused 1/1")

    def test_grok_recheck_handles_incomplete_update_and_camel_case_event(self):
        event, history, events, result, row = self.grok_case(failure=True)
        for field in ("session_id", "transcript_path", "tool_use_id", "hook_event_name"):
            del event[field]
        program = self.hooks / "credential_value_scrub.py"
        program.write_text(program.read_text().replace("RESULT_TIMEOUT = 600", "RESULT_TIMEOUT = 0"))
        encoded = json.dumps(result)
        with self.path.open("a") as writer:
            writer.write(encoded[:-2])
            writer.flush()
            before = self.path.read_bytes()
            reply = self.run_hook(BOTH[0], event)
            self.assertIn("PostToolUseFailure", reply)
            self.assertIn("transcript_sanitized=unconfirmed", self.incidents())
            self.assertEqual(before, self.path.read_bytes())
            request = self.ready_recheck()
            self.assertNotIn(VALUE, request.read_text())
            writer.write(encoded[-2:] + "\n")
        history.write_text(json.dumps(row) + "\n")
        self.next_session(BOTH[0])
        self.assertFalse(request.exists())
        for path in (self.path, history, events):
            self.assertNotIn(VALUE, path.read_text())
        print("Grok partial row untouched 1/1, one-shot recheck 3/3")

    def test_grok_inconsistent_hook_and_missing_transcript_fail_visibly(self):
        event, history, log, _, _ = self.grok_case()
        before = [p.read_bytes() for p in (self.path, history, log)]
        for fields in (dict(toolUseId="other"), dict(sessionId="other"),
                       dict(tool_response={"output": []}), dict(transcriptPath=str(history))):
            self.assertIn("scan FAILED", self.run_hook(BOTH[0], {**event, **fields}))
        self.assertEqual(before, [p.read_bytes() for p in (self.path, history, log)])
        failure = dict(hookEventName="post_tool_use_failure", error=TEXT,
                       transcriptPath=str(self.home / "missing.jsonl"))
        reply = self.run_hook(BOTH[0], failure)
        self.assertIn("scan FAILED", reply)
        self.assertIn("PostToolUseFailure", reply)
        self.assertFalse((self.state / "incidents.log").exists())
        print("Grok conflicting aliases 4/4, missing transcript 1/1")

    def test_grok_linked_directory_and_failed_readback(self):
        _, _, log, _, _ = self.grok_case()
        before = log.read_bytes()
        with mock.patch.dict(os.environ, HOME=str(self.home)):
            with vs.regular_file(log, write=True, private=True) as stream, \
                    mock.patch.object(os, "pwrite", side_effect=lambda fd, data, off: len(data)):
                with self.assertRaises(OSError):
                    vs.grok_write(stream, log, 0, before, b"changed")
            target = self.home / "other"
            log.parent.rename(target)
            log.parent.symlink_to(target, target_is_directory=True)
            with self.assertRaises(OSError), vs.regular_file(log, write=True, private=True):
                self.fail("opened a linked terminal directory")
            self.assertEqual((target / log.name).read_bytes(), before)
        print("Grok failed write detected 1/1, linked directory refused 1/1")

    def test_grok_inconsistent_terminal_copies_are_unconfirmed(self):
        event, history, log, result, row = self.grok_case()
        result["params"]["update"]["rawOutput"] = {"output": 123}
        with self.path.open("a") as writer:
            writer.write(json.dumps(result) + "\n")
        history.write_text(json.dumps(row) + "\n")
        before = [p.read_bytes() for p in (self.path, history, log)]
        self.assertIn("background pass", self.run_hook(BOTH[0], event))
        self.assertIn("transcript_sanitized=unconfirmed", self.incidents())
        self.assertEqual(before, [p.read_bytes() for p in (self.path, history, log)])
        print("Grok invalid byte array 1/1, unchanged files 3/3")

    def kimi_failure(self, text):
        # Kimi 2.10.2 writes the error before PostToolUseFailure and omits the path.
        self.path = self.home / ".kimi-code/sessions/work/s/agents/main/wire.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return {"hook_event_name": "PostToolUseFailure", "tool_name": "Bash",
                "session_id": "s", "tool_call_id": CALL, "tool_input": {"command": "run"},
                "error": {"code": "failure", "message": text, "retryable": False}}

    @staticmethod
    def kimi_row(text, call=CALL, failed=True):
        return json.dumps({"type": "context.append_loop_event", "agentId": "main",
                           "event": {"type": "tool.result", "toolCallId": call,
                                     "result": {"output": text, "isError": failed}}}) + "\n"

    def test_kimi_failure_scrubs_only_the_failed_call_and_preserves_the_writer(self):
        error = "Exit code 7\napiKey:\n  " + VALUE
        event = self.kimi_failure(error)
        other = self.kimi_row(error, "another") + self.kimi_row(error, failed=False)
        tail = self.kimi_row(error).rstrip()[:-2]
        for name in BOTH:
            with self.subTest(name=name):
                self.forget_incidents()
                self.path.write_text(other + self.kimi_row(error) + tail)
                original = self.path.stat()
                with self.path.open("a") as writer:
                    reply = json.loads(self.run_hook(name, event))["hookSpecificOutput"]
                    self.assertEqual(reply["hookEventName"], "PostToolUseFailure")
                    self.assertIn("transcript_sanitized=yes", self.incidents())
                    writer.write("}}\n")
                self.assertTrue(os.path.samestat(original, self.path.stat()))
                self.assertEqual(original.st_size + 3, self.path.stat().st_size)
                data = self.path.read_text()
                self.assertTrue(data.startswith(other) and data.endswith(tail + "}}\n"))
                self.assertEqual(json.loads(data.splitlines()[2]),
                                 json.loads(self.kimi_row(error.replace(VALUE, "<REDACTED>"))))

    def test_kimi_second_scrubber_confirms_only_the_expected_output(self):
        event = self.kimi_failure(TEXT)
        for order in (BOTH, BOTH[::-1]):
            with self.subTest(order=order):
                self.forget_incidents()
                self.path.write_text(self.kimi_row(TEXT))
                for name in order:
                    message = self.run_hook(name, event)
                    self.assertIn("PostToolUseFailure", message)
                    self.assertNotIn("FAILED", message)
                self.assertEqual(self.incidents(2).count("transcript_sanitized=yes"), 2)
                self.assertNotIn(VALUE, self.path.read_text())
                other = self.kimi_row("different <REDACTED> output")
                self.path.write_text(other)
                self.assertIn("FAILED", self.run_hook(order[1], event))
                self.assertEqual(self.path.read_text(), other)

    def test_kimi_failure_requires_matching_session_and_call(self):
        event = self.kimi_failure(TEXT)
        before = self.kimi_row(TEXT)
        self.path.write_text(before)
        for name in BOTH:
            for override in ({"tool_call_id": "another"}, {"tool_call_id": ""},
                             {"session_id": "other", "transcript_path": str(self.path)}):
                with self.subTest(name=name, fields=list(override)):
                    reply = self.run_hook(name, {**event, **override})
                    self.assertIn("FAILED", reply)
                    self.assertEqual(self.path.read_text(), before)
        self.assertFalse(list((self.state / "deferred").glob("*")))

    def test_kimi_readback_and_concurrent_append(self):
        self.kimi_failure(TEXT)
        replacement = TEXT.replace(VALUE, "<REDACTED>")
        # A rewrite must preserve the exact spelling of unrelated JSON fields.
        prefix = '{"time":1.00e2,"label":"\\u03b1",'
        before = prefix + self.kimi_row(TEXT)[1:]
        self.path.write_text(before)
        args = self.path, ("s", CALL), TEXT, replacement
        pwrite = os.pwrite

        def writer(fd, data, offset):
            with self.path.open("a") as other:
                other.write(self.kimi_row("concurrent", "other"))
            return pwrite(fd, data, offset)

        with mock.patch.dict(os.environ, KIMI_CODE_HOME=str(self.home / ".kimi-code")):
            with mock.patch.object(os, "pwrite", side_effect=lambda fd, data, off: len(data)):
                with self.assertRaises(ValueError):
                    vs.scrub_kimi(*args)
            self.assertEqual(self.path.read_text(), before)
            with mock.patch.object(os, "pwrite", side_effect=writer):
                self.assertEqual(vs.scrub_kimi(*args), 1)
        rows = self.path.read_text().splitlines()
        self.assertEqual(rows[0].rstrip(), before.replace(VALUE, "<REDACTED>").rstrip())
        self.assertEqual(rows[1:], [self.kimi_row("concurrent", "other").rstrip()])

    def test_kimi_incomplete_or_ambiguous_result_is_not_confirmed(self):
        event = self.kimi_failure(TEXT)
        partial = self.kimi_row(TEXT).rstrip()[:-1]
        self.path.write_text(partial)
        for name in BOTH:
            self.assertIn("FAILED", self.run_hook(name, event))
            self.assertEqual(self.path.read_text(), partial)
        duplicate = self.home / ".kimi-code/sessions/other/s/agents/main/wire.jsonl"
        duplicate.parent.mkdir(parents=True)
        duplicate.write_text(self.kimi_row(TEXT))
        for name in BOTH:
            self.assertIn("FAILED", self.run_hook(name, event))
            self.assertEqual(duplicate.read_text(), self.kimi_row(TEXT))
            self.assertEqual(self.path.read_text(), partial)

    def test_kimi_failure_keeps_tool_output_in_the_value_scan(self):
        # A synthetic pattern-only match. The registry contains only VALUE.
        other = VALUE[::-1]
        self.assertNotEqual(other, VALUE)
        output = "apiKey:\n  " + other
        event = self.kimi_failure("ordinary failure")
        before = self.kimi_row("ordinary failure")
        self.path.write_text(before)
        for extra in (output, {"text": output}):
            with self.subTest(output_type=type(extra).__name__):
                reply = self.run_hook("credential_value_scrub.sh", {**event, "tool_output": extra})
                self.assertIn("PostToolUseFailure", reply)
                self.assertIn("FAILED", reply)  # The match is absent from the wire result.
                self.assertNotIn(other, reply)
                self.assertEqual(self.path.read_text(), before)
        # A clean tool_output must not hide the multiline error either.
        event = self.kimi_failure(output)
        self.path.write_text(self.kimi_row(output))
        reply = self.run_hook("credential_value_scrub.sh", {**event, "tool_output": "ordinary"})
        self.assertIn("PostToolUseFailure", reply)
        self.assertNotIn("FAILED", reply)
        self.assertNotIn(other, self.path.read_text())

    def test_kimi_ordinary_failure_ignores_unrelated_fields(self):
        event = self.kimi_failure("ordinary failure")
        event["error"]["code"] = TEXT
        event["tool_input"]["command"] = TEXT
        before = self.kimi_row(TEXT)
        self.path.write_text(before)
        for name in BOTH:
            with self.subTest(name=name):
                self.assertEqual(self.run_hook(name, event), "")
                self.assertEqual(self.path.read_text(), before)

    def test_failure_shares_registry_warning_with_success(self):
        self.path.touch()
        (self.state / "salt.bin").unlink()
        message = self.hook("credential_scrub.sh", hook_event_name="PostToolUseFailure",
                            error="ordinary failure")
        reply = json.loads(message)["hookSpecificOutput"]
        self.assertEqual(reply["hookEventName"], "PostToolUseFailure")
        self.assertIn("no salt", reply["additionalContext"])
        (self.state / "salt.bin").write_bytes(os.urandom(32))
        (self.state / "manifest/test.scrub.json").unlink()
        self.assertEqual(self.hook("credential_scrub.sh"), "")
        log = (self.state.parent / "hook_logs/hooks.log").read_text()
        self.assertIn("no salt", log)
        self.assertIn("no manifests", log)

    def test_subagent_cannot_consume_the_main_registry_warning(self):
        self.path.touch()
        (self.state / "salt.bin").unlink()
        for fields in ({"agent_id": "agent-a"}, {}, {"agent_id": "agent-b"}):
            with self.subTest(**fields):
                self.assertIn("no salt", self.hook("credential_scrub.sh", **fields))
                self.assertEqual(self.hook("credential_scrub.sh", **fields), "")
        self.assertEqual(self.incidents(expected=3).count("no salt"), 3)
        self.assertEqual((self.state.parent / "hook_logs/hooks.log").read_text().count("no salt"), 6)

    def test_deferred_registry_loss_still_redacts_known_match(self):
        (self.state / "salt.bin").unlink()
        self.path.write_text("".join(rows()))
        job = dict(transcript=str(self.path), call_id=CALL, session_id="s",
                   literals=[VALUE], key_names=["TEST_KEY"])
        result = subprocess.run([sys.executable, self.hooks / "credential_scrub.py", "--deferred"],
                                input=json.dumps(job), text=True, capture_output=True, check=True,
                                env={"HOME": str(self.home), "PATH": os.environ["PATH"]}, timeout=10)
        self.assertIn("no salt", result.stdout)
        self.assertNotIn(VALUE, result.stdout + result.stderr)
        self.assertNotIn(VALUE, self.path.read_text())
        self.assertIn("no salt", (self.state.parent / "hook_logs/hooks.log").read_text())
        self.assertEqual(self.hook("credential_scrub.sh"), "")

    def test_detached_pass_cannot_consume_the_visible_warning(self):
        use, result = rows()
        self.path.write_text(use)
        self.assertIn("background pass", self.hook("credential_scrub.sh"))
        (self.state / "salt.bin").unlink()
        with self.path.open("a") as writer:
            writer.write(result)
        self.settle()
        self.assertNotIn(VALUE, self.path.read_text())
        self.assertIn("no salt", (self.state.parent / "hook_logs/hooks.log").read_text())
        self.assertIn("no salt", self.hook("credential_scrub.sh"))
        self.assertEqual(self.hook("credential_scrub.sh"), "")

    def test_both_scrubbers_confirm_the_same_result(self):
        use, result = rows()
        self.path.write_text(use)
        for name in BOTH:
            self.assertIn("background pass", self.hook(name))
        with self.path.open("a") as writer:
            writer.write(result)
        self.assertEqual(self.incidents(expected=2).count("transcript_sanitized=yes"), 2)
        self.assertEqual(self.hook("credential_value_scrub.sh", "clean"), "")
        self.assertNotIn(VALUE, self.path.read_text())

    def test_result_already_written_is_redacted_at_once(self):
        for name in BOTH:
            with self.subTest(name=name):
                self.path.write_text("".join(rows()))
                self.assertIn("sanitized", self.hook(name))
                self.assertNotIn(VALUE, self.path.read_text())

    def test_half_written_result_is_left_for_the_deferred_pass(self):
        row = json.dumps({"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": CALL, "output": TEXT}}) + "\n"
        cut = row.index(VALUE) + 18
        for name in BOTH:
            with self.subTest(name=name):
                self.forget_incidents()
                self.path.write_text(json.dumps({"echo": TEXT}) + "\n" + row[:cut])
                with self.path.open("a") as writer:
                    self.assertIn("background pass", self.hook(name))
                    self.assertTrue(self.path.read_text().endswith(row[:cut]))
                    writer.write(row[cut:])
                self.assertIn("transcript_sanitized=yes", self.incidents())
                echo, result = map(json.loads, self.path.read_text().splitlines())
                clean = TEXT.replace(VALUE, "<REDACTED>")
                self.assertEqual((echo["echo"], result["payload"]["output"]), (clean, clean))

    def test_complete_last_row_without_a_newline_is_redacted(self):
        for name in BOTH:
            for call in (CALL, None):
                with self.subTest(name=name, call=call):
                    self.path.write_text(json.dumps({"echo": TEXT}) + "\n" + rows()[1].rstrip())
                    self.assertIn("sanitized", self.hook(name, tool_use_id=call))
                    self.assertNotIn(VALUE, self.path.read_text())

    def test_match_in_an_unfinished_last_row_is_not_confirmed(self):
        tail = '{"echo": "' + TEXT
        for name in BOTH:
            with self.subTest(name=name):
                self.path.write_text("".join(rows()) + tail)
                self.assertNotIn("sanitized", self.hook(name))
                done, last = self.path.read_text().rsplit("\n", 1)
                self.assertNotIn(VALUE, done)
                self.assertEqual(last, tail)

    def fail_deferred_pass(self):
        use, result = rows(text="the value was stored elsewhere")
        self.path.write_text(use)
        self.hook("credential_value_scrub.sh")
        with self.path.open("a") as writer:
            writer.write(result)
        self.assertIn("transcript_sanitized=unconfirmed", self.incidents())

    def test_failed_deferred_pass_is_reported_once(self):
        long = self.home / ("\u4e00" * 50) / ("\u4e00" * 50) / "sess.jsonl"
        long.parent.mkdir(parents=True)
        for self.path in (self.path, long):
            with self.subTest(path=len(str(self.path))):
                self.forget_incidents()
                self.fail_deferred_pass()
                self.assertIn("FAILED", self.hook("credential_value_scrub.sh", "clean"))
                self.assertEqual(self.hook("credential_value_scrub.sh", "clean"), "")

    def test_unwritable_state_still_records_the_incident(self):
        (self.state / "deferred").write_text("not a directory")
        self.fail_deferred_pass()

    def test_another_result_in_the_same_row_cannot_confirm(self):
        def part(call, text):
            return {"type": "tool_result", "tool_use_id": call, "content": text}
        for name in BOTH:
            for own, expected in (("stored elsewhere", "unconfirmed"), (TEXT, "yes")):
                with self.subTest(name=name, expected=expected):
                    self.forget_incidents()
                    # A real call id is never reused with another outcome.
                    shutil.rmtree(self.state / "deferred", ignore_errors=True)
                    self.path.write_text(rows()[0])
                    self.hook(name)
                    with self.path.open("a") as writer:
                        writer.write(json.dumps({"message": {"content": [
                            part(CALL, own), part("toolu_other", TEXT)]}}) + "\n")
                    self.assertIn("transcript_sanitized=" + expected, self.incidents())
                    self.assertNotIn(VALUE, self.path.read_text())

    def test_structured_copy_counts_as_the_result(self):
        row = {"message": {"content": [{"type": "tool_result", "tool_use_id": CALL,
                                        "content": "file updated"}]},
               "toolUseResult": {"originalFile": TEXT}}
        for name in BOTH:
            with self.subTest(name=name):
                self.path.write_text(json.dumps(row) + "\n")
                self.assertIn("sanitized", self.hook(name))
                self.assertNotIn(VALUE, self.path.read_text())

    def test_tool_use_id_in_both_payload_and_row(self):
        for name in BOTH:
            with self.subTest(name=name):
                self.forget_incidents()
                use, result = rows()
                self.path.write_text(use)
                reply = self.hook(name, tool_use_id="", toolUseId=CALL)
                with self.path.open("a") as out:
                    out.write(result.replace("tool_use_id", "toolUseId"))
                self.assertIn("background pass", reply)
                self.assertIn("transcript_sanitized=yes", self.incidents())
                self.assertNotIn(VALUE, self.path.read_text())

    def test_hard_linked_transcript_keeps_both_names_scrubbed(self):
        self.path.touch()
        backup = self.home / "linked.jsonl"
        os.link(self.path, backup)
        for name in BOTH:
            with self.subTest(name=name):
                self.path.write_text("".join(rows()))
                self.assertIn("sanitized", self.hook(name))
                self.assertTrue(self.path.samefile(backup))
                self.assertNotIn(VALUE, backup.read_text())

    def saved_result(self, target, preview="preview", call=CALL):
        return {"type": "tool_result", "tool_use_id": call, "content": (
            f"<persisted-output>\nOutput too large (28KB). Full output saved to: {target}\n\n"
            f"Preview (first 2KB):\n{preview}\n</persisted-output>")}

    def test_saved_result_belongs_to_just_one_call(self):
        directory = self.home / "sess/tool-results"
        directory.mkdir(parents=True)
        target, other = directory / "one.txt", directory / "two.txt"
        other.write_text(TEXT)
        row = json.dumps({"message": {"content": [
            self.saved_result(target), self.saved_result(other, call="other")]}}) + "\n"
        for name in BOTH:
            for late in (False, True):
                with self.subTest(name=name, late=late):
                    self.forget_incidents()
                    target.write_text("plain\n" + TEXT)
                    before = target.stat()
                    self.path.write_text(rows()[0] + ("" if late else row))
                    reply = self.hook(name, TEXT if late else "preview", session_id="sess")
                    if late:
                        with self.path.open("a") as out:
                            out.write(row)
                        self.assertIn("background pass", reply)
                    else:
                        self.assertIn("sanitized", reply)
                    self.assertIn("transcript_sanitized=yes", self.incidents())
                    self.assertTrue(os.path.samestat(before, target.stat()))
                    self.assertEqual(before.st_size, target.stat().st_size)
                    self.assertNotIn(VALUE, target.read_text())
                    self.assertIn("<REDACTED>", target.read_text())
                    self.assertEqual(other.read_text(), TEXT)

    def test_only_payload_names_file_and_only_file_contains_match(self):
        target = self.home / "sess/tool-results/output.txt"
        target.parent.mkdir(parents=True)
        for name in BOTH:
            with self.subTest(name=name):
                target.write_text("apiKey:\n  " + VALUE)
                self.path.write_text(rows(text="Output saved")[1])
                reply = self.hook(name, session_id="sess",
                                  tool_response={"persistedOutputPath": str(target)})
                self.assertIn("sanitized", reply)
                self.assertNotIn(VALUE, target.read_text())

    def test_subagent_payload_is_scrubbed_before_the_row_arrives(self):
        target = self.home / "sess/tool-results/output.txt"
        target.parent.mkdir(parents=True)
        self.path.touch()
        child = self.home / "sess/subagents/agent-a1.jsonl"
        child.parent.mkdir()
        for name in BOTH:
            with self.subTest(name=name):
                self.forget_incidents()
                target.write_text(TEXT)
                child.write_text(rows()[0])
                reply = self.hook(name, session_id="sess", agent_id="a1",
                                  tool_response={"persistedOutputPath": str(target)})
                self.assertIn("background pass", reply)
                for _ in range(100):
                    if VALUE not in target.read_text():
                        break
                    time.sleep(0.05)
                with child.open("a") as out:
                    out.write(json.dumps(self.saved_result(target)) + "\n")
                self.assertNotIn(VALUE, target.read_text())
                self.assertIn("transcript_sanitized=yes", self.incidents())
                self.assertEqual(self.path.read_bytes(), b"")

    def test_unsafe_saved_outputs_never_confirm_a_redacted_preview(self):
        directory = self.home / "sess/tool-results"
        directory.mkdir(parents=True)
        other = self.home / "other/tool-results/data.txt"
        other.parent.mkdir(parents=True)
        other.write_text(TEXT)
        link, hard, fifo = (directory / name for name in ("link", "hard", "pipe"))
        link.symlink_to(other)
        original = self.home / "original"
        original.write_text(TEXT)
        os.link(original, hard)
        os.mkfifo(fifo)
        paths = [other, link, hard, fifo, directory / "../../other/tool-results/data.txt"]
        for target in paths:
            for name in BOTH:
                with self.subTest(name=name, target=target.name):
                    self.path.write_text(json.dumps(self.saved_result(target, TEXT)) + "\n")
                    self.assertNotIn("sanitized", self.hook(name, session_id="sess"))
                    self.assertNotIn(VALUE, self.path.read_text())
                    self.assertEqual(other.read_text(), TEXT)
                    self.assertEqual(original.read_text(), TEXT)
        for ancestor in (directory, directory.parent):
            ancestor.rename(ancestor.with_name("old"))
            ancestor.symlink_to(other.parent if ancestor == directory else other.parent.parent)
            for name in BOTH:
                with self.subTest(name=name, ancestor=ancestor.name):
                    self.path.write_text(json.dumps(self.saved_result(directory / other.name, TEXT)) + "\n")
                    self.assertNotIn("sanitized", self.hook(name, session_id="sess"))
                    self.assertNotIn(VALUE, self.path.read_text())
                    self.assertEqual(other.read_text(), TEXT)

    def test_only_the_result_row_can_confirm(self):
        notes = ("the value is stored elsewhere", "an older <REDACTED> value",
                 "<persisted-output>\nsaved to a file, preview: " + TEXT)
        for name in BOTH:
            for note in notes:
                with self.subTest(name=name, note=note[:20]):
                    self.forget_incidents()
                    use, result = rows(text=note)
                    self.path.write_text(use)
                    self.assertIn("background pass", self.hook(name))
                    with self.path.open("a") as writer:
                        writer.write(json.dumps({"echo": TEXT}) + "\n"
                                     + result.replace("<persisted", "\\u003cpersisted"))
                    self.assertIn("transcript_sanitized=unconfirmed", self.incidents())
                    self.assertNotIn(VALUE, self.path.read_text())
                    # The same holds when the row is there before the hook runs.
                    self.path.write_text(json.dumps({"echo": TEXT}) + "\n" + use + result)
                    self.assertNotIn("sanitized", self.hook(name))
                    self.assertNotIn(VALUE, self.path.read_text())

    def test_killed_deferred_pass_is_reported(self):
        self.path.write_text(rows()[0])
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"]}
        subprocess.run([sys.executable, HOOKS / "credential_value_scrub.py", "--pending",
                        CALL, self.path], env=env)
        self.assertEqual(self.hook("credential_value_scrub.sh", "clean"), "")
        state, = (self.state / "deferred").iterdir()
        os.utime(state, (time.time() - 900,) * 2)
        self.assertIn("FAILED", self.hook("credential_value_scrub.sh", "clean"))
        self.assertEqual(self.hook("credential_value_scrub.sh", "clean"), "")

    def ready_recheck(self):
        requests = list((self.state / "deferred").glob("*.retry"))
        self.assertEqual(len(requests), 1)
        request, = requests
        os.utime(request, (time.time() - 10,) * 2)
        return request

    def time_out(self, *names):
        program = self.hooks / "credential_value_scrub.py"
        timeout = 2 if len(names) > 1 else 0
        program.write_text(program.read_text().replace("RESULT_TIMEOUT = 600", f"RESULT_TIMEOUT = {timeout}"))
        self.path.write_text(rows()[0])
        for name in names:
            self.assertIn("background pass", self.hook(name, session_id="sess"))
        self.assertEqual(self.incidents(len(names)).count("transcript_sanitized=unconfirmed"), len(names))
        request = self.ready_recheck()
        self.assertEqual(request.stat().st_mode & 0o777, 0o600)
        job = json.loads(request.read_text())
        self.assertEqual((job["session_id"], job["transcript"], job["call_id"]),
                         ("sess", str(self.path), CALL))
        self.assertNotIn(VALUE, request.read_text())
        return request

    def next_session(self, name):
        other = self.home / "other.jsonl"
        other.write_text("".join(rows()))
        self.hook(name, "clean", session_id="other", transcript_path=str(other))
        self.settle()
        self.assertEqual(other.read_text(), "".join(rows()))

    def test_next_hook_in_another_session_rechecks_only_the_missing_result(self):
        for name, trigger in zip(BOTH, reversed(BOTH)):
            with self.subTest(name=name):
                self.forget_incidents()
                request = self.time_out(name)
                with self.path.open("a") as out:
                    out.write(rows(call="unrelated")[1] + rows(text=TEXT + " \ud800")[1])
                self.next_session(trigger)
                self.assertFalse(request.exists())
                self.assertIn("transcript_sanitized=yes", self.incidents(2).splitlines()[-1])
                _, unrelated, own = self.path.read_text().splitlines()
                self.assertIn(VALUE, unrelated)
                self.assertNotIn(VALUE, own)
                self.assertIn("<REDACTED>", own)
                self.next_session(name)
                self.assertNotIn(VALUE, self.incidents(2))

    def test_value_only_recheck_requires_a_mask_in_the_same_result(self):
        masked = self.kimi_row(TEXT.replace(VALUE, "<REDACTED>"), failed=False)
        ordinary = self.kimi_row("ordinary", failed=False)
        metadata = json.loads(ordinary)
        metadata["event"]["result"]["note"] = "<REDACTED>"
        target = self.home / "sess/tool-results/full.txt"
        target.parent.mkdir(parents=True)
        target.write_text("stored elsewhere")
        for case, row in (
                ("masked", masked), ("replaced", masked), ("unmarked", ordinary),
                ("metadata", json.dumps(metadata) + "\n"),
                ("other-call", self.kimi_row("<REDACTED>", "other", failed=False)),
                ("preview", json.dumps(self.saved_result(target, "<REDACTED>")) + "\n")):
            with self.subTest(case=case):
                self.forget_incidents()
                request = self.time_out(BOTH[0])
                if case == "replaced":
                    self.path.rename(self.home / "original.jsonl")
                with self.path.open("a") as out:
                    out.write(row)
                before = self.path.read_bytes()
                self.next_session(BOTH[0])
                self.assertFalse(request.exists())
                last = self.incidents(2).splitlines()[-1]
                expected = "confirmed" if case == "masked" else "FAILED"
                self.assertIn("one-shot recheck " + expected, last)
                self.assertEqual(request.with_suffix(".value").read_text(),
                                 "done" if case == "masked" else "failed")
                self.assertEqual(self.path.read_bytes(), before)

    def test_late_file_rechecked_once_even_with_concurrent_hooks(self):
        from concurrent.futures import ThreadPoolExecutor

        target = self.home / "sess/tool-results/late.txt"
        target.parent.mkdir(parents=True)
        self.path.write_text(rows(text="clean preview")[1])
        for name in BOTH:
            reply = self.hook(name, session_id="sess", tool_response={"persistedOutputPath": str(target)})
            self.assertIn("scan FAILED", reply)
        self.settle()
        request, = (self.state / "deferred").glob("*.retry")
        os.utime(request, None)
        self.next_session(BOTH[1])
        self.assertTrue(request.exists(), "a parallel hook consumed the fresh request")
        self.assertFalse((self.state / "incidents.log").exists())
        target.write_text(TEXT)
        self.ready_recheck()
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(self.hook, name, "clean", session_id="sess", tool_use_id="next")
                       for name in BOTH]
            for future in futures:
                future.result()
        incidents = self.incidents()
        self.assertEqual(incidents.count("one-shot recheck"), 1)
        self.assertIn("transcript_sanitized=yes", incidents)
        self.assertNotIn(VALUE, target.read_text())
        self.assertFalse(list((self.state / "deferred").glob("*.retry")))

    def test_timed_out_call_can_later_name_a_saved_file(self):
        for name in BOTH:
            with self.subTest(name=name):
                self.forget_incidents()
                self.time_out(name)
                target = self.home / "sess/tool-results/output.txt"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(TEXT)
                with self.path.open("a") as out:
                    out.write(json.dumps(self.saved_result(target)) + "\n")
                self.next_session(name)
                self.assertIn("transcript_sanitized=yes", self.incidents(2))
                self.assertNotIn(VALUE, target.read_text())

    def test_redacting_preview_cannot_confirm_a_missing_file(self):
        for name in BOTH:
            with self.subTest(name=name):
                target = self.home / "sess/tool-results" / (name + ".txt")
                target.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self.saved_result(target, TEXT)) + "\n")
                reply = self.hook(name, session_id="sess")
                self.assertNotIn(VALUE, self.path.read_text())
                self.assertNotIn("sanitized", reply)
                target.write_text(TEXT)
                self.ready_recheck()
                self.next_session(name)
                self.assertNotIn(VALUE, target.read_text())

    def test_recheck_is_terminal_for_missing_expired_or_replaced_transcript(self):
        for reason in ("missing", "expired", "replaced", "interrupted", "found"):
            with self.subTest(reason=reason):
                self.forget_incidents()
                request = self.time_out(*BOTH)
                if reason == "expired":
                    os.utime(request, (time.time() - 86401,) * 2)
                if reason == "replaced":
                    self.path.rename(self.home / "original.jsonl")
                if reason == "interrupted":
                    request = request.rename(request.with_suffix(".checking"))
                if reason != "missing":
                    with self.path.open("a") as out:
                        out.write(rows()[1])
                self.next_session(BOTH[0])
                self.assertFalse(request.exists())
                if reason == "missing":
                    with self.path.open("a") as out:
                        out.write(rows()[1])
                self.next_session(BOTH[1])
                last = self.incidents(3).splitlines()[-1]
                self.assertNotIn(VALUE, last)
                if reason == "found":
                    self.assertIn("transcript_sanitized=yes", last)
                    self.assertNotIn(VALUE, self.path.read_text())
                else:
                    self.assertIn("FAILED", last)
                    if reason in ("expired", "interrupted"):
                        self.assertIn(reason, last)
                    self.assertIn("transcript_sanitized=unconfirmed", last)
                    self.assertIn(VALUE, self.path.read_text())

    def test_hash_rewrite_failure_is_not_silent(self):
        real = self.home / "real.jsonl"
        real.write_text("".join(rows()))
        self.path.symlink_to(real)
        self.assertIn("FAILED", self.hook("credential_scrub.sh"))

    def slow_scan(self, text, **fields):
        use, result = rows(text=text, failure=True)
        self.path.write_text(use)
        tools = self.home / "bin"
        tools.mkdir()
        grep = tools / "grep"
        # BSD grep switches to recursive search if its executable name starts with r.
        grep.write_text('#!/bin/sh\n[ "$2" != -f ] || sleep 8\nPATH="${PATH#*:}" exec grep "$@"\n')
        grep.chmod(0o700)
        with mock.patch.object(vs, "STATE_DIR", self.state / "deferred"):
            vs.write_state(self.path, "earlier", "value", "failed")
        with mock.patch.dict(os.environ, PATH=f"{tools}{os.pathsep}{os.environ['PATH']}"):
            start = time.monotonic()
            message = self.hook("credential_value_scrub.sh", hook_event_name="PostToolUseFailure",
                                error=text, **fields)
            elapsed = time.monotonic() - start
        with self.path.open("a") as writer:
            writer.write(result)
        self.assertGreaterEqual(elapsed, 7)
        self.assertLess(elapsed, 10)
        reply = json.loads(message)["hookSpecificOutput"]
        self.assertEqual(reply["hookEventName"], "PostToolUseFailure")
        self.assertIn("earlier", reply["additionalContext"])
        self.assertIn("scan FAILED", reply["additionalContext"])
        self.assertIn("may remain", reply["additionalContext"])
        self.assertNotIn("sanitized", message)

    def test_slow_scan_reports_no_matches_once(self):
        row = "api_key = settings.api_key\n"
        self.addCleanup(os.umask, os.umask(0o022))
        self.slow_scan(row * (1024 * 1024 // len(row)))
        self.settle(timeout=120)
        notice = self.hook("credential_value_scrub.sh", "clean")
        self.assertIn("finished and found no matches", notice)
        self.assertNotIn("redaction", notice)
        self.assertNotIn("FAILED", notice)
        self.assertFalse(self.hook("credential_value_scrub.sh", "clean"))
        log = self.state.parent / "hook_logs/hooks.log"
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_slow_scan_cannot_clear_a_missing_saved_output(self):
        target = self.home / "sess/tool-results/late.txt"
        self.slow_scan("clean preview", session_id="sess",
                       tool_response={"persistedOutputPath": str(target)})
        self.settle()
        self.assertNotIn("found no matches", self.hook("credential_value_scrub.sh", "clean"))

    def test_slow_scan_cannot_clear_a_saved_output_without_a_call_id(self):
        target = self.home / "sess/tool-results/output.txt"
        target.parent.mkdir(parents=True)
        target.write_text(TEXT)
        self.slow_scan("clean preview", session_id="sess", tool_use_id=None,
                       tool_response={"persistedOutputPath": str(target)})
        self.settle()
        self.assertNotIn("found no matches", self.hook("credential_value_scrub.sh", "clean"))
        self.assertEqual(target.read_text(), TEXT)

    def test_slow_scan_warns_and_still_redacts_the_late_result(self):
        self.slow_scan(TEXT)
        self.assertIn("transcript_sanitized=yes", self.incidents())
        self.assertNotIn(VALUE, self.path.read_text())
        notice = self.hook("credential_value_scrub.sh", "clean")
        self.assertIn("confirmed an in-place redaction", notice)
        self.assertNotIn("found no matches", notice)
        self.assertFalse(self.hook("credential_value_scrub.sh", "clean"))

    def test_stopped_scan_creates_private_log(self):
        worker = mock.Mock(returncode=1)
        worker.communicate.return_value = (b"", b"")
        log = self.state.parent / "hook_logs/hooks.log"
        log.parent.mkdir()
        self.addCleanup(os.umask, os.umask(0o022))
        with mock.patch.dict(os.environ, HOME=str(self.home)), \
                mock.patch.object(vs, "STATE_DIR", self.state / "deferred"):
            vs.finish_slow_scan(worker, self.path, full_output=True)
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        self.assertIn("background scan stopped", log.read_text())

    def test_missing_transcript_never_scrubs_another_session(self):
        self.path = self.home / ".claude/projects/p/a.jsonl"
        self.path.parent.mkdir(parents=True)
        other = self.path.with_name("b.jsonl")
        original = "".join(rows()).encode()
        for name in BOTH:
            with self.subTest(name=name):
                self.path.unlink(missing_ok=True)
                other.write_bytes(original)
                reply = self.hook(name, session_id="a")
                self.assertTrue(other.read_bytes() == original, "rewrote session B")
                self.assertIn("scan FAILED", reply)
                self.assertNotIn("sanitized", reply)

                # The same match must be redacted once A exists, even if B is newer.
                self.path.write_bytes(original)
                os.utime(self.path, (1, 1))
                self.assertIn("sanitized", self.hook(name, session_id="a"))
                self.assertNotIn(VALUE, self.path.read_text())
                self.assertTrue(other.read_bytes() == original, "rewrote session B")

    def test_subagent_transcript(self):
        self.path.write_text("{}\n")
        child = self.home / "sess/subagents/agent-a1.jsonl"
        child.parent.mkdir(parents=True)
        for name in BOTH:
            with self.subTest(name=name):
                child.write_text("".join(rows()))
                self.assertIn("sanitized", self.hook(name, agent_id="a1"))
                self.assertNotIn(VALUE, child.read_text())

    def test_lone_surrogates_do_not_skip_the_scan_or_break_utf8(self):
        for name in BOTH:
            for suffix in ("\\ud800", "\\udc80", "\\ud83d\\ude00", "\\\\ud800"):
                with self.subTest(name=name, suffix=suffix):
                    self.path.write_text("".join(rows()).replace(VALUE, VALUE + " " + suffix))
                    self.assertIn("sanitized", self.hook(name, raw_suffix=" " + suffix))
                    data = self.path.read_bytes().decode("utf-8")
                    self.assertNotIn(VALUE, data)
                    self.assertEqual(json.loads(data.splitlines()[1])["toolUseResult"]["stdout"],
                                     TEXT.replace(VALUE, "<REDACTED> ") + json.loads(f'"{suffix}"'))

    def test_settle_sees_only_this_fixture(self):
        sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
        def start(*argv):
            child = subprocess.Popen(sleeper + list(argv))
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
            return child
        # Not ours: a process of this checkout, and argv that is not valid UTF-8.
        start(str(HOOKS / "lib.sh"), b"\xff\xfe")
        base = self.home / "a[b+c"
        base.mkdir()
        (self.home / "alias").symlink_to(base)
        for parent in (base, self.home / "alias"):
            with self.subTest(parent=parent.name):
                home = Path(tempfile.mkdtemp(dir=parent))
                self.assertFalse(running_from(home))
                # The hash scrubber's passes name the resolved path.
                child = start(str(home.resolve() / "hooks/credential_scrub.py"))
                self.assertTrue(running_from(home))
                child.kill()
                child.wait()
                self.assertFalse(running_from(home))

    def test_settle_does_not_take_a_failed_pgrep_for_none_left(self):
        fake = self.home / "bin"
        fake.mkdir()
        for body in ("kill -TERM $$", "exit 2", "exit 3"):
            with self.subTest(body=body):
                (fake / "pgrep").write_text("#!/bin/sh\n" + body + "\n")
                (fake / "pgrep").chmod(0o700)
                path = f"{fake}{os.pathsep}{os.environ['PATH']}"
                with mock.patch.dict(os.environ, {"PATH": path}), \
                        self.assertRaisesRegex(RuntimeError, "pgrep failed"):
                    running_from(self.home)

    def test_result_row_shapes(self):
        for row, expected in (
                ({"payload": {"type": "function_call_output", "call_id": "c"}}, True),
                ({"payload": {"type": "function_call", "call_id": "c"}}, False),
                ({"event": {"type": "tool.result", "toolCallId": "c"}}, True),
                ({"event": {"type": "tool.call", "toolCallId": "c"}}, False),
                ({"type": "tool_result", "tool_call_id": "c"}, True),
                ({"type": "tool_result", "toolUseId": "c"}, True),
                ({"type": "tool_result", "toolUseId": "other", "content": "c"}, False),
                ({"type": "tool_result", "tool_call_id": "other", "content": "c"}, False)):
            with self.subTest(row=row):
                self.path.write_text(json.dumps(row) + "\n")
                self.assertEqual(bool(vs.find_result(self.path, "c")[0]), expected)

    def test_hash_rewrite_never_breaks_a_row(self):
        digits = b"123456789012345678"
        # A bare number stays and is reported; every string is still redacted.
        self.path.write_bytes(b'{"n":' + digits + b',"s":"' + digits + b'"}\n'
                              b'{"s":"' + digits + b'"}\n')
        with self.assertRaises(ValueError):
            cs.redact_jsonl(self.path, [digits])
        self.assertEqual([json.loads(row) for row in self.path.read_bytes().splitlines()],
                         [{"n": int(digits), "s": "<REDACTED>"}, {"s": "<REDACTED>"}])
        # Keys keep their name, so two of them cannot collapse into one.
        for key in (digits, b"\\u0031" + digits[1:]):
            self.path.write_bytes(b'{"' + key + b'":1,"<REDACTED>":2}\n')
            with self.assertRaises(ValueError):
                cs.redact_jsonl(self.path, [digits])
            self.assertEqual(json.loads(self.path.read_bytes()),
                             {digits.decode(): 1, "<REDACTED>": 2})

    def test_hash_rewrite_takes_the_longest_literal_first(self):
        short = b"q7Z" * 5
        self.path.write_bytes(b'{"a":"' + short + b'-suffix","b":"' + short + b'"}\n')
        self.assertEqual(cs.redact_jsonl(self.path, [short, short + b"-suffix"]), 1)
        self.assertEqual(json.loads(self.path.read_bytes()),
                         {"a": "<REDACTED>", "b": "<REDACTED>"})

    def test_hash_rewrite_decodes_every_escape_spelling(self):
        literal = b"FiX7&/a+ZQ" * 3
        for escapes in ({b"&": b"\\u0026", b"/": b"\\/"}, {b"+": b"\\u002B"}, {}):
            with self.subTest(escapes=escapes):
                spelled = literal
                for char, escape in escapes.items():
                    spelled = spelled.replace(char, escape)
                self.path.write_bytes(b'{"a":"' + literal + b'"}\n{"b":"x\\n' + spelled + b'"}\n')
                self.assertEqual(cs.redact_jsonl(self.path, [literal]), 2)
                self.assertEqual([json.loads(row) for row in self.path.read_bytes().splitlines()],
                                 [{"a": "<REDACTED>"}, {"b": "x\n<REDACTED>"}])


if __name__ == "__main__":
    unittest.main()
