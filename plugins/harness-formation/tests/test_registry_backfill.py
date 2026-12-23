"""#677. Use only synthetic rows and explicitly addressed private tmux servers."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/formation"
MUX = shutil.which("tmux")

# Even a broken candidate search must never connect to another server.
CLIENT = r"""#!/bin/bash
set -eu
[[ "$1" == -S ]] || exit 99
case "$2" in
  "$HOME/tmux-$UID/default"|"$HOME/tmux-$UID/stale"|"$HOME/other socket") ;;
  *) exit 99 ;;
esac
[[ "$3" == show-options || ( "$3" == display-message && "$4" == -p ) ]] || exit 99
if [[ "$3" == show-options && -f "$HOME/pause" && -d "$HOME/sanada_backup_persistent" ]]; then
  touch "$HOME/held"
  while [[ -f "$HOME/pause" ]]; do sleep .02; done
fi
exec "$REAL_MUX" "$@"
"""


class Backfill(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir="/tmp", prefix="fm677-")
        self.addCleanup(folder.cleanup)
        self.root = root = Path(folder.name).resolve()
        self.home = root / "state"
        self.directory = self.home / "formation"
        self.local = self.directory / "registry.jsonl"
        self.remote = self.directory / "remote_registry.jsonl"
        self.lock = self.directory / "registry.lock"
        self.owner = root / f"tmux-{os.getuid()}/default"
        self.other = root / "other socket"
        self.env = dict(HOME=str(root), PATH=f"{root}/bin:{os.environ['PATH']}", SHELL="/bin/bash",
                        TMPDIR=str(root), TMUX_TMPDIR=str(root), REAL_MUX=MUX,
                        FORMATION_HOME=str(self.home), FORMATION_TEST_FIXTURE="1")
        self.assert_private()
        for path in (self.directory, self.owner.parent, root / "bin"):
            path.mkdir(parents=True, mode=0o700)
        shim = root / "bin/tmux"
        shim.write_text(CLIENT)
        shim.chmod(0o700)
        for sock in (self.owner, self.other):
            self.mux(sock, "-f", "/dev/null", "new-session", "-ds", "fixture", "exec cat")
            self.addCleanup(self.mux, sock, "kill-server")
            self.assertEqual(self.mux(sock, "display-message", "-p", "#{socket_path}"), str(sock))
        self.pid = int(self.mux(self.owner, "display-message", "-p", "#{pid}"))
        self.mux(self.owner, "set-option", "-pt", "%0", "@formation_identity_locked", "parent")
        self.parent = dict(id="parent", pane_id="%0", session_id="local", exclusive_input=True)
        self.child = dict(id="remote", pane_id="%27", host="other", state="active",
                          parent_id="parent", parent_pane="%0", session_id="remote-session")
        self.binding = dict(tmux_socket=str(self.owner), tmux_server_pid=self.pid)

    def assert_private(self):
        self.assertEqual({k for k in self.env if k.startswith("TMUX")}, {"TMUX_TMPDIR"})
        self.assertEqual(self.env["TMUX_TMPDIR"], self.env["HOME"])
        self.assertEqual(self.env["FORMATION_HOME"], str(self.root / "state"))
        self.assertNotEqual(self.home.resolve(), (Path.home() / ".formation").resolve())
        for path in (self.local, self.remote, self.lock, self.owner, self.other):
            self.assertTrue(path.resolve().is_relative_to(self.root))

    def mux(self, sock, *args):
        self.assert_private()
        self.assertIn(sock, (self.owner, self.other))
        return subprocess.check_output([MUX, "-S", sock, *args], text=True, env=self.env, timeout=6).strip()

    def call(self, *args, code=0, caller_pid=None):
        self.assert_private()
        env = self.env if caller_pid is None else dict(self.env, TMUX=f"{self.owner},{caller_pid},0")
        result = subprocess.run([CLI, "registry-backfill", *args], env=env, text=True,
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stderr[:250])
        return result.stdout

    def binds(self, row):
        self.assert_private()
        result = subprocess.run([sys.executable, "-IB", ROOT / "lib/tmux_server.py"],
                                env=self.env, text=True, input=json.dumps(row), capture_output=True, timeout=7)
        self.assertIn(result.returncode, (0, 8))
        return result.returncode == 0

    def test_backfill(self):
        self.assert_private()

        def worker(worker_id, lock, **fields):
            pane = self.mux(self.owner, "new-window", "-dP", "-F", "#{pane_id}", "exec cat")
            self.mux(self.owner, "set-option", "-pt", pane, "@formation_identity_locked", lock)
            return dict(id=worker_id, pane_id=pane, **fields)

        ambiguous = worker("ambiguous", "ambiguous")
        self.mux(self.other, "new-window", "-d", "exec cat")
        self.mux(self.other, "set-option", "-pt", ambiguous["pane_id"], "@formation_identity_locked", "ambiguous")
        stale = worker("stale", "stale", tmux_socket=str(self.owner), tmux_server_pid=self.pid + 1)
        mismatch = worker("mismatch", "someone-else")
        self.mux(self.owner, "set-option", "-pt", mismatch["pane_id"], "@formation_id", "mismatch")
        partial = worker("partial", "partial", tmux_server_pid=self.pid)
        self.mux(self.other, "set-option", "-pt", "%0", "@formation_identity_locked", "custom")
        custom = dict(id="custom", pane_id="%0")
        local = [self.parent, ambiguous, stale, mismatch, partial, custom]
        remote = [dict(self.child, parent_id="old"), self.child, dict(self.child, id="bad-route", parent_pane="%1"),
                  dict(self.child, id="bad-pid", parent_id="stale", parent_pane=stale["pane_id"]),
                  dict(self.child, id="closed"), dict(self.child, id="closed", state="closed")]
        for path, rows in ((self.local, local), (self.remote, remote)):
            path.write_bytes(b"".join((json.dumps(row) + "  \n").encode() for row in rows))
        originals = {p: p.read_bytes() for p in (self.local, self.remote)}
        self.assertEqual(sum(self.binds(r) for r in (self.parent, custom, self.child)), 0)
        args = ("--socket", self.other)
        preview = self.call(*args)
        self.assertIn("dry-run", preview)
        self.assertIn("local=2/6", preview)
        self.assertIn("remote=1/4", preview)
        self.assertIn("unmatched=6 inactive=1", preview)
        for worker_id in ("ambiguous", "stale", "mismatch", "partial", "bad-route", "bad-pid", "closed"):
            self.assertIn(f"id={worker_id} ", preview)
        for path, data in originals.items():
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), hashlib.sha256(data).digest())
        self.assertEqual(set(self.directory.iterdir()), set(originals))
        self.assertFalse((self.root / "sanada_backup_persistent").exists())
        applied = self.call(*args, "--apply")
        self.assertIn("unmatched=6 inactive=1", applied)
        backup = Path(next(line[7:] for line in applied.splitlines() if line.startswith("backup=")))
        self.assertEqual(backup.parent, self.root / "sanada_backup_persistent")
        updates = {(self.local, 0): self.binding, (self.remote, 1): self.binding,
                   (self.local, 5): dict(tmux_socket=str(self.other),
                                         tmux_server_pid=int(self.mux(self.other, "display-message", "-p", "#{pid}")))}
        for path, data in originals.items():
            self.assertEqual((backup / path.name).read_bytes(), data)
            after = path.read_bytes().splitlines(keepends=True)
            self.assertEqual(len(after), len(data.splitlines()))
            for index, line in enumerate(data.splitlines(keepends=True)):
                binding = updates.get((path, index))
                if binding:
                    self.assertEqual(json.loads(after[index]), dict(json.loads(line), **binding))
                    self.assertTrue(self.binds(json.loads(after[index])))
                else:
                    self.assertEqual(after[index], line)
        current = {p: p.read_bytes() for p in originals}
        self.assertNotIn("backup=", self.call(*args, "--apply"))
        with self.lock.open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for path, data in originals.items():
                self.assertEqual(path.read_bytes(), current[path])
                shutil.copyfile(backup / path.name, path)
                self.assertEqual(path.read_bytes(), data)
        print("detached #669 bindings 0/3 -> 3/3, unchanged lines 9/9, dry-run hashes 2/2, "
              "unmatched IDs 6/6, inactive IDs 1/1, backup restore 2/2, repeat apply 2/2")

    def test_pane_lock(self):
        self.assert_private()
        pane = self.mux(self.owner, "new-window", "-dP", "-F", "#{pane_id}", "exec cat")
        wrong = dict(self.parent, pane_id=pane)
        self.local.write_text(json.dumps(wrong) + "\n")
        self.assertIn("local id=parent reason=pane-mismatch", self.call("--apply"))
        self.assertEqual(json.loads(self.local.read_bytes()), wrong)
        self.local.write_text(json.dumps(self.parent) + "\n")
        for scope in ("-g", "-w"):
            self.mux(self.other, "set-option", scope, "@formation_identity_locked", "parent")
            self.assertEqual(self.mux(self.other, "display-message", "-p", "#{@formation_identity_locked}"), "parent")
            self.assertIn("local=1/1", self.call("--socket", self.other))
            self.mux(self.other, "set-option", scope, "-u", "@formation_identity_locked")
        self.mux(self.other, "set-option", "-pt", "%0", "@formation_identity_locked", "parent")
        self.assertIn("reason=ambiguous", self.call("--socket", self.other, "--apply"))
        self.assertEqual(json.loads(self.local.read_bytes()), self.parent)
        print("wrong local pane refused 1/1, inherited lock ignored 2/2, true pane collision refused 1/1")

    def test_stale_socket(self):
        self.assert_private()
        stale = self.owner.with_name("stale")
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(stale))
        self.assertTrue(stale.is_socket())
        lost = dict(id="lost", pane_id="%0", tmux_socket=str(stale), tmux_server_pid=self.pid)
        original = json.dumps(lost) + "  \n"
        self.local.write_text(original + json.dumps(self.parent) + "\n")
        self.remote.write_text(json.dumps(self.child) + "\n")
        for args in ((), ("--apply",)):
            report = self.call(*args)
            self.assertIn("local id=lost reason=no-live-lock", report)
            self.assertIn("local=1/2 remote=1/1 unmatched=1", report)
        unchanged, updated = self.local.read_text().splitlines(keepends=True)
        self.assertEqual(unchanged, original)
        self.assertEqual(json.loads(updated), dict(self.parent, **self.binding))
        self.assertEqual(json.loads(self.remote.read_bytes()), dict(self.child, **self.binding))
        self.assertTrue(stale.is_socket())
        print("stale socket row reported 2/2 and preserved 1/1, live bindings filled 2/2")

    def test_server_proof(self):
        self.assert_private()
        self.local.write_text(json.dumps(self.parent) + "\n")
        self.assertIn("local=1/1", self.call(caller_pid=self.pid))
        self.call("--apply", code=8, caller_pid=self.pid + 1)
        # The shim refuses this additional named socket, as if its server did not answer.
        self.owner.with_name("named").symlink_to(self.other)
        self.call("--apply", code=8)
        self.assertEqual(json.loads(self.local.read_bytes()), self.parent)
        self.assertFalse((self.root / "sanada_backup_persistent").exists())
        print("caller PID verified 1/1, stale caller and incomplete server inventory refused 2/2")

    def test_failed_preflight(self):
        self.assert_private()
        self.local.write_text(json.dumps(self.parent) + "\n")
        self.remote.write_text("broken\n")
        self.call("--apply", code=7)
        self.assertEqual(self.remote.read_bytes(), b"broken\n")
        self.remote.write_text(json.dumps(self.child) + "\n")
        self.call("--ap", code=2)
        self.call("--socket", self.root / "missing", "--apply", code=8)
        self.assertFalse((self.root / "sanada_backup_persistent").exists())
        (self.root / "sanada_backup_persistent").touch()
        self.call("--apply", code=7)
        self.assertEqual(json.loads(self.local.read_bytes()), self.parent)
        self.assertEqual(json.loads(self.remote.read_bytes()), self.child)
        print("bad registry, abbreviated apply, missing socket and backup failure refused 4/4, unchanged 2/2")

    def test_local_only(self):
        self.assert_private()
        self.assertIn("local=0/0 remote=0/0", self.call())
        self.assertFalse(list(self.directory.iterdir()))
        self.local.write_text(json.dumps(self.parent))
        self.assertIn("local=1/1 remote=0/0", self.call("--apply"))
        self.assertEqual(json.loads(self.local.read_bytes()), dict(self.parent, **self.binding))
        self.assertFalse(self.remote.exists())
        backup, = (self.root / "sanada_backup_persistent").iterdir()
        self.assertTrue((backup / "remote_registry.jsonl.absent").is_file())
        print("empty preview wrote nothing 1/1, local-only update 1/1, missing remote preserved 1/1")

    def test_remote_parent_without_registration(self):
        self.assert_private()
        wrong = dict(self.child, id="other-host", pane_id="%0", parent_id="missing")
        self.remote.write_text(json.dumps(self.child) + "\n" + json.dumps(wrong) + "\n")
        report = self.call("--apply")
        self.assertIn("remote=1/2", report)
        self.assertIn("id=other-host reason=no-live-lock", report)
        self.assertEqual(list(map(json.loads, self.remote.read_bytes().splitlines())),
                         [dict(self.child, **self.binding), wrong])
        self.assertFalse(self.local.exists())
        print("unregistered locked parent 1/1, remote pane number ignored 1/1")

    def test_rollback(self):
        self.assert_private()
        fault = """
