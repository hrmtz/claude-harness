#!/usr/bin/env python3
"""#495 acceptance tests for the agy Bash guard entry, independent of its design.

agy reads exit 2 from a PreToolUse hook as allow. Whatever agy's registration
runs must answer every refusal with agy's deny JSON and exit 0. Claude and
Codex registrations must keep their own protocol even when the agy session
they started from leaks HARNESS_CHASSIS=agy or ANTIGRAVITY_CONVERSATION_ID.

Swap the entry under test with AGY_ENTRY (one place). Point the tests at a
checkout with HARNESS_REPO (default: the checkout this file sits in, at
plugins/harness-core/tests/). Every run uses a scratch HOME, HISTFILE=/dev/null,
no tmux and no inherited host variables. Commands are classified, never run.

    python3 test_agy_guard_entry.py          # or: pytest test_agy_guard_entry.py
"""
import json
import os
from pathlib import Path
import shutil
import shlex
import signal
import subprocess
import tempfile
import threading
import time
import unittest

HERE = Path(__file__).resolve()
REPO = Path(os.environ.get("HARNESS_REPO") or HERE.parents[3])
CORE = REPO / "plugins/harness-core"
BASH = shutil.which("bash")

# The command agy's registration runs, with cwd = agy's plugin copy
# ($HOME/.gemini/config/plugins/harness-core). None: the Bash guard's line in
# plugins/harness-core/hooks/hooks.json as agy's converter writes it
# (${CLAUDE_PLUGIN_ROOT} -> "."). Set it to the agy-only entry once it exists,
# e.g. 'exec bash ./hooks/<agy entry>.sh'.
AGY_ENTRY = next(h["command"] for b in json.loads((CORE / "hooks.json").read_text())["harness-core"]["PreToolUse"]
                 for h in b["hooks"] if "bash_command_guard.sh" in h["command"])

# Must stay under agy's hook kill with margin (the guard's watchdog is 3 s).
DEADLINE = 4.8
# A run still going after this is one the CLI's 5 s hook timeout would kill.
HOOK_KILL = 5.1
HOST_VARS = ("ANTIGRAVITY_CONVERSATION_ID", "HARNESS_CHASSIS", "PLUGIN_ROOT", "CLAUDE_PLUGIN_ROOT",
             "GROK_SESSION_ID", "GROK_HOOK_EVENT", "BASH_COMMAND_GUARD_INNER", "BASH_COMMAND_GUARD_HOST")
DISPATCHER_ID = "# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1"


def agy_payload(command, pad=0):
    """pad goes inside the object, so cutting it at the size limit breaks the JSON."""
    return json.dumps({"conversationId": "c", "hookEventName": "PreToolUse", "stepIdx": 1,
                       "toolCall": {"name": "run_command", "args": {"CommandLine": command}},
                       **({"pad": "x" * pad} if pad else {})})


def cli_payload(command):
    return json.dumps({"tool_name": "Bash", "tool_input": {"command": command},
                       "hook_event_name": "PreToolUse"})


# The Bash guard's hooks.json line on dev 77ff6d5 (2026-12-24): what Claude
# settings, Claude plugins and Codex keep running until they are re-synced or
# refreshed, so a new entry must also hold behind this old registration.
DEV_GUARD_LINE = (
    'test -z "${ANTIGRAVITY_CONVERSATION_ID:-}" && test -x "${HOME}/.local/bin/harness-hook" && '
    'grep -Fqx \'# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1\' "${HOME}/.local/bin/harness-hook" 2>/dev/null '
    '|| exec bash "${CLAUDE_PLUGIN_ROOT}/hooks/bash_command_guard.sh"; '
    'exec "${HOME}/.local/bin/harness-hook" harness-core hooks/bash_command_guard.sh')


def guard_line():
    manifest = json.loads((CORE / "hooks/hooks.json").read_text())
    found = [h["command"] for b in manifest["hooks"]["PreToolUse"] for h in b["hooks"]
             if "bash_command_guard.sh" in h["command"]]
    assert len(found) == 1, found
    return found[0]


def stub_lib(root, body):
    """Run body first in the copy's lib.sh; the real file stays after it."""
    lib = root / "hooks/lib.sh"
    lib.write_text(body + "\n" + lib.read_text())


