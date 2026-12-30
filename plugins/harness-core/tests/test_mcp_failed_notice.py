"""Offline Claude MCP cache and hook contracts. No server or real transcript."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


PLUGIN = Path(__file__).resolve().parents[1]
HOOK = PLUGIN / "hooks/mcp_failed_notice.py"


class FailedNotice(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        base = "Library/Caches" if sys.platform == "darwin" else ".cache"
        self.project = self.home / base / "claude-cli-nodejs/-work"
        self.env = {"PATH": os.environ["PATH"], "HOME": tmp.name, "CLAUDE_PLUGIN_ROOT": str(PLUGIN)}

    def log(self, server, *events, session="s1", second=1):
        directory = self.project / f"mcp-logs-{server}"
        directory.mkdir(parents=True, exist_ok=True)
        minute, second = divmod(second, 60)
        stamp = f"2026-12-30T01:{minute:02d}:{second:02d}"
        path = directory / (stamp.replace(":", "-") + "-000Z.jsonl")
        with path.open("w") as stream:
            for index, event in enumerate(events):
                row = {"sessionId": session, "cwd": "/work",
                       "timestamp": f"{stamp}.{index:03d}Z"}
                if event and event != "error-only":
                    row["event"] = event
                if event == "server_stderr":
                    row["outputOffset"] = 0
                field = "error" if event in ("dial_failed", "server_stderr", "error-only") else "debug"
                row[field] = "private text dial_failed"
                stream.write(json.dumps(row) + "\n")
        return path

    def notice(self, source="compact", session="s1", command=None, **env):
        event = "UserPromptSubmit" if source is None else "SessionStart"
        payload = {"hook_event_name": event, "session_id": session, "cwd": "/work",
                   "transcript_path": str(self.home / f".claude/projects/-work/{session}.jsonl")}
        if source is None:
            payload["prompt"] = "private prompt"
        else:
            payload["source"] = source
        result = subprocess.run(command or [sys.executable, "-B", str(HOOK)],
                                input=json.dumps(payload), text=True, capture_output=True,
                                env={**self.env, **env}, cwd=self.home, timeout=3)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        if not result.stdout:
            return ""
        output = json.loads(result.stdout)
        self.assertEqual(list(output), ["hookSpecificOutput"])
        context = output["hookSpecificOutput"]
        self.assertEqual(context["hookEventName"], event)
        self.assertNotIn("private", result.stdout)
        return context["additionalContext"]

    def test_only_matching_failures_and_registered_fallback(self):
        for name in ("capacity-oracle", "headroom", "unsafe\nname", "x`cmd`"):
            self.log(name, "dial_start", None, None, "dial_failed")
        self.log("unrelated", "dial_start", "dial_failed", session="s2")
        self.log("capacity-oracle", "dial_start", session="s2", second=2)
        lines = self.notice().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("`capacity-oracle`", lines[0])
        self.assertIn("`capacity-oracle headroom`", lines[0])
        self.assertIn("`headroom`", lines[1])
        self.assertNotIn("capacity-oracle", lines[1])
        for line in lines:
            self.assertIn("earlier in this session", line)
            self.assertIn("owner once", line)
            self.assertIn("/mcp", line)
            self.assertIn("this pane", line)

    def test_only_dial_events_change_the_outcome(self):
        failed = ("dial_start", "server_stderr", "dial_failed")
        for events, notify in (
            (failed, True),
            (failed + ("dial_start", "server_stderr"), False),
            (failed + failed, True),
            (("dial_start", "error-only", "dial_failed", "dial_start"), False),
            (failed + ("server_stderr", "error-only"), True),
            (failed + ("dial_unknown",), False),
        ):
            with self.subTest(events=events):
                self.log("capacity-oracle", *events)
                self.assertEqual(bool(self.notice()), notify)

    def test_later_dial_clears_failure_in_same_or_new_file(self):
        self.log("headroom", "dial_start", "dial_failed", "dial_start", None)
        self.log("other", "dial_start", "dial_failed")
        self.log("other", "dial_start", None, second=2)
        self.assertEqual(self.notice(), "")
        self.log("other", "dial_start", None, "dial_failed", second=3)
        self.assertIn("`other`", self.notice("resume"))

    def test_one_prompt_notice_per_session_and_each_compact_or_resume(self):
        self.log("headroom", "dial_start", "dial_failed")
        self.log("other", "dial_start", "dial_failed", session="s2")
        self.assertEqual(self.notice("startup"), "")
        self.assertEqual(self.notice("clear"), "")
        self.assertTrue(self.notice(None))
        self.assertEqual(self.notice(None), "")
        self.assertTrue(self.notice(None, session="s2"))
        for source in ("compact", "compact", "resume"):
            self.assertTrue(self.notice(source))
        self.assertEqual(self.notice(None), "")

    def test_late_log_on_second_prompt_notifies_once(self):
        self.assertEqual(self.notice(None), "")
        markers = list((self.home / ".claude/state").glob("mcp-first-*"))
        self.assertEqual(len(markers), 1)
        self.assertEqual(markers[0].read_bytes(), b"")
        self.assertNotIn("s1", markers[0].name)
        self.log("capacity-oracle", "dial_start", "server_stderr", "dial_failed")
        self.assertEqual(self.notice(None).count("capacity-oracle headroom"), 1)
        self.assertEqual(markers[0].read_bytes(), b"notified\n")
        self.assertEqual(self.notice(None), "")
        self.assertTrue(self.notice())

    def test_one_last_check_after_ten_minutes_then_close(self):
        self.assertEqual(self.notice(None), "")
        marker, = (self.home / ".claude/state").glob("mcp-first-*")
        early = int(time.time()) - 300
        os.utime(marker, (early, early))
        self.assertEqual(self.notice(None), "")
        self.assertEqual(marker.stat().st_mtime, early)
        old = time.time() - 601
        os.utime(marker, (old, old))
        self.assertEqual(self.notice(None), "")
        self.assertEqual(marker.read_bytes(), b"closed\n")
        self.log("headroom", "dial_start", "dial_failed")
        self.assertEqual(self.notice(None), "")
        self.assertTrue(self.notice("resume"))
        self.assertTrue(self.notice("compact"))

    def aged_marker(self):
        self.assertEqual(self.notice(None), "")
        marker, = (self.home / ".claude/state").glob("mcp-first-*")
        old = time.time() - 601
        os.utime(marker, (old, old))
        return marker

    def test_final_prompt_check_can_still_report_after_ten_minutes(self):
        marker = self.aged_marker()
        self.log("headroom", "dial_start", "dial_failed")
        self.assertTrue(self.notice(None))
        self.assertEqual(marker.read_bytes(), b"notified\n")
        self.assertEqual(self.notice(None), "")

    def test_unreadable_cache_and_timeout_retry_on_the_next_prompt(self):
        marker = self.aged_marker()
        self.log("capacity-oracle", "dial_start", "server_stderr", "dial_failed")
        # Interrupt the actual scan without depending on chmod privileges or CPU speed.
        script = """
