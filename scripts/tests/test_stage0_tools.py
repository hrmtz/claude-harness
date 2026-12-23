#!/usr/bin/env python3
"""Checks for the stage 0 tools: #218 rule, advisory counter, documented commands."""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import signal
import site
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import issue218_verdict as v218  # noqa: E402
import measure_hook_cost as mhc  # noqa: E402

RESULTS = ROOT / "docs/designs/harness_lightening_stage0_results.md"
COUNTER = ROOT / "scripts/count_advisory_injections.py"
GUARD = ROOT / "plugins/harness-core/hooks/bash_command_guard.sh"
SOPS_FILE = "/Users/hrmtz/projects/creds-migration/secrets-template/hippocampus.enc.yaml"


class Issue218Test(unittest.TestCase):
    def windows(self, after, ext=None):
        return {"baseline": (988.7, 14, 14), "after": (after, 7, 7), "after+1w": (ext, 14, 14)}

    def test_thresholds(self) -> None:
        self.assertEqual(v218.verdict(741, 0), "A")
        self.assertEqual(v218.verdict(741, 1), "B (A demoted: correction incident)")
        self.assertEqual(v218.verdict(741.1, 0), "B")
        self.assertEqual(v218.verdict(889.9, 0), "B")
        self.assertEqual(v218.verdict(890, 0), "C")

    def test_contract_sql_and_no_day_count_requirement(self) -> None:
        sql = " ".join(v218.MEDIAN.split())
        self.assertIn("percentile_cont(0.5) WITHIN GROUP (ORDER BY output_tokens::numeric / NULLIF(responses, 0))", sql)
        self.assertIn("WHERE day BETWEEN %s AND %s AND responses > 0", sql)
        # six days with responses decide like seven: the contract SQL has no day count
        medians = self.windows(890.0)
        medians["after"] = (890.0, 6, 7)
        self.assertEqual(v218.decide(medians, 0), ["after window verdict: C"])

    def test_database_error_does_not_echo_the_dsn(self) -> None:
        marker = "dbname=x SECRETMARKER"

        class Error(Exception):
            pass

        def connect(dsn, **_):
            raise Error(f"invalid dsn: {dsn}")

        fake = types.SimpleNamespace(Error=Error, connect=connect)
        saved = sys.modules.get("psycopg2")
        sys.modules["psycopg2"] = fake
        os.environ["LT_S0_TEST_DSN"] = marker
        try:
            with self.assertRaises(SystemExit) as stop:
                v218.main(["--dsn-env", "LT_S0_TEST_DSN", "--correction-incidents", "0"])
        finally:
            del os.environ["LT_S0_TEST_DSN"]
            if saved is None:
                sys.modules.pop("psycopg2")
            else:
                sys.modules["psycopg2"] = saved
        self.assertNotIn("SECRETMARKER", str(stop.exception.code))
        self.assertIn("database error (Error)", str(stop.exception.code))

    def test_extension_and_undecidable(self) -> None:
        self.assertIn("not decidable", v218.decide(self.windows(None), 0)[0])
        self.assertEqual(v218.decide(self.windows(800.0, 700.0), 0),
                         ["after window verdict: B", "extended window verdict: A"])
        self.assertIn("not decidable", v218.decide(self.windows(800.0, None), 0)[1])
        self.assertEqual(v218.decide(self.windows(700.0, 950.0), 1),
                         ["after window verdict: B (A demoted: correction incident)",
                          "extended window verdict: C"])


def entry(kind: str, attachment: dict | None, stamp: dt.datetime | str, uid: str) -> str:
    row = {"type": kind, "uuid": uid, "sessionId": "s1",
           "timestamp": stamp if isinstance(stamp, str) else stamp.isoformat().replace("+00:00", "Z")}
    if attachment is not None:
        row["attachment"] = attachment
    return json.dumps(row)