def write_exe(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.shim = self.tmp / "shim"
        self.shim.mkdir()

    # -- installs -----------------------------------------------------------
    def copy_plugin(self, rel):
        root = self.home / rel
        shutil.copytree(CORE, root, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        return root

    def dispatcher(self):
        """~/.local/bin/harness-hook as installed: a link to the checkout's dispatcher."""
        link = self.home / ".local/bin/harness-hook"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(CORE / "bin/harness-hook")
        self.assertIn(DISPATCHER_ID, link.read_text())

    # -- running -------------------------------------------------------------
    def run_command(self, command, payload, cwd, env=None, hold_stdin=False):
        e = {k: v for k, v in os.environ.items() if k not in HOST_VARS and not k.startswith("TMUX")}
        e.update(HOME=str(self.home), HISTFILE="/dev/null", PATH=f"{self.shim}:{e['PATH']}")
        e.update(env or {})
        with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
            start = time.monotonic()
            proc = subprocess.Popen([BASH, "-c", command], stdin=subprocess.PIPE, stdout=out, stderr=err,
                                    text=True, env=e, cwd=cwd, start_new_session=True)
            try:
                proc.stdin.write(payload)
                proc.stdin.flush()
            except BrokenPipeError:
                pass
            if not hold_stdin:
                proc.stdin.close()
            try:
                proc.wait(timeout=HOOK_KILL if hold_stdin else 30)
            except subprocess.TimeoutExpired:
                pass  # rc None below: still running when the CLI would kill the hook
            finally:
                took = time.monotonic() - start
                try:
                    os.killpg(proc.pid, signal.SIGKILL)  # reap the whole hook group
                except OSError:
                    pass
                if hold_stdin:
                    proc.stdin.close()
                proc.wait()
            rc = None if took >= HOOK_KILL else proc.returncode
            out.seek(0)
            err.seek(0)
            return rc, out.read(), err.read(), took

    # -- answers ---------------------------------------------------------------
    def assert_agy_deny(self, result):
        rc, out, err, took = result
        self.assertEqual(rc, 0, f"agy reads exit {rc} as allow; stderr={err[-300:]!r}")
        try:
            answer = json.loads(out)
        except ValueError:
            self.fail(f"stdout is not one JSON value: {out[:300]!r}")
        self.assertEqual(set(answer), {"decision", "reason"}, out)
        self.assertEqual(answer["decision"], "deny", out)
        self.assertTrue(isinstance(answer["reason"], str) and answer["reason"], out)
        self.assertLess(took, DEADLINE)

    def assert_allow(self, result):
        rc, out, err, _ = result
        self.assertEqual((rc, out), (0, ""), err[-300:])

    def assert_cli_deny(self, result):
        rc, out, err, _ = result
        self.assertEqual(rc, 0, err[-300:])
        answer = json.loads(out)
        self.assertNotIn("decision", answer, "agy's shape reads as allow in Claude and Codex")
        self.assertEqual(answer["hookSpecificOutput"]["permissionDecision"], "deny", out)

    def assert_refused(self, result):
        rc, out, err, took = result
        self.assertEqual((rc, out), (2, ""), err[-300:])
        self.assertIn("refusing tool execution", err)
        self.assertLess(took, DEADLINE)


class AgyRegistration(Harness):
    """agy runs its `agy plugin install` copy; marker and dispatcher vary."""

    VARIANTS = (("no marker, dispatcher", {}, True),
                ("no marker, no dispatcher", {}, False),
                ("marker, dispatcher", {"ANTIGRAVITY_CONVERSATION_ID": "c"}, True))

    def agy(self, payload, env=None, dispatcher=True, hold_stdin=False, prepare=None):
        root = self.copy_plugin(".gemini/config/plugins/harness-core")
        if dispatcher:
            self.dispatcher()
        if prepare:
            prepare(root)
        command = AGY_ENTRY or guard_line().replace("${CLAUDE_PLUGIN_ROOT}", ".")
        try:
            return self.run_command(command, payload, root, env, hold_stdin)
        finally:
            shutil.rmtree(self.home)
            self.home.mkdir()

    def each(self, check, payload, **kw):
        for name, env, dispatcher in self.VARIANTS:
            with self.subTest(name):
                check(self.agy(payload, env, dispatcher, **kw))

    def test_allow_stays_allow(self):
        self.each(self.assert_allow, agy_payload("ls"))

    def test_deny(self):
        self.each(self.assert_agy_deny, agy_payload("cat ." + "env"))

    def test_invalid_json(self):
        self.each(self.assert_agy_deny, '{"toolCall":')

    def test_stdin_held_open(self):
        payload = agy_payload("ls")
        self.assertEqual(len(payload), 136)
        self.each(self.assert_agy_deny, payload, hold_stdin=True)

    def test_over_4_mib(self):
        self.each(self.assert_agy_deny, agy_payload("ls", pad=4 * 1024 * 1024 + 16))

    def test_broken_jq(self):
        write_exe(self.shim / "jq", "exit 1")
        self.each(self.assert_agy_deny, agy_payload("ls"))

    def test_guard_exits_nonzero(self):
        # lib.sh missing: the guard body refuses with exit 2 and empty stdout.
        self.each(self.assert_agy_deny, agy_payload("ls"),
                  prepare=lambda root: (root / "hooks/lib.sh").unlink())

    def test_guard_prints_a_non_agy_answer(self):
        # The guard body exits 0 with stdout that is not an agy decision.
        for body in ("echo garbage; exit 0",
                     'printf \'{"hookSpecificOutput":{"permissionDecision":"deny"}}\\n\'; exit 0'):
            with self.subTest(body=body):
                self.each(self.assert_agy_deny, agy_payload("ls"),
                          prepare=lambda root: stub_lib(root, body))

    # The entry is agy-only (#495 review 1): these go straight to it.
    def entry(self, payload, prepare=None):
        return self.agy(payload, prepare=prepare)

    def test_silent_exit_from_a_changed_guard_is_not_an_allow(self):
        # #709 review 1: exit 0 with no output is an allow only from a guard
        # and lib.sh that end with their known last lines.
        for name, body in (("empty guard", ("bash_command_guard.sh", "")),
                           ("empty lib.sh", ("lib.sh", "")),
                           ("lib.sh exits 0", ("lib.sh", "exit 0\n"))):
            with self.subTest(name):
                self.assert_agy_deny(self.entry(agy_payload("ls"), lambda root, b=body: (
                    root / "hooks" / b[0]).write_text(b[1])))
        with self.subTest("a guard that allows everything"):
            self.assert_agy_deny(self.entry(agy_payload("ls"), lambda root: (
                root / "hooks/bash_command_guard.sh").write_text("exit 0\n")))

        def cut_after(name, cut):
            def prepare(root):
                path = root / "hooks" / name
                text = path.read_text()
                self.assertEqual(text.count(cut), 1)
                path.write_text(text[:text.index(cut) + len(cut)])
            return prepare
        # Cut short at a line that still exits 0 or closes a function.
        for name, prepare in (("guard cut after parsing", cut_after("bash_command_guard.sh", '[ -z "$CMD" ] && exit 0\n')),
                              ("guard cut before its last lines", cut_after("bash_command_guard.sh", 'done <<< "$SYMLINK_TARGETS"\n')),
                              ("lib.sh cut after a function", cut_after("lib.sh", "    exit 2\n}\n"))):
            with self.subTest(name):
                self.assert_agy_deny(self.entry(agy_payload("ls"), prepare))
        with self.subTest("the shipped guard allows"):
            self.assert_allow(self.entry(agy_payload("ls")))

    def test_deny_json_is_checked_and_rebuilt(self):
        # A guard that prints a broken deny still yields a valid one.
        def broken(root):
            stub_lib(root, 'printf \'{"decision":"deny","reason":"a\\001b"}\\n\'; exit 0')
        result = self.entry(agy_payload("ls"), broken)
        self.assert_agy_deny(result)
        self.assertNotIn("\x01", result[1])
        # A valid reason with escapes and non-ASCII text arrives unchanged.
        reason = 'ファイル "x" \\ tab\there\nnext'
        line = json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False)

        def valid(root):
            stub_lib(root, f"printf '%s\\n' {shlex.quote(line)}; exit 0")
        result = self.entry(agy_payload("ls"), valid)
        self.assert_agy_deny(result)
        self.assertEqual(json.loads(result[1])["reason"], reason)

    def use_interpreter(self, root, body):
        """Point the copy's fixed interpreter at a stub."""
        stub = self.tmp / "python3"
        write_exe(stub, body)
        entry = root / "hooks/agy_guard_entry.sh"
        text = entry.read_text()
        self.assertEqual(text.count("\nPY=/usr/bin/python3\n"), 1)
        entry.write_text(text.replace("\nPY=/usr/bin/python3\n", f"\nPY={stub}\n"))

    def assert_gone(self, pidfile):
        pids = [int(p) for p in pidfile.read_text().split()]
        self.assertTrue(pids)
        time.sleep(0.2)  # the kill lands just before the hook's exit
        for pid in pids:
            with self.assertRaises(ProcessLookupError, msg=f"pid {pid} outlived the hook"):
                os.kill(pid, 0)

    def test_check_unavailable(self):
        # The interpreter missing or broken: the wrapper still denies.
        for body in ("exit 127", "exit 0", "echo allow; echo allow; exit 0"):
            with self.subTest(body=body):
                self.assert_agy_deny(self.entry(agy_payload("ls"), lambda root: self.use_interpreter(root, body)))

    def run_to_eof(self, root, payload, hold_stdin):
        """Run the entry with agy's stdout and stderr as pipes. Returns
        (status, stdout, seconds to EOF on each pipe, pids left in its session)."""
        e = {k: v for k, v in os.environ.items() if k not in HOST_VARS and not k.startswith("TMUX")}
        e.update(HOME=str(self.home), HISTFILE="/dev/null", PATH=f"{self.shim}:{e['PATH']}")
        start = time.monotonic()
        proc = subprocess.Popen([BASH, "-c", AGY_ENTRY], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=e, cwd=root, start_new_session=True)
        ends = {}

        def drain(name, pipe):
            data = pipe.read()
            ends[name] = (time.monotonic() - start, data)
        threads = [threading.Thread(target=drain, args=(n, p), daemon=True)
                   for n, p in (("stdout", proc.stdout), ("stderr", proc.stderr))]
        for t in threads:
            t.start()
        proc.stdin.write(payload.encode())
        proc.stdin.flush()
        if not hold_stdin:
            proc.stdin.close()
        try:
            for t in threads:
                t.join(max(0, 8 - (time.monotonic() - start)))
            status = proc.wait(max(0.1, 8 - (time.monotonic() - start)))
            time.sleep(0.3)  # a straggler would still be running now
            ps = subprocess.run(["ps", "-A", "-o", "pid="], capture_output=True, text=True, check=True)
            left = []
            for pid in map(int, ps.stdout.split()):
                try:
                    if os.getsid(pid) == proc.pid:
                        left.append(pid)
                except OSError:
                    pass
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            if not proc.stdin.closed:
                proc.stdin.close()
            proc.wait()
            for t in threads:
                t.join(1)
            proc.stdout.close()
            proc.stderr.close()
        return status, ends.get("stdout", (None, b""))[1].decode(), \
            {n: ends.get(n, (None,))[0] for n in ("stdout", "stderr")}, left

    def test_late_start_leaves_nothing_on_agy_pipes(self):
        # #709 review 3: with a slow interpreter start, stdin held open or a
        # slow guard, both of agy's pipes reach EOF well before 5 s and no
        # process of the hook is left.
        late = 'sleep 2.5; exec /usr/bin/python3 "$@"'
        slow_guard = lambda root: stub_lib(root, "exec sleep 20")
        for name, interpreter, guard, hold in (
                ("late start, stdin held open", late, None, True),
                ("late start, slow guard", late, slow_guard, False),
                ("late start, slow guard, stdin held open", late, slow_guard, True),
                ("stdin held open", None, None, True),
                ("slow guard", None, slow_guard, False)):
            with self.subTest(name):
                root = self.copy_plugin(".gemini/config/plugins/harness-core")
                try:
                    if interpreter:
                        self.use_interpreter(root, interpreter)
                    if guard:
                        guard(root)
                    status, out, ends, left = self.run_to_eof(root, agy_payload("ls"), hold)
                finally:
                    shutil.rmtree(self.home)
                    self.home.mkdir()
                self.assertEqual(status, 0)
                self.assertEqual(json.loads(out)["decision"], "deny", out)
                for pipe, took in ends.items():
                    self.assertIsNotNone(took, f"{pipe} still open")
                    self.assertLess(took, DEADLINE, pipe)
                self.assertEqual(left, [], "processes outlived the hook")

    def test_hanging_check_is_killed(self):
        # #709 review 2: a check that never exits is killed before agy's 5 s.
        pidfile = self.tmp / "check.pid"
        result = self.entry(agy_payload("ls"), lambda root: self.use_interpreter(
            root, f'echo $$ > "{pidfile}"; exec sleep 20'))
        self.assert_agy_deny(result)
        self.assert_gone(pidfile)

    def test_slow_guard_is_killed(self):
        pidfile = self.tmp / "guard.pid"

        def slow(root):
            stub_lib(root, f'echo $$ >> "{pidfile}"; exec sleep 20')
        self.assert_agy_deny(self.entry(agy_payload("ls"), slow))
        self.assert_gone(pidfile)

    def test_fifo_in_place_of_the_guard(self):
        # #709 review 2: a FIFO in place of the guard (here through a symlink)
        # is not a regular file, so it is denied at once without blocking.
        def fifo(root):
            guard = root / "hooks/bash_command_guard.sh"
            guard.unlink()
            os.mkfifo(self.tmp / "fifo")
            guard.symlink_to(self.tmp / "fifo")
        result = self.entry(agy_payload("ls"), fifo)
        self.assert_agy_deny(result)
        self.assertLess(result[3], 2)

    def test_python3_on_path_does_not_decide(self):
        # #709 review 2: a python3 earlier on PATH is not the check. (The shared
        # guard runs PATH's python3 itself and refuses when it fails, so even
        # "ls" is denied here; what matters is that no stub answer is an allow.)
        for body in ("echo allow", "echo 'deny {not json}'", "exec sleep 20"):
            with self.subTest(body=body):
                write_exe(self.shim / "python3", body)
                self.assert_agy_deny(self.entry(agy_payload("ls")))


class OtherRegistrations(Harness):
    """Claude and Codex keep their protocol when an agy parent leaks its variables."""

    LEAKS = (("HARNESS_CHASSIS=agy", {"HARNESS_CHASSIS": "agy"}),
             ("ANTIGRAVITY_CONVERSATION_ID", {"ANTIGRAVITY_CONVERSATION_ID": "inherited"}))

    def registrations(self):
        """(name, command, cwd, env) as each CLI runs the Bash guard: with the
        checkout's current hooks.json line (new) and with dev's (old)."""
        claude_live = self.home / ".claude/hooks"
        shutil.copytree(CORE / "hooks", claude_live)
        claude_cache = self.copy_plugin(".claude/plugins/cache/claude-harness/harness-core/1.0.0")
        codex_cache = self.copy_plugin(".codex/plugins/cache/claude-harness/harness-core/1.0.0")
        found = []
        for age, line in (("new", guard_line()), ("old", DEV_GUARD_LINE)):
            # scripts/sync_hooks_to_live.py expand_command on dev (no chassis stamp).
            synced = line.replace("${CLAUDE_PLUGIN_ROOT}/hooks/", f"{claude_live}/").replace(
                "${CLAUDE_PLUGIN_ROOT}/", f"{claude_cache}/")
            found += [
                (f"Claude settings, {age}", synced, self.tmp, {}),
                (f"Claude settings, {age}, chassis stamp", "export HARNESS_CHASSIS=claude; " + synced, self.tmp, {}),
                (f"Claude plugin, {age}", line, self.tmp, {"CLAUDE_PLUGIN_ROOT": str(claude_cache)}),
                (f"Codex native plugin, {age}", line, self.tmp,
                 {"CLAUDE_PLUGIN_ROOT": str(codex_cache), "PLUGIN_ROOT": str(codex_cache)}),
            ]
        return found

    def each(self, leaks):
        self.dispatcher()
        for reg, command, cwd, env in self.registrations():
            for leak, extra in leaks:
                yield f"{reg} + {leak}", command, cwd, {**env, **extra}

    def check(self, leaks):
        status = cli_payload("systemctl status fixture")
        for name, command, cwd, env in self.each(leaks):
            with self.subTest(name, case="allow"):
                self.assert_allow(self.run_command(command, cli_payload("ls"), cwd, env))
            with self.subTest(name, case="deny"):
                self.assert_cli_deny(self.run_command(command, status, cwd, env))
            with self.subTest(name, case="invalid JSON"):
                self.assert_refused(self.run_command(command, '{"tool_name":', cwd, env))
            with self.subTest(name, case="stdin held open"):
                # Through the dispatcher this can still be waiting for EOF at the hook
                # timeout (#651), on dev as here: the same result, never an allow.
                # test_guard_alone_refuses_held_stdin covers the guard's own refusal.
                result = self.run_command(command, cli_payload("ls"), cwd, env, hold_stdin=True)
                if result[0] is None and "ANTIGRAVITY_CONVERSATION_ID" not in env:
                    self.assertEqual(result[1], "", result[2][-300:])
                else:
                    self.assert_refused(result)

    def test_guard_alone_refuses_held_stdin(self):
        # The leaked marker is left out: there the guard answers in agy's shape (#680).
        for leak, extra in (("no leak", {}),) + self.LEAKS[:1]:
            with self.subTest(leak):
                self.assert_refused(self.run_command(f'exec bash "{CORE}/hooks/bash_command_guard.sh"',
                                                     cli_payload("ls"), self.tmp, extra, hold_stdin=True))

    def test_leaked_chassis(self):
        self.check(self.LEAKS[:1])

    # dev answers these in agy's shape already (lib.sh is_agy_hook trusts the
    # marker first; #680). Remove the decorator when that is fixed; an
    # unexpected success then reports it.
    @unittest.expectedFailure
    def test_leaked_marker(self):
        self.check(self.LEAKS[1:])


if __name__ == "__main__":
    unittest.main()