import os, signal, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import registry_backfill as backfill
directory = Path(os.environ["FORMATION_HOME"]) / "formation"
signum = int(sys.argv[2])
if signum:
    signal.signal(signum, signal.SIG_DFL)
original = os.replace
def fail_second(src, dst):
    if dst == directory / "remote_registry.jsonl":
        assert b'tmux_socket' in (directory / "registry.jsonl").read_bytes()
        print("second replace", flush=True)
        if not signum:
            raise OSError("fixture failure")
        signal.raise_signal(signum)
    original(src, dst)
os.replace = fail_second
sys.exit(backfill.main(directory, ["--apply"]))
"""
        rows = ((self.local, self.parent), (self.remote, self.child))
        for signum in (0, signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signum=signum):
                for path, row in rows:
                    path.write_text(json.dumps(row) + "\n")
                result = subprocess.run([sys.executable, "-IB", "-c", fault, ROOT / "lib", str(int(signum))],
                                        env=self.env, capture_output=True, timeout=15)
                self.assertEqual(result.returncode, -signum if signum else 7)
                self.assertIn(b"second replace", result.stdout)
                for path, row in rows:
                    if signum:
                        self.assertEqual(json.loads(path.read_bytes()), dict(row, **self.binding))
                    else:
                        self.assertEqual(path.read_bytes(), (json.dumps(row) + "\n").encode())
        print("second replace failure rolled back 2/2, signals deferred through both writes 3/3")

    def paused_probe(self, *, preview=False, change_lock=False):
        self.assert_private()
        self.local.write_text(json.dumps(self.parent) + "\n")
        self.remote.write_text(json.dumps(self.child) + "\n")
        command = [CLI, "registry-backfill"]
        backups = self.root / "sanada_backup_persistent"
        if preview:
            backups.mkdir()  # Pause the shim on the first probe instead of the recheck.
        else:
            command.append("--apply")
        pause = self.root / "pause"
        pause.touch()
        with self.lock.open("a") as writer, subprocess.Popen(
                command, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as owner:
            try:
                deadline = time.monotonic() + 4
                while not (self.root / "held").exists():
                    self.assertIsNone(owner.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.01)
                if preview:
                    fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.assertFalse(list(backups.iterdir()))
                else:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    backup, = backups.iterdir()
                    for path in (self.local, self.remote):
                        self.assertEqual((backup / path.name).read_bytes(), path.read_bytes())
                if change_lock:
                    self.mux(self.owner, "set-option", "-pt", "%0", "@formation_identity_locked", "recycled")
            finally:
                pause.unlink()
            owner.communicate(timeout=10)
            self.assertEqual(owner.returncode, 8 if change_lock else 0)
            fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for path, row in ((self.local, self.parent), (self.remote, self.child)):
                expected = row if preview or change_lock else dict(row, **self.binding)
                self.assertEqual(json.loads(path.read_bytes()), expected)

    def test_preview_writer(self):
        self.assert_private()
        self.paused_probe(preview=True)
        print("concurrent writer during preview probes 1/1, unchanged registries 2/2")

    def test_writer(self):
        self.assert_private()
        self.paused_probe()
        print("preimages before writes 2/2, concurrent writer blocked 1/1, released after updates 1/1")

    def test_lock_changed(self):
        self.assert_private()
        self.paused_probe(change_lock=True)
        print("changed lock refused 1/1, unchanged registries 2/2")


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    if result.wasSuccessful():
        print(f"PASS {result.testsRun}/{result.testsRun} registry backfill tests")
    sys.exit(not result.wasSuccessful())
