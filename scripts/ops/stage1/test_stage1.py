"""Synthetic hosts and mocked system commands only. No live scheduler, PG, SOPS or R2."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess as sp
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import database
import recover
import run
import schedule

PUBLIC = "age1" + "a" * 58
FP = hashlib.sha256(PUBLIC.encode()).hexdigest()
CRON = (f"# unchanged\n30 3 * * * unrelated\n30 4 * * * agent-session-backup claude\n"
        f"45 4 * * * {run.HOME}/.local/bin/agent-session-backup codex\n"
        "0 3,13,19 * * * bash ~/projects/hippocampus-mcp/scripts/cron_ingest.sh >>~/logs/ingest 2>&1\n").encode()


def encrypted(path, *fields, recipient=PUBLIC):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{key}: ENC[synthetic]\n" for key in fields)
                    + f"sops:\n    age:\n        - recipient: {recipient}\n")


class Cases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.conf = self.home / ".config/agent-session-backup/stage1"
        self.conf.mkdir(parents=True)

    def test_flat_metadata_and_scope(self):
        file = self.conf / "writer.enc.yaml"
        encrypted(file, "X")
        self.assertEqual(run.metadata(file), ({"X"}, {FP: PUBLIC}))
        with self.assertRaises(SystemExit):
            run.protected({"own": "missing"}, [file], ["/usr/bin/false"])
        for invalid in ("nested:\n  child: ENC[value]\n", "X: [1]\n", "X: ENC[other]\n"):
            encrypted(file, "X")
            file.write_text(invalid + file.read_text())
            with self.assertRaises(SystemExit):
                run.metadata(file)
        encrypted(file, "X")
        link = self.conf / "link"
        link.symlink_to(file)
        with self.assertRaises(SystemExit):
            run.metadata(link)

    def test_existing_grant_requires_target_and_scopes_env(self):
        profile = {"base": "r2:fixture/agent-sessions-enc"}
        env = {"PAPERS_R2_" + k: "synthetic" for k in run.R2_KEYS}
        env.update(PAPERS_R2_BUCKET="other", PAPERS_R2_ENDPOINT="https://fixture.invalid")
        with patch.dict(os.environ, env):
            with self.assertRaises(SystemExit):
                run.rclone_env(profile, "existing")
            os.environ["PAPERS_R2_BUCKET"] = "fixture"
            result = run.rclone_env(profile, "existing")
            self.assertFalse(any(key.startswith("PAPERS_") for key in result))
            self.assertEqual(result["RCLONE_CONFIG"], "/dev/null")

    def test_cron_and_plist(self):
        new = schedule.cron_plan(CRON)
        self.assertTrue(new.startswith(b"# unchanged\n30 3 * * * unrelated\n"))
        self.assertEqual(new.count(b"run.py backup "), 5)
        self.assertIn(b"0 3,13,19 * * * ", new)
        self.assertIn(b"run.py cron >>~/logs/ingest 2>&1", new)
        for invalid in (new, CRON + CRON, CRON.replace(b"13,19", b"13"), b"HIPPOCAMPUS_MAC_INGEST=1\n" + CRON,
                        CRON.replace(b"codex\n", b"codex && other\n")):
            with self.assertRaises(SystemExit):
                schedule.cron_plan(invalid)
        plist = plistlib.loads(schedule.launch_agent())
        self.assertEqual(plist["ProgramArguments"], [str(schedule.RUN), "backup", "all"])
        self.assertEqual(plist["StartCalendarInterval"], {"Hour": 4, "Minute": 30})
        self.assertNotIn("RunAtLoad", plist)

    def test_cron_refuses_drift_and_undo_restores_exact_bytes(self):
        (self.conf / "profile.json").write_text('{"host":"chichibu"}')
        (self.conf / "manual-ok").touch()
        (self.conf / "snapshot").write_text("saved")
        (self.home / "saved").mkdir()
        (self.home / "saved/full-ok").touch()
        with patch.multiple(schedule, BACKUPS=self.home, CONF=self.conf, LOG=self.home / "log"), \
                patch.object(sys, "platform", "linux"), patch.object(schedule, "installed") as current, \
                patch.object(sp, "run") as command, contextlib.redirect_stdout(io.StringIO()):
            current.return_value = CRON
            schedule.main("plan")
            current.return_value = CRON + b"# drift\n"
            with self.assertRaises(SystemExit):
                schedule.main("install")
            command.assert_not_called()
            new = schedule.cron_plan(CRON)
            current.side_effect = [CRON, new, new, CRON]
            schedule.main("install")
            self.assertEqual(command.call_args.kwargs["input"], new)
            schedule.main("undo")
            self.assertEqual(command.call_args.kwargs["input"], CRON)

    def test_smoke_rejects_pending_and_missing_pair(self):
        class Fetch:
            HOSTS = ("yoichi", "laddie")
            SOURCES = run.SOURCES
        good = "backup host=yoichi source=claude staged=1 pending=0 failed=0\n"
        with patch.object(sp, "run") as child, patch.object(database, "STATE", self.home), \
                contextlib.redirect_stdout(io.StringIO()):
            child.return_value = sp.CompletedProcess([], 0, good)
            self.assertEqual(database.run_fetch(Fetch, True), 1)
            with self.assertRaises(SystemExit):
                database.run_fetch(Fetch, False)
            child.return_value = sp.CompletedProcess([], 0, good.replace("pending=0", "pending=1"))
            with self.assertRaises(SystemExit):
                database.run_fetch(Fetch, True)

    @unittest.skipUnless(hasattr(hashlib, "file_digest"), "ingest venv requires Python 3.11+")
    def test_snapshot_and_recovery_are_separate(self):
        pg, extensions, cur = MagicMock(), MagicMock(), MagicMock()
        extensions.parse_dsn.return_value = dict(dbname="original", user="fixture", password="synthetic-only")
        cur.fetchone.return_value = (1, "snapshot-id")
        totals = {"yoichi": (0,) * 5, "laddie": (0,) * 5}
        toc = b"".join(b"TABLE DATA personal " + name + b" owner\n"
                       for name in (b"conversations", b"messages", b"conversation_inject_excluded_paths"))

        def execute(args, **kwargs):
            self.assertNotIn("synthetic-only", str(args))
            if args[0] == "pg_dump":
                self.assertIn("snapshot-id", args)
                self.assertEqual(kwargs["env"]["PGDATABASE"], "original")
                args[-1].write_bytes(b"fixture-archive")
            else:
                self.assertNotIn("PGPASSWORD", kwargs["env"])

        with patch.dict(sys.modules, {"psycopg2": pg, "psycopg2.extensions": extensions}), \
                patch.multiple(database, BACKUPS=self.home, CONF=self.conf, STATE=self.home / "state"), \
                patch.object(database, "counts", return_value=totals), patch.object(recover, "BACKUPS", self.home), \
                patch.object(recover, "counts", return_value=totals), patch.dict(os.environ), \
                patch.object(sp, "check_output", return_value=toc), patch.object(sp, "run", side_effect=execute) as cmd, \
                patch.object(recover.stat, "S_ISSOCK", return_value=True), contextlib.redirect_stdout(io.StringIO()):
            database.snapshot(cur, "parse-in-stub")
            point = (self.conf / "snapshot").read_text()
            (self.home / ".s.PGSQL.55432").touch()
            recover.restore(point, self.home)
            self.assertEqual(cmd.call_args.args[0][-2], point + "_recovery")
            self.assertEqual(cmd.call_args.kwargs["env"]["PGPORT"], "55432")
            (self.home / point / "database.dump").write_bytes(b"changed")
            cmd.reset_mock()
            with self.assertRaises(SystemExit):
                recover.restore(point, self.home)
            cmd.assert_not_called()

    @unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age tools required")
    def test_synthetic_backup_and_independent_restore(self):
        bins = self.home / ".local/bin"
        bins.mkdir(parents=True)
        (bins / "sops").write_text(FAKE_SOPS)
        (bins / "rclone").write_text(FAKE_RCLONE)
        for tool in bins.iterdir():
            tool.chmod(0o700)
        receiver = self.home / "recovery"
        receiver.mkdir()
        (receiver / ".local").mkdir()
        (receiver / ".local/bin").symlink_to(bins)
        (receiver / "objects").symlink_to(self.home / "objects")
        key = receiver / "reader"
        sp.run(["age-keygen", "-o", key], capture_output=True, check=True)
        public = sp.check_output(["age-keygen", "-y", key], text=True).strip()
        encrypted(self.conf / "writer.enc.yaml", *("RCLONE_CONFIG_R2_" + k for k in run.R2_KEYS))
        profile = dict(host="laddie", base="r2:fixture/agent-sessions-enc", own=FP, recipients=public)
        config = self.conf / "profile.json"
        config.write_text(json.dumps(profile))
        for root in run.SOURCES.values():
            (self.home / root).mkdir(parents=True)
        for path in [".claude/projects/-Users-fixture/x.jsonl", ".claude/history.jsonl",
                     ".codex/sessions/2026/rollout-1.jsonl", ".grok/sessions/%2Fdemo/chat_history.jsonl",
                     ".kimi-code/sessions/fixture/wire.jsonl", ".gemini/antigravity-cli/transcript.jsonl"]:
            file = self.home / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("synthetic-only\n" * 100)

        def invoke(*args, home=self.home, ok=True):
            result = sp.run([sys.executable, run.HERE / "run.py", *args], capture_output=True,
                            env=dict(HOME=str(home), PATH=f"{bins}:{run.PATH}"))
            self.assertEqual(result.returncode == 0, ok, args)
            self.assertNotIn(b"synthetic-only", result.stdout + result.stderr)
            self.assertNotIn(bytes(self.home), result.stdout + result.stderr)
            return result.stdout

        invoke("bind", "owner")
        self.assertEqual(invoke("backup", "all").count(b"failed=0"), 5)
        self.assertEqual(invoke("backup", "all").count(b"uploaded=0"), 5)
        target = receiver / self.conf.relative_to(self.home)
        encrypted(target / "writer.enc.yaml", *("RCLONE_CONFIG_R2_" + k for k in run.R2_KEYS), recipient=public)
        encrypted(target / "receiver.enc.yaml", run.IDENTITY, recipient=public)
        profile.update(host="chichibu", own=hashlib.sha256(public.encode()).hexdigest())
        (target / "profile.json").write_text(json.dumps(profile))
        invoke("bind", "owner", home=receiver)
        invoke("reader", home=receiver)
        invoke("verify", "chichibu", "0", home=receiver, ok=False)
        self.assertEqual(invoke("verify", "laddie", "0", home=receiver).count(b"truncated=rejected"), 5)
        invoke("verify", "laddie", "9999999999", home=receiver, ok=False)
        prefix = profile["base"] + "/laddie/claude"
        rows = invoke("transfer", "lsjson", "--recursive", "--files-only", "--hash", prefix, home=receiver)
        self.assertEqual(len(json.loads(rows)), 3)
        invoke("transfer", "cat", prefix + "/../invalid", home=receiver, ok=False)
        key.chmod(0o640)
        invoke("verify", "laddie", "0", home=receiver, ok=False)


FAKE_SOPS = """#!/usr/bin/env python3
import os, shlex, sys
from pathlib import Path
assert len(sys.argv) == 4 and sys.argv[1] == "exec-env"
file = Path(sys.argv[2])
assert file.is_absolute()
if file.name == "writer.enc.yaml":
    for k in ("ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "ENDPOINT"):
        os.environ["RCLONE_CONFIG_R2_" + k] = "https://fixture.invalid"
else:
    assert file.name == "receiver.enc.yaml"
    os.environ["HIPPOCAMPUS_BACKUP_IDENTITY_FILE"] = str(Path.home() / "reader")
cmd = shlex.split(sys.argv[3])
os.execvp(cmd[0], cmd)
"""

FAKE_RCLONE = """#!/usr/bin/env python3
import json, os, shutil, sys
from pathlib import Path
assert os.environ["RCLONE_CONFIG"] == "/dev/null"
assert "HIPPOCAMPUS_BACKUP_IDENTITY_FILE" not in os.environ
prefix = "r2:fixture/"
assert sys.argv[-1].startswith(prefix)
path = Path.home() / "objects" / sys.argv[-1][len(prefix):]
if sys.argv[1] == "copyto":
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(sys.argv[2], path)
elif sys.argv[1] == "lsjson":
    print(json.dumps([dict(Path=str(p.relative_to(path)), Size=p.stat().st_size)
                      for p in path.rglob("*") if p.is_file()]))
elif sys.argv[1] == "cat":
    sys.stdout.buffer.write(path.read_bytes())
else:
    raise SystemExit(1)
"""

if __name__ == "__main__":
    unittest.main()