class AdvisoryCounterTest(unittest.TestCase):
    def test_window_types_and_plain_stdout(self) -> None:
        now = dt.datetime.now(dt.timezone.utc)
        recent, old, future = now - dt.timedelta(hours=1), now - dt.timedelta(days=40), now + dt.timedelta(days=2)
        ctx = {"type": "hook_additional_context", "hookEvent": "PostToolUse",
               "content": ["📏 fat-output advisory: x"]}
        plain = {"type": "hook_success", "hookEvent": "SessionStart",
                 "content": "📬 formation inbox 2 件未読", "stdout": "📬 formation inbox 2 件未読"}
        json_form = {"type": "hook_success", "hookEvent": "SessionStart", "content": "",
                     "stdout": '{"hookSpecificOutput":{"additionalContext":"📬 formation inbox"}}'}
        timer = {"type": "hook_success", "hookEvent": "PreToolUse",
                 "content": "", "stdout": "polling loop in x"}
        lines = [
            entry("attachment", ctx, recent, "u1"),
            entry("attachment", ctx, recent, "u1"),               # duplicate uuid
            entry("attachment", ctx, old, "u2"),                  # before the window
            entry("attachment", ctx, future, "u3"),               # in the future
            entry("api-request-blob", ctx, recent, "u4"),         # same shape, not an attachment
            entry("attachment", ctx, recent.replace(tzinfo=None).isoformat(), "u5"),  # no zone: UTC
            entry("attachment", plain, recent, "u6"),             # plain SessionStart stdout
            entry("attachment", json_form, recent, "u7"),         # its JSON form is counted elsewhere
            entry("attachment", timer, recent, "u8"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "p").mkdir()
            (Path(tmp) / "p/s.jsonl").write_text("\n".join(lines) + "\n")
            done = subprocess.run([sys.executable, str(COUNTER), "--root", tmp, "--json"],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertEqual(result["per_hook"]["fat_output_advisor.sh"]["injections"], 2)
        self.assertEqual(result["per_hook"]["mailbox_unread_advisor.sh"]["injections"], 1)
        self.assertEqual(result["stdout_only"]["check_early_check_timer.sh"], 1)


class DocCommandsTest(unittest.TestCase):
    """The commands the results doc tells a worker to run pass the live guard."""

    def blocks(self, heading: str) -> list[str]:
        section = RESULTS.read_text().split(heading, 1)[1].split("\n## ", 1)[0]
        block = re.search(r"```bash\n(.*?)```", section, re.S).group(1)
        return [line for line in block.splitlines() if line.strip() and not line.startswith("#")]

    def test_each_command_passes_the_bash_guard(self) -> None:
        verdict = self.blocks("## 4. #218 verdict")
        chichibu = self.blocks("## 5. Commands for chichibu")
        self.assertTrue(any(" sops exec-env " + SOPS_FILE + " '" in c for c in verdict))
        self.assertFalse(any("sops" in c for c in chichibu))
        # a delete line would set off the live Sanada backup
        self.assertFalse(any(re.match(r"\s*rm\b", c) for c in verdict + chichibu))
        # nothing fetched is run before Git has checked it out at the full SHA
        self.assertFalse(any("curl" in c or "| bash" in c for c in chichibu))
        self.assertEqual(chichibu[-1], "bash <DIR>/scripts/stage0_chichibu.sh <SHA>")
        for c in chichibu[1:-1]:
            self.assertTrue(c.startswith(GIT_ISOLATED), c)
        self.assertFalse(any("$HOME" in c or "${" in c for c in verdict + chichibu))
        with tempfile.TemporaryDirectory() as home:
            enc = Path(home) / "hippocampus.enc.yaml"
            enc.write_text("PG_URL: ENC[AES256_GCM,data:aa,iv:bb,tag:cc,type:str]\n"
                           "sops:\n    version: 3.9.0\n")
            env = {"HOME": home, "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                   "PYTHONUSERBASE": site.getuserbase()}  # PyYAML may be a user install
            for command in verdict + chichibu:
                # the SOPS file exists only on the operator host; check the same line on a flat fixture
                checked = (command.replace(SOPS_FILE, str(enc)).replace("<SHA>", "0" * 40)
                           .replace("<venv with psycopg2>", "/opt/venv").replace("<checkout>", "/opt/src")
                           .replace("<DIR>", "/tmp/lt_s0_stage0_src.AbC123"))
                body = {"session_id": "00000000-0000-4000-8000-000000000000",
                        "hook_event_name": "PreToolUse", "tool_name": "Bash",
                        "tool_use_id": "toolu_test", "cwd": home,
                        "tool_input": {"command": checked}}
                done = subprocess.run(["bash", str(GUARD)], input=json.dumps(body),
                                      capture_output=True, text=True, env=env, timeout=60)
                self.assertEqual(done.returncode, 0, command)
                self.assertNotIn('"deny"', done.stdout, command)


DISPATCHER = """#!/usr/bin/env python3
# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1
import os, subprocess, sys, time
hook = sys.argv[2]
if hook == "hooks/fail.sh":
    sys.exit(5)
if hook == "hooks/hang.sh":
    ns = os.stat("/proc/self/ns/pid").st_ino if os.path.exists("/proc/self/ns/pid") else "-"
    with open(PIDS, "a") as f:
        f.write(f"{os.getpid()} {ns}\\n")
    time.sleep(60)
if hook == "hooks/comeback.sh" and "/shims" not in os.environ["PATH"] and not os.path.exists(PIDS + ".comeback"):
    # once, outside the shim trial: a detached child that remakes this trial's HOME after it is removed
    open(PIDS + ".comeback", "w").close()
    loop = ("import os, sys, time\\nwhile os.path.exists(sys.argv[1]):\\n    time.sleep(0.005)\\n"
            "os.makedirs(sys.argv[1])\\nopen(sys.argv[1] + '/receipt', 'w').write('x')")
    child = subprocess.Popen([sys.executable, "-c", loop, os.environ["HOME"]], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ns = os.stat("/proc/self/ns/pid").st_ino if os.path.exists("/proc/self/ns/pid") else "-"
    with open(PIDS, "a") as f:
        f.write(f"{child.pid} {ns}\\n")
if hook == "hooks/spawn.sh":
    # a detached child that keeps writing into the scratch HOME
    loop = ("import os, time\\nwhile True:\\n    os.makedirs(os.environ['HOME'], exist_ok=True)\\n"
            "    open(os.environ['HOME'] + '/recreated', 'w').close()\\n    time.sleep(0.02)")
    child = subprocess.Popen([sys.executable, "-c", loop], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ns = os.stat("/proc/self/ns/pid").st_ino if os.path.exists("/proc/self/ns/pid") else "-"
    with open(PIDS, "a") as f:
        f.write(f"{os.getpid()} {ns}\\n{child.pid} {ns}\\n")
    time.sleep(60)
"""
GIT_ISOLATED = 'env -i PATH="$PATH" HOME=<DIR> GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 git '
URL = "https://github.com/hrmtz/claude-harness.git"


def no_git_env(**extra: str) -> dict:
    """The test's environment without any GIT_* variable, user or system Git config."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", **extra)
    return env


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


def stat_line(pid: int, state: str, pgrp: int, threads: int) -> bytes:
    # fields 1-5, fields 6-19 as zeros, field 20 num_threads
    return f"{pid} (x) {state} 1 {pgrp} {'0 ' * 14}{threads} 0".encode()


def fake_proc(root: Path, table: dict) -> None:
    """A /proc stand-in: {pid: (state, pgrp, [task states][, num_threads])};
    num_threads defaults to the number of tasks listed."""
    if root.exists():
        shutil.rmtree(root)
    (root / "self").mkdir(parents=True)
    for pid, (state, pgrp, tasks, *threads) in table.items():
        threads = threads[0] if threads else len(tasks)
        (root / str(pid) / "task").mkdir(parents=True)
        (root / str(pid) / "stat").write_bytes(stat_line(pid, state, pgrp, threads))
        for i, task_state in enumerate(tasks):
            (root / str(pid) / "task" / str(pid + i)).mkdir()
            (root / str(pid) / "task" / str(pid + i) / "stat").write_bytes(
                stat_line(pid + i, task_state, pgrp, threads))


def pid_ns() -> str:
    path = "/proc/self/ns/pid"
    return str(os.stat(path).st_ino) if os.path.exists(path) else "-"


def recorded(pidfile: Path) -> tuple[list[int], list[int]]:
    """PIDs recorded in a pidfile: (in this test's PID namespace, in another).
    A PID from another namespace is never signalled from here; unshare
    --kill-child reaps those."""
    try:
        rows = [line.split() for line in pidfile.read_text().splitlines()]
    except OSError:
        return [], []
    return ([int(p) for p, ns in rows if ns == pid_ns()], [int(p) for p, ns in rows if ns != pid_ns()])


def kill_recorded(pidfile: Path) -> None:
    for pid in recorded(pidfile)[0]:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def settings_command(hook_name: str) -> str:
    return ('test -x "${HOME}/.local/bin/harness-hook" && '
            "grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' \"${HOME}/.local/bin/harness-hook\" "
            '2>/dev/null || exec bash "/nonexistent/x.sh"; '
            f'exec "${{HOME}}/.local/bin/harness-hook" harness-core hooks/{hook_name}')


class WrapperTest(unittest.TestCase):
    """Section 5 as written, against a local repository with a fake dispatcher,
    from a HOME whose Git config would run hooks on any checkout."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.tmp = Path(self.temp.name).resolve()
        self.outer = self.tmp / "outer"
        self.outer.mkdir()
        self.pids = self.tmp / "pids"
        repo = self.tmp / "repo"
        (repo / "scripts").mkdir(parents=True)
        (repo / "plugins/harness-core/bin").mkdir(parents=True)
        for name in ("stage0_chichibu.sh", "measure_hook_cost.py", "count_advisory_injections.py"):
            shutil.copy(ROOT / "scripts" / name, repo / "scripts")
        (repo / "plugins/harness-core/hooks").mkdir()
        shutil.copy(ROOT / "plugins/harness-core/hooks/admission_reminder.sh", repo / "plugins/harness-core/hooks")
        dispatcher = repo / "plugins/harness-core/bin/harness-hook"
        dispatcher.write_text(DISPATCHER.replace("PIDS", repr(str(self.pids))))
        dispatcher.chmod(0o755)
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
               "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]
        clean = no_git_env()  # an inherited GIT_DIR or GIT_INDEX_FILE would aim these at another repository
        subprocess.run(["git", "init", "-q", str(repo)], check=True, env=clean)
        subprocess.run([*git, "add", "."], check=True, env=clean)
        subprocess.run([*git, "commit", "-qm", "stub"], check=True, env=clean)
        self.sha = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True,
                                  env=clean).stdout.strip()
        self.repo = repo
        self.home = self.tmp / "home"
        (self.home / ".claude").mkdir(parents=True)
        # the live HOME's Git config could run code on init, fetch or checkout
        self.fired = self.tmp / "git_hook_fired"
        hooks = self.home / "githooks"
        hooks.mkdir()
        for name in ("post-checkout", "reference-transaction", "post-index-change", "fsmonitor"):
            (hooks / name).write_text(f"#!/bin/sh\necho {name} >> '{self.fired}'\n")
            (hooks / name).chmod(0o755)
        (self.home / ".gitconfig").write_text(
            f"[core]\n\thooksPath = {hooks}\n\tfsmonitor = {hooks}/fsmonitor\n"
            f"[init]\n\ttemplateDir = {self.tmp}/template\n")
        (self.tmp / "template/hooks").mkdir(parents=True)
        shutil.copy(hooks / "post-checkout", self.tmp / "template/hooks/post-checkout")
        # ... and so could an inherited Git environment, aimed at another repository
        self.decoy = self.tmp / "decoy"
        subprocess.run(["git", "init", "-q", str(self.decoy)], check=True, env=clean)
        self.decoy_config = (self.decoy / ".git/config").read_bytes()
        self.env = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                        TMPDIR=str(self.outer), HOME=str(self.home),
                        GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.hooksPath", GIT_CONFIG_VALUE_0=str(hooks),
                        GIT_CONFIG_PARAMETERS=f"'core.fsmonitor'='{hooks}/fsmonitor'",
                        GIT_DIR=str(self.decoy / ".git"), GIT_WORK_TREE=str(self.decoy),
                        GIT_INDEX_FILE=str(self.tmp / "outside_index"))
        # a directory that only looks like an earlier clone name: never touched
        self.bystander = self.outer / "lt_s0_src_notes"
        self.bystander.mkdir()
        (self.bystander / "keep").write_text("x")
        self.tree = self.checkout(self.sha)

    def tearDown(self) -> None:
        kill_recorded(self.pids)
        self.temp.cleanup()

    def section5(self) -> list[str]:
        return DocCommandsTest().blocks("## 5. Commands for chichibu")

    def checkout(self, sha: str) -> Path:
        """The checkout lines of section 5, as written, from the hostile HOME."""
        lines = self.section5()
        made = subprocess.run(lines[0].replace(" /tmp/", f" {self.outer}/"), shell=True, env=self.env,
                              capture_output=True, text=True, check=True).stdout.strip()
        for line in lines[1:-1]:
            line = line.replace("<DIR>", made).replace("<SHA>", sha).replace(URL, str(self.repo))
            done = subprocess.run(line, shell=True, env=self.env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, line + done.stderr)
        self.assertEqual(done.stdout.strip(), sha)  # the last checkout line prints HEAD
        self.assertFalse(self.fired.exists(), "a Git hook from the live HOME ran")
        return Path(made)

    def spawned(self) -> list[int]:
        return [p for group in recorded(self.pids) for p in group]

    def hooks(self, name: str) -> None:
        cfg = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": settings_command(name), "timeout": 120}]}]}}
        (self.home / ".claude/settings.json").write_text(json.dumps(cfg))

    def start(self, sha: str, env: dict | None = None) -> subprocess.Popen:
        line = self.section5()[-1].replace("<DIR>", str(self.tree)).replace("<SHA>", sha)
        return subprocess.Popen(["bash", "-c", line], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, env=env or self.env, start_new_session=True)

    def run_wrapper(self, sha: str) -> tuple[int, str]:
        proc = self.start(sha)
        out = proc.communicate(timeout=120)[0]
        return proc.returncode, out

    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.outer.iterdir()
                      if p != self.tree and p.name != "lt_s0_src_notes"
                      and not p.name.startswith("lt_s0_stage0_out."))

    def check_untouched(self) -> None:
        self.assertEqual((self.bystander / "keep").read_text(), "x")
        self.assertFalse(self.fired.exists(), "a Git hook from the live HOME ran")
        self.assertEqual((self.decoy / ".git/config").read_bytes(), self.decoy_config)
        self.assertFalse((self.decoy / ".git/FETCH_HEAD").exists())
        self.assertFalse((self.tmp / "outside_index").exists())
        clean = {"PATH": os.environ["PATH"], "HOME": "/dev/null", "GIT_CONFIG_GLOBAL": "/dev/null",
                 "GIT_CONFIG_NOSYSTEM": "1"}
        status = subprocess.run(["git", "--no-optional-locks", "-C", str(self.tree), "status", "--porcelain",
                                 "--ignored"], capture_output=True, text=True, env=clean)
        self.assertEqual((status.returncode, status.stdout), (0, ""))

    def test_section5_runs_and_shows_only_its_own_outputs(self) -> None:
        self.hooks("ok.sh")
        index = self.tree / ".git/index"
        before = (index.read_bytes(), index.stat().st_mtime_ns)
        code, first = self.run_wrapper(self.sha)
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before, "the checkout's index changed")
        self.assertEqual(code, 0, first)
        code, second = self.run_wrapper(self.sha)
        self.assertEqual(code, 0, second)
        dirs = [re.search(r"outputs of this run: (\S+) \((.*)\)", out).groups() for out in (first, second)]
        self.assertNotEqual(dirs[0][0], dirs[1][0])
        self.assertEqual(dirs[0][1].strip(), "measure.json")
        self.assertEqual(self.leftovers(), [])
        self.check_untouched()

    def test_measurement_failure_fails_the_run_and_leaves_no_empty_dir(self) -> None:
        self.hooks("fail.sh")
        code, out = self.run_wrapper(self.sha)
        self.assertNotEqual(code, 0, out)
        self.assertIn("measure_hook_cost exit=3", out)
        self.assertEqual(self.leftovers(), [])
        # the failed run wrote its JSON (with the INVALID rows); nothing else is kept
        self.assertEqual([p.name for p in self.outer.glob("lt_s0_stage0_out.*/*")], ["measure.json"])
        # a refused settings command ends the measurement before any JSON: no empty dir stays
        for old in self.outer.glob("lt_s0_stage0_out.*"):
            shutil.rmtree(old)
        (self.home / ".claude/settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"hooks": [{"type": "command", "command": "touch /tmp/escaped"}]}]}}))
        code, out = self.run_wrapper(self.sha)
        self.assertIn("measure_hook_cost exit=2", out)
        self.assertNotEqual(code, 0, out)
        self.assertEqual(list(self.outer.glob("lt_s0_stage0_out.*")), [])
        self.check_untouched()

    def test_refuses_anything_but_a_clean_checkout_of_the_sha(self) -> None:
        self.hooks("ok.sh")
        other = self.sha[:-1] + ("0" if self.sha[-1] != "0" else "1")
        for sha in ("abc", other):
            code, out = self.run_wrapper(sha)
            self.assertEqual(code, 2, out)
        # a status that fails (damaged index) is not a clean status
        (self.tree / "untracked").write_text("x")
        index = self.tree / ".git/index"
        intact = index.read_bytes()
        index.write_bytes(b"DIRC broken")
        code, out = self.run_wrapper(self.sha)
        self.assertEqual(code, 2, out)
        self.assertIn("not a clean checkout", out)
        index.write_bytes(intact)
        (self.tree / "untracked").unlink()
        (self.tree / "scripts/measure_hook_cost.py").write_text("raise SystemExit(0)\n")
        code, out = self.run_wrapper(self.sha)
        self.assertEqual(code, 2, out)
        self.assertIn("not a clean checkout", out)
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(list(self.outer.glob("lt_s0_stage0_out.*")), [])
        self.assertEqual((self.bystander / "keep").read_text(), "x")

    def test_cleanup_never_signals_a_pid_from_another_namespace(self) -> None:
        self.pids.write_text("7 4026531836x\n8 4026531836x\n")
        with mock.patch("os.kill") as kill:
            kill_recorded(self.pids)
            self.tearDown()
        kill.assert_not_called()
        self.temp = tempfile.TemporaryDirectory()  # tearDown runs again after this test

    def test_sigterm_stops_the_hooks_it_started_and_kills_nothing_else(self) -> None:
        self.hooks("spawn.sh")
        proc = self.start(self.sha)
        deadline = time.time() + 60
        while time.time() < deadline and not self.spawned():
            time.sleep(0.05)
        self.assertTrue(self.spawned(), "the hook did not start")
        time.sleep(0.3)  # the child is writing
        os.killpg(proc.pid, signal.SIGTERM)
        out = proc.communicate(timeout=60)[0]
        self.assertNotEqual(proc.returncode, 0, out)
        time.sleep(0.5)
        own, other = recorded(self.pids)
        if other:  # ran in a PID namespace: unshare --kill-child took them; nothing to signal from here
            self.assertEqual(own, [])
            self.assertEqual(self.leftovers(), [], out)
        else:
            hook, child = own
            self.assertFalse(alive(hook), "the hook it started survived")
            # left its hook's process group outside a namespace: never signalled. Whether
            # the run sees it depends on timing (the documented limit); it is not killed.
            self.assertTrue(alive(child))
        self.assertEqual(list(self.outer.glob("lt_s0_stage0_out.*")), [])
        self.check_untouched()

    def test_what_the_measurement_leaves_is_kept_by_the_wrapper(self) -> None:
        self.hooks("comeback.sh")
        code, out = self.run_wrapper(self.sha)
        own, other = recorded(self.pids)
        if other:  # ran in a PID namespace: the child died with its trial; nothing came back
            self.skipTest("trials ran in a PID namespace")
        self.assertTrue(own, out)
        deadline = time.time() + 10
        while time.time() < deadline and alive(own[0]):
            time.sleep(0.05)
        self.assertNotEqual(code, 0, out)
        self.assertIn("measure_hook_cost exit=4", out)
        self.assertIn("not removed: something not made by this run", out)
        receipts = list(self.outer.glob("lt_s0_stage0.*/measure/*/trial.*/receipt"))
        self.assertEqual([r.read_text() for r in receipts], ["x"], out)
        self.assertEqual(list(self.outer.glob("lt_s0_stage0.*/tree")), [])  # its own extract is gone
        for work in self.outer.glob("lt_s0_stage0.*"):
            shutil.rmtree(work)
        self.check_untouched()

    def test_a_second_term_during_cleanup_leaves_nothing(self) -> None:
        self.hooks("hang.sh")
        # an rm that reports its start and holds until the second TERM has been sent
        shims, started, go = self.tmp / "rmshim", self.tmp / "rm_started", self.tmp / "rm_go"
        shims.mkdir()
        (shims / "rm").write_text(f"#!/bin/sh\ntouch '{started}'\n"
                                  f"while [ ! -e '{go}' ]; do sleep 0.01; done\nexec /bin/rm \"$@\"\n")
        (shims / "rm").chmod(0o755)
        proc = self.start(self.sha, dict(self.env, PATH=f"{shims}{os.pathsep}{self.env['PATH']}"))
        deadline = time.time() + 60
        while time.time() < deadline and not self.spawned():
            time.sleep(0.05)
        self.assertTrue(self.spawned(), "the hook did not start")
        os.killpg(proc.pid, signal.SIGTERM)
        while time.time() < deadline and not started.exists():
            time.sleep(0.01)
        self.assertTrue(started.exists(), "cleanup did not start its rm")
        os.kill(proc.pid, signal.SIGTERM)  # the wrapper only: the rm must not die of it
        time.sleep(0.2)
        go.touch()
        out = proc.communicate(timeout=60)[0]
        self.assertNotEqual(proc.returncode, 0, out)
        self.assertEqual(self.leftovers(), [], out)
        self.assertEqual(list(self.outer.glob("lt_s0_stage0_out.*")), [], out)
        self.check_untouched()


class GitEnvironmentTest(unittest.TestCase):
    def test_an_inherited_git_environment_reaches_no_other_repository(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp) / "other"
            subprocess.run(["git", "init", "-q", str(other)], check=True, env=no_git_env())
            (other / "untracked").write_text("x")
            before = sorted(str(p.relative_to(other)) for p in other.rglob("*"))
            env = dict(os.environ, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other),
                       GIT_INDEX_FILE=str(Path(tmp) / "index"))
            done = subprocess.run([sys.executable, "-B", __file__,
                                   "WrapperTest.test_cleanup_never_signals_a_pid_from_another_namespace"],
                                  capture_output=True, text=True, env=env, timeout=300)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(sorted(str(p.relative_to(other)) for p in other.rglob("*")), before)
            self.assertFalse((Path(tmp) / "index").exists())


