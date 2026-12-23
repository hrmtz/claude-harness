#!/usr/bin/env python3
"""#386: every scanner inside bash_command_guard.sh fails closed.

Each scanner is broken on its own (a stand-in tool first on PATH that fails only
for that scanner and runs the real tool otherwise) and the guard must refuse
(rc 2, "<scanner> failed; refusing tool execution"). The positive control runs
the same command with the real tools and must allow it, so a test that denies
everything cannot pass. Commands are classified, never executed.
"""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
GUARD = HOOKS / "bash_command_guard.sh"
BASH = shutil.which("bash")

# Python scanners: unique text in the heredoc -> (scanner name in the refusal,
# a command that reaches the scanner and is allowed when it works).
PY_SCANNERS = {
    "def inspect_systemctl": ("execution-output classification", "pgrep -f worker_a"),
    "import yaml": ("sops exec-env target classification", "ls sops-notes"),
    "UPLOAD_FILE_OPTS = ": ("body-file path scan", "ls"),
    "NAME = re.compile": ("symlink target scan", "ls"),
}
# Ways a scanner fails: crash on a syntax error, exit 0 with no output,
# an exit code the guard does not assign, interpreter missing.
PY_MODES = {
    "syntax": 'printf "%s\\n)\\n" "$script" | "$REAL" "$@"; exit $?',
    "silent": "exit 0",
    "code3": "exit 3",
    "missing": "exit 127",
    "hang": "exec sleep 30",  # the 5s hook kill would let the tool run
}


