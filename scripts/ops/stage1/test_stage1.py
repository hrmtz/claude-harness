"""Synthetic hosts and mocked system commands only. No live scheduler, PG, SOPS or R2."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import sqlite3
import stat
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


CAPACITY = b"30 3 * * * bash $HOME/projects/capacity-oracle-mcp/scripts/backup_claude_sessions_r2.sh\n"
TABLE = b"PATH=/usr/bin:/bin\n" + CAPACITY + CRON
PINS = ["helpers", "reader", "primary"]
TARGET = json.dumps(["cluster", 42, "db"])
TOTALS = {"chichibu": (8, 17, 1, 0, 0), "yoichi": (0,) * 5, "laddie": (0,) * 5}


def encrypted(path, *fields, recipient=PUBLIC):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{key}: ENC[synthetic]\n" for key in fields)
                    + f"sops:\n    age:\n        - recipient: {recipient}\n")


class FixtureCursor(sqlite3.Cursor):
    """Translate only the PostgreSQL-specific expressions in the reverse drill."""
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def execute(self, sql, params=()):
        if sql.lstrip().startswith(("SET LOCAL", "LOCK TABLE", "SELECT to_regprocedure")):
            return super().execute("SELECT NULL")
        if sql.startswith("SELECT to_regclass"):
            return super().execute("SELECT count(*) FROM personal.sqlite_master WHERE name=?",
                                   (params[0].split(".")[1],))
        sql = sql.replace("extract(epoch FROM added_at)::text", "added_at")
        sql = sql.replace("= ANY(%s)", "IN (SELECT value FROM json_each(?))")
        sql = sql.replace("SELECT unnest(%s::text[]), %s", "SELECT value, ?2 FROM json_each(?1) WHERE true")
        sql = sql.replace("%(id)s", ":id").replace("%s", "?")
        if isinstance(params, tuple) and params and isinstance(params[0], list):
            params = (json.dumps(params[0]), *params[1:])
        return super().execute(sql, params)


class FixtureDB(sqlite3.Connection):
    def cursor(self):
        return super().cursor(factory=FixtureCursor)


class Cases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.conf = self.home / ".config/agent-session-backup/stage1"
        self.conf.mkdir(parents=True)

    def point(self, name="logs_stage1_20261223_202500"):
        dest = self.home / name
        dest.mkdir(mode=0o700)
        run.keep(dest, create=True)
        (dest / "pins.json").write_text(json.dumps(PINS))
        (dest / "target.json").write_text(TARGET)
        (dest / "seed.json").write_text(json.dumps(dict(inserted=[], policy="policy")))
        (dest / "policy").write_text("policy")
        (dest / "full-ok").touch()
        (dest / "sha256").write_text("digest")
        (dest / "window").write_text(database.window())
        (dest / "counts.json").write_text(json.dumps(TOTALS))
        (dest / "isolated.json").write_text(json.dumps(["other", 2, name + "_recovery"]))
        (dest / "restored-ok").write_text(run.restore_receipt(dest))
        return dest

    def fixture_db(self):
        conn = FixtureDB(":memory:")
        self.addCleanup(conn.close)
        conn.create_function("starts_with", 2, str.startswith)
        conn.executescript("""
            PRAGMA foreign_keys=ON;
            ATTACH ':memory:' AS personal;
            CREATE TABLE personal.conversation_inject_excluded_paths (
                path_prefix TEXT PRIMARY KEY, reason TEXT NOT NULL, added_at TEXT DEFAULT '123');
            INSERT INTO personal.conversation_inject_excluded_paths (path_prefix, reason)
                VALUES ('/home/test/first/', 'original'), ('/home/test/second/', 'original'),
                       ('/Users/test/second/', 'other owner');
            CREATE TABLE personal.conversations (
                conv_id TEXT PRIMARY KEY, platform TEXT, source_host TEXT, project_slug TEXT, msg_count INT);
            CREATE TABLE personal.messages (
                id INTEGER PRIMARY KEY, conv_id TEXT REFERENCES conversations(conv_id),
                msg_id TEXT, role TEXT, content TEXT, seq INT, dense BLOB);
            INSERT INTO personal.conversations VALUES ('local', 'codex', 'chichibu', 'local', 1);
            INSERT INTO personal.messages VALUES (1, 'local', 'm', 'user', 'fixture', 0, 1);
        """)
        return conn

    def test_freeze_freshness_seed_and_verified_reverse(self):
        conn = self.fixture_db()
        dest = self.point()
        (dest / "seed.json").unlink()
        (self.conf / "snapshot").write_text(dest.name)
        (dest / "window").write_text(database.window())
        roots = self.conf / "mac-roots.json"
        roots.write_text('["/Users/test/mac-only/"]')
        roots.chmod(0o600)
        fetch = MagicMock(HOSTS=("yoichi", "laddie"), BACKUP_TARGET="BACKUP_TARGET")
        fetch.database_target.return_value = TARGET
        fetch.backup_policy.return_value = "policy"

        def load(cur, require_mac):
            cur.execute("SELECT path_prefix FROM personal.conversation_inject_excluded_paths")
            paths = tuple(row[0] for row in cur.fetchall())
            if require_mac and any(p.replace("/home/", "/Users/", 1) not in paths for p in paths):
                raise ValueError("missing")
            return paths

        fetch.load_excluded_prefixes.side_effect = load
        maintenance = MagicMock(assert_not_frozen=MagicMock())
        state = self.home / "state"
        state.mkdir(mode=0o700)
        checkpoint = state / "yoichi-claude.json"
        with patch.dict(sys.modules, {"hippocampus.maintenance": maintenance}), patch.dict(os.environ, PG_URL="fixture"), \
                patch.multiple(database, CONF=self.conf, HOME=Path("/home/test")), \
                patch.multiple(recover, CONF=self.conf, STATE=state), patch.object(recover, "dump") as dump, \
                contextlib.redirect_stdout(io.StringIO()) as report:
            before = database.read_counts(conn)
            (dest / "counts.json").write_text(json.dumps(before))
            with conn, conn.cursor() as cur:
                recover.rehearse(cur, dest)
                self.assertEqual(database.counts(cur), before)
            maintenance.assert_not_frozen.side_effect = RuntimeError("frozen")
            report.seek(0)
            report.truncate()
            with self.assertRaisesRegex(RuntimeError, "frozen"), conn, conn.cursor() as cur:
                database.prefixes(cur, fetch, True, dest)
            self.assertEqual(report.getvalue(), "")
            self.assertFalse((dest / "seed.json").exists())
            maintenance.assert_not_frozen.assert_called_with(conn)
            maintenance.assert_not_frozen.side_effect = None
            with patch.object(database, "window", return_value="another-window"), \
                    self.assertRaisesRegex(SystemExit, "stale-snapshot"), conn, conn.cursor() as cur:
                database.prefixes(cur, fetch, True, dest)
            with patch.object(database, "baseline", return_value=TOTALS), \
                    self.assertRaisesRegex(SystemExit, "stale-snapshot"), conn, conn.cursor() as cur:
                database.prefixes(cur, fetch, True, dest)
            with conn, conn.cursor() as cur:
                database.prefixes(cur, fetch, True, dest)
                self.assertEqual(database.prefixes(cur, fetch, False, dest), "policy")
            self.assertIn("added=1 inserted=2", report.getvalue())
            self.assertNotIn("/Users/", report.getvalue())
            with conn:
                conn.execute("INSERT INTO personal.conversations VALUES (?, 'claude_code', 'yoichi', 'new', 1)",
                             (recover.PROBE,))
                conn.execute("INSERT INTO personal.messages VALUES (2, ?, 'm', 'user', 'fixture', 0, 1)",
                             (recover.PROBE,))
            checkpoint.write_text("{}")
            recover.revert(conn, dest, fetch, False)
            dump.assert_not_called()
            self.assertTrue(checkpoint.exists())
            with conn:
                conn.execute("CREATE TABLE personal.wiki_claims (source_conv_id TEXT)")
                conn.execute("INSERT INTO personal.wiki_claims VALUES (?)", (recover.PROBE,))
            with self.assertRaisesRegex(SystemExit, "reconcile-derived"):
                recover.revert(conn, dest, fetch, True)
            dump.assert_not_called()
            with conn:
                conn.execute("DELETE FROM personal.wiki_claims WHERE source_conv_id=?", (recover.PROBE,))
            recover.revert(conn, dest, fetch, True)
            dump.assert_called_once()
            self.assertEqual(database.read_counts(conn), before)
            self.assertEqual(conn.execute("SELECT count(*) FROM personal.conversation_inject_excluded_paths")
                             .fetchone(), (3,))
            self.assertEqual(conn.execute("SELECT reason FROM personal.conversation_inject_excluded_paths "
                                          "WHERE path_prefix='/Users/test/second/'").fetchone(), ("other owner",))
            self.assertFalse(checkpoint.exists())
            self.assertEqual(len(list(dest.glob("before-reverse-*/yoichi-claude.json"))), 1)
            self.assertTrue((dest / "reverted").is_file())
            self.assertFalse((self.conf / "snapshot").exists())

    def test_protected_only_forwards_last_fixed_code(self):
        file = self.conf / "writer.enc.yaml"
        encrypted(file, *("RCLONE_CONFIG_R2_" + k for k in run.R2_KEYS))
        with patch.object(run, "CONF", self.conf), patch.object(sp, "run") as child:
            for stderr, expected in [(b"private\nSTOP bucket\n", "bucket"),
                                     (b"STOP grant-empty", "grant-empty"),
                                     (b"STOP bucket\ntraceback", "operation-exit=1"),
                                     (b"STOP endpoint private\n", "operation-exit=1"),
                                     (b"STOP PythonError\n", "operation-exit=1"),
                                     (b"\xff\x00\n", "operation-exit=1")]:
                child.return_value = sp.CompletedProcess([], 1, stderr=stderr)
                with self.assertRaises(SystemExit) as stop:
                    run.protected({"own": FP}, [file], ["test"])
                self.assertEqual(str(stop.exception), "STOP " + expected)
                self.assertEqual(child.call_args.kwargs["stderr"], sp.PIPE)

    def test_alert_has_only_a_fixed_message_and_no_ingest_environment(self):
        with patch.object(sp, "run", return_value=sp.CompletedProcess([], 0)) as command, \
                patch.dict(os.environ, PG_URL="fixture"):
            run.alert()
            self.assertEqual(command.call_args.args[0], ["discord-bot", "post", "hippocampus-mcp",
                                                        "Stage 1 scheduled ingest failed"])
            self.assertEqual(set(command.call_args.kwargs["env"]), {"HOME", "PATH"})

    def test_closure_requires_exact_recovered_database_and_releases_only_its_keep(self):
        point = self.point()
        (self.conf / "snapshot").write_text(point.name)
        (point / "database.dump").write_bytes(b"fixture")
        (point / "restore.log").touch()
        dbname = point.name + "_recovery"
        isolated = ["two", 54, dbname]
        (point / "isolated.json").write_text(json.dumps(isolated))
        fetch = MagicMock()
        fetch.database_target.side_effect = [json.dumps(["two", 55, dbname]), json.dumps(isolated)]
        with patch.dict(sys.modules, {"psycopg2": MagicMock()}), patch.object(sp, "run") as command, \
                patch.object(recover, "CONF", self.conf), contextlib.redirect_stdout(io.StringIO()), \
                patch.object(recover, "isolated_cluster", return_value=("two", {}, {"PGPORT": "55432"})):
            with self.assertRaisesRegex(SystemExit, "isolated-target"):
                recover.close(point, fetch)
            command.assert_not_called()
            self.assertTrue((point / "database.dump").is_file())
            recover.close(point, fetch)
            self.assertEqual(command.call_args.args[0], ["dropdb", "--no-password", dbname])
            self.assertFalse((point / "database.dump").exists())
            self.assertFalse((point / ".keep").exists())
            self.assertEqual((point / "retired").read_text(), point.name)

    def test_pins_recheck_compatibility_and_detached_clean_trees(self):
        def git(args, **kwargs):
            if "--abbrev-ref" in args:
                return "HEAD\n"
            if "rev-parse" in args:
                return {run.HERE.parents[2]: "helpers", run.STAGE: "reader", run.HIPPO: "primary"}[args[2]]
            return ""

        with patch.object(sp, "check_output", side_effect=git) as command:
            self.assertEqual(run.pins(), PINS)
            self.assertTrue(any("migrations" in c.args[0] and "reader" in c.args[0]
                                and "packages/mafutsu-embed" in c.args[0] for c in command.call_args_list))
            command.side_effect = ["HEAD", "modified"]
            with self.assertRaisesRegex(SystemExit, "pin-drift"):
                run.pins()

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
        ingest = b"bash $HOME/projects/hippocampus-mcp/scripts/cron_ingest.sh"
        redirect = b" >> $HOME/logs/personal-memory-ingest.log 2>&1\n"
        separate = CRON.split(b"0 3,13,19")[0] + b"".join(
            f"0 {hour} * * * ".encode() + ingest + redirect for hour in (3, 13, 19))
        self.assertTrue(schedule.cron_plan(separate).endswith(
            b"".join(f"0 {hour} * * * /usr/bin/python3 {schedule.RUN} cron".encode() + redirect
                     for hour in (3, 13, 19))))
        for invalid in (new, CRON + CRON, CRON.replace(b"13,19", b"13"), b"HIPPOCAMPUS_MAC_INGEST=1\n" + CRON,
                        CRON.replace(b"codex\n", b"codex && other\n")):
            with self.assertRaises(SystemExit):
                schedule.cron_plan(invalid)
        plist = plistlib.loads(schedule.launch_agent())
        self.assertEqual(plist["ProgramArguments"], [str(schedule.RUN), "backup", "all"])
        self.assertEqual(plist["StartCalendarInterval"], {"Hour": 4, "Minute": 30})
        self.assertNotIn("RunAtLoad", plist)

    def test_cron_preserves_assignment_scope_and_reports_only_jobs(self):
        first = b'SHELL=/bin/bash\nMAILTO="fixture-mail-value"\n# NOT_ACTIVE=1\n'
        path = b'  PATH = /opt/agent-session-backup:/usr/bin\n'
        old = first + CRON.replace(b"45 4", path + b"45 4").replace(b" 2>&1", b" # fixture-comment")
        with contextlib.redirect_stdout(io.StringIO()) as report:
            new = schedule.cron_plan(old, report=True)
        self.assertTrue(new.startswith(first))
        self.assertLess(new.index(b"backup claude"), new.index(path))
        self.assertLess(new.index(path), new.index(b"backup codex"))
        self.assertIn(b"run.py cron >>~/logs/ingest 2>&1\n", new)
        self.assertEqual(new.count(b" 2>&1\n"), 6)
        self.assertIn("cron-assignments=3\nbefore\n30 4 * * * agent-session-backup claude", report.getvalue())
        self.assertIn(f"after\n30 4 * * * /usr/bin/python3 {schedule.RUN} backup claude", report.getvalue())
        self.assertNotIn("fixture-mail-value", report.getvalue())
        self.assertNotIn("fixture-comment", report.getvalue())
        self.assertNotIn("unrelated", report.getvalue())
        with self.assertRaisesRegex(SystemExit, "cron-environment"):
            schedule.cron_plan(b"  EMBED_PROVIDER = other\n" + old)

    def test_db_window_covers_midnight_and_stops_before_each_primary_run(self):
        def budget(hour, minute=0, scheduled=False):
            return run.db_seconds(run.datetime(2026, 12, 23, hour, minute, tzinfo=run.JST), scheduled)

        self.assertEqual(budget(20), 6 * 3600 + 29 * 60)
        self.assertEqual(budget(0), 2 * 3600 + 29 * 60)
        self.assertEqual(budget(3, 10, True), 90 * 60)
        for hour, minute in [(2, 29), (3, 0), (13, 0), (19, 59)]:
            with self.assertRaisesRegex(SystemExit, "db-window"):
                budget(hour, minute)
        for hour in (2, 12, 18):
            self.assertEqual(budget(hour, 28, True), 60)
            with self.assertRaisesRegex(SystemExit, "db-window"):
                budget(hour, 29, True)

    def test_mac_scope_blocks_manual_and_scheduled_imports_before_protected_inputs(self):
        with patch.object(sp, "run") as probe, patch.object(run, "protected") as protected:
            for result in (sp.CompletedProcess([], 78), sp.CompletedProcess([], 0, b"other\n")):
                probe.return_value = result
                for action in ("smoke", "inventory", "full", "cron", "reclassify"):
                    with self.assertRaisesRegex(SystemExit, "mac-scope-507"):
                        run.database({}, action)
            protected.assert_not_called()
            self.assertEqual(probe.call_args.args[0][-1], "--check-scope")
            self.assertEqual(set(probe.call_args.kwargs["env"]), {"HOME", "PATH"})
            probe.return_value = sp.CompletedProcess([], 0, b"mac-scope=cleared\n")
            run.mac_scope()

    def test_cron_runs_local_once_before_any_reader_dependency(self):
        creds = self.home / "creds"
        for name in ("hippocampus", "llm"):
            encrypted(creds / (name + ".enc.yaml"), "X")
        reader = self.conf / "receiver.enc.yaml"
        encrypted(reader, run.IDENTITY)
        (self.conf / "profile.json").write_text(json.dumps({"host": "chichibu", "own": FP}))
        (self.conf / "binding").write_text("owner")
        (self.conf / "schedule").write_text(self.point().name)
        env = dict(HOME=str(self.home), PATH="/fixture", HF_HOME="/custom", MAILTO="fixture",
                   HIPPOCAMPUS_SOURCE_HOST="chichibu", HIPPOCAMPUS_MAC_INGEST="1",
                   HIPPOCAMPUS_BACKUP_IDENTITY_FILE="stale")

        def night(start, local_rc=0, mac_rc=0):
            jobs = []

            def execute(args, **kwargs):
                self.assertIsNone(kwargs.get("stderr"))
                if args == run.CRON:
                    jobs.append("local")
                    local = kwargs["env"]
                    self.assertEqual(local["HIPPOCAMPUS_MAC_INGEST"], "0")
                    self.assertNotIn(run.IDENTITY, local)
                    for name in ("PATH", "MAILTO", "HF_HOME", "HIPPOCAMPUS_SOURCE_HOST"):
                        self.assertEqual(local[name], env[name])
                    return sp.CompletedProcess(args, local_rc)
                self.assertEqual(jobs, ["local"])
                self.assertEqual(args[:3], ["/usr/bin/timeout", "--kill-after=30s", "60"])
                cmd = args[3:]
                for file in (creds / "hippocampus.enc.yaml", creds / "llm.enc.yaml", reader):
                    self.assertEqual(cmd[:3], ["sops", "exec-env", str(file)])
                    cmd = shlex.split(cmd[3])
                self.assertEqual(cmd[:-1], [*run.DATABASE, "cron"])
                if start:
                    Path(cmd[-1]).touch()
                    jobs.append("mac")
                return sp.CompletedProcess(args, mac_rc)

            with patch.object(sp, "run", side_effect=execute), contextlib.redirect_stderr(io.StringIO()) as log:
                if local_rc or mac_rc or not start:
                    with self.assertRaises((SystemExit, FileNotFoundError)):
                        run.main("cron")
                else:
                    run.main("cron")
            self.assertEqual(jobs, ["local", "mac"] if start else ["local"])
            self.assertEqual("mac=skipped reason=reader" in log.getvalue(), not start)
            self.assertEqual("stage1-cron=failed" in log.getvalue(), bool(local_rc or mac_rc or not start))

        with patch.multiple(run, CONF=self.conf, CREDS=creds, READER=reader, BACKUPS=self.home), \
                patch.dict(os.environ, env, clear=True), patch.object(run, "pins", return_value=PINS) as pins, \
                patch.object(run, "alert") as alert, patch.object(run, "mac_scope") as scope, \
                contextlib.redirect_stdout(io.StringIO()), \
                patch.object(sys, "platform", "linux"), patch.object(run, "db_seconds", return_value=60):
            night(True)
            alert.assert_not_called()
            night(True, local_rc=7)
            night(True, mac_rc=1)
            night(False, mac_rc=1)
            self.assertEqual(alert.call_count, 3)
            pins.return_value = ["different"]
            with patch.object(sp, "run", return_value=sp.CompletedProcess([], 0)) as command, \
                    self.assertRaisesRegex(SystemExit, "pin-drift"), contextlib.redirect_stderr(io.StringIO()):
                run.main("cron")
            self.assertEqual(command.call_count, 1)
            self.assertEqual(command.call_args.args[0], run.CRON)
            self.assertEqual(alert.call_count, 4)
            pins.return_value = PINS
            scope.side_effect = SystemExit("STOP mac-scope-507")
            night(False)
            self.assertEqual(alert.call_count, 5)
            scope.side_effect = None
            for file in (reader, self.conf / "binding", self.conf / "profile.json"):
                file.unlink()
                night(False)

    def test_backup_inherits_stderr_through_both_children(self):
        (self.conf / "profile.json").write_text(json.dumps({"host": "laddie", "own": FP}))
        (self.conf / "binding").write_text("owner")
        encrypted(self.conf / "writer.enc.yaml", *("RCLONE_CONFIG_R2_" + k for k in run.R2_KEYS))
        (self.home / run.SOURCES["claude"]).mkdir(parents=True)
        with patch.multiple(run, HOME=self.home, CONF=self.conf), patch.dict(os.environ), \
                patch.object(sp, "run") as child, contextlib.redirect_stdout(io.StringIO()):
            child.return_value = sp.CompletedProcess([], 0)
            run.main("backup", "claude")
            self.assertIsNone(child.call_args.kwargs["stderr"])
            child.return_value = sp.CompletedProcess([], 1, stdout=b"")
            with self.assertRaisesRegex(SystemExit, "claude-backup"):
                run.backup({"host": "laddie", "base": "fixture", "recipients": PUBLIC}, {}, "claude")
            self.assertEqual(child.call_args.kwargs["stdout"], sp.PIPE)
            self.assertIsNone(child.call_args.kwargs.get("stderr"))

    def test_cron_refuses_drift_and_undo_restores_exact_bytes(self):
        (self.conf / "profile.json").write_text('{"host":"chichibu"}')
        (self.conf / "manual-ok").touch()
        point = self.point()
        (self.conf / "snapshot").write_text(point.name)
        ingest = self.home / "ingest"
        ingest.write_text("STOP previous-install\n")
        with patch.multiple(schedule, BACKUPS=self.home, CONF=self.conf, LOG=self.home / "log", INGEST_LOG=ingest), \
                patch.object(schedule, "pins", return_value=PINS), patch.object(schedule, "mac_scope") as scope, \
                patch.object(sys, "platform", "linux"), patch.object(schedule, "installed") as current, \
                patch.object(sp, "run") as command, contextlib.redirect_stdout(io.StringIO()):
            for bad in [TABLE.replace(CAPACITY, b""), TABLE.replace(b"PATH=", b"SHELL="),
                        b"# relocated\n" + TABLE, TABLE + b"MAILTO=other\n"]:
                current.return_value = bad
                with self.assertRaises(SystemExit):
                    schedule.main("plan")
            current.return_value = TABLE
            scope.side_effect = SystemExit("STOP mac-scope-507")
            with self.assertRaisesRegex(SystemExit, "mac-scope-507"):
                schedule.main("plan")
            self.assertFalse((self.conf / "schedule").exists())
            scope.side_effect = None
            schedule.main("plan")
            dest = self.home / (self.conf / "schedule").read_text()
            self.assertEqual(stat.S_IMODE((dest / ".keep").stat().st_mode), 0o600)
            current.return_value = TABLE + b"# drift\n"
            with self.assertRaises(SystemExit):
                schedule.main("install")
            command.assert_not_called()
            current.return_value = TABLE
            command.side_effect = sp.CalledProcessError(1, "fixture")
            with self.assertRaises(sp.CalledProcessError):
                schedule.main("install")
            command.side_effect = None
            new = schedule.cron_plan(TABLE)
            current.side_effect = [TABLE, new]
            schedule.main("install")
            self.assertEqual(command.call_args.kwargs["input"], new)
            current.side_effect = None
            current.return_value = new
            with self.assertRaisesRegex(SystemExit, "scheduled-evidence"):
                schedule.main("first")
            with ingest.open("a") as stream:
                print("stage1-local=exit-0\ningest-lock=acquired\nstage1-mac=ok", file=stream)
                for host in ("laddie", "yoichi"):
                    for source in run.SOURCES:
                        print(f"backup host={host} source={source} staged=0 pending=0 failed=0", file=stream)
            with schedule.LOG.open("a") as stream:
                for source in run.SOURCES:
                    print(source, "2026-12-23T20:00:00Z backup: total=1 uploaded=1 skipped=0 failed=0 "
                          "bytes=16 unmatched=0 excluded=0 symlinks=0", file=stream)
            schedule.main("first")
            with ingest.open("a") as stream:
                print("backup host=yoichi source=claude staged=0 pending=0 failed=0", file=stream)
            with self.assertRaisesRegex(SystemExit, "scheduled-evidence"):
                schedule.main("first")
            with ingest.open("a") as stream:
                print("stage1-cron=failed", file=stream)
            with self.assertRaisesRegex(SystemExit, "scheduled-failure"):
                schedule.main("first")
            (dest / ".keep").unlink()
            with self.assertRaisesRegex(SystemExit, "retention"):
                schedule.main("undo")
            run.keep(dest, create=True)
            current.side_effect = [new, TABLE]
            schedule.main("undo")
            self.assertEqual(command.call_args.kwargs["input"], TABLE)
            self.assertFalse((self.conf / "schedule").exists())

    def test_smoke_rejects_pending_and_missing_pair(self):
        class Fetch:
            HOSTS = ("yoichi", "laddie")
            SOURCES = run.SOURCES
        good = "backup host=yoichi source=claude staged=1 pending=0 failed=0\n"
        with patch.object(sp, "Popen") as child, patch.object(database, "STATE", self.home), \
                contextlib.redirect_stdout(io.StringIO()) as report:
            process = child.return_value.__enter__.return_value
            process.returncode = 0
            process.stdout = [good]
            self.assertEqual(database.run_fetch(Fetch, True, pin=self.home / "pin"), 1)
            self.assertEqual(child.call_args.kwargs["cwd"], database.HIPPO)
            with self.assertRaises(SystemExit):
                database.run_fetch(Fetch, False)
            self.assertEqual(child.call_args.kwargs["cwd"], database.HIPPO)
            process.stdout = [good.replace("pending=0", "pending=1")]
            with self.assertRaises(SystemExit):
                database.run_fetch(Fetch, True)
            process.stdout = ["raw sensitive detail\n", good.rstrip().replace("failed=0", "failed=1") +
                              " path_hash=0000000000000000 reason=ingest-1 retries=1\n"]
            with self.assertRaises(SystemExit):
                database.run_fetch(Fetch, True)
            self.assertIn("reason=ingest-1", report.getvalue())
            self.assertNotIn("sensitive", report.getvalue())
            process.stdout = [f"backup host={h} source={s} staged=0 pending=0 failed=0\n"
                              for h in Fetch.HOSTS for s in run.SOURCES] + ["deferred=2\n"]
            process.returncode = 75
            self.assertIsNone(database.run_fetch(Fetch, limit=1))

    def test_manual_ingest_uses_repo_defaults_without_leaking_them_to_fetch(self):
        hippo = self.home / "repo"
        hippo.mkdir()
        self.addCleanup(os.chdir, Path.cwd())
        fetch, config, client = MagicMock(), MagicMock(), MagicMock()
        fetch.REMOTE = "fixture"
        fetch.BACKUP_TARGET = "BACKUP_TARGET"
        fetch.BACKUP_POLICY = "BACKUP_POLICY"
        fetch.database_target.return_value = TARGET
        point = self.point()
        (self.conf / "schedule").write_text(point.name)
        stage = self.home.resolve() / "detached"
        fetch.__file__ = stage / "scripts/session_fetch.py"
        fetch.SRC = str(stage / "src")
        (self.conf / "profile.json").write_text('{"base":"fixture"}')
        modules = {"session_fetch": fetch, "psycopg2": MagicMock(), "hippocampus.config": config,
                   "hippocampus.embed.client": client}
        env = dict(PG_URL="fixture", BGE_EMBED_URL="fixture", BGE_EMBED_TOKEN="fixture",
                   CF_ANTHROPIC_API_KEY="fixture", HF_HOME="/custom")

        def load():
            self.assertTrue(Path.cwd().samefile(hippo))
            os.environ["RCLONE_TEST"] = "repo-default"
            return MagicMock(multiuser=True)

        config.Settings.load.side_effect = load
        with patch.dict(sys.modules, modules), patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "path", sys.path.copy()), patch.object(database, "identity"), \
                patch.multiple(database, HIPPO=hippo, CONF=self.conf, STAGE=stage, FETCH=fetch.__file__,
                               BACKUPS=self.home, LOCK=self.home / "lock"), \
                patch.object(database, "pins", return_value=PINS), \
                patch.object(database, "recovery_point", return_value=point), \
                patch.object(database, "run_fetch") as child, \
                patch.object(database, "ingest", side_effect=lambda *_: database.check_config()), \
                contextlib.redirect_stdout(io.StringIO()) as report:
            fetch.mac_import_cleared.return_value = False
            for action in ("smoke", "inventory", "full", "cron", "reclassify"):
                with self.assertRaisesRegex(SystemExit, "mac-scope-507"):
                    database.main(action)
            modules["psycopg2"].connect.assert_not_called()
            fetch.mac_import_cleared.return_value = True
            for action in ("smoke", "full"):
                os.chdir(self.home)
                database.main(action)
                self.assertTrue(Path.cwd().samefile(hippo))
                self.assertEqual(os.environ["HF_HOME"], "/custom")
                self.assertNotIn("RCLONE_TEST", os.environ)
            started = self.home / "started"
            with database.LOCK.open("a") as lock:
                database.fcntl.flock(lock, database.fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    database.main("cron", started)
            child.assert_not_called()
            self.assertFalse(started.exists())
            database.main("cron", started)
            self.assertTrue(started.exists())
            child.assert_called_once_with(fetch)
            self.assertEqual(os.environ["BACKUP_TARGET"], TARGET)
            self.assertEqual(os.environ["BACKUP_POLICY"], "policy")
            fetch.database_target.return_value = json.dumps(["other", 42, "db"])
            for action in ("seed", "smoke", "full", "cron"):
                with self.assertRaisesRegex(SystemExit, "database-target"):
                    database.main(action)
            child.assert_called_once()
            self.assertEqual(report.getvalue().count("cwd=repo embed=http multiuser=1"), 3)
            client.EmbedClient.return_value.is_remote = False
            with self.assertRaisesRegex(SystemExit, "provider"):
                database.check_config()
            self.assertNotIn("RCLONE_TEST", os.environ)

    def test_inventory_pause_resume_and_zero_growth_replay(self):
        point = self.point()
        (point / "full-ok").unlink()
        (point / "smoke-ok").write_text("8.2")
        state = self.home / "state"
        state.mkdir()
        entry = {"stamp": [12], "policy": "policy"}
        (point / "smoke.json").write_text(json.dumps({"path": "primary", "entry": entry}))
        checkpoint = state / "yoichi-claude.json"
        checkpoint.write_text(json.dumps({"primary": entry}))
        fetch = MagicMock(HOSTS=("yoichi", "laddie"), SOURCES=run.SOURCES)
        smoke = dict(TOTALS, yoichi=(1, 2, 0, 0, 0))
        partial = dict(TOTALS, yoichi=(3, 5, 1, 0, 0))
        full = dict(partial, laddie=(1, 4, 0, 0, 0), chichibu=(8, 17, 1, 1, 0))
        with patch.object(database, "STATE", state), patch.object(database, "db_seconds", return_value=36), \
                patch.object(database, "check_config"), patch.object(database, "checkpoint_coverage") as coverage, \
                patch.object(database, "read_counts") as counts, patch.object(database, "run_fetch") as child, \
                contextlib.redirect_stdout(io.StringIO()) as report:
            fetch.fetch.return_value = (1, 1, 200)
            with self.assertRaisesRegex(SystemExit, "incomplete"):
                database.inventory(fetch, point)
            self.assertFalse((point / "inventory-ok").exists())
            fetch.fetch.return_value = (1, 0, 200)
            database.inventory(fetch, point)
            self.assertIn("changed=10 pending=0 bytes=2000 projected_seconds=90 window_seconds=36 batch_limit=2",
                          report.getvalue())
            counts.side_effect = [smoke, partial, partial, partial, full, full]
            child.side_effect = [None, 1, 0]
            database.ingest(fetch, None, point, "full", False)
            self.assertFalse((point / "full-ok").exists())
            self.assertIn("full=paused next=resume", report.getvalue())
            with self.assertRaisesRegex(SystemExit, "resume-required"):
                database.ingest(fetch, None, point, "full", False)
            database.ingest(fetch, None, point, "full", True)
            self.assertEqual(child.call_count, 3)
            self.assertEqual(child.call_args_list[0].kwargs, {"limit": 2})
            self.assertEqual(child.call_args_list[-1].kwargs, {})
            self.assertTrue((point / "full-ok").is_file())
            coverage.assert_called_once()

    def test_smoke_resume_replays_only_the_committed_pin(self):
        point = self.point()
        (point / "gate-ok").touch()
        state = self.home / "state"
        state.mkdir()
        (point / "smoke.json").write_text("{}")
        (state / "yoichi-claude.json").write_text('{"primary":{"stamp":[1]}}')
        fetch = MagicMock(HOSTS=("yoichi", "laddie"))
        smoke = dict(TOTALS, yoichi=(1, 2, 0, 0, 0))
        with patch.object(database, "STATE", state), patch.object(database, "read_counts", return_value=smoke), \
                patch.object(database, "check_config"), patch.object(database, "checkpoint_coverage"), \
                patch.object(database, "run_fetch") as child, patch.object(database, "replay_one") as replay, \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(SystemExit, "smoke-not-fresh"):
                database.ingest(fetch, None, point, "smoke", False)
            database.ingest(fetch, None, point, "smoke", True)
            child.assert_not_called()
            replay.assert_called_once_with(fetch, None, point / "smoke.json")
            self.assertTrue((point / "smoke-ok").is_file())

    def test_isolated_restore_runs_without_canonical_inputs_and_needs_reverse(self):
        point = self.point()
        (point / "restored-ok").unlink()
        (point / "sha256").write_text("digest")
        socket = self.home.resolve() / "socket"
        socket.mkdir(mode=0o700)
        (socket / ".s.PGSQL.55432").touch()
        pg = MagicMock()
        fetch = MagicMock()
        fetch.database_target.side_effect = [json.dumps(["other", 1, "postgres"]),
                                              json.dumps(["other", 2, point.name + "_recovery"])]
        with patch.dict(sys.modules, {"psycopg2": pg}), patch.object(recover, "SOCKET", socket), \
                patch.object(recover, "counts", return_value=TOTALS), patch.object(sp, "run") as command, \
                patch.object(run, "db_seconds", return_value=1234), patch.object(recover.stat, "S_ISSOCK", return_value=True), \
                patch.object(recover, "rehearse", side_effect=RuntimeError("reverse")):
            run.database({}, "restore")
            self.assertEqual(command.call_args.args[0][:3], ["/usr/bin/timeout", "--kill-after=30s", "1234"])
            self.assertEqual(set(command.call_args.kwargs["env"]), {"HOME", "PATH"})
            with self.assertRaisesRegex(RuntimeError, "reverse"):
                recover.restore(point, fetch, TOTALS)
            self.assertFalse((point / "restored-ok").exists())
            socket.chmod(0o755)
            with self.assertRaisesRegex(SystemExit, "isolated-socket"):
                recover.restore(point, fetch, TOTALS)

    @unittest.skipUnless(hasattr(hashlib, "file_digest"), "ingest venv requires Python 3.11+")
    def test_snapshot_and_recovery_are_separate(self):
        pg, extensions, cur = MagicMock(), MagicMock(), MagicMock()
        fetch = MagicMock()
        fetch.database_target.return_value = TARGET
        extensions.parse_dsn.return_value = dict(dbname="original", user="fixture", password="synthetic-only",
                                                 application_name="fixture", channel_binding="require",
                                                 connect_timeout="10")
        cur.fetchone.return_value = (1, "snapshot-id")
        totals = TOTALS
        toc = b"".join(b"TABLE DATA personal " + name + b" owner\n"
                       for name in (b"conversations", b"messages", b"conversation_inject_excluded_paths"))

        def execute(args, **kwargs):
            self.assertNotIn("synthetic-only", str(args))
            if args[0] == "pg_dump":
                self.assertIn("snapshot-id", args)
                self.assertEqual(kwargs["env"]["PGDATABASE"], "original")
                self.assertEqual(kwargs["env"]["PGAPPNAME"], "fixture")
                self.assertEqual(kwargs["env"]["PGCHANNELBINDING"], "require")
                self.assertEqual(kwargs["env"]["PGCONNECT_TIMEOUT"], "10")
                self.assertFalse({"PGAPPLICATION_NAME", "PGCHANNEL_BINDING"} & kwargs["env"].keys())
                args[-1].write_bytes(b"fixture-archive")
            else:
                self.assertNotIn("PGPASSWORD", kwargs["env"])

        with patch.dict(sys.modules, {"psycopg2": pg, "psycopg2.extensions": extensions}), \
                patch.multiple(database, BACKUPS=self.home, CONF=self.conf, STATE=self.home / "state"), \
                patch.object(database, "counts", return_value=totals), patch.object(recover, "SOCKET", self.home.resolve()), \
                patch.object(database, "pins", return_value=PINS), patch.object(recover, "rehearse") as rehearsal, \
                patch.object(recover, "counts", return_value=totals), patch.dict(os.environ), \
                patch.object(sp, "check_output", return_value=toc), patch.object(sp, "run", side_effect=execute) as cmd, \
                patch.object(recover.stat, "S_ISSOCK", return_value=True), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(SystemExit, "recovery-point"):
                database.recovery_point()
            cur.execute.assert_not_called()
            with patch.object(database.time, "strftime", return_value="failed-restore"), \
                    patch.object(sp, "run", side_effect=[None, sp.CalledProcessError(1, "pg_restore")]):
                with self.assertRaises(sp.CalledProcessError):
                    database.snapshot(cur, "parse-in-stub", fetch)
            self.assertFalse((self.conf / "snapshot").exists())
            database.snapshot(cur, "parse-in-stub", fetch)
            point = (self.conf / "snapshot").read_text()
            dest = self.home / point
            self.assertEqual(stat.S_IMODE((dest / ".keep").stat().st_mode), 0o600)
            self.assertEqual(database.recovery_point(restored=False), dest)
            with self.assertRaisesRegex(SystemExit, "restore-required"):
                database.recovery_point()
            (self.home / ".s.PGSQL.55432").touch()
            with self.assertRaisesRegex(SystemExit, "same-cluster"):
                recover.restore(dest, fetch, totals)
            rehearsal.assert_not_called()
            fetch.database_target.side_effect = [json.dumps(["two", 1, "postgres"]),
                                                  json.dumps(["two", 2, point + "_recovery"])]
            recover.restore(dest, fetch, totals)
            rehearsal.assert_called_once()
            self.assertEqual(database.recovery_point(), dest)
            for field in ("window", "counts.json", "target.json", "isolated.json"):
                path = dest / field
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.assertRaisesRegex(SystemExit, "restore-required"):
                    database.recovery_point()
                path.write_bytes(original)
            self.assertEqual(cmd.call_args.args[0][-2], point + "_recovery")
            self.assertEqual(cmd.call_args.kwargs["env"]["PGPORT"], "55432")
            self.assertNotIn("--no-privileges", cmd.call_args.args[0])
            (dest / ".keep").unlink()
            with self.assertRaisesRegex(SystemExit, "retention"):
                database.recovery_point()
            run.keep(dest, create=True)
            (self.home / point / "database.dump").write_bytes(b"changed")
            cmd.reset_mock()
            cur.reset_mock()
            with self.assertRaisesRegex(SystemExit, "recovery-point"):
                database.recovery_point()
            cur.execute.assert_not_called()
            with self.assertRaises(SystemExit):
                database.recovery_point(restored=False)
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

        def invoke(*args, home=self.home, ok=True, stop=None):
            result = sp.run([sys.executable, run.HERE / "run.py", *args], capture_output=True,
                            env=dict(HOME=str(home), PATH=f"{bins}:{run.PATH}"))
            self.assertEqual(result.returncode == 0, ok, args)
            self.assertNotIn(b"synthetic-only", result.stdout + result.stderr)
            self.assertNotIn(bytes(self.home), result.stdout + result.stderr)
            if stop:
                self.assertEqual(result.stderr.strip(), b"STOP " + stop)
            return result.stdout

        (self.home / "empty-grant").touch()
        invoke("bind", "owner", ok=False, stop=b"grant-empty")
        (self.home / "empty-grant").unlink()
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
        history = self.home / "objects/agent-sessions-enc/laddie/claude/_history/history.jsonl.age"
        history.write_bytes(b"bad-history")
        invoke("verify", "laddie", "0", "claude", home=receiver, ok=False)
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
    if (Path.home() / "empty-grant").exists():
        os.environ["RCLONE_CONFIG_R2_ENDPOINT"] = ""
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