THREAD = 'import ctypes, threading, time\ndef beat():\n    while True:\n        time.sleep(0.025)\nthreading.Thread(target=beat).start()\ntime.sleep(0.1)\nctypes.CDLL(None).pthread_exit(None)  # the main thread ends; the other one runs on\n'


RECREATE = """import os, subprocess, sys, time
interval, pidfile = sys.argv[1], sys.argv[2]
# not in the shim trial: on Linux it may run under strace -f, which would follow the loop forever
if not os.path.exists(pidfile) and "/shims" not in os.environ["PATH"]:
    # left its hook's process group: keeps recreating this trial's HOME after it is removed
    loop = f"import os, time\\nwhile True:\\n    os.makedirs({os.environ['HOME']!r}, exist_ok=True)\\n    time.sleep({interval})"
    child = subprocess.Popen([sys.executable, "-c", loop], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(pidfile, "w") as f:
        f.write(str(child.pid))
time.sleep(0.2)
"""


class MeasureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.tmp = Path(self.temp.name).resolve()
        self.repo = self.tmp / "repo"
        (self.repo / "plugins/harness-core/bin").mkdir(parents=True)
        (self.repo / "plugins/harness-core/bin/harness-hook").write_text(DISPATCHER.replace("PIDS", "''"))
        (self.tmp / "recreate.py").write_text(RECREATE)
        (self.tmp / "measure").mkdir()

    def tearDown(self) -> None:
        for pidfile in self.tmp.glob("pid.*"):
            try:
                os.kill(int(pidfile.read_text()), signal.SIGKILL)
            except (OSError, ValueError):
                pass
        time.sleep(0.2)  # a write already under way lands before the directory goes
        self.temp.cleanup()

    def measure(self, command: str, *extra: str) -> subprocess.CompletedProcess:
        settings = self.tmp / "settings.json"
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}}))
        return subprocess.run([sys.executable, "-B", str(ROOT / "scripts/measure_hook_cost.py"),
                               "--a", f"{self.repo}={settings}", "--trust-commands", "--no-namespace",
                               "--warmup", "0", *extra], capture_output=True, text=True, timeout=120,
                              env=dict(os.environ, TMPDIR=str(self.tmp / "measure")))

    def test_a_recreated_trial_home_fails_the_run(self) -> None:
        for interval in ("0.02", "0.06", "0.12"):
            pidfile = self.tmp / f"pid.{interval}"
            done = self.measure(f"{sys.executable} -B {self.tmp / 'recreate.py'} {interval} {pidfile}",
                                "--pairs", "3")
            self.assertTrue(pidfile.exists(), done.stderr)
            self.assertEqual(done.returncode, 4, f"interval {interval}: {done.stdout}{done.stderr}")
            self.assertIn("a removed trial HOME came back after trial(s) ", done.stderr)

    def test_a_home_back_during_the_final_check_fails_the_run(self) -> None:
        root = self.tmp / "root"
        root.mkdir()

        def come_back(_pgid):  # a trial HOME reappears while the groups are checked
            (root / "trial.x").mkdir()
            return False

        with mock.patch.object(mhc, "GROUPS", [1]), mock.patch.object(mhc, "RECREATED", []), \
                mock.patch.object(mhc, "TRIALS_DONE", ["a"] * 3), mock.patch.object(mhc, "group_alive", come_back):
            why = mhc.remove_root(root, completed=True)
        self.assertIn("a removed trial HOME came back after trial(s) 3", why or "")
        self.assertTrue((root / "trial.x").is_dir(), "what came back is not this run's to delete")
        shutil.rmtree(root)
        # interrupted: the HOME of the trial in progress goes with the root, no finding
        root.mkdir()
        (root / "trial.y").mkdir()
        with mock.patch.object(mhc, "GROUPS", []), mock.patch.object(mhc, "RECREATED", []):
            self.assertIsNone(mhc.remove_root(root, completed=False))
        self.assertFalse(root.exists())

    def test_a_tree_at_the_root_path_after_rmdir_is_kept_and_fails_the_run(self) -> None:
        root = self.tmp / "root"
        root.mkdir()
        rmdir = Path.rmdir

        def rmdir_then_replace(path):  # another process makes a new tree at the same path
            rmdir(path)
            (path / "trial.x").mkdir(parents=True)
            (path / "trial.x/receipt").write_text("x")

        with mock.patch.object(mhc, "GROUPS", []), mock.patch.object(mhc, "RECREATED", []), \
                mock.patch.object(Path, "rmdir", rmdir_then_replace):
            why = mhc.remove_root(root, completed=True)
        self.assertIn("still being written to", why or "")
        self.assertEqual((root / "trial.x/receipt").read_text(), "x")

    def test_a_member_handing_over_while_scanned_counts_as_alive(self) -> None:
        fake = self.tmp / "proc"
        pgid = 4242

        def scan(handover):
            calls = []
            real = mhc.proc_stat

            def stat(path):
                calls.append(path)
                if len(calls) == 1 and handover == "after listing":
                    # listed: only 100. Before its stat is read it forks 101 and exits.
                    fake_proc(fake, {100: ("Z", pgid, ["Z"]), 101: ("S", pgid, ["S"])})
                    return real(path)
                got = real(path)
                if len(calls) == 1 and handover == "after stat":
                    # 100 was read alive; then it forks 101 and exits
                    fake_proc(fake, {100: ("Z", pgid, ["Z"]), 101: ("S", pgid, ["S"])})
                return got

            fake_proc(fake, {100: ("S", pgid, ["S"])})
            with mock.patch.object(mhc, "PROC", str(fake)), mock.patch.object(mhc, "proc_stat", stat), \
                    mock.patch("os.killpg"):
                return mhc.group_alive(pgid)

        self.assertTrue(scan("after listing"))
        self.assertTrue(scan("after stat"))
        with mock.patch.object(mhc, "PROC", str(fake)), mock.patch("os.killpg"):
            fake_proc(fake, {100: ("Z", pgid, ["Z"]), 102: ("S", 7, ["S"])})
            self.assertFalse(mhc.group_alive(pgid))  # zombies only, the same in two scans
            fake_proc(fake, {100: ("Z", pgid, ["Z", "S"])})
            self.assertTrue(mhc.group_alive(pgid))  # its main thread exited, another runs
            fake_proc(fake, {102: ("S", 7, ["S"])})
            self.assertTrue(mhc.group_alive(pgid))  # signal 0 found a member no scan sees
        self.assertTrue(self.handover_chain(fake, pgid))  # never settles: counted as alive

    def test_a_thread_handing_over_or_a_failed_listing_counts_as_alive(self) -> None:
        fake = self.tmp / "proc"
        pgid = 4242
        real = mhc.proc_stat

        def stat(path):  # each listed worker thread hands over to a new one before its stat is read
            tid = int(path.split("/")[-2]) if "/task/" in path else 100
            if tid != 100:
                shutil.rmtree(fake / f"100/task/{tid}")
                (fake / f"100/task/{tid + 1}").mkdir()
                (fake / f"100/task/{tid + 1}/stat").write_bytes(stat_line(tid + 1, "S", pgid, 2))
            return real(path)

        listdir = os.listdir
        with mock.patch.object(mhc, "PROC", str(fake)), mock.patch("os.killpg"):
            fake_proc(fake, {100: ("Z", pgid, ["Z", "S"])})
            with mock.patch.object(mhc, "proc_stat", stat):
                self.assertTrue(mhc.group_alive(pgid))
            fake_proc(fake, {100: ("Z", pgid, ["Z"])})
            self.assertFalse(mhc.group_alive(pgid))  # control: a single zombie

            calls = []

            def second_fails(path):
                if path == str(fake):
                    calls.append(path)
                    if len(calls) == 2:
                        raise PermissionError(path)
                return listdir(path)

            with mock.patch.object(mhc.os, "listdir", second_fails):
                self.assertTrue(mhc.group_alive(pgid))  # undecided, not an exception

    def test_a_group_reaped_while_scanned_is_gone(self) -> None:
        fake, pgid = self.tmp / "proc", 4242
        fake_proc(fake, {100: ("Z", pgid, ["Z"])})
        real = mhc.zombie_members

        def reaped(group):  # its last zombie is reaped right after the first scan
            got = real(group)
            fake_proc(fake, {})
            return got

        with mock.patch.object(mhc, "PROC", str(fake)), mock.patch.object(mhc, "zombie_members", reaped), \
                mock.patch("os.killpg", side_effect=[None, ProcessLookupError()]):
            self.assertFalse(mhc.group_alive(pgid))
        with mock.patch.object(mhc, "PROC", str(fake)), mock.patch("os.killpg"):
            self.assertTrue(mhc.group_alive(pgid))  # control: signal 0 still finds a member no scan sees

    def test_a_thread_missing_from_the_task_list_counts_as_alive(self) -> None:
        fake, pid = self.tmp / "proc", os.getpid()  # alive() signals the pid: use one that exists
        fake_proc(fake, {pid: ("Z", pid, ["Z"], 2)})  # only the zombie main thread listed, two threads
        self.assertTrue(alive(pid, str(fake)))
        with mock.patch.object(mhc, "PROC", str(fake)), mock.patch("os.killpg"):
            self.assertTrue(mhc.group_alive(pid))
            fake_proc(fake, {pid: ("Z", pid, ["Z"])})  # control: one zombie, one thread
            self.assertFalse(mhc.group_alive(pid))
        self.assertFalse(alive(pid, str(fake)))

    def handover_chain(self, fake: Path, pgid: int) -> bool:
        """Members that keep forking a successor and exiting: a new zombie set every scan."""
        listdir = os.listdir
        state = {"next": 100}

        def changing(path):
            if path == str(fake):
                table = {pid: ("Z", pgid, ["Z"]) for pid in range(100, state["next"] + 1)}
                fake_proc(fake, table)
                state["next"] += 1
            return listdir(path)

        with mock.patch.object(mhc, "PROC", str(fake)), mock.patch("os.killpg"), \
                mock.patch.object(mhc.os, "listdir", changing):
            return mhc.group_alive(pgid)

    @unittest.skipUnless(sys.platform.startswith("linux"), "/proc tasks are Linux only")
    def test_a_member_whose_main_thread_exited_is_alive(self) -> None:
        proc = subprocess.Popen([sys.executable, "-c", THREAD], start_new_session=True)
        try:
            deadline = time.time() + 10
            while time.time() < deadline and mhc.proc_stat(f"/proc/{proc.pid}/stat")[0] != b"Z":
                time.sleep(0.01)
            self.assertEqual(mhc.proc_stat(f"/proc/{proc.pid}/stat")[0], b"Z")
            self.assertTrue(mhc.group_alive(proc.pid))  # its second thread still runs
            self.assertTrue(alive(proc.pid))
        finally:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()

    @unittest.skipUnless(sys.platform.startswith("linux"), "/proc is Linux only")
    def test_a_command_name_that_is_not_utf8_does_not_break_the_check(self) -> None:
        link = self.tmp / "review-worker-\u3042"  # the kernel keeps 15 bytes: a broken UTF-8 tail
        # not sleep: a multi-call coreutils exits at once under an unknown name
        link.symlink_to(sys.executable)
        proc = subprocess.Popen([str(link), "-c", "import time; time.sleep(30)"], start_new_session=True)
        try:
            time.sleep(0.5)
            self.assertIsNone(proc.poll())
            self.assertEqual(Path(f"/proc/{proc.pid}/stat").read_bytes().split(b" (", 1)[1][:15],
                             "review-worker-\u3042".encode()[:15])
            self.assertTrue(mhc.group_alive(proc.pid))
            self.assertEqual(mhc.zombie_members(-1), frozenset())  # a scan over every process, this one included
        finally:
            proc.kill()
            proc.wait()

    def test_a_signal_while_the_root_is_made_leaves_no_root(self) -> None:
        settings = self.tmp / "settings.json"
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "true"}]}]}}))
        code = """import os, signal, sys, tempfile
sys.path.insert(0, sys.argv[1])
import measure_hook_cost as m
real, signum, made = tempfile.mkdtemp, int(sys.argv[2]), sys.argv[3]

def mkdtemp(*a, **k):
    d = real(*a, **k)
    if k.get("prefix") == "measure_hook_cost.":
        open(made, "w").write(d)
        os.kill(os.getpid(), signum)  # arrives right after the root exists, before the cleanup is armed
    return d

m.tempfile.mkdtemp = mkdtemp
sys.exit(m.main(sys.argv[4:]))
"""
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            made = self.tmp / f"made.{signum}"
            done = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "scripts"), str(int(signum)),
                                   str(made), "--a", f"{self.repo}={settings}", "--trust-commands",
                                   "--no-namespace", "--warmup", "0", "--pairs", "1"],
                                  capture_output=True, text=True, timeout=60,
                                  env=dict(os.environ, TMPDIR=str(self.tmp / "measure")))
            self.assertEqual(done.returncode, 128 + signum, done.stderr)
            self.assertFalse(Path(made.read_text()).exists(), f"signal {signum}: the root was left")

    def test_pairs_must_be_positive(self) -> None:
        for pairs in ("0", "-1"):
            done = self.measure("true", "--pairs", pairs)
            self.assertEqual(done.returncode, 2, done.stdout)
            self.assertIn("argument --pairs: must be at least 1", done.stderr)
        self.assertEqual(self.measure("true", "--pairs", "1").returncode, 0)

    @unittest.skipUnless(sys.platform.startswith("linux"), "zombies stay unreaped only on Linux")
    def test_a_group_of_only_zombies_is_not_alive(self) -> None:
        zombie = subprocess.Popen(["true"], start_new_session=True)
        stat = Path(f"/proc/{zombie.pid}/stat")
        deadline = time.time() + 10
        while time.time() < deadline and stat.read_text().rsplit(")", 1)[1].split()[0] != "Z":
            time.sleep(0.01)
        live = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            self.assertFalse(mhc.group_alive(zombie.pid))  # signal 0 alone would find it
            self.assertTrue(mhc.group_alive(live.pid))
        finally:
            live.kill()
            live.wait()
            zombie.wait()


if __name__ == "__main__":
    unittest.main()