def write_exe(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


class GuardScannerFailClosed(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.shim = self.tmp / "shim"
        self.shim.mkdir()
        # The guard writes hook logs under $HOME: keep them out of the owner's account.
        self.home = self.tmp / "home"
        self.home.mkdir()

    def run_guard(self, command, cwd=None, payload=None, agy_env=False, extra_env=None):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("GROK_") and k not in ("ANTIGRAVITY_CONVERSATION_ID", "HARNESS_CHASSIS")}
        env.update(PATH=f"{self.shim}:{env['PATH']}", HOME=str(self.home), HISTFILE="/dev/null")
        env.update(extra_env or {})
        if agy_env:
            env["ANTIGRAVITY_CONVERSATION_ID"] = "runtime"
        if payload is None:
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        # Own session, so anything the guard leaves running can be found.
        # Output goes to files: a leftover holding a pipe would make the run
        # wait for it, and it would be gone by the time ps looks.
        with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
            proc = subprocess.Popen(
                [BASH, str(GUARD)], stdin=subprocess.PIPE, stdout=out, stderr=err,
                text=True, env=env, cwd=cwd or self.tmp, start_new_session=True,
            )
            proc.communicate(payload, timeout=60)
            self.last_pgid = proc.pid
            out.seek(0)
            err.seek(0)
            return subprocess.CompletedProcess(proc.args, proc.returncode, out.read(), err.read())

    @staticmethod
    def live_session_processes(sid):
        # A Linux thread group leader can be a zombie while other threads run.
        flags = "-AL" if sys.platform == "linux" else "-A"
        ps = subprocess.run(["ps", flags, "-o", "pid=,stat=,comm="],
                            capture_output=True, text=True, check=True).stdout
        found = {}
        for line in ps.splitlines():
            pid, details = line.split(None, 1)
            if details.startswith("Z"):  # PID 1 may never reap an exited orphan.
                continue
            pid = int(pid)
            try:
                if os.getsid(pid) == sid:  # macOS ps cannot show session IDs.
                    found[pid] = details
            except ProcessLookupError:
                pass
        return found

    def assert_no_strays(self):
        # The guard body and watchdog run in separate groups in the same session.
        for _ in range(5):  # Allow killed helpers to finish exiting.
            left = self.live_session_processes(self.last_pgid)
            if not left:
                return
            time.sleep(0.05)
        self.fail(f"processes left in the guard's session: {left}")

    def assert_allowed(self, command, cwd=None):
        r = self.run_guard(command, cwd)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, ""), r.stderr[-300:])

    def assert_refused(self, command, scanner, cwd=None):
        r = self.run_guard(command, cwd)
        self.assertEqual(r.returncode, 2, (r.stdout[-300:], r.stderr[-300:]))
        self.assertIn(f"{scanner} failed; refusing tool execution", r.stderr)

    def break_python(self, marker, mode):
        # Fails only when the piped script is the target scanner.
        write_exe(self.shim / "python3", f'''REAL="{sys.executable}"
script=$(cat)
case "$script" in
*"{marker}"*) {PY_MODES[mode]} ;;
esac
printf '%s\\n' "$script" | exec "$REAL" "$@"''')

    def test_python_scanners(self):
        for marker, (scanner, command) in PY_SCANNERS.items():
            self.assert_allowed(command)  # positive control, real python
            for mode in PY_MODES:
                with self.subTest(scanner=scanner, mode=mode):
                    self.break_python(marker, mode)
                    self.assert_refused(command, scanner)
            (self.shim / "python3").unlink()

    def test_heredoc_reaches_every_python_scanner(self):
        command = "cat <<'EOF'\nhi\nEOF"
        self.assert_allowed(command)
        for marker, (scanner, _) in PY_SCANNERS.items():
            with self.subTest(scanner=scanner):
                self.break_python(marker, "silent")
                self.assert_refused(command, scanner)

    def test_symlink_classifier(self):
        # A template target passes the scanner's name filter and is allowed by
        # the classifier (rc 11); a broken classifier must not read as allowed.
        (self.tmp / "a").mkdir()
        (self.tmp / "a" / ".env.example").write_text("KEY=\n")
        (self.tmp / "notes").symlink_to(self.tmp / "a" / ".env.example")
        command = "wc -l notes"
        self.assert_allowed(command)
        for code in ("1", "2", "127"):
            with self.subTest(code=code):
                write_exe(self.shim / "bash", f'''case "$1" in
*credential_file_read_guard.sh) exit {code} ;;
esac
exec "{BASH}" "$@"''')
                self.assert_refused(command, "symlink target classification")

    def test_text_tools(self):
        # perl/sed/grep feed or decide the pattern rules; any of them failing refuses.
        cases = [
            ("perl", "message scrub", "git commit -m 'notes'"),
            ("sed", "de-obfuscation pass", "ls"),
            ("grep", "pattern match", "ls"),
        ]
        for tool, scanner, command in cases:
            real = shutil.which(tool)
            if not real:
                continue
            self.assert_allowed(command)
            for body in ("exit 2", "exit 127"):
                with self.subTest(tool=tool, body=body):
                    write_exe(self.shim / tool, body)
                    self.assert_refused(command, scanner)
            (self.shim / tool).unlink()

    def test_scanner_hang_refuses_before_hook_timeout(self):
        for marker, (scanner, command) in PY_SCANNERS.items():
            with self.subTest(scanner=scanner):
                self.break_python(marker, "hang")
                start = time.monotonic()
                self.assert_refused(command, scanner)
                self.assertLess(time.monotonic() - start, 4.5)
                self.assert_no_strays()

    def test_pattern_grep_hang(self):
        # guard_match's grep -qE has no step deadline; the overall one catches it.
        real_grep = shutil.which("grep")
        write_exe(self.shim / "grep", f'case "$1" in -qE) exec sleep 30 ;; esac\nexec "{real_grep}" "$@"')
        start = time.monotonic()
        r = self.run_guard("ls")
        self.assertEqual(r.returncode, 2, (r.stdout[-200:], r.stderr[-200:]))
        self.assertIn("run timed out", r.stderr)
        self.assertNotIn("Killed", r.stderr)
        self.assertLess(time.monotonic() - start, 4.8)
        self.assert_no_strays()

    def test_any_helper_hang(self):
        # Every external tool the guard runs; any of them hanging must refuse
        # before the 5s hook kill and leave nothing behind.
        # date only runs in hook_log, which only runs when a rule matches.
        denied = "cat ." + "env"
        for tool in ("dirname", "head", "wc", "jq", "perl", "sed", "grep", "date"):
            if not shutil.which(tool):
                continue
            with self.subTest(tool=tool):
                write_exe(self.shim / tool, "exec sleep 30")
                start = time.monotonic()
                r = self.run_guard(denied if tool == "date" else "ls")
                self.assertEqual(r.returncode, 2, (tool, r.stdout[-200:], r.stderr[-200:]))
                self.assertIn("refusing tool execution", r.stderr)
                self.assertLess(time.monotonic() - start, 4.8)
                self.assert_no_strays()
                (self.shim / tool).unlink()

    def test_inner_run_status_is_normalised(self):
        # The guard body dying with a status other than 0/2 (killed here, 137)
        # must refuse, not read as a non-blocking hook error.
        write_exe(self.shim / "dirname", "kill -KILL $PPID")
        r = self.run_guard("ls")
        self.assertEqual(r.returncode, 2, (r.stdout[-200:], r.stderr[-200:]))
        self.assertIn("refusing tool execution", r.stderr)
        self.assert_no_strays()

    def test_watchdog_leaves_nothing_running(self):
        # Fast steps (the common case) must take their sleeper down too.
        for command in ("ls", "pgrep -f worker_a", "cat <<'EOF'\nhi\nEOF"):
            with self.subTest(command=command):
                self.assert_allowed(command)
                self.assert_no_strays()

    def test_residue_check_catches_only_live_sleepers(self):
        with subprocess.Popen(["/bin/sleep", "30"], start_new_session=True) as sleeper:
            self.last_pgid = sleeper.pid
            try:
                with self.assertRaisesRegex(AssertionError, rf"\b{sleeper.pid}\b"):
                    self.assert_no_strays()
            finally:
                sleeper.kill()
            # Leave the child unreaped until the context manager exits.
            self.assert_no_strays()

    def test_path_sleep_cannot_disarm_the_timers(self):
        # Timers use /bin/sleep: a failing or hanging sleep on PATH changes
        # nothing. (Replacing /bin itself is out of scope.)
        marker, (scanner, command) = next(iter(PY_SCANNERS.items()))
        for body in ("exit 127", "exec /bin/sleep 30"):
            with self.subTest(sleep=body):
                write_exe(self.shim / "sleep", body)
                start = time.monotonic()
                self.assert_allowed(command)
                self.assertLess(time.monotonic() - start, 2)
                self.assert_no_strays()
                self.break_python(marker, "hang")
                start = time.monotonic()
                self.assert_refused(command, scanner)
                self.assertLess(time.monotonic() - start, 4.5)
                self.assert_no_strays()
                (self.shim / "python3").unlink()

    def test_killed_hook_leaves_no_body(self):
        # The hook runner kills the outer group; the body runs in another
        # group and must still be gone by the deadline.
        real_grep = shutil.which("grep")
        write_exe(self.shim / "grep", f'case "$1" in -qE) exec sleep 30 ;; esac\nexec "{real_grep}" "$@"')
        env = {k: v for k, v in os.environ.items() if not k.startswith("GROK_")}
        env.update(PATH=f"{self.shim}:{env['PATH']}", HOME=str(self.home), HISTFILE="/dev/null")
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})
        with tempfile.TemporaryFile() as out:
            proc = subprocess.Popen([BASH, str(GUARD)], stdin=subprocess.PIPE, stdout=out,
                                    stderr=out, env=env, cwd=self.tmp, start_new_session=True)
            proc.stdin.write(payload.encode())
            proc.stdin.close()
            time.sleep(1)
            others = [pid for pid in self.live_session_processes(proc.pid) if os.getpgid(pid) != proc.pid]
            self.assertTrue(others, "body should run in its own process group")
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        self.last_pgid = proc.pid
        deadline = time.monotonic() + 5
        while self.live_session_processes(proc.pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assert_no_strays()

    def test_scanners_share_one_deadline(self):
        # Each scanner stays under its own 2s cap; together they would pass the
        # 5s hook kill. The shared deadline refuses first.
        write_exe(self.shim / "python3", f'''REAL="{sys.executable}"
script=$(cat)
case "$script" in
*"UPLOAD_FILE_OPTS = "*|*"NAME = re.compile"*) sleep 1.9 ;;
esac
printf '%s\\n' "$script" | exec "$REAL" "$@"''')
        # SECONDS is whole seconds, so which step hits the deadline varies.
        start = time.monotonic()
        r = self.run_guard("ls")
        self.assertEqual(r.returncode, 2, (r.stdout[-300:], r.stderr[-300:]))
        # A step that outlives its kill (the shim's own sleep) is caught by the
        # overall deadline instead; either refusal is correct.
        self.assertIn("refusing tool execution", r.stderr)
        self.assertLess(time.monotonic() - start, 4.5)
        self.assert_no_strays()

    def test_body_file_read_hang(self):
        body = self.tmp / "body.md"
        body.write_text("notes\n")
        real_grep = shutil.which("grep")
        write_exe(self.shim / "grep", f'case "$1" in -Iq) exec sleep 30 ;; esac\nexec "{real_grep}" "$@"')
        start = time.monotonic()
        self.assert_refused(f"gh issue create --title t --body-file {body}", "body-file read")
        self.assertLess(time.monotonic() - start, 4.5)
        self.assert_no_strays()

    def test_body_file_reader(self):
        # Value-shaped body: denied with real tools. A reader that fails or
        # reads nothing must refuse, not skip the file.
        body = self.tmp / "body.md"
        body.write_text("notes\npostgresql://admin" + ":" + "Zq8xLm2Pv9Tr" + "@db.internal/x\n")
        command = f"gh issue create --title t --body-file {body}"
        r = self.run_guard(command)
        self.assertEqual(r.returncode, 0)
        self.assertIn('"deny"', r.stdout)
        real_head, real_grep = shutil.which("head"), shutil.which("grep")
        cases = [
            ("head", f'case "$*" in *"{body}"*) exit 2 ;; esac\nexec "{real_head}" "$@"'),
            ("head", f'case "$*" in *"{body}"*) exit 0 ;; esac\nexec "{real_head}" "$@"'),
            ("grep", f'case "$1" in -Iq) exit 2 ;; esac\nexec "{real_grep}" "$@"'),
        ]
        for tool, script in cases:
            with self.subTest(tool=tool, script=script.split(";")[0]):
                write_exe(self.shim / tool, script)
                self.assert_refused(command, "body-file read")
                (self.shim / tool).unlink()

    def test_value_scan_grep_error(self):
        # grep -o (value scan) errors while grep -q (pattern rules) works.
        command = "ls"
        write_exe(self.shim / "grep", f'''case "$1" in
-oE) exit 2 ;;
esac
exec "{shutil.which("grep")}" "$@"''')
        self.assert_refused(command, "credential value scan")

    AGY_DENY = '{"decision":"deny","reason":"Bash guard failed or timed out."}\n'

    @staticmethod
    def agy_payload(command):
        return json.dumps({"conversationId": "c", "hookEventName": "PreToolUse", "stepIdx": 1,
                           "toolCall": {"name": "run_command", "args": {"CommandLine": command}}})

    def hang_pattern_grep(self):
        real_grep = shutil.which("grep")
        write_exe(self.shim / "grep", f'case "$1" in -qE) exec sleep 30 ;; esac\nexec "{real_grep}" "$@"')

    def test_agy_timeout_denies_in_agy_protocol(self):
        # #495: agy reads exit 2 as allow. A timeout must answer with agy's
        # deny JSON whether agy is known from the payload or the environment.
        self.hang_pattern_grep()
        for name, payload, agy_env in (
            ("payload only", self.agy_payload("ls"), False),
            ("env marker", None, True),
            ("env marker and payload", self.agy_payload("ls"), True),
        ):
            with self.subTest(name):
                start = time.monotonic()
                r = self.run_guard("ls", None, payload, agy_env)
                self.assertEqual((r.returncode, r.stdout), (0, self.AGY_DENY), r.stderr)
                self.assertIn("run timed out", r.stderr)
                self.assertLess(time.monotonic() - start, 4.8)
                self.assert_no_strays()

    def test_agy_crashed_body_denies_in_agy_protocol(self):
        # A body that dies (status 137 here) is refused in agy's protocol too.
        write_exe(self.shim / "dirname", "kill -KILL $PPID")
        r = self.run_guard("ls", payload=self.agy_payload("ls"))
        self.assertEqual((r.returncode, r.stdout), (0, self.AGY_DENY), r.stderr)
        self.assertIn("run failed (status 137)", r.stderr)
        self.assert_no_strays()

    def test_non_agy_timeout_still_exits_2(self):
        # hookEventName alone (Grok uses it too) is not agy.
        self.hang_pattern_grep()
        for payload in (None, json.dumps({"hookEventName": "PreToolUse", "tool_input": {"command": "ls"}})):
            with self.subTest(payload=payload):
                r = self.run_guard("ls", payload=payload)
                self.assertEqual((r.returncode, r.stdout), (2, ""), r.stderr)
                self.assertIn("run timed out", r.stderr)
                self.assert_no_strays()

    def test_unparsable_payload_timeout_fails_closed(self):
        # The outer check cannot parse the payload (jq hangs, so the body and
        # the check both time out): it is not guessed to be agy.
        write_exe(self.shim / "jq", "exec sleep 30")
        for payload in (self.agy_payload("ls"), '{"toolCall":'):
            with self.subTest(payload=payload):
                start = time.monotonic()
                r = self.run_guard("ls", payload=payload)
                self.assertEqual((r.returncode, r.stdout), (2, ""), r.stderr)
                self.assertIn("run timed out", r.stderr)
                self.assertLess(time.monotonic() - start, 4.8)
                self.assert_no_strays()

    def test_no_temp_file_keeps_the_body_answer(self):
        # Without a temp file for the copy the body still reads the payload and
        # answers in agy's protocol itself; a broken mktemp on PATH is not used.
        write_exe(self.shim / "mktemp", "exec sleep 30")
        denied = "cat ." + "env"
        for name, extra in (("unwritable TMPDIR", {"TMPDIR": str(self.tmp / "missing")}),
                            ("mktemp on PATH", {})):
            with self.subTest(name):
                r = self.run_guard(denied, payload=self.agy_payload(denied), extra_env=extra)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(json.loads(r.stdout)["decision"], "deny")
                r = self.run_guard("ls", payload=self.agy_payload("ls"), extra_env=extra)
                self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
                self.assert_no_strays()

    def test_ordinary_commands_still_allowed(self):
        for command in ("ls -la", "git status", "echo hello", "python3 -V",
                        "gh issue view 386", "systemctl is-active cron"):
            with self.subTest(command=command):
                self.assert_allowed(command)


if __name__ == "__main__":
    unittest.main()