import os, runpy, signal, sys
sys.path.insert(0, os.path.dirname(sys.argv[1]))
def interrupt(event, args):
    if event == "os.scandir" and str(args[0]) == sys.argv[2]:
        if sys.argv[3] == "denied":
            raise PermissionError
        signal.raise_signal(signal.SIGALRM)
sys.addaudithook(interrupt)
runpy.run_path(sys.argv[1], run_name="__main__")
"""
        for attempt, fault in enumerate(("denied", "alarm"), 1):
            command = [sys.executable, "-B", "-c", script, str(HOOK), str(self.project), fault]
            self.assertEqual(self.notice(None, command=command), "")
            self.assertEqual(marker.read_text(), f"{attempt}\n")
        self.assertIn("capacity-oracle headroom", self.notice(None))
        self.assertEqual(marker.read_bytes(), b"notified\n")
        self.assertEqual(self.notice(None), "")

    def test_complete_retry_can_close_without_a_failure(self):
        marker = self.aged_marker()
        path = self.log("capacity-oracle", "dial_start")
        with path.open("a") as stream:
            stream.write("{\n")
        self.assertEqual(self.notice(None), "")
        self.assertEqual(marker.read_bytes(), b"1\n")
        self.log("capacity-oracle", "dial_start")
        self.assertEqual(self.notice(None), "")
        self.assertEqual(marker.read_bytes(), b"closed\n")

    def test_three_incomplete_final_checks_stop_only_prompt_scans(self):
        marker = self.aged_marker()
        self.log("capacity-oracle", "dial_start", "dial_failed")
        huge = self.log("capacity-oracle", "dial_start", second=2)
        with huge.open("ab") as stream:
            stream.truncate(512 * 1024 * 1024)
        for status in (b"1\n", b"2\n", b"closed\n"):
            self.assertEqual(self.notice(None), "")
            self.assertEqual(self.notice("compact"), "")
            self.assertEqual(marker.read_bytes(), status)
        self.log("capacity-oracle", "dial_start", "server_stderr", "dial_failed", second=2)
        self.assertEqual(self.notice(None), "")
        self.assertTrue(self.notice("compact"))
        self.assertTrue(self.notice("resume"))

    def test_old_failure_behind_seventy_foreign_sessions(self):
        old = self.log("capacity-oracle", "dial_start", "server_stderr", "dial_failed")
        for second in range(2, 72):
            self.log("capacity-oracle", "dial_start", "dial_failed", session=f"s{second}", second=second)
        self.assertIn("capacity-oracle headroom", self.notice(None))
        self.assertEqual(self.notice(session="absent"), "")
        self.log("capacity-oracle", "dial_start", second=72)
        old.touch()  # Discovery uses Claude's timestamped filename, not mtime.
        self.assertEqual(self.notice("resume"), "")

    def test_invalid_inputs_are_silent(self):
        for data in (b"{", b"[]", b"{}", b'{"session_id":false}', b"x" * (9 * 1024 * 1024)):
            result = subprocess.run([sys.executable, "-B", str(HOOK)], input=data, env=self.env,
                                    cwd=self.home, capture_output=True, timeout=3)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
        self.assertFalse((self.home / ".claude/state").exists())

    def test_ambiguous_cache_never_revives_an_older_failure(self):
        for name in ("broken", "huge", "unknown", "pipe", "link"):
            self.log(name, "dial_start", "dial_failed")
        damaged = self.log("broken", "dial_start", "dial_failed", second=2)
        with damaged.open("a") as stream:
            stream.write('{"event":')
        huge = self.log("huge", "dial_start", "dial_failed", second=2)
        with huge.open("ab") as stream:
            stream.truncate(512 * 1024 * 1024)
        self.log("unknown", "dial_start", "dial_failed", "dial_changed_format", second=2)
        os.mkfifo(self.project / "mcp-logs-pipe/2026-12-30T01-00-02-000Z.jsonl")
        target = self.project / "mcp-logs-link/2026-12-30T01-00-01-000Z.jsonl"
        (self.project / "mcp-logs-link/2026-12-30T01-00-02-000Z.jsonl").symlink_to(target)
        self.assertEqual(self.notice(), "")
        self.log("valid", "dial_start", "dial_failed")
        self.assertIn("`valid`", self.notice())

    def test_manifest_and_non_claude_hosts(self):
        self.log("headroom", "dial_start", "dial_failed")
        manifest = json.loads((PLUGIN / "hooks/hooks.json").read_text())["hooks"]
        entries = [(event, group.get("matcher"), hook) for event, groups in manifest.items()
                   for group in groups for hook in group["hooks"] if HOOK.name in hook["command"]]
        self.assertEqual(len(entries), 2)
        self.assertEqual({(event, matcher) for event, matcher, _ in entries},
                         {("UserPromptSubmit", None), ("SessionStart", "^(compact|resume)$")})
        for event, _, hook in entries:
            self.assertEqual(hook["timeout"], 1)
            source = None if event == "UserPromptSubmit" else "compact"
            command = ["/bin/bash", "-c", hook["command"]]
            for host in ({"PLUGIN_ROOT": str(PLUGIN)}, {"HARNESS_CHASSIS": "codex"}):
                self.assertEqual(self.notice(source, command=command, **host), "")
            self.assertTrue(self.notice(source, command=command))


if __name__ == "__main__":
    unittest.main()
