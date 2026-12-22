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

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import issue218_verdict as v218  # noqa: E402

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
        # a delete line would set off the live Sanada backup; the wrapper removes the clone
        self.assertFalse(any(re.match(r"\s*rm\b", c) for c in verdict + chichibu))
        self.assertEqual(chichibu, ["curl -fsSL https://raw.githubusercontent.com/hrmtz/claude-harness/"
                                    "<SHA>/scripts/stage0_chichibu.sh | bash -s <SHA>"])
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
                           .replace("<venv with psycopg2>", "/opt/venv").replace("<checkout>", "/opt/src"))
                body = {"session_id": "00000000-0000-4000-8000-000000000000",
                        "hook_event_name": "PreToolUse", "tool_name": "Bash",
                        "tool_use_id": "toolu_test", "cwd": home,
                        "tool_input": {"command": checked}}
                done = subprocess.run(["bash", str(GUARD)], input=json.dumps(body),
                                      capture_output=True, text=True, env=env, timeout=60)
                self.assertEqual(done.returncode, 0, command)
                self.assertNotIn('"deny"', done.stdout, command)


DISPATCHER = '''#!/usr/bin/env python3
# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1
import os, subprocess, sys, time
hook = sys.argv[2]
if hook == "hooks/fail.sh":
    sys.exit(5)
if hook == "hooks/spawn.sh":
    # a detached child that keeps writing into the scratch HOME
    loop = "import os, time\\nwhile True:\\n    open(os.environ['HOME'] + '/recreated', 'w').close()\\n    time.sleep(0.02)"
    child = subprocess.Popen([sys.executable, "-c", loop], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(PIDS, "a") as f:
        f.write(f"{child.pid}\\n")
    time.sleep(60)
'''


def settings_command(hook_name: str) -> str:
    return ('test -x "${HOME}/.local/bin/harness-hook" && '
            "grep -Fqx '# HARNESS_HOOK_DISPATCHER_ID=claude-harness/v1' \"${HOME}/.local/bin/harness-hook\" "
            '2>/dev/null || exec bash "/nonexistent/x.sh"; '
            f'exec "${{HOME}}/.local/bin/harness-hook" harness-core hooks/{hook_name}')


class WrapperTest(unittest.TestCase):
    """stage0_chichibu.sh against a local repository with a fake dispatcher."""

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
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "stub"], check=True)
        self.sha = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.repo = repo
        self.home = self.tmp / "home"
        (self.home / ".claude").mkdir(parents=True)
        # a directory that only looks like the old clone name: never touched
        self.bystander = self.outer / "lt_s0_src_notes"
        self.bystander.mkdir()
        (self.bystander / "keep").write_text("x")

    def tearDown(self) -> None:
        for pid in self.spawned():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.temp.cleanup()

    def spawned(self) -> list[int]:
        return [int(x) for x in self.pids.read_text().split()] if self.pids.exists() else []

    def hooks(self, name: str) -> None:
        cfg = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": settings_command(name), "timeout": 120}]}]}}
        (self.home / ".claude/settings.json").write_text(json.dumps(cfg))

    def start(self, sha: str, piped: bool = False) -> subprocess.Popen:
        env = dict(os.environ, TMPDIR=str(self.outer), HOME=str(self.home), STAGE0_REPO=str(self.repo))
        script = self.repo / "scripts/stage0_chichibu.sh"
        argv = ["bash", "-s", sha] if piped else ["bash", str(script), sha]
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE if piped else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                                start_new_session=True)
        if piped:
            proc.stdin.write(script.read_text())
            proc.stdin.close()
        return proc

    def run_wrapper(self, sha: str, piped: bool = False) -> tuple[int, str]:
        proc = self.start(sha, piped)
        out = proc.stdout.read()
        return proc.wait(timeout=120), out

    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.outer.iterdir()
                      if p.name != "lt_s0_src_notes" and not p.name.startswith("lt_s0_stage0_out."))

    def tearDown_check_bystander(self) -> None:
        self.assertEqual((self.bystander / "keep").read_text(), "x")

    def test_piped_run_succeeds_and_shows_only_its_own_outputs(self) -> None:
        self.hooks("ok.sh")
        code, first = self.run_wrapper(self.sha, piped=True)
        self.assertEqual(code, 0, first)
        code, second = self.run_wrapper(self.sha)
        self.assertEqual(code, 0, second)
        dirs = [re.search(r"outputs of this run: (\S+) \((.*)\)", out).groups() for out in (first, second)]
        self.assertNotEqual(dirs[0][0], dirs[1][0])
        self.assertEqual(dirs[0][1].strip(), "measure.json")
        self.assertEqual(self.leftovers(), [])
        self.tearDown_check_bystander()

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
        self.tearDown_check_bystander()

    def test_bad_or_unknown_sha_deletes_nothing(self) -> None:
        self.hooks("ok.sh")
        for sha in ("abc", "0" * 40):
            code, out = self.run_wrapper(sha)
            self.assertEqual(code, 2, out)
            self.assertEqual(self.leftovers(), [])
            self.assertEqual(list(self.outer.glob("lt_s0_stage0_out.*")), [])
        self.tearDown_check_bystander()

    def test_sigterm_kills_detached_hook_children_before_removal(self) -> None:
        self.hooks("spawn.sh")
        proc = self.start(self.sha)
        deadline = time.time() + 60
        while time.time() < deadline and not self.spawned():
            time.sleep(0.05)
        self.assertTrue(self.spawned(), "the hook did not start")
        time.sleep(0.3)  # the child is writing
        os.killpg(proc.pid, signal.SIGTERM)
        out = proc.stdout.read()
        self.assertNotEqual(proc.wait(timeout=60), 0, out)
        time.sleep(0.5)
        self.assertEqual(self.leftovers(), [], out)
        self.assertEqual(list(self.outer.glob("lt_s0_stage0_out.*")), [])
        for pid in self.spawned():
            with self.assertRaises(ProcessLookupError, msg=f"detached child {pid} survived"):
                os.kill(pid, 0)
        self.tearDown_check_bystander()




if __name__ == "__main__":
    unittest.main()
