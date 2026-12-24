#!/usr/bin/env python3
"""Counting checks for scripts/measure_hook_cost.py on a fixture hook set."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import signal
import time
from unittest import mock
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/measure_hook_cost.py"
REAL_HOME = os.path.realpath(os.path.expanduser("~"))
sys.path.insert(0, str(SCRIPT.parent))
import measure_hook_cost as mhc  # noqa: E402

SID = "00000000-0000-4000-8000-000000000000"
LIVE_SHAPE = ('test -z "${ANTIGRAVITY_CONVERSATION_ID:-}" && test -x "${HOME}/.local/bin/harness-hook" && '
              "grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' \"${HOME}/.local/bin/harness-hook\" "
              '2>/dev/null || exec bash "/home/someone/.claude/hooks/x.sh"; '
              'exec "${HOME}/.local/bin/harness-hook" harness-core hooks/x.sh')


def hook(command: str, matcher: str | None = None, timeout: int = 5) -> dict:
    block = {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
    if matcher is not None:
        block["matcher"] = matcher
    return block


FIXTURE = {
    "PreToolUse": [
        hook("grep -q x /dev/null; sed -n 1p /dev/null; exit 0", "Bash"),
        hook("grep -q x /dev/null; exit 0", "Read"),  # must not run for Bash
        hook(": noop", "*"),
    ],
    "PostToolUse": [
        hook("cat > /dev/null"),
        # exits 7 if the hook sees the real HOME or a PATH entry under it,
        # 8 without the dispatcher link, 6 if Python may write .pyc
        hook(f'case "$HOME:$PATH" in *"{REAL_HOME}/"*|"{REAL_HOME}:"*) exit 7;; esac; '
             'test -L "$HOME/.local/bin/harness-hook" || exit 8; '
             'test "$PYTHONDONTWRITEBYTECODE" = 1 || exit 6', "Bash|Edit"),
    ],
    "UserPromptSubmit": [hook("grep -q x /dev/null")],
}


# The PID namespace of the running process, as a child can compute it too.
PID_NS_SOURCE = "(os.stat('/proc/self/ns/pid').st_ino if os.path.exists('/proc/self/ns/pid') else '-')"


def pid_ns() -> str:
    path = "/proc/self/ns/pid"
    return str(os.stat(path).st_ino) if os.path.exists(path) else "-"


def own_pids(pidfile: Path) -> list[int]:
    """PIDs recorded in this test's PID namespace. A PID recorded inside
    another namespace means nothing here; unshare --kill-child reaps those."""
    try:
        rows = [line.split() for line in pidfile.read_text().splitlines()]
    except OSError:
        return []
    return [int(pid) for pid, ns in rows if ns == pid_ns()]


def kill_recorded(pidfile: Path) -> None:
    for pid in own_pids(pidfile):
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def alive(pid: int, proc: str = "/proc") -> bool:
    """Running, not merely a zombie: without a reaping PID 1 an exited orphan
    stays one. Linux: any task (thread) that is not a zombie counts; a task
    that vanished, or a task list that disagrees with the thread count, is
    looked at again."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    if not os.path.isdir(f"{proc}/self"):
        return True
    for _ in range(100):
        member = mhc.proc_stat(f"{proc}/{pid}/stat")
        try:
            tasks = os.listdir(f"{proc}/{pid}/task")
        except FileNotFoundError:
            return False
        states = [mhc.proc_stat(f"{proc}/{pid}/task/{tid}/stat") for tid in tasks]
        if any(st is False or (st is not None and st[0] != b"Z") for st in states):
            return True
        if None not in states and member and member[2] == len(tasks):
            return False  # every task a zombie
    return True


class MeasureHookCostTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        # a cleanup, not tearDown: later cleanups (killing recorded children) run first
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name)
        self.a = self.settings("a", FIXTURE)
        smaller = json.loads(json.dumps(FIXTURE))
        del smaller["PostToolUse"][0]
        self.b = self.settings("b", smaller)
        self.out = self.tmp / "result.json"

    def settings(self, name: str, hooks: dict) -> Path:
        path = self.tmp / f"{name}.json"
        path.write_text(json.dumps({"hooks": hooks}))
        return path

    def run_script(self, *args: str, code: int = 0, trust: bool = True) -> dict:
        done = subprocess.run([sys.executable, str(SCRIPT), *args, *(["--trust-commands"] if trust else []),
                               "--json", str(self.out)],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        self.stdout, self.stderr = done.stdout, done.stderr
        return json.loads(self.out.read_text())

    def detached(self, name: str, body: str, setsid: bool = True) -> str:
        """A hook command whose grandchild (with setsid, outside the hook's
        process group) appends "<pid> <pid namespace>" to <tmp>/<name>.pid,
        then runs body (python)."""
        pidfile = self.tmp / f"{name}.pid"
        self.addCleanup(kill_recorded, pidfile)
        script = self.tmp / f"{name}.py"
        script.write_text(
            "import os, sys, time\n"
            "if os.fork() == 0:\n"
            + ("    os.setsid()\n" if setsid else "") +
            f"    ns = {PID_NS_SOURCE}\n"
            f"    open({str(pidfile)!r}, 'a').write(f'{{os.getpid()}} {{ns}}\\n')\n"
            + "".join(f"    {line}\n" for line in body.splitlines()) +
            "    os._exit(0)\n"
            "time.sleep(0.3)\n")
        return f"python3 {script}"

    @staticmethod
    def alive(pidfile: Path) -> bool:
        return any(alive(pid) for pid in own_pids(pidfile))

    def test_counts_matching_hooks_and_shimmed_commands(self) -> None:
        result = self.run_script("--a", f"{ROOT}={self.a}", "--pairs", "2", "--warmup", "0")
        shim = result["a"]["shim"]
        self.assertEqual(shim["hooks"], 4)
        self.assertEqual(shim["shim_by_command"], {"cat": 1, "grep": 1, "sed": 1})
        self.assertEqual(shim["shim_by_hook"]["PreToolUse:grep"], {"grep": 1, "sed": 1})
        self.assertEqual(shim["shims"], 3)
        for row in [shim, *result["a"]["trials"]]:
            self.assertEqual([h["exit"] for h in row["per_hook"]], [0, 0, 0, 0], row["per_hook"])
            self.assertEqual(row["failures"], [])
            self.assertGreaterEqual(row["wait_ms"], max(h["ms"] for h in row["per_hook"]) - 1)
        if shim["pids"] is not None and not result["pid_namespace"]:
            # strace count: one process per hook sh, plus grep, sed and cat;
            # bash/dash exec the last simple command, so allow that variation
            self.assertGreaterEqual(shim["pids"], 4)
            self.assertLessEqual(shim["pids"], 7)
        if result["pid_namespace"]:
            pids = [row["pids"] for row in result["a"]["trials"]]
            self.assertEqual(len(set(pids)), 1, pids)  # exact, not load-dependent
            self.assertGreaterEqual(pids[0], 4)

    def test_paired_difference(self) -> None:
        result = self.run_script("--a", f"{ROOT}={self.a}", "--b", f"{ROOT}={self.b}",
                                 "--pairs", "3", "--warmup", "0")
        self.assertEqual(result["paired"]["hooks"]["median"], -1)
        self.assertEqual(result["b"]["shim"]["shims"], 2)
        self.assertEqual(len(result["a"]["trials"]), 3)
        self.assertEqual((result["valid_pairs"], result["invalid_pairs"]), (3, 0))

    def test_hooks_of_an_event_run_in_parallel(self) -> None:
        path = self.settings("p", {"PreToolUse": [hook("sleep 0.4"), hook("sleep 0.4; :")]})
        result = self.run_script("--a", f"{ROOT}={path}", "--pairs", "1", "--warmup", "0")
        row = result["a"]["trials"][0]
        self.assertGreaterEqual(row["sum_ms"], 800)
        self.assertLess(row["wait_ms"], 0.8 * row["sum_ms"])

    def test_order_alternates_every_pair(self) -> None:
        log = self.tmp / "order.log"
        a = self.settings("oa", {"PreToolUse": [hook(f"echo a >> '{log}'")]})
        b = self.settings("ob", {"PreToolUse": [hook(f"echo b >> '{log}'")]})
        result = self.run_script("--a", f"{ROOT}={a}", "--b", f"{ROOT}={b}", "--pairs", "4", "--warmup", "0")
        self.assertEqual(result["order"], ["ab", "ba", "ab", "ba"])
        # shim trials of a and b first, then the pairs in that order
        self.assertEqual(log.read_text().split(), list("ab" + "abbaabba"))

    def test_payload_shares_one_tool_use_id(self) -> None:
        pre = json.loads(mhc.payload("PreToolUse", "Bash", "ls", self.tmp, "toolu_1"))
        post = json.loads(mhc.payload("PostToolUse", "Bash", "ls", self.tmp, "toolu_1"))
        self.assertEqual(pre["tool_use_id"], post["tool_use_id"])
        self.assertEqual(pre["tool_input"]["command"], "ls")
        self.assertIn("tool_response", post)
        # the real guard locks its session state only with a valid tool_use_id
        guard = ROOT / "plugins/harness-core/hooks/fabricated_user_turn_guard.py"
        lock = f"$HOME/.claude/state/fabricated_user_turn_guard/{SID}.lock"
        path = self.settings("g", {
            "PreToolUse": [hook(f'cat > "$HOME/pre.json"; python3 "{guard}" < "$HOME/pre.json"')],
            "PostToolUse": [hook(
                f'python3 -c "import json,os,sys; a=json.load(sys.stdin); '
                f'b=json.load(open(os.environ[\'HOME\']+\'/pre.json\')); '
                f'sys.exit(0 if a[\'tool_use_id\']==b[\'tool_use_id\'] else 9)" < /dev/stdin || exit 9; '
                f'test -e "{lock}" || exit 10')],
        })
        result = self.run_script("--a", f"{ROOT}={path}", "--pairs", "1", "--warmup", "0")
        self.assertEqual(result["a"]["trials"][0]["failures"], [])
        # the same hooks fail the trial when Pre and Post get different ids
        real = mhc.payload
        try:
            mhc.payload = lambda e, t, c, sc, tid: real(e, t, c, sc, tid + ("x" if e == "PostToolUse" else ""))
            wiring = mhc.load_wiring(f"{ROOT}={path}", trust=True)
            row = mhc.trial(wiring, "Bash", "ls", self.tmp, None, False)
        finally:
            mhc.payload = real
        self.assertEqual(row["failures"], ["PostToolUse:python3: exit 9"])

    def test_cpu_time_is_counted(self) -> None:
        path = self.settings("c", {"PreToolUse": [hook("i=0; while [ $i -lt 40000 ]; do i=$((i+1)); done")]})
        result = self.run_script("--a", f"{ROOT}={path}", "--pairs", "1", "--warmup", "0")
        self.assertGreaterEqual(result["a"]["trials"][0]["cpu_ms"], 5)

    def test_failed_trial_voids_its_pair_and_exits_3(self) -> None:
        failing = json.loads(json.dumps(FIXTURE))
        failing["PostToolUse"].append(hook("exit 7"))
        b = self.settings("f", failing)
        result = self.run_script("--a", f"{ROOT}={self.a}", "--b", f"{ROOT}={b}",
                                 "--pairs", "2", "--warmup", "0", code=3)
        self.assertEqual((result["valid_pairs"], result["invalid_pairs"]), (0, 2))
        self.assertEqual(result["paired"], {})
        self.assertEqual(result["b"]["summary"]["valid_trials"], 0)
        self.assertNotIn("sum_ms", result["b"]["summary"])
        self.assertIn("PostToolUse:exit: exit 7", result["b"]["trials"][0]["failures"])
        self.assertIn("INVALID", self.stdout)
        self.assertNotIn("B lower", self.stdout)

    def fake_repo(self, dispatcher_exit: int) -> Path:
        repo = self.tmp / f"repo{dispatcher_exit}"
        bin_dir = repo / "plugins/harness-core/bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "harness-hook").write_text(f"#!/bin/sh\n{mhc.DISPATCHER_ID}\nexit {dispatcher_exit}\n")
        (bin_dir / "harness-hook").chmod(0o755)
        return repo

    def test_trailing_exit_0_does_not_hide_a_failing_dispatcher(self) -> None:
        # without exec the shell, not the dispatcher, sets the exit status
        no_exec = LIVE_SHAPE.replace('; exec "${HOME}', '; "${HOME}')
        self.assertNotEqual(no_exec, LIVE_SHAPE)
        live = {"PreToolUse": [hook(no_exec + " 2>/dev/null || exit 0", "Bash")]}
        path = self.settings("live", live)
        result = self.run_script("--a", f"{self.fake_repo(5)}={path}", "--pairs", "1", "--warmup", "0",
                                 code=3)
        self.assertEqual(result["a"]["trials"][0]["failures"], ["PreToolUse:x.sh: exit 5"])
        self.run_script("--a", f"{self.fake_repo(0)}={path}", "--pairs", "1", "--warmup", "0")

    def test_failed_warmup_is_reported(self) -> None:
        runs = self.tmp / "runs"
        # runs: shim trial, warm-up, trial 1, trial 2; fails on the second (the warm-up)
        path = self.settings("w", {"PreToolUse": [hook(
            f'n=$(($(cat "{runs}" 2>/dev/null || echo 0) + 1)); echo $n > "{runs}"; test $n -ne 2 || exit 7')]})
        result = self.run_script("--a", f"{ROOT}={path}", "--pairs", "2", "--warmup", "1", code=3)
        self.assertEqual(result["a"]["summary"]["valid_trials"], 2)
        self.assertEqual(len(result["a"]["warmup"][0]["failures"]), 1)
        self.assertIn("INVALID warm-up 1", self.stdout)

    def test_pre_denial_skips_post_and_invalidates(self) -> None:
        deny = ('echo \'{"hookSpecificOutput":{"hookEventName":"PreToolUse",'
                '"permissionDecision":"deny","permissionDecisionReason":"x"}}\'')
        path = self.settings("d", {"PreToolUse": [hook(deny)], "PostToolUse": [hook(": post")]})
        result = self.run_script("--a", f"{ROOT}={path}", "--pairs", "1", "--warmup", "0", code=3)
        row = result["a"]["trials"][0]
        self.assertEqual([h["event"] for h in row["per_hook"]], ["PreToolUse"])
        self.assertTrue(row["failures"][0].endswith("permissionDecision deny"), row["failures"])

    def test_timeout_invalidates(self) -> None:
        path = self.settings("t", {"PreToolUse": [hook("sleep 5", timeout=1)]})
        result = self.run_script("--a", f"{ROOT}={path}", "--pairs", "1", "--warmup", "0", code=3)
        self.assertTrue(result["a"]["trials"][0]["failures"][0].endswith("timeout"))

    def test_never_signals_a_process_it_did_not_start(self) -> None:
        # a detached grandchild that stays out of the run's files is left alone
        quiet = self.detached("quiet", "os.closerange(0, 3)\ntime.sleep(30)")
        # only in the timed trial: strace in the Linux shim trial would wait for it
        runs = self.tmp / "runs"
        once = f'n=$(($(cat "{runs}" 2>/dev/null || echo 0) + 1)); echo $n > "{runs}"; test $n -ne 2 || {quiet}'
        path = self.settings("q", {"PreToolUse": [hook(once)]})
        self.run_script("--a", f"{ROOT}={path}", "--pairs", "1", "--warmup", "0", "--no-namespace")
        self.assertTrue(self.alive(self.tmp / "quiet.pid"))
        self.assertFalse(hasattr(mhc, "marked_pids"))

    def test_a_child_left_in_the_hook_group_is_reported_not_killed(self) -> None:
        # it writes rarely: a moment without the directory is no proof it is gone
        writer = self.detached("writer", "home = os.environ['HOME']\nos.closerange(0, 3)\n"
                               "for _ in range(25):\n"
                               "    os.makedirs(home + '/again', exist_ok=True)\n    time.sleep(1.2)",
                               setsid=False)
        path = self.settings("w", {"PreToolUse": [hook(writer)]})
        self.run_script("--a", f"{ROOT}={path}", "--pairs", "1", "--warmup", "0", "--no-namespace", code=4)
        self.assertIn("hook process group(s) it started still run; nothing was killed", self.stderr)
        self.assertTrue(self.alive(self.tmp / "writer.pid"))

    def test_sigterm_does_not_wait_for_a_pipe_held_by_a_detached_child(self) -> None:
        holder = self.detached("held", "time.sleep(20)") + "; sleep 20"
        path = self.settings("s", {"PreToolUse": [hook(holder, timeout=60)]})
        proc = subprocess.Popen([sys.executable, str(SCRIPT), "--a", f"{ROOT}={path}", "--pairs", "1",
                                 "--warmup", "0", "--no-namespace", "--trust-commands"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 30
        while not (self.tmp / "held.pid").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        start = time.monotonic()
        proc.wait(timeout=30)
        self.assertLess(time.monotonic() - start, 8)
        self.assertEqual(proc.returncode, 128 + signal.SIGTERM)

    def test_cleanup_reaps_every_recorded_child_and_only_in_its_namespace(self) -> None:
        script = self.detached("two", "os.closerange(0, 3)\ntime.sleep(30)")
        for _ in range(2):  # a hook runs in the shim trial and again in a timed trial
            subprocess.run(script.split(), check=True)
        pids = own_pids(self.tmp / "two.pid")
        self.assertEqual(len(pids), 2)
        kill_recorded(self.tmp / "two.pid")
        time.sleep(0.2)
        self.assertFalse(any(alive(p) for p in pids))
        foreign = self.tmp / "foreign.pid"
        foreign.write_text("7 4026531836x\n8 4026531836x\n")
        with mock.patch("os.kill") as kill:
            kill_recorded(foreign)
        kill.assert_not_called()

    @unittest.skipUnless(sys.platform.startswith("linux"), "/proc tasks are Linux only")
    def test_alive_counts_a_thread_that_outlives_the_main_one(self) -> None:
        code = ("import ctypes, threading, time\n"
                "threading.Thread(target=time.sleep, args=(30,)).start()\n"
                "time.sleep(0.1)\nctypes.CDLL(None).pthread_exit(None)\n")
        proc = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
        try:
            deadline = time.time() + 10
            while time.time() < deadline and mhc.proc_stat(f"/proc/{proc.pid}/stat")[0] != b"Z":
                time.sleep(0.01)
            self.assertTrue(alive(proc.pid))
        finally:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()

    @unittest.skipUnless(sys.platform.startswith("linux"), "/proc tasks are Linux only")
    def test_alive_counts_threads_that_keep_handing_over(self) -> None:
        proc = subprocess.Popen([sys.executable, "-c", 'import ctypes, threading, time\ndef work():\n    time.sleep(0.001)\n    threading.Thread(target=work).start()  # hand over to a successor thread, then end\nthreading.Thread(target=work).start()\ntime.sleep(0.1)\nctypes.CDLL(None).pthread_exit(None)\n'], start_new_session=True)
        try:
            time.sleep(0.3)
            self.assertTrue(all(alive(proc.pid) for _ in range(300)))
        finally:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()

    def test_a_thread_missing_from_the_task_list_counts_as_alive(self) -> None:
        fake, pid = self.tmp / "proc", os.getpid()  # alive() signals the pid: use one that exists
        (fake / "self").mkdir(parents=True)
        (fake / f"{pid}/task/{pid}").mkdir(parents=True)

        def table(threads: int) -> None:
            line = f"{pid} (x) Z 1 {pid} {'0 ' * 14}{threads} 0".encode()
            (fake / f"{pid}/stat").write_bytes(line)
            (fake / f"{pid}/task/{pid}/stat").write_bytes(line)

        table(2)  # only the zombie main thread is listed, but the process has two
        self.assertTrue(alive(pid, str(fake)))
        with mock.patch.object(mhc, "PROC", str(fake)), mock.patch("os.killpg"):
            self.assertTrue(mhc.group_alive(pid))
            table(1)  # control: one zombie, one thread
            self.assertFalse(mhc.group_alive(pid))
        self.assertFalse(alive(pid, str(fake)))

    def test_spawn_failure_under_strace_is_a_failed_row(self) -> None:
        path = self.settings("f", {"PreToolUse": [hook(": x")]})
        wiring = mhc.load_wiring(f"{ROOT}={path}", True)
        root = self.tmp / "root"
        root.mkdir()
        with mock.patch.object(mhc.platform, "system", return_value="Linux"), \
                mock.patch.object(mhc.shutil, "which", return_value="/usr/bin/strace"), \
                mock.patch.object(mhc, "spawn", side_effect=OSError("no strace")):
            row = mhc.trial(wiring, mhc.TOOL, "true", root, None, shim=True)
        self.assertEqual(row["failures"], ["PreToolUse::: runner error (OSError)"])
        self.assertEqual(row["pids"], 0)

    def test_timeout_does_not_wait_for_a_pipe_held_by_a_detached_child(self) -> None:
        holder = self.detached("holder", "time.sleep(20)") + "; sleep 20"
        path = self.settings("h", {"PreToolUse": [hook(holder, timeout=1)]})
        start = time.monotonic()
        result = self.run_script("--a", f"{ROOT}={path}", "--pairs", "1", "--warmup", "0", "--no-namespace",
                                 code=3)
        self.assertLess(time.monotonic() - start, 12)
        self.assertTrue(result["a"]["trials"][0]["failures"][0].endswith("timeout"))

    def dispatcher_repo(self, name: str, output: str) -> Path:
        repo = self.tmp / name
        bin_dir = repo / "plugins/harness-core/bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "harness-hook").write_text(f"#!/bin/sh\n{mhc.DISPATCHER_ID}\nprintf '%s' '{output}'\n")
        (bin_dir / "harness-hook").chmod(0o755)
        return repo

    def test_malformed_or_stopping_output_invalidates_in_the_live_shape(self) -> None:
        live = {"PreToolUse": [hook(LIVE_SHAPE, "Bash")], "PostToolUse": [hook(LIVE_SHAPE, "Bash")]}
        path = self.settings("live", live)
        cases = {'{"hookSpecificOutput":"x"}': "malformed hookSpecificOutput",
                 '{"hookSpecificOutput":"x","continue":false}': "continue false",
                 '{"hookSpecificOutput":null}': "malformed hookSpecificOutput",
                 '{"continue":false}': "continue false",
                 '{"decision":"block"}': "decision block",
                 '{"hookSpecificOutput":{"permissionDecision"': "malformed JSON output",
                 '["x"]': "malformed JSON output (not an object)"}
        for i, (output, reason) in enumerate(cases.items()):
            with self.subTest(output=output):
                repo = self.dispatcher_repo(f"out{i}", output)
                result = self.run_script("--a", f"{repo}={path}", "--pairs", "1", "--warmup", "0",
                                         code=3, trust=False)
                row = result["a"]["trials"][0]
                self.assertEqual(row["failures"], [f"PreToolUse:x.sh: {reason}"])
                self.assertEqual([h["event"] for h in row["per_hook"]], ["PreToolUse"])
        # plain text and well-formed context pass
        for i, output in enumerate(["note", '{"hookSpecificOutput":{"additionalContext":"x"}}']):
            repo = self.dispatcher_repo(f"ok{i}", output)
            self.run_script("--a", f"{repo}={path}", "--pairs", "1", "--warmup", "0", trust=False)

    def test_denial_reasons(self) -> None:
        self.assertIsNone(mhc.denial(0, b""))
        self.assertIsNone(mhc.denial(0, b'{"hookSpecificOutput":{"additionalContext":"x"}}'))
        self.assertEqual(mhc.denial(2, b""), "exit 2 (block)")
        self.assertIn("fallback", mhc.denial(97, b""))
        self.assertEqual(mhc.denial(0, b'{"decision":"block"}'), "decision block")
        self.assertEqual(mhc.denial(0, b'{"hookSpecificOutput":{"permissionDecision":"ask"}}'),
                         "permissionDecision ask")

    def test_settings_commands_outside_the_dispatcher_shape_are_refused(self) -> None:
        path = self.settings("x", {"PreToolUse": [hook("touch /tmp/escaped")]})
        done = subprocess.run([sys.executable, str(SCRIPT), "--a", f"{ROOT}={path}"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)
        self.assertIn("dispatcher shape", done.stderr)
        self.assertIn("PreToolUse[0].hooks[0]", done.stderr)
        self.assertNotIn("/tmp/escaped", done.stderr)
        # a hook that a Bash call does not run is not checked
        path = self.settings("y", {"UserPromptSubmit": [hook("touch /tmp/escaped")]})
        self.assertEqual(len(mhc.load_wiring(f"{ROOT}={path}")["entries"]), 1)

    def test_dispatcher_fallback_cannot_leave_the_scratch_home(self) -> None:
        guarded = mhc.guard_command(LIVE_SHAPE, trust=False)
        self.assertNotIn("/home/someone", guarded)
        self.assertIn("2>/dev/null || exit 97; exec", guarded)
        python_shape = LIVE_SHAPE.replace('exec bash "/home/someone/.claude/hooks/x.sh"; exec ',
                                          '{ python3 "/home/someone/.claude/hooks/x.py" 2>/dev/null || exit 0; exit 0; }; ')
        guarded = mhc.guard_command(python_shape + " 2>/dev/null || exit 0", trust=False)
        self.assertNotIn("/home/someone", guarded)
        refusal = python_shape + ' || [ "$?" -ne 2 ] || exit 2'
        self.assertEqual(mhc.guard_command(refusal, trust=False), mhc.guard_command(python_shape, trust=False))
        with self.assertRaises(SystemExit):
            mhc.guard_command(refusal + " || exit 0", trust=False)
        # live settings, if present, are all accepted
        live = Path(REAL_HOME) / ".claude/settings.json"
        if live.is_file() and "hooks" in json.loads(live.read_text()):
            wiring = mhc.load_wiring(f"{ROOT}={live}")
            run = [e for e in wiring["entries"] if e[0] in mhc.EVENTS and mhc.matches(e[1], "Bash")]
            self.assertTrue(all("exit 97" in e[2] for e in run))

    def test_spread(self) -> None:
        s = mhc.spread([5, 1, 4, 2, 3])
        self.assertEqual((s["median"], s["p25"], s["p75"], s["min"], s["max"]), (3, 2, 4, 1, 5))
        self.assertEqual(mhc.spread([7])["p75"], 7)
        self.assertAlmostEqual(mhc.spread(list(range(11)))["p90"], 9)

    def test_matcher_follows_claude_code(self) -> None:
        for matcher, expected in [(None, True), ("", True), ("*", True), ("Bash", True),
                                  ("Bash|Read", True), ("Bas", False), ("Read|Grep", False),
                                  ("B.", True), ("mcp__.*", False), ("Write|Edit|apply_patch", False)]:
            self.assertEqual(mhc.matches(matcher, "Bash"), expected, matcher)

    def test_payloads_follow_the_claude_shape_per_step(self) -> None:
        steps = mhc.parse_steps(mhc.ALL_STEPS)
        self.assertEqual(len(steps), 15)
        self.assertIn(("SessionStart", "startup"), steps)
        self.assertIn(("Stop", None), steps)
        for event, tool in steps:
            body = json.loads(mhc.payload(event, tool, "ls", self.tmp, "toolu_1"))
            self.assertEqual(body["hook_event_name"], event)
            self.assertEqual(body["session_id"], SID)
            if event in mhc.EVENTS:
                name, ext = mhc.tool_parts(tool)
                self.assertEqual((body["tool_name"], body["tool_use_id"]), (name, "toolu_1"))
                self.assertEqual("tool_response" in body, event == "PostToolUse")
                if name != "Bash":
                    self.assertEqual(body["tool_input"]["file_path"], str(self.tmp / "work" / f"sample.{ext}"))
            else:
                self.assertNotIn("tool_name", body)
        # the edit is a real slice of the sample, and Write sends the edited file
        for ext, (text, old, new) in mhc.SAMPLES.items():
            edit = json.loads(mhc.payload("PreToolUse", f"Edit.{ext}", "", self.tmp, ""))["tool_input"]
            self.assertIn(edit["old_string"], text)
            write = json.loads(mhc.payload("PreToolUse", f"Write.{ext}", "", self.tmp, ""))["tool_input"]
            self.assertEqual(write["content"], text.replace(old, new))
        self.assertTrue(mhc.SAMPLES["sh"][0].startswith("#!/bin/sh\n"))  # not bash: the zsh check scans it
        self.assertIn("executemany(", mhc.SAMPLES["py"][1])  # the psycopg check parses the edit
        self.assertEqual(mhc.step_label("PreToolUse", "Edit.sh"), "PreToolUse[Edit.sh]")
        self.assertEqual(json.loads(mhc.payload("SessionStart", "startup", "", self.tmp, ""))["source"], "startup")
        self.assertIn("prompt", json.loads(mhc.payload("UserPromptSubmit", None, "", self.tmp, "")))
        self.assertIs(json.loads(mhc.payload("Stop", None, "", self.tmp, ""))["stop_hook_active"], False)
        for bad in ("PreToolUse", "Stop:Bash", "Nope", "", "PreToolUse:Bash.sh", "PreToolUse:Edit.rb"):
            with self.assertRaises(SystemExit):
                mhc.parse_steps(bad)

    def test_steps_run_the_hooks_of_each_event_and_tool(self) -> None:
        path = self.settings("s", {
            "PreToolUse": [hook("cat > /dev/null", "Read"), hook(": edit", "Edit|Write")],
            "PostToolUse": [hook('cat > "$HOME/post.$$.json"', "Edit")],
            "UserPromptSubmit": [hook(": prompt", "ignored")],  # Claude Code ignores this matcher
            "Stop": [hook(": stop")],
            "SessionStart": [hook(": resume", "resume"), hook(": any")],
        })
        result = self.run_script("--a", f"{ROOT}={path}", "--pairs", "1", "--warmup", "0",
                                 "--steps", mhc.ALL_STEPS)
        row = result["a"]["trials"][0]
        ran = sorted(f'{h["event"]}:{h["hook"]}' for h in row["per_hook"])
        self.assertEqual(ran, sorted(["PreToolUse[Read]:cat", "PreToolUse[Edit]::", "PreToolUse[Write]::",
                                      "PreToolUse[Edit.sh]::", "PreToolUse[Write.sh]::",
                                      "PostToolUse[Edit]:cat", "PostToolUse[Edit.sh]:cat",
                                      "UserPromptSubmit::", "Stop::", "SessionStart::"]))
        self.assertEqual(len(row["event_wait_ms"]), 15)
        self.assertIn("p90", result["a"]["summary"]["per_hook_ms"]["Stop::"])
        self.assertIn("SessionStart", result["a"]["summary"]["event_wait_ms"])
        # a hook of a measured non-Bash step is checked against the dispatcher shape
        done = subprocess.run([sys.executable, str(SCRIPT), "--a", f"{ROOT}={path}", "--steps", "Stop"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2, done.stderr)

    def test_leave_one_out_ranks_by_what_a_hook_adds_to_the_wait(self) -> None:
        slow, fast = self.tmp / "slow.sh", self.tmp / "fast.sh"
        slow.write_text("sleep 0.3\n")
        fast.write_text("sleep 0.02\n")
        path = self.settings("l", {"PreToolUse": [hook(f"sh {slow}"), hook(f"sh {fast}")],
                                   "Stop": [hook(": stop")]})
        result = self.run_script("--a", f"{ROOT}={path}", "--loo", "--aa", "3", "--pairs", "3",
                                 "--loo-extend", "5", "--warmup", "0", "--steps", "PreToolUse:Bash,Stop")
        pre = result["loo"]["PreToolUse"]
        self.assertEqual((pre["invalid"], len(pre["hooks"])), (0, 2))
        self.assertGreater(pre["wait_all"]["median"], 280)
        top, hidden = pre["hooks"]
        self.assertEqual(top["hook"], "PreToolUse:slow.sh")
        self.assertGreater(top["diff"]["median"], 200)  # without it the wait is the fast hook's
        self.assertFalse(top["within_noise"])
        self.assertEqual(top["pairs"], 3)
        self.assertGreater(top["own_ms"]["median"], 280)
        # the fast hook runs inside the slow one's wait: removing it saves next to nothing
        self.assertLess(abs(hidden["diff"]["median"]), 100)
        self.assertGreater(hidden["own_ms"]["median"], 15)
        self.assertIn(hidden["pairs"], (3, 5))
        self.assertEqual([h["hook"] for h in result["loo"]["Stop"]["hooks"]], ["Stop::"])
        self.assertEqual(result["shim"]["failures"], [])
        self.assertIn("wait with all hooks", self.stdout)
        self.assertNotIn("a", result)  # no plain trials in --loo

    def test_leave_one_out_alternates_order_and_voids_failed_pairs(self) -> None:
        log = self.tmp / "loo.log"
        # each trial logs the hooks that ran, x before y
        path = self.settings("v", {"PreToolUse": [hook(f"echo x >> '{log}'"),
                                                  hook(f"sleep 0.1; echo y >> '{log}'")]})
        result = self.run_script("--a", f"{ROOT}={path}", "--loo", "--aa", "1", "--pairs", "2",
                                 "--loo-extend", "0", "--warmup", "0")
        # shim trial, one A/A pair, then per hook: with, without; without, with
        self.assertEqual("".join(log.read_text().split()), "xy" + "xyxy" + "xyyyxy" + "xyxxxy")
        self.assertEqual([h["pairs"] for h in result["loo"]["PreToolUse"]["hooks"]], [2, 2])
        bad = self.settings("w", {"PreToolUse": [hook("exit 5"), hook(": ok")]})
        result = self.run_script("--a", f"{ROOT}={bad}", "--loo", "--aa", "2", "--pairs", "2",
                                 "--warmup", "0", code=3)
        pre = result["loo"]["PreToolUse"]
        self.assertEqual(pre["invalid"], 2)
        self.assertNotIn("wait_all", pre)

    def test_leave_one_out_waits_for_a_quiet_host(self) -> None:
        # The hook closes its output before it exits, so subprocess has to wait for the exit
        # (Python before 3.15 polls with time.sleep there). Only the script's own sleep is faked.
        path = self.settings("q", {"Stop": [hook("exec >&- 2>&-; sleep 0.05")]})
        loads = iter([[1.0], [9.0], [1.0]])  # start, then busy once before the step
        with mock.patch.object(mhc, "load_average", lambda: next(loads, [1.0])), \
                mock.patch.object(mhc, "time", mock.Mock(wraps=mhc.time)) as clock:
            sleep = clock.sleep
            done = len(mhc.TRIALS_DONE)
            # the wait comes after the shim trial and before any trial of the step
            sleep.side_effect = lambda _: self.assertEqual(len(mhc.TRIALS_DONE) - done, 1)
            code = mhc.main(["--a", f"{ROOT}={path}", "--trust-commands", "--loo", "--aa", "1", "--pairs", "1",
                             "--warmup", "0", "--steps", "Stop", "--max-load", "8", "--json", str(self.out)])
        self.assertEqual(code, 0)
        sleep.assert_called_once_with(15)
        self.assertEqual(json.loads(self.out.read_text())["loo"]["Stop"]["load_wait_s"], 15)

    def test_a_failed_step_voids_only_its_own_call(self) -> None:
        path = self.settings("f", {"SessionStart": [hook("exit 4")],
                                   "PreToolUse": [hook("exit 5", "Edit")],
                                   "PostToolUse": [hook(": post")],
                                   "Stop": [hook(": stop")]})
        result = self.run_script("--a", f"{ROOT}={path}", "--pairs", "1", "--warmup", "0",
                                 "--steps", "SessionStart,PreToolUse:Edit,PostToolUse:Edit,PostToolUse:Bash,Stop",
                                 code=3)
        row = result["a"]["trials"][0]
        self.assertEqual(row["failures"], ["SessionStart:exit: exit 4", "PreToolUse[Edit]:exit: exit 5"])
        # the denied Edit runs no PostToolUse; the other steps still run
        self.assertEqual(list(row["event_wait_ms"]), ["SessionStart", "PreToolUse[Edit]", "PostToolUse", "Stop"])

    def test_synthetic_transcript_has_the_claude_shape_and_size(self) -> None:
        path = self.tmp / "t.jsonl"
        mhc.synthetic_transcript(path, 200_000)
        size = path.stat().st_size
        self.assertGreaterEqual(size, 200_000)
        self.assertLess(size, 210_000)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual({r["type"] for r in rows}, {"user", "assistant"})
        self.assertEqual(rows[-1]["message"]["content"][0]["type"], "text")  # ends on an assistant reply
        self.assertTrue(all(r["sessionId"] == SID and r["uuid"] for r in rows))
        self.assertEqual([r["parentUuid"] for r in rows[1:]], [r["uuid"] for r in rows[:-1]])
        # compact like real logs: the stall hook's grep finds the last assistant reply
        lines = path.read_text(encoding="utf-8").splitlines()
        needle = "grep -m1 '\"type\":\"assistant\"'"
        self.assertIn(needle, (ROOT / "plugins/harness-core/hooks/stall_autocontinue.sh").read_text())
        self.assertEqual(next(x for x in reversed(lines) if '"type":"assistant"' in x), lines[-1])
        self.assertIn("ドーモ", lines[-1])  # ensure_ascii=False
        # context_lifecycle counts an assistant row only with a message id and paid usage
        replies = [r for r in rows if r["type"] == "assistant"]
        self.assertTrue(all(r["message"]["id"].startswith("msg_") and r["requestId"]
                            and r["message"]["usage"]["cache_read_input_tokens"] > 0 for r in replies))
        self.assertEqual(len({r["message"]["id"] for r in replies}), len(replies))
        # the run copies it into each trial HOME and says which transcript it used
        stop = self.settings("ts", {"Stop": [hook('test "$(wc -c < "$HOME/transcript.jsonl")" -ge 50000')]})
        result = self.run_script("--a", f"{ROOT}={stop}", "--pairs", "1", "--warmup", "0", "--steps", "Stop",
                                 "--transcript-bytes", "50000")
        self.assertEqual(result["transcript"]["kind"], "synthetic")
        self.assertGreaterEqual(result["transcript"]["bytes"], 50000)
        self.assertIn("transcript=synthetic bytes=", self.stdout)
        self.assertEqual(result["a"]["trials"][0]["failures"], [])
        self.run_script("--a", f"{ROOT}={stop}", "--pairs", "1", "--warmup", "0", "--steps", "Stop", code=3)
        self.assertIn("transcript=empty bytes=0", self.stdout)

    def test_within_noise_and_the_a_a_floor(self) -> None:
        entries = [("Stop", None, "big.sh", 5, None), ("Stop", None, "tiny.sh", 5, None)]
        wiring = {"repo": ROOT, "source": "x", "entries": entries}
        # A/A pairs run a,b then b,a then a,b: differences a - b are -1, +3, 0, IQR 2
        aa = iter([100, 101, 100, 103, 100, 100])

        def fake(spec, args, root, shim, w=None, steps=None):
            cmds = {e[2] for e in w["entries"]}
            wait = next(aa, 100) if len(cmds) == 2 else (99 if "big.sh" in cmds else 50)
            return {"failures": [], "wait_ms": wait, "event_wait_ms": {"Stop": wait},
                    "per_hook": [{"event": "Stop", "hook": c, "ms": wait} for c in sorted(cmds)]}

        args = mock.Mock(aa=3, pairs=2, loo_extend=4)
        with mock.patch.object(mhc, "run_trial", fake):
            out = mhc.loo_step(wiring, ("Stop", None), args, self.tmp)
        self.assertEqual(out["aa_iqr"], 2)
        big, tiny = out["hooks"]
        self.assertEqual((big["hook"], big["diff"]["median"], big["within_noise"], big["pairs"]),
                         ("Stop:big.sh", 50, False, 2))
        # +1 lies inside the A/A IQR: marked, and extended because it is within 2x
        self.assertEqual((tiny["diff"]["median"], tiny["within_noise"], tiny["pairs"]), (1, True, 4))

    def test_load_wait_is_capped_and_an_unreadable_load_fails(self) -> None:
        path = self.settings("lc", {"Stop": [hook(": stop")]})
        argv = ["--a", f"{ROOT}={path}", "--trust-commands", "--loo", "--aa", "1", "--pairs", "1",
                "--warmup", "0", "--steps", "Stop", "--max-load", "8", "--max-load-wait", "30",
                "--json", str(self.out)]
        for loads, why in (([1.0], "stayed at or above 8.0 for 30 s"), (None, "cannot be read")):
            seq = iter([[1.0]])  # run start reads fine
            with mock.patch.object(mhc, "load_average", lambda: next(seq, [9.0] if loads else None)), \
                    mock.patch.object(mhc, "time", mock.Mock(wraps=mhc.time)) as clock:
                clock.sleep.side_effect = lambda _: None  # the script's load wait only
                self.assertEqual(mhc.main(argv), 3)
            result = json.loads(self.out.read_text())
            self.assertIn(why, result["load_failure"])
            self.assertNotIn("Stop", result["loo"])
        with self.assertRaises(SystemExit):
            mhc.main([*argv[:-2], "--max-load", "-1"])

    def test_synthetic_mailbox_gives_each_trial_a_private_formation_home(self) -> None:
        path = self.tmp / "log.jsonl"
        mhc.synthetic_mailbox(path, 2800)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual([r["seq"] for r in rows], list(range(1, 2801)))
        self.assertTrue(1_300_000 < path.stat().st_size < 1_700_000)  # the live log: ~2,800 rows, 1.5 MB
        self.assertEqual(sum(r.get("kind") == "done" for r in rows), 466)
        self.assertEqual([r["to"] for r in rows[-3:]], ["peer-b", mhc.MAILBOX_SELF, mhc.MAILBOX_SELF])
        # each trial HOME holds its own copy and the repo's CLI; the environment pins the CLI to it
        probe = self.settings("mb", {"Stop": [hook(
            'test "$FORMATION_HOME" = "$HOME/.formation" && test "$FORMATION_TEST_FIXTURE" = 1 && '
            'test "$FORMATION_SELF" = measure-self && test "$(wc -l < "$FORMATION_HOME/mailbox/log.jsonl")" -eq 50 && '
            f'test "$(readlink "$(command -v formation)")" = "{ROOT}/plugins/harness-formation/bin/formation"')]})
        result = self.run_script("--a", f"{ROOT}={probe}", "--loo", "--aa", "1", "--pairs", "1", "--warmup", "0",
                                 "--steps", "Stop", "--mailbox-rows", "50")
        self.assertEqual(result["loo"]["Stop"]["invalid"], 0)
        self.assertEqual(result["mailbox"]["rows"], 50)
        self.assertIn("mailbox=synthetic rows=50", self.stdout)
        # without the option the scratch HOME holds no formation and no Formation home
        bare = self.settings("nb", {"Stop": [hook(
            'test -e "$HOME/.local/bin/formation" && exit 9; test -e "$HOME/.formation" && exit 9; '
            'test -z "$FORMATION_HOME$FORMATION_TEST_FIXTURE$FORMATION_SELF" || exit 9')]})
        self.run_script("--a", f"{ROOT}={bare}", "--pairs", "1", "--warmup", "0", "--steps", "Stop")

    def test_mailbox_cases_and_the_probe_count(self) -> None:
        state = f'$HOME/tmp/claude-mailbox-advisor/{SID}'
        # throttled: the advisor's state says a probe ran just now; the stand-in CLI run creates the registry
        probe = self.settings("pc", {"Stop": [hook(
            f'read -r a b c < "{state}" && test "$a $b" = "0 0" && test $(( $(date +%s) - c )) -lt 30 || exit 9; '
            'mkdir -p "$FORMATION_HOME/formation" && : > "$FORMATION_HOME/formation/registry.jsonl"')]})
        result = self.run_script("--a", f"{ROOT}={probe}", "--loo", "--aa", "2", "--pairs", "1", "--warmup", "0",
                                 "--steps", "Stop", "--mailbox-rows", "20", "--mailbox-case", "throttled")
        self.assertEqual(result["loo"]["Stop"]["cli_started"], [4, 4])
        self.assertEqual(result["mailbox"]["case"], "throttled")
        self.assertIn("formation CLI started in 4 of 4 A/A trials", self.stdout)
        # empty: no row to this worker; unread: the last two
        quiet = self.settings("pe", {"Stop": [hook(
            f'grep -q \'"to":"{mhc.MAILBOX_SELF}"\' "$FORMATION_HOME/mailbox/log.jsonl" && exit 9; '
            f'test -e "{state}" && exit 9; exit 0')]})
        result = self.run_script("--a", f"{ROOT}={quiet}", "--loo", "--aa", "1", "--pairs", "1", "--warmup", "0",
                                 "--steps", "Stop", "--mailbox-rows", "20", "--mailbox-case", "empty")
        self.assertEqual(result["loo"]["Stop"]["cli_started"], [0, 2])

    def test_monitor_steps_run_the_bash_gates(self) -> None:
        steps = mhc.parse_steps("PreToolUse:Monitor,PostToolUse:Monitor")
        pre = json.loads(mhc.payload(*steps[0], "tail -f log", self.tmp, "toolu_1"))
        post = json.loads(mhc.payload(*steps[1], "tail -f log", self.tmp, "toolu_1"))
        self.assertEqual((pre["tool_name"], sorted(pre["tool_input"])), ("Monitor", ["command", "description", "timeout_ms"]))
        self.assertEqual(sorted(post["tool_response"]), ["persistent", "taskId", "timeoutMs"])
        self.assertEqual(mhc.step_label(*steps[0]), "PreToolUse[Monitor]")
        path = self.settings("mo", {"PreToolUse": [hook(": gate", "Bash|Monitor|monitor"), hook(": bash", "Bash")]})
        result = self.run_script("--a", f"{ROOT}={path}", "--pairs", "1", "--warmup", "0",
                                 "--steps", "PreToolUse:Monitor")
        self.assertEqual([h["hook"] for h in result["a"]["trials"][0]["per_hook"]], [":"])

    def test_mailbox_proof_tells_a_scan_from_a_cli_that_only_started(self) -> None:
        # the real CLI behind the proof wrapper: a refused or failed call still creates the registry
        bad = self.settings("mp", {"Stop": [hook("formation inbox --count --bogus >/dev/null 2>&1; exit 0")]})
        result = self.run_script("--a", f"{ROOT}={bad}", "--loo", "--aa", "1", "--pairs", "1", "--warmup", "0",
                                 "--steps", "Stop", "--mailbox-rows", "20", "--mailbox-case", "empty",
                                 "--mailbox-proof")
        stop = result["loo"]["Stop"]
        self.assertEqual(stop["cli_started"], [2, 2])
        self.assertEqual(stop["scanned"], [0, 2])  # started twice, scanned never
        self.assertIn("inbox scans 0, other CLI answers (refused or failed) 2", self.stdout)
        self.assertTrue(result["mailbox"]["proof"])
        # a plain count: scanned outside tmux, refused (exit 8) under a tmux ancestor; each call is one or the other
        plain = self.settings("mq", {"Stop": [hook("formation inbox --count >/dev/null 2>&1; exit 0")]})
        result = self.run_script("--a", f"{ROOT}={plain}", "--loo", "--aa", "1", "--pairs", "1", "--warmup", "0",
                                 "--steps", "Stop", "--mailbox-rows", "20", "--mailbox-case", "empty",
                                 "--mailbox-proof")
        self.assertEqual(sum(result["loo"]["Stop"]["scanned"]), 2)

    def test_a_hook_that_leaves_background_work_is_named(self) -> None:
        # the background child stays in the hook's process group past the hook's answer
        path = self.settings("bg", {"Stop": [hook("sleep 2 </dev/null >/dev/null 2>&1 & exit 0"), hook(": quick")]})
        result = self.run_script("--a", f"{ROOT}={path}", "--loo", "--aa", "2", "--pairs", "1", "--warmup", "0",
                                 "--loo-extend", "0", "--steps", "Stop", code=4)
        left = {h["hook"]: h["left_group"] for h in result["loo"]["Stop"]["hooks"]}
        self.assertEqual(left, {"Stop:sleep": 4, "Stop::": 0})
        self.assertIn("left a running group in 4", self.stdout)

    def test_bad_wiring_exits_2(self) -> None:
        done = subprocess.run([sys.executable, str(SCRIPT), "--a", str(self.tmp)],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)


if __name__ == "__main__":
    unittest.main()
