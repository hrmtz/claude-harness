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
        self.assertTrue(chichibu[-1].endswith("stage0_chichibu.sh <SHA> --remove-clone"))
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


STUB_MEASURE = 'import os, sys, tempfile, time\ntempfile.mkdtemp(prefix="measure_hook_cost.")\ntime.sleep(float(os.environ.get("STUB_SLEEP", "0")))\nrc = int(os.environ.get("STUB_RC", "0"))\nif rc == 0:\n    open(sys.argv[sys.argv.index("--json") + 1], "w").write("{}")\nsys.exit(rc)\n'


class WrapperTest(unittest.TestCase):
    """stage0_chichibu.sh with stub measurement scripts in a throwaway clone."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.tmp = Path(self.temp.name).resolve()
        self.outer = self.tmp / "outer"
        self.outer.mkdir()
        self.clone = self.tmp / "lt_s0_src_test"
        (self.clone / "scripts").mkdir(parents=True)
        (self.clone / "plugins").mkdir()
        (self.clone / "plugins/README").write_text("stub\n")
        shutil.copy(ROOT / "scripts/stage0_chichibu.sh", self.clone / "scripts")
        (self.clone / "scripts/measure_hook_cost.py").write_text(STUB_MEASURE)
        (self.clone / "scripts/count_advisory_injections.py").write_text("print('count')\n")
        git = ["git", "-C", str(self.clone), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(["git", "init", "-q", str(self.clone)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "stub"], check=True)
        self.sha = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def start(self, *extra: str, **env: str) -> subprocess.Popen:
        full = dict(os.environ, TMPDIR=str(self.outer), HOME=str(self.tmp), **env)
        return subprocess.Popen(["bash", str(self.clone / "scripts/stage0_chichibu.sh"), self.sha, *extra],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=full,
                                start_new_session=True)

    def run_wrapper(self, *extra: str, **env: str) -> tuple[int, str]:
        proc = self.start(*extra, **env)
        out, _ = proc.communicate(timeout=60)
        return proc.returncode, out

    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.outer.iterdir() if not p.name.startswith("lt_s0_stage0_out."))

    def test_measurement_failure_fails_the_run(self) -> None:
        code, out = self.run_wrapper(STUB_RC="3")
        self.assertNotEqual(code, 0, out)
        self.assertIn("measure_hook_cost exit=3", out)
        self.assertEqual(self.leftovers(), [])

    def test_each_run_shows_only_its_own_outputs(self) -> None:
        code, first = self.run_wrapper()
        self.assertEqual(code, 0, first)
        code, second = self.run_wrapper(STUB_RC="2")
        self.assertNotEqual(code, 0)
        dirs = [re.search(r"outputs of this run: (\S+) \((.*)\)", out).groups() for out in (first, second)]
        self.assertNotEqual(dirs[0][0], dirs[1][0])
        self.assertEqual((dirs[0][1].strip(), dirs[1][1].strip()), ("measure.json", ""))

    def test_sigterm_leaves_no_trial_files_and_removes_the_clone(self) -> None:
        proc = self.start("--remove-clone", STUB_SLEEP="30")
        deadline = time.time() + 20
        while time.time() < deadline and not any(self.outer.glob("lt_s0_stage0.*/tmp/measure_hook_cost.*")):
            time.sleep(0.1)
        self.assertTrue(any(self.outer.glob("lt_s0_stage0.*/tmp/measure_hook_cost.*")))
        os.killpg(proc.pid, signal.SIGTERM)
        proc.communicate(timeout=30)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.leftovers(), [])
        self.assertFalse(self.clone.exists())

    def test_remove_clone_needs_the_clone_name(self) -> None:
        renamed = self.tmp / "keepme"
        self.clone.rename(renamed)
        self.clone = renamed
        code, out = self.run_wrapper("--remove-clone")
        self.assertEqual(code, 2, out)
        self.assertTrue(renamed.exists())


if __name__ == "__main__":
    unittest.main()
