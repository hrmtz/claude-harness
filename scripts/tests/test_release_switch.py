#!/usr/bin/env python3
"""Host release switch: dry-run, pin, missing guard, and the announce window.

Temp HOME and a temp git repo only. Never the real home or a real switch.
"""

import hashlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/release_switch.py"
PAST = "2000-01-01T00:00:00Z"
FUTURE = "2099-01-01T00:00:00Z"
PAYLOAD = b"release-switch-pin-v1\n"
PLATFORMS = ("linux-amd64", "linux-arm64", "darwin-amd64", "darwin-arm64")
BINARIES = {
    "linux-amd64": "harness-check-amd64",
    "linux-arm64": "harness-check-arm64",
    "darwin-amd64": "harness-check-darwin-amd64",
    "darwin-arm64": "harness-check-darwin-arm64",
}
GUARD = """#!/bin/bash
input=$(cat)
case "$input" in
  *enc.yaml*) printf '%s\\n' '{"decision":"deny","reason":"fixture"}' ;;
esac
exit 0
"""
DEPLOY = """#!/usr/bin/env python3
import os, sys
path = os.environ.get("RELEASE_SWITCH_LOG")
if path:
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(" ".join(sys.argv[1:]) + "\\n")
phase = sys.argv[-1]
if phase == "probe" and os.environ.get("RELEASE_SWITCH_PROBE_RC"):
    raise SystemExit(int(os.environ["RELEASE_SWITCH_PROBE_RC"]))
raise SystemExit(0)
"""


def load():
    spec = importlib.util.spec_from_file_location("release_switch", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(repo, *args, check=True):
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True,
    )
    if check and proc.returncode != 0:
        raise AssertionError(proc.stderr or proc.stdout)
    return proc


def snapshot(root):
    rows = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in (".git", "__pycache__"))
        for name in sorted(filenames):
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            if rel.startswith(".git/") or name == ".git":
                continue
            rows.append((rel, path.stat().st_size))
    return rows


class ReleaseSwitchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load()

    def test_source_has_no_host_or_home_constants(self):
        text = SCRIPT.read_text(encoding="utf-8")
        for banned in ("chichibu", "yoichi", "laddie", "/Users/hrmtz", "/home/hrmtz"):
            self.assertNotIn(banned, text)
        for step in self.mod.STEPS:
            self.assertIn(step, text)

    def test_missing_guard_file_is_not_allow(self):
        missing = Path(tempfile.gettempdir()) / "release-switch-no-such-guard"
        ok, lines = self.mod.prove_controls(missing)
        text = "\n".join(lines)
        self.assertFalse(ok)
        self.assertIn("missing-check-file", text)
        self.assertIn("result=unproven", text)
        self.assertNotIn("result=allow", text)
        ran, result, _rc = self.mod.run_guard(["bash", str(missing)], self.mod.ALLOWED)
        self.assertFalse(ran)
        self.assertEqual(result, "unproven")

    def test_stub_guard_proves_deny_and_allow(self):
        with tempfile.TemporaryDirectory(prefix="rs835-guard-") as tmp:
            guard = Path(tmp) / "bash_command_guard.sh"
            guard.write_text(GUARD, encoding="utf-8")
            guard.chmod(0o700)
            ok, lines = self.mod.prove_controls(guard)
        text = "\n".join(lines)
        self.assertTrue(ok, text)
        self.assertIn("control deny ran=1", text)
        self.assertIn("result=deny", text)
        self.assertIn("control allow ran=1", text)
        self.assertIn("result=allow", text)

    def test_cache_drift_fails_and_a_match_does_not(self):
        with tempfile.TemporaryDirectory(prefix="rs835-diff-") as tmp:
            repo = self._repo(Path(tmp), pin_matches=True, guard=True)
            sha = git(repo, "rev-parse", "HEAD").stdout.strip()
            codex = Path(tmp) / "codex"
            self.assertIn("harness-core:cache-missing", self.mod.compare_caches(repo, sha, codex))
            archived = subprocess.run(
                ["git", "--no-replace-objects", "-C", str(repo), "archive", "--format=tar",
                 sha, "plugins/harness-core"],
                capture_output=True, check=True,
            )
            extracted = Path(tmp) / "extract"
            extracted.mkdir()
            subprocess.run(["tar", "-C", str(extracted), "-xf", "-"], input=archived.stdout, check=True)
            generation = codex / "plugins/cache/claude-harness/harness-core/1"
            shutil.copytree(extracted / "plugins/harness-core", generation)
            self.assertEqual(self.mod.compare_caches(repo, sha, codex), [])
            (generation / "marker").write_text("drift\n", encoding="utf-8")
            drifted = self.mod.compare_caches(repo, sha, codex)
            self.assertTrue(any(item.startswith("harness-core:differing=") for item in drifted), drifted)

    def test_prediction_uses_a_local_clone_or_names_the_tree(self):
        with tempfile.TemporaryDirectory(prefix="rs835-predict-") as tmp:
            repo = self._repo(Path(tmp), pin_matches=True, guard=True)
            sha = git(repo, "rev-parse", "HEAD").stdout.strip()
            before = snapshot(repo)
            buf = io.StringIO()
            with redirect_stdout(buf):
                ok = self.mod.predict(repo, sha)
            text = buf.getvalue()
            self.assertFalse(ok)
            self.assertIn("tree=clone-local sha=" + sha, text)
            self.assertIn("sync-script=absent", text)
            self.assertEqual(snapshot(repo), before)

    def test_dry_run_prints_every_step_and_changes_nothing(self):
        with tempfile.TemporaryDirectory(prefix="rs835-dry-") as tmp:
            home, repo, sha, build = self._fixture(Path(tmp), pin_matches=True, guard=True)
            before_home = snapshot(home)
            before_repo = snapshot(repo)
            proc = self._run(home, repo, sha, build, PAST, "--dry-run")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            for step in self.mod.STEPS:
                self.assertIn("step " + step, proc.stdout)
            self.assertIn("verdict DRY-RUN", proc.stdout)
            self.assertIn("undo: ", proc.stdout)
            self.assertIn("cp -a ", proc.stdout)
            self.assertNotIn("switch: start", proc.stdout)
            self.assertFalse((home / "sanada_backup_persistent").exists())
            self.assertEqual(snapshot(home), before_home)
            self.assertEqual(snapshot(repo), before_repo)
            self.assertFalse((home / "deploy.log").exists())

    def test_pin_mismatch_fails_before_switch(self):
        with tempfile.TemporaryDirectory(prefix="rs835-pin-") as tmp:
            home, repo, sha, build = self._fixture(Path(tmp), pin_matches=False, guard=True)
            proc = self._run(home, repo, sha, build, FUTURE)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("verdict FAIL pin-mismatch", proc.stdout)
            self.assertIn("undo: ", proc.stdout)
            self.assertNotIn("switch: start", proc.stdout)
            self.assertNotIn("result=allow", proc.stdout)
            self.assertFalse((home / "deploy.log").exists())
            self.assertFalse((home / "sanada_backup_persistent").exists())

    def test_missing_release_guard_fails_and_does_not_allow(self):
        with tempfile.TemporaryDirectory(prefix="rs835-miss-") as tmp:
            home, repo, sha, build = self._fixture(Path(tmp), pin_matches=True, guard=False)
            proc = self._run(home, repo, sha, build, FUTURE)
            text = proc.stdout
            self.assertEqual(proc.returncode, 1, text + proc.stderr)
            self.assertIn("verdict FAIL missing-check-file", text)
            self.assertIn("result=unproven", text)
            self.assertNotIn("result=allow", text)
            self.assertNotIn("switch: start", text)
            self.assertIn("undo: ", text)
            self.assertFalse((home / "deploy.log").exists())

    def test_future_announce_refuses_to_switch(self):
        with tempfile.TemporaryDirectory(prefix="rs835-window-") as tmp:
            home, repo, sha, build = self._fixture(Path(tmp), pin_matches=True, guard=True)
            proc = self._run(home, repo, sha, build, FUTURE, timeout=10)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("switch: REFUSED before-window", proc.stdout)
            self.assertIn("verdict FAIL switch-before-window", proc.stdout)
            self.assertIn("undo: ", proc.stdout)
            self.assertNotIn("switch: start", proc.stdout)
            self.assertEqual(self._phases(home), ["inventory", "announce", "quiet"])

    def test_probe_hold_does_not_fail_the_switch(self):
        with tempfile.TemporaryDirectory(prefix="rs835-probe-") as tmp:
            home, repo, sha, build = self._fixture(Path(tmp), pin_matches=True, guard=True)
            proc = self._run(home, repo, sha, build, PAST, extra_env={"RELEASE_SWITCH_PROBE_RC": "3"})
            self.assertIn("probe: HOLD", proc.stdout)
            self.assertNotIn("probe-exit-3", proc.stdout)
            self.assertIn("run=", proc.stdout)
            self.assertIn("switch: start", proc.stdout)
            self.assertIn("probe", self._phases(home))

    def test_wait_switches_only_after_the_window(self):
        with tempfile.TemporaryDirectory(prefix="rs835-wait-") as tmp:
            home, repo, sha, build = self._fixture(Path(tmp), pin_matches=True, guard=True)
            at = (datetime.now(timezone.utc) + timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
            proc = self._run(home, repo, sha, build, at, "--wait", timeout=20)
            self.assertIn("switch: start", proc.stdout)
            self.assertNotIn("switch: REFUSED", proc.stdout)
            phases = self._phases(home)
            self.assertEqual(phases[:4], ["inventory", "announce", "quiet", "switch"])
            self.assertIn("probe", phases)
            self.assertIn("undo: ", proc.stdout)

    def _fixture(self, tmp, pin_matches, guard):
        home = tmp / "home"
        home.mkdir()
        (home / "sentinel").write_text("keep\n", encoding="utf-8")
        repo = self._repo(tmp, pin_matches, guard)
        self._copy_script(repo)
        sha = git(repo, "rev-parse", "HEAD").stdout.strip()
        build = home / "build"
        self._write_build(build, PAYLOAD)
        return home, repo, sha, build

    def _repo(self, tmp, pin_matches, guard):
        repo = tmp / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "dev")
        empty = tmp / "no-hooks"
        empty.mkdir()
        git(repo, "config", "core.hooksPath", str(empty))
        git(repo, "config", "user.email", "fixture@example.com")
        git(repo, "config", "user.name", "fixture")
        git(repo, "config", "commit.gpgsign", "false")
        deploy = repo / "scripts/codex_deploy.py"
        deploy.parent.mkdir(parents=True)
        deploy.write_text(DEPLOY, encoding="utf-8")
        digest = hashlib.sha256(PAYLOAD).hexdigest() if pin_matches else "0" * 64
        pin = repo / "plugins/harness-core/bin/harness-check.sha256"
        pin.parent.mkdir(parents=True)
        pin.write_text("".join(digest + "  " + name + "\n" for name in PLATFORMS), encoding="utf-8")
        marker = repo / "plugins/harness-core/marker"
        marker.write_text("same\n", encoding="utf-8")
        if guard:
            path = repo / "plugins/harness-core/hooks/bash_command_guard.sh"
            path.parent.mkdir(parents=True)
            path.write_text(GUARD, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "fixture")
        return repo

    def _copy_script(self, repo):
        dest = repo / "scripts/release_switch.py"
        shutil.copy2(SCRIPT, dest)
        dest.chmod(0o755)

    def _write_build(self, build, payload):
        build.mkdir()
        for name in BINARIES.values():
            (build / name).write_bytes(payload)

    def _run(self, home, repo, sha, build, at, *extra, timeout=15, extra_env=None):
        script = repo / "scripts/release_switch.py"
        self.assertTrue(str(script).startswith(str(home.parent)))
        env = os.environ.copy()
        env["HOME"] = str(home)
        env["RELEASE_SWITCH_LOG"] = str(home / "deploy.log")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPYCACHEPREFIX"] = str(home / "pyc")
        if extra_env:
            env.update(extra_env)
        for key in list(env):
            if key == "TMUX" or key.startswith("FORMATION_"):
                env.pop(key)
        return subprocess.run(
            [sys.executable, "-IB", str(script), "--at", at, "--build-dir", str(build), *extra, sha],
            cwd=repo, env=env, capture_output=True, text=True, timeout=timeout,
        )

    def _phases(self, home):
        log = home / "deploy.log"
        self.assertTrue(log.is_file(), "deploy was not called")
        return [line.split()[-1] for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


if __name__ == "__main__":
    unittest.main()
