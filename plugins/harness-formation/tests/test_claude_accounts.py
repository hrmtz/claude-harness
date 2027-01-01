"""Offline CLI tests. All account data and launch probes live under a temporary HOME."""

import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest


BIN = Path(__file__).resolve().parents[1] / "bin/formation"


class ClaudeAccounts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.primary = self.home / ".claude"
        self.primary.mkdir()
        self.second = self.home / "Claude b"
        self.config = self.home / ".config/harness/claude_accounts.json"
        self.env = {"HOME": tmp.name, "PATH": f"{tmp.name}:/usr/bin:/bin", "LANG": "C.UTF-8"}
        for tool in ("tmux", "capacity-oracle", "codex-cache-safe"):
            stub = self.home / tool
            stub.write_text('#!/bin/bash\ntouch "$HOME/attempted"\nexit 99\n')
            stub.chmod(0o700)

    def cli(self, *args, rc=0, timeout=10):
        result = subprocess.run([BIN, *args], env=self.env, cwd=self.home,
                                capture_output=True, text=True, timeout=timeout)
        self.assertEqual(result.returncode, rc)
        if rc:
            self.assertTrue(result.stderr)
        return result.stdout, result.stderr

    def setup_account(self, *args):
        return self.cli("claude-account", "init", "acct-b", self.second, *args)

    def child(self, directory=None):
        # Stub the tree but read real, isolated process environments on each OS.
        env = {"OTHER": "private-fixture CLAUDE_CONFIG_DIR=/wrong"}
        if directory:
            env["CLAUDE_CONFIG_DIR"] = str(directory)
        proc = subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()",
                                 "CLAUDE_CONFIG_DIR=" + str(self.second)], env=env, stdin=subprocess.PIPE)
        self.addCleanup(proc.wait, timeout=5)
        self.addCleanup(proc.stdin.close)
        return proc.pid

    def status_fixture(self, rows, panes, tree):
        self.env.update(FORMATION_HOME=str(self.home / "state"), FORMATION_TEST_FIXTURE="1")
        registry = self.home / "state/formation/registry.jsonl"
        registry.parent.mkdir(parents=True)
        registry.write_text("\n".join(rows) + "\n")
        (self.home / "panes").write_text("\n".join(panes) + "\n")
        (self.home / "tree").write_text("\n".join(tree) + "\n")
        (self.home / "tmux").write_text("""#!/bin/bash
[[ "$1" == list-panes ]] || exit 1
if [[ "$*" == *'#{pane_pid}'* ]]; then cat "$HOME/panes"
else cut -d'|' -f1,3,4 "$HOME/panes"; fi
""")
        ps = self.home / "ps"
        ps.write_text('#!/bin/bash\necho "$*" >>"$HOME/scans"\ncat "$HOME/tree"\n')
        ps.chmod(0o700)
        return registry

    def test_status_account_labels(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({"accounts": [
            {"label": "default", "config_dir": str(self.primary)},
            {"label": "alternate", "config_dir": str(self.second)},
        ]}))
        child = self.child
        cases = [
            ("match", "alternate", child(self.second), "[claude@alternate]"),
            ("different", "alternate", child(self.home / "other"), "[claude@alternate?]"),
            ("missing", "alternate", child(), "[claude@alternate?]"),
            ("unlabelled", "", child(), "[claude]"),
            ("absent", "alternate", None, "[claude@alternate]"),
            ("primary", "default", child(), "[claude@default]"),
            ("switched", "default", child(self.second), "[claude@default?]"),
            ("reused", "alternate", child(), "[claude@alternate]"),
            ("unreadable", "alternate", 2147483647, "[claude@alternate]"),
            ("siblings", "alternate", child(), "[claude@alternate]"),
            ("nested", "alternate", child(), "[claude@alternate?]"),
            ("codex", "alternate", child(), "[codex@alternate]"),
        ]
        panes, tree, rows = [], [], []
        for index, (worker, account, pid, _) in enumerate(cases, 1):
            pane, root = f"%{index}", 10000000 + index
            cli = "codex" if worker == "codex" else "claude"
            rows.append(json.dumps(dict(id=worker, cli=cli, pane_id=pane, account=account)))
            owner = "other-worker" if worker == "reused" else worker
            panes.append(f"{pane}|{root}|0|{owner}|{cli}||123|/fixture")
            started = "Fri Jan  1 12:00:00 2027"
            tree.append(f"{root} 1 S {started} /bin/bash")
            if pid:
                tree.append(f"{root + 100} {root} S {started} /usr/bin/python3")
                tree.append(f"{pid} {root + 100} S+ {started} /fixture path/claude")
            if worker == "missing":
                tree.append(f"{root + 200} {root} Z {started} claude")
            if worker == "siblings":
                tree.append(f"{child()} {root} S {started} claude")
            if worker == "nested":
                tree.append(f"{child(self.second)} {pid} S {started} claude")
        registry = self.status_fixture(rows, panes, tree)
        out, err = self.cli("status", timeout=30)
        self.assertNotIn("private-fixture", out + err)
        self.assertNotIn(str(self.home), out + err)
        labels = {line.split()[0]: line.split()[2] for line in out.splitlines()}
        for worker, _, _, expected in cases:
            self.assertEqual(labels.get(worker), expected, worker)
        self.assertEqual((self.home / "scans").read_text().splitlines(), ["-eo pid=,ppid=,stat=,lstart=,comm="])
        self.assertEqual(registry.read_text().splitlines(), rows)
        print(f"{sys.platform} status account controls: {len(cases)}/{len(cases)}")

    def mcp_log(self, name, session, *events, second=1):
        base = "Library/Caches" if sys.platform == "darwin" else ".cache"
        cache = self.home / base / "claude-cli-nodejs/-work"
        directory = cache / f"mcp-logs-{name}"
        directory.mkdir(parents=True, exist_ok=True)
        minute, second = divmod(second, 60)
        stamp = f"2027-01-01T12:{minute:02d}:{second:02d}"
        path = directory / (stamp.replace(":", "-") + "-000Z.jsonl")
        with path.open("w") as stream:
            for n, event in enumerate(events):
                row = dict(sessionId=session, event=event, cwd="/work",
                           timestamp=f"{stamp}.{n:03d}Z")
                row["debug" if event == "dial_start" else "error"] = "private-fixture"
                if event == "server_stderr":
                    row["outputOffset"] = (n - 1) * 1024
                stream.write(json.dumps(row) + "\n")
        return path

    def test_status_mcp(self):
        started = "Fri Jan  1 12:00:00 2027"
        cases = ("first", "other", "absent", "missing", "stale", "reused", "foreign", "codex")
        rows, panes, tree = [], [], []
        for index, worker in enumerate(cases, 1):
            cli = "codex" if worker == "codex" else "claude"
            config = self.second if worker == "first" else self.primary
            pid = self.child(config)
            pane = f"%{index}"
            rows.append(json.dumps(dict(id=worker, pane_id=pane, cli=cli, session_id=f"launch-{index}",
                                        account="default" if worker == "first" else "",
                                        tmux_socket="/fixture", tmux_server_pid=123, task="part | two")))
            spawn = "old" if worker == "reused" else f"launch-{index}"
            server = 456 if worker == "foreign" else 123
            panes.append(f"{pane}|{pid}|0|{worker}|{cli}|{spawn}|{server}|/fixture")
            tree.append(f"{pid} 1 S+ {started} /fixture/claude")
            (config / "sessions").mkdir(exist_ok=True, parents=True)
            session = worker if worker in ("first", "other", "absent") else "first"
            record = dict(pid=pid, sessionId=session, procStart="old" if worker == "stale" else started)
            if worker == "missing":
                del record["sessionId"]
            if worker == "first" and sys.platform == "linux":
                record["procStart"] = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
            (config / "sessions" / f"{pid}.json").write_text(json.dumps(record))
            project = config / "projects/-work"
            project.mkdir(exist_ok=True, parents=True)
            (project / f"{session}.jsonl").write_text("private-fixture transcript")
        registry = self.status_fixture(rows, panes, tree)
        (registry.parent / "registry.lock").touch()
        (registry.parent / "remote_registry.jsonl").write_text(json.dumps(dict(
            id="remote", host="there", pane_id="%1", cli="claude", state="active", parent_id="lead")) + "\n")
        log = self.mcp_log

        def marks():
            out, err = self.cli("status", timeout=30)
            self.assertEqual(err, "")
            self.assertNotIn("private-fixture", out)
            self.assertNotIn("headroom", out)
            self.assertIn("part | two", out)
            return {line.split()[0]: line.split("mcp=")[1].split()[0] for line in out.splitlines()}

        expected = dict.fromkeys((*cases, "remote"), "?")
        log("wrong", "launch-1", "dial_failed")
        log("unsafe\nname", "first", "dial_failed")
        log("zulu", "first", "dial_start", "server_stderr", "dial_failed")
        log("capacity-oracle", "first", "dial_failed")
        log("capacity-oracle", "other", "dial_start", second=2)
        expected.update(first="failed:capacity-oracle,zulu", other="-")
        self.assertEqual(marks(), expected)
        log("zulu", "first", "dial_start", second=2)
        log("capacity-oracle", "first", "dial_start", second=3)
        expected["first"] = "-"
        self.assertEqual(marks(), expected)
        log("zulu", "first", "dial_failed", second=3).write_text("{")
        expected.update(first="?", other="?")
        self.assertEqual(marks(), expected)
        log("zulu", "first", "dial_failed", second=4)
        # A stalled roster probe must time out before it can return a positive match.
        (self.home / "ps").write_text(
            f"#!/bin/bash\nexec {shlex.quote(sys.executable)} -I -c 'import time; time.sleep(1.65); "
            "print(open(\"tree\").read())'\n")
        self.assertEqual(marks(), expected)
        # An expired MCP budget must not hide a confirmed account mismatch.
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({"accounts": [{"label": "default", "config_dir": str(self.primary)}]}))
        out, _ = self.cli("status", timeout=30)
        self.assertIn("[claude@default?]", out)
        self.assertNotIn("failed:", out)
        self.assertFalse((self.primary / "state").exists())

    def test_status_reaps_interrupted_scan(self):
        self.status_fixture([json.dumps(dict(id="w", pane_id="%1", cli="claude"))],
                            ["%1|12345|0|w|claude||123|/fixture"], [])
        self.env["TMPDIR"] = str(self.home)
        # Keep the real Python helper inside its process scan until the roster aborts.
        (self.home / "ps").write_text("""#!/bin/bash
echo "$PPID $$" >"$HOME/probe"
exec sleep 5
""")
        jq = self.home / "jq"
        real_jq = shlex.quote(shutil.which("jq", path=self.env["PATH"]))
        jq.write_text(f"""#!/bin/bash
if [[ "$*" == *'def brief:'* ]]; then
    while [[ ! -s "$HOME/probe" ]]; do sleep 0.01; done
    if [[ "$ABORT" == error ]]; then exit 73; fi
    touch "$HOME/ready"
    sleep 0.3
fi
exec {real_jq} "$@"
""")
        jq.chmod(0o700)
        for mode, code in (("interrupt", 130), ("terminate", 143), ("error", 73)):
            with self.subTest(mode=mode):
                probe, ready = self.home / "probe", self.home / "ready"
                probe.unlink(missing_ok=True)
                ready.unlink(missing_ok=True)
                with subprocess.Popen([BIN, "status"], cwd=self.home, env=dict(self.env, ABORT=mode),
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as proc:
                    try:
                        if mode != "error":
                            deadline = time.monotonic() + 5
                            while not ready.exists() and time.monotonic() < deadline and proc.poll() is None:
                                time.sleep(0.01)
                            self.assertTrue(ready.exists())
                            if mode == "interrupt":
                                os.killpg(proc.pid, signal.SIGINT)
                            else:
                                proc.terminate()
                        rc = proc.wait(timeout=5)
                        self.assertEqual(128 - rc if rc < 0 else rc, code)
                        for pid in probe.read_text().split():
                            with self.assertRaises(ProcessLookupError, msg=f"pid {pid} still present"):
                                os.kill(int(pid), 0)
                        self.assertFalse(list(self.home.glob("formation-status.*")))
                    except BaseException:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        raise

    def test_status_mcp_volume(self):
        # Four sessions share the oldest files in a project with 7 servers and 240 logs each.
        started = "Fri Jan  1 12:00:00 2027"
        rows, panes, tree, records = [], [], [], []
        (self.primary / "sessions").mkdir()
        project = self.primary / "projects/-work"
        project.mkdir(parents=True)
        for i in range(4):
            pid = self.child()
            rows.append(json.dumps(dict(id=f"w{i}", pane_id=f"%{i}", cli="claude")))
            panes.append(f"%{i}|{pid}|0|w{i}|claude||123|/fixture")
            tree.append(f"{pid} 1 S+ {started} /fixture/claude")
            record = self.primary / "sessions" / f"{pid}.json"
            record.write_text(json.dumps(dict(pid=pid, sessionId=f"s{i}", procStart=started)))
            records.append(record)
            (project / f"s{i}.jsonl").touch()
        registry = self.status_fixture(rows, panes, tree)
        for server in range(7):
            for i in range(240):
                events = ["dial_start"] + ["server_stderr"] * 9
                if i == server or i >= 4:
                    events.append("dial_failed")
                path = self.mcp_log(f"server-{server}", f"s{i}", *events, second=i)
        out, err = self.cli("status", timeout=30)
        self.assertEqual(err, "")
        self.assertNotIn("private-fixture", out)
        self.assertEqual([(line.split()[0], line.split("mcp=")[1].split()[0]) for line in out.splitlines()],
                         [(f"w{i}", f"failed:server-{i}") for i in range(4)])

        # Exercise the installed layout and count actual directory listings and file reads.
        market = self.home / "plugins/cache/claude-harness"
        lib = market / "harness-formation/0.2.0+codex.1/lib"
        hooks = market / "harness-core/0.1.0+codex.1/hooks"
        lib.mkdir(parents=True)
        hooks.mkdir(parents=True)
        for name in ("claude_status.py", "claude_accounts.py", "darwin_process.py"):
            shutil.copyfile(BIN.parents[1] / "lib" / name, lib / name)
        shutil.copyfile(BIN.parents[2] / "harness-core/hooks/mcp_failed_notice.py", hooks / "mcp_failed_notice.py")
        unrelated = market / "harness-core/0.1.0+codex.2/hooks"
        unrelated.mkdir(parents=True)
        (unrelated / "mcp_failed_notice.py").write_text("raise AssertionError('wrong build')")
        script = """
import runpy, signal, sys
seen = set()
def audit(event, args):
    if event not in ("os.scandir", "open"):
        return
    path = str(args[0])
    if path == sys.argv[3]:
        signal.raise_signal(signal.SIGALRM)
    if path.startswith(sys.argv[2]):
        assert path not in seen, path
        seen.add(path)
sys.addaudithook(audit)
runpy.run_path(sys.argv[1], run_name="__main__")
assert len(seen) == 1 + 7 + 7 * 240, len(seen)
"""
        expected = [f"|w{i}|%{i}|mcp=failed:server-{i}|" for i in range(4)]
        for stop, lines in (("", expected), (records[1], expected[:1])):
            result = subprocess.run([sys.executable, "-IB", "-c", script, lib / "claude_status.py",
                                     path.parent.parent, stop], cwd=self.home, env=self.env,
                                    input=registry.read_text(), text=True, capture_output=True, timeout=10)
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            self.assertEqual(result.stdout.splitlines(), lines)

    def test_init_list_repeat_and_update(self):
        shared = ("projects", "plugins", "hooks", "skills", "settings.json", "CLAUDE.md", ".other")
        private = (".credentials.json", ".claude.json", "policy-limits.json.signature.json",
                   "remote-settings.json.synced-at", "daemon", "daemon.log", "session-env",
                   "shell-snapshots", "sessions", "backups", "telemetry")
        for name in shared + private:
            path = self.primary / name
            if name in ("projects", "plugins", "hooks", "skills", "daemon", "session-env"):
                path.mkdir()
            else:
                path.touch()
        out, _ = self.setup_account("--role", "worker")
        self.assertIn("CLAUDE_CONFIG_DIR=", out)
        self.assertIn("/login", out)
        self.assertIn("sync-mcp acct-b", out)
        self.assertEqual(stat.S_IMODE(self.second.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.assertEqual({p.name for p in self.second.iterdir()}, set(shared))
        for name in shared:
            link = self.second / name
            self.assertTrue(link.is_symlink() and link.samefile(self.primary / name))
        out, _ = self.cli("claude-account", "list")
        self.assertIn(f"acct-b\t{self.second}\tno\tworker", out)
        marker = self.second / ".credentials.json"
        marker.touch(mode=0)
        (self.primary / "new").touch()
        before = self.config.stat()
        self.setup_account()
        self.assertEqual(self.config.stat().st_ino, before.st_ino)
        self.assertTrue((self.second / "new").is_symlink())
        self.assertFalse(marker.is_symlink())
        out, _ = self.cli("claude-account", "list")
        self.assertIn(f"acct-b\t{self.second}\tyes\tworker", out)
        updated = self.home / "updated"
        self.cli("claude-account", "init", "acct-b", updated)
        self.assertEqual(json.loads(self.config.read_text()), {
            "accounts": [{"label": "acct-b", "config_dir": str(updated)}],
            "roles": {"worker": "acct-b"},
        })
        self.assertTrue(marker.exists())

    def test_init_preflights_before_writing(self):
        (self.primary / "hooks").mkdir()
        (self.primary / "settings.json").touch()
        self.second.mkdir()
        conflict = self.second / "settings.json"
        conflict.write_text("keep")
        alias = self.home / "alias"
        alias.symlink_to(self.primary)
        for path in (self.primary, alias, self.primary / "nested", self.home, self.second, "relative"):
            with self.subTest(path=path):
                self.cli("claude-account", "init", "acct-b", path, rc=2)
        self.assertEqual(conflict.read_text(), "keep")
        self.assertFalse((self.second / "hooks").is_symlink())
        self.assertFalse(self.config.exists())

    def test_private_state_and_role_preservation(self):
        self.setup_account("--role", "worker")
        self.setup_account("--role", "orchestrator")
        self.cli("claude-account", "init", "acct-a", self.home / "other", "--role", "worker")
        self.assertEqual(json.loads(self.config.read_text())["roles"],
                         {"orchestrator": "acct-b", "worker": "acct-a"})
        (self.second / ".credentials.json").symlink_to(self.primary / ".credentials.json")
        self.cli("claude-account", "init", "acct-b", self.second, rc=2)
        self.assertIn("\tno\torchestrator", self.cli("claude-account", "list")[0])

    def test_sync_only_user_servers_and_never_echo_values(self):
        self.setup_account()
        source = self.home / ".claude.json"
        dest = self.second / ".claude.json"
        servers = {"local": {"command": "true"}}
        source.write_text(json.dumps({"mcpServers": servers, "projects": {}, "other": 1}))
        dest.write_text(json.dumps({"mcpServers": {"old": {}}, "other": 2}))
        for _ in range(2):
            self.assertEqual(self.cli("claude-account", "sync-mcp", "acct-b"), ("", ""))
            self.assertTrue(json.loads(dest.read_text()) == {"mcpServers": servers, "other": 2})
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o600)
        for raw in ('{"mcpServers":[]}', '{"mcpServers":null}', '{"mcpServers": invalid}'):
            source.write_text(raw)
            self.cli("claude-account", "sync-mcp", "acct-b", rc=2)
            self.assertTrue(json.loads(dest.read_text()) == {"mcpServers": servers, "other": 2})
        source.write_text('{"projects": {}}')
        self.assertEqual(self.cli("claude-account", "sync-mcp", "acct-b"), ("", ""))
        self.assertTrue(json.loads(dest.read_text()) == {"mcpServers": {}, "other": 2})
        source.write_text('{"mcpServers":{}}')
        dest.unlink()
        dest.symlink_to(source)
        self.cli("claude-account", "sync-mcp", "acct-b", rc=2)
        self.assertTrue(dest.is_symlink())
        dest.unlink()
        dest.write_text("invalid")
        self.cli("claude-account", "sync-mcp", "acct-b", rc=2)
        self.assertTrue(dest.read_text() == "invalid")

    def test_spawn_help_before_preflight_or_registry(self):
        for flags in (("--help",), ("-h",), ("--host", "fixture", "--help")):
            with self.subTest(flags=flags):
                out, err = self.cli("spawn", *flags)
                self.assertIn("usage: formation spawn", out)
                self.assertIn("--host", out)
                self.assertIn("--account", out)
                self.assertEqual(err, "")
        self.cli("spawn", rc=2)
        self.cli("spawn", "--hepl", rc=2)
        self.assertFalse((self.home / "attempted").exists())
        self.assertFalse((self.home / ".formation").exists())

    def test_spawn_refuses_before_preflight_or_registry(self):
        def refused(*flags):
            self.cli("spawn", *flags, "brief.md", "test", rc=2)
            self.assertFalse((self.home / "attempted").exists())
            self.assertFalse((self.home / ".formation/formation/registry.jsonl").exists())

        refused("--account", "acct-b")
        self.setup_account("--role", "orchestrator")
        refused("--cli", "codex", "--account", "acct-b")
        refused("--account", "--sandbox")
        refused("--account", "")
        refused("--account", "unknown")
        refused("--account", "invalid.label")
        refused("--account", "a" * 33)
        refused("--orchestrator")  # Missing login must precede quota admission.
        (self.primary / ".credentials.json").touch()
        (self.second / ".credentials.json").symlink_to(self.primary / ".credentials.json")
        refused("--account", "acct-b")
        self.second.rename(self.home / "moved")
        refused("--account", "acct-b")
        for raw in ("{", '{"accounts":[],"roles":{"worker":"unknown"}}',
                    '{"accounts":[{"label":"BAD","config_dir":"/a"}]}',
                    '{"accounts":[{"label":"acct-a","config_dir":"relative"}]}',
                    '{"accounts":[],"roles":{},"roles":{}}',
                    '{"accounts":[{"label":"a","config_dir":"/a"},{"label":"a","config_dir":"/b"}]}'):
            self.config.write_text(raw)
            refused()
            self.cli("claude-account", "init", "acct-b", self.second, rc=2)
            self.assertFalse(self.second.exists())

    def test_login_file_or_oauth_account(self):
        # Synthetic marker only. The CLI must not echo file contents.
        secret = "synthetic-oauth-marker"
        self.setup_account("--role", "worker")
        marker = self.second / ".claude.json"
        credentials = self.second / ".credentials.json"

        def listed():
            out, err = self.cli("claude-account", "list")
            self.assertNotIn(secret, out + err)
            return out, err

        out, err = listed()
        self.assertIn(f"acct-b\t{self.second}\tno\tworker", out)
        self.assertIn("every launch through the harness will be refused on this host", err)
        self.assertEqual(err.count("refused on this host"), 1)

        credentials.write_text(secret)
        marker.write_text("{" + secret)
        out, err = listed()
        self.assertIn(f"acct-b\t{self.second}\tyes\tworker", out)
        self.assertNotIn("refused on this host", err)

        credentials.unlink()
        marker.write_text(json.dumps({"oauthAccount": {"emailAddress": secret}, "other": 1}))
        out, err = listed()
        self.assertIn(f"acct-b\t{self.second}\tyes\tworker", out)
        self.assertNotIn("refused on this host", err)
        out, err = self.cli("claude-account", "--resolve", "worker", "")
        self.assertEqual(err, "")
        self.assertEqual(out, f"acct-b:{self.second}\n")
        self.assertNotIn(secret, out)

        # A credentials node that exists is not "absent", even if it is not a regular file.
        cred_target = self.home / "cred-target"
        cred_target.write_text(secret)
        credentials.symlink_to(cred_target)
        out, err = listed()
        self.assertIn(f"acct-b\t{self.second}\tno\tworker", out)
        self.assertIn("every launch through the harness will be refused on this host", err)
        credentials.unlink()
        credentials.symlink_to(self.home / "missing-cred")
        out, err = listed()
        self.assertIn(f"acct-b\t{self.second}\tno\tworker", out)
        credentials.unlink()

        for payload in (
            {},
            {"oauthAccount": None},
            {"oauthAccount": {}},
            {"oauthAccount": ""},
            {"oauthAccount": []},
            "not-json " + secret,
            "",
        ):
            with self.subTest(payload=payload):
                marker.write_text(payload if isinstance(payload, str) else json.dumps(payload))
                out, err = listed()
                self.assertIn(f"acct-b\t{self.second}\tno\tworker", out)
                self.assertIn("every launch through the harness will be refused on this host", err)
                self.assertEqual(err.count("refused on this host"), 1)

        marker.write_text("{")
        _, err = self.cli("spawn", "brief.md", "builder", rc=2)
        quoted = shlex.quote(str(self.second))
        self.assertIn(
            f"acct-b is not logged in (run /login with CLAUDE_CONFIG_DIR={quoted})",
            err,
        )
        self.assertNotIn(".credentials.json", err)
        self.assertNotIn(secret, err)
        self.assertFalse((self.home / "attempted").exists())
        self.assertFalse((self.home / ".formation/formation/registry.jsonl").exists())

        marker.unlink()
        target = self.home / "linked.json"
        target.write_text(json.dumps({"oauthAccount": {"emailAddress": secret}}))
        marker.symlink_to(target)
        out, err = listed()
        self.assertTrue(marker.is_symlink())
        self.assertIn(f"acct-b\t{self.second}\tno\tworker", out)
        self.assertIn("every launch through the harness will be refused on this host", err)


if __name__ == "__main__":
    unittest.main()
