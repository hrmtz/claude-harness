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
from unittest import mock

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
PROBE_COMMAND = ('CODEX_HOME="${PROFILE:?home required}" formation spawn --cli codex '
                 '--model fixture --effort medium "${BRIEF:?probe briefing required}" probe-0123456789abcdef')
DEPLOY = f"""#!/usr/bin/env python3
import os, sys
path = os.environ.get("RELEASE_SWITCH_LOG")
if path:
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(" ".join(sys.argv[1:]) + "\\n")
phase = sys.argv[-1]
if phase == "switch":
    print({PROBE_COMMAND!r})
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
            dest = home / ".claude/bin/scan_session_creds.py"
            self.assertIn("step install-scan-session-creds planned " + str(dest), proc.stdout)
            self.assertFalse(dest.exists())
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
            self.assertIn(PROBE_COMMAND, proc.stdout.splitlines())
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

    def test_real_release_tree_proves_guard_and_codex_caches_only(self):
        """Points 1 and 2 on this checkout: full core tree, Codex plugins only."""
        sha = git(ROOT, "rev-parse", "HEAD").stdout.strip()
        problems = []
        with tempfile.TemporaryDirectory(prefix="rs846-real-") as tmp:
            root = Path(tmp)
            guard_dir = root / "guard"
            guard_dir.mkdir()
            guard = self.mod.materialize_guard(ROOT, sha, guard_dir / "bash_command_guard.sh")
            if guard is None:
                problems.append("guard materialize returned none")
            else:
                ok, lines = self.mod.prove_controls(guard)
                if not ok:
                    problems.append("guard " + " | ".join(lines))
                elif not (Path(guard).parent / "lib.sh").is_file():
                    problems.append("guard siblings missing at " + str(guard))
            codex = root / "codex"
            codex_plugins = sorted(
                path.parent.parent.name
                for path in (ROOT / "plugins").glob("*/.codex-plugin/plugin.json")
                if path.is_file()
            )
            if "harness-core" not in codex_plugins or "harness-grok" in codex_plugins:
                problems.append("codex plugin set " + ",".join(codex_plugins))
            for name in codex_plugins:
                archived = subprocess.run(
                    ["git", "--no-replace-objects", "-C", str(ROOT), "archive",
                     "--format=tar", sha, "plugins/" + name],
                    capture_output=True,
                )
                if archived.returncode != 0:
                    problems.append("archive " + name)
                    continue
                extracted = root / ("extract-" + name)
                extracted.mkdir()
                unpacked = subprocess.run(
                    ["tar", "-C", str(extracted), "-xf", "-"],
                    input=archived.stdout,
                )
                if unpacked.returncode != 0:
                    problems.append("tar " + name)
                    continue
                generation = codex / "plugins/cache/claude-harness" / name / "1"
                shutil.copytree(
                    extracted / "plugins" / name, generation, symlinks=True,
                )
            extra = codex / "plugins/cache/claude-harness/plugins/1"
            extra.mkdir(parents=True)
            (extra / "note").write_text("extra\n", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                failures = self.mod.compare_caches(ROOT, sha, codex)
            if failures:
                problems.append("cache " + " ".join(failures))
            elif "plugins:cache-extra" not in out.getvalue():
                problems.append("cache extra not reported: " + out.getvalue())
        self.assertEqual(problems, [], "\n".join(problems))

    def test_dry_run_names_the_scanner_when_native_codex_is_missing(self):
        with tempfile.TemporaryDirectory(prefix="rs877-native-") as tmp:
            home, _repo, sha, build = self._fixture(Path(tmp), pin_matches=True, guard=True)
            native = home / ".local/libexec/claude-harness-codex-real"
            native.unlink()
            before = snapshot(home)
            proc = self._run(home, _repo, sha, build, PAST, "--dry-run")
            dest = home / ".claude/bin/scan_session_creds.py"
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("verdict FAIL codex-native-missing", proc.stdout)
            self.assertIn("step install-scan-session-creds planned " + str(dest), proc.stdout)
            self.assertNotIn("verdict DRY-RUN", proc.stdout)
            self.assertNotIn("switch: start", proc.stdout)
            self.assertFalse(dest.exists())
            self.assertEqual(snapshot(home), before)

    def test_kit_reports_a_hanging_native_codex(self):
        with tempfile.TemporaryDirectory(prefix="rs932-native-") as tmp:
            home, repo, sha, _build = self._fixture(Path(tmp), pin_matches=True, guard=True)
            native = home / ".local/libexec/claude-harness-codex-real"
            native.write_text("#!/bin/sh\nexec sleep 2\n", encoding="utf-8")
            run = subprocess.run

            def short_timeout(cmd, **kwargs):
                if cmd == [str(native.resolve()), "--version"]:
                    self.assertEqual(kwargs["timeout"], 10)
                    kwargs["timeout"] = 0.1
                return run(cmd, **kwargs)

            out = io.StringIO()
            with mock.patch.object(subprocess, "run", short_timeout), redirect_stdout(out):
                self.assertEqual(self.mod.make_kit(repo, sha, home), (None, "codex-native-hang"))
            self.assertIn("check kit=native-hang", out.getvalue().splitlines())
            self.assertIn("macOS open dialog? check the screen", out.getvalue())

    def test_scanner_install_names_a_stale_copy_and_replaces_a_symlink(self):
        with tempfile.TemporaryDirectory(prefix="rs877-scan-") as tmp:
            root = Path(tmp)
            home = root / "home"
            repo = root / "repo"
            src = repo / "plugins/harness-core/bin/scan_session_creds.py"
            src.parent.mkdir(parents=True)
            src.write_text("#!/usr/bin/env python3\nprint('scan')\n", encoding="utf-8")
            dest = home / ".claude/bin/scan_session_creds.py"
            dest.parent.mkdir(parents=True)
            dest.write_text("old\n", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                reason = self.mod.check_scanner(repo, home)
            self.assertEqual(reason, "scan-drift-stale")
            self.assertIn("stale " + str(dest), buf.getvalue())
            other = root / "other-target"
            other.write_text("keep\n", encoding="utf-8")
            dest.unlink()
            dest.symlink_to(other)
            buf = io.StringIO()
            with redirect_stdout(buf):
                linked = self.mod.check_scanner(repo, home)
            self.assertEqual(linked, "scan-drift-stale")
            self.assertIn("stale " + str(dest), buf.getvalue())
            buf = io.StringIO()
            with redirect_stdout(buf):
                installed = self.mod.install_scanner(repo, home)
            self.assertIsNone(installed, buf.getvalue())
            self.assertIn("installed " + str(dest), buf.getvalue())
            self.assertFalse(dest.is_symlink())
            self.assertEqual(dest.read_text(encoding="utf-8"), src.read_text(encoding="utf-8"))
            self.assertEqual(other.read_text(encoding="utf-8"), "keep\n")
            self.assertTrue(dest.stat().st_mode & 0o111)
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertIsNone(self.mod.check_scanner(repo, home))
            self.assertIn("scan-session-creds: IN SYNC", buf.getvalue())
            dest.unlink()
            buf = io.StringIO()
            with redirect_stdout(buf):
                missing = self.mod.check_scanner(repo, home)
            self.assertEqual(missing, "scan-drift-missing")
            self.assertIn("missing " + str(dest), buf.getvalue())
            self.assertFalse(dest.exists())

    def test_backup_restores_kimi_grok_agy_and_skips_missing(self):
        with tempfile.TemporaryDirectory(prefix="rs846-undo-") as tmp:
            home = Path(tmp) / "home"
            files = {
                ".claude/settings.json": "settings-v1\n",
                ".codex/config.toml": "codex-v1\n",
                ".kimi-code/config.toml": "kimi-v1\n",
                ".grok/hooks/harness.json": "grok-v1\n",
                ".local/libexec/claude-harness/harness-check": "bin-v1\n",
                ".claude/bin/scan_session_creds.py": "scan-v1\n",
            }
            trees = {
                ".claude/hooks": {"a.sh": "hook-v1\n"},
                ".gemini/config/plugins": {"p.txt": "agy-v1\n"},
            }
            for rel, body in files.items():
                path = home / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body, encoding="utf-8")
            for rel, children in trees.items():
                base = home / rel
                base.mkdir(parents=True)
                for name, body in children.items():
                    (base / name).write_text(body, encoding="utf-8")
            backup = self.mod.do_backup(home, "fixture-host")
            self.assertEqual((backup / "kimi-config.toml").read_text(encoding="utf-8"), "kimi-v1\n")
            self.assertEqual((backup / "grok-harness.json").read_text(encoding="utf-8"), "grok-v1\n")
            self.assertEqual((backup / "agy_plugins/p.txt").read_text(encoding="utf-8"), "agy-v1\n")
            self.assertEqual((backup / "config.toml").read_text(encoding="utf-8"), "codex-v1\n")
            (home / ".claude/settings.json").write_text("settings-mut\n", encoding="utf-8")
            (home / ".claude/bin/scan_session_creds.py").write_text("scan-mut\n", encoding="utf-8")
            (home / ".kimi-code/config.toml").write_text("kimi-mut\n", encoding="utf-8")
            (home / ".grok/hooks/harness.json").write_text("grok-mut\n", encoding="utf-8")
            (home / ".gemini/config/plugins/p.txt").write_text("agy-mut\n", encoding="utf-8")
            (backup / "grok-harness.json").unlink()
            first = self._undo(home, backup)
            self.assertIn("backup missing grok-harness.json", first.stdout)
            self.assertEqual((home / ".grok/hooks/harness.json").read_text(encoding="utf-8"), "grok-mut\n")
            self.assertEqual((home / ".kimi-code/config.toml").read_text(encoding="utf-8"), "kimi-v1\n")
            self.assertEqual((home / ".gemini/config/plugins/p.txt").read_text(encoding="utf-8"), "agy-v1\n")
            self.assertEqual((home / ".claude/settings.json").read_text(encoding="utf-8"), "settings-v1\n")
            self.assertEqual(
                (home / ".claude/bin/scan_session_creds.py").read_text(encoding="utf-8"),
                "scan-v1\n",
            )
            self.assertEqual((home / ".claude/hooks/a.sh").read_text(encoding="utf-8"), "hook-v1\n")
            shutil.rmtree(backup / "hooks")
            aside = home / ".claude/hooks.aside"
            if aside.exists():
                shutil.rmtree(aside)
            (home / ".claude/hooks/a.sh").write_text("hook-mut\n", encoding="utf-8")
            (home / ".kimi-code/config.toml").write_text("kimi-mut2\n", encoding="utf-8")
            second = self._undo(home, backup)
            self.assertIn("backup missing hooks", second.stdout)
            self.assertEqual((home / ".claude/hooks/a.sh").read_text(encoding="utf-8"), "hook-mut\n")
            self.assertFalse((home / ".claude/hooks.aside").exists())
            self.assertEqual((home / ".kimi-code/config.toml").read_text(encoding="utf-8"), "kimi-v1\n")

    def test_other_cli_checks_follow_the_v202_kit(self):
        with tempfile.TemporaryDirectory(prefix="rs846-cli-") as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            repo = root / "repo"
            scripts = repo / "scripts"
            scripts.mkdir(parents=True)
            recorder = (
                "import os, sys\n"
                "path = os.environ['HOME'] + '/calls.log'\n"
                "with open(path, 'a', encoding='utf-8') as handle:\n"
                "    handle.write(' '.join(sys.argv) + '\\n')\n"
            )
            for name in ("check_hook_wiring_drift.py", "check_agy_plugin_drift.py"):
                (scripts / name).write_text(recorder, encoding="utf-8")
            (scripts / "check_cross_cli_hooks.sh").write_text(
                "#!/bin/sh\nprintf '%s\\n' \"sh $0 $*\" >> \"$HOME/calls.log\"\n",
                encoding="utf-8",
            )
            bindir = root / "bin"
            bindir.mkdir()
            agy = bindir / "agy"
            agy.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"agy $*\" >> \"$HOME/calls.log\"\n",
                encoding="utf-8",
            )
            agy.chmod(0o755)
            for name in ("harness-core", "harness-rails"):
                (repo / "plugins" / name).mkdir(parents=True)
            old_home = os.environ.get("HOME")
            old_path = os.environ.get("PATH")
            os.environ["HOME"] = str(home)
            os.environ["PATH"] = str(bindir) + os.pathsep + (old_path or "")
            try:
                reasons = []
                self.mod.cover_other_clis(repo, reasons)
            finally:
                if old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old_home
                if old_path is None:
                    os.environ.pop("PATH", None)
                else:
                    os.environ["PATH"] = old_path
            self.assertEqual(reasons, [])
            text = (home / "calls.log").read_text(encoding="utf-8")
            positions = [
                text.find("check_hook_wiring_drift.py"),
                text.find("agy plugin install"),
                text.find("harness-rails"),
                text.find("check_agy_plugin_drift.py"),
                text.find("--live"),
            ]
            self.assertTrue(all(pos >= 0 for pos in positions), text)
            self.assertEqual(positions, sorted(positions), text)
            self.assertEqual(text.count("agy plugin install"), 2, text)
            self.assertNotIn(str(Path.home()), text)

    def test_other_cli_checks_skip_agy_without_command_or_plugins(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, clear=True, HOME=tmp, PATH=tmp):
            repo = Path(tmp)
            (repo / "bash").symlink_to("/bin/bash")
            scripts = repo / "scripts"
            scripts.mkdir()
            (scripts / "check_hook_wiring_drift.py").touch()
            (scripts / "check_agy_plugin_drift.py").write_text("raise SystemExit(8)\n")
            (scripts / "check_cross_cli_hooks.sh").touch()
            reasons = []
            output = io.StringIO()
            with redirect_stdout(output):
                self.mod.cover_other_clis(repo, reasons)
            self.assertEqual(reasons, [])
            lines = output.getvalue().splitlines()
            self.assertEqual([line for line in lines if "agy" in line],
                             ["agy-reinstall skipped (agy not installed)"])
            self.assertIn("check-hook-wiring exit=0", lines)
            self.assertIn("check-cross-cli exit=0", lines)

    def test_missing_agy_with_plugins_fails_both_reinstalls(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, clear=True, HOME=tmp, PATH=tmp):
            repo = Path(tmp)
            (repo / ".gemini/config/plugins").mkdir(parents=True)
            (repo / "scripts").mkdir()
            (repo / "scripts/check_agy_plugin_drift.py").touch()
            reasons = []
            self.mod._cover_agy(repo, reasons)
            self.assertEqual(reasons, ["agy-reinstall-harness-core-absent",
                                       "agy-reinstall-harness-rails-absent"])

    def test_installed_agy_reports_install_and_drift_failures_without_plugins(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, clear=True, HOME=tmp, PATH=tmp):
            repo = Path(tmp)
            (repo / "scripts").mkdir()
            (repo / "scripts/check_agy_plugin_drift.py").write_text("raise SystemExit(8)\n")
            agy = repo / "agy"
            agy.write_text("#!/bin/sh\nexit 7\n")
            agy.chmod(0o755)
            reasons = []
            self.mod._cover_agy(repo, reasons)
            self.assertEqual(reasons, ["agy-reinstall-harness-core-exit-7",
                                       "agy-reinstall-harness-rails-exit-7", "check-agy-plugin-exit-8"])

    def test_fetch_origin_dev_and_refuse_when_missing(self):
        """#861: fetch origin dev first; a missing ref is a refusal."""
        with tempfile.TemporaryDirectory(prefix="rs861-origin-") as tmp:
            root = Path(tmp)
            home, repo, sha, build = self._fixture(root, pin_matches=True, guard=True)
            git(repo, "update-ref", "-d", "refs/remotes/origin/dev")
            fetched = self._run(home, repo, sha, build, PAST, "--dry-run")
            self.assertEqual(fetched.returncode, 0, fetched.stdout + fetched.stderr)
            self.assertIn("verdict DRY-RUN", fetched.stdout)
            self.assertNotIn("origin-dev-missing", fetched.stdout)
            self.assertEqual(git(repo, "rev-parse", "origin/dev").stdout.strip(), sha)
            before_repo = snapshot(repo)
            before_home = snapshot(home)
            git(repo, "remote", "remove", "origin")
            git(repo, "update-ref", "-d", "refs/remotes/origin/dev")
            missing = self._run(home, repo, sha, build, PAST, "--dry-run")
            self.assertEqual(missing.returncode, 1, missing.stdout + missing.stderr)
            self.assertIn("origin/dev=absent", missing.stdout)
            self.assertIn("verdict FAIL origin-dev-missing", missing.stdout)
            self.assertNotIn("verdict DRY-RUN", missing.stdout)
            self.assertNotIn("switch: start", missing.stdout)
            self.assertEqual(snapshot(repo), before_repo)
            self.assertEqual(snapshot(home), before_home)
            git(repo, "remote", "add", "origin", str(root / "origin.git"))
            git(repo, "fetch", "--no-tags", "origin", "dev")
            git(repo, "remote", "set-url", "origin", str(root / "no-such-origin.git"))
            stale = self._run(home, repo, sha, build, PAST, "--dry-run")
            self.assertEqual(stale.returncode, 1, stale.stdout + stale.stderr)
            self.assertIn("verdict FAIL origin-fetch-failed", stale.stdout)
            self.assertNotIn("verdict DRY-RUN", stale.stdout)

    def test_downgrade_refuses_unless_head_is_ancestor(self):
        """#861: HEAD must be an ancestor of the release. Moving forward still passes."""
        with tempfile.TemporaryDirectory(prefix="rs861-down-") as tmp:
            root = Path(tmp)
            home, repo, parent, build = self._fixture(root, pin_matches=True, guard=True)
            (repo / "later").write_text("later\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "later")
            child = git(repo, "rev-parse", "HEAD").stdout.strip()
            git(repo, "push", "-q", "origin", "HEAD:refs/heads/dev")
            git(repo, "reset", "-q", "--hard", parent)
            forward = self._run(home, repo, child, build, PAST, "--dry-run")
            self.assertEqual(forward.returncode, 0, forward.stdout + forward.stderr)
            self.assertIn("check downgrade=ok", forward.stdout)
            self.assertIn("verdict DRY-RUN", forward.stdout)
            git(repo, "reset", "-q", "--hard", child)
            back = self._run(home, repo, parent, build, PAST, "--dry-run")
            self.assertEqual(back.returncode, 1, back.stdout + back.stderr)
            self.assertIn("check downgrade=no", back.stdout)
            self.assertIn("verdict FAIL downgrade", back.stdout)
            self.assertNotIn("verdict DRY-RUN", back.stdout)
            self.assertNotIn("switch: start", back.stdout)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), child)

    def test_dirty_checkout_refuses_before_switch(self):
        """#861: a non-empty git status --porcelain stops the switch and changes nothing."""
        with tempfile.TemporaryDirectory(prefix="rs861-dirty-") as tmp:
            root = Path(tmp)
            home, repo, sha, build = self._fixture(root, pin_matches=True, guard=True)
            (repo / "dirty.txt").write_text("x\n", encoding="utf-8")
            before_repo = snapshot(repo)
            before_home = snapshot(home)
            proc = self._run(home, repo, sha, build, PAST, "--dry-run")
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("check dirty=1", proc.stdout)
            self.assertIn("verdict FAIL dirty-checkout", proc.stdout)
            self.assertNotIn("verdict DRY-RUN", proc.stdout)
            self.assertNotIn("switch: start", proc.stdout)
            self.assertFalse((home / "sanada_backup_persistent").exists())
            self.assertEqual((repo / "dirty.txt").read_text(encoding="utf-8"), "x\n")
            self.assertEqual(snapshot(repo), before_repo)
            self.assertEqual(snapshot(home), before_home)

    def test_formation_must_resolve_into_the_hook_checkout(self):
        """#861: PATH formation and harness-hook must name the same checkout."""
        with tempfile.TemporaryDirectory(prefix="rs861-form-") as tmp:
            root = Path(tmp)
            home, repo, sha, build = self._fixture(root, pin_matches=True, guard=True)
            good = self._run(home, repo, sha, build, PAST, "--dry-run")
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
            self.assertIn("check formation-path=ok", good.stdout)
            self.assertIn("verdict DRY-RUN", good.stdout)
            bad = self._run(home, repo, sha, build, PAST, "--dry-run", formation_outside=True)
            self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
            self.assertIn("check formation-path=no", bad.stdout)
            self.assertIn("verdict FAIL formation-path", bad.stdout)
            self.assertNotIn("switch: start", bad.stdout)
            self.assertFalse((home / "sanada_backup_persistent").exists())

    def test_kit_requires_codex_members_and_prints_native_pin(self):
        """#861: the archive must contain the Codex kit, and the pin and native identity print."""
        with tempfile.TemporaryDirectory(prefix="rs861-kit-") as tmp:
            root = Path(tmp)
            home, repo, sha, build = self._fixture(root, pin_matches=True, guard=True)
            native = home / ".local/libexec/claude-harness-codex-real"
            short = hashlib.sha256(native.read_bytes()).hexdigest()[:16]
            good = self._run(home, repo, sha, build, PAST, "--dry-run")
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
            self.assertIn("codex-pin 0.0.0", good.stdout)
            self.assertIn("codex-native " + str(native.resolve()), good.stdout)
            self.assertIn("codex-cli 0.0.0", good.stdout)
            self.assertIn("native " + short, good.stdout)
            self.assertIn("check kit=ok", good.stdout)
            self.assertIn("verdict DRY-RUN", good.stdout)
            git(repo, "rm", "-q", "plugins/harness-formation/lib/codex_gate.py")
            git(repo, "commit", "-q", "-m", "drop gate")
            git(repo, "push", "-q", "origin", "HEAD:refs/heads/dev")
            dropped = git(repo, "rev-parse", "HEAD").stdout.strip()
            bad = self._run(home, repo, dropped, build, PAST, "--dry-run")
            self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
            self.assertIn("check kit=missing", bad.stdout)
            self.assertIn("verdict FAIL kit-member-missing", bad.stdout)
            self.assertNotIn("verdict DRY-RUN", bad.stdout)
            self.assertNotIn("switch: start", bad.stdout)

    def test_switch_that_leaves_head_refuses(self):
        """#861: after switch, HEAD must be the release or later phases do not run."""
        with tempfile.TemporaryDirectory(prefix="rs861-move-") as tmp:
            root = Path(tmp)
            home, repo, parent, build = self._fixture(root, pin_matches=True, guard=True)
            (repo / "later").write_text("n\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "later")
            child = git(repo, "rev-parse", "HEAD").stdout.strip()
            git(repo, "push", "-q", "origin", "HEAD:refs/heads/dev")
            git(repo, "reset", "-q", "--hard", parent)
            proc = self._run(home, repo, child, build, PAST)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("switch: start", proc.stdout)
            self.assertIn("switch-did-not-move", proc.stdout)
            self.assertIn("verdict FAIL switch-did-not-move", proc.stdout)
            self.assertNotIn("step install-harness-check", proc.stdout)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), parent)

    def test_state_line_reports_head_dirty_and_utc(self):
        """#861: the run ends with one line of HEAD, dirty count and UTC time."""
        with tempfile.TemporaryDirectory(prefix="rs861-state-") as tmp:
            root = Path(tmp)
            home, repo, sha, build = self._fixture(root, pin_matches=True, guard=True)
            short = git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
            good = self._run(home, repo, sha, build, PAST, "--dry-run")
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
            self.assertRegex(
                good.stdout.splitlines()[-1],
                r"state HEAD=" + short + r" dirty=0 time=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",
            )
            self.assertEqual(sum(line.startswith("state ") for line in good.stdout.splitlines()), 1)
            (repo / "dirty.txt").write_text("x\n", encoding="utf-8")
            bad = self._run(home, repo, sha, build, PAST, "--dry-run")
            self.assertIn("verdict FAIL dirty-checkout", bad.stdout)
            self.assertRegex(
                bad.stdout.splitlines()[-1],
                r"state HEAD=" + short + r" dirty=1 time=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",
            )

    def test_fp3_matrix_covers_heredoc_and_bash_versions(self):
        """#861: read-only guard proof splits bash version and the heredoc-then-bash case."""
        with tempfile.TemporaryDirectory(prefix="rs861-fp3-") as tmp:
            root = Path(tmp)
            guard = root / "bash_command_guard.sh"
            guard.write_text(GUARD, encoding="utf-8")
            guard.chmod(0o700)
            home = root / "home"
            home.mkdir()
            ok, lines = self.mod.prove_fp3(guard, home)
            text = "\n".join(lines)
            self.assertTrue(ok, text)
            for name in ("plain-denied", "heredoc-denied", "harmless"):
                self.assertIn("fp3 " + name, text)
            self.assertIn("shell-bash", text)
            self.assertIn("result=deny", text)
            self.assertIn("result=allow", text)
            if Path("/bin/bash").is_file():
                self.assertIn("shell-/bin/bash", text)
            if Path("/opt/homebrew/bin/bash").is_file():
                self.assertIn("shell-/opt/homebrew/bin/bash", text)
            self.assertNotIn("fp3-failed", text)
            guard.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
            bad_ok, bad_lines = self.mod.prove_fp3(guard, home)
            self.assertFalse(bad_ok)
            self.assertIn("fp3-failed", "\n".join(bad_lines))

    def test_latency_reports_allow_median_and_fallbacks(self):
        """#861: dispatcher allow timing and the go_guard fallback delta. Read-only."""
        with tempfile.TemporaryDirectory(prefix="rs861-lat-") as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            buf = io.StringIO()
            with redirect_stdout(buf):
                missing = self.mod.prove_latency(home)
            self.assertEqual(missing, [])
            self.assertIn("latency dispatcher=absent", buf.getvalue())
            hook = home / ".local/bin/harness-hook"
            hook.parent.mkdir(parents=True)
            hook.write_text(GUARD, encoding="utf-8")
            hook.chmod(0o755)
            buf = io.StringIO()
            with redirect_stdout(buf):
                reasons = self.mod.prove_latency(home)
            text = buf.getvalue()
            self.assertEqual(reasons, [], text)
            self.assertRegex(text, r"latency allow median \d+ ms max \d+ fallback \+0")

    def _undo(self, home, backup):
        command = self.mod.undo_command(home, backup)
        self.assertTrue(command.startswith("undo: "))
        proc = subprocess.run(
            ["bash", "-c", command[len("undo: "):]],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("backup missing ", proc.stdout)
        return proc

    def _fixture(self, tmp, pin_matches, guard):
        home = tmp / "home"
        home.mkdir()
        (home / "sentinel").write_text("keep\n", encoding="utf-8")
        repo = self._repo(tmp, pin_matches, guard)
        self._copy_script(repo)
        self._plant_checkout_bins(repo)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "script")
        git(repo, "push", "-q", "origin", "HEAD:refs/heads/dev")
        sha = git(repo, "rev-parse", "HEAD").stdout.strip()
        self._link_hook(home, repo)
        native = home / ".local/libexec/claude-harness-codex-real"
        native.parent.mkdir(parents=True, exist_ok=True)
        native.write_text("#!/bin/sh\nprintf '%s\\n' 'codex-cli 0.0.0'\n", encoding="utf-8")
        native.chmod(0o755)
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
        (repo / "scripts/lib/codex_deploy_controls.py").parent.mkdir(parents=True, exist_ok=True)
        (repo / "scripts/lib/codex_deploy_controls.py").write_text("controls\n", encoding="utf-8")
        (repo / "scripts/lib/codex_deploy_cli.version").write_text("0.0.0\n", encoding="utf-8")
        gate = repo / "plugins/harness-formation/lib/codex_gate.py"
        gate.parent.mkdir(parents=True, exist_ok=True)
        gate.write_text("gate\n", encoding="utf-8")
        digest = hashlib.sha256(PAYLOAD).hexdigest() if pin_matches else "0" * 64
        pin = repo / "plugins/harness-core/bin/harness-check.sha256"
        pin.parent.mkdir(parents=True)
        pin.write_text("".join(digest + "  " + name + "\n" for name in PLATFORMS), encoding="utf-8")
        marker = repo / "plugins/harness-core/marker"
        marker.write_text("same\n", encoding="utf-8")
        manifest = repo / "plugins/harness-core/.codex-plugin/plugin.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text("{}\n", encoding="utf-8")
        if guard:
            path = repo / "plugins/harness-core/hooks/bash_command_guard.sh"
            path.parent.mkdir(parents=True)
            path.write_text(GUARD, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "fixture")
        self._publish_origin(tmp, repo)
        return repo

    def _publish_origin(self, tmp, repo):
        bare = tmp / "origin.git"
        subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
        git(repo, "remote", "add", "origin", str(bare))
        git(repo, "push", "-q", "origin", "HEAD:refs/heads/dev")

    def _copy_script(self, repo):
        dest = repo / "scripts/release_switch.py"
        shutil.copy2(SCRIPT, dest)
        dest.chmod(0o755)

    def _plant_checkout_bins(self, repo):
        hook = repo / "plugins/harness-core/bin/harness-hook"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text(GUARD, encoding="utf-8")
        hook.chmod(0o755)
        formation = repo / "plugins/harness-formation/bin/formation"
        formation.parent.mkdir(parents=True, exist_ok=True)
        formation.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        formation.chmod(0o755)

    def _link_hook(self, home, repo):
        link = home / ".local/bin/harness-hook"
        link.parent.mkdir(parents=True, exist_ok=True)
        if not link.exists():
            link.symlink_to(repo / "plugins/harness-core/bin/harness-hook")

    def _write_build(self, build, payload):
        build.mkdir()
        for name in BINARIES.values():
            (build / name).write_bytes(payload)

    def _run(self, home, repo, sha, build, at, *extra, timeout=15, extra_env=None, formation_outside=False):
        script = repo / "scripts/release_switch.py"
        self.assertTrue(str(script).startswith(str(home.parent)))
        env = os.environ.copy()
        env["HOME"] = str(home)
        bindir = home.parent / "agy-bin"
        bindir.mkdir(exist_ok=True)
        agy = bindir / "agy"
        agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        agy.chmod(0o755)
        formation = bindir / "formation"
        if formation.exists() or formation.is_symlink():
            formation.unlink()
        if formation_outside:
            formation.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            formation.chmod(0o755)
        else:
            formation.symlink_to(repo / "plugins/harness-formation/bin/formation")
        env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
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
